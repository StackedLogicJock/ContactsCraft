import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ArrowDown, ArrowUp, ArrowUpDown, ChevronLeft, ChevronRight, GitMerge, Pencil, Pin, Plus, Trash2, Users, X } from 'lucide-react';
import { CanonicalContact, ContactGroup, ViewPreferences } from '../types';
import { SourceFilterId } from '../smartFilterUtils';
import {
  ColumnFilterKey,
  ColumnFilters,
  createEmptyColumnFilters,
  GroupsColumnFilter,
  hasActiveColumnFilters,
  SourcesColumnFilter,
  TextColumnFilter,
  TextColumnKey,
} from '../columnFilterUtils';
import {
  ColumnId,
  DEFAULT_VISIBLE_COLUMNS,
  getContactAddressSummary,
  getContactCity,
  getContactCountry,
  getContactGroupEntries,
  getContactRegion,
  getContactUpdatedMs,
  normalizeVisibleColumns,
} from '../tableColumns';
import {
  ACTIONS_COLUMN_WIDTH,
  CHECKBOX_COLUMN_WIDTH,
  clampColumnWidth,
  COLUMN_WIDTH_SPECS,
  ColumnWidths,
  computeRenderedColumnWidths,
} from '../tableColumnWidths';
import { ContactAvatar } from './ContactAvatar';
import { ActiveFiltersBar } from './ActiveFiltersBar';
import { ColumnFilterTrigger } from './ColumnFilterPopover';
import { ColumnsPickerButton } from './ColumnsPickerPopover';
import { ContactExtraCell } from './ContactTableCells';
import {
  applyInlineEdit,
  getInlineFieldValue,
  InlineEditableCell,
  InlineEditField,
} from './InlineEditableCell';

export type SortField =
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
  | 'updated_at';
const EMPTY_COL_FILTERS = createEmptyColumnFilters();

