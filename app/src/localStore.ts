import {
  AccountConfig, AccountTestResult, ActivityEvent, AddressEntry, ApplyHygieneFixResponse, BackupEntry, BackupPreview,
  BackupProvider, BackupReason, BackupSettings, CanonicalContact, ContactGroup, CreateGroupRequest,
  DuplicateCluster, EmailEntry, HygieneIssue, IgnoreDuplicateResponse, ImportContactsResponse, MergeExactResponse,
  OAuthStartResponse, OAuthStatusResponse, ParsedContactPatch, PhoneEntry, ProviderId, RestoreBackupRequest,
  RestoreBackupResponse, SmartFilter, SyncResponse, TrashedContact, UpdateGroupRequest,
} from './types';
import { buildContactsVcf } from './exportUtils';
import { DEMO_CONTACTS, DEMO_GROUPS } from './demoData';
import { extractSignatureLocally } from './signatureParser';

const KEYS = {
  contacts: 'contactscraft.local.contacts',
  groups: 'contactscraft.local.groups',
  filters: 'contactscraft.local.smart_filters',
  backups: 'contactscraft.local.backups',
  snapshots: 'contactscraft.local.backup_snapshots',
  backupSettings: 'contactscraft.local.backup_settings',
  activity: 'contactscraft.local.activity',
  ignoredDups: 'contactscraft.local.ignored_dups',
  trash: 'contactscraft.local.trash',
} as const;

const readJson = <T>(key: string, fallback: T): T => {
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return structuredClone(fallback);
    return JSON.parse(raw) as T;
  } catch {
    return structuredClone(fallback);
  }
};

const writeJson = <T>(key: string, value: T): void => {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* ignore storage quota errors */
  }
};

const DEFAULT_BACKUP_SETTINGS: BackupSettings = {
  retention_count: 30,
  auto_backup_before_sync: true,
  backup_dir: 'Browser Local Storage',
};

const isDemoMode = (): boolean => {
  try {
    return typeof window !== 'undefined' && new URLSearchParams(window.location.search).get('demo') === '1';
  } catch {
    return false;
  }
};

let contactsCache: CanonicalContact[] = isDemoMode()
  ? structuredClone(DEMO_CONTACTS)
  : readJson<CanonicalContact[]>(KEYS.contacts, []);
let groupsCache: ContactGroup[] = isDemoMode()
  ? structuredClone(DEMO_GROUPS)
  : readJson<ContactGroup[]>(KEYS.groups, []);
let filtersCache: SmartFilter[] = readJson<SmartFilter[]>(KEYS.filters, []);
let backupsCache: BackupEntry[] = readJson<BackupEntry[]>(KEYS.backups, []);
let snapshotsCache: Record<string, CanonicalContact[]> = readJson<Record<string, CanonicalContact[]>>(KEYS.snapshots, {});
let settingsCache: BackupSettings = readJson<BackupSettings>(KEYS.backupSettings, DEFAULT_BACKUP_SETTINGS);
let activityCache: ActivityEvent[] = readJson<ActivityEvent[]>(KEYS.activity, []);
let ignoredDupKeys: Set<string> = new Set(readJson<string[]>(KEYS.ignoredDups, []));
interface LocalTrashRecord {
  contact: CanonicalContact;
  deleted_at: string;
}
let trashCache: LocalTrashRecord[] = readJson<LocalTrashRecord[]>(KEYS.trash, []);
const saveTrash = () => writeJson(KEYS.trash, trashCache);

const saveContacts = () => writeJson(KEYS.contacts, contactsCache);
const saveGroups = () => writeJson(KEYS.groups, groupsCache);
const saveFilters = () => writeJson(KEYS.filters, filtersCache);
const saveBackups = () => {
  writeJson(KEYS.backups, backupsCache);
  writeJson(KEYS.snapshots, snapshotsCache);
};
const saveActivity = () => writeJson(KEYS.activity, activityCache);

const pushActivity = (action: string, detail: string, count?: number) => {
  activityCache = [
    { id: crypto.randomUUID(), timestamp: new Date().toISOString(), action, detail, count },
    ...activityCache,
  ].slice(0, 60);
  saveActivity();
};

const BRIDGE_REQUIRED_MSG =
  'Local bridge is offline. Start the ContactsCraft Bridge (http://127.0.0.1:8765) to sync with macOS Contacts, iCloud, Google, or Microsoft 365.';

const filterByProvider = (contacts: CanonicalContact[], provider: BackupProvider): CanonicalContact[] =>
  provider === 'unified'
    ? contacts
    : contacts.filter((c) => Boolean(c.source_accounts?.[provider] || c.links?.[provider]));

const makeBackupFilename = (provider: BackupProvider, reason: BackupReason, date = new Date()): string => {
  const stamp = date.toISOString().replace(/[-:]/g, '').replace(/\.\d+Z$/, '').replace('T', '-');
  return `${provider}_${stamp}_${reason}.vcf`;
};

const pruneProviderBackups = (provider: BackupProvider) => {
  const kept = backupsCache
    .filter((b) => b.provider === provider)
    .sort((a, b) => b.created_at.localeCompare(a.created_at))
    .slice(0, Math.max(1, settingsCache.retention_count));
  const keptIds = new Set(kept.map((b) => b.id));
  const nextSnapshots: Record<string, CanonicalContact[]> = {};
  backupsCache = backupsCache.filter((b) => {
    const keep = b.provider !== provider || keptIds.has(b.id);
    if (keep && snapshotsCache[b.id]) nextSnapshots[b.id] = snapshotsCache[b.id];
    return keep;
  });
  snapshotsCache = nextSnapshots;
};

