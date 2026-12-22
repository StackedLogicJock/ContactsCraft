import {
  AccountConfig, AccountTestResult, ActivityEvent, BackupEntry, BackupPreview, BackupProvider,
  BackupReason, BackupSettings, BridgeMode, CanonicalContact, ContactGroup, CreateGroupRequest,
  DuplicateCluster, EtagConflictError, HealthResponse, IgnoreDuplicateResponse,
  ImportContactsResponse, OAuthStartResponse, OAuthStatusResponse, ParsedContactPatch, ParseRawResponse, ProviderId,
  RestoreBackupRequest, RestoreBackupResponse, SmartFilter, SyncLogEntry, SyncResponse, UpdateGroupRequest,
} from './types';
import { demoApi, parseSignatureLocally } from './demoApi';

const BASE_URL = 'http://127.0.0.1:8000';
let bridgeMode: BridgeMode = 'demo';

export const getBridgeMode = (): BridgeMode => bridgeMode;

export const resolveAvatarUrl = (avatarUrl?: string | null): string | null => {
  const trimmed = (avatarUrl ?? '').trim();
  if (!trimmed) return null;
  if (/^(https?:|data:|blob:)/i.test(trimmed)) return trimmed;
  return `${BASE_URL}${trimmed.startsWith('/') ? trimmed : `/${trimmed}`}`;
};

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE_URL}${path}`, { headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) }, ...init });
  if (res.status === 409) {
    let msg = 'Contact was modified remotely (ETag mismatch).';
    try { const b = await res.json(); if (typeof b?.detail === 'string') msg = b.detail; } catch { /* noop */ }
    throw new EtagConflictError(msg);
  }
  if (!res.ok) {
    let msg = `Bridge error (${res.status})`;
    try { const b = await res.json(); if (typeof b?.detail === 'string') msg = b.detail; } catch { /* noop */ }
    throw new Error(msg);
  }
  return res.json() as Promise<T>;
}

const withFallback = async <T>(liveFn: () => Promise<T>, demoFn: () => T): Promise<T> => {
  if (bridgeMode === 'demo') return demoFn();
  try { return await liveFn(); }
  catch (err) {
    if (err instanceof EtagConflictError) throw err;
    if (err instanceof TypeError) { bridgeMode = 'demo'; return demoFn(); }
    throw err;
  }
};

export async function checkHealth(): Promise<{ mode: BridgeMode; health?: HealthResponse }> {
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 1500);
    const res = await fetch(`${BASE_URL}/health`, { signal: controller.signal });
    clearTimeout(timer);
    if (res.ok) { bridgeMode = 'live'; return { mode: 'live', health: (await res.json()) as HealthResponse }; }
  } catch { /* fallback to demo */ }
  bridgeMode = 'demo';
  return { mode: 'demo' };
}

export const getContacts = (): Promise<CanonicalContact[]> =>
  withFallback(() => apiFetch<CanonicalContact[]>('/contacts'), demoApi.getContacts);

export const createContact = (contact: CanonicalContact): Promise<CanonicalContact> =>
  withFallback(() => apiFetch<CanonicalContact>('/contacts', { method: 'POST', body: JSON.stringify(contact) }), () => demoApi.createContact(contact));

export const updateContact = (contactId: string, contact: CanonicalContact): Promise<CanonicalContact> =>
  withFallback(() => apiFetch<CanonicalContact>(`/contacts/${encodeURIComponent(contactId)}`, { method: 'PUT', body: JSON.stringify(contact) }), () => demoApi.updateContact(contactId, contact));

const fileToDataUrl = (file: File): Promise<string> => new Promise((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : '');
  reader.onerror = () => reject(new Error('Failed to read image file'));
  reader.readAsDataURL(file);
});

export const uploadContactAvatar = async (contactId: string, file: File): Promise<CanonicalContact> => {
  if (bridgeMode === 'demo') return demoApi.uploadContactAvatar(contactId, await fileToDataUrl(file));
  try {
    const form = new FormData();
    form.append('file', file);
    const res = await fetch(`${BASE_URL}/contacts/${encodeURIComponent(contactId)}/avatar`, { method: 'POST', body: form });
    if (!res.ok) {
      let msg = `Avatar upload failed (${res.status})`;
      try { const b = await res.json(); if (typeof b?.detail === 'string') msg = b.detail; } catch { /* noop */ }
      throw new Error(msg);
    }
    return (await res.json()) as CanonicalContact;
  } catch (err) {
    if (err instanceof TypeError) {
      bridgeMode = 'demo';
      return demoApi.uploadContactAvatar(contactId, await fileToDataUrl(file));
    }
    throw err;
  }
};

export const deleteContact = (contactId: string): Promise<{ status: string }> =>
  withFallback(() => apiFetch<{ status: string }>(`/contacts/${encodeURIComponent(contactId)}`, { method: 'DELETE' }), () => demoApi.deleteContact(contactId));

export const getGroups = (): Promise<ContactGroup[]> =>
  withFallback(() => apiFetch<ContactGroup[]>('/groups'), demoApi.getGroups);

export const createGroup = (payload: CreateGroupRequest): Promise<ContactGroup> =>
  withFallback(() => apiFetch<ContactGroup>('/groups', { method: 'POST', body: JSON.stringify(payload) }), () => demoApi.createGroup(payload));

export const updateGroup = (groupId: string, payload: UpdateGroupRequest): Promise<ContactGroup> =>
  withFallback(() => apiFetch<ContactGroup>(`/groups/${encodeURIComponent(groupId)}`, { method: 'PUT', body: JSON.stringify(payload) }), () => demoApi.updateGroup(groupId, payload));

export const deleteGroup = (groupId: string): Promise<{ status: string; id: string }> =>
  withFallback(() => apiFetch<{ status: string; id: string }>(`/groups/${encodeURIComponent(groupId)}`, { method: 'DELETE' }), () => demoApi.deleteGroup(groupId));

export const getSmartFilters = (): Promise<SmartFilter[]> =>
  withFallback(() => apiFetch<SmartFilter[]>('/smart-filters'), demoApi.getSmartFilters);

export const createSmartFilter = (filter: SmartFilter): Promise<SmartFilter> =>
  withFallback(() => apiFetch<SmartFilter>('/smart-filters', { method: 'POST', body: JSON.stringify(filter) }), () => demoApi.createSmartFilter(filter));

export const deleteSmartFilter = (filterId: string): Promise<{ status: string; id: string }> =>
  withFallback(() => apiFetch<{ status: string; id: string }>(`/smart-filters/${encodeURIComponent(filterId)}`, { method: 'DELETE' }), () => demoApi.deleteSmartFilter(filterId));

export const bulkTagContacts = (contactIds: string[], groupId: string): Promise<{ status: string; count: number }> =>
  withFallback(() => apiFetch<{ status: string; count: number }>('/contacts/bulk-tag', {
    method: 'POST', body: JSON.stringify({ contact_ids: contactIds, group_id: groupId }),
  }), () => demoApi.bulkTagContacts(contactIds, groupId));

export const getDuplicates = (): Promise<DuplicateCluster[]> =>
  withFallback(() => apiFetch<DuplicateCluster[]>('/duplicates'), demoApi.getDuplicates);

export const mergeContacts = (clusterId: string, resolvedContact?: CanonicalContact): Promise<CanonicalContact> =>
  withFallback(() => apiFetch<CanonicalContact>('/duplicates/merge', {
    method: 'POST', body: JSON.stringify({ cluster_id: clusterId, resolved_contact: resolvedContact }),
  }), () => demoApi.mergeContacts(clusterId, resolvedContact));

export const ignoreDuplicate = (contactIds: string[]): Promise<IgnoreDuplicateResponse> =>
  withFallback(() => apiFetch<IgnoreDuplicateResponse>('/duplicates/ignore', {
    method: 'POST', body: JSON.stringify({ contact_ids: contactIds }),
  }), () => demoApi.ignoreDuplicate(contactIds));

export const triggerSync = (): Promise<SyncResponse> =>
  withFallback(() => apiFetch<SyncResponse>('/sync', { method: 'POST' }), demoApi.triggerSync);

export const getAccounts = (): Promise<AccountConfig[]> =>
  withFallback(() => apiFetch<AccountConfig[]>('/accounts'), demoApi.getAccounts);

export const testAccount = (provider: ProviderId, credentials: Record<string, unknown>): Promise<AccountTestResult> =>
  withFallback(() => apiFetch<AccountTestResult>(`/accounts/${encodeURIComponent(provider)}/test`, {
    method: 'POST', body: JSON.stringify({ credentials }),
  }), () => demoApi.testAccount(provider, credentials));

export const oauthConnectAccount = (
  provider: 'google' | 'm365',
  payload: Record<string, unknown> = {},
): Promise<AccountConfig> =>
  withFallback(
    () => apiFetch<AccountConfig>(`/accounts/oauth/${encodeURIComponent(provider)}`, {
      method: 'POST', body: JSON.stringify(payload),
    }),
    () => demoApi.connectAccount(provider, {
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
  }), () => demoApi.startAccountOAuth(provider));

export const getAccountOAuthStatus = (provider: 'google' | 'm365'): Promise<OAuthStatusResponse> =>
  withFallback(
    () => apiFetch<OAuthStatusResponse>(`/accounts/oauth/status/${encodeURIComponent(provider)}`),
    () => demoApi.getAccountOAuthStatus(provider),
  );

export const connectAccount = (provider: ProviderId, payload: Partial<AccountConfig>): Promise<AccountConfig> =>
  withFallback(() => apiFetch<AccountConfig>(`/accounts/${encodeURIComponent(provider)}`, {
    method: 'POST', body: JSON.stringify(payload),
  }), () => demoApi.connectAccount(provider, payload));

export const disconnectAccount = (provider: ProviderId): Promise<{ status: string }> =>
  withFallback(async () => {
    const current = (await getAccounts()).find((a) => a.type === provider);
    await connectAccount(provider, { ...(current ?? {}), enabled: false, credentials: {} });
    return { status: 'disconnected' };
  }, () => demoApi.disconnectAccount(provider));

export const getBackups = (provider?: BackupProvider): Promise<BackupEntry[]> => {
  const qs = provider ? `?provider=${encodeURIComponent(provider)}` : '';
  return withFallback(() => apiFetch<BackupEntry[]>(`/backups${qs}`), () => demoApi.getBackups(provider));
};

export const createBackup = (provider: BackupProvider, reason: BackupReason = 'manual'): Promise<BackupEntry> =>
  withFallback(
    () => apiFetch<BackupEntry>('/backups/create', { method: 'POST', body: JSON.stringify({ provider, reason }) }),
    () => demoApi.createBackup(provider, reason),
  );

export const previewBackup = (provider: BackupProvider, filename: string, limit = 10): Promise<BackupPreview> =>
  withFallback(
    () => apiFetch<BackupPreview>(`/backups/${encodeURIComponent(provider)}/${encodeURIComponent(filename)}/preview?limit=${limit}`),
    () => demoApi.previewBackup(provider, filename),
  );

export const restoreBackup = (req: RestoreBackupRequest | string): Promise<RestoreBackupResponse> => {
  const payload: RestoreBackupRequest = typeof req === 'string'
    ? { provider: 'unified', filename: req, mode: 'local_only' }
    : req;
  return withFallback(() => apiFetch<RestoreBackupResponse>('/backups/restore', { method: 'POST', body: JSON.stringify(payload) }), () => demoApi.restoreBackup(payload));
};

export const deleteBackup = (provider: BackupProvider, filename: string): Promise<{ status: string; provider: BackupProvider; filename: string }> =>
  withFallback(() => apiFetch<{ status: string; provider: BackupProvider; filename: string }>(`/backups/${encodeURIComponent(provider)}/${encodeURIComponent(filename)}`, { method: 'DELETE' }), () => demoApi.deleteBackup(provider, filename));

export const getBackupSettings = (): Promise<BackupSettings> =>
  withFallback(() => apiFetch<BackupSettings>('/backups/settings'), demoApi.getBackupSettings);

export const updateBackupSettings = (settings: BackupSettings): Promise<BackupSettings> =>
  withFallback(
    () => apiFetch<BackupSettings>('/backups/settings', { method: 'PUT', body: JSON.stringify(settings) }),
    () => demoApi.updateBackupSettings(settings),
  );

export const importContactsFile = (filename: string, content: string): Promise<ImportContactsResponse> =>
  withFallback(() => apiFetch<ImportContactsResponse>('/contacts/import', {
    method: 'POST', body: JSON.stringify({ filename, content }),
  }), () => demoApi.importContactsFile(filename, content));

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
  }, demoApi.getActivity);

export const getSyncLogs = (limit = 100, level?: string): Promise<SyncLogEntry[]> => {
  const qs = new URLSearchParams({ limit: String(limit) });
  if (level) qs.set('level', level);
  return withFallback(
    () => apiFetch<SyncLogEntry[]>(`/logs?${qs.toString()}`),
    () => demoApi.getActivity()
      .map((ev): SyncLogEntry => ({ timestamp: ev.timestamp, level: 'INFO', provider: 'system', action: ev.action || 'sync_complete', message: ev.detail }))
      .filter((entry) => !level || entry.level === level.toUpperCase()).slice(0, limit),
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