interface ContactsTableProps {
  contacts: CanonicalContact[];
  selectedId: string | null;
  checkedIds: Set<string>;
  compact?: boolean;
  isWide?: boolean;
  viewPrefs?: ViewPreferences;
  visibleColumns?: ColumnId[];
  onToggleColumn?: (col: ColumnId) => void;
  onResetColumns?: () => void;
  columnWidths?: ColumnWidths;
  onResizeColumn?: (col: ColumnId, width: number) => void;
  onResetColumnWidth?: (col: ColumnId) => void;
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
  onInlineUpdate?: (updated: CanonicalContact) => Promise<void> | void;
  onCreateNew: () => void;
  onBulkAddToGroup?: (groupId: string) => void;
  onCreateGroupForSelected?: () => void;
  onBulkEdit?: () => void;
  onBulkDelete?: () => void;
  onMergeSelected?: () => void;
  onClearChecked?: () => void;
  onSortedOrderChange?: (ordered: CanonicalContact[]) => void;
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

const sortKey = (
  c: CanonicalContact,
  field: SortField,
  fmt: ViewPreferences['nameFormat'],
  groups: ContactGroup[],
): string => {
  switch (field) {
    case 'company':
      return (c.company ?? '').toLowerCase();
    case 'email':
      return (c.emails[0]?.email ?? '').toLowerCase();
    case 'phone':
      return (c.phones[0]?.number ?? '').toLowerCase();
    case 'groups':
      return getContactGroupEntries(c, groups).map((g) => g.name).join(', ').toLowerCase();
    case 'city':
      return getContactCity(c).toLowerCase();
    case 'region':
      return getContactRegion(c).toLowerCase();
    case 'country':
      return getContactCountry(c).toLowerCase();
    case 'address':
      return getContactAddressSummary(c).toLowerCase();
    case 'title':
      return (c.title ?? '').toLowerCase();
    case 'birthday':
      return (c.birthday ?? '').toLowerCase();
    case 'notes':
      return (c.notes ?? '').toLowerCase();
    default:
      return formatName(c, fmt).toLowerCase();
  }
};

export const ContactsTable: React.FC<ContactsTableProps> = ({
  contacts, selectedId, checkedIds, viewPrefs = DEFAULT_PREFS,
  visibleColumns = DEFAULT_VISIBLE_COLUMNS, onToggleColumn, onResetColumns,
  columnWidths = {}, onResizeColumn, onResetColumnWidth, groups = [],
  directICloudEnabled = false, activeSourceFilter = '', onClearSourceFilter,
  columnFilters = EMPTY_COL_FILTERS, onChangeColumnFilters, onClearColumnFilters,
  onSelectContact, onToggleCheck, onToggleCheckAll, onTogglePin, onInlineUpdate, onCreateNew,
  onBulkAddToGroup, onCreateGroupForSelected, onBulkEdit, onBulkDelete, onMergeSelected, onClearChecked, onSortedOrderChange,
}) => {
  const [sortField, setSortField] = useState<SortField>(viewPrefs.sortBy);
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>(viewPrefs.sortBy === 'updated_at' ? 'desc' : 'asc');
  const [openFilterCol, setOpenFilterCol] = useState<ColumnFilterKey | null>(null);
  const [editingCell, setEditingCell] = useState<{ contactId: string; field: InlineEditField } | null>(null);
  const [inlineSaving, setInlineSaving] = useState(false);
  const [containerWidth, setContainerWidth] = useState(0);
  const [resizingCol, setResizingCol] = useState<ColumnId | null>(null);
  const [hScroll, setHScroll] = useState({ left: 0, client: 0, total: 0 });
  const rowRefs = useRef<Record<string, HTMLTableRowElement | null>>({});
  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  const hTrackRef = useRef<HTMLDivElement | null>(null);
  const headerRefs = useRef<Partial<Record<ColumnId, HTMLTableCellElement | null>>>({});
  const clickTimerRef = useRef<number | null>(null);
  const dragCleanupRef = useRef<(() => void) | null>(null);
  const [vScrollTop, setVScrollTop] = useState(0);
  const [vViewportH, setVViewportH] = useState(600);

  const activeColumns = useMemo<ColumnId[]>(
    () => normalizeVisibleColumns(visibleColumns),
    [visibleColumns],
  );

  const extraColumns = useMemo<Exclude<ColumnId, 'name'>[]>(
    () => activeColumns.filter((col): col is Exclude<ColumnId, 'name'> => col !== 'name'),
    [activeColumns],
  );

  const showingTitleColumn = extraColumns.includes('title');

  const { widths: colWidths, tableWidth } = useMemo(
    () => computeRenderedColumnWidths(activeColumns, columnWidths, containerWidth, Boolean(onToggleColumn)),
    [activeColumns, columnWidths, containerWidth, onToggleColumn],
  );

  const syncHScroll = useCallback(() => {
    const el = scrollContainerRef.current;
    if (!el) return;
    const left = el.scrollLeft;
    const client = el.clientWidth;
    const total = el.scrollWidth;
    setHScroll((prev) =>
      prev.left === left && prev.client === client && prev.total === total
        ? prev
        : { left, client, total },
    );
  }, []);

  useEffect(() => {
    const el = scrollContainerRef.current;
    if (!el) return;
    const onScroll = () => setVScrollTop(el.scrollTop);
    const measure = () => {
      setContainerWidth(el.clientWidth);
      setVViewportH(Math.max(200, el.clientHeight));
      syncHScroll();
    };
    measure();
    el.addEventListener('scroll', onScroll, { passive: true });
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', measure);
      return () => {
        el.removeEventListener('scroll', onScroll);
        window.removeEventListener('resize', measure);
      };
    }
    const obs = new ResizeObserver((entries) => {
      const next = entries[0]?.contentRect?.width ?? el.clientWidth;
      const nextH = entries[0]?.contentRect?.height ?? el.clientHeight;
      setContainerWidth(Math.round(next));
      setVViewportH(Math.max(200, Math.round(nextH)));
      syncHScroll();
    });
    obs.observe(el);
    return () => {
      el.removeEventListener('scroll', onScroll);
      obs.disconnect();
    };
  }, [syncHScroll]);

  useEffect(() => {
    syncHScroll();
  }, [tableWidth, activeColumns, syncHScroll]);

  const canScrollH = hScroll.total > hScroll.client + 2;
  const pinLeftCols = containerWidth === 0 || containerWidth >= 560;
  const pinRightActionsCol = containerWidth === 0 || containerWidth >= 680;
  const maxScrollLeft = Math.max(1, hScroll.total - hScroll.client);
  const thumbWidthPct = canScrollH
    ? Math.max(12, Math.min(100, (hScroll.client / Math.max(1, hScroll.total)) * 100))
    : 100;
  const thumbLeftPct = canScrollH
    ? Math.min(100 - thumbWidthPct, (hScroll.left / maxScrollLeft) * (100 - thumbWidthPct))
    : 0;