const createSnapshot = (provider: BackupProvider, reason: BackupReason): BackupEntry => {
  const scoped = filterByProvider(contactsCache, provider);
  const filename = makeBackupFilename(provider, reason);
  const id = `${provider}:${filename}`;
  const vcf = buildContactsVcf(scoped);
  const entry: BackupEntry = {
    id,
    provider,
    reason,
    filename,
    path: `Local Storage/${provider}/${filename}`,
    created_at: new Date().toISOString(),
    contact_count: scoped.length,
    size_bytes: new Blob([vcf]).size,
  };
  snapshotsCache = { ...snapshotsCache, [id]: structuredClone(scoped) };
  backupsCache = [entry, ...backupsCache];
  pruneProviderBackups(provider);
  saveBackups();
  pushActivity('backup', `Saved ${provider} snapshot (${filename})`, scoped.length);
  return structuredClone(entry);
};

const normalizePhone = (raw: string): string => {
  const digits = raw.replace(/\D/g, '');
  if (digits.length >= 10) return digits.slice(-10);
  return digits;
};

const normalizeEmail = (raw: string): string => raw.trim().toLowerCase();

const normalizeName = (c: CanonicalContact): string =>
  `${(c.first_name ?? '').trim()} ${(c.last_name ?? '').trim()}`.trim().toLowerCase();

const computeDuplicates = (): DuplicateCluster[] => {
  const n = contactsCache.length;
  if (n < 2) return [];

  const parent = Array.from({ length: n }, (_, i) => i);
  const reasons = new Map<string, string>();
  const find = (x: number): number => (parent[x] === x ? x : (parent[x] = find(parent[x])));
  const union = (a: number, b: number, reason: string) => {
    const ra = find(a);
    const rb = find(b);
    if (ra !== rb) parent[rb] = ra;
    const key = [a, b].sort((x, y) => x - y).join(':');
    if (!reasons.has(key)) reasons.set(key, reason);
  };

  const emailIdx = new Map<string, number>();
  const phoneIdx = new Map<string, number>();
  const nameIdx = new Map<string, number>();

  contactsCache.forEach((c, i) => {
    for (const e of c.emails ?? []) {
      const em = normalizeEmail(e.email);
      if (!em) continue;
      const prev = emailIdx.get(em);
      if (prev !== undefined) union(prev, i, `Matching email (${em})`);
      else emailIdx.set(em, i);
    }
    for (const p of c.phones ?? []) {
      const ph = normalizePhone(p.number);
      if (ph.length < 7) continue;
      const prev = phoneIdx.get(ph);
      if (prev !== undefined) union(prev, i, `Matching phone (${p.number.trim()})`);
      else phoneIdx.set(ph, i);
    }
    const nm = normalizeName(c);
    if (nm.length >= 3) {
      const prev = nameIdx.get(nm);
      if (prev !== undefined) union(prev, i, `Identical name (${c.first_name} ${c.last_name})`);
      else nameIdx.set(nm, i);
    }
  });

  const groupsMap = new Map<number, number[]>();
  for (let i = 0; i < n; i++) {
    const r = find(i);
    const list = groupsMap.get(r) ?? [];
    list.push(i);
    groupsMap.set(r, list);
  }

  const clusters: DuplicateCluster[] = [];
  for (const idxs of groupsMap.values()) {
    if (idxs.length < 2) continue;
    const ids = idxs.map((i) => contactsCache[i].id);
    const clusterKey = [...ids].sort().join('::');
    if (ignoredDupKeys.has(clusterKey)) continue;

    let reason = 'Matching contact details';
    for (let a = 0; a < idxs.length; a++) {
      for (let b = a + 1; b < idxs.length; b++) {
        const found = reasons.get([idxs[a], idxs[b]].sort((x, y) => x - y).join(':'));
        if (found) {
          reason = found;
          break;
        }
      }
    }
    const isExactSignal = reason.startsWith('Matching email') || reason.startsWith('Matching phone');
    clusters.push({
      cluster_id: `dup-${clusterKey}`,
      contacts: ids,
      confidence: isExactSignal ? 1.0 : 0.85,
      reason,
    });
  }
  return clusters;
};

const unescapeVcf = (val: string): string =>
  val.replace(/\\n/gi, '\n').replace(/\\;/g, ';').replace(/\\,/g, ',').replace(/\\\\/g, '\\');

