import React, { useEffect, useRef, useState } from 'react';
import {
  Check, Download, Filter, HelpCircle, Monitor, Moon, Plus, RefreshCw, Search,
  SlidersHorizontal, Sparkles, Sun, X,
} from 'lucide-react';
import { BridgeMode, ViewPreferences } from '../types';
import { ColumnId, DEFAULT_VISIBLE_COLUMNS } from '../tableColumns';
import { ColumnsChecklist } from './ColumnsPickerPopover';
import { PendingChangesPopover } from './PendingChangesPopover';
import { ThemeMode } from '../useTheme';

interface HeaderBarProps {
  isContactsView?: boolean;
  searchQuery: string;
  onSearchChange: (value: string) => void;
  searchInputRef?: React.Ref<HTMLInputElement>;
  mode: BridgeMode;
  syncing: boolean;
  pendingChanges?: number;
  duplicateCount: number;
  visibleCount?: number;
  viewPrefs: ViewPreferences;
  onChangeViewPrefs: (next: ViewPreferences) => void;
  visibleColumns?: ColumnId[];
  onToggleColumn?: (col: ColumnId) => void;
  onResetColumns?: () => void;
  hasCustomColumnWidths?: boolean;
  onResetColumnWidths?: () => void;
  theme: ThemeMode;
  onChangeTheme: (next: ThemeMode) => void;
  onSyncNow: () => void;
  onOpenBridgeSettings?: () => void;
  onOpenAccounts?: () => void;
  onOpenDuplicates: () => void;
  onOpenSmartFilter: () => void;
  onOpenCommandPalette?: () => void;
  onExportCsv?: () => void;
  onExportVcf?: () => void;
  onOpenHelp: () => void;
  onNewContact: () => void;
}

const NAME_FORMATS: { value: ViewPreferences['nameFormat']; label: string }[] = [
  { value: 'first_last', label: 'First Last' },
  { value: 'last_first', label: 'Last, First' },
];

const DENSITY_OPTIONS: { value: 'comfy' | 'compact'; label: string }[] = [
  { value: 'comfy', label: 'Comfy' },
  { value: 'compact', label: 'Compact' },
];

const SORT_OPTIONS: { value: ViewPreferences['sortBy']; label: string }[] = [
  { value: 'name', label: 'Name' },
  { value: 'company', label: 'Company' },
  { value: 'updated_at', label: 'Recently Updated' },
];

const THEME_OPTIONS: { value: ThemeMode; label: string; icon: React.ComponentType<{ className?: string }> }[] = [
  { value: 'light', label: 'Light', icon: Sun },
  { value: 'dark', label: 'Dark', icon: Moon },
  { value: 'system', label: 'Auto', icon: Monitor },
];

const secondaryBtnCls =
  'inline-flex items-center justify-center gap-1.5 h-8 px-2.5 rounded-lg text-xs font-medium text-slate-700 bg-white border border-slate-200/80 hover:bg-slate-50 hover:text-slate-900 hover:border-slate-300/90 dark:text-slate-200 dark:bg-slate-900 dark:border-slate-700/80 dark:hover:bg-slate-800 dark:hover:text-white dark:hover:border-slate-600 transition-colors shrink-0 tabular-nums';

