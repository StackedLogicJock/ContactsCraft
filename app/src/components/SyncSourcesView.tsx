import React, { useMemo, useState } from 'react';
import {
  AlertCircle, ArrowRight, CheckCircle2, CircleSlash, Download, ExternalLink, Filter, Info,
  Loader2, Pause, Pencil, Plus, RefreshCw, Sparkles, Unplug, Upload,
} from 'lucide-react';
import { connectAccount, disconnectAccount, oauthConnectAccount } from '../api';
import { AccountConfig, BridgeMode, CanonicalContact, ContactGroup, ProviderId, SyncDirection, SyncingTarget } from '../types';
import { isMacOSPlatform, PROVIDERS } from './AccountSetupHelpers';
import {
  CopilotPromptModal,
  CSV_TEMPLATE_FILENAME,
  downloadCsvTemplate,
} from './CsvImportHelpers';
import { LinkedInBadgeIcon } from './LinkedInImportModal';
import {
  BridgedContainerPills,
  isNonEmptyBridgedContainer,
  ProviderIcon,
} from './ProviderIcon';
import { PendingChangesPopover } from './PendingChangesPopover';
import { needsReconnect } from './ReconnectBanner';

interface SyncSourcesViewProps {
  mode: BridgeMode;
  isMacOS?: boolean;
  accounts: AccountConfig[];
  contacts: CanonicalContact[];
  groups?: ContactGroup[];
  pendingChanges?: number;
  syncingTarget: SyncingTarget;
  autoSyncEdits: boolean;
  onToggleAutoSyncEdits: (enabled: boolean) => void;
  onSyncAll: () => void | Promise<void>;
  onSyncProvider: (provider: ProviderId, label: string) => void | Promise<void>;
  onOpenAddSource: (provider?: ProviderId) => void;
  onOpenBridgeSettings: () => void;
  onImportFile: (file: File) => Promise<void>;
  onOpenLinkedInImport: () => void;
  onOpenActivity?: () => void;
  onRefreshAll: () => Promise<void>;
  onNotify: (msg: string) => void;
}

const PROVIDER_ICON_CLS: Record<ProviderId, string> = {
  macos: 'bg-blue-50 dark:bg-blue-500/15 border-blue-200 dark:border-blue-500/30',
  google: 'bg-emerald-50 dark:bg-emerald-500/15 border-emerald-200 dark:border-emerald-500/30',
  icloud: 'bg-sky-50 dark:bg-sky-500/15 border-sky-200 dark:border-sky-500/30',
  m365: 'bg-indigo-50 dark:bg-indigo-500/15 border-indigo-200 dark:border-indigo-500/30',
};

const ALL_PROVIDERS: ProviderId[] = ['macos', 'google', 'm365', 'icloud'];

const APPLE_TRADEOFF_COPY: Partial<Record<ProviderId, string>> = {
  macos: 'Syncs iCloud and "On My Mac" contacts from Apple Contacts. Google and Exchange accounts here are pull-only—connect their cloud sources to enable two-way sync and push.',
  icloud: 'Recommended for Apple iCloud: direct sync for two-way updates, photos, and groups.',
};

const APPLE_SOURCE_LABEL: Record<'macos' | 'icloud', string> = {
  macos: 'Local macOS Contacts',
  icloud: 'Apple iCloud CardDAV',
};

interface AppleSwitchConfirmation {
  targetProvider: 'macos' | 'icloud';
  activeOther: AccountConfig;
  mode: 'resume' | 'connect';
  targetAccount?: AccountConfig;
}

const asProvider = (val: string): ProviderId =>
  val === 'macos' || val === 'google' || val === 'icloud' || val === 'm365' ? val : 'macos';

