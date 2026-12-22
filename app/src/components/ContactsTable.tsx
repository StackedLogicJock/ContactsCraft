import React, { useEffect, useMemo, useRef, useState } from 'react';
import { ArrowDown, ArrowUp, ArrowUpDown, GitMerge, Pin, Plus, Trash2, Users, X } from 'lucide-react';
import { CanonicalContact, ContactGroup, ViewPreferences } from '../types';
import { SourceFilterId } from '../smartFilterUtils';
import {
  ColumnFilterKey,
  ColumnFilters,
  createEmptyColumnFilters,
  hasActiveColumnFilters,
  SourcesColumnFilter,
  TextColumnFilter,
  TextColumnKey,
} from '../columnFilterUtils';
import { ContactAvatar } from './ContactAvatar';
import { ProviderBadges } from './InspectorHelpers';
import { ActiveFiltersBar } from './ActiveFiltersBar';
import { ColumnFilterTrigger } from './ColumnFilterPopover';

export type SortField = 'name' | 'company' | 'email' | 'phone' | 'updated_at';
const EMPTY_COL_FILTERS = createEmptyColumnFilters();

interface ContactsTableProps {
  contacts: CanonicalContact[];
  selectedId: string | null;
  checkedIds: Set<string>;
  compact?: boolean;
  isWide?: boolean;
  viewPrefs?: ViewPreferences;
  groups?: ContactGroup[];
  directICloudEnabled?: boolean;
  activeSourceFilter?: SourceFilterId;
  onClearSourceFilter?: () => void;
  columnFilters?: ColumnFilters;
  onChangeColumnFilters?: (next: ColumnFilters) => void;
  onClearColumnFilters?: () => void;
  onSelectContact: (contact: CanonicalContact) => void;
  onToggleCheck: (contactId: string) => void;
  onToggleCheckAll: () => void;
  onTogglePin: (contact: CanonicalContact) => void;
  onCreateNew: () => void;
  onBulkAddToGroup?: (groupId: string) => void;
  onCreateGroupForSelected?: () => void;
  onBulkDelete?: () => void;
  onMergeSelected?: () => void;
  onClearChecked?: () => void;
}

const ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ#'.split('');
const DEFAULT_PREFS: ViewPreferences = { nameFormat: 'first_last', sortBy: 'name' };

const formatName = (c: CanonicalContact, fmt: ViewPreferences['nameFormat']) => {
  const first = (c.first_name ?? '').trim();
  const last = (c.last_name ?? '').trim();
  return fmt === 'last_first'
    ? [last, first].filter(Boolean).join(', ') || 'Unnamed'
    : `${first} ${last}`.trim() || 'Unnamed';
};

const firstLetter = (c: CanonicalContact, fmt: ViewPreferences['nameFormat']) => {
  const ch = formatName(c, fmt).charAt(0).toUpperCase();
  return ch >= 'A' && ch <= 'Z' ? ch : '#';
};

const sortKey = (c: CanonicalContact, field: SortField, fmt: ViewPreferences['nameFormat']): string => {
  if (field === 'company') return (c.company ?? '').toLowerCase();
  if (field === 'email') return (c.emails[0]?.email ?? '').toLowerCase();
  if (field === 'phone') return (c.phones[0]?.number ?? '').toLowerCase();
  return formatName(c, fmt).toLowerCase();
};

