import { CanonicalContact, ContactGroup, ProviderId, SmartFilterRule } from './types';
import {
  getContactProviders,
  isMultiSourceContact,
  isSingleSourceContact,
  SourceFilterId,
} from './smartFilterUtils';
import {
  getContactAddressSummary,
  getContactCity,
  getContactCountry,
  getContactGroupEntries,
  getContactRegion,
  getContactUpdatedSearchText,
} from './tableColumns';

export type TextPresenceFilter = 'all' | 'present' | 'empty';
export type TextColumnKey =
  | 'name'
  | 'company'
  | 'email'
  | 'phone'
  | 'city'
  | 'region'
  | 'country'
  | 'address'
  | 'title'
  | 'birthday'
  | 'notes'
  | 'updated';
export type ColumnFilterKey = TextColumnKey | 'groups' | 'sources';
export type SourceMultiplicityFilter = 'any' | 'single' | 'multi';

export interface TextColumnFilter {
  presence: TextPresenceFilter;
  contains: string;
}

export interface GroupsColumnFilter {
  groupIds: string[];
  presence: TextPresenceFilter;
  contains: string;
}

export interface SourcesColumnFilter {
  providers: ProviderId[];
  multiplicity: SourceMultiplicityFilter;
}

export type ColumnFilters = Record<TextColumnKey, TextColumnFilter> & {
  groups: GroupsColumnFilter;
  sources: SourcesColumnFilter;
};

export const TEXT_COLUMN_KEYS: TextColumnKey[] = [
  'name',
  'company',
  'email',
  'phone',
  'city',
  'region',
  'country',
  'address',
  'title',
  'birthday',
  'notes',
  'updated',
];

export const TEXT_COLUMN_META: Record<TextColumnKey, { presentLabel: string; emptyLabel: string; placeholder: string }> = {
  name: { presentLabel: 'Has Name', emptyLabel: 'Missing Name', placeholder: 'Contains...' },
  company: { presentLabel: 'Has Company', emptyLabel: 'Missing Company', placeholder: 'Contains...' },
  email: { presentLabel: 'Has Email', emptyLabel: 'Missing Email', placeholder: 'Contains...' },
  phone: { presentLabel: 'Has Phone', emptyLabel: 'Missing Phone', placeholder: 'Contains...' },
  city: { presentLabel: 'Has City', emptyLabel: 'Missing City', placeholder: 'e.g. Calgary, San Diego...' },
  region: { presentLabel: 'Has State', emptyLabel: 'Missing State', placeholder: 'e.g. AB, CA, Ontario...' },
  country: { presentLabel: 'Has Country', emptyLabel: 'Missing Country', placeholder: 'e.g. Canada, USA...' },
  address: { presentLabel: 'Has Address', emptyLabel: 'Missing Address', placeholder: 'Street, city, or postal...' },
  title: { presentLabel: 'Has Title', emptyLabel: 'Missing Title', placeholder: 'Contains...' },
  birthday: { presentLabel: 'Has Birthday', emptyLabel: 'Missing Birthday', placeholder: 'e.g. 1990 or 05-14...' },
  notes: { presentLabel: 'Has Notes', emptyLabel: 'Missing Notes', placeholder: 'Contains...' },
  updated: { presentLabel: 'Has Date', emptyLabel: 'Missing Date', placeholder: 'e.g. 2026, Dec, ago...' },
};

export const PROVIDER_FILTER_LIST: { id: ProviderId; label: string }[] = [
  { id: 'google', label: 'Google' },
  { id: 'm365', label: 'Microsoft 365' },
  { id: 'icloud', label: 'iCloud' },
  { id: 'macos', label: 'macOS (Local)' },
];

export const EMPTY_TEXT_FILTER: TextColumnFilter = { presence: 'all', contains: '' };
export const EMPTY_GROUPS_FILTER: GroupsColumnFilter = { groupIds: [], presence: 'all', contains: '' };
export const EMPTY_SOURCES_FILTER: SourcesColumnFilter = { providers: [], multiplicity: 'any' };

