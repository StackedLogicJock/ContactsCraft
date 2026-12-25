import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Filter, Layers, Unlink2, X } from 'lucide-react';
import { ContactGroup, ProviderId } from '../types';
import {
  ColumnFilterKey, EMPTY_GROUPS_FILTER, EMPTY_SOURCES_FILTER, EMPTY_TEXT_FILTER,
  GroupsColumnFilter, isGroupsColumnFilterActive, isSourcesColumnFilterActive,
  isTextColumnFilterActive, PROVIDER_FILTER_LIST, SourceMultiplicityFilter,
  SourcesColumnFilter, TEXT_COLUMN_META, TextColumnFilter, TextColumnKey, TextPresenceFilter,
} from '../columnFilterUtils';
import { ProviderIcon } from './ProviderIcon';

interface ColumnFilterTriggerProps {
  column: ColumnFilterKey;
  label: string;
  isOpen: boolean;
  align?: 'left' | 'right';
  textFilter?: TextColumnFilter;
  groupsFilter?: GroupsColumnFilter;
  sourcesFilter?: SourcesColumnFilter;
  groups?: ContactGroup[];
  onToggle: () => void;
  onClose: () => void;
  onChangeTextFilter?: (next: TextColumnFilter) => void;
  onChangeGroupsFilter?: (next: GroupsColumnFilter) => void;
  onChangeSourcesFilter?: (next: SourcesColumnFilter) => void;
}

const GROUP_PRESENCE_OPTIONS: { value: TextPresenceFilter; label: string }[] = [
  { value: 'all', label: 'All' },
  { value: 'present', label: 'Grouped' },
  { value: 'empty', label: 'Ungrouped' },
];
const POPOVER_WIDTH = 280;

const getTextPresenceOptions = (column: ColumnFilterKey): { value: TextPresenceFilter; label: string }[] => {
  const meta = column !== 'groups' && column !== 'sources' ? TEXT_COLUMN_META[column as TextColumnKey] : null;
  return [
    { value: 'all', label: 'All' },
    { value: 'present', label: meta?.presentLabel ?? 'Has value' },
    { value: 'empty', label: meta?.emptyLabel ?? 'Missing' },
  ];
};

