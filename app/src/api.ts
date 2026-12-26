import {
  AccountConfig, AccountTestResult, ActivityEvent, ApplyHygieneFixResponse, BackupEntry, BackupPreview, BackupProvider,
  BackupReason, BackupSettings, BridgeMode, CanonicalContact, ContactGroup, CreateGroupRequest,
  DuplicateCluster, EtagConflictError, HealthResponse, HygieneIssue, IgnoreDuplicateResponse,
  ImportContactsResponse, MergeExactResponse, OAuthStartResponse, OAuthStatusResponse, ParsedContactPatch, ParseRawResponse, ProviderId,
  PendingChangesResponse, RestoreBackupRequest, RestoreBackupResponse, SmartFilter, SyncLogEntry, SyncResponse, SyncStatusSummary, TrashedContact, UpdateCheckResult, UpdateGroupRequest,
} from './types';
import { localStore, parseSignatureLocally } from './localStore';
import { APP_VERSION } from './version';

const DEFAULT_BRIDGE_URL = 'http://127.0.0.1:8765';
const BRIDGE_URL_KEY = 'contactscraft.bridge_url';
const STRICT_LIVE_KEY = 'contactscraft.strict_live';

const normalizeBridgeUrl = (raw?: string | null): string => {
  const cleaned = (raw ?? '').trim().replace(/\/+$/, '');
  if (!cleaned) return DEFAULT_BRIDGE_URL;
  try {
    const parsed = new URL(cleaned);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return DEFAULT_BRIDGE_URL;
    return `${parsed.origin}${parsed.pathname}`.replace(/\/+$/, '');
  } catch {
    return DEFAULT_BRIDGE_URL;
  }
};

const loadBridgeUrl = (): string => {
  try {
    return normalizeBridgeUrl(localStorage.getItem(BRIDGE_URL_KEY));
  } catch {
    return DEFAULT_BRIDGE_URL;
  }
};

const loadStrictLive = (): boolean => {
  try {
    return localStorage.getItem(STRICT_LIVE_KEY) === 'true';
  } catch {
    return false;
  }
};

let configuredBridgeUrl: string = loadBridgeUrl();
let activeBaseUrl: string = configuredBridgeUrl;
let strictLiveMode: boolean = loadStrictLive();
let bridgeMode: BridgeMode = 'local';
let lastBridgeError: string | null = null;
let hasCheckedHealth = false;
let lastHealthFailureAt = 0;
let pendingHealthCheck: Promise<{ mode: BridgeMode; health?: HealthResponse }> | null = null;
const modeListeners = new Set<(mode: BridgeMode) => void>();

const setBridgeMode = (nextMode: BridgeMode) => {
  if (bridgeMode === nextMode) return;
  bridgeMode = nextMode;
  modeListeners.forEach((fn) => {
    try { fn(nextMode); } catch { /* noop */ }
  });
};

export const onBridgeModeChange = (listener: (mode: BridgeMode) => void): (() => void) => {
  modeListeners.add(listener);
  return () => { modeListeners.delete(listener); };
};

export const getBridgeMode = (): BridgeMode => bridgeMode;
export const getBridgeUrl = (): string => configuredBridgeUrl;
export const getActiveBridgeUrl = (): string => activeBaseUrl;
export const getStrictLiveMode = (): boolean => strictLiveMode;
export const getLastBridgeError = (): string | null => lastBridgeError;

export const setBridgeUrl = (url: string): string => {
  const cleaned = normalizeBridgeUrl(url);
  configuredBridgeUrl = cleaned;
  activeBaseUrl = cleaned;
  lastHealthFailureAt = 0;
  try { localStorage.setItem(BRIDGE_URL_KEY, cleaned); } catch { /* noop */ }
  return cleaned;
};

export const setStrictLiveMode = (enabled: boolean): void => {
  strictLiveMode = enabled;
  try { localStorage.setItem(STRICT_LIVE_KEY, enabled ? 'true' : 'false'); } catch { /* noop */ }
};

export const resetLocalWorkspaceData = (): void => {
  localStore.resetLocalWorkspace();
};