export const createEmptyColumnFilters = (): ColumnFilters => ({
  name: { ...EMPTY_TEXT_FILTER },
  company: { ...EMPTY_TEXT_FILTER },
  email: { ...EMPTY_TEXT_FILTER },
  phone: { ...EMPTY_TEXT_FILTER },
  city: { ...EMPTY_TEXT_FILTER },
  region: { ...EMPTY_TEXT_FILTER },
  country: { ...EMPTY_TEXT_FILTER },
  address: { ...EMPTY_TEXT_FILTER },
  title: { ...EMPTY_TEXT_FILTER },
  birthday: { ...EMPTY_TEXT_FILTER },
  notes: { ...EMPTY_TEXT_FILTER },
  updated: { ...EMPTY_TEXT_FILTER },
  groups: { groupIds: [], presence: 'all', contains: '' },
  sources: { providers: [], multiplicity: 'any' },
});

export const isTextColumnFilterActive = (f: TextColumnFilter): boolean =>
  f.presence !== 'all' || f.contains.trim().length > 0;

export const isGroupsColumnFilterActive = (f: GroupsColumnFilter): boolean =>
  f.groupIds.length > 0 || f.presence !== 'all' || f.contains.trim().length > 0;

export const isSourcesColumnFilterActive = (f: SourcesColumnFilter): boolean =>
  f.providers.length > 0 || f.multiplicity !== 'any';

export const isColumnFilterActive = (filters: ColumnFilters, key: ColumnFilterKey): boolean => {
  if (key === 'sources') return isSourcesColumnFilterActive(filters.sources);
  if (key === 'groups') return isGroupsColumnFilterActive(filters.groups);
  return isTextColumnFilterActive(filters[key]);
};

export const countActiveColumnFilters = (filters: ColumnFilters): number =>
  TEXT_COLUMN_KEYS.filter((k) => isTextColumnFilterActive(filters[k])).length
  + (isGroupsColumnFilterActive(filters.groups) ? 1 : 0)
  + (isSourcesColumnFilterActive(filters.sources) ? 1 : 0);

export const hasActiveColumnFilters = (filters: ColumnFilters): boolean =>
  countActiveColumnFilters(filters) > 0;

export const sourcesFilterFromSidebar = (source: SourceFilterId): SourcesColumnFilter => {
  if (!source) return { providers: [], multiplicity: 'any' };
  if (source === 'single_source') return { providers: [], multiplicity: 'single' };
  return { providers: [source], multiplicity: 'any' };
};

export const sidebarSourceFromColumnFilter = (sources: SourcesColumnFilter): SourceFilterId => {
  if (sources.providers.length === 1 && sources.multiplicity === 'any') return sources.providers[0];
  if (sources.providers.length === 0 && sources.multiplicity === 'single') return 'single_source';
  return '';
};

const getTextValuesForColumn = (contact: CanonicalContact, key: TextColumnKey): string[] => {
  switch (key) {
    case 'name': {
      const full = `${contact.first_name ?? ''} ${contact.last_name ?? ''}`.trim();
      return full ? [full] : [];
    }
    case 'company':
      return (contact.company ?? '').trim() ? [(contact.company ?? '').trim()] : [];
    case 'email':
      return (contact.emails ?? []).map((e) => e.email.trim()).filter(Boolean);
    case 'phone':
      return (contact.phones ?? []).map((p) => p.number.trim()).filter(Boolean);
    case 'city': {
      const val = getContactCity(contact);
      return val ? [val] : [];
    }
    case 'region': {
      const val = getContactRegion(contact);
      return val ? [val] : [];
    }
    case 'country': {
      const val = getContactCountry(contact);
      return val ? [val] : [];
    }
    case 'address': {
      const val = getContactAddressSummary(contact);
      return val ? [val] : [];
    }
    case 'title':
      return (contact.title ?? '').trim() ? [(contact.title ?? '').trim()] : [];
    case 'birthday':
      return (contact.birthday ?? '').trim() ? [(contact.birthday ?? '').trim()] : [];
    case 'notes':
      return (contact.notes ?? '').trim() ? [(contact.notes ?? '').trim()] : [];
    case 'updated': {
      const val = getContactUpdatedSearchText(contact);
      return val ? [val] : [];
    }
  }
};