const parseVcfContacts = (content: string): CanonicalContact[] => {
  const unfolded = content.replace(/\r?\n[ \t]/g, '');
  const blocks = unfolded.split(/BEGIN:VCARD/i).slice(1);
  const parsed: CanonicalContact[] = [];

  for (const block of blocks) {
    const body = block.split(/END:VCARD/i)[0] ?? '';
    const lines = body.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
    let first = '';
    let last = '';
    let fn = '';
    let company = '';
    let title = '';
    let notes = '';
    const emails: EmailEntry[] = [];
    const phones: PhoneEntry[] = [];
    const addresses: AddressEntry[] = [];
    const tags: string[] = [];

    for (const line of lines) {
      const colonIdx = line.indexOf(':');
      if (colonIdx === -1) continue;
      const rawKey = line.slice(0, colonIdx);
      const rawVal = line.slice(colonIdx + 1);
      const [propName, ...params] = rawKey.split(';');
      const prop = propName.toUpperCase();
      const paramStr = params.join(';').toUpperCase();
      const label = paramStr.includes('WORK')
        ? 'Work'
        : paramStr.includes('HOME')
          ? 'Home'
          : paramStr.includes('CELL') || paramStr.includes('MOBILE')
            ? 'Mobile'
            : 'Other';

      if (prop === 'N') {
        const parts = rawVal.split(';');
        last = unescapeVcf(parts[0] ?? '').trim();
        first = unescapeVcf(parts[1] ?? '').trim();
      } else if (prop === 'FN') {
        fn = unescapeVcf(rawVal).trim();
      } else if (prop === 'ORG') {
        company = unescapeVcf(rawVal.split(';')[0] ?? '').trim();
      } else if (prop === 'TITLE') {
        title = unescapeVcf(rawVal).trim();
      } else if (prop === 'EMAIL') {
        const email = unescapeVcf(rawVal).trim();
        if (email) emails.push({ label: label === 'Other' ? 'Work' : label, email });
      } else if (prop === 'TEL') {
        const number = unescapeVcf(rawVal).trim();
        if (number) phones.push({ label: label === 'Other' ? 'Mobile' : label, number });
      } else if (prop === 'ADR') {
        const parts = rawVal.split(';').map((p) => unescapeVcf(p).trim());
        const street = parts[2] || '';
        const city = parts[3] || '';
        const state = parts[4] || '';
        const zip = parts[5] || '';
        const country = parts[6] || '';
        const formatted = [street, city, state, zip, country].filter(Boolean).join(', ');
        if (formatted) addresses.push({ label: label === 'Other' ? 'Home' : label, street, city, state, zip, country, formatted });
      } else if (prop === 'NOTE') {
        notes = unescapeVcf(rawVal).trim();
      } else if (prop === 'CATEGORIES') {
        rawVal.split(',').map((t) => unescapeVcf(t).trim()).filter(Boolean).forEach((t) => tags.push(t));
      }
    }

    if (!first && !last && fn) {
      const parts = fn.split(/\s+/);
      first = parts[0] ?? '';
      last = parts.slice(1).join(' ');
    }
    if (!first && !last && !company && emails.length === 0 && phones.length === 0) continue;

    parsed.push({
      id: crypto.randomUUID(),
      first_name: first,
      last_name: last,
      company: company || null,
      title: title || null,
      emails,
      phones,
      addresses,
      groups: [],
      tags: Array.from(new Set(tags)),
      notes: notes || null,
      last_modified: Date.now() / 1000,
      source_accounts: {},
      links: {},
    });
  }
  return parsed;
};

const parseCsvRows = (content: string): string[][] => {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = '';
  let inQuotes = false;

  for (let i = 0; i < content.length; i++) {
    const ch = content[i];
    if (inQuotes) {
      if (ch === '"' && content[i + 1] === '"') {
        cell += '"';
        i++;
      } else if (ch === '"') {
        inQuotes = false;
      } else {
        cell += ch;
      }
    } else if (ch === '"') {
      inQuotes = true;
    } else if (ch === ',') {
      row.push(cell);
      cell = '';
    } else if (ch === '\r' || ch === '\n') {
      if (ch === '\r' && content[i + 1] === '\n') i++;
      row.push(cell);
      if (row.some((c) => c.trim().length > 0)) rows.push(row);
      row = [];
      cell = '';
    } else {
      cell += ch;
    }
  }
  row.push(cell);
  if (row.some((c) => c.trim().length > 0)) rows.push(row);
  return rows;
};

const CSV_HEADER_SIGNALS = [
  'first name', 'given name', 'last name', 'family name', 'surname',
  'full name', 'email address', 'e-mail', 'email', 'company', 'organization',
  'position', 'connected on',
];

const findCsvHeaderRowIndex = (rows: string[][]): number => {
  const scanLimit = Math.min(rows.length, 15);
  for (let i = 0; i < scanLimit; i++) {
    const normalized = rows[i].map((c) => c.trim().toLowerCase());
    if (normalized.length < 2) continue;
    const hits = normalized.filter((cell) =>
      CSV_HEADER_SIGNALS.some((sig) => cell === sig || cell.includes(sig)),
    ).length;
    if (hits >= 2) return i;
  }
  return 0;
};

const parseCsvContacts = (content: string): CanonicalContact[] => {
  const rows = parseCsvRows(content.replace(/^\uFEFF/, ''));
  if (rows.length < 2) return [];
  const headerIdx = findCsvHeaderRowIndex(rows);
  if (headerIdx >= rows.length - 1) return [];
  const headers = rows[headerIdx].map((h) => h.trim().toLowerCase());
  const findCol = (...candidates: string[]) => headers.findIndex((h) => candidates.some((c) => h === c || h.includes(c)));

  const iFirst = findCol('first name', 'given name', 'first');
  const iLast = findCol('last name', 'family name', 'last', 'surname');
  const iName = findCol('full name', 'name');
  const iCompany = findCol('company', 'organization', 'org');
  const iTitle = findCol('position', 'job title', 'title', 'role');
  const iEmails = findCol('email address', 'all emails', 'e-mail', 'email');
  const iPhones = findCol('all phones', 'phone', 'mobile', 'tel');
  const iTags = findCol('tags', 'categories', 'labels');
  const iNotes = findCol('notes', 'note');
  const iConnectedOn = findCol('connected on');

  const parsed: CanonicalContact[] = [];
  for (const r of rows.slice(headerIdx + 1)) {
    let first = iFirst >= 0 ? (r[iFirst] ?? '').trim() : '';
    let last = iLast >= 0 ? (r[iLast] ?? '').trim() : '';
    if (!first && !last && iName >= 0) {
      const full = (r[iName] ?? '').trim().split(/\s+/);
      first = full[0] ?? '';
      last = full.slice(1).join(' ');
    }
    const emailRaw = iEmails >= 0 ? (r[iEmails] ?? '') : '';
    const phoneRaw = iPhones >= 0 ? (r[iPhones] ?? '') : '';
    const emails: EmailEntry[] = emailRaw
      .split(/[;,]/)
      .map((e) => e.trim())
      .filter(Boolean)
      .map((email, idx) => ({ label: idx === 0 ? 'Work' : 'Other', email }));
    const phones: PhoneEntry[] = phoneRaw
      .split(/[;,]/)
      .map((p) => p.trim())
      .filter(Boolean)
      .map((number, idx) => ({ label: idx === 0 ? 'Mobile' : 'Work', number }));

    const company = iCompany >= 0 ? (r[iCompany] ?? '').trim() : '';
    const title = iTitle >= 0 ? (r[iTitle] ?? '').trim() : '';
    const connectedOn = iConnectedOn >= 0 ? (r[iConnectedOn] ?? '').trim() : '';
    const noteParts = [
      iNotes >= 0 ? (r[iNotes] ?? '').trim() : '',
      connectedOn ? `Connected on LinkedIn: ${connectedOn}` : '',
    ].filter(Boolean);
    const notes = noteParts.join('\n');
    const tags = iTags >= 0
      ? (r[iTags] ?? '').split(/[;,]/).map((t) => t.trim()).filter(Boolean)
      : [];
    if (connectedOn && !tags.some((t) => t.toLowerCase() === 'linkedin')) {
      tags.push('LinkedIn');
    }

    if (!first && !last && !company && emails.length === 0 && phones.length === 0) continue;

    parsed.push({
      id: crypto.randomUUID(),
      first_name: first,
      last_name: last,
      company: company || null,
      title: title || null,
      emails,
      phones,
      addresses: [],
      groups: [],
      tags,
      notes: notes || null,
      last_modified: Date.now() / 1000,
      source_accounts: {},
      links: {},
    });
  }
  return parsed;
};

