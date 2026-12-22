import { CanonicalContact, ProviderId, SmartFilterRule } from './types';
import {
  getContactProviders,
  isMultiSourceContact,
  isSingleSourceContact,
  SourceFilterId,
} from './smartFilterUtils';

export type TextPresenceFilter = 'all' | 'present' | 'empty';
export type TextColumnKey = 'name' | 'company' | 'email' | 'phone';
export type ColumnFilterKey = TextColumnKey | 'sources';
export type SourceMultiplicityFilter = 'any' | 'single' | 'multi';

export interface TextColumnFilter {
  presence: TextPresenceFilter;
  contains: string;
}

export interface SourcesColumnFilter {
  providers: ProviderId[];
  multiplicity: SourceMultiplicityFilter;
}

export interface ColumnFilters {
  name: TextColumnFilter;
  company: TextColumnFilter;
  email: TextColumnFilter;
  phone: TextColumnFilter;
  sources: SourcesColumnFilter;
}

export const TEXT_COLUMN_KEYS: TextColumnKey[] = ['name', 'company', 'email', 'phone'];

export const PROVIDER_FILTER_LIST: { id: ProviderId; label: string }[] = [
  { id: 'google', label: 'Google' },
  { id: 'm365', label: 'Microsoft 365' },
  { id: 'icloud', label: 'iCloud' },
  { id: 'macos', label: 'macOS' },
];

export const EMPTY_TEXT_FILTER: TextColumnFilter = { presence: 'all', contains: '' };
export const EMPTY_SOURCES_FILTER: SourcesColumnFilter = { providers: [], multiplicity: 'any' };

export const createEmptyColumnFilters = (): ColumnFilters => ({
  name: { ...EMPTY_TEXT_FILTER },
  company: { ...EMPTY_TEXT_FILTER },
  email: { ...EMPTY_TEXT_FILTER },
  phone: { ...EMPTY_TEXT_FILTER },
  sources: { providers: [], multiplicity: 'any' },
});

export const isTextColumnFilterActive = (f: TextColumnFilter): boolean =>
  f.presence !== 'all' || f.contains.trim().length > 0;

export const isSourcesColumnFilterActive = (f: SourcesColumnFilter): boolean =>
  f.providers.length > 0 || f.multiplicity !== 'any';

export const isColumnFilterActive = (filters: ColumnFilters, key: ColumnFilterKey): boolean =>
  key === 'sources' ? isSourcesColumnFilterActive(filters.sources) : isTextColumnFilterActive(filters[key]);

export const countActiveColumnFilters = (filters: ColumnFilters): number =>
  TEXT_COLUMN_KEYS.filter((k) => isTextColumnFilterActive(filters[k])).length
  + (isSourcesColumnFilterActive(filters.sources) ? 1 : 0);

export const hasActiveColumnFilters = (filters: ColumnFilters): boolean =>
  countActiveColumnFilters(filters) > 0;

export const sourcesFilterFromSidebar = (source: SourceFilterId): SourcesColumnFilter => {
  if (!source) return { providers: [], multiplicity: 'any' };
  if (source === 'single_source') return { providers: [], multiplicity: 'single' };
  return { providers: [source], multiplicity: 'any' };
};

export const sidebarSourceFromColumnFilter = (sources: SourcesColumnFilter): SourceFilterId => {
  if (sources.providers.length === 1 && sources.multiplicity === 'any') {
    return sources.providers[0];
  }
  if (sources.providers.length === 0 && sources.multiplicity === 'single') {
    return 'single_source';
  }
  return '';
};

const getTextValuesForColumn = (contact: CanonicalContact, key: TextColumnKey): string[] => {
  switch (key) {
    case 'name': {
      const full = `${contact.first_name ?? ''} ${contact.last_name ?? ''}`.trim();
      return full ? [full] : [];
    }
    case 'company': {
      const val = (contact.company ?? '').trim();
      return val ? [val] : [];
    }
    case 'email':
      return (contact.emails ?? []).map((e) => e.email.trim()).filter(Boolean);
    case 'phone':
      return (contact.phones ?? []).map((p) => p.number.trim()).filter(Boolean);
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
  if (needle) {
    return values.some((v) => v.toLowerCase().includes(needle));
  }
  return true;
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
  if (filter.multiplicity === 'single' && !isSingleSourceContact(contact, directICloudEnabled)) {
    return false;
  }
  if (filter.multiplicity === 'multi' && !isMultiSourceContact(contact, directICloudEnabled)) {
    return false;
  }
  return true;
};

export const matchesColumnFilters = (
  contact: CanonicalContact,
  filters: ColumnFilters | undefined,
  directICloudEnabled = false,
): boolean => {
  if (!filters) return true;
  for (const key of TEXT_COLUMN_KEYS) {
    if (!matchesTextColumnFilter(contact, key, filters[key])) return false;
  }
  return matchesSourcesColumnFilter(contact, filters.sources, directICloudEnabled);
};

export const buildRulesFromColumnFilters = (
  filters: ColumnFilters | undefined,
): { rules: SmartFilterRule[]; suggestAnyMatch: boolean } => {
  if (!filters) return { rules: [], suggestAnyMatch: false };
  const rules: SmartFilterRule[] = [];

  for (const key of TEXT_COLUMN_KEYS) {
    const f = filters[key];
    const needle = f.contains.trim();
    if (f.presence === 'empty') {
      rules.push({ field: key, operator: 'is_empty', value: '' });
    } else if (needle) {
      rules.push({ field: key, operator: 'contains', value: needle });
    } else if (f.presence === 'present') {
      rules.push({ field: key, operator: 'is_not_empty', value: '' });
    }
  }

  for (const provider of filters.sources.providers) {
    rules.push({ field: 'provider', operator: 'is', value: provider });
  }
  if (filters.sources.multiplicity === 'single') {
    rules.push({ field: 'provider', operator: 'is', value: 'single_source' });
  } else if (filters.sources.multiplicity === 'multi') {
    rules.push({ field: 'provider', operator: 'is', value: 'multi_source' });
  }

  const onlyMultipleProviders =
    filters.sources.providers.length > 1
    && filters.sources.multiplicity === 'any'
    && rules.length === filters.sources.providers.length;

  return { rules, suggestAnyMatch: onlyMultipleProviders };
};

const COLUMN_LABELS: Record<ColumnFilterKey, string> = {
  name: 'Name',
  company: 'Company',
  email: 'Email',
  phone: 'Phone',
  sources: 'Sources',
};

const PROVIDER_LABEL_MAP: Record<ProviderId, string> = {
  google: 'Google',
  m365: 'Microsoft 365',
  icloud: 'iCloud',
  macos: 'macOS',
};

export interface ActiveColumnFilterPill {
  key: ColumnFilterKey;
  label: string;
  summary: string;
}

export const describeActiveColumnFilters = (filters: ColumnFilters): ActiveColumnFilterPill[] => {
  const pills: ActiveColumnFilterPill[] = [];
  for (const key of TEXT_COLUMN_KEYS) {
    const f = filters[key];
    if (!isTextColumnFilterActive(f)) continue;
    const parts: string[] = [];
    if (f.presence === 'empty') parts.push('Empty');
    else if (f.presence === 'present' && !f.contains.trim()) parts.push('Has value');
    if (f.contains.trim()) parts.push(`"${f.contains.trim()}"`);
    pills.push({ key, label: COLUMN_LABELS[key], summary: parts.join(' · ') });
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
