import React from 'react';
import {
  Archive, Bookmark, Building2, Cloud, Folder, GitMerge, HelpCircle, LayoutDashboard,
  MailWarning, Pencil, PhoneOff, Pin, Plus, Trash2, Users,
} from 'lucide-react';
import { ContactGroup, GroupProvider, SmartFilter } from '../types';
import { SmartFilterId } from './DashboardView';

export type WorkspaceView = 'dashboard' | 'contacts' | 'sync_sources' | 'backups';

const GROUP_SCOPE_META: Record<GroupProvider, { label: string; title: string; cls: string }> = {
  local: { label: 'Local', title: 'Local list (not synced to cloud)', cls: 'bg-slate-100/80 dark:bg-slate-800/80 text-slate-600 dark:text-slate-400 ring-slate-200/90 dark:ring-slate-700/80' },
  macos: { label: 'macOS', title: 'Synced with macOS Contacts', cls: 'bg-blue-50/80 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300 ring-blue-200/80 dark:ring-blue-500/30' },
  icloud: { label: 'iCloud', title: 'Synced with iCloud', cls: 'bg-sky-50/80 dark:bg-sky-500/15 text-sky-700 dark:text-sky-300 ring-sky-200/80 dark:ring-sky-500/30' },
  google: { label: 'Google', title: 'Synced with Google', cls: 'bg-emerald-50/80 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 ring-emerald-200/80 dark:ring-emerald-500/30' },
  m365: { label: 'M365', title: 'Synced with Microsoft 365', cls: 'bg-indigo-50/80 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300 ring-indigo-200/80 dark:ring-indigo-500/30' },
};

interface SidebarProps {
  activeView: WorkspaceView;
  smartFilter: SmartFilterId;
  activeGroupId: string | null;
  activeCustomFilterId: string | null;
  customFilters: SmartFilter[];
  customFilterCounts: Record<string, number>;
  groupMemberCounts: Record<string, number>;
  totalContacts: number;
  pinnedCount: number;
  duplicateCount: number;
  missingPhoneCount: number;
  missingEmailCount: number;
  noCompanyCount: number;
  hasConnectedProviders: boolean;
  backupCount: number;
  groups: ContactGroup[];
  onSelectView: (view: WorkspaceView) => void;
  onSelectSmartFilter: (filter: SmartFilterId) => void;
  onSelectCustomFilter: (filter: SmartFilter) => void;
  onCreateSmartFilter: () => void;
  onEditSmartFilter: (filter: SmartFilter) => void;
  onDeleteSmartFilter: (id: string) => void;
  onSelectGroup: (groupId: string) => void;
  onCreateGroup: () => void;
  onEditGroup: (group: ContactGroup) => void;
  onDeleteGroup: (id: string) => void;
  onOpenDuplicates: () => void;
  onOpenHelp: () => void;
}

const navCls = (active: boolean) =>
  `w-full flex items-center justify-between px-2.5 h-8 rounded-lg text-xs transition-colors ${
    active
      ? 'bg-white dark:bg-[#111827] text-slate-900 dark:text-slate-100 font-semibold ring-1 ring-inset ring-slate-200/90 dark:ring-slate-700/80 shadow-[0_1px_2px_rgba(15,23,42,0.03)]'
      : 'text-slate-600 dark:text-slate-400 font-medium hover:bg-slate-200/50 hover:text-slate-900 dark:hover:text-white'
  }`;

const iconCls = (active: boolean) =>
  `w-3.5 h-3.5 shrink-0 ${active ? 'text-slate-800 dark:text-slate-200' : 'text-slate-400 dark:text-slate-500'}`;

const pillCls = (active: boolean) =>
  `text-[10px] font-medium px-1.5 py-0.5 rounded-md shrink-0 tabular-nums leading-none ${
    active ? 'bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300' : 'text-slate-400 dark:text-slate-500'
  }`;

