import {
  CanonicalContact, ContactGroup, ProviderId, SmartFilter, SmartFilterField, SmartFilterOperator, SmartFilterRule,
} from './types';
import type { ColumnFilters } from './columnFilterUtils';
import {
  buildRulesFromColumnFilters, isSourcesColumnFilterActive, matchesColumnFilters,
} from './columnFilterUtils';
import {
  getContactAddressSummary, getContactCity, getContactCountry, getContactRegion, getContactUpdatedSearchText,
} from './tableColumns';

export type SourceFilterId = '' | ProviderId | 'single_source';

export interface SourceFilterCounts {
  all: number;
  google: number;
  m365: number;
  icloud: number;
  macos: number;
  single_source: number;
}

const VALID_PROVIDERS = new Set<string>(['google', 'm365', 'icloud', 'macos']);

export function getContactProviders(contact: CanonicalContact): ProviderId[] {
  const seen = new Set<ProviderId>();
  for (const [key, link] of Object.entries(contact.links ?? {})) {
    const p = (link?.provider ?? key).toLowerCase();
    if (VALID_PROVIDERS.has(p)) seen.add(p as ProviderId);
  }
  for (const src of Object.keys(contact.source_accounts ?? {})) {
    const p = src.toLowerCase();
    if (VALID_PROVIDERS.has(p)) seen.add(p as ProviderId);
  }
  return Array.from(seen);
}

export function getEffectiveProviders(contact: CanonicalContact, directICloudEnabled = false): ProviderId[] {
  const providers = new Set<ProviderId>(getContactProviders(contact));
  if (!directICloudEnabled && providers.has('icloud') && providers.has('macos')) {
    providers.delete('macos');
  }
  return Array.from(providers);
}

export function isSingleSourceContact(contact: CanonicalContact, directICloudEnabled = false): boolean {
  return getEffectiveProviders(contact, directICloudEnabled).length === 1;
}

export function isMultiSourceContact(contact: CanonicalContact, directICloudEnabled = false): boolean {
  return getEffectiveProviders(contact, directICloudEnabled).length > 1;
}

export const computeSourceCounts = (
  contacts: CanonicalContact[],
  directICloudEnabled = false,
): SourceFilterCounts => {
  const counts: SourceFilterCounts = {
    all: contacts.length,
    google: 0,
    m365: 0,
    icloud: 0,
    macos: 0,
    single_source: 0,
  };
  for (const c of contacts) {
    for (const p of getContactProviders(c)) counts[p] += 1;
    if (isSingleSourceContact(c, directICloudEnabled)) counts.single_source += 1;
  }
  return counts;
};

export const SMART_FILTER_FIELDS: { value: SmartFilterField; label: string }[] = [
  { value: 'provider', label: 'Provider' },
  { value: 'group', label: 'Group / List' },
  { value: 'phone', label: 'Phone' },
  { value: 'email', label: 'Email' },
  { value: 'company', label: 'Company' },
  { value: 'city', label: 'City' },
  { value: 'region', label: 'State / Province' },
  { value: 'country', label: 'Country' },
  { value: 'address', label: 'Address' },
  { value: 'notes', label: 'Notes' },
  { value: 'name', label: 'Name' },
  { value: 'title', label: 'Job Title' },
  { value: 'birthday', label: 'Birthday' },
  { value: 'updated', label: 'Last Updated' },
  { value: 'pinned', label: 'Pinned' },
];

export const SMART_FILTER_OPERATORS: { value: SmartFilterOperator; label: string }[] = [
  { value: 'is', label: 'is' },
  { value: 'is_not', label: 'is not' },
  { value: 'contains', label: 'contains' },
  { value: 'is_empty', label: 'is missing' },
  { value: 'is_not_empty', label: 'is present' },
];

export const PROVIDER_CHOICES: { value: string; label: string }[] = [
  { value: 'google', label: 'Google' },
  { value: 'm365', label: 'Microsoft 365' },
  { value: 'icloud', label: 'iCloud' },
  { value: 'macos', label: 'macOS (Local)' },
  { value: 'single_source', label: 'Single-Source Only' },
  { value: 'multi_source', label: 'Multi-Source' },
];

export const operatorNeedsValue = (op: SmartFilterOperator): boolean =>
  op !== 'is_empty' && op !== 'is_not_empty';

const isTruthyString = (val: string): boolean => {
  const s = val.trim().toLowerCase();
  return s === 'true' || s === 'yes' || s === '1' || s === 'pinned';
};

