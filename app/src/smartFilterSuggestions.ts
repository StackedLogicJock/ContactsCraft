import {
  CanonicalContact, ContactGroup, SmartFilterField, SmartFilterRule,
} from './types';
import {
  operatorNeedsValue, PROVIDER_CHOICES, SMART_FILTER_FIELDS, SMART_FILTER_OPERATORS,
} from './smartFilterUtils';

export type SuggestionField = 'company' | 'group' | 'title' | 'email' | 'name';

export interface SuggestionItem {
  value: string;
  count: number;
}

export const SUGGESTION_FIELDS: SuggestionField[] = ['company', 'group', 'title', 'email', 'name'];

export const isSuggestionField = (field: SmartFilterField): field is SuggestionField =>
  (SUGGESTION_FIELDS as string[]).includes(field);

export const PROVIDER_OPTIONS: { value: string; label: string }[] = [
  ...PROVIDER_CHOICES,
  ...(PROVIDER_CHOICES.some((p) => p.value === 'local') ? [] : [{ value: 'local', label: 'Local' }]),
];

export const FIELD_PLACEHOLDERS: Partial<Record<SmartFilterField, string>> = {
  company: 'Company name...',
  group: 'Group or list...',
  title: 'Job title...',
  email: 'Email or @domain...',
  name: 'Contact name...',
  phone: 'Phone number...',
  notes: 'Keyword in notes...',
};

const addUniquePerContact = (map: Map<string, SuggestionItem>, vals: Iterable<string>) => {
  const seen = new Set<string>();
  for (const raw of vals) {
    const value = raw.trim();
    if (!value) continue;
    const key = value.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    const cur = map.get(key);
    if (cur) cur.count += 1;
    else map.set(key, { value, count: 1 });
  }
};

export function buildSuggestions(
  contacts: CanonicalContact[],
  groups: ContactGroup[],
): Record<SuggestionField, SuggestionItem[]> {
  const maps: Record<SuggestionField, Map<string, SuggestionItem>> = {
    company: new Map(),
    group: new Map(),
    title: new Map(),
    email: new Map(),
    name: new Map(),
  };
  const groupById = new Map(groups.map((g) => [g.id, g.name]));

  for (const c of contacts) {
    if (c.company) addUniquePerContact(maps.company, [c.company]);
    if (c.title) addUniquePerContact(maps.title, [c.title]);
    addUniquePerContact(maps.name, [`${c.first_name ?? ''} ${c.last_name ?? ''}`]);

    const emailVals: string[] = [];
    for (const e of c.emails ?? []) {
      const addr = e.email.trim();
      if (!addr) continue;
      emailVals.push(addr);
      const at = addr.indexOf('@');
      if (at > 0 && at < addr.length - 1) emailVals.push(addr.slice(at).toLowerCase());
    }
    addUniquePerContact(maps.email, emailVals);

    const groupVals: string[] = [
      ...(c.groups ?? []).map((gid) => groupById.get(gid) ?? gid),
      ...groups.filter((g) => g.members?.includes(c.id)).map((g) => g.name),
    ];
    addUniquePerContact(maps.group, groupVals);
  }

  for (const g of groups) {
    const name = g.name.trim();
    if (name && !maps.group.has(name.toLowerCase())) {
      maps.group.set(name.toLowerCase(), { value: name, count: 0 });
    }
  }

  const sortByFreq = (m: Map<string, SuggestionItem>) =>
    Array.from(m.values()).sort((a, b) => b.count - a.count || a.value.localeCompare(b.value));

  return {
    company: sortByFreq(maps.company),
    group: sortByFreq(maps.group),
    title: sortByFreq(maps.title),
    email: sortByFreq(maps.email),
    name: sortByFreq(maps.name),
  };
}

export function buildDefaultFilterName(
  rules: SmartFilterRule[],
  matchMode: 'all' | 'any',
): string {
  const fieldMap = new Map(SMART_FILTER_FIELDS.map((f) => [f.value, f.label]));
  const opMap = new Map(SMART_FILTER_OPERATORS.map((o) => [o.value, o.label]));
  const provMap = new Map(PROVIDER_OPTIONS.map((p) => [p.value, p.label]));
  const parts: string[] = [];

  for (const r of rules) {
    const fLabel = fieldMap.get(r.field) ?? r.field;
    const opLabel = opMap.get(r.operator) ?? r.operator;
    if (r.field === 'pinned') {
      parts.push(r.operator === 'is_not' || r.operator === 'is_empty' ? 'Not Pinned' : 'Pinned');
    } else if (!operatorNeedsValue(r.operator)) {
      parts.push(`${fLabel} ${opLabel}`);
    } else if (r.field === 'provider') {
      parts.push(`${fLabel} ${opLabel} ${provMap.get(r.value) ?? (r.value || 'iCloud')}`);
    } else if (r.value.trim()) {
      parts.push(`${fLabel} ${opLabel} ${r.value.trim()}`);
    }
  }

  if (parts.length === 0) return 'Custom Smart Filter';
  const joined = parts.slice(0, 2).join(matchMode === 'all' ? ' & ' : ' or ');
  return parts.length > 2 ? `${joined} +${parts.length - 2}` : joined;
}
