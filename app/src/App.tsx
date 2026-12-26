import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertCircle, AlertTriangle, CheckCircle2, X } from 'lucide-react';
import {
  bulkDeleteContacts, bulkTagContacts, bulkUpdateContacts, checkHealth, createContact, deleteContact, deleteGroup, deleteSmartFilter,
  getAccounts, getActivity, getBackups, getBridgeMode, getContacts, getDuplicates, getGroups, getHygieneFixes, getSmartFilters,
  getSyncStatus, getTrash, importContactsFile, oauthConnectAccount, onBridgeModeChange, restoreBackup, triggerSync, updateContact, uploadContactAvatar,
} from './api';
import {
  AccountConfig, ActivityEvent, BackupEntry, BridgeMode, CanonicalContact, ContactGroup,
  DuplicateCluster, EtagConflictError, ProviderId, SmartFilter, SmartFilterRule, SyncingTarget, SyncResponse, ViewPreferences,
} from './types';
import {
  buildRulesFromActiveView, computeCustomFilterCounts, computeGroupMemberCounts,
  computeHygieneCounts, computeSourceCounts, filterContactsView, SourceFilterId,
} from './smartFilterUtils';
import {
  buildRulesFromColumnFilters, ColumnFilters, createEmptyColumnFilters,
  EMPTY_SOURCES_FILTER, sidebarSourceFromColumnFilter, sourcesFilterFromSidebar,
} from './columnFilterUtils';
import {
  ColumnId, DEFAULT_VISIBLE_COLUMNS, loadVisibleColumns, saveVisibleColumns, toggleVisibleColumn,
} from './tableColumns';
import {
  ColumnWidths, hasCustomColumnWidths, loadColumnWidths, saveColumnWidths,
} from './tableColumnWidths';
import { exportContactsCsv, exportContactsVcf } from './exportUtils';
import { useTheme } from './useTheme';
import { useResizableListWidth, useWorkspaceShortcuts } from './useWorkspaceKeyboard';
import { HeaderBar } from './components/HeaderBar';
import { Sidebar, WorkspaceView } from './components/Sidebar';
import { ContactsTable } from './components/ContactsTable';
import { DashboardView, SmartFilterId } from './components/DashboardView';
import { SyncSourcesView } from './components/SyncSourcesView';
import { isMacOSPlatform } from './components/AccountSetupHelpers';
import { BackupsView } from './components/BackupsView';
import { TrashView } from './components/TrashView';
import { AddSourceModal } from './components/AddSourceModal';
import { InspectorDrawer } from './components/InspectorDrawer';
import { DedupeModal, DedupeModalTab } from './components/DedupeModal';
import { HelpModal, HelpTab } from './components/HelpModal';
import { SmartFilterModal } from './components/SmartFilterModal';
import { CreateGroupModal } from './components/CreateGroupModal';
import { ConfirmDeleteGroupModal } from './components/ConfirmDeleteGroupModal';
import { CommandPaletteModal } from './components/CommandPaletteModal';
import { BridgeStatusModal } from './components/BridgeStatusModal';
import { LinkedInImportModal } from './components/LinkedInImportModal';
import { BulkEditModal } from './components/BulkEditModal';
import { ReconnectBanner } from './components/ReconnectBanner';
import { SyncActivityLogPanel } from './components/SyncActivityLogPanel';

const PREFS_KEY = 'contactscraft_view_prefs';
const AUTO_SYNC_EDITS_KEY = 'contactscraft_auto_sync_edits';
const AUTO_SYNC_DEBOUNCE_MS = 10_000;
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

type ToastTone = 'default' | 'success' | 'warning' | 'error';

interface ToastState {
  id: number;
  message: string;
  tone: ToastTone;
  durationMs: number;
  undoBackup?: BackupEntry | null;
}

interface NotifyOptions {
  undoBackup?: BackupEntry | null;
  tone?: ToastTone;
  durationMs?: number;
}