export const SyncSourcesView: React.FC<SyncSourcesViewProps> = ({
  mode, isMacOS, accounts, contacts, groups = [], pendingChanges = 0, syncingTarget, autoSyncEdits, onToggleAutoSyncEdits,
  onSyncAll, onSyncProvider, onOpenAddSource, onOpenBridgeSettings, onImportFile, onOpenLinkedInImport, onOpenActivity, onRefreshAll, onNotify,
}) => {
  const [busyIds, setBusyIds] = useState<Set<string>>(() => new Set());
  const markBusy = (id: string, busy: boolean) => {
    setBusyIds((prev) => {
      const next = new Set(prev);
      if (busy) next.add(id);
      else next.delete(id);
      return next;
    });
  };
  const [copilotModalOpen, setCopilotModalOpen] = useState(false);
  const [switchConfirm, setSwitchConfirm] = useState<AppleSwitchConfirmation | null>(null);
  const [scopeEditorId, setScopeEditorId] = useState<string | null>(null);
  const [switchingProvider, setSwitchingProvider] = useState(false);
  const onMac = useMemo(() => isMacOS ?? isMacOSPlatform(), [isMacOS]);
  const isAnySyncing = syncingTarget !== null;
  const isSyncingAll = syncingTarget === 'all';

  const countForAccount = (acc: AccountConfig) => {
    const key = acc.id || acc.type;
    const linked = contacts.filter((c) => Boolean(c.links?.[key])).length;
    if (linked > 0) return linked;
    return (acc.stats?.pulled ?? 0) + (acc.stats?.pushed ?? 0);
  };

  const updateAccount = async (acc: AccountConfig, patch: Partial<AccountConfig>, label: string) => {
    const p = asProvider(acc.type);
    markBusy(acc.id, true);
    try {
      const payload = patch.enabled === false ? { ...acc, ...patch, paused: true, last_error: null } : { ...acc, ...patch, paused: false };
      await connectAccount((acc.id || p) as ProviderId, payload);
      await onRefreshAll();
      onNotify(label);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : 'Unable to update source');
    } finally { markBusy(acc.id, false); }
  };

  const getActiveOppositeAppleAccount = (target: ProviderId): AccountConfig | null => {
    if (target !== 'macos' && target !== 'icloud') return null;
    const opposite: ProviderId = target === 'macos' ? 'icloud' : 'macos';
    return accounts.find((a) => asProvider(a.type) === opposite && a.enabled && a.status !== 'paused' && !a.paused) ?? null;
  };

  const handleQuickConnectMacOS = async () => {
    markBusy('macos-quick', true);
    try {
      await connectAccount('macos', {
        name: 'Local macOS Contacts', enabled: true, paused: false, sync_direction: 'two_way', credentials: {},
      });
      await onSyncAll();
      await onRefreshAll();
      onNotify('Connected & synced Local macOS Contacts (iCloud / Exchange / Google)');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : 'Unable to connect Local macOS Contacts');
    } finally { markBusy('macos-quick', false); }
  };

  const handleConnectMacOSWithGuard = () => {
    const activeOther = getActiveOppositeAppleAccount('macos');
    if (activeOther) {
      setSwitchConfirm({ targetProvider: 'macos', activeOther, mode: 'connect' });
      return;
    }
    void handleQuickConnectMacOS();
  };

  const handleConnectICloudWithGuard = () => {
    const activeOther = getActiveOppositeAppleAccount('icloud');
    if (activeOther) {
      setSwitchConfirm({ targetProvider: 'icloud', activeOther, mode: 'connect' });
      return;
    }
    onOpenAddSource('icloud');
  };

  const handleResumeAccount = (acc: AccountConfig) => {
    const p = asProvider(acc.type);
    const activeOther = getActiveOppositeAppleAccount(p);
    if (activeOther && (p === 'macos' || p === 'icloud')) {
      setSwitchConfirm({ targetProvider: p, activeOther, mode: 'resume', targetAccount: acc });
      return;
    }
    void updateAccount(acc, { enabled: true }, 'Source resumed');
  };

  const handleConfirmAppleSwitch = async () => {
    if (!switchConfirm) return;
    const { targetProvider, activeOther, mode: switchMode, targetAccount } = switchConfirm;
    const otherProvider = asProvider(activeOther.type);
    setSwitchingProvider(true);
    try {
      await connectAccount(otherProvider, {
        ...activeOther,
        enabled: false,
        paused: true,
        last_error: null,
      });
      if (switchMode === 'resume' && targetAccount) {
        await connectAccount(targetProvider, {
          ...targetAccount,
          enabled: true,
          paused: false,
        });
        await onRefreshAll();
        onNotify(`Paused ${APPLE_SOURCE_LABEL[otherProvider as 'macos' | 'icloud']} and enabled ${APPLE_SOURCE_LABEL[targetProvider]}`);
      } else if (targetProvider === 'macos') {
        await connectAccount('macos', {
          name: 'Local macOS Contacts',
          enabled: true,
          paused: false,
          sync_direction: 'two_way',
          credentials: {},
        });
        await onSyncAll();
        await onRefreshAll();
        onNotify('Paused Apple iCloud CardDAV and connected Local macOS Contacts');
      } else {
        await onRefreshAll();
        onNotify('Paused Local macOS Contacts. Enter your Apple ID and app-specific password to finish connecting iCloud.');
        onOpenAddSource('icloud');
      }
      setSwitchConfirm(null);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : 'Unable to switch Apple sync source');
    } finally {
      setSwitchingProvider(false);
    }
  };

  const handleBrowserOAuth = async (provider: 'google' | 'm365') => {
    markBusy(`oauth-${provider}`, true);
    try {
      const connected = await oauthConnectAccount(provider, {});
      await onRefreshAll();
      onNotify(`Connected ${connected.name || PROVIDERS[provider].title} via browser OAuth`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Browser sign-in failed';
      onNotify(msg);
      if (/client_id|client id|credentials\.json/i.test(msg)) onOpenAddSource(provider);
    } finally { markBusy(`oauth-${provider}`, false); }
  };

  const handleReconnect = async (acc: AccountConfig) => {
    const p = asProvider(acc.type);
    if (p === 'icloud') {
      onOpenAddSource('icloud');
      return;
    }
    if (p !== 'google' && p !== 'm365') return;
    markBusy(acc.id, true);
    try {
      const connected = await oauthConnectAccount(p, { account_id: acc.id });
      await onRefreshAll();
      onNotify(`Reconnected ${connected.name || PROVIDERS[p].title}`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Reconnect failed';
      onNotify(msg);
      if (/client_id|client id|credentials\.json|offline|bridge/i.test(msg)) onOpenAddSource(p);
    } finally { markBusy(acc.id, false); }
  };

  const handleSyncSingle = (acc: AccountConfig) => {
    const p = asProvider(acc.type);
    void onSyncProvider(p, PROVIDERS[p].shortLabel);
  };

  const handleDisconnect = async (acc: AccountConfig) => {
    const p = asProvider(acc.type);
    markBusy(acc.id, true);
    try {
      await disconnectAccount((acc.id || p) as ProviderId);
      await onRefreshAll();
      onNotify(`Disconnected ${PROVIDERS[p].shortLabel}`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : `Unable to disconnect ${PROVIDERS[p].shortLabel}`);
    } finally { markBusy(acc.id, false); }
  };

  const handleSyncAll = () => {
    void onSyncAll();
  };

  const sortedAccounts = [...accounts]
    .filter((a) => onMac || asProvider(a.type) !== 'macos')
    .sort((a, b) => (a.type === 'macos' ? -1 : b.type === 'macos' ? 1 : 0));
  const activeAccounts = sortedAccounts.filter((a) => a.enabled && a.status !== 'paused' && !a.paused);
  const pausedAccounts = sortedAccounts.filter((a) => !a.enabled || a.status === 'paused' || Boolean(a.paused));
  const configuredTypes = new Set(sortedAccounts.map((a) => asProvider(a.type)));
  const visibleProviders = onMac ? ALL_PROVIDERS : ALL_PROVIDERS.filter((pid) => pid !== 'macos');
  const disconnectedProviders = visibleProviders.filter((pid) => !configuredTypes.has(pid));
  const macConfigured = configuredTypes.has('macos');
  const activeMacAccount = activeAccounts.find((a) => asProvider(a.type) === 'macos');
  const activeICloudAccount = activeAccounts.find((a) => asProvider(a.type) === 'icloud');
  const getICloudViaMacCount = (acc?: AccountConfig): number | null => {
    const icloudContainers = (acc?.bridged_containers ?? []).filter(
      (c) => (c.provider_hint || '').toLowerCase() === 'icloud' || (c.display_label || '').toLowerCase().includes('icloud'),
    );
    if (icloudContainers.length === 0) return null;
    return icloudContainers.reduce((sum, c) => sum + (c.contact_count ?? 0), 0);
  };
  const icloudViaMacCount = useMemo(() => getICloudViaMacCount(activeMacAccount), [activeMacAccount]);
  const mirroredMacProviders = useMemo(() => {
    const mirrored = new Set<ProviderId>();
    if (!activeMacAccount) return mirrored;
    for (const c of activeMacAccount.bridged_containers ?? []) {
      if (!isNonEmptyBridgedContainer(c)) continue;
      const hint = (c.provider_hint || '').toLowerCase();
      if (hint === 'google') {
        mirrored.add('google');
      } else if (hint === 'm365' || hint === 'exchange' || hint === 'microsoft' || c.type === 'exchange') {
        mirrored.add('m365');
      }
    }
    return mirrored;
  }, [activeMacAccount]);

  return (
    <main className="flex-1 h-full overflow-y-auto bg-slate-50/70 dark:bg-[#0B0F1A] p-6 custom-scrollbar">
      <div className="max-w-5xl mx-auto space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-xl font-bold text-slate-900 dark:text-slate-50">Sync Sources</h1>
            <p className="text-xs text-slate-600 dark:text-slate-300 mt-0.5">
              {activeAccounts.length > 0
                ? `Syncing contacts with ${activeAccounts.length} active ${activeAccounts.length === 1 ? 'source' : 'sources'}. Other providers are disconnected.`
                : onMac
                  ? 'No sync sources connected yet. Connect Local macOS Contacts or sign in to a cloud provider.'
                  : 'No sync sources connected yet. Sign in to a cloud provider to start syncing.'}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleSyncAll}
              disabled={isAnySyncing || activeAccounts.length === 0}
              className={`inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-semibold border disabled:opacity-45 shadow-sm transition-colors ${
                pendingChanges > 0 && !isAnySyncing
                  ? 'border-amber-300 dark:border-amber-500/40 bg-amber-50 dark:bg-amber-500/15 text-amber-800 dark:text-amber-200 hover:bg-amber-100/90 dark:hover:bg-amber-500/25'
                  : 'border-slate-200 dark:border-slate-700/80 bg-white dark:bg-[#111827] text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800/70'
              }`}
            >
              <RefreshCw className={`w-3.5 h-3.5 ${isSyncingAll ? 'animate-spin' : ''}`} />{' '}
              {isSyncingAll ? 'Syncing...' : pendingChanges > 0 ? `Sync All (${pendingChanges})` : 'Sync All'}
            </button>
            <button
              type="button"
              onClick={() => onOpenAddSource()}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 shadow-sm"
            >
              <Plus className="w-3.5 h-3.5" /> Add Source
            </button>
          </div>
        </div>

        {/* Auto-sync edits preference */}
        <div className="rounded-2xl border border-slate-200/80 dark:border-slate-800 bg-white dark:bg-[#111827] px-5 py-3.5 flex flex-wrap items-center justify-between gap-4 shadow-sm">
          <div className="min-w-0 flex-1 space-y-0.5">
            <div className="flex items-center gap-2">
              <span className="text-xs font-semibold text-slate-900 dark:text-slate-100">
                Auto-sync edits (10s delay)
              </span>
              <PendingChangesPopover
                pendingChanges={pendingChanges}
                syncing={isAnySyncing}
                onSyncNow={handleSyncAll}
                align="left"
              />
            </div>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              Automatically trigger a background sync 10 seconds after your last local edit, resetting the timer if you make another change.
            </p>
          </div>
          <button
            type="button"
            role="switch"
            aria-checked={autoSyncEdits}
            aria-label="Auto-sync edits (10s delay)"
            onClick={() => onToggleAutoSyncEdits(!autoSyncEdits)}
            className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer items-center rounded-full transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 ${
              autoSyncEdits ? 'bg-blue-600' : 'bg-slate-200 dark:bg-slate-700'
            }`}
          >
            <span
              className={`inline-block h-4 w-4 transform rounded-full bg-white shadow transition-transform ${
                autoSyncEdits ? 'translate-x-6' : 'translate-x-1'
              }`}
            />
          </button>
        </div>

        {/* Bridge connection notice when running in browser Local Workspace */}
        {mode !== 'live' && (
          <div className="rounded-2xl border border-blue-200/90 dark:border-blue-500/30 bg-blue-50/70 dark:bg-blue-950/30 px-5 py-4 flex flex-wrap items-center justify-between gap-4">
            <div className="flex items-start gap-3 min-w-0 flex-1">
              <Info className="w-4 h-4 text-blue-600 dark:text-blue-400 shrink-0 mt-0.5" />
              <div className="space-y-0.5">
                <div className="text-xs font-bold text-slate-900 dark:text-slate-100">
                  Local Bridge is offline — running in Local Workspace mode
                </div>
                <p className="text-xs text-slate-600 dark:text-slate-300 leading-relaxed">
                  {onMac
                    ? 'To pull live contacts from Local macOS Contacts, Apple iCloud CardDAV, Google People API, or Microsoft Graph, start the local ContactsCraft Bridge and connect below.'
                    : 'To pull live contacts from Apple iCloud CardDAV, Google People API, or Microsoft Graph, start the local ContactsCraft Bridge and connect below.'}
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={onOpenBridgeSettings}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-semibold bg-white dark:bg-[#111827] border border-blue-200 dark:border-blue-500/40 text-blue-700 dark:text-blue-300 hover:bg-blue-50 dark:hover:bg-blue-900/40 shadow-sm shrink-0"
            >
              <RefreshCw className="w-3.5 h-3.5" /> Connect Local Bridge
            </button>
          </div>
        )}

        {/* Section 1: Active — Syncing Contacts With */}
        <section className="space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <span className="w-2 h-2 rounded-full bg-emerald-500" />
              <h2 className="text-xs font-bold uppercase tracking-wider text-slate-700 dark:text-slate-200">
                Syncing Contacts With ({activeAccounts.length})
              </h2>
            </div>
          </div>

          {activeAccounts.length === 0 ? (
            <div className="rounded-2xl border border-dashed border-slate-300 dark:border-slate-700 bg-white/80 dark:bg-[#111827]/70 p-6 flex flex-wrap items-center justify-between gap-4">
              <div className="space-y-1">
                <div className="text-sm font-semibold text-slate-800 dark:text-slate-100">
                  No active source is syncing contacts
                </div>
                <p className="text-xs text-slate-600 dark:text-slate-300">
                  Contacts are currently stored locally in this workspace. Connect a source below to start syncing.
                </p>
              </div>
              {onMac && !macConfigured && (
                <button
                  type="button"
                  onClick={handleQuickConnectMacOS}
                  disabled={busyIds.has('macos-quick')}
                  className="inline-flex items-center gap-2 px-4 py-2.5 rounded-xl text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50 shadow-sm shrink-0"
                >
                  {busyIds.has('macos-quick') ? <Loader2 className="w-4 h-4 animate-spin" /> : <ProviderIcon provider="macos" className="w-4 h-4" />}
                  Connect Local macOS Contacts (1-Click)
                </button>
              )}
            </div>
          ) : (
            <div className="space-y-3">
              {activeAccounts.map((acc) => {
                const p = asProvider(acc.type);
                const busy = busyIds.has(acc.id);
                const isCardSyncing = syncingTarget === 'all' || syncingTarget === p || syncingTarget === acc.id;
                const hasErr =
                  acc.status === 'error'
                  || Boolean(acc.last_error)
                  || acc.credentials_present === false
                  || acc.credentials_expired === true;
                const showReconnect = needsReconnect(acc);
                const errMessage =
                  acc.last_error
                  || (acc.credentials_present === false
                    ? 'Credentials missing — reconnect to resume sync.'
                    : acc.credentials_expired === true
                      ? 'Session expired — reconnect to resume sync.'
                      : hasErr
                        ? (showReconnect ? 'Connection requires re-authentication.' : 'Last sync encountered an error.')
                        : null);
                const contactCount = countForAccount(acc);
                const macICloudCount = p === 'macos' ? getICloudViaMacCount(acc) : null;
                return (
                  <div
                    key={acc.id}
                    className={`bg-white dark:bg-[#111827] rounded-2xl border p-5 shadow-sm space-y-3 ${
                      hasErr
                        ? 'border-rose-300 dark:border-rose-500/40'
                        : 'border-emerald-200/90 dark:border-emerald-500/35'
                    }`}
                  >
                    <div className="flex flex-wrap items-start justify-between gap-4">
                      <div className="flex items-start gap-3.5 min-w-[240px] flex-1">
                        <div className={`w-11 h-11 rounded-xl border flex items-center justify-center shrink-0 ${PROVIDER_ICON_CLS[p]}`}>
                          <ProviderIcon provider={p} className="w-6 h-6" />
                        </div>
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-2 flex-wrap">
                            <span className="inline-flex items-center gap-1 min-w-0">
                              <span className="text-sm font-bold text-slate-900 dark:text-slate-50 truncate">
                                {acc.name || PROVIDERS[p].title}
                              </span>
                              <button
                                type="button"
                                disabled={busy}
                                title="Rename account"
                                aria-label={`Rename ${acc.name || PROVIDERS[p].title}`}
                                onClick={() => {
                                  const nextName = window.prompt('Account name:', acc.name || PROVIDERS[p].title);
                                  if (nextName && nextName.trim() && nextName.trim() !== acc.name) {
                                    void updateAccount(acc, { name: nextName.trim() }, 'Account renamed');
                                  }
                                }}
                                className="p-1 rounded shrink-0 text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
                              >
                                <Pencil className="w-3 h-3" />
                              </button>
                            </span>
                            {hasErr ? (
                              <span className="inline-flex items-center gap-1 text-[11px] font-semibold px-2.5 py-0.5 rounded-full bg-rose-50 dark:bg-rose-500/15 text-rose-700 dark:text-rose-300 border border-rose-200 dark:border-rose-500/30">
                                <AlertCircle className="w-3 h-3" /> Sync Error
                              </span>
                            ) : (
                              <span className="inline-flex items-center gap-1 text-[11px] font-semibold px-2.5 py-0.5 rounded-full bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-500/30">
                                <CheckCircle2 className="w-3 h-3" /> Connected · Syncing
                              </span>
                            )}
                            {(p === 'google' || p === 'm365') && mirroredMacProviders.has(p) && (
                              <span
                                title="This account is also mirrored in Local macOS Contacts. Contacts are deduplicated automatically; keep this direct connection active for two-way group sync, or pause it to pull via macOS only."
                                className="inline-flex items-center gap-1 text-[11px] font-medium px-2 py-0.5 rounded-full bg-slate-100 dark:bg-slate-800/80 text-slate-600 dark:text-slate-300 border border-slate-200/80 dark:border-slate-700/80"
                              >
                                <Info className="w-3 h-3 text-slate-400 dark:text-slate-500" />
                                Also mirrored via macOS · Deduplicated
                              </span>
                            )}
                          </div>
                          <div className="text-xs text-slate-600 dark:text-slate-300 mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-1 tabular-nums">
                            {contactCount === 0 && (acc.stats?.pulled ?? 0) === 0 && (acc.stats?.pushed ?? 0) === 0 ? (
                              <>
                                {typeof acc.stats?.remote_total === 'number' && (
                                  <span className="font-medium text-slate-800 dark:text-slate-100">
                                    {acc.stats.remote_total} in cloud
                                  </span>
                                )}
                                <span className="inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-semibold bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300 border border-amber-200/80 dark:border-amber-500/30">
                                  Initial sync pending · Click Sync Now
                                </span>
                              </>
                            ) : (
                              <span className="font-medium text-slate-800 dark:text-slate-100">{contactCount} contacts</span>
                            )}
                            {macICloudCount !== null && (
                              <>
                                <span className="text-slate-300 dark:text-slate-600">·</span>
                                <span
                                  className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-sky-50 dark:bg-sky-500/15 border border-sky-200/80 dark:border-sky-500/30 font-semibold text-sky-700 dark:text-sky-300"
                                  title="Live iCloud container count reported by Local macOS Contacts"
                                >
                                  <ProviderIcon provider="icloud" className="w-3.5 h-3.5 shrink-0" />
                                  iCloud (via macOS): {macICloudCount}
                                </span>
                              </>
                            )}
                            <span className="text-slate-300 dark:text-slate-600">·</span>
                            <span>Pulled {acc.stats?.pulled ?? 0} · Pushed {acc.stats?.pushed ?? 0}</span>
                          </div>
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center gap-2 min-w-0 max-w-full">
                        {(showReconnect || ((p === 'google' || p === 'm365') && !/\S+@\S+/.test(acc.name || ''))) && (
                          <button
                            type="button"
                            onClick={() => handleReconnect(acc)}
                            disabled={busy}
                            title={showReconnect ? 'Reconnect account' : 'Sign in again to display account email'}
                            className={`inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-semibold disabled:opacity-50 shadow-xs ${
                              showReconnect
                                ? 'bg-amber-600 hover:bg-amber-700 text-white'
                                : 'border border-slate-200 dark:border-slate-700/80 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800'
                            }`}
                          >
                            {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
                            {busy ? 'Signing in...' : showReconnect ? 'Reconnect' : 'Detect Email'}
                          </button>
                        )}
                        <select
                          value={acc.sync_direction}
                          disabled={busy}
                          onChange={(e) => updateAccount(acc, { sync_direction: e.target.value as SyncDirection }, `Sync mode updated for ${PROVIDERS[p].shortLabel}`)}
                          className="text-xs font-medium bg-slate-50 dark:bg-slate-900/70 border border-slate-200 dark:border-slate-700/80 rounded-lg px-2.5 py-1.5 text-slate-800 dark:text-slate-200"
                        >
                          <option value="two_way">Two-Way Sync (Both ways)</option>
                          <option value="pull_only">Download Only (One-way pull)</option>
                          <option value="push_only">Upload Only (One-way push)</option>
                        </select>
                        <select
                          value={acc.account_profile ?? 'all'}
                          disabled={busy}
                          title="Keep Work and Personal contacts isolated across accounts"
                          onChange={(e) => {
                            const nextProf = e.target.value as 'all' | 'work' | 'personal';
                            const label = nextProf === 'all' ? 'Shared (All)' : nextProf === 'work' ? 'Work only' : 'Personal only';
                            updateAccount(acc, { account_profile: nextProf }, `${PROVIDERS[p].shortLabel} set to ${label}`);
                          }}
                          className={`text-xs font-semibold border rounded-lg px-2.5 py-1.5 transition ${
                            acc.account_profile === 'work'
                              ? 'bg-indigo-50 dark:bg-indigo-500/15 border-indigo-200 dark:border-indigo-500/40 text-indigo-700 dark:text-indigo-200'
                              : acc.account_profile === 'personal'
                                ? 'bg-teal-50 dark:bg-teal-500/15 border-teal-200 dark:border-teal-500/40 text-teal-700 dark:text-teal-200'
                                : 'bg-slate-50 dark:bg-slate-900/70 border-slate-200 dark:border-slate-700/80 text-slate-700 dark:text-slate-200'
                          }`}
                        >
                          <option value="all">Profile: All</option>
                          <option value="work">Profile: Work</option>
                          <option value="personal">Profile: Personal</option>
                        </select>
                        {(groups.length > 0 || (acc.scoped_groups?.length ?? 0) > 0) && (
                          <button
                            type="button"
                            onClick={() => setScopeEditorId((prev) => (prev === acc.id ? null : acc.id))}
                            disabled={busy}
                            title="Choose which contact groups sync to this account"
                            className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-semibold border transition ${
                              (acc.scoped_groups?.length ?? 0) > 0
                                ? 'border-indigo-300 dark:border-indigo-500/40 bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-200'
                                : 'border-slate-200 dark:border-slate-700/80 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800'
                            }`}
                          >
                            <Filter className="w-3.5 h-3.5" />
                            {(acc.scoped_groups?.length ?? 0) > 0
                              ? `Scope: ${acc.scoped_groups!.slice(0, 2).join(', ')}${acc.scoped_groups!.length > 2 ? ` +${acc.scoped_groups!.length - 2}` : ''}`
                              : 'Scope: All'}
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => handleSyncSingle(acc)}
                          disabled={busy || isAnySyncing}
                          className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 dark:border-slate-700/80 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 disabled:opacity-50"
                        >
                          <RefreshCw className={`w-3.5 h-3.5 ${isCardSyncing ? 'animate-spin' : ''}`} />
                          {isCardSyncing ? 'Syncing...' : 'Sync Now'}
                        </button>
                        <button
                          type="button"
                          role="switch"
                          aria-checked={true}
                          aria-label={`Turn off ${PROVIDERS[p].shortLabel}`}
                          title={`Turn off ${PROVIDERS[p].shortLabel}`}
                          onClick={() => updateAccount(acc, { enabled: false, last_error: null }, `${PROVIDERS[p].shortLabel} turned off`)}
                          disabled={busy}
                          className="relative inline-flex h-6 w-11 shrink-0 cursor-pointer items-center rounded-full bg-emerald-500 transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-emerald-500 disabled:opacity-50"
                        >
                          <span className="inline-block h-4 w-4 translate-x-6 transform rounded-full bg-white shadow transition-transform" />
                        </button>
                        <button
                          type="button"
                          onClick={() => handleDisconnect(acc)}
                          disabled={busy}
                          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-semibold text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-500/10"
                          title="Disconnect source"
                        >
                          <Unplug className="w-3.5 h-3.5" /> Disconnect
                        </button>
                      </div>
                    </div>

                    {scopeEditorId === acc.id && (
                      <div className="rounded-xl border border-indigo-200/80 dark:border-indigo-500/30 bg-indigo-50/40 dark:bg-indigo-500/10 p-3 space-y-2">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-xs font-semibold text-slate-800 dark:text-slate-100">
                            Account Scoping — choose which groups push to {acc.name || PROVIDERS[p].shortLabel}
                          </span>
                          <button
                            type="button"
                            onClick={() => updateAccount(acc, { scoped_groups: [] }, `Scoped ${PROVIDERS[p].shortLabel} to all contacts`)}
                            disabled={busy || (acc.scoped_groups?.length ?? 0) === 0}
                            className="text-[11px] font-semibold text-indigo-700 dark:text-indigo-300 hover:underline disabled:opacity-40"
                          >
                            Reset to All Contacts
                          </button>
                        </div>
                        <div className="flex flex-wrap gap-1.5">
                          {groups.map((grp) => {
                            const current = acc.scoped_groups ?? [];
                            const active = current.some((g) => g.toLowerCase() === grp.name.toLowerCase() || g === grp.id);
                            return (
                              <button
                                key={grp.id}
                                type="button"
                                disabled={busy}
                                onClick={() => {
                                  const next = active
                                    ? current.filter((g) => g.toLowerCase() !== grp.name.toLowerCase() && g !== grp.id)
                                    : [...current, grp.name];
                                  updateAccount(
                                    acc,
                                    { scoped_groups: next },
                                    next.length > 0
                                      ? `Scoped ${PROVIDERS[p].shortLabel} to ${next.join(', ')}`
                                      : `Scoped ${PROVIDERS[p].shortLabel} to all contacts`,
                                  );
                                }}
                                className={`px-2.5 py-1 rounded-full text-xs font-medium border transition ${
                                  active
                                    ? 'bg-indigo-600 text-white border-indigo-600'
                                    : 'bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 border-slate-200 dark:border-slate-700 hover:bg-slate-50 dark:hover:bg-slate-800'
                                }`}
                              >
                                {grp.name}
                              </button>
                            );
                          })}
                        </div>
                        <p className="text-[11px] text-slate-600 dark:text-slate-400">
                          When groups are selected, only contacts in those groups will be created in this account (already-linked contacts stay untouched).
                        </p>
                      </div>
                    )}

                    {APPLE_TRADEOFF_COPY[p] && (
                      <p className="text-xs text-slate-500 dark:text-slate-400 leading-relaxed">
                        {APPLE_TRADEOFF_COPY[p]}
                      </p>
                    )}

                    {p === 'macos' && (() => {
                      const activeContainers = (acc.bridged_containers ?? []).filter(isNonEmptyBridgedContainer);
                      return (
                        <div className="pt-2.5 border-t border-slate-100 dark:border-slate-800/80">
                          <div className="text-[11px] font-semibold text-slate-700 dark:text-slate-200">
                            Apple Contacts folders on this Mac:
                          </div>
                          {activeContainers.length > 0 ? (
                            <BridgedContainerPills containers={activeContainers} accounts={accounts} showMirrorStatus />
                          ) : (
                            <p className="text-xs text-slate-600 dark:text-slate-300 mt-1">
                              On My Mac &amp; enabled macOS Internet Accounts (iCloud, Exchange, Google).
                            </p>
                          )}
                          <p className="text-[11px] text-slate-500 dark:text-slate-400 mt-1.5">
                            Google and Microsoft accounts connected directly below are skipped here automatically to prevent duplicates.
                          </p>
                        </div>
                      );
                    })()}

                    {errMessage && (
                      <div className="text-xs text-rose-700 dark:text-rose-300 bg-rose-50 dark:bg-rose-500/15 border border-rose-200 dark:border-rose-500/30 rounded-xl px-3 py-2 flex items-start gap-2">
                        <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" /> <span>{errMessage}</span>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </section>

        {/* Section 2: Off / Paused Sources (Not Syncing) */}
        {pausedAccounts.length > 0 && (
          <section className="space-y-3">
            <div className="flex items-center gap-2">
              <span className="w-2 h-2 rounded-full bg-amber-400" />
              <h2 className="text-xs font-bold uppercase tracking-wider text-slate-600 dark:text-slate-300">
                Off — Not Syncing ({pausedAccounts.length})
              </h2>
            </div>
            <div className="space-y-2.5">
              {pausedAccounts.map((acc) => {
                const p = asProvider(acc.type);
                const busy = busyIds.has(acc.id);
                const handledViaMacOS = onMac && Boolean(activeMacAccount) && p === 'icloud';
                const handledViaDirectICloud = onMac && Boolean(activeICloudAccount) && p === 'macos';
                return (
                  <div
                    key={acc.id}
                    className="bg-slate-100/75 dark:bg-slate-900/45 rounded-2xl border border-slate-200/90 dark:border-slate-800 p-4 space-y-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-4">
                      <div className="flex items-center gap-3.5 min-w-0">
                        <div className="w-10 h-10 rounded-xl border border-slate-200 dark:border-slate-700/80 bg-slate-200/60 dark:bg-slate-800/80 flex items-center justify-center shrink-0">
                          <ProviderIcon provider={p} className="w-5 h-5 grayscale opacity-60" />
                        </div>
                        <div className="min-w-0">
                          <div className="flex items-center gap-2 flex-wrap">
                            <span className="text-sm font-semibold text-slate-700 dark:text-slate-200">{acc.name || PROVIDERS[p].title}</span>
                            {handledViaMacOS ? (
                              <span className="inline-flex items-center gap-1 text-[11px] font-semibold px-2.5 py-0.5 rounded-full bg-sky-50 dark:bg-sky-500/15 text-sky-700 dark:text-sky-300 border border-sky-200/80 dark:border-sky-500/30">
                                <CheckCircle2 className="w-3 h-3" /> Handled via Local macOS Contacts
                              </span>
                            ) : handledViaDirectICloud ? (
                              <span className="inline-flex items-center gap-1 text-[11px] font-semibold px-2 py-0.5 rounded-full bg-slate-200/80 dark:bg-slate-800 text-slate-700 dark:text-slate-300 border border-slate-300/80 dark:border-slate-700">
                                <Pause className="w-3 h-3" /> Paused · Direct CardDAV Active
                              </span>
                            ) : (
                              <span className="inline-flex items-center gap-1 text-[11px] font-semibold px-2 py-0.5 rounded-full bg-amber-100/80 dark:bg-amber-500/15 text-amber-800 dark:text-amber-300 border border-amber-200/80 dark:border-amber-500/30">
                                <Pause className="w-3 h-3" /> Off · Not Syncing
                              </span>
                            )}
                          </div>
                          <div className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">
                            {handledViaMacOS
                              ? `Syncing through Local macOS Contacts${icloudViaMacCount !== null ? ` · iCloud (via macOS): ${icloudViaMacCount} contacts` : ''}`
                              : handledViaDirectICloud
                                ? 'Paused while Apple iCloud CardDAV is active · Switch back anytime'
                                : `${countForAccount(acc)} contacts saved locally · Turn on to sync again`}
                          </div>
                          {APPLE_TRADEOFF_COPY[p] && (
                            <p className="text-xs text-slate-500 dark:text-slate-400 mt-1 leading-relaxed">
                              {APPLE_TRADEOFF_COPY[p]}
                            </p>
                          )}
                        </div>
                      </div>
                      <div className="flex items-center gap-2 shrink-0">
                        {handledViaMacOS || handledViaDirectICloud ? (
                          <button
                            type="button"
                            onClick={() => handleResumeAccount(acc)}
                            disabled={busy}
                            className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 disabled:opacity-45"
                          >
                            <ArrowRight className="w-3.5 h-3.5" />
                            {handledViaMacOS
                              ? 'Switch to Direct iCloud Sync'
                              : 'Switch to Local macOS Contacts'}
                          </button>
                        ) : (
                          <button
                            type="button"
                            role="switch"
                            aria-checked={false}
                            aria-label={`Turn on ${PROVIDERS[p].shortLabel}`}
                            title={`Turn on ${PROVIDERS[p].shortLabel}`}
                            onClick={() => handleResumeAccount(acc)}
                            disabled={busy}
                            className="relative inline-flex h-6 w-11 shrink-0 cursor-pointer items-center rounded-full bg-slate-200 dark:bg-slate-700 transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 disabled:opacity-45"
                          >
                            <span className="inline-block h-4 w-4 translate-x-1 transform rounded-full bg-white shadow transition-transform" />
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => handleDisconnect(acc)}
                          disabled={busy}
                          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-semibold text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-500/10"
                          title="Disconnect source"
                        >
                          <Unplug className="w-3.5 h-3.5" /> Disconnect
                        </button>
                      </div>
                    </div>

                    {scopeEditorId === acc.id && (
                      <div className="rounded-xl border border-indigo-200/80 dark:border-indigo-500/30 bg-indigo-50/40 dark:bg-indigo-500/10 p-3 space-y-2">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-xs font-semibold text-slate-800 dark:text-slate-100">
                            Account Scoping — choose which groups push to {acc.name || PROVIDERS[p].shortLabel}
                          </span>
                          <button
                            type="button"
                            onClick={() => updateAccount(acc, { scoped_groups: [] }, `Scoped ${PROVIDERS[p].shortLabel} to all contacts`)}
                            disabled={busy || (acc.scoped_groups?.length ?? 0) === 0}
                            className="text-[11px] font-semibold text-indigo-700 dark:text-indigo-300 hover:underline disabled:opacity-40"
                          >
                            Reset to All Contacts
                          </button>
                        </div>
                        <div className="flex flex-wrap gap-1.5">
                          {groups.map((grp) => {
                            const current = acc.scoped_groups ?? [];
                            const active = current.some((g) => g.toLowerCase() === grp.name.toLowerCase() || g === grp.id);
                            return (
                              <button
                                key={grp.id}
                                type="button"
                                disabled={busy}
                                onClick={() => {
                                  const next = active
                                    ? current.filter((g) => g.toLowerCase() !== grp.name.toLowerCase() && g !== grp.id)
                                    : [...current, grp.name];
                                  updateAccount(
                                    acc,
                                    { scoped_groups: next },
                                    next.length > 0
                                      ? `Scoped ${PROVIDERS[p].shortLabel} to ${next.join(', ')}`
                                      : `Scoped ${PROVIDERS[p].shortLabel} to all contacts`,
                                  );
                                }}
                                className={`px-2.5 py-1 rounded-full text-xs font-medium border transition ${
                                  active
                                    ? 'bg-indigo-600 text-white border-indigo-600'
                                    : 'bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 border-slate-200 dark:border-slate-700 hover:bg-slate-50 dark:hover:bg-slate-800'
                                }`}
                              >
                                {grp.name}
                              </button>
                            );
                          })}
                        </div>
                        <p className="text-[11px] text-slate-600 dark:text-slate-400">
                          When groups are selected, only contacts in those groups will be created in this account (already-linked contacts stay untouched).
                        </p>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </section>
        )}

        {/* Section 3: Disconnected Sources (Clearly Greyed Out) */}
        {disconnectedProviders.length > 0 && (
          <section className="space-y-3">
            <div className="flex items-center gap-2">
              <span className="w-2 h-2 rounded-full bg-slate-300 dark:bg-slate-600" />
              <h2 className="text-xs font-bold uppercase tracking-wider text-slate-500 dark:text-slate-400">
                Disconnected Sources ({disconnectedProviders.length})
              </h2>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
              {disconnectedProviders.map((pid) => {
                const isMac = pid === 'macos';
                const isOAuth = pid === 'google' || pid === 'm365';
                const oauthLabel = pid === 'google' ? 'Sign in with Google' : 'Sign in with Microsoft';
                const handledViaMacOS = onMac && Boolean(activeMacAccount) && pid === 'icloud';
                const handledViaDirectICloud = onMac && Boolean(activeICloudAccount) && pid === 'macos';

                return (
                  <div
                    key={pid}
                    className={`rounded-2xl border p-4 flex flex-col justify-between gap-3 transition-colors ${
                      isMac && onMac
                        ? 'bg-slate-100/90 dark:bg-slate-900/60 border-slate-300 dark:border-slate-700'
                        : 'bg-slate-100/65 dark:bg-slate-900/40 border-slate-200/80 dark:border-slate-800/90'
                    }`}
                  >
                    <div className="space-y-2.5">
                      <div className="flex items-start justify-between gap-2">
                        <div className="flex items-center gap-3 min-w-0">
                          <div className="w-10 h-10 rounded-xl border border-slate-200/90 dark:border-slate-700/70 bg-slate-200/60 dark:bg-slate-800/70 flex items-center justify-center shrink-0">
                            <ProviderIcon provider={pid} className="w-5 h-5 grayscale opacity-55" />
                          </div>
                          <div className="min-w-0">
                            <div className="text-xs font-bold text-slate-700 dark:text-slate-300 truncate">
                              {PROVIDERS[pid].title}
                            </div>
                            {handledViaMacOS ? (
                              <span className="inline-flex items-center gap-1 mt-1 text-[10px] font-semibold px-2 py-0.5 rounded-full bg-sky-50 dark:bg-sky-500/15 text-sky-700 dark:text-sky-300 border border-sky-200/80 dark:border-sky-500/30">
                                <CheckCircle2 className="w-2.5 h-2.5" />
                                Handled via Local macOS Contacts
                              </span>
                            ) : (
                              <span className="inline-flex items-center gap-1 mt-1 text-[10px] font-semibold px-2 py-0.5 rounded-full bg-slate-200/80 dark:bg-slate-800 text-slate-600 dark:text-slate-400 border border-slate-300/60 dark:border-slate-700/80">
                                <CircleSlash className="w-2.5 h-2.5" />
                                Disconnected
                              </span>
                            )}
                          </div>
                        </div>
                        {isMac && onMac && !handledViaDirectICloud && (
                          <span className="inline-flex items-center gap-1 text-[10px] font-semibold px-2 py-0.5 rounded-full bg-slate-200/80 dark:bg-slate-800 text-slate-600 dark:text-slate-300 border border-slate-300/70 dark:border-slate-700 shrink-0">
                            Optional Fallback
                          </span>
                        )}
                      </div>

                      <p className="text-xs text-slate-600 dark:text-slate-400 leading-relaxed">
                        {handledViaMacOS && icloudViaMacCount !== null
                          ? `Syncing ${icloudViaMacCount} iCloud contacts through Local macOS Contacts. Switch to Direct iCloud Sync to sync directly with an app-specific password.`
                          : APPLE_TRADEOFF_COPY[pid]
                            ? APPLE_TRADEOFF_COPY[pid]
                            : isOAuth
                              ? 'Not connected. Sign in to connect directly.'
                              : 'Not connected.'}
                      </p>
                    </div>

                    <div className="flex items-center justify-between gap-2 pt-1">
                      {isMac ? (
                        <button
                          type="button"
                          onClick={handleConnectMacOSWithGuard}
                          disabled={busyIds.has('macos-quick')}
                          className="inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 flex-1 disabled:opacity-45 disabled:cursor-not-allowed"
                        >
                          {busyIds.has('macos-quick') && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                          {handledViaDirectICloud ? 'Switch to Local macOS Contacts' : 'Connect Local macOS Contacts'}
                        </button>
                      ) : isOAuth ? (
                        <>
                          <button
                            type="button"
                            onClick={() => handleBrowserOAuth(pid)}
                            disabled={busyIds.has(`oauth-${pid}`)}
                            className="inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-300 dark:border-slate-700 bg-white/80 dark:bg-slate-900/70 text-slate-700 dark:text-slate-300 hover:bg-white dark:hover:bg-slate-800 flex-1 disabled:opacity-45 disabled:cursor-not-allowed"
                          >
                            {busyIds.has(`oauth-${pid}`) ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <ExternalLink className="w-3.5 h-3.5" />}
                            {oauthLabel}
                          </button>
                          <button
                            type="button"
                            onClick={() => onOpenAddSource(pid)}
                            className="px-2.5 py-1.5 rounded-lg text-[11px] font-semibold border border-slate-200 dark:border-slate-700/80 text-slate-600 dark:text-slate-400 hover:bg-white dark:hover:bg-slate-800 disabled:opacity-45 disabled:cursor-not-allowed shrink-0"
                          >
                            Config
                          </button>
                        </>
                      ) : (
                        <>
                          <button
                            type="button"
                            onClick={handleConnectICloudWithGuard}
                            className="inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-300 dark:border-slate-700 bg-white/80 dark:bg-slate-900/70 text-slate-700 dark:text-slate-300 hover:bg-white dark:hover:bg-slate-800 flex-1 disabled:opacity-45 disabled:cursor-not-allowed"
                          >
                            {handledViaMacOS ? 'Switch to Direct iCloud Sync' : 'Connect iCloud'}
                          </button>
                          <a
                            href="https://account.apple.com"
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-[11px] font-semibold text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200 hover:bg-slate-200/60 dark:hover:bg-slate-800 shrink-0"
                          >
                            apple.com <ExternalLink className="w-3 h-3" />
                          </a>
                        </>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </section>
        )}

        {/* Section 4: Import from files */}
        <section className="space-y-3">
          <div className="flex items-center gap-2">
            <span className="w-2 h-2 rounded-full bg-blue-500" />
            <h2 className="text-xs font-bold uppercase tracking-wider text-slate-700 dark:text-slate-200">
              Import from files
            </h2>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div className="bg-white dark:bg-[#111827] rounded-2xl border border-slate-200/90 dark:border-slate-800 p-5 shadow-sm flex flex-col justify-between gap-4">
              <div className="flex items-start gap-3.5 min-w-0">
                <div className="w-10 h-10 rounded-xl border border-blue-200 dark:border-blue-500/30 bg-blue-50 dark:bg-blue-500/15 text-blue-600 dark:text-blue-400 flex items-center justify-center shrink-0">
                  <Upload className="w-5 h-5" />
                </div>
                <div className="min-w-0">
                  <div className="text-sm font-bold text-slate-900 dark:text-slate-50">
                    CSV &amp; vCard
                  </div>
                  <p className="text-xs text-slate-600 dark:text-slate-300 mt-1 leading-relaxed">
                    Import contacts locally from standard <span className="font-mono">.vcf</span> or <span className="font-mono">.csv</span> files with automatic duplicate detection.
                  </p>
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => {
                      downloadCsvTemplate();
                      onNotify(`Downloaded ${CSV_TEMPLATE_FILENAME}`);
                    }}
                    className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-[11px] font-semibold text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-slate-100 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
                  >
                    <Download className="w-3.5 h-3.5" />
                    Download Template
                  </button>
                  <button
                    type="button"
                    onClick={() => setCopilotModalOpen(true)}
                    className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-[11px] font-semibold text-indigo-600 dark:text-indigo-400 hover:text-indigo-700 dark:hover:text-indigo-300 hover:bg-indigo-50 dark:hover:bg-indigo-500/15 transition-colors"
                  >
                    <Sparkles className="w-3.5 h-3.5" />
                    Extract from Email (Copilot)
                  </button>
                </div>

                <label className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-semibold border border-slate-200 dark:border-slate-700/80 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 cursor-pointer shadow-sm transition-colors">
                  <Upload className="w-3.5 h-3.5" />
                  Import .vcf / .csv
                  <input
                    type="file"
                    accept=".vcf,.vcard,.csv,text/vcard,text/csv"
                    className="hidden"
                    onChange={async (e) => {
                      const file = e.target.files?.[0];
                      e.target.value = '';
                      if (!file) return;
                      await onImportFile(file);
                    }}
                  />
                </label>
              </div>
            </div>

            <div className="bg-white dark:bg-[#111827] rounded-2xl border border-slate-200/90 dark:border-slate-800 p-5 shadow-sm flex flex-col justify-between gap-4">
              <div className="flex items-start gap-3.5 min-w-0">
                <div className="w-10 h-10 rounded-xl border border-[#0A66C2]/25 dark:border-sky-500/30 bg-[#0A66C2]/10 dark:bg-[#0A66C2]/20 text-[#0A66C2] dark:text-sky-300 flex items-center justify-center shrink-0">
                  <LinkedInBadgeIcon className="w-5 h-5" />
                </div>
                <div className="min-w-0">
                  <div className="text-sm font-bold text-slate-900 dark:text-slate-50">
                    LinkedIn Connections
                  </div>
                  <p className="text-xs text-slate-600 dark:text-slate-300 mt-1 leading-relaxed">
                    Import your LinkedIn network safely via official <span className="font-mono">Connections.csv</span> export with automatic deduplication.
                  </p>
                </div>
              </div>

              <div className="flex items-center justify-end">
                <button
                  type="button"
                  onClick={onOpenLinkedInImport}
                  className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-semibold border border-[#0A66C2]/30 dark:border-sky-500/35 bg-[#0A66C2]/10 dark:bg-[#0A66C2]/20 text-[#0A66C2] dark:text-sky-300 hover:bg-[#0A66C2]/15 dark:hover:bg-[#0A66C2]/30 shadow-sm transition-colors"
                >
                  <LinkedInBadgeIcon className="w-3.5 h-3.5" />
                  Import LinkedIn CSV
                </button>
              </div>
            </div>
          </div>
        </section>

        {onOpenActivity && (
          <div className="pt-1 flex justify-end">
            <button
              type="button"
              onClick={onOpenActivity}
              className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-500 dark:text-slate-400 hover:text-blue-600 dark:hover:text-blue-400 transition-colors"
            >
              View sync &amp; audit log in Activity
              <ArrowRight className="w-3.5 h-3.5" />
            </button>
          </div>
        )}
      </div>

      <CopilotPromptModal
        open={copilotModalOpen}
        onClose={() => setCopilotModalOpen(false)}
        onNotify={onNotify}
      />

      {switchConfirm && (
        <div className="fixed inset-0 z-50 bg-slate-900/50 dark:bg-slate-950/70 backdrop-blur-sm flex items-center justify-center p-4">
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="apple-switch-modal-title"
            className="bg-white dark:bg-[#111827] rounded-2xl shadow-2xl border border-slate-200 dark:border-slate-700/80 w-full max-w-md overflow-hidden"
          >
            <div className="p-5 space-y-3">
              <div className="flex items-start gap-3">
                <div className="w-10 h-10 rounded-xl bg-amber-50 dark:bg-amber-500/15 border border-amber-200 dark:border-amber-500/30 text-amber-600 dark:text-amber-400 flex items-center justify-center shrink-0">
                  <AlertCircle className="w-5 h-5" />
                </div>
                <div className="space-y-1 min-w-0">
                  <h3 id="apple-switch-modal-title" className="text-sm font-bold text-slate-900 dark:text-slate-100">
                    {switchConfirm.targetProvider === 'icloud' ? 'Switch to Direct iCloud Sync?' : 'Switch to Local macOS Contacts?'}
                  </h3>
                  <p className="text-xs text-slate-600 dark:text-slate-300 leading-relaxed">
                    Enabling{' '}
                    <span className="font-semibold text-slate-900 dark:text-slate-100">
                      {APPLE_SOURCE_LABEL[switchConfirm.targetProvider]}
                    </span>{' '}
                    will automatically pause{' '}
                    <span className="font-semibold text-slate-900 dark:text-slate-100">
                      {APPLE_SOURCE_LABEL[asProvider(switchConfirm.activeOther.type) as 'macos' | 'icloud']}
                    </span>{' '}
                    to prevent duplicate iCloud contacts. Continue?
                  </p>
                </div>
              </div>
              <div className="rounded-xl bg-slate-50 dark:bg-slate-900/70 border border-slate-200/80 dark:border-slate-800 px-3.5 py-2.5 text-[11px] text-slate-600 dark:text-slate-400 leading-relaxed">
                {APPLE_TRADEOFF_COPY[switchConfirm.targetProvider]}
              </div>
            </div>
            <div className="px-5 py-3.5 bg-slate-50/80 dark:bg-slate-900/50 border-t border-slate-200/80 dark:border-slate-800 flex items-center justify-end gap-2">
              <button
                type="button"
                disabled={switchingProvider}
                onClick={() => setSwitchConfirm(null)}
                className="px-3.5 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={switchingProvider}
                onClick={handleConfirmAppleSwitch}
                className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-lg text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50 shadow-sm"
              >
                {switchingProvider && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                {switchingProvider
                  ? 'Switching...'
                  : switchConfirm.targetProvider === 'icloud'
                    ? 'Switch to Direct CardDAV'
                    : 'Switch to Local macOS Contacts'}
              </button>
            </div>
          </div>
        </div>
      )}
    </main>
  );
};