const getFieldValues = (
  contact: CanonicalContact,
  field: SmartFilterField,
  groups: ContactGroup[],
): string[] => {
  const normalizedField: SmartFilterField = (field as string) === 'tag' ? 'group' : field;
  switch (normalizedField) {
    case 'provider': {
      const set = new Set<string>([
        ...getContactProviders(contact),
        ...Object.keys(contact.source_accounts ?? {}),
        ...Object.keys(contact.links ?? {}),
      ]);
      if (isSingleSourceContact(contact)) set.add('single_source');
      if (isMultiSourceContact(contact)) set.add('multi_source');
      return Array.from(set).filter(Boolean);
    }
    case 'group': {
      const groupById = new Map(groups.map((g) => [g.id, g.name]));
      const vals = new Set<string>();
      for (const gid of contact.groups ?? []) {
        vals.add(gid);
        const name = groupById.get(gid);
        if (name) vals.add(name);
      }
      for (const g of groups) {
        if (g.members?.includes(contact.id)) {
          vals.add(g.id);
          vals.add(g.name);
        }
      }
      return Array.from(vals).filter(Boolean);
    }
    case 'phone':
      return (contact.phones ?? []).map((p) => p.number.trim()).filter(Boolean);
    case 'email':
      return (contact.emails ?? []).map((e) => e.email.trim()).filter(Boolean);
    case 'company':
      return (contact.company ?? '').trim() ? [(contact.company ?? '').trim()] : [];
    case 'notes':
      return (contact.notes ?? '').trim() ? [(contact.notes ?? '').trim()] : [];
    case 'name': {
      const full = `${contact.first_name ?? ''} ${contact.last_name ?? ''}`.trim();
      return full ? [full] : [];
    }
    case 'title':
      return (contact.title ?? '').trim() ? [(contact.title ?? '').trim()] : [];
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
    case 'birthday':
      return (contact.birthday ?? '').trim() ? [(contact.birthday ?? '').trim()] : [];
    case 'updated': {
      const val = getContactUpdatedSearchText(contact);
      return val ? [val] : [];
    }
    case 'pinned':
      return contact.pinned ? ['true'] : [];
    default:
      return [];
  }
};

export function evaluateSmartFilterRule(
  contact: CanonicalContact,
  rule: SmartFilterRule,
  groups: ContactGroup[],
): boolean {
  const rawValues = getFieldValues(contact, rule.field, groups);
  const values = rawValues.map((v) => v.toLowerCase());
  const needle = (rule.value ?? '').trim().toLowerCase();

  if (rule.field === 'pinned') {
    const pinned = Boolean(contact.pinned);
    if (rule.operator === 'is_empty') return !pinned;
    if (rule.operator === 'is_not_empty') return pinned;
    const expected = isTruthyString(needle || 'true');
    if (rule.operator === 'is') return pinned === expected;
    if (rule.operator === 'is_not') return pinned !== expected;
    if (rule.operator === 'contains') return String(pinned).includes(needle);
    if (rule.operator === 'not_contains') return !String(pinned).includes(needle);
    return true;
  }

  switch (rule.operator) {
    case 'is_empty':
      return values.length === 0;
    case 'is_not_empty':
      return values.length > 0;
    case 'is':
      return needle ? values.some((v) => v === needle) : true;
    case 'is_not':
      return needle ? !values.some((v) => v === needle) : true;
    case 'contains':
      return needle ? values.some((v) => v.includes(needle)) : true;
    case 'not_contains':
      return needle ? !values.some((v) => v.includes(needle)) : true;
    default:
      return true;
  }
}

export function evaluateSmartFilter(
  contact: CanonicalContact,
  filter: Pick<SmartFilter, 'match_mode' | 'rules'>,
  groups: ContactGroup[],
): boolean {
  if (!filter.rules || filter.rules.length === 0) return true;
  if (filter.match_mode === 'any') {
    return filter.rules.some((rule) => evaluateSmartFilterRule(contact, rule, groups));
  }
  return filter.rules.every((rule) => evaluateSmartFilterRule(contact, rule, groups));
}

export function countMatchingContacts(
  contacts: CanonicalContact[],
  matchMode: 'all' | 'any',
  rules: SmartFilterRule[],
  groups: ContactGroup[],
): number {
  return contacts.filter((c) => evaluateSmartFilter(c, { match_mode: matchMode, rules }, groups)).length;
}

