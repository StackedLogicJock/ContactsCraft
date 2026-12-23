import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { X } from 'lucide-react';
import {
  bulkTagContacts, checkHealth, createContact, deleteContact, deleteGroup, deleteSmartFilter,
  getAccounts, getActivity, getBackups, getBridgeMode, getContacts, getDuplicates, getGroups, getSmartFilters,
  importContactsFile, oauthConnectAccount, restoreBackup, triggerSync, updateContact, uploadContactAvatar,
} from './api';
import {
  AccountConfig, ActivityEvent, BackupEntry, BridgeMode, CanonicalContact, ContactGroup,
  DuplicateCluster, EtagConflictError, ProviderId, SmartFilter, SmartFilterRule, ViewPreferences,
} from './types';
import {
  buildRulesFromActiveView, computeCustomFilterCounts, computeGroupMemberCounts,
  computeHygieneCounts, computeSourceCounts, filterContactsView, SourceFilterId,
} from './smartFilterUtils';
import {
  buildRulesFromColumnFilters, ColumnFilters, createEmptyColumnFilters,
  EMPTY_SOURCES_FILTER, sidebarSourceFromColumnFilter, sourcesFilterFromSidebar,
} from './columnFilterUtils';
import { exportContactsCsv, exportContactsVcf } from './exportUtils';
import { useTheme } from './useTheme';
import { useResizableListWidth, useWorkspaceShortcuts } from './useWorkspaceKeyboard';
import { HeaderBar } from './components/HeaderBar';
import { Sidebar, WorkspaceView } from './components/Sidebar';
import { ContactsTable } from './components/ContactsTable';
import { DashboardView, SmartFilterId } from './components/DashboardView';
import { SyncSourcesView } from './components/SyncSourcesView';
import { BackupsView } from './components/BackupsView';
import { AddSourceModal } from './components/AddSourceModal';
import { InspectorDrawer } from './components/InspectorDrawer';
import { DedupeModal } from './components/DedupeModal';
import { HelpModal } from './components/HelpModal';
import { SmartFilterModal } from './components/SmartFilterModal';
import { CreateGroupModal } from './components/CreateGroupModal';
import { CommandPaletteModal } from './components/CommandPaletteModal';
import { BridgeStatusModal } from './components/BridgeStatusModal';
import { LinkedInImportModal } from './components/LinkedInImportModal';
import { ReconnectBanner } from './components/ReconnectBanner';
import { SyncActivityLogPanel } from './components/SyncActivityLogPanel';

const PREFS_KEY = 'contactscraft_view_prefs';
const DEFAULT_PREFS: ViewPreferences = { nameFormat: 'first_last', sortBy: 'name' };
const loadStored = <T,>(k: string, fb: T): T => {
  try {
    const r = localStorage.getItem(k);
    return r ? (JSON.parse(r) as T) : fb;
  } catch {
    return fb;
  }
};
const emptyDraft = (): CanonicalContact => ({
  id: crypto.randomUUID(),
  first_name: '',
  last_name: '',
  company: '',
  title: '',
  emails: [{ label: 'Work', email: '' }],
  phones: [{ label: 'Mobile', number: '' }],
  addresses: [],
  groups: [],
  tags: [],
  notes: '',
  source_accounts: {},
  links: {},
});

const formatSortName = (c: CanonicalContact, fmt: ViewPreferences['nameFormat']) => {
  const first = (c.first_name ?? '').trim();
  const last = (c.last_name ?? '').trim();
  return fmt === 'last_first'
    ? [last, first].filter(Boolean).join(', ') || 'Unnamed'
    : `${first} ${last}`.trim() || 'Unnamed';
};