export const matchesTextColumnFilter = (
  contact: CanonicalContact,
  key: TextColumnKey,
  filter: TextColumnFilter,
): boolean => {
  if (!isTextColumnFilterActive(filter)) return true;
  const values = getTextValuesForColumn(contact, key);
  if (filter.presence === 'empty') return values.length === 0;
  if (filter.presence === 'present' && values.length === 0) return false;
  const needle = filter.contains.trim().toLowerCase();
  return needle ? values.some((v) => v.toLowerCase().includes(needle)) : true;
};

export const matchesGroupsColumnFilter = (
  contact: CanonicalContact,
  filter: GroupsColumnFilter,
  groups: ContactGroup[] = [],
): boolean => {
  if (!isGroupsColumnFilterActive(filter)) return true;
  const entries = getContactGroupEntries(contact, groups);
  if (filter.presence === 'empty') return entries.length === 0;
  if (filter.presence === 'present' && entries.length === 0) return false;
  if (filter.groupIds.length > 0) {
    const entryIds = new Set(entries.map((e) => e.id));
    const entryNames = new Set(entries.map((e) => e.name.toLowerCase()));
    const hasGroup = filter.groupIds.some((gid) => {
      if (entryIds.has(gid)) return true;
      const g = groups.find((grp) => grp.id === gid);
      return g ? entryNames.has(g.name.trim().toLowerCase()) : entryNames.has(gid.toLowerCase());
    });
    if (!hasGroup) return false;
  }
  const needle = filter.contains.trim().toLowerCase();
  return needle ? entries.some((e) => e.name.toLowerCase().includes(needle)) : true;
};

export const matchesSourcesColumnFilter = (
  contact: CanonicalContact,
  filter: SourcesColumnFilter,
  directICloudEnabled = false,
): boolean => {
  if (!isSourcesColumnFilterActive(filter)) return true;
  if (filter.providers.length > 0) {
    const providers = getContactProviders(contact);
    const hasMatch = filter.providers.some(
      (p) => providers.includes(p) || Boolean(contact.source_accounts?.[p] || contact.links?.[p]),
    );
    if (!hasMatch) return false;
  }
  if (filter.multiplicity === 'single' && !isSingleSourceContact(contact, directICloudEnabled)) return false;
  if (filter.multiplicity === 'multi' && !isMultiSourceContact(contact, directICloudEnabled)) return false;
  return true;
};

export const matchesColumnFilters = (
  contact: CanonicalContact,
  filters: ColumnFilters | undefined,
  directICloudEnabled = false,
  groups: ContactGroup[] = [],
): boolean => {
  if (!filters) return true;
  for (const key of TEXT_COLUMN_KEYS) {
    if (!matchesTextColumnFilter(contact, key, filters[key])) return false;
  }
  if (!matchesGroupsColumnFilter(contact, filters.groups, groups)) return false;
  return matchesSourcesColumnFilter(contact, filters.sources, directICloudEnabled);
};