export function buildRulesFromActiveView(opts: {
  search: string;
  providerFilter: string;
  activeGroupId: string | null;
  smartFilter: string;
  groups: ContactGroup[];
  columnFilters?: ColumnFilters;
}): SmartFilterRule[] {
  const rules: SmartFilterRule[] = [];
  const seen = new Set<string>();
  const addRule = (rule: SmartFilterRule) => {
    const key = `${rule.field}|${rule.operator}|${rule.value.trim().toLowerCase()}`;
    if (seen.has(key)) return;
    seen.add(key);
    rules.push(rule);
  };

  const hasSourcesCol = opts.columnFilters ? isSourcesColumnFilterActive(opts.columnFilters.sources) : false;
  if (opts.providerFilter && !hasSourcesCol) {
    addRule({ field: 'provider', operator: 'is', value: opts.providerFilter });
  }
  if (opts.activeGroupId) {
    const grp = opts.groups.find((g) => g.id === opts.activeGroupId);
    addRule({ field: 'group', operator: 'is', value: grp?.name ?? opts.activeGroupId });
  }
  if (opts.smartFilter === 'pinned') addRule({ field: 'pinned', operator: 'is', value: 'true' });
  else if (opts.smartFilter === 'missing_phone') addRule({ field: 'phone', operator: 'is_empty', value: '' });
  else if (opts.smartFilter === 'missing_email') addRule({ field: 'email', operator: 'is_empty', value: '' });
  else if (opts.smartFilter === 'no_company') addRule({ field: 'company', operator: 'is_empty', value: '' });
  if (opts.search.trim()) addRule({ field: 'name', operator: 'contains', value: opts.search.trim() });
  if (opts.columnFilters) {
    for (const rule of buildRulesFromColumnFilters(opts.columnFilters, opts.groups).rules) {
      addRule(rule);
    }
  }
  return rules.length > 0 ? rules : [{ field: 'company', operator: 'contains', value: '' }];
}

export const computeHygieneCounts = (contacts: CanonicalContact[]) => ({
  pinned: contacts.filter((c) => Boolean(c.pinned)).length,
  missingPhone: contacts.filter((c) => !c.phones.some((p) => p.number.trim())).length,
  missingEmail: contacts.filter((c) => !c.emails.some((e) => e.email.trim())).length,
  noCompany: contacts.filter((c) => !(c.company ?? '').trim()).length,
});

export const computeCustomFilterCounts = (
  contacts: CanonicalContact[],
  filters: SmartFilter[],
  groups: ContactGroup[],
): Record<string, number> => {
  const counts: Record<string, number> = {};
  for (const sf of filters) counts[sf.id] = contacts.filter((c) => evaluateSmartFilter(c, sf, groups)).length;
  return counts;
};

export const computeGroupMemberCounts = (
  contacts: CanonicalContact[],
  groups: ContactGroup[],
): Record<string, number> => {
  const counts: Record<string, number> = {};
  for (const g of groups) {
    counts[g.id] = contacts.filter((c) => c.groups.includes(g.id) || g.members.includes(c.id)).length;
  }
  return counts;
};

export const filterContactsView = (
  contacts: CanonicalContact[],
  groups: ContactGroup[],
  opts: {
    activeCustomFilter: SmartFilter | null;
    providerFilter: SourceFilterId | string;
    activeGroupId: string | null;
    smartFilter: string;
    search: string;
    directICloudEnabled?: boolean;
    columnFilters?: ColumnFilters;
  },
): CanonicalContact[] => {
  const q = opts.search.trim().toLowerCase();
  const activeGrp = opts.activeGroupId ? groups.find((g) => g.id === opts.activeGroupId) : null;
  const directICloud = Boolean(opts.directICloudEnabled);
  const groupNameById = new Map(groups.map((g) => [g.id, g.name]));
  return contacts.filter((c) => {
    if (opts.activeCustomFilter && !evaluateSmartFilter(c, opts.activeCustomFilter, groups)) return false;
    if (opts.providerFilter) {
      if (opts.providerFilter === 'single_source') {
        if (!isSingleSourceContact(c, directICloud)) return false;
      } else {
        const providers = getContactProviders(c);
        const key = opts.providerFilter.toLowerCase();
        if (!providers.includes(key as ProviderId) && !(c.source_accounts?.[key] || c.links?.[key])) return false;
      }
    }
    if (opts.columnFilters && !matchesColumnFilters(c, opts.columnFilters, directICloud, groups)) return false;
    if (opts.activeGroupId && !c.groups.includes(opts.activeGroupId) && !activeGrp?.members.includes(c.id)) return false;
    if (opts.smartFilter === 'pinned' && !c.pinned) return false;
    if (opts.smartFilter === 'missing_phone' && c.phones.some((p) => p.number.trim())) return false;
    if (opts.smartFilter === 'missing_email' && c.emails.some((e) => e.email.trim())) return false;
    if (opts.smartFilter === 'no_company' && (c.company ?? '').trim()) return false;
    if (!q) return true;
    const groupNames = [
      ...(c.groups ?? []).map((gid) => groupNameById.get(gid) ?? ''),
      ...groups.filter((g) => g.members?.includes(c.id)).map((g) => g.name),
    ];
    return [c.first_name, c.last_name, c.company, c.title, ...c.emails.map((e) => e.email), ...c.phones.map((p) => p.number), ...groupNames]
      .filter(Boolean).join(' ').toLowerCase().includes(q);
  });
};