export const ColumnFilterTrigger: React.FC<ColumnFilterTriggerProps> = ({
  column, label, isOpen, align = 'left',
  textFilter = EMPTY_TEXT_FILTER, groupsFilter = EMPTY_GROUPS_FILTER, sourcesFilter = EMPTY_SOURCES_FILTER,
  groups = [], onToggle, onClose, onChangeTextFilter, onChangeGroupsFilter, onChangeSourcesFilter,
}) => {
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null);

  const isSources = column === 'sources';
  const isGroups = column === 'groups';
  const active = isSources
    ? isSourcesColumnFilterActive(sourcesFilter)
    : isGroups
      ? isGroupsColumnFilterActive(groupsFilter)
      : isTextColumnFilterActive(textFilter);

  useLayoutEffect(() => {
    if (!isOpen) { setPos(null); return; }
    const updatePosition = () => {
      const rect = triggerRef.current?.getBoundingClientRect();
      if (!rect) return;
      const rawLeft = align === 'right' ? rect.right - POPOVER_WIDTH : rect.left;
      const left = Math.max(8, Math.min(rawLeft, window.innerWidth - POPOVER_WIDTH - 8));
      const top = Math.max(8, Math.min(rect.bottom + 6, window.innerHeight - 280));
      setPos({ top, left });
    };
    updatePosition();
    window.addEventListener('resize', updatePosition);
    window.addEventListener('scroll', updatePosition, true);
    return () => {
      window.removeEventListener('resize', updatePosition);
      window.removeEventListener('scroll', updatePosition, true);
    };
  }, [isOpen, align]);

  useEffect(() => {
    if (!isOpen) return;
    if (!isSources) window.requestAnimationFrame(() => inputRef.current?.focus());
    const onMouseDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (popoverRef.current?.contains(target) || triggerRef.current?.contains(target)) return;
      onClose();
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        onClose();
        triggerRef.current?.focus();
      }
    };
    document.addEventListener('mousedown', onMouseDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onMouseDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [isOpen, isSources, onClose]);

  const handlePresence = (presence: TextPresenceFilter) =>
    onChangeTextFilter?.({ presence, contains: presence === 'empty' ? '' : textFilter.contains });

  const handleContains = (contains: string) =>
    onChangeTextFilter?.({
      presence: contains && textFilter.presence === 'empty' ? 'all' : textFilter.presence,
      contains,
    });

  const handleGroupPresence = (presence: TextPresenceFilter) =>
    onChangeGroupsFilter?.({
      presence,
      groupIds: presence === 'empty' ? [] : groupsFilter.groupIds,
      contains: presence === 'empty' ? '' : groupsFilter.contains,
    });

  const handleToggleGroup = (groupId: string) => {
    const groupIds = groupsFilter.groupIds.includes(groupId)
      ? groupsFilter.groupIds.filter((id) => id !== groupId)
      : [...groupsFilter.groupIds, groupId];
    onChangeGroupsFilter?.({
      ...groupsFilter,
      presence: groupIds.length > 0 && groupsFilter.presence === 'empty' ? 'all' : groupsFilter.presence,
      groupIds,
    });
  };

  const handleGroupContains = (contains: string) =>
    onChangeGroupsFilter?.({
      ...groupsFilter,
      presence: contains && groupsFilter.presence === 'empty' ? 'all' : groupsFilter.presence,
      contains,
    });

  const handleToggleProvider = (provider: ProviderId) => {
    const providers = sourcesFilter.providers.includes(provider)
      ? sourcesFilter.providers.filter((p) => p !== provider)
      : [...sourcesFilter.providers, provider];
    onChangeSourcesFilter?.({ ...sourcesFilter, providers });
  };

  const handleMultiplicity = (mode: Exclude<SourceMultiplicityFilter, 'any'>) =>
    onChangeSourcesFilter?.({ ...sourcesFilter, multiplicity: sourcesFilter.multiplicity === mode ? 'any' : mode });

  const handleReset = () => {
    if (isSources) onChangeSourcesFilter?.({ providers: [], multiplicity: 'any' });
    else if (isGroups) onChangeGroupsFilter?.({ groupIds: [], presence: 'all', contains: '' });
    else onChangeTextFilter?.({ ...EMPTY_TEXT_FILTER });
  };

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        onClick={(e) => { e.stopPropagation(); onToggle(); }}
        aria-label={`Filter ${label}`}
        aria-expanded={isOpen}
        aria-haspopup="dialog"
        title={active ? `Filtered by ${label} — click to edit` : `Filter by ${label}`}
        className={`relative inline-flex items-center justify-center w-5 h-5 rounded transition-colors ${
          active
            ? 'text-blue-600 dark:text-blue-400 bg-blue-50 dark:bg-blue-500/20 ring-1 ring-inset ring-blue-200/90 dark:ring-blue-500/40'
            : isOpen
              ? 'text-slate-700 dark:text-slate-200 bg-slate-200/70 dark:bg-slate-800'
              : 'text-slate-400 dark:text-slate-500 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-200/60 dark:hover:bg-slate-800'
        }`}
      >
        <Filter className={`w-2.5 h-2.5 ${active ? 'fill-current' : ''}`} />
      </button>

      {isOpen && pos && createPortal(
        <div
          ref={popoverRef}
          role="dialog"
          aria-label={`Filter ${label}`}
          style={{ top: pos.top, left: pos.left, width: POPOVER_WIDTH }}
          onClick={(e) => e.stopPropagation()}
          className="fixed z-50 rounded-xl bg-white dark:bg-[#111827] border border-slate-200/90 dark:border-slate-700/80 shadow-lg dark:shadow-[0_12px_32px_-8px_rgba(0,0,0,0.65)] p-3 text-left normal-case tracking-normal font-normal text-slate-800 dark:text-slate-200"
        >
          <div className="flex items-center justify-between gap-2 pb-2 mb-2.5 border-b border-slate-100 dark:border-slate-800">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400">Filter {label}</span>
            <div className="flex items-center gap-1">
              {active && (
                <button type="button" onClick={handleReset} className="text-[11px] font-medium text-blue-600 dark:text-blue-400 hover:underline px-1">
                  Reset
                </button>
              )}
              <button type="button" onClick={onClose} aria-label={`Close ${label} filter`} className="p-0.5 rounded text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800">
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          </div>

          {isGroups ? (
            <div className="space-y-2.5">
              <div>
                <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500 mb-1.5">Membership</div>
                <div className="grid grid-cols-3 gap-1 bg-slate-100/90 dark:bg-slate-900 p-0.5 rounded-lg border border-slate-200/70 dark:border-slate-800">
                  {GROUP_PRESENCE_OPTIONS.map((opt) => (
                    <button
                      key={opt.value}
                      type="button"
                      onClick={() => handleGroupPresence(opt.value)}
                      className={`px-1.5 py-1 rounded-md text-[11px] font-medium leading-tight transition-colors ${
                        groupsFilter.presence === opt.value
                          ? 'bg-white dark:bg-[#111827] text-blue-700 dark:text-blue-300 shadow-sm ring-1 ring-slate-200/80 dark:ring-slate-700'
                          : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100'
                      }`}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
              </div>
              {groups.length > 0 && (
                <div>
                  <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500 mb-1">Groups / Lists</div>
                  <div className="max-h-36 overflow-y-auto space-y-0.5 pr-0.5 custom-scrollbar">
                    {groups.map((grp) => (
                      <label key={grp.id} className="flex items-center gap-2 px-2 py-1 rounded-lg text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800/70 cursor-pointer select-none">
                        <input
                          type="checkbox"
                          checked={groupsFilter.groupIds.includes(grp.id)}
                          onChange={() => handleToggleGroup(grp.id)}
                          className="rounded border-slate-300 dark:border-slate-600 text-blue-600 focus:ring-blue-500/30"
                        />
                        <span className="truncate">{grp.name}</span>
                      </label>
                    ))}
                  </div>
                </div>
              )}
              <div>
                <label className="block text-[10px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500 mb-1">Group name</label>
                <div className="relative">
                  <input
                    ref={inputRef}
                    type="text"
                    value={groupsFilter.contains}
                    onChange={(e) => handleGroupContains(e.target.value)}
                    placeholder="Contains..."
                    aria-label="Groups contains"
                    className="w-full h-8 pl-2.5 pr-7 text-xs text-slate-900 dark:text-slate-100 placeholder:text-slate-400 dark:placeholder:text-slate-500 bg-slate-50/90 dark:bg-slate-900/90 border border-slate-200/90 dark:border-slate-700/80 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500/60 focus:bg-white dark:focus:bg-slate-900"
                  />
                  {groupsFilter.contains && (
                    <button type="button" onClick={() => handleGroupContains('')} aria-label="Clear groups search" className="absolute right-1.5 top-1/2 -translate-y-1/2 p-0.5 rounded text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-200/60 dark:hover:bg-slate-800">
                      <X className="w-3 h-3" />
                    </button>
                  )}
                </div>
              </div>
            </div>
          ) : !isSources ? (
            <div className="space-y-2.5">
              <div>
                <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500 mb-1.5">Presence</div>
                <div className="grid grid-cols-[auto_1fr_1fr] gap-1 bg-slate-100/90 dark:bg-slate-900 p-0.5 rounded-lg border border-slate-200/70 dark:border-slate-800">
                  {getTextPresenceOptions(column).map((opt) => (
                    <button
                      key={opt.value}
                      type="button"
                      onClick={() => handlePresence(opt.value)}
                      className={`px-2 py-1 rounded-md text-[11px] font-medium leading-tight whitespace-nowrap transition-colors ${
                        textFilter.presence === opt.value
                          ? 'bg-white dark:bg-[#111827] text-blue-700 dark:text-blue-300 shadow-sm ring-1 ring-slate-200/80 dark:ring-slate-700'
                          : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-100'
                      }`}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
              </div>
              <div>
                <label className="block text-[10px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500 mb-1">Text match</label>
                <div className="relative">
                  <input
                    ref={inputRef}
                    type="text"
                    value={textFilter.contains}
                    onChange={(e) => handleContains(e.target.value)}
                    placeholder={TEXT_COLUMN_META[column as TextColumnKey]?.placeholder ?? 'Contains...'}
                    aria-label={`${label} contains`}
                    className="w-full h-8 pl-2.5 pr-7 text-xs text-slate-900 dark:text-slate-100 placeholder:text-slate-400 dark:placeholder:text-slate-500 bg-slate-50/90 dark:bg-slate-900/90 border border-slate-200/90 dark:border-slate-700/80 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500/60 focus:bg-white dark:focus:bg-slate-900"
                  />
                  {textFilter.contains && (
                    <button type="button" onClick={() => handleContains('')} aria-label={`Clear ${label} search`} className="absolute right-1.5 top-1/2 -translate-y-1/2 p-0.5 rounded text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-200/60 dark:hover:bg-slate-800">
                      <X className="w-3 h-3" />
                    </button>
                  )}
                </div>
              </div>
            </div>
          ) : (
            <div className="space-y-3">
              <div className="space-y-1">
                <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500 mb-1">Providers</div>
                {PROVIDER_FILTER_LIST.map((prov) => (
                  <label key={prov.id} className="flex items-center gap-2 px-2 py-1.5 rounded-lg text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800/70 cursor-pointer select-none">
                    <input
                      type="checkbox"
                      checked={sourcesFilter.providers.includes(prov.id)}
                      onChange={() => handleToggleProvider(prov.id)}
                      className="rounded border-slate-300 dark:border-slate-600 text-blue-600 focus:ring-blue-500/30"
                    />
                    <ProviderIcon provider={prov.id} className="w-3.5 h-3.5 shrink-0" />
                    <span>{prov.label}</span>
                  </label>
                ))}
              </div>
              <div className="pt-2 border-t border-slate-100 dark:border-slate-800">
                <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500 mb-1.5">Source coverage</div>
                <div className="grid grid-cols-2 gap-1.5">
                  <button
                    type="button"
                    onClick={() => handleMultiplicity('single')}
                    aria-pressed={sourcesFilter.multiplicity === 'single'}
                    className={`inline-flex items-center justify-center gap-1 px-2 py-1.5 rounded-lg text-[11px] font-medium border transition-colors ${
                      sourcesFilter.multiplicity === 'single'
                        ? 'bg-amber-50 dark:bg-amber-500/15 border-amber-300 dark:border-amber-500/40 text-amber-800 dark:text-amber-300'
                        : 'bg-white dark:bg-slate-900 border-slate-200/90 dark:border-slate-700/80 text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800'
                    }`}
                  >
                    <Unlink2 className="w-3 h-3 shrink-0" />
                    <span className="truncate">Single-Source Only</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => handleMultiplicity('multi')}
                    aria-pressed={sourcesFilter.multiplicity === 'multi'}
                    className={`inline-flex items-center justify-center gap-1 px-2 py-1.5 rounded-lg text-[11px] font-medium border transition-colors ${
                      sourcesFilter.multiplicity === 'multi'
                        ? 'bg-blue-50 dark:bg-blue-500/15 border-blue-300 dark:border-blue-500/40 text-blue-700 dark:text-blue-300'
                        : 'bg-white dark:bg-slate-900 border-slate-200/90 dark:border-slate-700/80 text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800'
                    }`}
                  >
                    <Layers className="w-3 h-3 shrink-0" />
                    <span className="truncate">Multi-Source</span>
                  </button>
                </div>
              </div>
            </div>
          )}
        </div>,
        document.body,
      )}
    </>
  );
};