export const buildRulesFromColumnFilters = (
  filters: ColumnFilters | undefined,
  groups: ContactGroup[] = [],
): { rules: SmartFilterRule[]; suggestAnyMatch: boolean } => {
  if (!filters) return { rules: [], suggestAnyMatch: false };
  const rules: SmartFilterRule[] = [];

  for (const key of TEXT_COLUMN_KEYS) {
    const f = filters[key];
    const needle = f.contains.trim();
    if (f.presence === 'empty') rules.push({ field: key, operator: 'is_empty', value: '' });
    else if (needle) rules.push({ field: key, operator: 'contains', value: needle });
    else if (f.presence === 'present') rules.push({ field: key, operator: 'is_not_empty', value: '' });
  }

  const gf = filters.groups;
  if (gf.presence === 'empty') {
    rules.push({ field: 'group', operator: 'is_empty', value: '' });
  } else {
    for (const gid of gf.groupIds) {
      const grp = groups.find((g) => g.id === gid);
      rules.push({ field: 'group', operator: 'is', value: grp?.name ?? gid });
    }
    if (gf.contains.trim()) rules.push({ field: 'group', operator: 'contains', value: gf.contains.trim() });
    else if (gf.presence === 'present' && gf.groupIds.length === 0) {
      rules.push({ field: 'group', operator: 'is_not_empty', value: '' });
    }
  }

  for (const provider of filters.sources.providers) {
    rules.push({ field: 'provider', operator: 'is', value: provider });
  }
  if (filters.sources.multiplicity === 'single') rules.push({ field: 'provider', operator: 'is', value: 'single_source' });
  else if (filters.sources.multiplicity === 'multi') rules.push({ field: 'provider', operator: 'is', value: 'multi_source' });

  const onlyMultipleProviders =
    filters.sources.providers.length > 1
    && filters.sources.multiplicity === 'any'
    && rules.length === filters.sources.providers.length;
  const onlyMultipleGroups =
    gf.groupIds.length > 1
    && gf.presence === 'all'
    && !gf.contains.trim()
    && rules.length === gf.groupIds.length;

  return { rules, suggestAnyMatch: onlyMultipleProviders || onlyMultipleGroups };
};

const COLUMN_LABELS: Record<ColumnFilterKey, string> = {
  name: 'Name',
  company: 'Company',
  email: 'Email',
  phone: 'Phone',
  groups: 'Groups / Lists',
  city: 'City',
  region: 'State / Province',
  country: 'Country',
  address: 'Address',
  title: 'Job Title',
  birthday: 'Birthday',
  notes: 'Notes',
  updated: 'Last Updated',
  sources: 'Sources',
};

const PROVIDER_LABEL_MAP: Record<ProviderId, string> = {
  google: 'Google',
  m365: 'Microsoft 365',
  icloud: 'iCloud',
  macos: 'macOS (Local)',
};

export interface ActiveColumnFilterPill {
  key: ColumnFilterKey;
  label: string;
  summary: string;
}

export const describeActiveColumnFilters = (
  filters: ColumnFilters,
  groups: ContactGroup[] = [],
): ActiveColumnFilterPill[] => {
  const pills: ActiveColumnFilterPill[] = [];
  for (const key of TEXT_COLUMN_KEYS) {
    const f = filters[key];
    if (!isTextColumnFilterActive(f)) continue;
    const meta = TEXT_COLUMN_META[key];
    const parts: string[] = [];
    if (f.presence === 'empty') parts.push(meta.emptyLabel);
    else if (f.presence === 'present' && !f.contains.trim()) parts.push(meta.presentLabel);
    if (f.contains.trim()) parts.push(`"${f.contains.trim()}"`);
    pills.push({ key, label: COLUMN_LABELS[key], summary: parts.join(' · ') });
  }
  if (isGroupsColumnFilterActive(filters.groups)) {
    const gf = filters.groups;
    const parts: string[] = [];
    if (gf.presence === 'empty') parts.push('Ungrouped');
    else if (gf.presence === 'present' && gf.groupIds.length === 0 && !gf.contains.trim()) parts.push('In a group');
    if (gf.groupIds.length > 0) {
      parts.push(gf.groupIds.map((gid) => groups.find((g) => g.id === gid)?.name ?? gid).join(', '));
    }
    if (gf.contains.trim()) parts.push(`"${gf.contains.trim()}"`);
    pills.push({ key: 'groups', label: 'Groups / Lists', summary: parts.join(' · ') });
  }
  if (isSourcesColumnFilterActive(filters.sources)) {
    const parts: string[] = [];
    if (filters.sources.providers.length > 0) {
      parts.push(filters.sources.providers.map((p) => PROVIDER_LABEL_MAP[p]).join(', '));
    }
    if (filters.sources.multiplicity === 'single') parts.push('Single-Source');
    else if (filters.sources.multiplicity === 'multi') parts.push('Multi-Source');
    pills.push({ key: 'sources', label: 'Sources', summary: parts.join(' · ') });
  }
  return pills;
};
