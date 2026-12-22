import React, { useEffect, useMemo, useState } from 'react';
import { Filter, Plus, Trash2, Users, X } from 'lucide-react';
import { createSmartFilter } from '../api';
import {
  CanonicalContact, ContactGroup, SmartFilter, SmartFilterField, SmartFilterOperator, SmartFilterRule,
} from '../types';
import {
  countMatchingContacts, operatorNeedsValue, SMART_FILTER_FIELDS, SMART_FILTER_OPERATORS,
} from '../smartFilterUtils';
import {
  buildDefaultFilterName, buildSuggestions, FIELD_PLACEHOLDERS,
  isSuggestionField, PROVIDER_OPTIONS, SUGGESTION_FIELDS,
} from '../smartFilterSuggestions';

interface SmartFilterModalProps {
  open: boolean;
  initialFilter?: SmartFilter | null;
  initialRules?: SmartFilterRule[];
  initialMatchMode?: 'all' | 'any';
  contacts: CanonicalContact[];
  groups: ContactGroup[];
  onClose: () => void;
  onSaved: (saved: SmartFilter) => void | Promise<void>;
}

const DEFAULT_RULE: SmartFilterRule = { field: 'company', operator: 'contains', value: '' };

const defaultValueForField = (field: SmartFilterField): string =>
  field === 'provider' ? 'icloud' : field === 'pinned' ? 'true' : '';

