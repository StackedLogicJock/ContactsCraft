import React from 'react';
import { Filter, Unlink2, X } from 'lucide-react';
import { ContactGroup } from '../types';
import {
  ColumnFilterKey,
  ColumnFilters,
  describeActiveColumnFilters,
  EMPTY_GROUPS_FILTER,
  EMPTY_SOURCES_FILTER,
  EMPTY_TEXT_FILTER,
  hasActiveColumnFilters,
} from '../columnFilterUtils';
import { SourceFilterId } from '../smartFilterUtils';
import { ProviderIcon } from './ProviderIcon';

const SOURCE_FILTER_META: Record<Exclude<SourceFilterId, ''>, { label: string; pillCls: string }> = {
  google: {
    label: 'Google',
    pillCls: 'bg-emerald-50/90 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 ring-emerald-200/90 dark:ring-emerald-500/35',
  },
  m365: {
    label: 'Microsoft 365',
    pillCls: 'bg-violet-50/90 dark:bg-violet-500/15 text-violet-700 dark:text-violet-300 ring-violet-200/90 dark:ring-violet-500/35',
  },
  icloud: {
    label: 'iCloud',
    pillCls: 'bg-sky-50/90 dark:bg-sky-500/15 text-sky-700 dark:text-sky-300 ring-sky-200/90 dark:ring-sky-500/35',
  },
  macos: {
    label: 'macOS (Local)',
    pillCls: 'bg-slate-100/90 dark:bg-slate-800/80 text-slate-700 dark:text-slate-300 ring-slate-200/90 dark:ring-slate-700/80',
  },
  single_source: {
    label: 'Single-Source Only',
    pillCls: 'bg-amber-50/90 dark:bg-amber-500/15 text-amber-800 dark:text-amber-300 ring-amber-200/90 dark:ring-amber-500/35',
  },
};

interface ActiveFiltersBarProps {
  resultCount: number;
  activeSourceFilter: SourceFilterId;
  columnFilters: ColumnFilters;
  groups?: ContactGroup[];
  onClearSourceFilter?: () => void;
  onChangeColumnFilters?: (next: ColumnFilters) => void;
  onClearColumnFilters?: () => void;
}

export const ActiveFiltersBar: React.FC<ActiveFiltersBarProps> = ({
  resultCount,
  activeSourceFilter,
  columnFilters,
  groups = [],
  onClearSourceFilter,
  onChangeColumnFilters,
  onClearColumnFilters,
}) => {
  const activeSourceMeta = activeSourceFilter ? SOURCE_FILTER_META[activeSourceFilter] : null;
  const colActive = hasActiveColumnFilters(columnFilters);
  if (!activeSourceMeta && !colActive) return null;

  const columnPills = describeActiveColumnFilters(columnFilters, groups).filter(
    (pill) => !(pill.key === 'sources' && activeSourceMeta),
  );

  const clearSingleColumn = (key: ColumnFilterKey) => {
    if (!onChangeColumnFilters) return;
    if (key === 'sources') {
      onChangeColumnFilters({ ...columnFilters, sources: { ...EMPTY_SOURCES_FILTER, providers: [] } });
    } else if (key === 'groups') {
      onChangeColumnFilters({ ...columnFilters, groups: { ...EMPTY_GROUPS_FILTER, groupIds: [] } });
    } else {
      onChangeColumnFilters({ ...columnFilters, [key]: { ...EMPTY_TEXT_FILTER } });
    }
  };

  return (
    <div className="px-3 py-1.5 bg-[#F8FAFC] dark:bg-[#0B0F17] border-b border-slate-200/80 dark:border-slate-800 flex flex-wrap items-center justify-between gap-2 text-xs shrink-0">
      <div className="flex flex-wrap items-center gap-1.5 min-w-0">
        <span className="inline-flex items-center gap-1 text-[11px] font-medium text-slate-500 dark:text-slate-400 shrink-0">
          <Filter className="w-3 h-3" />
          <span>Active filters</span>
        </span>
        {activeSourceMeta && (
          <span
            className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-semibold ring-1 ring-inset leading-tight ${activeSourceMeta.pillCls}`}
          >
            {activeSourceFilter === 'single_source' ? (
              <Unlink2 className="w-3 h-3 shrink-0" />
            ) : (
              <ProviderIcon provider={activeSourceFilter} className="w-3 h-3 shrink-0" />
            )}
            <span className="truncate">{activeSourceMeta.label}</span>
            {onClearSourceFilter && (
              <button
                type="button"
                onClick={onClearSourceFilter}
                aria-label="Clear source filter"
                title="Reset source filter"
                className="ml-0.5 p-0.5 -mr-0.5 rounded-full hover:bg-black/10 dark:hover:bg-white/15 transition-colors"
              >
                <X className="w-3 h-3" />
              </button>
            )}
          </span>
        )}
        {columnPills.map((pill) => (
          <span
            key={pill.key}
            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium bg-blue-50/90 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300 ring-1 ring-inset ring-blue-200/90 dark:ring-blue-500/35 leading-tight"
          >
            <span className="font-semibold">{pill.label}:</span>
            <span className="truncate max-w-[160px]">{pill.summary}</span>
            {onChangeColumnFilters && (
              <button
                type="button"
                onClick={() => clearSingleColumn(pill.key)}
                aria-label={`Clear ${pill.label} filter`}
                className="ml-0.5 p-0.5 -mr-0.5 rounded-full hover:bg-blue-200/60 dark:hover:bg-blue-500/30 transition-colors"
              >
                <X className="w-3 h-3" />
              </button>
            )}
          </span>
        ))}
        {colActive && onClearColumnFilters && (
          <button
            type="button"
            onClick={onClearColumnFilters}
            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium bg-white dark:bg-slate-900 text-slate-600 dark:text-slate-300 border border-slate-200/90 dark:border-slate-700/80 hover:border-slate-300 dark:hover:border-slate-600 hover:text-slate-900 dark:hover:text-white transition-colors"
          >
            <X className="w-3 h-3" />
            <span>Clear column filters</span>
          </button>
        )}
      </div>
      <div className="flex items-center gap-2 shrink-0">
        <span className="text-[11px] text-slate-500 dark:text-slate-400 tabular-nums">
          {resultCount} {resultCount === 1 ? 'contact' : 'contacts'}
        </span>
        {!colActive && activeSourceMeta && onClearSourceFilter && (
          <button
            type="button"
            onClick={onClearSourceFilter}
            className="text-[11px] font-medium text-blue-600 dark:text-blue-400 hover:underline"
          >
            Show all
          </button>
        )}
      </div>
    </div>
  );
};
