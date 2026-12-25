import { CanonicalContact, ContactGroup } from './types';
export {
  getContactAddressSummary,
  getContactCity,
  getContactCountry,
  getContactRegion,
  getPrimaryAddressParts,
} from './addressUtils';

export type ColumnId =
  | 'name'
  | 'company'
  | 'email'
  | 'phone'
  | 'groups'
  | 'city'
  | 'region'
  | 'country'
  | 'address'
  | 'title'
  | 'birthday'
  | 'notes'
  | 'updated'
  | 'sources';

export interface ColumnDefinition {
  id: ColumnId;
  label: string;
  locked?: boolean;
}

export const VISIBLE_COLUMNS_STORAGE_KEY = 'contactscraft.visibleColumns';

export const DEFAULT_VISIBLE_COLUMNS: ColumnId[] = [
  'name',
  'company',
  'email',
  'phone',
  'sources',
];

export const ALL_COLUMNS: ColumnDefinition[] = [
  { id: 'name', label: 'Name', locked: true },
  { id: 'company', label: 'Company' },
  { id: 'email', label: 'Email' },
  { id: 'phone', label: 'Phone' },
  { id: 'groups', label: 'Groups / Lists' },
  { id: 'city', label: 'City' },
  { id: 'region', label: 'State / Province' },
  { id: 'country', label: 'Country' },
  { id: 'address', label: 'Address' },
  { id: 'title', label: 'Job Title' },
  { id: 'birthday', label: 'Birthday' },
  { id: 'notes', label: 'Notes' },
  { id: 'updated', label: 'Last Updated' },
  { id: 'sources', label: 'Sources' },
];

export const TOGGLEABLE_COLUMNS: ColumnDefinition[] = ALL_COLUMNS.filter((col) => !col.locked);

const VALID_COLUMN_IDS = new Set<string>(ALL_COLUMNS.map((c) => c.id));
const CANONICAL_ORDER: ColumnId[] = ALL_COLUMNS.map((c) => c.id);

export const normalizeVisibleColumns = (raw: unknown): ColumnId[] => {
  if (!Array.isArray(raw)) return [...DEFAULT_VISIBLE_COLUMNS];
  const selected = new Set<ColumnId>(['name']);
  for (const item of raw) {
    if (typeof item === 'string' && VALID_COLUMN_IDS.has(item)) {
      selected.add(item as ColumnId);
    }
  }
  return CANONICAL_ORDER.filter((id) => selected.has(id));
};

export const loadVisibleColumns = (): ColumnId[] => {
  try {
    const raw = localStorage.getItem(VISIBLE_COLUMNS_STORAGE_KEY);
    if (!raw) return [...DEFAULT_VISIBLE_COLUMNS];
    return normalizeVisibleColumns(JSON.parse(raw));
  } catch {
    return [...DEFAULT_VISIBLE_COLUMNS];
  }
};

export const saveVisibleColumns = (columns: ColumnId[]): void => {
  try {
    localStorage.setItem(VISIBLE_COLUMNS_STORAGE_KEY, JSON.stringify(normalizeVisibleColumns(columns)));
  } catch {
    // Ignore storage quota or private-mode errors
  }
};

export const toggleVisibleColumn = (current: ColumnId[], col: ColumnId): ColumnId[] => {
  if (col === 'name') return normalizeVisibleColumns(current);
  const exists = current.includes(col);
  const next = exists ? current.filter((c) => c !== col) : [...current, col];
  return normalizeVisibleColumns(next);
};

export const areDefaultColumns = (columns: ColumnId[]): boolean => {
  const normalized = normalizeVisibleColumns(columns);
  return (
    normalized.length === DEFAULT_VISIBLE_COLUMNS.length
    && normalized.every((id, idx) => id === DEFAULT_VISIBLE_COLUMNS[idx])
  );
};

export interface ResolvedContactGroup {
  id: string;
  name: string;
}

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export const getContactGroupEntries = (
  contact: CanonicalContact,
  groups: ContactGroup[],
): ResolvedContactGroup[] => {
  const groupById = new Map<string, ContactGroup>();
  const groupByName = new Map<string, ContactGroup>();
  for (const g of groups) {
    groupById.set(g.id, g);
    groupByName.set(g.name.trim().toLowerCase(), g);
  }

  const seenKey = new Set<string>();
  const entries: ResolvedContactGroup[] = [];
  const addEntry = (id: string, name: string) => {
    const cleanName = name.trim();
    if (!cleanName) return;
    const key = cleanName.toLowerCase();
    if (seenKey.has(key)) return;
    seenKey.add(key);
    entries.push({ id, name: cleanName });
  };

  for (const rawId of [...(contact.groups ?? []), ...(contact.group_ids ?? [])]) {
    if (!rawId) continue;
    const matchById = groupById.get(rawId);
    if (matchById) {
      addEntry(matchById.id, matchById.name);
      continue;
    }
    const matchByName = groupByName.get(rawId.trim().toLowerCase());
    if (matchByName) {
      addEntry(matchByName.id, matchByName.name);
      continue;
    }
    if (!UUID_RE.test(rawId.trim())) {
      addEntry(rawId, rawId);
    }
  }

  for (const g of groups) {
    if (g.members?.includes(contact.id)) {
      addEntry(g.id, g.name);
    }
  }

  entries.sort((a, b) => a.name.localeCompare(b.name));
  return entries;
};

export const getContactUpdatedMs = (contact: CanonicalContact): number => {
  const raw = contact.updated_at ?? contact.last_modified;
  if (raw === null || raw === undefined || raw === '') return 0;
  if (typeof raw === 'number') {
    if (!Number.isFinite(raw) || raw <= 0) return 0;
    return raw < 1e12 ? Math.round(raw * 1000) : Math.round(raw);
  }
  const asNum = Number(raw);
  if (Number.isFinite(asNum) && asNum > 0) {
    return asNum < 1e12 ? Math.round(asNum * 1000) : Math.round(asNum);
  }
  const parsed = Date.parse(raw);
  return Number.isNaN(parsed) ? 0 : parsed;
};

export const formatCompactUpdated = (contact: CanonicalContact, nowMs = Date.now()): string => {
  const ts = getContactUpdatedMs(contact);
  if (!ts) return '';
  const diffSec = Math.floor((nowMs - ts) / 1000);
  if (diffSec >= 0 && diffSec < 60) return 'Just now';
  if (diffSec >= 60 && diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec >= 3600 && diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  if (diffSec >= 86400 && diffSec < 86400 * 7) return `${Math.floor(diffSec / 86400)}d ago`;
  const dt = new Date(ts);
  const nowYear = new Date(nowMs).getFullYear();
  return dt.toLocaleDateString(undefined, {
    month: 'short',
    day: 'numeric',
    ...(dt.getFullYear() !== nowYear ? { year: 'numeric' } : {}),
  });
};

export const formatFullUpdatedTooltip = (contact: CanonicalContact): string | undefined => {
  const ts = getContactUpdatedMs(contact);
  return ts ? new Date(ts).toLocaleString() : undefined;
};

export const getContactUpdatedSearchText = (contact: CanonicalContact): string => {
  const ts = getContactUpdatedMs(contact);
  if (!ts) return '';
  const dt = new Date(ts);
  const isoDay = dt.toISOString().slice(0, 10);
  const compact = formatCompactUpdated(contact);
  const full = dt.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
  return `${compact} ${isoDay} ${full}`;
};