export const SmartFilterModal: React.FC<SmartFilterModalProps> = ({
  open, initialFilter, initialRules, initialMatchMode, contacts, groups, onClose, onSaved,
}) => {
  const [name, setName] = useState('');
  const [matchMode, setMatchMode] = useState<'all' | 'any'>('all');
  const [rules, setRules] = useState<SmartFilterRule[]>([{ ...DEFAULT_RULE }]);
  const [activeIdx, setActiveIdx] = useState(0);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const normalizeRules = (list: SmartFilterRule[]): SmartFilterRule[] =>
      list.map((r) => ({
        ...r,
        field: ((r.field as string) === 'tag' ? 'group' : r.field) as SmartFilterField,
      }));
    if (initialFilter) {
      setName(initialFilter.name);
      setMatchMode(initialFilter.match_mode);
      setRules(initialFilter.rules.length ? normalizeRules(initialFilter.rules) : [{ ...DEFAULT_RULE }]);
    } else {
      setName('');
      setMatchMode(initialMatchMode ?? 'all');
      setRules(initialRules?.length ? normalizeRules(initialRules) : [{ ...DEFAULT_RULE }]);
    }
    setActiveIdx(0);
    setError(null);
  }, [open, initialFilter, initialRules, initialMatchMode]);

  const suggestions = useMemo(() => buildSuggestions(contacts, groups), [contacts, groups]);
  const defaultName = useMemo(() => buildDefaultFilterName(rules, matchMode), [rules, matchMode]);
  const matchCount = useMemo(
    () => countMatchingContacts(contacts, matchMode, rules, groups),
    [contacts, matchMode, rules, groups],
  );

  if (!open) return null;

  const updateRule = (idx: number, patch: Partial<SmartFilterRule>) => {
    setRules((prev) => prev.map((r, i) => {
      if (i !== idx) return r;
      const next: SmartFilterRule = { ...r, ...patch };
      if (patch.field && patch.field !== r.field) next.value = defaultValueForField(patch.field);
      if (patch.operator && !operatorNeedsValue(patch.operator)) next.value = '';
      return next;
    }));
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const finalName = name.trim() || defaultName;
    if (rules.length === 0) { setError('Add at least one rule.'); return; }
    setSaving(true);
    setError(null);
    try {
      const saved = await createSmartFilter({
        id: initialFilter?.id ?? crypto.randomUUID(),
        name: finalName,
        match_mode: matchMode,
        rules,
      });
      await onSaved(saved);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to save smart filter');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/40 backdrop-blur-sm flex items-center justify-center p-4" onClick={onClose}>
      <div className="bg-white dark:bg-[#111827] rounded-2xl border border-slate-200 dark:border-slate-700/80 shadow-2xl w-full max-w-2xl overflow-hidden" onClick={(e) => e.stopPropagation()}>
        <div className="px-5 py-4 border-b border-slate-200 dark:border-slate-700/80 flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-blue-50 dark:bg-blue-500/15 text-blue-600 dark:text-blue-400 flex items-center justify-center"><Filter className="w-4 h-4" /></div>
            <div>
              <h2 className="text-sm font-bold text-slate-900 dark:text-slate-100">{initialFilter ? 'Edit Smart Filter' : 'New Smart Filter'}</h2>
              <p className="text-xs text-slate-500 dark:text-slate-400">Dynamically group contacts that match live rules.</p>
            </div>
          </div>
          <button type="button" onClick={onClose} className="p-1.5 rounded-lg text-slate-400 dark:text-slate-500 hover:text-slate-600 hover:bg-slate-100 dark:hover:bg-slate-800"><X className="w-4 h-4" /></button>
        </div>

        <form onSubmit={handleSubmit} className="p-5 space-y-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">Filter Name</label>
              <input
                type="text" autoFocus value={name} onChange={(e) => setName(e.target.value)}
                placeholder={defaultName}
                className="w-full px-3 py-2 text-sm border border-slate-200 dark:border-slate-700/80 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/30 focus:border-blue-500"
              />
            </div>
            <div>
              <label className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">Rule Matching</label>
              <div className="grid grid-cols-2 gap-1.5 bg-slate-100 dark:bg-slate-800 p-1 rounded-lg">
                {(['all', 'any'] as const).map((m) => (
                  <button key={m} type="button" onClick={() => setMatchMode(m)}
                    className={`py-1.5 px-2 rounded-md text-xs font-semibold transition ${matchMode === m ? 'bg-white dark:bg-[#111827] text-blue-700 dark:text-blue-300 shadow-sm' : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'}`}>
                    {m === 'all' ? 'Match ALL (AND)' : 'Match ANY (OR)'}
                  </button>
                ))}
              </div>
            </div>
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-slate-700 dark:text-slate-300">Conditions</span>
              <button type="button" onClick={() => { setRules((p) => [...p, { ...DEFAULT_RULE }]); setActiveIdx(rules.length); }}
                className="inline-flex items-center gap-1 text-xs font-semibold text-blue-600 dark:text-blue-400 hover:text-blue-700">
                <Plus className="w-3.5 h-3.5" /> Add rule
              </button>
            </div>
            <div className="space-y-2 max-h-64 overflow-y-auto pr-1">
              {rules.map((rule, idx) => {
                const hideValue = !operatorNeedsValue(rule.operator) || rule.field === 'pinned';
                const canSuggest = !hideValue && isSuggestionField(rule.field);
                const query = rule.value.trim().toLowerCase();
                const chips = canSuggest && activeIdx === idx
                  ? suggestions[rule.field].filter((s) => !query || s.value.toLowerCase().includes(query)).slice(0, 6)
                  : [];
                return (
                  <div key={idx} onClick={() => setActiveIdx(idx)} className="p-2 rounded-xl bg-slate-50 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-700/80 space-y-1.5">
                    <div className="flex flex-wrap sm:flex-nowrap items-center gap-2">
                      <select value={rule.field} onFocus={() => setActiveIdx(idx)} onChange={(e) => updateRule(idx, { field: e.target.value as SmartFilterField })}
                        className="px-2.5 py-1.5 text-xs font-medium bg-white dark:bg-[#111827] border border-slate-200 dark:border-slate-700/80 rounded-lg focus:outline-none focus:border-blue-500">
                        {SMART_FILTER_FIELDS.map((f) => <option key={f.value} value={f.value}>{f.label}</option>)}
                      </select>
                      <select value={rule.operator} onFocus={() => setActiveIdx(idx)} onChange={(e) => updateRule(idx, { operator: e.target.value as SmartFilterOperator })}
                        className="px-2.5 py-1.5 text-xs font-medium bg-white dark:bg-[#111827] border border-slate-200 dark:border-slate-700/80 rounded-lg focus:outline-none focus:border-blue-500">
                        {SMART_FILTER_OPERATORS.map((op) => <option key={op.value} value={op.value}>{op.label}</option>)}
                      </select>
                      {!hideValue && (rule.field === 'provider' ? (
                        <select value={rule.value || 'icloud'} onFocus={() => setActiveIdx(idx)} onChange={(e) => updateRule(idx, { value: e.target.value })}
                          className="flex-1 min-w-0 px-2.5 py-1.5 text-xs bg-white dark:bg-[#111827] border border-slate-200 dark:border-slate-700/80 rounded-lg focus:outline-none focus:border-blue-500">
                          {PROVIDER_OPTIONS.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
                        </select>
                      ) : (
                        <input
                          type="text" value={rule.value} onFocus={() => setActiveIdx(idx)}
                          list={canSuggest ? `sf-sugg-${rule.field}` : undefined}
                          onChange={(e) => updateRule(idx, { value: e.target.value })}
                          placeholder={FIELD_PLACEHOLDERS[rule.field] ?? 'Value...'}
                          className="flex-1 min-w-0 px-2.5 py-1.5 text-xs bg-white dark:bg-[#111827] border border-slate-200 dark:border-slate-700/80 rounded-lg focus:outline-none focus:border-blue-500"
                        />
                      ))}
                      <button type="button" title="Remove rule" disabled={rules.length === 1}
                        onClick={(e) => { e.stopPropagation(); setRules((p) => p.filter((_, i) => i !== idx)); setActiveIdx((cur) => Math.max(0, Math.min(cur, rules.length - 2))); }}
                        className={`${hideValue ? 'ml-auto ' : ''}p-1.5 rounded-lg text-slate-400 dark:text-slate-500 hover:text-rose-600 hover:bg-rose-50 dark:hover:bg-rose-500/20 disabled:opacity-30`}>
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                    {chips.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1 pt-0.5">
                        {chips.map((s) => {
                          const selected = rule.value.trim().toLowerCase() === s.value.toLowerCase();
                          return (
                            <button key={s.value} type="button" onClick={() => updateRule(idx, { value: s.value })}
                              className={`px-2 py-0.5 rounded-full text-[11px] border transition ${selected ? 'bg-blue-50 dark:bg-blue-500/15 border-blue-300 dark:border-blue-500/40 text-blue-700 dark:text-blue-300 font-semibold' : 'bg-white dark:bg-[#111827] border-slate-200 dark:border-slate-700/80 text-slate-600 dark:text-slate-400 hover:border-blue-300 dark:hover:border-blue-500/50 hover:text-blue-700 dark:hover:text-blue-300'}`}>
                              {s.value} ({s.count})
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
            {SUGGESTION_FIELDS.map((f) => (
              <datalist key={f} id={`sf-sugg-${f}`}>{suggestions[f].map((s) => <option key={s.value} value={s.value} />)}</datalist>
            ))}
          </div>

          {error && <div className="text-xs font-medium text-rose-600 dark:text-rose-400 bg-rose-50 dark:bg-rose-500/15 border border-rose-200 dark:border-rose-500/30 rounded-lg px-3 py-2">{error}</div>}

          <div className="pt-3 border-t border-slate-200 dark:border-slate-700/80 flex items-center justify-between gap-3">
            <div className="inline-flex items-center gap-2 px-3 py-1.5 rounded-full bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300 text-xs font-semibold">
              <Users className="w-3.5 h-3.5" />
              <span>{matchCount} of {contacts.length} contact{contacts.length === 1 ? '' : 's'} match</span>
            </div>
            <div className="flex items-center gap-2">
              <button type="button" onClick={onClose} className="px-3.5 py-2 text-xs font-semibold text-slate-600 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800 rounded-lg">Cancel</button>
              <button type="submit" disabled={saving}
                className="px-4 py-2 text-xs font-semibold text-white bg-blue-600 hover:bg-blue-700 disabled:opacity-60 rounded-lg shadow-sm">
                {saving ? 'Saving...' : initialFilter ? 'Save Changes' : 'Save Smart Filter'}
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
};