const formatSyncToast = (
  res: SyncResponse,
  providerLabel?: string,
): { message: string; tone: ToastTone } => {
  const accountValues = Object.values(res.accounts ?? {});
  const pulled = res.totals?.pulled ?? accountValues.reduce((s, r) => s + (r?.pulled ?? 0), 0);
  const pushed = res.totals?.pushed ?? accountValues.reduce((s, r) => s + (r?.pushed ?? 0), 0);
  const conflicts = res.totals?.conflicts ?? accountValues.reduce((s, r) => s + (r?.conflicts ?? 0), 0);
  const errors = accountValues.map((r) => r?.error).filter((e): e is string => Boolean(e && e.trim()));
  const prefix = providerLabel ? `${providerLabel}: ` : '';

  if (errors.length > 0) {
    const detail = errors.length === 1 ? errors[0] : `${errors.length} sources reported errors (${errors[0]})`;
    return { message: `${prefix}Sync error · ${detail}`, tone: 'error' };
  }
  if (conflicts > 0) {
    return {
      message: `${prefix}Sync finished with ${conflicts} conflict${conflicts === 1 ? '' : 's'} · ${pulled} pulled, ${pushed} pushed`,
      tone: 'warning',
    };
  }
  return {
    message: `${prefix}Sync complete · ${pulled} pulled, ${pushed} pushed`,
    tone: 'success',
  };
};