export const HeaderBar: React.FC<HeaderBarProps> = ({
  isContactsView = true,
  searchQuery, onSearchChange, searchInputRef, mode: _mode, syncing, pendingChanges = 0, duplicateCount, visibleCount = 0,
  viewPrefs, onChangeViewPrefs, visibleColumns = DEFAULT_VISIBLE_COLUMNS, onToggleColumn, onResetColumns,
  hasCustomColumnWidths = false, onResetColumnWidths,
  theme, onChangeTheme,
  onSyncNow, onOpenBridgeSettings: _onOpenBridgeSettings, onOpenDuplicates, onOpenSmartFilter, onOpenCommandPalette,
  onExportCsv, onExportVcf, onOpenHelp, onNewContact,
}) => {
  const [openMenu, setOpenMenu] = useState<'prefs' | 'export' | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!openMenu) return;
    const onDocClick = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setOpenMenu(null);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpenMenu(null);
    };
    document.addEventListener('mousedown', onDocClick);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDocClick);
      document.removeEventListener('keydown', onKey);
    };
  }, [openMenu]);

  return (
    <header className="relative h-14 border-b border-slate-200/80 bg-white dark:bg-[#111827] dark:border-slate-800 px-4 flex items-center justify-between gap-3 shrink-0 z-40 transition-colors">
      <div className="flex items-center gap-2 flex-1 max-w-xl min-w-0">
        <div className="relative flex-1 min-w-0">
          <Search className="w-3.5 h-3.5 text-slate-400 dark:text-slate-500 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
          <input
            ref={searchInputRef}
            type="text"
            value={searchQuery}
            onChange={(e) => onSearchChange(e.target.value)}
            placeholder="Search name, company, email, phone, or group..."
            className="w-full h-8 pl-8 pr-20 text-xs text-slate-900 placeholder:text-slate-400 bg-slate-50/90 border border-slate-200/80 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500/60 focus:bg-white dark:text-slate-100 dark:placeholder:text-slate-500 dark:bg-slate-900/90 dark:border-slate-700/80 dark:focus:bg-slate-900 dark:focus:border-blue-500/70 transition-colors"
          />
          <div className="absolute right-1.5 top-1/2 -translate-y-1/2 flex items-center gap-1">
            {searchQuery && (
              <button
                type="button"
                onClick={() => onSearchChange('')}
                aria-label="Clear search"
                className="p-0.5 rounded text-slate-400 hover:text-slate-700 hover:bg-slate-200/60 dark:hover:text-slate-200 dark:hover:bg-slate-700/70 transition-colors"
              >
                <X className="w-3 h-3" />
              </button>
            )}
            <button
              type="button"
              onClick={onOpenCommandPalette}
              title="Open Command Palette (Cmd+K / Ctrl+K)"
              className="hidden sm:inline-flex items-center gap-0.5 h-5 px-1.5 text-[10px] font-mono font-medium text-slate-500 bg-white border border-slate-200/90 rounded-[5px] hover:border-slate-300 hover:text-slate-800 dark:text-slate-400 dark:bg-slate-800 dark:border-slate-700 dark:hover:border-slate-600 dark:hover:text-slate-200 transition-colors"
            >
              ⌘K
            </button>
          </div>
        </div>
        {isContactsView && (
          <button
            type="button"
            onClick={onOpenSmartFilter}
            title="Save current view as Smart Filter"
            className={secondaryBtnCls}
          >
            <Filter className="w-3.5 h-3.5 text-slate-500 dark:text-slate-400" />
            <span className="hidden xl:inline">Save Filter</span>
          </button>
        )}
      </div>

      <div className="flex items-center gap-1.5 shrink-0">
        {duplicateCount > 0 && (
          <button
            type="button"
            onClick={onOpenDuplicates}
            className="inline-flex items-center gap-1.5 h-8 px-2.5 rounded-lg text-xs font-medium bg-rose-50/70 text-rose-700 border border-rose-200/80 hover:bg-rose-50 hover:border-rose-300 dark:bg-rose-500/15 dark:text-rose-300 dark:border-rose-500/30 dark:hover:bg-rose-500/20 transition-colors tabular-nums shrink-0"
          >
            <Sparkles className="w-3.5 h-3.5 text-rose-500 dark:text-rose-400" />
            <span>{duplicateCount === 1 ? '1 Duplicate' : `${duplicateCount} Duplicates`}</span>
          </button>
        )}

        <div className="relative flex items-center gap-1.5" ref={menuRef}>
          {(onExportCsv || onExportVcf) && (
            <div className="relative">
              <button
                type="button"
                onClick={() => setOpenMenu((m) => (m === 'export' ? null : 'export'))}
                title="Export visible contacts"
                className={`${secondaryBtnCls} ${openMenu === 'export' ? 'bg-slate-100 border-slate-300 text-slate-900 dark:bg-slate-800 dark:border-slate-600 dark:text-white' : ''}`}
              >
                <Download className="w-3.5 h-3.5 text-slate-500 dark:text-slate-400" />
                <span className="hidden lg:inline">Export</span>
              </button>
              {openMenu === 'export' && (
                <div className="absolute right-0 mt-1.5 w-52 rounded-xl bg-white border border-slate-200/80 shadow-lg dark:bg-[#111827] dark:border-slate-700/80 dark:shadow-[0_12px_32px_-8px_rgba(0,0,0,0.6)] p-1.5 z-50">
                  <div className="px-2.5 py-1.5 text-[10px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500 tabular-nums">
                    Export {visibleCount} visible
                  </div>
                  {onExportCsv && (
                    <button
                      type="button"
                      onClick={() => { setOpenMenu(null); onExportCsv(); }}
                      className="w-full text-left px-2.5 py-1.5 rounded-lg text-xs font-medium text-slate-700 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-200 dark:hover:bg-slate-800 dark:hover:text-white transition-colors"
                    >
                      CSV spreadsheet (.csv)
                    </button>
                  )}
                  {onExportVcf && (
                    <button
                      type="button"
                      onClick={() => { setOpenMenu(null); onExportVcf(); }}
                      className="w-full text-left px-2.5 py-1.5 rounded-lg text-xs font-medium text-slate-700 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-200 dark:hover:bg-slate-800 dark:hover:text-white transition-colors"
                    >
                      vCard archive (.vcf)
                    </button>
                  )}
                </div>
              )}
            </div>
          )}

          <div className="relative">
            <button
              type="button"
              onClick={() => setOpenMenu((m) => (m === 'prefs' ? null : 'prefs'))}
              title="Display preferences"
              className={`${secondaryBtnCls} ${openMenu === 'prefs' ? 'bg-slate-100 border-slate-300 text-slate-900 dark:bg-slate-800 dark:border-slate-600 dark:text-white' : ''}`}
            >
              <SlidersHorizontal className="w-3.5 h-3.5 text-slate-500 dark:text-slate-400" />
              <span className="hidden md:inline">Display</span>
            </button>
            {openMenu === 'prefs' && (
              <div className="absolute right-0 mt-1.5 w-64 max-h-[80vh] overflow-y-auto custom-scrollbar rounded-xl bg-white border border-slate-200/80 shadow-lg dark:bg-[#111827] dark:border-slate-700/80 dark:shadow-[0_12px_32px_-8px_rgba(0,0,0,0.6)] p-3 z-50 space-y-3">
                <div>
                  <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500 mb-1.5">Appearance</div>
                  <div className="grid grid-cols-3 gap-1 p-0.5 rounded-lg bg-slate-100/90 border border-slate-200/60 dark:bg-slate-900 dark:border-slate-700/80">
                    {THEME_OPTIONS.map((opt) => {
                      const Icon = opt.icon;
                      const active = theme === opt.value;
                      return (
                        <button
                          key={opt.value}
                          type="button"
                          onClick={() => onChangeTheme(opt.value)}
                          className={`inline-flex items-center justify-center gap-1 py-1 rounded-md text-xs font-medium transition-all ${
                            active
                              ? 'bg-white text-slate-900 shadow-sm ring-1 ring-slate-200/80 dark:bg-slate-700 dark:text-white dark:ring-slate-600'
                              : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-200'
                          }`}
                        >
                          <Icon className="w-3 h-3" />
                          <span>{opt.label}</span>
                        </button>
                      );
                    })}
                  </div>
                </div>
                <div>
                  <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500 mb-1.5">Name Format</div>
                  <div className="grid grid-cols-2 gap-1 p-0.5 rounded-lg bg-slate-100/90 border border-slate-200/60 dark:bg-slate-900 dark:border-slate-700/80">
                    {NAME_FORMATS.map((opt) => {
                      const active = viewPrefs.nameFormat === opt.value;
                      return (
                        <button
                          key={opt.value}
                          type="button"
                          onClick={() => onChangeViewPrefs({ ...viewPrefs, nameFormat: opt.value })}
                          className={`py-1 rounded-md text-xs font-medium transition-all ${
                            active
                              ? 'bg-white text-slate-900 shadow-sm ring-1 ring-slate-200/80 dark:bg-slate-700 dark:text-white dark:ring-slate-600'
                              : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-200'
                          }`}
                        >
                          {opt.label}
                        </button>
                      );
                    })}
                  </div>
                </div>
                {isContactsView && (
                  <div>
                    <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500 mb-1.5">Row Spacing</div>
                    <div className="grid grid-cols-2 gap-1 p-0.5 rounded-lg bg-slate-100/90 border border-slate-200/60 dark:bg-slate-900 dark:border-slate-700/80">
                      {DENSITY_OPTIONS.map((opt) => {
                        const active = (viewPrefs.density ?? 'comfy') === opt.value;
                        return (
                          <button
                            key={opt.value}
                            type="button"
                            onClick={() => onChangeViewPrefs({ ...viewPrefs, density: opt.value })}
                            className={`py-1 rounded-md text-xs font-medium transition-all ${
                              active
                                ? 'bg-white text-slate-900 shadow-sm ring-1 ring-slate-200/80 dark:bg-slate-700 dark:text-white dark:ring-slate-600'
                                : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-200'
                            }`}
                          >
                            {opt.label}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                )}
                <div>
                  <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500 mb-1">Sort Order</div>
                  <div className="space-y-0.5">
                    {SORT_OPTIONS.map((opt) => {
                      const active = viewPrefs.sortBy === opt.value;
                      return (
                        <button
                          key={opt.value}
                          type="button"
                          onClick={() => { onChangeViewPrefs({ ...viewPrefs, sortBy: opt.value }); setOpenMenu(null); }}
                          className={`w-full flex items-center justify-between px-2.5 py-1.5 rounded-lg text-xs font-medium transition-colors ${
                            active
                              ? 'bg-slate-100 text-slate-900 dark:bg-slate-800 dark:text-white'
                              : 'text-slate-600 hover:bg-slate-50 hover:text-slate-900 dark:text-slate-400 dark:hover:bg-slate-800/60 dark:hover:text-slate-200'
                          }`}
                        >
                          <span>{opt.label}</span>
                          {active && <Check className="w-3.5 h-3.5 text-slate-700 dark:text-slate-300" />}
                        </button>
                      );
                    })}
                  </div>
                </div>
                {onToggleColumn && (
                  <div className="pt-2.5 border-t border-slate-100 dark:border-slate-800">
                    <ColumnsChecklist
                      visibleColumns={visibleColumns}
                      onToggleColumn={onToggleColumn}
                      onResetColumns={onResetColumns}
                      hasCustomWidths={hasCustomColumnWidths}
                      onResetWidths={onResetColumnWidths}
                      showHeader
                      showLockedName
                    />
                  </div>
                )}
              </div>
            )}
          </div>
        </div>

        {pendingChanges > 0 && !syncing && (
          <PendingChangesPopover
            pendingChanges={pendingChanges}
            syncing={syncing}
            onSyncNow={onSyncNow}
            align="right"
            className="hidden md:inline-flex"
          />
        )}

        <button
          type="button"
          onClick={onSyncNow}
          disabled={syncing}
          title={
            pendingChanges > 0
              ? `Sync ${pendingChanges} pending local ${pendingChanges === 1 ? 'change' : 'changes'} (S)`
              : 'Sync all connected sources (S)'
          }
          className={
            pendingChanges > 0 && !syncing
              ? 'inline-flex items-center justify-center gap-1.5 h-8 px-2.5 rounded-lg text-xs font-medium text-amber-800 bg-amber-50/90 border border-amber-300/90 hover:bg-amber-100/90 hover:text-amber-900 hover:border-amber-400 dark:text-amber-200 dark:bg-amber-500/15 dark:border-amber-500/40 dark:hover:bg-amber-500/25 dark:hover:text-amber-100 transition-colors shrink-0 tabular-nums disabled:opacity-60'
              : `${secondaryBtnCls} disabled:opacity-60`
          }
        >
          {pendingChanges > 0 && !syncing && (
            <span className="w-1.5 h-1.5 rounded-full bg-amber-500 shrink-0" aria-hidden="true" />
          )}
          <RefreshCw
            className={`w-3.5 h-3.5 ${
              pendingChanges > 0 && !syncing
                ? 'text-amber-600 dark:text-amber-400'
                : 'text-slate-500 dark:text-slate-400'
            } ${syncing ? 'animate-spin' : ''}`}
          />
          <span className="hidden sm:inline">
            {syncing ? 'Syncing...' : pendingChanges > 0 ? `Sync Now (${pendingChanges})` : 'Sync Now'}
          </span>
          {!syncing && pendingChanges > 0 && (
            <span className="sm:hidden inline-flex items-center justify-center min-w-[16px] h-4 px-1 rounded-full text-[10px] font-semibold bg-amber-500 text-white">
              {pendingChanges}
            </span>
          )}
        </button>

        <div className="w-px h-5 bg-slate-200/80 dark:bg-slate-700/80 mx-0.5 hidden sm:block" />

        <button
          type="button"
          onClick={onNewContact}
          title="New Contact (N)"
          className="inline-flex items-center justify-center gap-1 h-8 px-3 rounded-lg text-xs font-medium bg-[#2563EB] text-white hover:bg-blue-700 active:bg-blue-800 dark:hover:bg-blue-500 transition-colors shrink-0"
        >
          <Plus className="w-3.5 h-3.5 stroke-[2.25]" />
          <span>New</span>
        </button>

        <button
          type="button"
          onClick={onOpenHelp}
          title="Help & Documentation"
          aria-label="Help & Documentation"
          className="inline-flex items-center justify-center w-8 h-8 rounded-lg text-slate-500 bg-transparent hover:bg-slate-100 hover:text-slate-800 dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-slate-100 transition-colors shrink-0"
        >
          <HelpCircle className="w-4 h-4" />
        </button>
      </div>
    </header>
  );
};
