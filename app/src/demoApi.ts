import {
  AccountConfig, AccountTestResult, ActivityEvent, BackupEntry, BackupPreview, BackupProvider,
  BackupReason, BackupSettings, CanonicalContact, ContactGroup, CreateGroupRequest, DuplicateCluster,
  IgnoreDuplicateResponse, ImportContactsResponse, OAuthStartResponse, OAuthStatusResponse,
  ParsedContactPatch, ProviderId,
  RestoreBackupRequest, RestoreBackupResponse, SmartFilter, SyncResponse, UpdateGroupRequest,
} from './types';
import { DEMO_ACCOUNTS, DEMO_CONTACTS } from './demoData';
import { demoBackupStore } from './demoBackups';
import { demoCollections } from './demoCollections';

let demoContacts: CanonicalContact[] = structuredClone(DEMO_CONTACTS);
let demoAccounts: AccountConfig[] = structuredClone(DEMO_ACCOUNTS);
const updateDemoContacts = (fn: (list: CanonicalContact[]) => CanonicalContact[]) => { demoContacts = fn(demoContacts); };
const demoIgnoredPairs = new Set<string>();
let demoActivity: ActivityEvent[] = [
  { id: 'act-1', timestamp: new Date(Date.now() - 18 * 60_000).toISOString(), action: 'sync', detail: 'Two-way sync completed across linked sources', count: DEMO_CONTACTS.length },
  { id: 'act-2', timestamp: new Date(Date.now() - 95 * 60_000).toISOString(), action: 'backup', detail: 'Saved automatic local .vcf snapshot before sync', count: DEMO_CONTACTS.length },
];

const pushActivity = (action: string, detail: string, count?: number) => {
  demoActivity = [{ id: crypto.randomUUID(), timestamp: new Date().toISOString(), action, detail, count }, ...demoActivity].slice(0, 50);
};

export const parseSignatureLocally = (rawText: string, note = 'Parsed locally in Demo Mode.'): ParsedContactPatch => {
  const email = rawText.match(/[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}/i)?.[0];
  const phone = rawText.match(/(?:\+?\d[\d\s().-]{7,}\d)/)?.[0];
  const lines = rawText.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  const [first_name = '', ...rest] = (lines[0] ?? '').split(/\s+/);
  const roleLine = lines[1] ?? '';
  const [title = '', company = ''] = roleLine.includes(' at ') ? roleLine.split(' at ') : [roleLine, lines[2] ?? ''];
  return {
    first_name, last_name: rest.join(' '), title: title.trim(), company: company.trim(),
    emails: email ? [{ label: 'Work', email }] : [],
    phones: phone ? [{ label: 'Mobile', number: phone.replace(/[^\d+]/g, '') }] : [],
    sourceNote: note,
  };
};