export const ContactsTable: React.FC<ContactsTableProps> = ({
  contacts, selectedId, checkedIds, compact = false, isWide = false, viewPrefs = DEFAULT_PREFS, groups = [],
  directICloudEnabled = false, activeSourceFilter = '', onClearSourceFilter,
  columnFilters = EMPTY_COL_FILTERS, onChangeColumnFilters, onClearColumnFilters,
  onSelectContact, onToggleCheck, onToggleCheckAll, onTogglePin, onCreateNew,
  onBulkAddToGroup, onCreateGroupForSelected, onBulkDelete, onMergeSelected, onClearChecked,
}) => {
  const [sortField, setSortField] = useState<SortField>(viewPrefs.sortBy);
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>(viewPrefs.sortBy === 'updated_at' ? 'desc' : 'asc');
  const [openFilterCol, setOpenFilterCol] = useState<ColumnFilterKey | null>(null);
  const rowRefs = useRef<Record<string, HTMLTableRowElement | null>>({});
  const showExtraCols = isWide || !compact;

  useEffect(() => {
    setSortField(viewPrefs.sortBy);
    setSortDir(viewPrefs.sortBy === 'updated_at' ? 'desc' : 'asc');
  }, [viewPrefs.sortBy]);

  useEffect(() => {
    if (!selectedId) return;
    const el = rowRefs.current[selectedId];
    if (el) el.scrollIntoView({ block: 'nearest' });
  }, [selectedId]);

  const sorted = useMemo(() => {
    const dir = sortDir === 'asc' ? 1 : -1;
    return [...contacts].sort((a, b) => {
      if (Boolean(a.pinned) !== Boolean(b.pinned)) return a.pinned ? -1 : 1;
      if (sortField === 'updated_at') {
        const diff = (a.last_modified ?? 0) - (b.last_modified ?? 0);
        if (diff !== 0) return diff * dir;
      }
      return sortKey(a, sortField, viewPrefs.nameFormat).localeCompare(sortKey(b, sortField, viewPrefs.nameFormat)) * dir;
    });
  }, [contacts, sortField, sortDir, viewPrefs.nameFormat]);

  const firstIndexByLetter = useMemo(() => {
    const map: Record<string, string> = {};
    for (const c of sorted) {
      const letter = firstLetter(c, viewPrefs.nameFormat);
      if (!map[letter]) map[letter] = c.id;
    }
    return map;
  }, [sorted, viewPrefs.nameFormat]);

  const handleSort = (field: SortField) => {
    if (sortField === field) setSortDir((d) => (d === 'asc' ? 'desc' : 'asc'));
    else {
      setSortField(field);
      setSortDir(field === 'updated_at' ? 'desc' : 'asc');
    }
  };

  const renderSortIcon = (field: SortField) =>
    sortField !== field ? (
      <ArrowUpDown className="w-3 h-3 text-slate-300 dark:text-slate-600" />
    ) : sortDir === 'asc' ? (
      <ArrowUp className="w-3 h-3 text-slate-700 dark:text-slate-300" />
    ) : (
      <ArrowDown className="w-3 h-3 text-slate-700 dark:text-slate-300" />
    );

  const colFiltersActive = hasActiveColumnFilters(columnFilters);
  const toggleFilterCol = (col: ColumnFilterKey) =>
    setOpenFilterCol((cur) => (cur === col ? null : col));
  const updateTextFilter = (key: TextColumnKey, next: TextColumnFilter) => {
    onChangeColumnFilters?.({ ...columnFilters, [key]: next });
  };
  const updateSourcesFilter = (next: SourcesColumnFilter) => {
    onChangeColumnFilters?.({ ...columnFilters, sources: next });
  };
  const renderTextColHeader = (key: TextColumnKey, label: string) => (
    <div className="inline-flex items-center gap-1">
      <button
        type="button"
        onClick={() => handleSort(key)}
        className="inline-flex items-center gap-1 hover:text-slate-800 dark:hover:text-slate-100 transition-colors"
      >
        <span>{label}</span>
        {renderSortIcon(key)}
      </button>
      {onChangeColumnFilters && (
        <ColumnFilterTrigger
          column={key}
          label={label}
          isOpen={openFilterCol === key}
          textFilter={columnFilters[key]}
          onToggle={() => toggleFilterCol(key)}
          onClose={() => setOpenFilterCol(null)}
          onChangeTextFilter={(next) => updateTextFilter(key, next)}
        />
      )}
    </div>
  );
  const allChecked = sorted.length > 0 && sorted.every((c) => checkedIds.has(c.id));

  return (
    <div className="flex-1 flex flex-col min-w-0 min-h-0 bg-white dark:bg-[#111827] overflow-hidden">
      <ActiveFiltersBar
        resultCount={sorted.length}
        activeSourceFilter={activeSourceFilter}
        columnFilters={columnFilters}
        onClearSourceFilter={onClearSourceFilter}
        onChangeColumnFilters={onChangeColumnFilters}
        onClearColumnFilters={onClearColumnFilters}
      />
      {checkedIds.size > 0 && (
        <div className="px-3 py-2 bg-[#F8FAFC] dark:bg-[#0B0F17] border-b border-slate-200/80 dark:border-slate-800 flex flex-wrap items-center justify-between gap-2 text-xs shrink-0">
          <span className="font-semibold text-slate-800 dark:text-slate-200 tabular-nums">{checkedIds.size} selected</span>
          <div className="flex flex-wrap items-center gap-1.5">
            {(onBulkAddToGroup || onCreateGroupForSelected) && (
              <select
                value=""
                aria-label="Add to group or list"
                onChange={(e) => {
                  const val = e.target.value;
                  if (!val) return;
                  if (val === '__create_new__') {
                    onCreateGroupForSelected?.();
                    return;
                  }
                  onBulkAddToGroup?.(val);
                }}
                className="h-7 text-xs border border-slate-200/90 dark:border-slate-700/80 rounded-md px-2 bg-white dark:bg-[#111827] text-slate-700 dark:text-slate-300 focus:outline-none focus:border-blue-400"
              >
                <option value="">Add to group...</option>
                {groups.map((g) => (
                  <option key={g.id} value={g.id}>{g.name}</option>
                ))}
                {onCreateGroupForSelected && <option value="__create_new__">+ Create new group...</option>}
              </select>
            )}
            {checkedIds.size >= 2 && onMergeSelected && (
              <button
                type="button"
                onClick={onMergeSelected}
                className="inline-flex items-center gap-1 h-7 px-2.5 rounded-md text-xs font-medium bg-[#2563EB] text-white hover:bg-blue-700 transition-colors"
              >
                <GitMerge className="w-3 h-3" /> Merge
              </button>
            )}
            {onBulkDelete && (
              <button
                type="button"
                onClick={onBulkDelete}
                className="inline-flex items-center gap-1 h-7 px-2 rounded-md text-xs font-medium bg-white dark:bg-[#111827] border border-slate-200/90 dark:border-slate-700/80 text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-500/20 hover:border-rose-200 transition-colors"
              >
                <Trash2 className="w-3 h-3" /> Delete
              </button>
            )}
            {onClearChecked && (
              <button
                type="button"
                onClick={onClearChecked}
                className="h-7 px-2 rounded-md text-xs font-medium text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-100 hover:bg-slate-200/60 dark:hover:bg-slate-700/70 transition-colors"
              >
                Clear
              </button>
            )}
          </div>
        </div>
      )}

      <div className="relative flex-1 flex min-w-0 min-h-0 overflow-hidden">
        <div className="flex-1 overflow-auto custom-scrollbar">
          <table className="w-full text-left border-collapse">
            <thead className="sticky top-0 z-10 bg-[#F8FAFC]/95 dark:bg-[#0B0F17]/95 backdrop-blur-sm border-b border-slate-200/80 dark:border-slate-800">
              <tr className="text-[10px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500">
                <th className="py-2 pl-3 pr-1.5 w-8">
                  <input
                    type="checkbox"
                    checked={allChecked}
                    onChange={onToggleCheckAll}
                    aria-label="Select all contacts"
                    className="rounded border-slate-300 dark:border-slate-700 text-blue-600 dark:text-blue-400 focus:ring-blue-500/30"
                  />
                </th>
                <th className="py-2 px-2">
                  {renderTextColHeader('name', 'Name')}
                </th>
                {showExtraCols && (
                  <>
                    <th className="py-2 px-2">
                      {renderTextColHeader('company', 'Company')}
                    </th>
                    <th className="py-2 px-2">
                      {renderTextColHeader('email', 'Email')}
                    </th>
                    <th className="py-2 px-2">
                      {renderTextColHeader('phone', 'Phone')}
                    </th>
                  </>
                )}
                <th className="py-2 pl-2 pr-3 text-right">
                  <div className="inline-flex items-center justify-end gap-1">
                    {showExtraCols ? (
                      <span>Sources</span>
                    ) : (
                      <span className="tabular-nums text-slate-400 dark:text-slate-500">{sorted.length}</span>
                    )}
                    {onChangeColumnFilters && (
                      <ColumnFilterTrigger
                        column="sources"
                        label="Sources"
                        align="right"
                        isOpen={openFilterCol === 'sources'}
                        sourcesFilter={columnFilters.sources}
                        onToggle={() => toggleFilterCol('sources')}
                        onClose={() => setOpenFilterCol(null)}
                        onChangeSourcesFilter={updateSourcesFilter}
                      />
                    )}
                  </div>
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100/90 dark:divide-slate-800/80">
              {sorted.map((contact) => {
                const isSelected = selectedId === contact.id;
                const isChecked = checkedIds.has(contact.id);
                const displayName = formatName(contact, viewPrefs.nameFormat);
                const primaryEmail = contact.emails[0]?.email ?? '';
                const primaryPhone = contact.phones[0]?.number ?? '';
                return (
                  <tr
                    key={contact.id}
                    ref={(el) => { rowRefs.current[contact.id] = el; }}
                    onClick={() => onSelectContact(contact)}
                    className={`group cursor-pointer transition-colors ${
                      isSelected
                        ? 'bg-blue-50/55 dark:bg-blue-500/15 shadow-[inset_2px_0_0_#2563EB]'
                        : isChecked
                          ? 'bg-slate-50/90 dark:bg-slate-900/80'
                          : 'hover:bg-slate-50/80 dark:hover:bg-slate-800/70'
                    }`}
                  >
                    <td className="py-2 pl-3 pr-1.5" onClick={(e) => e.stopPropagation()}>
                      <input
                        type="checkbox"
                        checked={isChecked}
                        onChange={() => onToggleCheck(contact.id)}
                        aria-label={`Select ${displayName}`}
                        className={`rounded border-slate-300 dark:border-slate-600 dark:bg-slate-900 text-blue-600 focus:ring-blue-500/30 transition-opacity ${
                          isChecked ? 'opacity-100' : 'opacity-60 group-hover:opacity-100'
                        }`}
                      />
                    </td>
                    <td className="py-2 px-2 min-w-0">
                      <div className="flex items-center gap-2.5 min-w-0">
                        <ContactAvatar contact={contact} size="sm" selected={isSelected} />
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-1">
                            <span className={`text-[13px] leading-tight truncate ${isSelected ? 'font-semibold text-slate-950 dark:text-slate-50' : 'font-medium text-slate-900 dark:text-slate-100'}`}>
                              {displayName}
                            </span>
                            <button
                              type="button"
                              onClick={(e) => { e.stopPropagation(); onTogglePin(contact); }}
                              title={contact.pinned ? 'Unpin' : 'Pin to top'}
                              aria-label={contact.pinned ? `Unpin ${displayName}` : `Pin ${displayName}`}
                              className={`p-0.5 rounded shrink-0 transition-opacity ${
                                contact.pinned
                                  ? 'text-amber-500 opacity-100'
                                  : 'text-slate-300 dark:text-slate-600 opacity-0 group-hover:opacity-100 hover:text-slate-600 dark:hover:text-slate-300'
                              }`}
                            >
                              <Pin className="w-3 h-3" />
                            </button>
                          </div>
                          <div className={`text-[11px] leading-tight mt-0.5 truncate ${showExtraCols ? 'text-slate-400 dark:text-slate-500' : 'text-slate-500 dark:text-slate-400'}`}>
                            {showExtraCols
                              ? (contact.title || '—')
                              : (contact.company || primaryEmail || primaryPhone || 'No details')}
                          </div>
                        </div>
                      </div>
                    </td>
                    {showExtraCols && (
                      <>
                        <td className="py-2 px-2 text-xs text-slate-700 dark:text-slate-300 truncate max-w-[150px]">
                          {contact.company || <span className="text-slate-300 dark:text-slate-600">—</span>}
                        </td>
                        <td className="py-2 px-2 text-xs text-slate-600 dark:text-slate-400 truncate max-w-[190px]">
                          {primaryEmail || <span className="text-slate-300 dark:text-slate-600">—</span>}
                        </td>
                        <td className="py-2 px-2 text-[11px] font-mono tabular-nums text-slate-600 dark:text-slate-400 whitespace-nowrap">
                          {primaryPhone || <span className="text-slate-300 dark:text-slate-600 font-sans">—</span>}
                        </td>
                      </>
                    )}
                    <td className="py-2 pl-2 pr-3 text-right">
                      <div className="flex justify-end">
                        <ProviderBadges contact={contact} compact directICloudEnabled={directICloudEnabled} />
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {sorted.length === 0 && (
            <div className="flex flex-col items-center justify-center p-10 text-center">
              <div className="w-10 h-10 rounded-xl bg-slate-100 dark:bg-slate-800 ring-1 ring-inset ring-slate-200/80 dark:ring-slate-700/80 text-slate-400 dark:text-slate-500 flex items-center justify-center mb-3">
                <Users className="w-5 h-5" />
              </div>
              <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">No matching contacts</h3>
              <p className="text-xs text-slate-500 dark:text-slate-400 mt-1 mb-4 max-w-[260px] leading-relaxed">
                Clear your search or active filters, or add a new contact to get started.
              </p>
              <div className="flex flex-wrap items-center justify-center gap-2">
                {colFiltersActive && onClearColumnFilters && (
                  <button
                    type="button"
                    onClick={onClearColumnFilters}
                    className="inline-flex items-center gap-1.5 h-8 px-3 rounded-lg text-xs font-medium bg-blue-50 dark:bg-blue-500/15 border border-blue-200 dark:border-blue-500/35 text-blue-700 dark:text-blue-300 hover:bg-blue-100 dark:hover:bg-blue-500/25 transition-colors"
                  >
                    <X className="w-3.5 h-3.5" /> Clear column filters
                  </button>
                )}
                {!colFiltersActive && activeSourceFilter && onClearSourceFilter && (
                  <button
                    type="button"
                    onClick={onClearSourceFilter}
                    className="inline-flex items-center gap-1.5 h-8 px-3 rounded-lg text-xs font-medium bg-blue-50 dark:bg-blue-500/15 border border-blue-200 dark:border-blue-500/35 text-blue-700 dark:text-blue-300 hover:bg-blue-100 dark:hover:bg-blue-500/25 transition-colors"
                  >
                    <X className="w-3.5 h-3.5" /> Clear Source Filter
                  </button>
                )}
                <button
                  type="button"
                  onClick={onCreateNew}
                  className="inline-flex items-center gap-1.5 h-8 px-3 rounded-lg text-xs font-medium bg-white dark:bg-[#111827] border border-slate-200/90 dark:border-slate-700/80 text-slate-800 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800/70 hover:border-slate-300 dark:hover:border-slate-600 transition-colors"
                >
                  <Plus className="w-3.5 h-3.5" /> New Contact
                </button>
              </div>
            </div>
          )}
        </div>

        {sorted.length > 0 && (
        <nav
          aria-label="A to Z contact index"
          className="w-5 shrink-0 border-l border-slate-100 dark:border-slate-800/80 bg-[#F8FAFC]/80 dark:bg-[#0B0F17]/80 flex flex-col items-center justify-center py-1 select-none"
        >
          {ALPHABET.map((letter) => {
            const targetId = firstIndexByLetter[letter];
            return (
              <button
                key={letter}
                type="button"
                disabled={!targetId}
                onClick={() => targetId && rowRefs.current[targetId]?.scrollIntoView({ behavior: 'smooth', block: 'start' })}
                title={targetId ? `Jump to ${letter}` : `No contacts under ${letter}`}
                className={`w-4 h-[15px] text-[9px] font-semibold leading-none rounded flex items-center justify-center transition-colors ${
                  targetId
                    ? 'text-slate-500 dark:text-slate-400 hover:bg-slate-200/90 dark:hover:bg-slate-800 hover:text-slate-900 dark:hover:text-white cursor-pointer'
                    : 'text-slate-300/70 dark:text-slate-700 cursor-default'
                }`}
              >
                {letter}
              </button>
            );
          })}
        </nav>
        )}
      </div>
    </div>
  );
};
