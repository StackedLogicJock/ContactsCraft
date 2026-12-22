import {
  CanonicalContact, ContactGroup, SmartFilter, SmartFilterField, SmartFilterOperator, SmartFilterRule,
} from './types';

export const SMART_FILTER_FIELDS: { value: SmartFilterField; label: string }[] = [
  { value: 'provider', label: 'Provider' },
  { value: 'tag', label: 'Group / Tag' },
  { value: 'phone', label: 'Phone' },
  { value: 'email', label: 'Email' },
  { value: 'company', label: 'Company' },
  { value: 'notes', label: 'Notes' },
  { value: 'name', label: 'Name' },
  { value: 'title', label: 'Title' },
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
  { value: 'icloud', label: 'iCloud' },
  { value: 'google', label: 'Google' },
  { value: 'm365', label: 'Microsoft 365' },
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
  switch (field) {
    case 'provider': {
      const set = new Set<string>([
        ...Object.keys(contact.source_accounts ?? {}),
        ...Object.keys(contact.links ?? {}),
      ]);
      return Array.from(set).filter(Boolean);
    }
    case 'tag': {
      const groupById = new Map(groups.map((g) => [g.id, g.name]));
      const vals = new Set<string>(contact.tags ?? []);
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
}): SmartFilterRule[] {
  const rules: SmartFilterRule[] = [];
  if (opts.providerFilter) rules.push({ field: 'provider', operator: 'is', value: opts.providerFilter });
  if (opts.activeGroupId) {
    const grp = opts.groups.find((g) => g.id === opts.activeGroupId);
    rules.push({ field: 'tag', operator: 'is', value: grp?.name ?? opts.activeGroupId });
  }
  if (opts.smartFilter === 'pinned') rules.push({ field: 'pinned', operator: 'is', value: 'true' });
  else if (opts.smartFilter === 'missing_phone') rules.push({ field: 'phone', operator: 'is_empty', value: '' });
  else if (opts.smartFilter === 'missing_email') rules.push({ field: 'email', operator: 'is_empty', value: '' });
  else if (opts.smartFilter === 'no_company') rules.push({ field: 'company', operator: 'is_empty', value: '' });
  if (opts.search.trim()) rules.push({ field: 'name', operator: 'contains', value: opts.search.trim() });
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
    counts[g.id] = contacts.filter((c) => c.groups.includes(g.id) || (c.tags ?? []).includes(g.id) || g.members.includes(c.id)).length;
  }
  return counts;
};

export const filterContactsView = (
  contacts: CanonicalContact[],
  groups: ContactGroup[],
  opts: { activeCustomFilter: SmartFilter | null; providerFilter: string; activeGroupId: string | null; smartFilter: string; search: string },
): CanonicalContact[] => {
  const q = opts.search.trim().toLowerCase();
  const activeGrp = opts.activeGroupId ? groups.find((g) => g.id === opts.activeGroupId) : null;
  return contacts.filter((c) => {
    if (opts.activeCustomFilter && !evaluateSmartFilter(c, opts.activeCustomFilter, groups)) return false;
    if (opts.providerFilter && !(c.source_accounts?.[opts.providerFilter] || c.links?.[opts.providerFilter])) return false;
    if (opts.activeGroupId && !c.groups.includes(opts.activeGroupId) && !(c.tags ?? []).includes(opts.activeGroupId) && !activeGrp?.members.includes(c.id)) return false;
    if (opts.smartFilter === 'pinned' && !c.pinned) return false;
    if (opts.smartFilter === 'missing_phone' && c.phones.some((p) => p.number.trim())) return false;
    if (opts.smartFilter === 'missing_email' && c.emails.some((e) => e.email.trim())) return false;
    if (opts.smartFilter === 'no_company' && (c.company ?? '').trim()) return false;
    if (!q) return true;
    return [c.first_name, c.last_name, c.company, c.title, ...c.emails.map((e) => e.email), ...c.phones.map((p) => p.number), ...(c.tags ?? [])]
      .filter(Boolean).join(' ').toLowerCase().includes(q);
  });
};