export const resolveAvatarUrl = (avatarUrl?: string | null): string | null => {
  const trimmed = (avatarUrl ?? '').trim();
  if (!trimmed) return null;
  if (/^(https?:|data:|blob:)/i.test(trimmed)) return trimmed;
  return `${activeBaseUrl}${trimmed.startsWith('/') ? trimmed : `/${trimmed}`}`;
};

class BridgeHttpError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = 'BridgeHttpError';
    this.status = status;
  }
}

async function extractErrorDetail(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body?.detail === 'string') return body.detail;
    if (body?.detail != null) return JSON.stringify(body.detail);
    if (typeof body?.message === 'string') return body.message;
  } catch {
    try {
      const text = (await res.text()).trim();
      if (text) return text.slice(0, 300);
    } catch { /* noop */ }
  }
  return '';
}

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${activeBaseUrl}${path}`, {
    headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
    ...init,
  });
  if (res.status === 409) {
    const detail = await extractErrorDetail(res);
    throw new EtagConflictError(detail || 'Contact was modified remotely (ETag mismatch).');
  }
  if (!res.ok) {
    const detail = await extractErrorDetail(res);
    const msg = detail ? `${detail} (HTTP ${res.status})` : `Bridge error (HTTP ${res.status})`;
    throw new BridgeHttpError(res.status, msg);
  }
  return res.json() as Promise<T>;
}

const withFallback = async <T>(
  liveFn: () => Promise<T>,
  localFn: () => T | Promise<T>,
  isMutation = false,
): Promise<T> => {
  if (bridgeMode !== 'live') {
    const recentlyFailed = hasCheckedHealth && Date.now() - lastHealthFailureAt < 1500;
    const mode = recentlyFailed && !strictLiveMode ? bridgeMode : (await checkHealth()).mode;
    if (mode !== 'live') {
      if (strictLiveMode) {
        throw new Error(lastBridgeError || `ContactsCraft Bridge unreachable at ${configuredBridgeUrl}`);
      }
      return await localFn();
    }
  }
  try {
    return await liveFn();
  } catch (err) {
    if (err instanceof EtagConflictError || err instanceof BridgeHttpError) throw err;
    if (err instanceof TypeError) {
      const recheck = await checkHealth();
      if (recheck.mode === 'live') {
        throw new Error(`Bridge request failed at ${activeBaseUrl}: ${err.message}`);
      }
      lastBridgeError = `Lost connection to bridge at ${activeBaseUrl}`;
      setBridgeMode('local');
      if (strictLiveMode || isMutation) throw new Error(lastBridgeError);
      return await localFn();
    }
    throw err;
  }
};

async function probeHealthEndpoint(baseUrl: string): Promise<HealthResponse | null> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 2500);
  try {
    const res = await fetch(`${baseUrl}/health`, { signal: controller.signal });
    if (!res.ok) return null;
    const ct = res.headers.get('content-type') ?? '';
    if (!ct.includes('application/json')) return null;
    const data = (await res.json()) as HealthResponse;
    if (!data || typeof data !== 'object' || Array.isArray(data)) return null;
    return data;
  } finally {
    clearTimeout(timer);
  }
}

const isDemoModeQuery = (): boolean => {
  try {
    return typeof window !== 'undefined' && new URLSearchParams(window.location.search).get('demo') === '1';
  } catch {
    return false;
  }
};

async function runHealthCheck(): Promise<{ mode: BridgeMode; health?: HealthResponse }> {
  if (isDemoModeQuery()) {
    setBridgeMode('local');
    hasCheckedHealth = true;
    lastHealthFailureAt = 0;
    lastBridgeError = null;
    return { mode: 'local' };
  }
  const candidates = Array.from(
    new Set([configuredBridgeUrl, DEFAULT_BRIDGE_URL, 'http://localhost:8765'].filter(Boolean)),
  );

  const probeResults = await Promise.all(
    candidates.map(async (url) => {
      try {
        const health = await probeHealthEndpoint(url);
        return health ? { url, health } : null;
      } catch {
        return null;
      }
    }),
  );
  const firstHealthy = probeResults.find((r): r is { url: string; health: HealthResponse } => r !== null);
  if (firstHealthy) {
    activeBaseUrl = firstHealthy.url;
    setBridgeMode('live');
    lastBridgeError = null;
    hasCheckedHealth = true;
    lastHealthFailureAt = 0;
    if (firstHealthy.url !== configuredBridgeUrl) {
      configuredBridgeUrl = firstHealthy.url;
      try { localStorage.setItem(BRIDGE_URL_KEY, firstHealthy.url); } catch { /* noop */ }
    }
    return { mode: 'live', health: firstHealthy.health };
  }

  setBridgeMode('local');
  hasCheckedHealth = true;
  lastHealthFailureAt = Date.now();
  lastBridgeError = `Could not reach ContactsCraft Bridge at ${candidates.join(' or ')} (/health)`;
  return { mode: 'local' };
}

export async function checkHealth(): Promise<{ mode: BridgeMode; health?: HealthResponse }> {
  if (!pendingHealthCheck) {
    pendingHealthCheck = runHealthCheck().finally(() => {
      pendingHealthCheck = null;
    });
  }
  return pendingHealthCheck;
}

export const getContacts = (): Promise<CanonicalContact[]> =>
  withFallback(() => apiFetch<CanonicalContact[]>('/contacts'), localStore.getContacts);

export const createContact = (contact: CanonicalContact): Promise<CanonicalContact> =>
  withFallback(() => apiFetch<CanonicalContact>('/contacts', { method: 'POST', body: JSON.stringify(contact) }), () => localStore.createContact(contact), true);

export const updateContact = (contactId: string, contact: CanonicalContact): Promise<CanonicalContact> =>
  withFallback(() => apiFetch<CanonicalContact>(`/contacts/${encodeURIComponent(contactId)}`, { method: 'PUT', body: JSON.stringify(contact) }), () => localStore.updateContact(contactId, contact), true);

const fileToDataUrl = (file: File): Promise<string> => new Promise((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : '');
  reader.onerror = () => reject(new Error('Failed to read image file'));
  reader.readAsDataURL(file);
});

export const uploadContactAvatar = (contactId: string, file: File): Promise<CanonicalContact> =>
  withFallback(async () => {
    const form = new FormData();
    form.append('file', file);
    const res = await fetch(`${activeBaseUrl}/contacts/${encodeURIComponent(contactId)}/avatar`, { method: 'POST', body: form });
    if (!res.ok) {
      const detail = await extractErrorDetail(res);
      throw new BridgeHttpError(res.status, detail ? `${detail} (HTTP ${res.status})` : `Avatar upload failed (HTTP ${res.status})`);
    }
    return (await res.json()) as CanonicalContact;
  }, async () => localStore.uploadContactAvatar(contactId, await fileToDataUrl(file)), true);

export const deleteContact = (contactId: string): Promise<{ status: string }> =>
  withFallback(() => apiFetch<{ status: string }>(`/contacts/${encodeURIComponent(contactId)}`, { method: 'DELETE' }), () => localStore.deleteContact(contactId), true);

export const bulkDeleteContacts = (contactIds: string[], force = false): Promise<{ status: string; deleted_count: number }> =>
  withFallback(
    () => apiFetch<{ status: string; deleted_count: number }>(`/contacts/bulk-delete${force ? '?force=true' : ''}`, {
      method: 'POST',
      body: JSON.stringify({ contact_ids: contactIds }),
    }),
    () => localStore.bulkDeleteContacts(contactIds),
    true,
  );

export const getTrash = (): Promise<TrashedContact[]> =>
  withFallback(() => apiFetch<TrashedContact[]>('/trash'), localStore.getTrash);

export const restoreTrashContact = (contactId: string): Promise<CanonicalContact> =>
  withFallback(
    () => apiFetch<CanonicalContact>(`/trash/${encodeURIComponent(contactId)}/restore`, { method: 'POST' }),
    () => localStore.restoreTrashContact(contactId),
  );

export const purgeTrashContact = (contactId: string): Promise<{ status: string; removed_count: number }> =>
  withFallback(
    () => apiFetch<{ status: string; removed_count: number }>(`/trash/${encodeURIComponent(contactId)}`, { method: 'DELETE' }),
    () => localStore.purgeTrashContact(contactId),
  );

export const emptyTrash = (): Promise<{ status: string; removed_count: number }> =>
  withFallback(
    () => apiFetch<{ status: string; removed_count: number }>('/trash', { method: 'DELETE' }),
    localStore.emptyTrash,
  );

export const getGroups = (): Promise<ContactGroup[]> =>
  withFallback(() => apiFetch<ContactGroup[]>('/groups'), localStore.getGroups);

export const createGroup = (payload: CreateGroupRequest): Promise<ContactGroup> =>
  withFallback(() => apiFetch<ContactGroup>('/groups', { method: 'POST', body: JSON.stringify(payload) }), () => localStore.createGroup(payload));

export const updateGroup = (groupId: string, payload: UpdateGroupRequest): Promise<ContactGroup> =>
  withFallback(() => apiFetch<ContactGroup>(`/groups/${encodeURIComponent(groupId)}`, { method: 'PUT', body: JSON.stringify(payload) }), () => localStore.updateGroup(groupId, payload));

export const addContactsToGroup = (groupId: string, contactIds: string[]): Promise<ContactGroup> =>
  withFallback(
    () => apiFetch<ContactGroup>(`/groups/${encodeURIComponent(groupId)}/members`, {
      method: 'POST',
      body: JSON.stringify({ member_ids: contactIds, contact_ids: contactIds }),
    }),
    () => {
      localStore.bulkTagContacts(contactIds, groupId);
      const updated = localStore.getGroups().find((g) => g.id === groupId);
      if (!updated) throw new Error('Group not found');
      return updated;
    },
  );

export const deleteGroup = (groupId: string): Promise<{ status: string; id: string }> =>
  withFallback(() => apiFetch<{ status: string; id: string }>(`/groups/${encodeURIComponent(groupId)}`, { method: 'DELETE' }), () => localStore.deleteGroup(groupId));

export const getSmartFilters = (): Promise<SmartFilter[]> =>
  withFallback(() => apiFetch<SmartFilter[]>('/smart-filters'), localStore.getSmartFilters);

export const createSmartFilter = (filter: SmartFilter): Promise<SmartFilter> =>
  withFallback(() => apiFetch<SmartFilter>('/smart-filters', { method: 'POST', body: JSON.stringify(filter) }), () => localStore.createSmartFilter(filter));

export const deleteSmartFilter = (filterId: string): Promise<{ status: string; id: string }> =>
  withFallback(() => apiFetch<{ status: string; id: string }>(`/smart-filters/${encodeURIComponent(filterId)}`, { method: 'DELETE' }), () => localStore.deleteSmartFilter(filterId));

export interface BulkUpdatePayload {
  contact_ids: string[];
  company?: string | null;
  title?: string | null;
  profile?: 'shared' | 'work' | 'personal' | null;
  pinned?: boolean | null;
  notes?: string | null;
  notes_mode?: 'keep' | 'append' | 'replace' | 'clear';
  add_group_ids?: string[];
  remove_group_ids?: string[];
}

export const bulkUpdateContacts = (
  payload: BulkUpdatePayload,
): Promise<{ status: string; updated_count: number }> =>
  withFallback(() => apiFetch<{ status: string; updated_count: number }>('/contacts/bulk-update', {
    method: 'POST', body: JSON.stringify(payload),
  }), () => localStore.bulkUpdateContacts(payload), true);

export const bulkTagContacts = (
  contactIds: string[],
  groupId: string,
): Promise<{ status: string; count: number; added?: number; group?: ContactGroup }> =>
  withFallback(() => apiFetch<{ status: string; count: number; added?: number; group?: ContactGroup }>('/contacts/bulk-tag', {
    method: 'POST', body: JSON.stringify({ contact_ids: contactIds, group_id: groupId }),
  }), () => localStore.bulkTagContacts(contactIds, groupId), true);

export const getDuplicates = (): Promise<DuplicateCluster[]> =>
  withFallback(() => apiFetch<DuplicateCluster[]>('/duplicates'), localStore.getDuplicates);

export const mergeContacts = (clusterId: string, resolvedContact?: CanonicalContact): Promise<CanonicalContact> =>
  withFallback(() => apiFetch<CanonicalContact>('/duplicates/merge', {
    method: 'POST', body: JSON.stringify({ cluster_id: clusterId, resolved_contact: resolvedContact }),
  }), () => localStore.mergeContacts(clusterId, resolvedContact), true);

export const ignoreDuplicate = (contactIds: string[]): Promise<IgnoreDuplicateResponse> =>
  withFallback(() => apiFetch<IgnoreDuplicateResponse>('/duplicates/ignore', {
    method: 'POST', body: JSON.stringify({ contact_ids: contactIds }),
  }), () => localStore.ignoreDuplicate(contactIds), true);

export const mergeExactDuplicates = (): Promise<MergeExactResponse> =>
  withFallback(() => apiFetch<MergeExactResponse>('/duplicates/merge-exact', {
    method: 'POST',
  }), localStore.mergeExactDuplicates, true);

export const getHygieneFixes = (): Promise<HygieneIssue[]> =>
  withFallback(() => apiFetch<HygieneIssue[]>('/duplicates/fixes'), localStore.getHygieneFixes);

export const applyHygieneFix = (
  payload: { contact_id?: string; issue_type?: string; fix_all?: boolean },
): Promise<ApplyHygieneFixResponse> =>
  withFallback(() => apiFetch<ApplyHygieneFixResponse>('/duplicates/fixes/apply', {
    method: 'POST',
    body: JSON.stringify(payload),
  }), () => localStore.applyHygieneFix(payload), true);

export const getSyncStatus = (): Promise<SyncStatusSummary> =>
  withFallback(
    () => apiFetch<SyncStatusSummary>('/sync/status'),
    () => ({ status: 'idle', pending_changes: 0, unsynced_contacts: 0, pending_deleted_contacts: 0, pending_deleted_groups: 0 }),
  );

export const getPendingChanges = (): Promise<PendingChangesResponse> =>
  withFallback(
    () => apiFetch<PendingChangesResponse>('/sync/pending'),
    () => ({ total: 0, items: [] }),
  );

export const triggerSync = (provider?: string): Promise<SyncResponse> => {
  const qs = provider ? `?provider=${encodeURIComponent(provider)}` : '';
  return withFallback(() => apiFetch<SyncResponse>(`/sync${qs}`, { method: 'POST' }), localStore.triggerSync);
};

export const getAccounts = (): Promise<AccountConfig[]> =>
  withFallback(() => apiFetch<AccountConfig[]>('/accounts'), localStore.getAccounts);

export const testAccount = (provider: ProviderId, credentials: Record<string, unknown>): Promise<AccountTestResult> =>
  withFallback(() => apiFetch<AccountTestResult>(`/accounts/${encodeURIComponent(provider)}/test`, {
    method: 'POST', body: JSON.stringify({ credentials }),
  }), () => localStore.testAccount(provider, credentials));

export const oauthConnectAccount = (
  provider: 'google' | 'm365',
  payload: Record<string, unknown> = {},
): Promise<AccountConfig> =>
  withFallback(
    () => apiFetch<AccountConfig>(`/accounts/oauth/${encodeURIComponent(provider)}`, {
      method: 'POST', body: JSON.stringify(payload),
    }),
    () => localStore.connectAccount(provider, {
      name: provider === 'google' ? 'Google Contacts' : 'Microsoft 365',
      enabled: true,
      sync_direction: (payload.sync_direction as AccountConfig['sync_direction']) ?? 'two_way',
    }),
  );

export const startAccountOAuth = (
  provider: 'google' | 'm365',
  payload: Record<string, unknown> = {},
): Promise<OAuthStartResponse> =>
  withFallback(() => apiFetch<OAuthStartResponse>(`/accounts/oauth/start/${encodeURIComponent(provider)}`, {
    method: 'POST', body: JSON.stringify(payload),
  }), () => localStore.startAccountOAuth(provider));

export const getAccountOAuthStatus = (provider: 'google' | 'm365'): Promise<OAuthStatusResponse> =>
  withFallback(
    () => apiFetch<OAuthStatusResponse>(`/accounts/oauth/status/${encodeURIComponent(provider)}`),
    () => localStore.getAccountOAuthStatus(provider),
  );

export const connectAccount = (provider: ProviderId, payload: Partial<AccountConfig>): Promise<AccountConfig> =>
  withFallback(() => apiFetch<AccountConfig>(`/accounts/${encodeURIComponent(provider)}`, {
    method: 'POST', body: JSON.stringify(payload),
  }), () => localStore.connectAccount(provider, payload));

export const disconnectAccount = (provider: ProviderId): Promise<{ status: string }> =>
  withFallback(
    () => apiFetch<{ status: string }>(`/accounts/${encodeURIComponent(provider)}`, { method: 'DELETE' }),
    () => localStore.disconnectAccount(provider),
  );

export const getBackups = (provider?: BackupProvider): Promise<BackupEntry[]> => {
  const qs = provider ? `?provider=${encodeURIComponent(provider)}` : '';
  return withFallback(() => apiFetch<BackupEntry[]>(`/backups${qs}`), () => localStore.getBackups(provider));
};

export const createBackup = (provider: BackupProvider, reason: BackupReason = 'manual'): Promise<BackupEntry> =>
  withFallback(
    () => apiFetch<BackupEntry>('/backups/create', { method: 'POST', body: JSON.stringify({ provider, reason }) }),
    () => localStore.createBackup(provider, reason),
  );

export const previewBackup = (provider: BackupProvider, filename: string, limit = 10): Promise<BackupPreview> =>
  withFallback(
    () => apiFetch<BackupPreview>(`/backups/${encodeURIComponent(provider)}/${encodeURIComponent(filename)}/preview?limit=${limit}`),
    () => localStore.previewBackup(provider, filename),
  );

export const restoreBackup = (req: RestoreBackupRequest | string): Promise<RestoreBackupResponse> => {
  const payload: RestoreBackupRequest = typeof req === 'string'
    ? { provider: 'unified', filename: req, mode: 'local_only' }
    : req;
  return withFallback(() => apiFetch<RestoreBackupResponse>('/backups/restore', { method: 'POST', body: JSON.stringify(payload) }), () => localStore.restoreBackup(payload));
};

export const deleteBackup = (provider: BackupProvider, filename: string): Promise<{ status: string; provider: BackupProvider; filename: string }> =>
  withFallback(() => apiFetch<{ status: string; provider: BackupProvider; filename: string }>(`/backups/${encodeURIComponent(provider)}/${encodeURIComponent(filename)}`, { method: 'DELETE' }), () => localStore.deleteBackup(provider, filename));

export const getBackupSettings = (): Promise<BackupSettings> =>
  withFallback(() => apiFetch<BackupSettings>('/backups/settings'), localStore.getBackupSettings);

export const updateBackupSettings = (settings: BackupSettings): Promise<BackupSettings> =>
  withFallback(
    () => apiFetch<BackupSettings>('/backups/settings', { method: 'PUT', body: JSON.stringify(settings) }),
    () => localStore.updateBackupSettings(settings),
  );

export const importContactsFile = (filename: string, content: string): Promise<ImportContactsResponse> =>
  withFallback(() => apiFetch<ImportContactsResponse>('/contacts/import', {
    method: 'POST', body: JSON.stringify({ filename, content }),
  }), () => localStore.importContactsFile(filename, content));

export const getActivity = (): Promise<ActivityEvent[]> =>
  withFallback(async () => {
    const raw = await apiFetch<Array<Record<string, unknown>>>('/activity');
    return raw.map((item) => {
      const counts = (item.counts as Record<string, number> | undefined) ?? {};
      const firstCount = Object.values(counts).find((v) => typeof v === 'number');
      return {
        id: String(item.id ?? crypto.randomUUID()),
        timestamp: String(item.timestamp ?? new Date().toISOString()),
        action: String(item.action ?? item.type ?? 'sync'),
        detail: String(item.detail ?? item.summary ?? ''),
        count: typeof item.count === 'number' ? item.count : firstCount,
      };
    });
  }, localStore.getActivity);

export const getSyncLogs = (limit = 100, level?: string, category?: string): Promise<SyncLogEntry[]> => {
  const qs = new URLSearchParams({ limit: String(limit) });
  if (level) qs.set('level', level);
  if (category) qs.set('category', category);
  return withFallback(
    () => apiFetch<SyncLogEntry[]>(`/logs?${qs.toString()}`),
    () => localStore.getActivity()
      .map((ev): SyncLogEntry => {
        const act = (ev.action || 'local_event').toLowerCase();
        const inferred: SyncLogEntry['category'] =
          act.includes('merge') ? 'merge'
            : act.includes('backup') || act.includes('restore') ? 'backup'
              : act.includes('edit') || act.includes('photo') || act.includes('detail') ? 'details'
                : 'sync';
        return {
          timestamp: ev.timestamp,
          level: 'INFO',
          category: inferred,
          provider: 'local',
          action: ev.action || 'local_event',
          message: ev.detail,
        };
      })
      .filter((entry) => (!level || entry.level === level.toUpperCase()) && (!category || entry.category === category))
      .slice(0, limit),
  );
};

export const parseSignature = (rawText: string): Promise<ParsedContactPatch> =>
  withFallback(async () => {
    const res = await apiFetch<ParseRawResponse>('/contacts/parse-raw', { method: 'POST', body: JSON.stringify({ raw_text: rawText }) });
    const base = parseSignatureLocally(rawText, res.note ?? 'Parsed via bridge.');
    return {
      ...base,
      emails: res.detected_emails?.length ? res.detected_emails.map((email) => ({ label: 'Work', email })) : base.emails,
      phones: res.detected_phones?.length ? res.detected_phones.map((number) => ({ label: 'Mobile', number })) : base.phones,
    };
  }, () => parseSignatureLocally(rawText));

const compareSemver = (a: string, b: string): number => {
  const pa = a.replace(/^v/i, '').split('.').map((n) => parseInt(n, 10) || 0);
  const pb = b.replace(/^v/i, '').split('.').map((n) => parseInt(n, 10) || 0);
  for (let i = 0; i < Math.max(pa.length, pb.length); i += 1) {
    const diff = (pa[i] ?? 0) - (pb[i] ?? 0);
    if (diff !== 0) return diff;
  }
  return 0;
};

export const checkForUpdates = (): Promise<UpdateCheckResult> =>
  withFallback(
    () => apiFetch<UpdateCheckResult>(`/updates/check?current=${encodeURIComponent(APP_VERSION)}`),
    async (): Promise<UpdateCheckResult> => {
      const releaseUrl = 'https://github.com/StackedLogicJock/ContactsCraft/releases/latest';
      try {
        const res = await fetch('https://api.github.com/repos/StackedLogicJock/ContactsCraft/releases/latest', {
          headers: { Accept: 'application/vnd.github+json' },
        });
        if (!res.ok) {
          return {
            current_version: APP_VERSION,
            latest_version: null,
            update_available: false,
            release_url: releaseUrl,
            error: `GitHub API returned HTTP ${res.status}`,
          };
        }
        const data = (await res.json()) as { tag_name?: string; html_url?: string; published_at?: string };
        const latest = (data.tag_name ?? '').replace(/^v/i, '').trim() || null;
        return {
          current_version: APP_VERSION,
          latest_version: latest,
          update_available: Boolean(latest && compareSemver(latest, APP_VERSION) > 0),
          release_url: data.html_url || releaseUrl,
          published_at: data.published_at ?? null,
        };
      } catch (err) {
        return {
          current_version: APP_VERSION,
          latest_version: null,
          update_available: false,
          release_url: releaseUrl,
          error: err instanceof Error ? err.message : 'Unable to reach GitHub Releases',
        };
      }
    },
  );