const actionBtnCls = (danger = false) =>
  `p-1 rounded transition-colors ${
    danger
      ? 'text-slate-400 dark:text-slate-500 hover:text-rose-600 hover:bg-rose-50 dark:hover:bg-rose-500/20'
      : 'text-slate-400 dark:text-slate-500 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-200/70 dark:hover:bg-slate-700/70'
  }`;

export const Sidebar: React.FC<SidebarProps> = ({
  activeView, smartFilter, activeGroupId, activeCustomFilterId, customFilters, customFilterCounts,
  groupMemberCounts, totalContacts, pinnedCount, duplicateCount, missingPhoneCount, missingEmailCount,
  noCompanyCount, hasConnectedProviders, backupCount, groups, onSelectView, onSelectSmartFilter,
  onSelectCustomFilter, onCreateSmartFilter, onEditSmartFilter, onDeleteSmartFilter,
  onSelectGroup, onCreateGroup, onEditGroup, onDeleteGroup, onOpenDuplicates, onOpenHelp,
}) => {
  const isAllContactsActive = activeView === 'contacts' && smartFilter === 'all' && !activeGroupId && !activeCustomFilterId;
  const isDashboardActive = activeView === 'dashboard';
  const isContactScoped = activeView === 'contacts';

  return (
    <aside className="w-56 shrink-0 border-r border-slate-200/80 dark:border-slate-800 bg-[#F8FAFC] dark:bg-[#0B0F17] flex flex-col overflow-y-auto custom-scrollbar">
      <div className="px-3.5 pt-3 pb-2 border-b border-slate-200/70 dark:border-slate-800 flex items-center gap-2.5">
        <img src="./favicon.svg" alt="ContactsCraft" className="w-6 h-6 rounded-md shrink-0" />
        <span className="text-sm font-semibold tracking-tight text-slate-900 dark:text-slate-100 truncate">ContactsCraft</span>
      </div>
      <div className="p-2.5 space-y-5 flex-1">
        <div className="space-y-0.5">
          <div className="px-2.5 pb-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500">Workspace</div>
          <button type="button" onClick={() => onSelectView('dashboard')} className={navCls(isDashboardActive)}>
            <span className="flex items-center gap-2"><LayoutDashboard className={iconCls(isDashboardActive)} /> Dashboard</span>
          </button>
          <button type="button" onClick={() => onSelectView('contacts')} className={navCls(isAllContactsActive)}>
            <span className="flex items-center gap-2"><Users className={iconCls(isAllContactsActive)} /> All Contacts</span>
            <span className={pillCls(isAllContactsActive)}>{totalContacts}</span>
          </button>
          <button type="button" onClick={() => onSelectView('sync_sources')} className={navCls(activeView === 'sync_sources')}>
            <span className="flex items-center gap-2"><Cloud className={iconCls(activeView === 'sync_sources')} /> Sync Sources</span>
            {hasConnectedProviders && (
              <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 ring-2 ring-emerald-500/20 shrink-0" title="Providers connected" />
            )}
          </button>
          <button type="button" onClick={() => onSelectView('backups')} className={navCls(activeView === 'backups')}>
            <span className="flex items-center gap-2"><Archive className={iconCls(activeView === 'backups')} /> Backups</span>
            <span className={pillCls(activeView === 'backups')}>{backupCount}</span>
          </button>
        </div>

        <div className="space-y-0.5">
          <div className="px-2.5 pb-1.5 flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500">Smart Filters</span>
            <button
              type="button"
              onClick={onCreateSmartFilter}
              title="Create Smart Filter"
              aria-label="Create Smart Filter"
              className="p-0.5 rounded text-slate-400 dark:text-slate-500 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-200/60 dark:hover:bg-slate-700/70 transition-colors"
            >
              <Plus className="w-3.5 h-3.5" />
            </button>
          </div>
          {(() => {
            const pinnedActive = smartFilter === 'pinned' && !activeCustomFilterId && isContactScoped;
            const missingPhoneActive = smartFilter === 'missing_phone' && !activeCustomFilterId && isContactScoped;
            const missingEmailActive = smartFilter === 'missing_email' && !activeCustomFilterId && isContactScoped;
            const noCompanyActive = smartFilter === 'no_company' && !activeCustomFilterId && isContactScoped;
            return (
              <>
                <button type="button" onClick={() => onSelectSmartFilter('pinned')} className={navCls(pinnedActive)}>
                  <span className="flex items-center gap-2"><Pin className={iconCls(pinnedActive)} /> Pinned</span>
                  <span className={pillCls(pinnedActive)}>{pinnedCount}</span>
                </button>
                <button
                  type="button"
                  onClick={onOpenDuplicates}
                  className="w-full flex items-center justify-between px-2.5 h-8 rounded-lg text-xs font-medium text-slate-600 dark:text-slate-400 hover:bg-slate-200/50 hover:text-slate-900 dark:hover:text-white transition-colors"
                >
                  <span className="flex items-center gap-2">
                    <GitMerge className={`w-3.5 h-3.5 shrink-0 ${duplicateCount > 0 ? 'text-rose-500' : 'text-slate-400 dark:text-slate-500'}`} />
                    Duplicates
                  </span>
                  <span className={`text-[10px] font-medium px-1.5 py-0.5 rounded-md tabular-nums leading-none ${
                    duplicateCount > 0 ? 'bg-rose-50 dark:bg-rose-500/15 text-rose-700 dark:text-rose-300 ring-1 ring-inset ring-rose-200/80 dark:ring-rose-500/30' : 'text-slate-400 dark:text-slate-500'
                  }`}>
                    {duplicateCount}
                  </span>
                </button>
                <button type="button" onClick={() => onSelectSmartFilter('missing_phone')} className={navCls(missingPhoneActive)}>
                  <span className="flex items-center gap-2"><PhoneOff className={iconCls(missingPhoneActive)} /> Missing Phone</span>
                  <span className={pillCls(missingPhoneActive)}>{missingPhoneCount}</span>
                </button>
                <button type="button" onClick={() => onSelectSmartFilter('missing_email')} className={navCls(missingEmailActive)}>
                  <span className="flex items-center gap-2"><MailWarning className={iconCls(missingEmailActive)} /> Missing Email</span>
                  <span className={pillCls(missingEmailActive)}>{missingEmailCount}</span>
                </button>
                <button type="button" onClick={() => onSelectSmartFilter('no_company')} className={navCls(noCompanyActive)}>
                  <span className="flex items-center gap-2"><Building2 className={iconCls(noCompanyActive)} /> No Company</span>
                  <span className={pillCls(noCompanyActive)}>{noCompanyCount}</span>
                </button>
              </>
            );
          })()}

          {customFilters.length > 0 && (
            <div className="pt-1.5 mt-1.5 border-t border-slate-200/70 dark:border-slate-800 space-y-0.5">
              {customFilters.map((sf) => {
                const active = activeCustomFilterId === sf.id && isContactScoped;
                return (
                  <div
                    key={sf.id}
                    className={`group flex items-center h-8 rounded-lg pr-1.5 transition-colors ${
                      active
                        ? 'bg-white dark:bg-[#111827] text-slate-900 dark:text-slate-100 font-semibold ring-1 ring-inset ring-slate-200/90 dark:ring-slate-700/80 shadow-[0_1px_2px_rgba(15,23,42,0.03)]'
                        : 'text-slate-600 dark:text-slate-400 font-medium hover:bg-slate-200/50 hover:text-slate-900 dark:hover:text-white'
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => onSelectCustomFilter(sf)}
                      className="flex-1 flex items-center gap-2 px-2.5 h-full text-xs min-w-0 text-left"
                    >
                      <Bookmark className={iconCls(active)} />
                      <span className="truncate">{sf.name}</span>
                    </button>
                    <div className="hidden group-hover:flex items-center gap-0.5 shrink-0">
                      <button type="button" onClick={() => onEditSmartFilter(sf)} title="Edit / Rename filter" className={actionBtnCls()}>
                        <Pencil className="w-3 h-3" />
                      </button>
                      <button type="button" onClick={() => onDeleteSmartFilter(sf.id)} title="Delete filter" className={actionBtnCls(true)}>
                        <Trash2 className="w-3 h-3" />
                      </button>
                    </div>
                    <span className={`group-hover:hidden ${pillCls(active)}`}>{customFilterCounts[sf.id] ?? 0}</span>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        <div className="space-y-0.5">
          <div className="px-2.5 pb-1.5 flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500">Groups / Lists</span>
            <button
              type="button"
              onClick={onCreateGroup}
              title="Create Group / List"
              aria-label="Create Group / List"
              className="p-0.5 rounded text-slate-400 dark:text-slate-500 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-200/60 dark:hover:bg-slate-700/70 transition-colors"
            >
              <Plus className="w-3.5 h-3.5" />
            </button>
          </div>
          {groups.length === 0 ? (
            <button
              type="button"
              onClick={onCreateGroup}
              className="w-full px-2.5 py-2 text-left text-xs text-slate-400 dark:text-slate-500 hover:text-slate-700 dark:hover:text-slate-200 transition-colors rounded-lg hover:bg-slate-200/40"
            >
              + Create your first group
            </button>
          ) : (
            groups.map((grp) => {
              const active = activeGroupId === grp.id && isContactScoped;
              const count = groupMemberCounts[grp.id] ?? grp.members.length;
              const scope = GROUP_SCOPE_META[grp.provider ?? 'local'] ?? GROUP_SCOPE_META.local;
              return (
                <div
                  key={grp.id}
                  className={`group flex items-center h-8 rounded-lg pr-1.5 transition-colors ${
                    active
                      ? 'bg-white dark:bg-[#111827] text-slate-900 dark:text-slate-100 font-semibold ring-1 ring-inset ring-slate-200/90 dark:ring-slate-700/80 shadow-[0_1px_2px_rgba(15,23,42,0.03)]'
                      : 'text-slate-600 dark:text-slate-400 font-medium hover:bg-slate-200/50 hover:text-slate-900 dark:hover:text-white'
                  }`}
                >
                  <button
                    type="button"
                    onClick={() => onSelectGroup(grp.id)}
                    className="flex-1 flex items-center gap-2 px-2.5 h-full text-xs min-w-0 text-left"
                  >
                    <Folder className={iconCls(active)} />
                    <span className="truncate">{grp.name}</span>
                  </button>
                  <div className="hidden group-hover:flex items-center gap-0.5 shrink-0">
                    <button type="button" onClick={() => onEditGroup(grp)} title="Edit / Rename group" className={actionBtnCls()}>
                      <Pencil className="w-3 h-3" />
                    </button>
                    <button type="button" onClick={() => onDeleteGroup(grp.id)} title="Delete group" className={actionBtnCls(true)}>
                      <Trash2 className="w-3 h-3" />
                    </button>
                  </div>
                  <div className="group-hover:hidden flex items-center gap-1 shrink-0">
                    <span
                      title={scope.title}
                      className={`text-[9px] font-medium leading-none px-1.5 py-0.5 rounded-[5px] ring-1 ring-inset ${scope.cls}`}
                    >
                      {scope.label}
                    </span>
                    <span className={pillCls(active)}>{count}</span>
                  </div>
                </div>
              );
            })
          )}
        </div>
      </div>

      <div className="p-2.5 border-t border-slate-200/70 dark:border-slate-800">
        <button type="button" onClick={onOpenHelp} className={navCls(false)}>
          <span className="flex items-center gap-2"><HelpCircle className="w-3.5 h-3.5 text-slate-400 dark:text-slate-500" /> Help & Docs</span>
        </button>
      </div>
    </aside>
  );
};