export const parseSignatureLocally = (rawText: string, note = 'Parsed locally in browser.'): ParsedContactPatch =>
  extractSignatureLocally(rawText, { detected_emails: [], detected_phones: [], note });

export const localStore = {
  getContacts: (): CanonicalContact[] => structuredClone(contactsCache),

  createContact: (contact: CanonicalContact): CanonicalContact => {
    const created: CanonicalContact = {
      ...structuredClone(contact),
      id: contact.id || crypto.randomUUID(),
      etag: `local-${Date.now()}`,
      last_modified: Date.now() / 1000,
    };
    contactsCache = [created, ...contactsCache];
    saveContacts();
    pushActivity('create', `Created ${created.first_name} ${created.last_name}`.trim() || 'Created contact', 1);
    return structuredClone(created);
  },

  updateContact: (contactId: string, contact: CanonicalContact): CanonicalContact => {
    const updated: CanonicalContact = {
      ...structuredClone(contact),
      id: contactId,
      etag: `local-${Date.now()}`,
      last_modified: Date.now() / 1000,
    };
    const exists = contactsCache.some((c) => c.id === contactId);
    contactsCache = exists
      ? contactsCache.map((c) => (c.id === contactId ? updated : c))
      : [updated, ...contactsCache];
    saveContacts();
    pushActivity('update', `Updated ${updated.first_name} ${updated.last_name}`.trim() || 'Updated contact', 1);
    return structuredClone(updated);
  },

  uploadContactAvatar: (contactId: string, dataUrl: string): CanonicalContact => {
    const existing = contactsCache.find((c) => c.id === contactId);
    if (!existing) throw new Error('Contact not found');
    const updated: CanonicalContact = {
      ...existing,
      avatar_url: dataUrl,
      etag: `local-${Date.now()}`,
      last_modified: Date.now() / 1000,
    };
    contactsCache = contactsCache.map((c) => (c.id === contactId ? updated : c));
    saveContacts();
    pushActivity('update', `Updated photo for ${updated.first_name} ${updated.last_name}`.trim(), 1);
    return structuredClone(updated);
  },

  deleteContact: (contactId: string): { status: string } => {
    const target = contactsCache.find((c) => c.id === contactId);
    contactsCache = contactsCache.filter((c) => c.id !== contactId);
    saveContacts();
    groupsCache = groupsCache.map((g) => ({ ...g, members: g.members.filter((id) => id !== contactId) }));
    saveGroups();
    if (target) {
      trashCache = [{ contact: structuredClone(target), deleted_at: new Date().toISOString() }, ...trashCache];
      saveTrash();
      pushActivity('delete', `Deleted ${target.first_name} ${target.last_name}`.trim(), 1);
    }
    return { status: 'deleted' };
  },

  bulkDeleteContacts: (contactIds: string[]): { status: string; deleted_count: number } => {
    const idSet = new Set(contactIds);
    const targets = contactsCache.filter((c) => idSet.has(c.id));
    if (targets.length === 0) return { status: 'deleted', deleted_count: 0 };
    contactsCache = contactsCache.filter((c) => !idSet.has(c.id));
    saveContacts();
    groupsCache = groupsCache.map((g) => ({ ...g, members: g.members.filter((id) => !idSet.has(id)) }));
    saveGroups();
    const nowIso = new Date().toISOString();
    trashCache = [
      ...targets.map((target) => ({ contact: structuredClone(target), deleted_at: nowIso })),
      ...trashCache,
    ];
    saveTrash();
    pushActivity('delete', `Deleted ${targets.length} contact${targets.length === 1 ? '' : 's'}`, targets.length);
    return { status: 'deleted', deleted_count: targets.length };
  },

  getTrash: (): TrashedContact[] => {
    const now = Date.now();
    const maxMs = 90 * 86400 * 1000;
    trashCache = trashCache.filter((item) => now - new Date(item.deleted_at).getTime() <= maxMs);
    saveTrash();
    return trashCache.map((item) => {
      const ageDays = Math.max(0, Math.floor((now - new Date(item.deleted_at).getTime()) / 86400000));
      const c = item.contact;
      return {
        contact_id: c.id,
        display_name: `${c.first_name || ''} ${c.last_name || ''}`.trim() || c.company || 'Unnamed Contact',
        first_name: c.first_name || '',
        last_name: c.last_name || '',
        company: c.company ?? null,
        emails: c.emails.map((e) => e.email),
        phones: c.phones.map((p) => p.number),
        deleted_at: item.deleted_at,
        days_remaining: Math.max(0, 90 - ageDays),
      };
    });
  },

  restoreTrashContact: (contactId: string): CanonicalContact => {
    const idx = trashCache.findIndex((item) => item.contact.id === contactId);
    if (idx === -1) throw new Error('Trashed contact not found');
    const [entry] = trashCache.splice(idx, 1);
    saveTrash();
    const validGroupIds = new Set(groupsCache.map((g) => g.id));
    const restoredGroups = (entry.contact.groups ?? []).filter((gid) => validGroupIds.has(gid));
    const restored = { ...entry.contact, groups: restoredGroups, last_modified: Date.now() / 1000 };
    contactsCache = [restored, ...contactsCache];
    saveContacts();
    if (restoredGroups.length > 0) {
      const restoredGroupSet = new Set(restoredGroups);
      groupsCache = groupsCache.map((g) => (
        restoredGroupSet.has(g.id) && !g.members.includes(restored.id)
          ? { ...g, members: [...g.members, restored.id] }
          : g
      ));
      saveGroups();
    }
    pushActivity('restore', `Restored ${restored.first_name} ${restored.last_name}`.trim(), 1);
    return structuredClone(restored);
  },

  purgeTrashContact: (contactId: string): { status: string; removed_count: number } => {
    const before = trashCache.length;
    trashCache = trashCache.filter((item) => item.contact.id !== contactId);
    saveTrash();
    return { status: 'purged', removed_count: before - trashCache.length };
  },

  emptyTrash: (): { status: string; removed_count: number } => {
    const count = trashCache.length;
    trashCache = [];
    saveTrash();
    return { status: 'emptied', removed_count: count };
  },

  getGroups: (): ContactGroup[] => structuredClone(groupsCache),

  createGroup: (payload: CreateGroupRequest): ContactGroup => {
    const name = payload.name.trim();
    if (!name) throw new Error('Group name is required');
    const memberIds = Array.from(new Set(payload.member_ids ?? []));
    const created: ContactGroup = {
      id: crypto.randomUUID(),
      name,
      provider: payload.provider ?? 'all',
      members: memberIds,
    };
    groupsCache = [...groupsCache, created];
    saveGroups();
    if (memberIds.length > 0) {
      const idSet = new Set(memberIds);
      contactsCache = contactsCache.map((c) => (
        idSet.has(c.id) && !c.groups.includes(created.id)
          ? { ...c, groups: [...c.groups, created.id] }
          : c
      ));
      saveContacts();
    }
    pushActivity('group', `Created group "${name}"`, memberIds.length);
    return structuredClone(created);
  },

  updateGroup: (groupId: string, payload: UpdateGroupRequest): ContactGroup => {
    const existing = groupsCache.find((g) => g.id === groupId);
    if (!existing) throw new Error('Group not found');
    const nextName = payload.name !== undefined ? payload.name.trim() : existing.name;
    if (!nextName) throw new Error('Group name cannot be empty');
    const nextMembers = payload.member_ids !== undefined
      ? Array.from(new Set(payload.member_ids))
      : existing.members;
    const updated: ContactGroup = {
      ...existing,
      name: nextName,
      provider: payload.provider ?? existing.provider ?? 'all',
      members: nextMembers,
    };
    groupsCache = groupsCache.map((g) => (g.id === groupId ? updated : g));
    saveGroups();
    if (payload.member_ids !== undefined) {
      const idSet = new Set(nextMembers);
      contactsCache = contactsCache.map((c) => {
        const has = c.groups.includes(groupId);
        if (idSet.has(c.id) && !has) return { ...c, groups: [...c.groups, groupId] };
        if (!idSet.has(c.id) && has) return { ...c, groups: c.groups.filter((id) => id !== groupId) };
        return c;
      });
      saveContacts();
    }
    pushActivity('group', `Updated group "${nextName}"`, nextMembers.length);
    return structuredClone(updated);
  },

  deleteGroup: (groupId: string): { status: string; id: string } => {
    const removed = groupsCache.find((g) => g.id === groupId);
    groupsCache = groupsCache.filter((g) => g.id !== groupId);
    saveGroups();
    contactsCache = contactsCache.map((c) => (
      c.groups.includes(groupId) ? { ...c, groups: c.groups.filter((id) => id !== groupId) } : c
    ));
    saveContacts();
    if (removed) pushActivity('group', `Deleted group "${removed.name}"`, 1);
    return { status: 'deleted', id: groupId };
  },

  getSmartFilters: (): SmartFilter[] => structuredClone(filtersCache),

  createSmartFilter: (payload: SmartFilter): SmartFilter => {
    const name = payload.name.trim();
    if (!name) throw new Error('Smart filter name is required');
    const id = payload.id?.trim() || crypto.randomUUID();
    const saved: SmartFilter = { ...structuredClone(payload), id, name };
    const exists = filtersCache.some((f) => f.id === id);
    filtersCache = exists
      ? filtersCache.map((f) => (f.id === id ? saved : f))
      : [...filtersCache, saved];
    saveFilters();
    pushActivity('filter', `${exists ? 'Updated' : 'Created'} smart filter "${name}"`, saved.rules.length);
    return structuredClone(saved);
  },

  deleteSmartFilter: (filterId: string): { status: string; id: string } => {
    const removed = filtersCache.find((f) => f.id === filterId);
    filtersCache = filtersCache.filter((f) => f.id !== filterId);
    saveFilters();
    if (removed) pushActivity('filter', `Deleted smart filter "${removed.name}"`, 1);
    return { status: 'deleted', id: filterId };
  },

  bulkTagContacts: (contactIds: string[], groupId: string): { status: string; count: number } => {
    const idSet = new Set(contactIds);
    let count = 0;
    contactsCache = contactsCache.map((c) => {
      if (!idSet.has(c.id)) return c;
      count += 1;
      return c.groups.includes(groupId) ? c : { ...c, groups: [...c.groups, groupId] };
    });
    saveContacts();
    groupsCache = groupsCache.map((g) => (
      g.id === groupId ? { ...g, members: Array.from(new Set([...g.members, ...contactIds])) } : g
    ));
    saveGroups();
    pushActivity('group', `Added ${count} contacts to group`, count);
    return { status: 'tagged', count };
  },

  bulkUpdateContacts: (payload: {
    contact_ids: string[];
    company?: string | null;
    title?: string | null;
    profile?: 'shared' | 'work' | 'personal' | null;
    pinned?: boolean | null;
    notes?: string | null;
    notes_mode?: 'keep' | 'append' | 'replace' | 'clear';
    add_group_ids?: string[];
    remove_group_ids?: string[];
  }): { status: string; updated_count: number } => {
    const idSet = new Set(payload.contact_ids);
    if (idSet.size >= 2 && contactsCache.length > 0) createSnapshot('unified', 'manual');
    const addGids = payload.add_group_ids ?? [];
    const removeGidSet = new Set(payload.remove_group_ids ?? []);
    const nowTs = Date.now() / 1000;
    let updatedCount = 0;

    contactsCache = contactsCache.map((c) => {
      if (!idSet.has(c.id)) return c;
      let changed = false;
      const next = { ...c };

      if (payload.company !== undefined && payload.company !== null) {
        const val = payload.company.trim() || undefined;
        if (next.company !== val) {
          next.company = val;
          changed = true;
        }
      }
      if (payload.title !== undefined && payload.title !== null) {
        const val = payload.title.trim() || undefined;
        if (next.title !== val) {
          next.title = val;
          changed = true;
        }
      }
      if (payload.profile) {
        if (next.profile !== payload.profile) {
          next.profile = payload.profile;
          changed = true;
        }
      }
      if (payload.pinned !== undefined && payload.pinned !== null) {
        if (Boolean(next.pinned) !== payload.pinned) {
          next.pinned = payload.pinned;
          changed = true;
        }
      }
      if (payload.notes_mode === 'clear') {
        if (next.notes) {
          next.notes = undefined;
          changed = true;
        }
      } else if (payload.notes_mode === 'replace') {
        const val = (payload.notes ?? '').trim() || undefined;
        if (next.notes !== val) {
          next.notes = val;
          changed = true;
        }
      } else if (payload.notes_mode === 'append') {
        const addition = (payload.notes ?? '').trim();
        if (addition) {
          const existing = (next.notes ?? '').trim();
          next.notes = existing ? `${existing}\n${addition}` : addition;
          changed = true;
        }
      }
      if (addGids.length > 0 || removeGidSet.size > 0) {
        const prevGroups = next.groups ?? [];
        const nextGroups = prevGroups.filter((gid) => !removeGidSet.has(gid));
        for (const gid of addGids) {
          if (!nextGroups.includes(gid)) nextGroups.push(gid);
        }
        if (nextGroups.length !== prevGroups.length || nextGroups.some((g, i) => g !== prevGroups[i])) {
          next.groups = nextGroups;
          changed = true;
        }
      }
      if (!changed) return c;
      next.last_modified = nowTs;
      updatedCount += 1;
      return next;
    });

    if (addGids.length > 0 || removeGidSet.size > 0) {
      const addGidSet = new Set(addGids);
      groupsCache = groupsCache.map((g) => {
        let members = g.members;
        if (removeGidSet.has(g.id)) {
          members = members.filter((mid) => !idSet.has(mid));
        }
        if (addGidSet.has(g.id)) {
          members = Array.from(new Set([...members, ...payload.contact_ids]));
        }
        return members === g.members ? g : { ...g, members };
      });
      saveGroups();
    }

    if (updatedCount > 0) {
      saveContacts();
      pushActivity('details', `Bulk edited ${updatedCount} ${updatedCount === 1 ? 'contact' : 'contacts'}`, updatedCount);
    }
    return { status: 'updated', updated_count: updatedCount };
  },

  getDuplicates: (): DuplicateCluster[] => computeDuplicates(),

  mergeContacts: (clusterId: string, resolved?: CanonicalContact): CanonicalContact => {
    const cluster = computeDuplicates().find((d) => d.cluster_id === clusterId);
    const idsToDrop = new Set(cluster ? cluster.contacts : resolved ? [resolved.id] : []);
    if (contactsCache.length > 0) createSnapshot('unified', 'pre_merge');
    const primary = contactsCache.find((c) => idsToDrop.has(c.id)) ?? contactsCache[0];
    const merged: CanonicalContact = {
      ...(resolved ?? primary),
      id: resolved?.id || primary?.id || crypto.randomUUID(),
      last_modified: Date.now() / 1000,
    };
    contactsCache = [merged, ...contactsCache.filter((c) => !idsToDrop.has(c.id) && c.id !== merged.id)];
    saveContacts();
    pushActivity('merge', `Merged duplicate cluster into ${merged.first_name} ${merged.last_name}`.trim(), idsToDrop.size);
    return structuredClone(merged);
  },

  ignoreDuplicate: (contactIds: string[]): IgnoreDuplicateResponse => {
    ignoredDupKeys.add([...contactIds].sort().join('::'));
    writeJson(KEYS.ignoredDups, Array.from(ignoredDupKeys));
    return { status: 'ignored', contact_ids: contactIds, total_ignored_pairs: ignoredDupKeys.size };
  },

  mergeExactDuplicates: (): MergeExactResponse => {
    const exact = computeDuplicates().filter((d) => d.confidence >= 1);
    if (exact.length === 0) return { merged_clusters: 0, removed_contacts: 0, backup_filename: null };
    const snap = createSnapshot('unified', 'pre_merge');
    let removed = 0;
    for (const cluster of exact) {
      const members = cluster.contacts.map((id) => contactsCache.find((c) => c.id === id)).filter((c): c is CanonicalContact => Boolean(c));
      if (members.length < 2) continue;
      localStore.mergeContacts(cluster.cluster_id, members[0]);
      removed += members.length - 1;
    }
    return { merged_clusters: exact.length, removed_contacts: removed, backup_filename: snap.filename };
  },

  getHygieneFixes: (): HygieneIssue[] => {
    const issues: HygieneIssue[] = [];
    for (const c of contactsCache) {
      const fullName = `${c.first_name || ''} ${c.last_name || ''}`.trim();
      const displayName = fullName && fullName.toLowerCase() !== 'unknown' ? fullName : (c.company || 'Unnamed Contact');
      const seenE = new Set<string>();
      let dupE = 0;
      for (const e of c.emails) {
        const k = e.email.trim().toLowerCase();
        if (seenE.has(k)) dupE += 1;
        else seenE.add(k);
      }
      const seenP = new Set<string>();
      let dupP = 0;
      for (const p of c.phones) {
        const d = p.number.replace(/\D/g, '');
        const k = d.length >= 10 ? d.slice(-10) : d;
        if (k && seenP.has(k)) dupP += 1;
        else if (k) seenP.add(k);
      }
      if (dupE || dupP) {
        issues.push({
          contact_id: c.id,
          contact_name: displayName,
          issue_type: 'duplicate_fields',
          summary: `Repeated ${[dupE ? `${dupE} email(s)` : '', dupP ? `${dupP} phone(s)` : ''].filter(Boolean).join(' and ')}`,
          details: 'Remove redundant entries while keeping unique values.',
        });
      }
      if ((!fullName || fullName.toLowerCase() === 'unknown') && c.emails.length === 0 && c.phones.length === 0) {
        issues.push({
          contact_id: c.id,
          contact_name: displayName,
          issue_type: 'empty_stub',
          summary: 'Empty contact card with no name, email, or phone',
          details: 'Safe to remove if no longer needed.',
        });
      }
    }
    return issues;
  },

  applyHygieneFix: (payload: { contact_id?: string; issue_type?: string; fix_all?: boolean }): ApplyHygieneFixResponse => {
    let fixed = 0;
    let deleted = 0;
    if (payload.fix_all) {
      contactsCache = contactsCache.map((c) => {
        const seenE = new Set<string>();
        const emails = c.emails.filter((e) => {
          const k = e.email.trim().toLowerCase();
          if (seenE.has(k)) return false;
          seenE.add(k);
          return true;
        });
        const seenP = new Set<string>();
        const phones = c.phones.filter((p) => {
          const d = p.number.replace(/\D/g, '');
          const k = d.length >= 10 ? d.slice(-10) : d;
          if (k && seenP.has(k)) return false;
          if (k) seenP.add(k);
          return true;
        });
        if (emails.length !== c.emails.length || phones.length !== c.phones.length) {
          fixed += 1;
          return { ...c, emails, phones, last_modified: Date.now() / 1000 };
        }
        return c;
      });
    } else if (payload.contact_id && payload.issue_type === 'empty_stub') {
      const before = contactsCache.length;
      contactsCache = contactsCache.filter((c) => c.id !== payload.contact_id);
      deleted = before - contactsCache.length;
      if (deleted > 0) {
        groupsCache = groupsCache.map((g) => ({
          ...g,
          members: g.members.filter((id) => id !== payload.contact_id),
        }));
        saveGroups();
      }
    } else if (payload.contact_id && payload.issue_type === 'duplicate_fields') {
      contactsCache = contactsCache.map((c) => {
        if (c.id !== payload.contact_id) return c;
        const seenE = new Set<string>();
        const emails = c.emails.filter((e) => {
          const k = e.email.trim().toLowerCase();
          if (seenE.has(k)) return false;
          seenE.add(k);
          return true;
        });
        const seenP = new Set<string>();
        const phones = c.phones.filter((p) => {
          const d = p.number.replace(/\D/g, '');
          const k = d.length >= 10 ? d.slice(-10) : d;
          if (k && seenP.has(k)) return false;
          if (k) seenP.add(k);
          return true;
        });
        if (emails.length !== c.emails.length || phones.length !== c.phones.length) fixed += 1;
        return { ...c, emails, phones, last_modified: Date.now() / 1000 };
      });
    }
    if (fixed > 0 || deleted > 0) saveContacts();
    return { fixed_count: fixed, deleted_count: deleted };
  },

  triggerSync: (): SyncResponse => {
    throw new Error(BRIDGE_REQUIRED_MSG);
  },

  getAccounts: (): AccountConfig[] => [],

  testAccount: (_provider: ProviderId, _credentials: Record<string, unknown>): AccountTestResult => {
    throw new Error(BRIDGE_REQUIRED_MSG);
  },

  connectAccount: (_provider: ProviderId, _payload: Partial<AccountConfig>): AccountConfig => {
    throw new Error(BRIDGE_REQUIRED_MSG);
  },

  startAccountOAuth: (_provider: 'google' | 'm365'): OAuthStartResponse => {
    throw new Error(BRIDGE_REQUIRED_MSG);
  },

  getAccountOAuthStatus: (provider: 'google' | 'm365'): OAuthStatusResponse => ({
    provider,
    status: 'error',
    error: BRIDGE_REQUIRED_MSG,
  }),

  disconnectAccount: (_provider: ProviderId): { status: string } => ({ status: 'disconnected' }),

  getBackups: (provider?: BackupProvider): BackupEntry[] => {
    const items = provider ? backupsCache.filter((b) => b.provider === provider) : backupsCache;
    return structuredClone([...items].sort((a, b) => b.created_at.localeCompare(a.created_at)));
  },

  createBackup: (provider: BackupProvider, reason: BackupReason = 'manual'): BackupEntry =>
    createSnapshot(provider, reason),

  previewBackup: (provider: BackupProvider, filename: string): BackupPreview => {
    const entry = backupsCache.find((b) => b.provider === provider && b.filename === filename);
    if (!entry) throw new Error(`Backup not found: ${provider}/${filename}`);
    const snap = snapshotsCache[entry.id] ?? filterByProvider(contactsCache, provider);
    const sample_names = snap
      .slice(0, 10)
      .map((c) => `${c.first_name} ${c.last_name}`.trim() || c.emails[0]?.email || 'Unnamed');
    return { ...structuredClone(entry), sample_names };
  },

  restoreBackup: (req: RestoreBackupRequest): RestoreBackupResponse => {
    const id = `${req.provider}:${req.filename}`;
    const snap = snapshotsCache[id];
    if (!snap) throw new Error(`Snapshot data for ${req.filename} is unavailable.`);
    const safety = createSnapshot(req.provider, 'manual');
    if (req.provider === 'unified') {
      contactsCache = structuredClone(snap);
    } else {
      const snapIds = new Set(snap.map((c) => c.id));
      const keptOthers = contactsCache.filter(
        (c) => !c.source_accounts?.[req.provider] && !c.links?.[req.provider] && !snapIds.has(c.id),
      );
      contactsCache = [...structuredClone(snap), ...keptOthers];
    }
    saveContacts();
    pushActivity('restore', `Restored ${req.provider} snapshot ${req.filename}`, snap.length);
    return {
      status: 'restored',
      provider: req.provider,
      filename: req.filename,
      mode: req.mode,
      restored_count: snap.length,
      safety_backup: safety,
      sync_directions_updated: [],
    };
  },

  deleteBackup: (provider: BackupProvider, filename: string) => {
    const id = `${provider}:${filename}`;
    backupsCache = backupsCache.filter((b) => b.id !== id);
    const nextSnaps = { ...snapshotsCache };
    delete nextSnaps[id];
    snapshotsCache = nextSnaps;
    saveBackups();
    pushActivity('backup', `Deleted ${provider} backup (${filename})`, 1);
    return { status: 'deleted', provider, filename };
  },

  getBackupSettings: (): BackupSettings => structuredClone(settingsCache),

  updateBackupSettings: (settings: BackupSettings): BackupSettings => {
    settingsCache = {
      retention_count: Math.max(1, Math.min(500, Math.round(settings.retention_count || 30))),
      auto_backup_before_sync: Boolean(settings.auto_backup_before_sync),
      backup_dir: settings.backup_dir || 'Browser Local Storage',
    };
    writeJson(KEYS.backupSettings, settingsCache);
    (['unified', 'icloud', 'google', 'm365'] as BackupProvider[]).forEach(pruneProviderBackups);
    saveBackups();
    return structuredClone(settingsCache);
  },

  importContactsFile: (filename: string, content: string): ImportContactsResponse => {
    if (contactsCache.length > 0) createSnapshot('unified', 'pre_import');
    const isVcf = /\.vcf$/i.test(filename) || /BEGIN:VCARD/i.test(content);
    const parsed = isVcf ? parseVcfContacts(content) : parseCsvContacts(content);
    if (parsed.length === 0) {
      throw new Error('No valid contacts found in the selected file.');
    }

    const existingEmails = new Set(
      contactsCache.flatMap((c) => c.emails.map((e) => e.email.trim().toLowerCase()).filter(Boolean)),
    );
    const existingPhones = new Set(
      contactsCache.flatMap((c) => c.phones.map((p) => p.number.replace(/\D/g, '')).filter((d) => d.length >= 7)),
    );
    const existingNames = new Set(
      contactsCache.map((c) => `${c.first_name} ${c.last_name}`.trim().toLowerCase()).filter(Boolean),
    );

    const fresh: CanonicalContact[] = [];
    let skipped = 0;
    for (const candidate of parsed) {
      const candEmails = candidate.emails.map((e) => e.email.trim().toLowerCase()).filter(Boolean);
      const candPhones = candidate.phones.map((p) => p.number.replace(/\D/g, '')).filter((d) => d.length >= 7);
      const candName = `${candidate.first_name} ${candidate.last_name}`.trim().toLowerCase();

      const dupEmail = candEmails.some((e) => existingEmails.has(e));
      const dupPhone = candPhones.some((p) => existingPhones.has(p));
      const dupName = Boolean(candName) && existingNames.has(candName);

      if (dupEmail || dupPhone || dupName) {
        skipped += 1;
        continue;
      }
      candEmails.forEach((e) => existingEmails.add(e));
      candPhones.forEach((p) => existingPhones.add(p));
      if (candName) existingNames.add(candName);
      fresh.push(candidate);
    }

    contactsCache = [...fresh, ...contactsCache];
    saveContacts();
    pushActivity('import', `Imported ${fresh.length} contacts from ${filename}`, fresh.length);
    return { imported: fresh.length, skipped };
  },

  getActivity: (): ActivityEvent[] => structuredClone(activityCache),

  resetLocalWorkspace: (): void => {
    contactsCache = [];
    groupsCache = [];
    filtersCache = [];
    backupsCache = [];
    snapshotsCache = {};
    settingsCache = structuredClone(DEFAULT_BACKUP_SETTINGS);
    activityCache = [];
    trashCache = [];
    ignoredDupKeys = new Set();
    Object.values(KEYS).forEach((k) => {
      try { localStorage.removeItem(k); } catch { /* noop */ }
    });
  },
};