const App: React.FC = () => {
  const [mode, setMode] = useState<BridgeMode>('local');
  const [contacts, setContacts] = useState<CanonicalContact[]>([]);
  const [groups, setGroups] = useState<ContactGroup[]>([]);
  const [customFilters, setCustomFilters] = useState<SmartFilter[]>([]);
  const [duplicates, setDuplicates] = useState<DuplicateCluster[]>([]);
  const [accounts, setAccounts] = useState<AccountConfig[]>([]);
  const [activity, setActivity] = useState<ActivityEvent[]>([]);
  const [backups, setBackups] = useState<BackupEntry[]>([]);
  const [activeView, setActiveView] = useState<WorkspaceView>('dashboard');
  const [smartFilter, setSmartFilter] = useState<SmartFilterId>('all');
  const [activeGroupId, setActiveGroupId] = useState<string | null>(null);
  const [activeCustomFilterId, setActiveCustomFilterId] = useState<string | null>(null);
  const [providerFilter, setProviderFilter] = useState<SourceFilterId>('');
  const [columnFilters, setColumnFilters] = useState<ColumnFilters>(() => createEmptyColumnFilters());
  const [viewPrefs, setViewPrefs] = useState<ViewPreferences>(() => loadStored(PREFS_KEY, DEFAULT_PREFS));
  const [search, setSearch] = useState('');
  const [selectedContact, setSelectedContact] = useState<CanonicalContact | null>(null);
  const [isCreating, setIsCreating] = useState(false);
  const [openParseOnSelect, setOpenParseOnSelect] = useState(false);
  const [checkedIds, setCheckedIds] = useState<Set<string>>(new Set());
  const [syncing, setSyncing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [conflictMsg, setConflictMsg] = useState<string | null>(null);
  const [toast, setToast] = useState<{ message: string; undoBackup?: BackupEntry | null } | null>(null);
  const [showPalette, setShowPalette] = useState(false);
  const [showDuplicates, setShowDuplicates] = useState(false);
  const [manualMergeIds, setManualMergeIds] = useState<string[] | null>(null);
  const [showHelp, setShowHelp] = useState(false);
  const [showBridgeModal, setShowBridgeModal] = useState(false);
  const [showLinkedInImport, setShowLinkedInImport] = useState(false);
  const [addSourceOpen, setAddSourceOpen] = useState(false);
  const [addSourceProvider, setAddSourceProvider] = useState<ProviderId | null>(null);
  const [reconnectingId, setReconnectingId] = useState<string | null>(null);
  const [activityRefreshKey, setActivityRefreshKey] = useState(0);
  const [sfModal, setSfModal] = useState<{
    open: boolean; editing: SmartFilter | null; initialRules?: SmartFilterRule[]; initialMatchMode?: 'all' | 'any';
  }>({ open: false, editing: null });
  const [groupModal, setGroupModal] = useState<{ open: boolean; editing: ContactGroup | null; initialMembers?: string[] }>({ open: false, editing: null });
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const toastTimerRef = useRef<number | null>(null);
  const { listWidth, resizing, isDesktop, startResize, resetWidth } = useResizableListWidth();
  const { theme, setTheme, isDark, toggleTheme } = useTheme();

  const notify = useCallback((message: string, undoBackup?: BackupEntry | null) => {
    if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
    setToast({ message, undoBackup: undoBackup ?? null });
    toastTimerRef.current = window.setTimeout(() => setToast(null), undoBackup ? 6500 : 3500);
  }, []);

  const clearSelection = useCallback(() => {
    setSelectedContact(null);
    setIsCreating(false);
    setOpenParseOnSelect(false);
    setConflictMsg(null);
  }, []);

  const ensureContactView = useCallback(() => {
    if (activeView !== 'contacts') setActiveView('contacts');
  }, [activeView]);

  const selectContact = useCallback((c: CanonicalContact) => {
    setSelectedContact(c);
    setIsCreating(false);
    setOpenParseOnSelect(false);
    setConflictMsg(null);
  }, []);

  const loadAll = useCallback(async () => {
    const health = await checkHealth();
    setMode(health.mode);
    const results = await Promise.allSettled([
      getContacts(), getGroups(), getSmartFilters(), getDuplicates(), getAccounts(), getActivity(), getBackups(),
    ]);
    const [cRes, gRes, sfRes, dRes, aRes, actRes, bksRes] = results;
    const firstErr = results.find((r): r is PromiseRejectedResult => r.status === 'rejected');
    if (firstErr) {
      notify(firstErr.reason instanceof Error ? firstErr.reason.message : 'Failed to load some bridge data');
    }
    const c = cRes.status === 'fulfilled' ? cRes.value : [];
    if (cRes.status === 'fulfilled') setContacts(cRes.value);
    if (gRes.status === 'fulfilled') setGroups(gRes.value);
    if (sfRes.status === 'fulfilled') setCustomFilters(sfRes.value);
    if (dRes.status === 'fulfilled') setDuplicates(dRes.value);
    if (aRes.status === 'fulfilled') setAccounts(aRes.value);
    if (actRes.status === 'fulfilled') setActivity(actRes.value);
    const bks = bksRes.status === 'fulfilled' ? bksRes.value : [];
    if (bksRes.status === 'fulfilled') setBackups(bksRes.value);
    const currentMode = getBridgeMode();
    setMode(currentMode);
    setActivityRefreshKey((k) => k + 1);
    return { mode: currentMode, contacts: c, latestBackup: bks[0] ?? null };
  }, [notify]);

  useEffect(() => { loadAll(); }, [loadAll]);
  useEffect(() => { localStorage.setItem(PREFS_KEY, JSON.stringify(viewPrefs)); }, [viewPrefs]);

  useEffect(() => {
    if (mode === 'live') return;
    const probe = async () => {
      const h = await checkHealth();
      if (h.mode === 'live') {
        await loadAll();
        notify('Connected to local ContactsCraft Bridge');
      }
    };
    const timer = window.setInterval(probe, 15000);
    window.addEventListener('focus', probe);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener('focus', probe);
    };
  }, [mode, loadAll, notify]);

  const handleRetryBridge = useCallback(async (): Promise<BridgeMode> => {
    const res = await loadAll();
    return res.mode;
  }, [loadAll]);

  const runImportFile = useCallback(async (file: File) => {
    const text = await file.text();
    const res = await importContactsFile(file.name, text);
    await loadAll();
    notify(
      res.skipped > 0
        ? `Imported ${res.imported} contacts from ${file.name} (${res.skipped} duplicates skipped)`
        : `Imported ${res.imported} contacts from ${file.name}`,
    );
  }, [loadAll, notify]);

  const handleImportFile = useCallback(async (file: File) => {
    try {
      await runImportFile(file);
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Could not import contacts file');
    }
  }, [runImportFile, notify]);

  const directICloudEnabled = useMemo(() => accounts.some((a) => a.type === 'icloud' && a.enabled), [accounts]);
  const hygiene = useMemo(() => computeHygieneCounts(contacts), [contacts]);
  const sourceCounts = useMemo(() => computeSourceCounts(contacts, directICloudEnabled), [contacts, directICloudEnabled]);
  const customFilterCounts = useMemo(() => computeCustomFilterCounts(contacts, customFilters, groups), [contacts, customFilters, groups]);
  const groupMemberCounts = useMemo(() => computeGroupMemberCounts(contacts, groups), [contacts, groups]);
  const activeCustomFilter = useMemo(() => customFilters.find((f) => f.id === activeCustomFilterId) ?? null, [customFilters, activeCustomFilterId]);

  const filteredContacts = useMemo(
    () => filterContactsView(contacts, groups, {
      activeCustomFilter, providerFilter, activeGroupId, smartFilter, search, directICloudEnabled, columnFilters,
    }),
    [contacts, groups, activeCustomFilter, providerFilter, activeGroupId, smartFilter, search, directICloudEnabled, columnFilters],
  );

  // Match the visual ordering of ContactsTable so ArrowUp/ArrowDown/J/K step sequentially
  const keyboardOrderedContacts = useMemo(() => {
    const dir = viewPrefs.sortBy === 'updated_at' ? -1 : 1;
    return [...filteredContacts].sort((a, b) => {
      if (Boolean(a.pinned) !== Boolean(b.pinned)) return a.pinned ? -1 : 1;
      if (viewPrefs.sortBy === 'updated_at') {
        const diff = (a.last_modified ?? 0) - (b.last_modified ?? 0);
        if (diff !== 0) return diff * dir;
      }
      const keyA = viewPrefs.sortBy === 'company' ? (a.company ?? '').toLowerCase() : formatSortName(a, viewPrefs.nameFormat).toLowerCase();
      const keyB = viewPrefs.sortBy === 'company' ? (b.company ?? '').toLowerCase() : formatSortName(b, viewPrefs.nameFormat).toLowerCase();
      return keyA.localeCompare(keyB) * dir;
    });
  }, [filteredContacts, viewPrefs.nameFormat, viewPrefs.sortBy]);

  const handleSync = useCallback(async () => {
    setSyncing(true);
    try {
      const res = await triggerSync();
      await loadAll();
      notify(`Sync completed (${res.status})`);
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Sync failed');
    } finally {
      setSyncing(false);
    }
  }, [loadAll, notify]);

  const handleReconnectAccount = useCallback(async (acc: AccountConfig) => {
    const ptype = (acc.type || '').toLowerCase();
    if (ptype === 'icloud') {
      setAddSourceProvider('icloud');
      setAddSourceOpen(true);
      return;
    }
    if (ptype !== 'google' && ptype !== 'm365') return;
    setReconnectingId(acc.id);
    try {
      const connected = await oauthConnectAccount(ptype, {});
      await loadAll();
      notify(`Reconnected ${connected.name || acc.name}`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Reconnect failed';
      notify(msg);
      if (/client_id|client id|credentials\.json|offline|bridge/i.test(msg)) {
        setAddSourceProvider(ptype);
        setAddSourceOpen(true);
      }
    } finally {
      setReconnectingId(null);
    }
  }, [loadAll, notify]);

  const handleSelectContactById = useCallback((contactId: string) => {
    const found = contacts.find((c) => c.id === contactId);
    if (!found) {
      notify('Contact is no longer in the address book');
      return;
    }
    setActiveView('contacts');
    setSmartFilter('all');
    setActiveGroupId(null);
    setActiveCustomFilterId(null);
    setProviderFilter('');
    setColumnFilters(createEmptyColumnFilters());
    setSearch('');
    selectContact(found);
  }, [contacts, notify, selectContact]);

  const startNewContact = useCallback((openParse = false) => {
    if (activeView !== 'contacts') setActiveView('contacts');
    setIsCreating(true);
    setOpenParseOnSelect(openParse);
    setConflictMsg(null);
    setSelectedContact(emptyDraft());
  }, [activeView]);

  const handleFilterCompany = useCallback((company: string) => {
    setSearch(company);
    setSmartFilter('all');
    setActiveGroupId(null);
    setActiveCustomFilterId(null);
    setProviderFilter('');
    setColumnFilters((prev) => ({ ...prev, sources: { ...EMPTY_SOURCES_FILTER, providers: [] } }));
    if (activeView !== 'contacts') setActiveView('contacts');
    notify(`Filtered to ${company}`);
  }, [activeView, notify]);

  const handleTogglePalette = useCallback(() => setShowPalette((o) => !o), []);
  const handleShortcutNew = useCallback(() => startNewContact(false), [startNewContact]);

  useWorkspaceShortcuts({
    modalOpen: showPalette || showDuplicates || showHelp || showBridgeModal || addSourceOpen || sfModal.open || groupModal.open,
    canStepList: activeView === 'contacts',
    contacts: keyboardOrderedContacts,
    selectedId: selectedContact?.id ?? null,
    searchInputRef,
    onTogglePalette: handleTogglePalette,
    onSelectContact: selectContact,
    onNewContact: handleShortcutNew,
    onSyncNow: handleSync,
  });

  const handleSave = async (draft: CanonicalContact) => {
    setSaving(true);
    setConflictMsg(null);
    const cleaned = {
      ...draft,
      emails: draft.emails.filter((e) => e.email.trim()),
      phones: draft.phones.filter((p) => p.number.trim()),
      addresses: (draft.addresses ?? []).filter((a) => (a.formatted ?? '').trim() || a.street || a.city || a.state || a.zip || a.country),
    };
    try {
      const saved = isCreating ? await createContact(cleaned) : await updateContact(cleaned.id, cleaned);
      await loadAll();
      selectContact(saved);
      notify(isCreating ? 'Contact created' : 'Contact saved');
    } catch (err) {
      if (err instanceof EtagConflictError) setConflictMsg(err.message);
      else notify(err instanceof Error ? err.message : 'Save failed');
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (contactId: string) => {
    await deleteContact(contactId);
    clearSelection();
    setCheckedIds((prev) => {
      const n = new Set(prev);
      n.delete(contactId);
      return n;
    });
    const { latestBackup } = await loadAll();
    notify('Contact deleted', latestBackup);
  };

  const handleBulkDelete = async () => {
    const ids = Array.from(checkedIds);
    await Promise.all(ids.map((id) => deleteContact(id)));
    if (selectedContact && checkedIds.has(selectedContact.id)) clearSelection();
    setCheckedIds(new Set());
    const { latestBackup } = await loadAll();
    notify(`Deleted ${ids.length} contact${ids.length === 1 ? '' : 's'}`, latestBackup);
  };

  const handleUndoBackup = async (bk: BackupEntry) => {
    setToast(null);
    try {
      const res = await restoreBackup({ provider: bk.provider, filename: bk.filename, mode: 'local_only' });
      await loadAll();
      notify(`Restored ${res.restored_count} contacts from backup`);
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Undo restore failed');
    }
  };

  const handleExportCsv = () => {
    if (!filteredContacts.length) {
      notify('No visible contacts to export');
      return;
    }
    const n = exportContactsCsv(filteredContacts, groups);
    notify(`Exported ${n} contact${n === 1 ? '' : 's'} to CSV`);
  };

  const handleExportVcf = () => {
    if (!filteredContacts.length) {
      notify('No visible contacts to export');
      return;
    }
    const n = exportContactsVcf(filteredContacts, groups);
    notify(`Exported ${n} contact${n === 1 ? '' : 's'} to vCard`);
  };

  const handleTogglePin = async (contact: CanonicalContact) => {
    try {
      const updated = await updateContact(contact.id, { ...contact, pinned: !contact.pinned });
      await loadAll();
      if (selectedContact?.id === updated.id) setSelectedContact(updated);
      notify(updated.pinned ? 'Contact pinned' : 'Contact unpinned');
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Could not update pin');
    }
  };

  const handleDeleteSmartFilter = async (id: string) => {
    try {
      await deleteSmartFilter(id);
      if (activeCustomFilterId === id) setActiveCustomFilterId(null);
      await loadAll();
      notify('Smart filter deleted');
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Could not delete smart filter');
    }
  };

  const handleDeleteGroup = async (id: string) => {
    try {
      await deleteGroup(id);
      if (activeGroupId === id) setActiveGroupId(null);
      await loadAll();
      notify('Group deleted');
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Could not delete group');
    }
  };

  const handleChangeColumnFilters = useCallback((next: ColumnFilters) => {
    setColumnFilters(next);
    setProviderFilter(sidebarSourceFromColumnFilter(next.sources));
  }, []);

  const handleClearColumnFilters = useCallback(() => {
    setColumnFilters(createEmptyColumnFilters());
    setProviderFilter('');
  }, []);

  const handleClearSourceFilter = useCallback(() => {
    setProviderFilter('');
    setColumnFilters((prev) => ({ ...prev, sources: { ...EMPTY_SOURCES_FILTER, providers: [] } }));
  }, []);

  const openSmartFilterModal = () => {
    const rules = buildRulesFromActiveView({
      search, providerFilter, activeGroupId, smartFilter, groups, columnFilters,
    });
    const { suggestAnyMatch } = buildRulesFromColumnFilters(columnFilters);
    const onlyMultiProviderRules =
      suggestAnyMatch && !search.trim() && !activeGroupId && smartFilter === 'all';
    setSfModal({
      open: true,
      editing: null,
      initialRules: rules,
      initialMatchMode: onlyMultiProviderRules ? 'any' : 'all',
    });
  };

  const selectSmartFilterView = (f: SmartFilterId) => {
    setSmartFilter(f);
    setActiveGroupId(null);
    setActiveCustomFilterId(null);
    setProviderFilter('');
    setColumnFilters((prev) => ({ ...prev, sources: { ...EMPTY_SOURCES_FILTER, providers: [] } }));
    ensureContactView();
    clearSelection();
  };

  const selectCustomFilterView = (sf: SmartFilter) => {
    setActiveCustomFilterId(sf.id);
    setSmartFilter('all');
    setActiveGroupId(null);
    setProviderFilter('');
    setColumnFilters((prev) => ({ ...prev, sources: { ...EMPTY_SOURCES_FILTER, providers: [] } }));
    ensureContactView();
    clearSelection();
  };

  const selectSourceFilterView = (source: SourceFilterId) => {
    setProviderFilter(source);
    setColumnFilters((prev) => ({ ...prev, sources: sourcesFilterFromSidebar(source) }));
    setSmartFilter('all');
    setActiveGroupId(null);
    setActiveCustomFilterId(null);
    ensureContactView();
    clearSelection();
  };

  const tableProps = {
    contacts: filteredContacts,
    selectedId: selectedContact?.id ?? null,
    checkedIds,
    viewPrefs,
    groups,
    directICloudEnabled,
    activeSourceFilter: providerFilter,
    onClearSourceFilter: handleClearSourceFilter,
    columnFilters,
    onChangeColumnFilters: handleChangeColumnFilters,
    onClearColumnFilters: handleClearColumnFilters,
    onSelectContact: selectContact,
    onToggleCheck: (id: string) => setCheckedIds((p) => {
      const n = new Set(p);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    }),
    onToggleCheckAll: () => setCheckedIds(
      checkedIds.size === filteredContacts.length ? new Set() : new Set(filteredContacts.map((c) => c.id)),
    ),
    onTogglePin: handleTogglePin,
    onCreateNew: () => startNewContact(false),
    onBulkAddToGroup: async (groupId: string) => {
      const selectedIds = Array.from(checkedIds);
      if (selectedIds.length === 0) return;
      const targetGroup = groups.find((g) => g.id === groupId);
      try {
        const r = await bulkTagContacts(selectedIds, groupId);
        if (r.group) {
          setGroups((prev) => prev.map((g) => (g.id === r.group!.id ? r.group! : g)));
        }
        setCheckedIds(new Set());
        const refreshed = await loadAll();
        setSelectedContact((prev) => {
          if (!prev) return prev;
          return refreshed.contacts.find((c) => c.id === prev.id) ?? prev;
        });
        const count = typeof r.count === 'number' ? r.count : selectedIds.length;
        const label = targetGroup?.name ? `"${targetGroup.name}"` : 'group';
        notify(`Added ${count} ${count === 1 ? 'contact' : 'contacts'} to ${label}`);
      } catch (err) {
        notify(err instanceof Error ? err.message : 'Could not add contacts to group');
      }
    },
    onCreateGroupForSelected: () => setGroupModal({ open: true, editing: null, initialMembers: Array.from(checkedIds) }),
    onBulkDelete: handleBulkDelete,
    onMergeSelected: () => {
      setManualMergeIds(Array.from(checkedIds));
      setShowDuplicates(true);
    },
    onClearChecked: () => setCheckedIds(new Set()),
  };

  const handleUploadAvatar = async (contactId: string, file: File): Promise<CanonicalContact> => {
    const updated = await uploadContactAvatar(contactId, file);
    setContacts((prev) => prev.map((c) => (c.id === updated.id ? updated : c)));
    setSelectedContact((prev) => (prev?.id === updated.id ? updated : prev));
    setActivityRefreshKey((k) => k + 1);
    notify('Contact photo updated');
    return updated;
  };

  const inspectorProps = {
    contact: selectedContact,
    isNew: isCreating,
    initialShowParse: openParseOnSelect,
    directICloudEnabled,
    groups,
    saving,
    conflictMessage: conflictMsg,
    backLabel: 'Contacts',
    onSave: handleSave,
    onDelete: handleDelete,
    onUploadAvatar: handleUploadAvatar,
    onFilterCompany: handleFilterCompany,
    onClose: clearSelection,
    onReloadConflict: async () => {
      const found = (await loadAll()).contacts.find((c) => c.id === selectedContact?.id);
      if (found) setSelectedContact(found);
      setConflictMsg(null);
      notify('Reloaded latest version');
    },
  };

  return (
    <div className="h-screen w-screen flex flex-col overflow-hidden bg-[#F8FAFC] text-slate-900 dark:bg-[#0B0F17] dark:text-slate-100 transition-colors">
      <HeaderBar
        searchQuery={search}
        onSearchChange={(q) => {
          setSearch(q);
          if (q.trim() && activeView !== 'contacts') setActiveView('contacts');
        }}
        searchInputRef={searchInputRef}
        mode={mode}
        syncing={syncing}
        duplicateCount={duplicates.length}
        visibleCount={filteredContacts.length}
        viewPrefs={viewPrefs}
        onChangeViewPrefs={setViewPrefs}
        theme={theme}
        isDark={isDark}
        onChangeTheme={setTheme}
        onToggleTheme={toggleTheme}
        onSyncNow={handleSync}
        onOpenBridgeSettings={() => setShowBridgeModal(true)}
        onOpenAccounts={() => setActiveView('sync_sources')}
        onOpenDuplicates={() => { setManualMergeIds(null); setShowDuplicates(true); }}
        onOpenSmartFilter={openSmartFilterModal}
        onOpenCommandPalette={() => setShowPalette(true)}
        onExportCsv={handleExportCsv}
        onExportVcf={handleExportVcf}
        onOpenHelp={() => setShowHelp(true)}
        onNewContact={() => startNewContact(false)}
      />

      <div className="flex-1 flex min-h-0 overflow-hidden">
        <Sidebar
          activeView={activeView}
          smartFilter={smartFilter}
          activeSourceFilter={providerFilter}
          sourceCounts={sourceCounts}
          activeGroupId={activeGroupId}
          activeCustomFilterId={activeCustomFilterId}
          customFilters={customFilters}
          customFilterCounts={customFilterCounts}
          groupMemberCounts={groupMemberCounts}
          groups={groups}
          totalContacts={contacts.length}
          pinnedCount={hygiene.pinned}
          duplicateCount={duplicates.length}
          missingPhoneCount={hygiene.missingPhone}
          missingEmailCount={hygiene.missingEmail}
          noCompanyCount={hygiene.noCompany}
          hasConnectedProviders={accounts.some((a) => a.enabled)}
          backupCount={backups.length}
          onSelectView={(v) => {
            setActiveView(v);
            setSmartFilter('all');
            setActiveGroupId(null);
            setActiveCustomFilterId(null);
            setProviderFilter('');
            setColumnFilters(createEmptyColumnFilters());
            if (v !== 'contacts') clearSelection();
          }}
          onSelectSmartFilter={selectSmartFilterView}
          onSelectSourceFilter={selectSourceFilterView}
          onSelectCustomFilter={selectCustomFilterView}
          onCreateSmartFilter={() => setSfModal({ open: true, editing: null })}
          onEditSmartFilter={(sf) => setSfModal({ open: true, editing: sf })}
          onDeleteSmartFilter={handleDeleteSmartFilter}
          onSelectGroup={(id) => {
            setActiveGroupId(id);
            setSmartFilter('all');
            setActiveCustomFilterId(null);
            setProviderFilter('');
            setColumnFilters((prev) => ({ ...prev, sources: { ...EMPTY_SOURCES_FILTER, providers: [] } }));
            ensureContactView();
          }}
          onCreateGroup={() => setGroupModal({ open: true, editing: null })}
          onEditGroup={(grp) => setGroupModal({ open: true, editing: grp })}
          onDeleteGroup={handleDeleteGroup}
          onOpenDuplicates={() => { setManualMergeIds(null); setShowDuplicates(true); }}
          onOpenHelp={() => setShowHelp(true)}
        />

        <div className="flex-1 flex flex-col min-w-0 min-h-0 overflow-hidden">
          <ReconnectBanner
            accounts={accounts}
            reconnectingId={reconnectingId}
            onReconnect={handleReconnectAccount}
          />
          <div className="flex-1 flex min-w-0 min-h-0 overflow-hidden">
            {activeView === 'sync_sources' ? (
              <SyncSourcesView
                mode={mode}
                accounts={accounts}
                contacts={contacts}
                onOpenAddSource={(p) => { setAddSourceProvider(p ?? null); setAddSourceOpen(true); }}
                onOpenBridgeSettings={() => setShowBridgeModal(true)}
                onImportFile={handleImportFile}
                onOpenLinkedInImport={() => setShowLinkedInImport(true)}
                onOpenActivity={() => setActiveView('activity')}
                onRefreshAll={async () => { await loadAll(); }}
                onNotify={notify}
              />
            ) : activeView === 'activity' ? (
              <div className="flex-1 h-full overflow-y-auto bg-slate-50/70 dark:bg-[#0B0F1A] p-6 custom-scrollbar">
                <div className="max-w-5xl mx-auto space-y-4">
                  <div>
                    <h1 className="text-xl font-bold text-slate-900 dark:text-slate-50">Activity &amp; Sync Audit</h1>
                    <p className="text-xs text-slate-600 dark:text-slate-300 mt-0.5">
                      Date-grouped sync pulls and pushes, duplicate merges, photo updates, and contact field edits.
                    </p>
                  </div>
                  <SyncActivityLogPanel
                    standalone
                    refreshKey={activityRefreshKey}
                    onSelectContactById={handleSelectContactById}
                    onNotify={notify}
                  />
                </div>
              </div>
            ) : activeView === 'backups' ? (
              <BackupsView
                contacts={contacts}
                onRefreshAll={async () => { await loadAll(); }}
                onNotify={notify}
              />
            ) : activeView === 'dashboard' ? (
              <main className="flex-1 flex min-w-0 overflow-hidden bg-[#F8FAFC] dark:bg-[#0B0F17]">
                <DashboardView
                  mode={mode}
                  contacts={contacts}
                  accounts={accounts}
                  duplicateCount={duplicates.length}
                  activity={activity}
                  syncing={syncing}
                  onSyncAll={handleSync}
                  onOpenSyncSources={() => setActiveView('sync_sources')}
                  onOpenAddSource={() => { setAddSourceProvider(null); setAddSourceOpen(true); }}
                  onOpenBridgeSettings={() => setShowBridgeModal(true)}
                  onImportFile={handleImportFile}
                  onOpenQuickParse={() => startNewContact(true)}
                  onAddContact={() => startNewContact(false)}
                  onOpenDuplicates={() => { setManualMergeIds(null); setShowDuplicates(true); }}
                  onSelectHygieneFilter={selectSmartFilterView}
                />
              </main>
            ) : (
              <main className="flex-1 flex min-w-0 overflow-hidden bg-white dark:bg-[#111827]">
                {selectedContact ? (
                  <>
                    <div
                      className="hidden md:flex md:w-auto shrink-0 flex-col min-h-0 bg-white dark:bg-[#111827]"
                      style={isDesktop ? { width: `${listWidth}px` } : undefined}
                    >
                      <ContactsTable {...tableProps} compact isWide={listWidth >= 520} />
                    </div>

                    <div
                      role="separator"
                      aria-orientation="vertical"
                      aria-label="Resize contact list"
                      title="Drag to resize (280–960px) · Double-click to reset"
                      onMouseDown={startResize}
                      onDoubleClick={resetWidth}
                      className="group relative hidden md:flex items-center justify-center w-1 shrink-0 cursor-col-resize select-none bg-transparent z-10 -ml-px"
                    >
                      <span
                        className={`w-px h-full transition-colors ${
                          resizing ? 'bg-[#2563EB]' : 'bg-slate-200/80 dark:bg-slate-800 group-hover:bg-[#2563EB]'
                        }`}
                      />
                      <span
                        className={`absolute flex flex-col items-center gap-0.5 py-1.5 px-0.5 rounded-full transition-opacity ${
                          resizing
                            ? 'opacity-100 bg-blue-50 ring-1 ring-blue-200/90 dark:bg-blue-950 dark:ring-blue-500/40'
                            : 'opacity-0 group-hover:opacity-100 bg-white ring-1 ring-slate-200/90 shadow-sm dark:bg-slate-800 dark:ring-slate-700'
                        }`}
                      >
                        <span className={`w-0.5 h-0.5 rounded-full ${resizing ? 'bg-[#2563EB]' : 'bg-slate-400 dark:bg-slate-500'}`} />
                        <span className={`w-0.5 h-0.5 rounded-full ${resizing ? 'bg-[#2563EB]' : 'bg-slate-400 dark:bg-slate-500'}`} />
                        <span className={`w-0.5 h-0.5 rounded-full ${resizing ? 'bg-[#2563EB]' : 'bg-slate-400 dark:bg-slate-500'}`} />
                      </span>
                    </div>

                    <InspectorDrawer {...inspectorProps} expandCanvas />
                  </>
                ) : (
                  <ContactsTable {...tableProps} isWide />
                )}
              </main>
            )}
          </div>
        </div>
      </div>

      <CommandPaletteModal
        open={showPalette}
        contacts={contacts}
        customFilters={customFilters}
        onClose={() => setShowPalette(false)}
        onSelectContact={(c) => { ensureContactView(); selectContact(c); }}
        onSyncNow={handleSync}
        onNewContact={() => startNewContact(false)}
        onFocusSearch={() => {
          searchInputRef.current?.focus();
          searchInputRef.current?.select();
        }}
        onGoDashboard={() => { setActiveView('dashboard'); clearSelection(); }}
        onGoAllContacts={() => {
          setActiveView('contacts');
          setSmartFilter('all');
          setActiveGroupId(null);
          setActiveCustomFilterId(null);
          setProviderFilter('');
          setColumnFilters(createEmptyColumnFilters());
        }}
        onGoSyncSources={() => { setActiveView('sync_sources'); clearSelection(); }}
        onGoBackups={() => { setActiveView('backups'); clearSelection(); }}
        onOpenDuplicates={() => { setManualMergeIds(null); setShowDuplicates(true); }}
        onOpenSmartFilter={openSmartFilterModal}
        onSelectSmartFilter={selectSmartFilterView}
        onSelectCustomFilter={selectCustomFilterView}
        onExportCsv={handleExportCsv}
        onExportVcf={handleExportVcf}
        isDark={isDark}
        onToggleTheme={toggleTheme}
      />

      <SmartFilterModal
        open={sfModal.open}
        initialFilter={sfModal.editing}
        initialRules={sfModal.initialRules}
        initialMatchMode={sfModal.initialMatchMode}
        contacts={contacts}
        groups={groups}
        onClose={() => setSfModal({ open: false, editing: null })}
        onSaved={async (saved) => {
          await loadAll();
          setActiveCustomFilterId(saved.id);
          setSmartFilter('all');
          setActiveGroupId(null);
          setProviderFilter('');
          setColumnFilters(createEmptyColumnFilters());
          ensureContactView();
          notify(`Saved smart filter "${saved.name}"`);
        }}
      />

      <CreateGroupModal
        open={groupModal.open}
        initialGroup={groupModal.editing}
        initialMemberIds={groupModal.initialMembers}
        contacts={contacts}
        onClose={() => setGroupModal({ open: false, editing: null })}
        onSaved={async (saved, isEdit) => {
          if (groupModal.initialMembers?.length) setCheckedIds(new Set());
          await loadAll();
          if (!isEdit) {
            setActiveGroupId(saved.id);
            setSmartFilter('all');
            setActiveCustomFilterId(null);
            ensureContactView();
          }
          notify(isEdit ? `Updated group "${saved.name}"` : `Created group "${saved.name}"`);
        }}
      />

      <DedupeModal
        open={showDuplicates}
        contacts={contacts}
        manualContactIds={manualMergeIds}
        onClose={() => { setShowDuplicates(false); setManualMergeIds(null); }}
        onMerged={async () => {
          if (manualMergeIds) {
            setCheckedIds(new Set());
            clearSelection();
          }
          const { latestBackup } = await loadAll();
          notify(manualMergeIds ? 'Selected contacts merged' : 'Duplicates updated', latestBackup);
        }}
      />

      <AddSourceModal
        open={addSourceOpen}
        existingAccounts={accounts}
        initialProvider={addSourceProvider}
        onClose={() => setAddSourceOpen(false)}
        onConnected={async () => {
          await loadAll();
          notify('Sync source connected');
        }}
      />

      <HelpModal
        open={showHelp}
        onClose={() => setShowHelp(false)}
        onOpenAccounts={() => { setShowHelp(false); setActiveView('sync_sources'); }}
      />

      <BridgeStatusModal
        open={showBridgeModal}
        mode={mode}
        onClose={() => setShowBridgeModal(false)}
        onRetryBridge={handleRetryBridge}
        onImportFile={handleImportFile}
        onNotify={notify}
      />

      <LinkedInImportModal
        open={showLinkedInImport}
        onClose={() => setShowLinkedInImport(false)}
        onImportFile={runImportFile}
      />

      {toast && (
        <div
          role="status"
          aria-live="polite"
          className="fixed bottom-4 right-4 z-50 flex items-center gap-3 pl-3.5 pr-2 py-2.5 rounded-xl bg-slate-900 text-white text-xs font-medium border border-slate-700/80 dark:bg-slate-800 dark:border-slate-600/80 shadow-[0_12px_32px_-8px_rgba(15,23,42,0.45)] animate-toast-in"
        >
          <span>{toast.message}</span>
          {toast.undoBackup && (
            <button
              type="button"
              onClick={() => handleUndoBackup(toast.undoBackup!)}
              className="inline-flex items-center h-6 px-2.5 rounded-md bg-white text-slate-900 hover:bg-slate-100 text-[11px] font-semibold transition-colors shrink-0"
            >
              Undo
            </button>
          )}
          <button
            type="button"
            onClick={() => setToast(null)}
            aria-label="Dismiss notification"
            className="p-1 rounded-md text-slate-400 hover:text-white hover:bg-slate-800 transition-colors shrink-0"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}
    </div>
  );
};

export default App;