export const demoApi = {
  getContacts: (): CanonicalContact[] => structuredClone(demoContacts),
  createContact: (contact: CanonicalContact): CanonicalContact => {
    const next: CanonicalContact = { ...structuredClone(contact), id: contact.id || crypto.randomUUID(), etag: `demo-${Date.now()}` };
    demoContacts = [next, ...demoContacts];
    pushActivity('create', `Created ${next.first_name} ${next.last_name}`.trim(), 1);
    return structuredClone(next);
  },
  updateContact: (id: string, contact: CanonicalContact): CanonicalContact => {
    const updated: CanonicalContact = { ...structuredClone(contact), id, etag: `demo-${Date.now()}` };
    demoContacts = demoContacts.map((c) => (c.id === id ? updated : c));
    return structuredClone(updated);
  },
  uploadContactAvatar: (id: string, dataUrl: string): CanonicalContact => {
    const existing = demoContacts.find((c) => c.id === id);
    if (!existing) throw new Error('Contact not found');
    const updated: CanonicalContact = {
      ...structuredClone(existing),
      avatar_url: dataUrl,
      avatar_hash: `demo-${Date.now()}`,
      last_modified: Date.now() / 1000,
    };
    demoContacts = demoContacts.map((c) => (c.id === id ? updated : c));
    return structuredClone(updated);
  },
  deleteContact: (id: string) => { demoContacts = demoContacts.filter((c) => c.id !== id); return { status: 'deleted' }; },
  getGroups: (): ContactGroup[] => demoCollections.getGroups(),
  createGroup: (payload: CreateGroupRequest): ContactGroup =>
    demoCollections.createGroup(payload, updateDemoContacts, pushActivity),
  updateGroup: (groupId: string, payload: UpdateGroupRequest): ContactGroup =>
    demoCollections.updateGroup(groupId, payload, updateDemoContacts, pushActivity),
  deleteGroup: (groupId: string) =>
    demoCollections.deleteGroup(groupId, updateDemoContacts, pushActivity),
  getSmartFilters: (): SmartFilter[] => demoCollections.getSmartFilters(),
  createSmartFilter: (payload: SmartFilter): SmartFilter =>
    demoCollections.createSmartFilter(payload, pushActivity),
  deleteSmartFilter: (filterId: string) =>
    demoCollections.deleteSmartFilter(filterId, pushActivity),
  bulkTagContacts: (contactIds: string[], groupId: string) => {
    let count = 0;
    demoContacts = demoContacts.map((c) => {
      if (!contactIds.includes(c.id)) return c;
      count += 1;
      return c.groups.includes(groupId) ? c : { ...c, groups: [...c.groups, groupId] };
    });
    demoCollections.addMembersToGroup(groupId, contactIds);
    return { status: 'updated', count };
  },
  getDuplicates: (): DuplicateCluster[] => {
    const clusters: DuplicateCluster[] = [];
    const seen = new Set<string>();
    for (let i = 0; i < demoContacts.length; i++) {
      for (let j = i + 1; j < demoContacts.length; j++) {
        const a = demoContacts[i], b = demoContacts[j];
        const key = [a.id, b.id].sort().join('::');
        if (demoIgnoredPairs.has(key) || seen.has(key)) continue;
        const nA = `${a.first_name} ${a.last_name}`.trim().toLowerCase();
        const nB = `${b.first_name} ${b.last_name}`.trim().toLowerCase();
        const sharedPhone = a.phones.some((pa) => b.phones.some((pb) => pa.number === pb.number));
        const sharedEmail = a.emails.some((ea) => b.emails.some((eb) => ea.email.toLowerCase() === eb.email.toLowerCase()));
        if (sharedPhone || sharedEmail || (nA && nA === nB)) {
          seen.add(key);
          clusters.push({
            cluster_id: key, contacts: [a.id, b.id], confidence: sharedPhone || sharedEmail ? 0.99 : 0.92,
            reason: sharedPhone ? 'Matching E.164 phone' : sharedEmail ? 'Matching email address' : 'Similar full name',
          });
        }
      }
    }
    return clusters;
  },
  mergeContacts: (clusterId: string, resolved?: CanonicalContact): CanonicalContact => {
    const ids = clusterId.split('::');
    const idSet = new Set(ids);
    const base = resolved ?? demoContacts.find((c) => idSet.has(c.id)) ?? demoContacts[0];
    const saved: CanonicalContact = { ...structuredClone(base), id: base.id || ids[0], etag: `demo-merged-${Date.now()}` };
    demoContacts = [saved, ...demoContacts.filter((c) => !idSet.has(c.id))];
    pushActivity('merge', `Merged ${ids.length} duplicate records`, ids.length);
    return structuredClone(saved);
  },
  ignoreDuplicate: (contactIds: string[]): IgnoreDuplicateResponse => {
    demoIgnoredPairs.add([...contactIds].sort().join('::'));
    return { status: 'ignored', contact_ids: contactIds, total_ignored_pairs: demoIgnoredPairs.size };
  },
  triggerSync: (): SyncResponse => {
    pushActivity('sync', 'Demo sync completed across connected sources', demoContacts.length);
    return { status: 'demo_synced' };
  },
  getAccounts: (): AccountConfig[] => structuredClone(demoAccounts),
  testAccount: (provider: ProviderId, credentials: Record<string, unknown>): AccountTestResult => {
    if (provider === 'macos') {
      return {
        ok: true,
        provider: 'macos',
        detail: 'Demo mode: macOS Contacts accessible (iCloud, Google, Exchange, On My Mac).',
        containers: ['iCloud', 'Google', 'Exchange', 'On My Mac'],
        groups_count: 3,
      };
    }
    const ok = Object.values(credentials).some((v) => (typeof v === 'string' ? v.trim().length > 0 : Boolean(v)));
    return { ok, provider, detail: ok ? `Demo mode: ${provider} credentials look valid.` : 'Enter credentials before testing.' };
  },
  startAccountOAuth: (provider: 'google' | 'm365'): OAuthStartResponse => {
    demoApi.connectAccount(provider, {
      name: provider === 'google' ? 'Google People API' : 'Microsoft 365 Graph',
      enabled: true,
      sync_direction: 'two_way',
      credentials: { oauth_mode: 'browser_demo' },
    });
    return {
      ok: true,
      status: 'completed',
      provider,
      detail: `Demo mode: Signed in to ${provider === 'google' ? 'Google' : 'Microsoft 365'} via browser OAuth.`,
    };
  },
  getAccountOAuthStatus: (provider: 'google' | 'm365'): OAuthStatusResponse => ({
    provider,
    status: 'completed',
    detail: `Demo mode: ${provider} browser sign-in completed.`,
  }),
  connectAccount: (provider: ProviderId, payload: Partial<AccountConfig>): AccountConfig => {
    const existing = demoAccounts.find((a) => a.type === provider);
    const saved: AccountConfig = {
      id: existing?.id ?? provider, name: payload.name ?? existing?.name ?? provider.toUpperCase(),
      type: provider, enabled: payload.enabled ?? true,
      sync_direction: payload.sync_direction ?? existing?.sync_direction ?? 'two_way',
      credentials: payload.credentials ?? existing?.credentials ?? {}, last_error: null,
      stats: existing?.stats ?? { pulled: 0, pushed: 0, conflicts: 0 },
    };
    demoAccounts = existing ? demoAccounts.map((a) => (a.type === provider ? saved : a)) : [...demoAccounts, saved];
    pushActivity('account', `Updated ${saved.name} (${saved.enabled ? 'connected' : 'paused'})`, 1);
    return structuredClone(saved);
  },
  disconnectAccount: (provider: ProviderId) => {
    demoAccounts = demoAccounts.filter((a) => a.type !== provider);
    pushActivity('account', `Disconnected ${provider} source`, 1);
    return { status: 'disconnected' };
  },
  getBackups: (provider?: BackupProvider): BackupEntry[] => demoBackupStore.getBackups(provider),
  createBackup: (provider: BackupProvider, reason: BackupReason = 'manual'): BackupEntry =>
    demoBackupStore.createBackup(provider, reason, demoContacts, pushActivity),
  previewBackup: (provider: BackupProvider, filename: string): BackupPreview =>
    demoBackupStore.previewBackup(provider, filename, demoContacts),
  restoreBackup: (req: RestoreBackupRequest): RestoreBackupResponse =>
    demoBackupStore.restoreBackup(
      req,
      demoContacts,
      demoAccounts,
      () => { demoContacts = structuredClone(DEMO_CONTACTS); return demoContacts.length; },
      (providers) => {
        const updated: string[] = [];
        demoAccounts = demoAccounts.map((acc) => {
          if (providers.includes(acc.type)) { updated.push(acc.type); return { ...acc, sync_direction: 'pull_only' }; }
          return acc;
        });
        return updated;
      },
      pushActivity,
    ),
  deleteBackup: (provider: BackupProvider, filename: string) =>
    demoBackupStore.deleteBackup(provider, filename, pushActivity),
  getBackupSettings: (): BackupSettings => demoBackupStore.getSettings(),
  updateBackupSettings: (settings: BackupSettings): BackupSettings => demoBackupStore.updateSettings(settings),
  importContactsFile: (filename: string, content: string): ImportContactsResponse => {
    const lower = filename.toLowerCase();
    const lines = content.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
    const parsed: CanonicalContact[] = [];
    if (lower.endsWith('.vcf')) {
      for (const b of content.split(/END:VCARD/i).filter((x) => /BEGIN:VCARD/i.test(x))) {
        const fn = (b.match(/FN[^:]*:(.+)/i)?.[1] ?? '').trim();
        const email = (b.match(/EMAIL[^:]*:(.+)/i)?.[1] ?? '').trim();
        const tel = (b.match(/TEL[^:]*:(.+)/i)?.[1] ?? '').trim();
        const org = (b.match(/ORG[^:]*:(.+)/i)?.[1] ?? '').trim();
        if (!fn && !email && !tel) continue;
        const [first, ...rest] = (fn || email || 'Imported').split(/\s+/);
        parsed.push({ id: crypto.randomUUID(), first_name: first, last_name: rest.join(' '), company: org, title: '', emails: email ? [{ label: 'Work', email }] : [], phones: tel ? [{ label: 'Mobile', number: tel }] : [], addresses: [], groups: [], tags: ['Imported'], notes: '', source_accounts: {}, links: {} });
      }
    } else if (lower.endsWith('.csv') && lines.length > 1) {
      const headers = lines[0].split(',').map((h) => h.trim().toLowerCase());
      for (const row of lines.slice(1)) {
        const cols = row.split(',').map((c) => c.trim().replace(/^"|"$/g, ''));
        const pick = (k: string) => cols[headers.findIndex((h) => h.includes(k))] ?? '';
        const fn = pick('first') || pick('name'), email = pick('email');
        if (!fn && !email) continue;
        parsed.push({ id: crypto.randomUUID(), first_name: fn || 'Imported', last_name: pick('last'), company: pick('company') || pick('org'), title: pick('title'), emails: email ? [{ label: 'Work', email }] : [], phones: pick('phone') ? [{ label: 'Mobile', number: pick('phone') }] : [], addresses: [], groups: [], tags: ['Imported'], notes: '', source_accounts: {}, links: {} });
      }
    }
    const existingEmails = new Set(demoContacts.flatMap((c) => c.emails.map((e) => e.email.toLowerCase())));
    let imported = 0, skipped = 0;
    for (const c of parsed) {
      if (c.emails[0] && existingEmails.has(c.emails[0].email.toLowerCase())) { skipped += 1; continue; }
      demoContacts = [c, ...demoContacts]; imported += 1;
    }
    pushActivity('import', `Imported ${imported} contacts from ${filename}`, imported);
    return { imported, skipped };
  },
  getActivity: (): ActivityEvent[] => structuredClone(demoActivity),
};