  const scrollHorizontallyBy = (delta: number) => {
    const el = scrollContainerRef.current;
    if (!el) return;
    el.scrollBy({ left: delta, behavior: 'smooth' });
  };

  const handleHTrackMouseDown = (e: React.MouseEvent<HTMLDivElement>) => {
    const el = scrollContainerRef.current;
    const track = hTrackRef.current;
    if (!el || !track || !canScrollH) return;
    e.preventDefault();
    const rect = track.getBoundingClientRect();
    const trackW = Math.max(1, rect.width);
    const thumbPx = (thumbWidthPct / 100) * trackW;
    const usableTrack = Math.max(1, trackW - thumbPx);

    const jumpToClientX = (clientX: number) => {
      const ratio = Math.max(0, Math.min(1, (clientX - rect.left - thumbPx / 2) / usableTrack));
      el.scrollLeft = ratio * maxScrollLeft;
    };

    jumpToClientX(e.clientX);
    dragCleanupRef.current?.();
    const onMove = (ev: MouseEvent) => jumpToClientX(ev.clientX);
    const cleanup = () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', cleanup);
      if (dragCleanupRef.current === cleanup) dragCleanupRef.current = null;
    };
    dragCleanupRef.current = cleanup;
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', cleanup);
  };

  const startColumnResize = (e: React.MouseEvent, col: ColumnId) => {
    if (!onResizeColumn) return;
    e.preventDefault();
    e.stopPropagation();
    dragCleanupRef.current?.();
    const startX = e.clientX;
    const measured = headerRefs.current[col]?.getBoundingClientRect().width;
    const startWidth = measured && measured > 0
      ? measured
      : (colWidths[col] ?? COLUMN_WIDTH_SPECS[col].defaultWidth);

    setResizingCol(col);
    const prevCursor = document.body.style.cursor;
    const prevSelect = document.body.style.userSelect;
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';

    const onMouseMove = (moveEv: MouseEvent) => {
      const nextW = clampColumnWidth(col, startWidth + (moveEv.clientX - startX));
      onResizeColumn(col, nextW);
    };

    const cleanup = () => {
      setResizingCol(null);
      document.body.style.cursor = prevCursor;
      document.body.style.userSelect = prevSelect;
      window.removeEventListener('mousemove', onMouseMove);
      window.removeEventListener('mouseup', cleanup);
      if (dragCleanupRef.current === cleanup) dragCleanupRef.current = null;
    };

    dragCleanupRef.current = cleanup;
    window.addEventListener('mousemove', onMouseMove);
    window.addEventListener('mouseup', cleanup);
  };

  useEffect(() => () => {
    dragCleanupRef.current?.();
  }, []);

  useEffect(() => {
    setSortField(viewPrefs.sortBy);
    setSortDir(viewPrefs.sortBy === 'updated_at' ? 'desc' : 'asc');
  }, [viewPrefs.sortBy]);
  useEffect(() => {
    if (!selectedId) return;
    const el = rowRefs.current[selectedId];
    if (el) el.scrollIntoView({ block: 'nearest' });
  }, [selectedId]);

  useEffect(() => {
    return () => {
      if (clickTimerRef.current !== null) window.clearTimeout(clickTimerRef.current);
    };
  }, []);

  const clearPendingRowClick = () => {
    if (clickTimerRef.current !== null) {
      window.clearTimeout(clickTimerRef.current);
      clickTimerRef.current = null;
    }
  };

  const handleEditableCellClick = (e: React.MouseEvent, contact: CanonicalContact) => {
    e.stopPropagation();
    clearPendingRowClick();
    if (e.detail >= 2) return;
    clickTimerRef.current = window.setTimeout(() => {
      clickTimerRef.current = null;
      onSelectContact(contact);
    }, 180);
  };

  const handleStartInlineEdit = (contactId: string, field: InlineEditField) => {
    if (inlineSaving) return;
    clearPendingRowClick();
    setEditingCell({ contactId, field });
  };

  const handleCancelInlineEdit = () => {
    setEditingCell(null);
  };

  const handleCommitInlineEdit = async (
    contact: CanonicalContact,
    field: InlineEditField,
    nextValue: string,
  ) => {
    setEditingCell(null);
    if (!onInlineUpdate) return;
    const updated = applyInlineEdit(contact, field, nextValue, viewPrefs.nameFormat);
    if (!updated) return;
    setInlineSaving(true);
    try {
      await onInlineUpdate(updated);
    } finally {
      setInlineSaving(false);
    }
  };

  const sorted = useMemo(() => {
    const dir = sortDir === 'asc' ? 1 : -1;
    return [...contacts].sort((a, b) => {
      if (Boolean(a.pinned) !== Boolean(b.pinned)) return a.pinned ? -1 : 1;
      if (sortField === 'updated_at') {
        const diff = getContactUpdatedMs(a) - getContactUpdatedMs(b);
        if (diff !== 0) return diff * dir;
      }
      return sortKey(a, sortField, viewPrefs.nameFormat, groups).localeCompare(
        sortKey(b, sortField, viewPrefs.nameFormat, groups),
      ) * dir;
    });
  }, [contacts, sortField, sortDir, viewPrefs.nameFormat, groups]);

  useEffect(() => {
    onSortedOrderChange?.(sorted);
  }, [sorted, onSortedOrderChange]);

  const useVirtualWindow = sorted.length > 150;
  const estRowH = viewPrefs.density === 'compact' ? 36 : 48;
  const overscan = 12;
  const startIdx = useVirtualWindow ? Math.max(0, Math.floor(vScrollTop / estRowH) - overscan) : 0;
  const endIdx = useVirtualWindow
    ? Math.min(sorted.length, Math.ceil((vScrollTop + vViewportH) / estRowH) + overscan)
    : sorted.length;
  const topPadPx = useVirtualWindow ? startIdx * estRowH : 0;
  const bottomPadPx = useVirtualWindow ? Math.max(0, (sorted.length - endIdx) * estRowH) : 0;
  const visibleRows = useMemo(
    () => (useVirtualWindow ? sorted.slice(startIdx, endIdx) : sorted),
    [useVirtualWindow, sorted, startIdx, endIdx],
  );

  useEffect(() => {
    if (!selectedId) return;
    const el = rowRefs.current[selectedId];
    if (el) {
      el.scrollIntoView({ block: 'nearest' });
    } else if (useVirtualWindow && scrollContainerRef.current) {
      const idx = sorted.findIndex((c) => c.id === selectedId);
      if (idx >= 0) {
        scrollContainerRef.current.scrollTop = Math.max(0, idx * estRowH - Math.floor(vViewportH / 2));
      }
    }
  }, [selectedId, useVirtualWindow, sorted, estRowH, vViewportH]);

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
  const updateGroupsFilter = (next: GroupsColumnFilter) => {
    onChangeColumnFilters?.({ ...columnFilters, groups: next });
  };
  const updateSourcesFilter = (next: SourcesColumnFilter) => {
    onChangeColumnFilters?.({ ...columnFilters, sources: next });
  };
  const handleClickGroupPill = (groupId: string) => {
    if (!onChangeColumnFilters) return;
    const currentIds = columnFilters.groups.groupIds;
    const nextIds = currentIds.includes(groupId)
      ? currentIds.filter((id) => id !== groupId)
      : [...currentIds, groupId];
    updateGroupsFilter({
      ...columnFilters.groups,
      presence: nextIds.length > 0 && columnFilters.groups.presence === 'empty' ? 'all' : columnFilters.groups.presence,
      groupIds: nextIds,
    });
  };

  const renderSortButton = (field: SortField, label: string) => (
    <button
      type="button"
      onClick={() => handleSort(field)}
      className="inline-flex items-center gap-1 whitespace-nowrap hover:text-slate-800 dark:hover:text-slate-100 transition-colors"
    >
      <span>{label}</span>
      {renderSortIcon(field)}
    </button>
  );

  const renderTextColHeader = (key: TextColumnKey, label: string, sortBy?: SortField) => {
    const field: SortField = sortBy ?? (key === 'updated' ? 'updated_at' : key);
    return (
      <div className="inline-flex items-center gap-1">
        {renderSortButton(field, label)}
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
  };

  const headerCellCls = 'relative group/th py-2 px-2 bg-[#F8FAFC] dark:bg-[#0B0F17] border-b border-slate-200/80 dark:border-slate-800 whitespace-nowrap';

  const renderResizeHandle = (col: ColumnId, label: string) => (
    onResizeColumn ? (
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label={`Resize ${label} column`}
        title="Drag to resize · Double-click to reset"
        onClick={(e) => e.stopPropagation()}
        onDoubleClick={(e) => {
          e.stopPropagation();
          onResetColumnWidth?.(col);
        }}
        onMouseDown={(e) => startColumnResize(e, col)}
        className="absolute top-0 right-0 bottom-0 w-2 -mr-1 z-20 cursor-col-resize select-none group/resize flex items-center justify-center"
      >
        <span
          className={`w-[2px] h-4 rounded-full transition-colors ${
            resizingCol === col
              ? 'bg-[#2563EB]'
              : 'bg-transparent group-hover/th:bg-slate-300/80 dark:group-hover/th:bg-slate-700/80 group-hover/resize:bg-[#2563EB]'
          }`}
        />
      </div>
    ) : null
  );

  const renderExtraHeader = (col: Exclude<ColumnId, 'name'>) => {
    const setHeaderRef = (el: HTMLTableCellElement | null) => {
      headerRefs.current[col] = el;
    };
    switch (col) {
      case 'company':
        return <th ref={setHeaderRef} key={col} className={headerCellCls}>{renderTextColHeader('company', 'Company')}{renderResizeHandle(col, 'Company')}</th>;
      case 'email':
        return <th ref={setHeaderRef} key={col} className={headerCellCls}>{renderTextColHeader('email', 'Email')}{renderResizeHandle(col, 'Email')}</th>;
      case 'phone':
        return <th ref={setHeaderRef} key={col} className={headerCellCls}>{renderTextColHeader('phone', 'Phone')}{renderResizeHandle(col, 'Phone')}</th>;
      case 'groups':
        return (
          <th ref={setHeaderRef} key={col} className={headerCellCls}>
            <div className="inline-flex items-center gap-1">
              {renderSortButton('groups', 'Groups / Lists')}
              {onChangeColumnFilters && (
                <ColumnFilterTrigger
                  column="groups"
                  label="Groups / Lists"
                  isOpen={openFilterCol === 'groups'}
                  groupsFilter={columnFilters.groups}
                  groups={groups}
                  onToggle={() => toggleFilterCol('groups')}
                  onClose={() => setOpenFilterCol(null)}
                  onChangeGroupsFilter={updateGroupsFilter}
                />
              )}
            </div>
            {renderResizeHandle(col, 'Groups / Lists')}
          </th>
        );
      case 'city':
        return <th ref={setHeaderRef} key={col} className={headerCellCls}>{renderTextColHeader('city', 'City')}{renderResizeHandle(col, 'City')}</th>;
      case 'region':
        return <th ref={setHeaderRef} key={col} className={headerCellCls}>{renderTextColHeader('region', 'State / Province')}{renderResizeHandle(col, 'State / Province')}</th>;
      case 'country':
        return <th ref={setHeaderRef} key={col} className={headerCellCls}>{renderTextColHeader('country', 'Country')}{renderResizeHandle(col, 'Country')}</th>;
      case 'address':
        return <th ref={setHeaderRef} key={col} className={headerCellCls}>{renderTextColHeader('address', 'Address')}{renderResizeHandle(col, 'Address')}</th>;
      case 'title':
        return <th ref={setHeaderRef} key={col} className={headerCellCls}>{renderTextColHeader('title', 'Job Title')}{renderResizeHandle(col, 'Job Title')}</th>;
      case 'birthday':
        return <th ref={setHeaderRef} key={col} className={headerCellCls}>{renderTextColHeader('birthday', 'Birthday')}{renderResizeHandle(col, 'Birthday')}</th>;
      case 'notes':
        return <th ref={setHeaderRef} key={col} className={headerCellCls}>{renderTextColHeader('notes', 'Notes')}{renderResizeHandle(col, 'Notes')}</th>;
      case 'updated':
        return <th ref={setHeaderRef} key={col} className={headerCellCls}>{renderTextColHeader('updated', 'Last Updated', 'updated_at')}{renderResizeHandle(col, 'Last Updated')}</th>;
      case 'sources':
        return (
          <th ref={setHeaderRef} key={col} className="relative group/th py-2 pl-2 pr-3 text-right bg-[#F8FAFC] dark:bg-[#0B0F17] border-b border-slate-200/80 dark:border-slate-800 whitespace-nowrap">
            <div className="inline-flex items-center justify-end gap-1">
              <span>Sources</span>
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
            {renderResizeHandle(col, 'Sources')}
          </th>
        );
    }
  };

  const allChecked = sorted.length > 0 && sorted.every((c) => checkedIds.has(c.id));

  return (
    <div className="flex-1 flex flex-col min-w-0 min-h-0 bg-white dark:bg-[#111827] overflow-hidden">
      <ActiveFiltersBar
        resultCount={sorted.length}
        activeSourceFilter={activeSourceFilter}
        columnFilters={columnFilters}
        groups={groups}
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
            {onBulkEdit && (
              <button
                type="button"
                onClick={onBulkEdit}
                className="inline-flex items-center gap-1 h-7 px-2.5 rounded-md text-xs font-medium bg-white dark:bg-[#111827] border border-slate-200/90 dark:border-slate-700/80 text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
              >
                <Pencil className="w-3 h-3" /> Bulk Edit
              </button>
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
        <div
          ref={scrollContainerRef}
          onScroll={syncHScroll}
          className="flex-1 min-w-0 overflow-x-auto overflow-y-auto custom-scrollbar"
        >
          <table
            style={{ width: `${tableWidth}px`, minWidth: `${tableWidth}px` }}
            className="table-fixed text-left border-separate border-spacing-0"
          >
            <colgroup>
              <col style={{ width: `${CHECKBOX_COLUMN_WIDTH}px` }} />
              {activeColumns.map((col) => (
                <col key={col} style={{ width: `${colWidths[col]}px` }} />
              ))}
              {onToggleColumn && <col style={{ width: `${ACTIONS_COLUMN_WIDTH}px` }} />}
            </colgroup>
            <thead className="sticky top-0 z-20 bg-[#F8FAFC] dark:bg-[#0B0F17]">
              <tr className="text-[10px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500">
                <th className={`${pinLeftCols ? 'sticky left-0 z-30' : ''} py-2 pl-3 pr-1.5 w-9 min-w-[36px] bg-[#F8FAFC] dark:bg-[#0B0F17] border-b border-slate-200/80 dark:border-slate-800`}>
                  <input
                    type="checkbox"
                    checked={allChecked}
                    onChange={onToggleCheckAll}
                    aria-label="Select all contacts"
                    className="rounded border-slate-300 dark:border-slate-700 text-blue-600 dark:text-blue-400 focus:ring-blue-500/30"
                  />
                </th>
                <th
                  ref={(el) => { headerRefs.current.name = el; }}
                  className={`${pinLeftCols ? 'sticky left-9 z-30' : 'relative'} group/th py-2 px-2 bg-[#F8FAFC] dark:bg-[#0B0F17] border-b border-r border-slate-200/80 dark:border-slate-800 whitespace-nowrap`}
                >
                  {renderTextColHeader('name', 'Name')}
                  {renderResizeHandle('name', 'Name')}
                </th>
                {extraColumns.map((col) => renderExtraHeader(col))}
                {onToggleColumn && (
                  <th className={`${pinRightActionsCol ? 'sticky right-0 z-30' : ''} py-2 pl-2 pr-3 text-right whitespace-nowrap bg-[#F8FAFC] dark:bg-[#0B0F17] border-b border-l border-slate-200/80 dark:border-slate-800`}>
                    <ColumnsPickerButton
                      visibleColumns={visibleColumns}
                      onToggleColumn={onToggleColumn}
                      onResetColumns={onResetColumns}
                    />
                  </th>
                )}
              </tr>
            </thead>
            <tbody>
              {topPadPx > 0 && (
                <tr aria-hidden="true" style={{ height: `${topPadPx}px` }}>
                  <td colSpan={activeColumns.length + (onToggleColumn ? 2 : 1)} className="p-0 border-0" />
                </tr>
              )}
              {visibleRows.map((contact) => {
                const isSelected = selectedId === contact.id;
                const isChecked = checkedIds.has(contact.id);
                const displayName = formatName(contact, viewPrefs.nameFormat);
                const primaryEmail = contact.emails[0]?.email ?? '';
                const primaryPhone = contact.phones[0]?.number ?? '';
                const rowEditingField = editingCell?.contactId === contact.id ? editingCell.field : null;
                const isEditingName = rowEditingField === 'name';
                const stickyRowBg = isSelected
                  ? 'bg-blue-50 dark:bg-[#172540]'
                  : isChecked
                    ? 'bg-slate-50 dark:bg-slate-900'
                    : 'bg-white dark:bg-[#111827] group-hover:bg-slate-50 dark:group-hover:bg-slate-800';
                const isCompact = viewPrefs.density === 'compact';
                const rowPy = isCompact ? 'py-1' : 'py-2';
                return (
                  <tr
                    key={contact.id}
                    ref={(el) => {
                      if (el) rowRefs.current[contact.id] = el;
                      else delete rowRefs.current[contact.id];
                    }}
                    onClick={() => { clearPendingRowClick(); onSelectContact(contact); }}
                    className={`group cursor-pointer transition-colors ${
                      isSelected
                        ? 'bg-blue-50 dark:bg-[#172540]'
                        : isChecked
                          ? 'bg-slate-50 dark:bg-slate-900'
                          : 'bg-white dark:bg-[#111827] hover:bg-slate-50 dark:hover:bg-slate-800'
                    }`}
                  >
                    <td
                      className={`${pinLeftCols ? 'sticky left-0 z-10' : ''} w-9 min-w-[36px] ${rowPy} pl-3 pr-1.5 border-b border-slate-100/90 dark:border-slate-800/80 transition-colors ${stickyRowBg} ${
                        isSelected ? 'shadow-[inset_2px_0_0_#2563EB]' : ''
                      }`}
                      onClick={(e) => e.stopPropagation()}
                    >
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
                    <td
                      className={`${pinLeftCols ? 'sticky left-9 z-10' : ''} ${rowPy} px-2 min-w-0 border-b border-r border-slate-100/90 dark:border-slate-800/80 border-r-slate-100 dark:border-r-slate-800/80 transition-colors ${stickyRowBg}`}
                      onClick={
                        onInlineUpdate
                          ? (e) => {
                              if (isEditingName) {
                                e.stopPropagation();
                                return;
                              }
                              handleEditableCellClick(e, contact);
                            }
                          : undefined
                      }
                      onDoubleClick={
                        onInlineUpdate
                          ? (e) => {
                              e.stopPropagation();
                              handleStartInlineEdit(contact.id, 'name');
                            }
                          : undefined
                      }
                    >
                      <div className="flex items-center gap-2.5 min-w-0">
                        <ContactAvatar contact={contact} size="sm" selected={isSelected} />
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-1 min-w-0">
                            {onInlineUpdate ? (
                              <InlineEditableCell
                                isEditing={isEditingName}
                                value={getInlineFieldValue(contact, 'name', viewPrefs.nameFormat)}
                                ariaLabel="Name"
                                placeholder="Full name"
                                saving={inlineSaving}
                                className="flex-1 min-w-0"
                                inputClassName="text-[13px] font-medium"
                                onStartEdit={() => handleStartInlineEdit(contact.id, 'name')}
                                onCommit={(nextVal) => { void handleCommitInlineEdit(contact, 'name', nextVal); }}
                                onCancel={handleCancelInlineEdit}
                              >
                                <span className={`block text-[13px] leading-tight truncate ${isSelected ? 'font-semibold text-slate-950 dark:text-slate-50' : 'font-medium text-slate-900 dark:text-slate-100'}`}>
                                  {displayName}
                                </span>
                              </InlineEditableCell>
                            ) : (
                              <span className={`text-[13px] leading-tight truncate ${isSelected ? 'font-semibold text-slate-950 dark:text-slate-50' : 'font-medium text-slate-900 dark:text-slate-100'}`}>
                                {displayName}
                              </span>
                            )}
                            {!isEditingName && (
                              <button
                                type="button"
                                onClick={(e) => { e.stopPropagation(); onTogglePin(contact); }}
                                onDoubleClick={(e) => e.stopPropagation()}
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
                            )}
                          </div>
                          {(() => {
                            const subtitleText = extraColumns.length > 0
                              ? (contact.title || '')
                              : (contact.company || primaryEmail || primaryPhone || '');
                            if (isCompact || showingTitleColumn || !subtitleText) return null;
                            return (
                              <div className="text-[11px] leading-tight mt-0.5 truncate text-slate-400 dark:text-slate-500">
                                {subtitleText}
                              </div>
                            );
                          })()}
                        </div>
                      </div>
                    </td>
                    {extraColumns.map((col) => (
                      <ContactExtraCell
                        key={col}
                        col={col}
                        compact={isCompact}
                        contact={contact}
                        groups={groups}
                        directICloudEnabled={directICloudEnabled}
                        activeGroupFilterIds={columnFilters.groups.groupIds}
                        onClickGroupPill={onChangeColumnFilters ? handleClickGroupPill : undefined}
                        editingField={rowEditingField}
                        inlineSaving={inlineSaving}
                        onEditableCellClick={onInlineUpdate ? handleEditableCellClick : undefined}
                        onStartInlineEdit={onInlineUpdate ? handleStartInlineEdit : undefined}
                        onCommitInlineEdit={onInlineUpdate ? (c, f, v) => { void handleCommitInlineEdit(c, f, v); } : undefined}
                        onCancelInlineEdit={onInlineUpdate ? handleCancelInlineEdit : undefined}
                      />
                    ))}
                    {onToggleColumn && (
                      <td className={`${pinRightActionsCol ? 'sticky right-0 z-10' : ''} w-px p-0 border-b border-slate-100/90 dark:border-slate-800/80 border-l border-l-slate-100/70 dark:border-l-slate-800/70 transition-colors ${stickyRowBg}`} />
                    )}
                  </tr>
                );
              })}
              {bottomPadPx > 0 && (
                <tr aria-hidden="true" style={{ height: `${bottomPadPx}px` }}>
                  <td colSpan={activeColumns.length + (onToggleColumn ? 2 : 1)} className="p-0 border-0" />
                </tr>
              )}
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
      {canScrollH && (
        <div className="h-6 px-2 border-t border-slate-200/80 dark:border-slate-800 bg-[#F8FAFC] dark:bg-[#0B0F17] flex items-center gap-1.5 shrink-0 select-none">
          <button
            type="button"
            aria-label="Scroll columns left"
            disabled={hScroll.left <= 1}
            onClick={() => scrollHorizontallyBy(-Math.max(160, Math.round(hScroll.client * 0.5)))}
            className="w-5 h-4 rounded flex items-center justify-center text-slate-500 hover:text-slate-800 hover:bg-slate-200/70 disabled:opacity-35 disabled:pointer-events-none dark:text-slate-400 dark:hover:text-slate-100 dark:hover:bg-slate-800 transition-colors"
          >
            <ChevronLeft className="w-3.5 h-3.5" />
          </button>
          <div
            ref={hTrackRef}
            role="scrollbar"
            aria-orientation="horizontal"
            aria-label="Horizontal columns scrollbar"
            aria-valuemin={0}
            aria-valuemax={maxScrollLeft}
            aria-valuenow={Math.round(hScroll.left)}
            onMouseDown={handleHTrackMouseDown}
            className="flex-1 h-2.5 rounded-full bg-slate-200/80 dark:bg-slate-800 relative cursor-pointer overflow-hidden"
          >
            <div
              style={{ width: `${thumbWidthPct}%`, left: `${thumbLeftPct}%` }}
              className="absolute top-0.5 bottom-0.5 rounded-full bg-slate-400/90 hover:bg-slate-500 dark:bg-slate-600 dark:hover:bg-slate-500 transition-colors"
            />
          </div>
          <button
            type="button"
            aria-label="Scroll columns right"
            disabled={hScroll.left + hScroll.client >= hScroll.total - 1}
            onClick={() => scrollHorizontallyBy(Math.max(160, Math.round(hScroll.client * 0.5)))}
            className="w-5 h-4 rounded flex items-center justify-center text-slate-500 hover:text-slate-800 hover:bg-slate-200/70 disabled:opacity-35 disabled:pointer-events-none dark:text-slate-400 dark:hover:text-slate-100 dark:hover:bg-slate-800 transition-colors"
          >
            <ChevronRight className="w-3.5 h-3.5" />
          </button>
        </div>
      )}
    </div>
  );
};