const App: React.FC = () => {
  const [mode, setMode] = useState<BridgeMode>('local');
  const [bridgePlatform, setBridgePlatform] = useState<string | null>(null);
  const isMacOS = useMemo(() => isMacOSPlatform(bridgePlatform), [bridgePlatform]);
  const [contacts, setContacts] = useState<CanonicalContact[]>([]);
  const [groups, setGroups] = useState<ContactGroup[]>([]);
  const [customFilters, setCustomFilters] = useState<SmartFilter[]>([]);
  const [duplicates, setDuplicates] = useState<DuplicateCluster[]>([]);
  const [hygieneFixCount, setHygieneFixCount] = useState(0);
  const [accounts, setAccounts] = useState<AccountConfig[]>([]);
  const [activity, setActivity] = useState<ActivityEvent[]>([]);
  const [backups, setBackups] = useState<BackupEntry[]>([]);
  const [trashCount, setTrashCount] = useState(0);
  const [activeView, setActiveView] = useState<WorkspaceView>('dashboard');
  const [smartFilter, setSmartFilter] = useState<SmartFilterId>('all');
  const [activeGroupId, setActiveGroupId] = useState<string | null>(null);
  const [activeCustomFilterId, setActiveCustomFilterId] = useState<string | null>(null);
  const [providerFilter, setProviderFilter] = useState<SourceFilterId>('');
  const [columnFilters, setColumnFilters] = useState<ColumnFilters>(() => createEmptyColumnFilters());
  const [viewPrefs, setViewPrefs] = useState<ViewPreferences>(() => loadStored(PREFS_KEY, DEFAULT_PREFS));
  const [visibleColumns, setVisibleColumns] = useState<ColumnId[]>(() => loadVisibleColumns());
  const [columnWidths, setColumnWidths] = useState<ColumnWidths>(() => loadColumnWidths());
  const [search, setSearch] = useState('');
  const [selectedContact, setSelectedContact] = useState<CanonicalContact | null>(null);
  const [isCreating, setIsCreating] = useState(false);
  const [openParseOnSelect, setOpenParseOnSelect] = useState(false);
  const [checkedIds, setCheckedIds] = useState<Set<string>>(new Set());
  const [syncingTarget, setSyncingTarget] = useState<SyncingTarget>(null);
  const syncing = syncingTarget !== null;
  const syncingRef = useRef(false);
  const savingRef = useRef(false);
  const deletingRef = useRef(false);
  const loadSeqRef = useRef(0);
  const [sortedContactsOrder, setSortedContactsOrder] = useState<CanonicalContact[] | null>(null);
  const [pendingChanges, setPendingChanges] = useState(0);
  const [autoSyncEdits, setAutoSyncEdits] = useState<boolean>(() => loadStored(AUTO_SYNC_EDITS_KEY, false));
  const [lastMutationAt, setLastMutationAt] = useState(0);
  const [saving, setSaving] = useState(false);
  const [conflictMsg, setConflictMsg] = useState<string | null>(null);
  const [toast, setToast] = useState<ToastState | null>(null);
  const [toastHovered, setToastHovered] = useState(false);
  const [showPalette, setShowPalette] = useState(false);
  const [showDuplicates, setShowDuplicates] = useState(false);
  const [dedupeTab, setDedupeTab] = useState<DedupeModalTab>('duplicates');
  const [manualMergeIds, setManualMergeIds] = useState<string[] | null>(null);
  const [showHelp, setShowHelp] = useState(false);
  const [helpTab, setHelpTab] = useState<HelpTab>('sync');
  const [showBridgeModal, setShowBridgeModal] = useState(false);
  const [showLinkedInImport, setShowLinkedInImport] = useState(false);
  const [showBulkEdit, setShowBulkEdit] = useState(false);
  const [addSourceOpen, setAddSourceOpen] = useState(false);
  const [addSourceProvider, setAddSourceProvider] = useState<ProviderId | null>(null);
  const [reconnectingId, setReconnectingId] = useState<string | null>(null);
  const [activityRefreshKey, setActivityRefreshKey] = useState(0);
  const [sfModal, setSfModal] = useState<{
    open: boolean; editing: SmartFilter | null; initialRules?: SmartFilterRule[]; initialMatchMode?: 'all' | 'any';
  }>({ open: false, editing: null });
  const [groupModal, setGroupModal] = useState<{ open: boolean; editing: ContactGroup | null; initialMembers?: string[] }>({ open: false, editing: null });
  const [deleteGroupTarget, setDeleteGroupTarget] = useState<ContactGroup | null>(null);
  const [deletingGroup, setDeletingGroup] = useState(false);
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const toastRemainingRef = useRef<number>(0);
  const toastStartedAtRef = useRef<number>(0);
  const { listWidth, resizing, isDesktop, startResize, resetWidth } = useResizableListWidth();
  const { theme, setTheme, isDark, toggleTheme } = useTheme();

  const notify = useCallback((message: string, optsOrBackup?: BackupEntry | null | NotifyOptions) => {
    const opts: NotifyOptions =
      optsOrBackup && typeof optsOrBackup === 'object' && 'filename' in optsOrBackup
        ? { undoBackup: optsOrBackup }
        : (optsOrBackup as NotifyOptions | undefined) ?? {};
    const undoBackup = opts.undoBackup ?? null;
    const durationMs = opts.durationMs ?? (undoBackup ? 6500 : 3500);
    toastRemainingRef.current = durationMs;
    setToastHovered(false);
    setToast({
      id: Date.now(),
      message,
      tone: opts.tone ?? 'default',
      durationMs,
      undoBackup,
    });
  }, []);

  useEffect(() => {
    if (!toast || toastHovered) return undefined;
    const remaining = Math.max(500, toastRemainingRef.current);
    toastStartedAtRef.current = Date.now();
    const timer = window.setTimeout(() => {
      setToast(null);
    }, remaining);
    return () => {
      window.clearTimeout(timer);
    };
  }, [toast, toastHovered]);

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
    const seq = ++loadSeqRef.current;
    const health = await checkHealth();
    if (seq !== loadSeqRef.current) {
      return { mode: getBridgeMode(), contacts: [], latestBackup: null as BackupEntry | null };
    }
    setMode(health.mode);
    if (health.health?.platform) {
      setBridgePlatform(health.health.platform);
    }
    const results = await Promise.allSettled([
      getContacts(), getGroups(), getSmartFilters(), getDuplicates(), getAccounts(), getActivity(), getBackups(), getSyncStatus(), getHygieneFixes(), getTrash(),
    ]);
    if (seq !== loadSeqRef.current) {
      const fulfilledContacts = results[0].status === 'fulfilled' ? results[0].value : [];
      const fulfilledBackups = results[6].status === 'fulfilled' ? results[6].value : [];
      return { mode: getBridgeMode(), contacts: fulfilledContacts, latestBackup: fulfilledBackups[0] ?? null };
    }
    const [cRes, gRes, sfRes, dRes, aRes, actRes, bksRes, syncStatusRes, fixRes, trashRes] = results;
    const firstErr = results.find((r): r is PromiseRejectedResult => r.status === 'rejected');
    if (firstErr) {
      notify(firstErr.reason instanceof Error ? firstErr.reason.message : 'Failed to load some bridge data');
    }
    const c = cRes.status === 'fulfilled' ? cRes.value : [];
    if (cRes.status === 'fulfilled') {
      setContacts(cRes.value);
      const validIds = new Set(cRes.value.map((item) => item.id));
      setCheckedIds((prev) => {
        if (prev.size === 0) return prev;
        let changed = false;
        const next = new Set<string>();
        prev.forEach((id) => {
          if (validIds.has(id)) next.add(id);
          else changed = true;
        });
        return changed ? next : prev;
      });
    }
    if (gRes.status === 'fulfilled') setGroups(gRes.value);
    if (sfRes.status === 'fulfilled') setCustomFilters(sfRes.value);
    if (dRes.status === 'fulfilled') setDuplicates(dRes.value);
    if (fixRes.status === 'fulfilled') setHygieneFixCount(fixRes.value.length);
    if (trashRes.status === 'fulfilled') setTrashCount(trashRes.value.length);
    if (aRes.status === 'fulfilled') setAccounts(aRes.value);
    if (actRes.status === 'fulfilled') setActivity(actRes.value);
    const bks = bksRes.status === 'fulfilled' ? bksRes.value : [];
    if (bksRes.status === 'fulfilled') setBackups(bksRes.value);
    if (syncStatusRes.status === 'fulfilled') {
      setPendingChanges(Math.max(0, Number(syncStatusRes.value.pending_changes ?? 0)));
    } else if (typeof health.health?.pending_changes === 'number') {
      setPendingChanges(Math.max(0, health.health.pending_changes));
    }
    const currentMode = getBridgeMode();
    setMode(currentMode);
    setActivityRefreshKey((k) => k + 1);
    return { mode: currentMode, contacts: c, latestBackup: bks[0] ?? null };
  }, [notify]);

  const markLocalMutation = useCallback(() => {
    setLastMutationAt(Date.now());
  }, []);

  const handleToggleAutoSyncEdits = useCallback((enabled: boolean) => {
    setAutoSyncEdits(enabled);
    notify(enabled ? 'Auto-sync edits enabled (10s delay)' : 'Auto-sync edits disabled');
  }, [notify]);

  useEffect(() => onBridgeModeChange((nextMode) => setMode(nextMode)), []);
  useEffect(() => { loadAll(); }, [loadAll]);
  useEffect(() => { localStorage.setItem(PREFS_KEY, JSON.stringify(viewPrefs)); }, [viewPrefs]);
  useEffect(() => {
    try { localStorage.setItem(AUTO_SYNC_EDITS_KEY, JSON.stringify(autoSyncEdits)); } catch { /* noop */ }
  }, [autoSyncEdits]);
  useEffect(() => { saveVisibleColumns(visibleColumns); }, [visibleColumns]);
  useEffect(() => { saveColumnWidths(columnWidths); }, [columnWidths]);

  const handleToggleColumn = useCallback((col: ColumnId) => {
    setVisibleColumns((prev) => toggleVisibleColumn(prev, col));
  }, []);

  const handleResetColumns = useCallback(() => {
    setVisibleColumns([...DEFAULT_VISIBLE_COLUMNS]);
  }, []);

  const handleResizeColumn = useCallback((col: ColumnId, width: number) => {
    setColumnWidths((prev) => (prev[col] === width ? prev : { ...prev, [col]: width }));
  }, []);

  const handleResetColumnWidth = useCallback((col: ColumnId) => {
    setColumnWidths((prev) => {
      if (prev[col] === undefined) return prev;
      const next = { ...prev };
      delete next[col];
      return next;
    });
  }, []);

  const handleResetColumnWidths = useCallback(() => {
    setColumnWidths({});
  }, []);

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
    markLocalMutation();
    notify(
      res.skipped > 0
        ? `Imported ${res.imported} contacts from ${file.name} (${res.skipped} duplicates skipped)`
        : `Imported ${res.imported} contacts from ${file.name}`,
    );
  }, [loadAll, markLocalMutation, notify]);

  const handleImportFile = useCallback(async (file: File) => {
    try {
      await runImportFile(file);
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Could not import contacts file');
    }
  }, [runImportFile, notify]);

  const activeProviders = useMemo<ProviderId[]>(
    () =>
      Array.from(
        new Set(
          accounts
            .filter((a) => a.enabled && a.status !== 'paused' && !a.paused)
            .map((a) => a.type)
            .filter((t): t is ProviderId => t === 'google' || t === 'm365' || t === 'icloud' || t === 'macos'),
        ),
      ),
    [accounts],
  );
  useEffect(() => {
    if (providerFilter && providerFilter !== 'single_source' && !activeProviders.includes(providerFilter)) {
      setProviderFilter('');
      setColumnFilters((prev) => ({ ...prev, sources: { ...EMPTY_SOURCES_FILTER, providers: [] } }));
    }
  }, [providerFilter, activeProviders]);
  const directICloudEnabled = useMemo(() => activeProviders.includes('icloud'), [activeProviders]);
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
  const fallbackSortedContacts = useMemo(() => {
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

  const keyboardOrderedContacts = sortedContactsOrder ?? fallbackSortedContacts;

  const runSync = useCallback(async (opts?: {
    background?: boolean;
    target?: 'all' | string;
    provider?: ProviderId;
    label?: string;
  }) => {
    if (syncingRef.current) return;
    const background = Boolean(opts?.background);
    const target: string = opts?.target ?? 'all';
    const startedAt = Date.now();
    syncingRef.current = true;
    setSyncingTarget(target);
    try {
      const res = await triggerSync(opts?.provider);
      const refreshed = await loadAll();
      setSelectedContact((prev) => {
        if (!prev || isCreating) return prev;
        return refreshed.contacts.find((c) => c.id === prev.id) ?? prev;
      });
      setLastMutationAt((prev) => (prev <= startedAt ? 0 : prev));
      if (background) {
        notify('Auto-synced local edits');
      } else {
        const summary = formatSyncToast(res, opts?.label);
        notify(summary.message, { tone: summary.tone, durationMs: 4500 });
      }
    } catch (err) {
      setLastMutationAt((prev) => (prev <= startedAt ? 0 : prev));
      notify(err instanceof Error ? err.message : 'Sync failed', { tone: 'error', durationMs: 4500 });
    } finally {
      syncingRef.current = false;
      setSyncingTarget(null);
    }
  }, [isCreating, loadAll, notify]);

  const handleSync = useCallback(() => {
    void runSync({ target: 'all' });
  }, [runSync]);

  const handleSyncProvider = useCallback((provider: ProviderId, label: string) => {
    void runSync({ target: provider, provider, label });
  }, [runSync]);

  useEffect(() => {
    if (!autoSyncEdits || pendingChanges <= 0 || lastMutationAt === 0 || syncing || mode !== 'live') {
      return undefined;
    }
    const timer = window.setTimeout(() => {
      void runSync({ background: true, target: 'all' });
    }, AUTO_SYNC_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [autoSyncEdits, pendingChanges, lastMutationAt, syncing, mode, runSync]);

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
    if (savingRef.current) return;
    savingRef.current = true;
    setSaving(true);
    setConflictMsg(null);
    const cleaned = {
      ...draft,
      emails: draft.emails.filter((e) => e.email.trim()),
      phones: draft.phones.filter((p) => p.number.trim()),
      addresses: (draft.addresses ?? []).filter((a) => (a.formatted ?? a.raw ?? '').trim() || a.street || a.city || a.state || a.region || a.zip || a.postal_code || a.country),
    };
    try {
      const saved = isCreating ? await createContact(cleaned) : await updateContact(cleaned.id, cleaned);
      await loadAll();
      markLocalMutation();
      selectContact(saved);
      notify(isCreating ? 'Contact created' : 'Contact saved');
    } catch (err) {
      if (err instanceof EtagConflictError) setConflictMsg(err.message);
      else notify(err instanceof Error ? err.message : 'Save failed', { tone: 'error' });
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  };

  const handleDelete = async (contactId: string) => {
    if (deletingRef.current) return;
    deletingRef.current = true;
    try {
      await deleteContact(contactId);
      clearSelection();
      setCheckedIds((prev) => {
        const n = new Set(prev);
        n.delete(contactId);
        return n;
      });
      const { latestBackup } = await loadAll();
      markLocalMutation();
      notify('Contact deleted', latestBackup);
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Failed to delete contact', { tone: 'error' });
      await loadAll();
    } finally {
      deletingRef.current = false;
    }
  };

  const handleBulkDelete = async () => {
    if (deletingRef.current) return;
    const ids = Array.from(checkedIds);
    if (ids.length === 0) return;
    deletingRef.current = true;
    try {
      await bulkDeleteContacts(ids);
      if (selectedContact && checkedIds.has(selectedContact.id)) clearSelection();
      setCheckedIds(new Set());
      const { latestBackup } = await loadAll();
      markLocalMutation();
      notify(`Deleted ${ids.length} contact${ids.length === 1 ? '' : 's'}`, latestBackup);
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Bulk delete failed', { tone: 'error' });
      await loadAll();
    } finally {
      deletingRef.current = false;
    }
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
      markLocalMutation();
      if (selectedContact?.id === updated.id) setSelectedContact(updated);
      notify(updated.pinned ? 'Contact pinned' : 'Contact unpinned');
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Could not update pin');
    }
  };

  const handleInlineUpdate = async (draft: CanonicalContact) => {
    setContacts((prev) => prev.map((c) => (c.id === draft.id ? draft : c)));
    setSelectedContact((prev) => (prev?.id === draft.id ? draft : prev));
    try {
      const saved = await updateContact(draft.id, draft);
      await loadAll();
      markLocalMutation();
      setSelectedContact((prev) => (prev?.id === saved.id ? saved : prev));
      notify('Contact updated');
    } catch (err) {
      await loadAll();
      notify(err instanceof Error ? err.message : 'Could not update contact');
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

  const handleDeleteGroup = (id: string) => {
    const target = groups.find((g) => g.id === id) ?? null;
    if (target) setDeleteGroupTarget(target);
  };

  const handleConfirmDeleteGroup = async () => {
    if (!deleteGroupTarget || deletingGroup) return;
    setDeletingGroup(true);
    try {
      await deleteGroup(deleteGroupTarget.id);
      if (activeGroupId === deleteGroupTarget.id) setActiveGroupId(null);
      await loadAll();
      markLocalMutation();
      notify(`Deleted group "${deleteGroupTarget.name}"`);
      setDeleteGroupTarget(null);
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Could not delete group');
    } finally {
      setDeletingGroup(false);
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
    const { suggestAnyMatch } = buildRulesFromColumnFilters(columnFilters, groups);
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
    visibleColumns,
    onToggleColumn: handleToggleColumn,
    onResetColumns: handleResetColumns,
    columnWidths,
    onResizeColumn: handleResizeColumn,
    onResetColumnWidth: handleResetColumnWidth,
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
    onToggleCheckAll: () => setCheckedIds((prev) => {
      const allVisibleChecked = filteredContacts.length > 0 && filteredContacts.every((c) => prev.has(c.id));
      const next = new Set(prev);
      if (allVisibleChecked) {
        filteredContacts.forEach((c) => next.delete(c.id));
      } else {
        filteredContacts.forEach((c) => next.add(c.id));
      }
      return next;
    }),
    onSortedOrderChange: setSortedContactsOrder,
    onTogglePin: handleTogglePin,
    onInlineUpdate: handleInlineUpdate,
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
        markLocalMutation();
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
    onBulkEdit: () => setShowBulkEdit(true),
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
    getSyncStatus()
      .then((st) => setPendingChanges(Math.max(0, Number(st.pending_changes ?? 0))))
      .catch(() => {});
    markLocalMutation();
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
        isContactsView={activeView === 'contacts'}
        searchQuery={search}
        onSearchChange={(q) => {
          setSearch(q);
          if (q.trim() && activeView !== 'contacts') setActiveView('contacts');
        }}
        searchInputRef={searchInputRef}
        mode={mode}
        syncing={syncing}
        pendingChanges={pendingChanges}
        duplicateCount={duplicates.length}
        visibleCount={filteredContacts.length}
        viewPrefs={viewPrefs}
        onChangeViewPrefs={setViewPrefs}
        visibleColumns={visibleColumns}
        onToggleColumn={handleToggleColumn}
        onResetColumns={handleResetColumns}
        hasCustomColumnWidths={hasCustomColumnWidths(columnWidths)}
        onResetColumnWidths={handleResetColumnWidths}
        theme={theme}
        onChangeTheme={setTheme}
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
          activeProviders={activeProviders}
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
          hasConnectedProviders={activeProviders.length > 0}
          backupCount={backups.length}
          trashCount={trashCount}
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
          onOpenHelp={() => { setHelpTab('sync'); setShowHelp(true); }}
          onOpenAbout={() => { setHelpTab('about'); setShowHelp(true); }}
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
                isMacOS={isMacOS}
                accounts={accounts}
                contacts={contacts}
                groups={groups}
                pendingChanges={pendingChanges}
                syncingTarget={syncingTarget}
                autoSyncEdits={autoSyncEdits}
                onToggleAutoSyncEdits={handleToggleAutoSyncEdits}
                onSyncAll={handleSync}
                onSyncProvider={handleSyncProvider}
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
            ) : activeView === 'trash' ? (
              <TrashView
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
                  fixCount={hygieneFixCount}
                  activity={activity}
                  syncing={syncing}
                  syncingTarget={syncingTarget}
                  onSyncAll={handleSync}
                  onOpenSyncSources={() => setActiveView('sync_sources')}
                  onOpenAddSource={() => { setAddSourceProvider(null); setAddSourceOpen(true); }}
                  onOpenBridgeSettings={() => setShowBridgeModal(true)}
                  onImportFile={handleImportFile}
                  onOpenQuickParse={() => startNewContact(true)}
                  onAddContact={() => startNewContact(false)}
                  onOpenDuplicates={() => { setManualMergeIds(null); setDedupeTab('duplicates'); setShowDuplicates(true); }}
                  onOpenFixCleanup={() => { setManualMergeIds(null); setDedupeTab('fixes'); setShowDuplicates(true); }}
                  onSelectHygieneFilter={selectSmartFilterView}
                />
              </main>
            ) : (
              <main className="flex-1 flex min-w-0 overflow-hidden bg-white dark:bg-[#111827]">
                {selectedContact ? (
                  <>
                    <div
                      className="hidden lg:flex lg:w-auto shrink-0 flex-col min-h-0 bg-white dark:bg-[#111827]"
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
                      className="group relative hidden lg:flex items-center justify-center w-1 shrink-0 cursor-col-resize select-none bg-transparent z-10 -ml-px"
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
          markLocalMutation();
          if (!isEdit) {
            setActiveGroupId(saved.id);
            setSmartFilter('all');
            setActiveCustomFilterId(null);
            ensureContactView();
          }
          notify(isEdit ? `Updated group "${saved.name}"` : `Created group "${saved.name}"`);
        }}
      />

      <ConfirmDeleteGroupModal
        group={deleteGroupTarget}
        deleting={deletingGroup}
        onClose={() => { if (!deletingGroup) setDeleteGroupTarget(null); }}
        onConfirm={handleConfirmDeleteGroup}
      />

      <DedupeModal
        open={showDuplicates}
        initialTab={dedupeTab}
        contacts={contacts}
        manualContactIds={manualMergeIds}
        onClose={() => { setShowDuplicates(false); setManualMergeIds(null); }}
        onMerged={async () => {
          if (manualMergeIds) {
            setCheckedIds(new Set());
            clearSelection();
          }
          const { latestBackup } = await loadAll();
          markLocalMutation();
          notify(manualMergeIds ? 'Selected contacts merged' : 'Duplicates updated', latestBackup);
        }}
      />

      <AddSourceModal
        open={addSourceOpen}
        isMacOS={isMacOS}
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
        initialTab={helpTab}
        isMacOS={isMacOS}
        diagnosticsInfo={{
          totalContacts: contacts.length,
          connectedSources: activeProviders.length,
          isOffline: mode !== 'live',
        }}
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

      <BulkEditModal
        open={showBulkEdit}
        selectedIds={Array.from(checkedIds)}
        groups={groups}
        onClose={() => setShowBulkEdit(false)}
        onApply={async (payload) => {
          const r = await bulkUpdateContacts(payload);
          setCheckedIds(new Set());
          const refreshed = await loadAll();
          markLocalMutation();
          setSelectedContact((prev) => {
            if (!prev) return prev;
            return refreshed.contacts.find((c) => c.id === prev.id) ?? prev;
          });
          setActivityRefreshKey((k) => k + 1);
          const count = typeof r.updated_count === 'number' ? r.updated_count : payload.contact_ids.length;
          notify(`Updated ${count} ${count === 1 ? 'contact' : 'contacts'}`, { tone: 'success' });
        }}
      />

      {toast && (
        <div
          key={toast.id}
          role="status"
          aria-live="polite"
          onMouseEnter={() => {
            const elapsed = Date.now() - toastStartedAtRef.current;
            toastRemainingRef.current = Math.max(1000, toastRemainingRef.current - elapsed);
            setToastHovered(true);
          }}
          onMouseLeave={() => setToastHovered(false)}
          className={`fixed bottom-4 right-4 z-50 flex items-center gap-2.5 pl-3.5 pr-2 py-2.5 rounded-xl text-xs font-medium border shadow-[0_12px_32px_-8px_rgba(15,23,42,0.22)] dark:shadow-[0_12px_32px_-8px_rgba(0,0,0,0.55)] animate-toast-in max-w-md ${
            toast.tone === 'error'
              ? 'bg-rose-50 text-rose-950 border-rose-200/90 dark:bg-rose-950/90 dark:text-rose-100 dark:border-rose-500/40'
              : toast.tone === 'warning'
                ? 'bg-amber-50 text-amber-950 border-amber-200/90 dark:bg-amber-950/90 dark:text-amber-100 dark:border-amber-500/40'
                : toast.tone === 'success'
                  ? 'bg-white text-slate-900 border-emerald-200/90 dark:bg-[#111827] dark:text-slate-100 dark:border-emerald-500/40'
                  : 'bg-white text-slate-900 border-slate-200/90 dark:bg-slate-800 dark:text-slate-100 dark:border-slate-600/80'
          }`}
        >
          {toast.tone === 'success' && (
            <CheckCircle2 className="w-4 h-4 text-emerald-600 dark:text-emerald-400 shrink-0" aria-hidden="true" />
          )}
          {toast.tone === 'warning' && (
            <AlertTriangle className="w-4 h-4 text-amber-600 dark:text-amber-400 shrink-0" aria-hidden="true" />
          )}
          {toast.tone === 'error' && (
            <AlertCircle className="w-4 h-4 text-rose-600 dark:text-rose-400 shrink-0" aria-hidden="true" />
          )}
          <span className="leading-snug">{toast.message}</span>
          {toast.undoBackup && (
            <button
              type="button"
              onClick={() => handleUndoBackup(toast.undoBackup!)}
              className="inline-flex items-center h-6 px-2.5 rounded-md bg-slate-900 text-white hover:bg-slate-800 dark:bg-white dark:text-slate-900 dark:hover:bg-slate-100 text-[11px] font-semibold transition-colors shrink-0"
            >
              Undo
            </button>
          )}
          <button
            type="button"
            onClick={() => setToast(null)}
            aria-label="Dismiss notification"
            className="p-1 rounded-md text-slate-500 hover:text-slate-900 hover:bg-slate-200/70 dark:text-slate-400 dark:hover:text-white dark:hover:bg-slate-700/70 transition-colors shrink-0"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}
    </div>
  );
};

export default App;
