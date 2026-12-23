import React, { useMemo, useState } from 'react';
import {
  AlertCircle, ArrowRight, CheckCircle2, CircleSlash, ExternalLink, Info,
  Loader2, Pause, Play, Plus, RefreshCw, Sparkles, Unplug, Upload,
} from 'lucide-react';
import { connectAccount, disconnectAccount, oauthConnectAccount, triggerSync } from '../api';
import { AccountConfig, BridgeMode, CanonicalContact, ProviderId, SyncDirection } from '../types';
import { isMacOSPlatform, PROVIDERS } from './AccountSetupHelpers';
import { LinkedInBadgeIcon } from './LinkedInImportModal';
import {
  BridgedContainerPills,
  isNonEmptyBridgedContainer,
  ProviderIcon,
} from './ProviderIcon';
import { needsReconnect } from './ReconnectBanner';

interface SyncSourcesViewProps {
  mode: BridgeMode;
  accounts: AccountConfig[];
  contacts: CanonicalContact[];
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

const asProvider = (val: string): ProviderId =>
  val === 'macos' || val === 'google' || val === 'icloud' || val === 'm365' ? val : 'macos';

export const SyncSourcesView: React.FC<SyncSourcesViewProps> = ({
  mode, accounts, contacts, onOpenAddSource, onOpenBridgeSettings, onImportFile, onOpenLinkedInImport, onOpenActivity, onRefreshAll, onNotify,
}) => {
  const [busyId, setBusyId] = useState<string | null>(null);
  const [syncingAll, setSyncingAll] = useState(false);
  const onMac = useMemo(() => isMacOSPlatform(), []);

  const countForProvider = (provider: ProviderId) => {
    const linked = contacts.filter((c) => Boolean(c.links?.[provider])).length;
    if (linked > 0) return linked;
    const acc = accounts.find((a) => a.type === provider);
    return (acc?.stats?.pulled ?? 0) + (acc?.stats?.pushed ?? 0);
  };

  const updateAccount = async (acc: AccountConfig, patch: Partial<AccountConfig>, label: string) => {
    const p = asProvider(acc.type);
    setBusyId(acc.id);
    try {
      const payload = patch.enabled === false ? { ...acc, ...patch, last_error: null } : { ...acc, ...patch };
      await connectAccount(p, payload);
      await onRefreshAll();
      onNotify(label);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : 'Unable to update source');
    } finally { setBusyId(null); }
  };

  const handleQuickConnectMacOS = async () => {
    setBusyId('macos-quick');
    try {
      await connectAccount('macos', {
        name: 'macOS Contacts', enabled: true, sync_direction: 'two_way', credentials: {},
      });
      await triggerSync();
      await onRefreshAll();
      onNotify('Connected & synced macOS Contacts (iCloud / Exchange / Google)');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : 'Unable to connect macOS Contacts');
    } finally { setBusyId(null); }
  };

  const handleBrowserOAuth = async (provider: 'google' | 'm365') => {
    setBusyId(`oauth-${provider}`);
    try {
      const connected = await oauthConnectAccount(provider, {});
      await onRefreshAll();
      onNotify(`Connected ${connected.name || PROVIDERS[provider].title} via browser OAuth`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Browser sign-in failed';
      onNotify(msg);
      if (/client_id|client id|credentials\.json/i.test(msg)) onOpenAddSource(provider);
    } finally { setBusyId(null); }
  };

  const handleReconnect = async (acc: AccountConfig) => {
    const p = asProvider(acc.type);
    if (p === 'icloud') {
      onOpenAddSource('icloud');
      return;
    }
    if (p !== 'google' && p !== 'm365') return;
    setBusyId(acc.id);
    try {
      const connected = await oauthConnectAccount(p, {});
      await onRefreshAll();
      onNotify(`Reconnected ${connected.name || PROVIDERS[p].title}`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Reconnect failed';
      onNotify(msg);
      if (/client_id|client id|credentials\.json|offline|bridge/i.test(msg)) onOpenAddSource(p);
    } finally { setBusyId(null); }
  };

  const handleSyncSingle = async (acc: AccountConfig) => {
    setBusyId(acc.id);
    try {
      await triggerSync();
      await onRefreshAll();
      onNotify(`Synced ${PROVIDERS[asProvider(acc.type)].shortLabel}`);
    } finally { setBusyId(null); }
  };

  const handleDisconnect = async (acc: AccountConfig) => {
    const p = asProvider(acc.type);
    setBusyId(acc.id);
    try {
      await disconnectAccount(p);
      await onRefreshAll();
      onNotify(`Disconnected ${PROVIDERS[p].shortLabel}`);
    } finally { setBusyId(null); }
  };

  const handleSyncAll = async () => {
    setSyncingAll(true);
    try {
      await triggerSync();
      await onRefreshAll();
      onNotify('Synced all active sources');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : 'Sync failed');
    } finally { setSyncingAll(false); }
  };

  const sortedAccounts = [...accounts].sort((a, b) => (a.type === 'macos' ? -1 : b.type === 'macos' ? 1 : 0));
  const activeAccounts = sortedAccounts.filter((a) => a.enabled && a.status !== 'paused');
  const pausedAccounts = sortedAccounts.filter((a) => !a.enabled || a.status === 'paused');
  const configuredTypes = new Set(accounts.map((a) => asProvider(a.type)));
  const disconnectedProviders = ALL_PROVIDERS.filter((pid) => !configuredTypes.has(pid));
  const macConfigured = configuredTypes.has('macos');
  const activeMacAccount = activeAccounts.find((a) => asProvider(a.type) === 'macos');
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
    <div className="flex-1 h-full overflow-y-auto bg-slate-50/70 dark:bg-[#0B0F1A] p-6 custom-scrollbar">
      <div className="max-w-5xl mx-auto space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-xl font-bold text-slate-900 dark:text-slate-50">Sync Sources</h1>
            <p className="text-xs text-slate-600 dark:text-slate-300 mt-0.5">
              {activeAccounts.length > 0
                ? `Pulling contacts from ${activeAccounts.length} active ${activeAccounts.length === 1 ? 'source' : 'sources'}. Other providers are disconnected.`
                : 'No sync sources connected yet. Connect macOS Contacts or sign in to a cloud provider.'}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleSyncAll}
              disabled={syncingAll || activeAccounts.length === 0}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-semibold border border-slate-200 dark:border-slate-700/80 bg-white dark:bg-[#111827] text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800/70 disabled:opacity-45 shadow-sm"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${syncingAll ? 'animate-spin' : ''}`} /> Sync All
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
                  To pull live contacts from macOS Contacts, Apple iCloud CardDAV, Google People API, or Microsoft Graph, start the local ContactsCraft Bridge and connect below.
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

        {/* Section 1: Active — Pulling Contacts From */}
        <section className="space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <span className="w-2 h-2 rounded-full bg-emerald-500" />
              <h2 className="text-xs font-bold uppercase tracking-wider text-slate-700 dark:text-slate-200">
                Pulling Contacts From ({activeAccounts.length})
              </h2>
            </div>
          </div>

          {activeAccounts.length === 0 ? (
            <div className="rounded-2xl border border-dashed border-slate-300 dark:border-slate-700 bg-white/80 dark:bg-[#111827]/70 p-6 flex flex-wrap items-center justify-between gap-4">
              <div className="space-y-1">
                <div className="text-sm font-semibold text-slate-800 dark:text-slate-100">
                  No active source is pulling contacts
                </div>
                <p className="text-xs text-slate-600 dark:text-slate-300">
                  Contacts are currently stored locally in this workspace. Connect a source below to start syncing.
                </p>
              </div>
              {!macConfigured && (
                <button
                  type="button"
                  onClick={handleQuickConnectMacOS}
                  disabled={busyId === 'macos-quick'}
                  className="inline-flex items-center gap-2 px-4 py-2.5 rounded-xl text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50 shadow-sm shrink-0"
                >
                  {busyId === 'macos-quick' ? <Loader2 className="w-4 h-4 animate-spin" /> : <ProviderIcon provider="macos" className="w-4 h-4" />}
                  Connect macOS Contacts (1-Click)
                </button>
              )}
            </div>
          ) : (
            <div className="space-y-3">
              {activeAccounts.map((acc) => {
                const p = asProvider(acc.type);
                const busy = busyId === acc.id;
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
                const contactCount = countForProvider(p);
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
                      <div className="flex items-start gap-3.5 min-w-0 flex-1">
                        <div className={`w-11 h-11 rounded-xl border flex items-center justify-center shrink-0 ${PROVIDER_ICON_CLS[p]}`}>
                          <ProviderIcon provider={p} className="w-6 h-6" />
                        </div>
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-2 flex-wrap">
                            <span className="text-sm font-bold text-slate-900 dark:text-slate-50">
                              {PROVIDERS[p].title}
                            </span>
                            {hasErr ? (
                              <span className="inline-flex items-center gap-1 text-[11px] font-semibold px-2.5 py-0.5 rounded-full bg-rose-50 dark:bg-rose-500/15 text-rose-700 dark:text-rose-300 border border-rose-200 dark:border-rose-500/30">
                                <AlertCircle className="w-3 h-3" /> Sync Error
                              </span>
                            ) : (
                              <span className="inline-flex items-center gap-1 text-[11px] font-semibold px-2.5 py-0.5 rounded-full bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-500/30">
                                <CheckCircle2 className="w-3 h-3" /> Connected · Pulling
                              </span>
                            )}
                            {(p === 'google' || p === 'm365') && mirroredMacProviders.has(p) && (
                              <span
                                title="This account is also mirrored in macOS Contacts. Contacts are deduplicated automatically; keep this direct connection active for two-way group sync, or pause it to pull via macOS only."
                                className="inline-flex items-center gap-1 text-[11px] font-medium px-2 py-0.5 rounded-full bg-slate-100 dark:bg-slate-800/80 text-slate-600 dark:text-slate-300 border border-slate-200/80 dark:border-slate-700/80"
                              >
                                <Info className="w-3 h-3 text-slate-400 dark:text-slate-500" />
                                Also mirrored via macOS · Deduplicated
                              </span>
                            )}
                          </div>
                          <div className="text-xs text-slate-600 dark:text-slate-300 mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-1 tabular-nums">
                            <span className="font-medium text-slate-800 dark:text-slate-100">{contactCount} contacts</span>
                            <span className="text-slate-300 dark:text-slate-600">·</span>
                            <span>Pulled {acc.stats?.pulled ?? 0} · Pushed {acc.stats?.pushed ?? 0}</span>
                          </div>

                          {p === 'macos' && (() => {
                            const activeContainers = (acc.bridged_containers ?? []).filter(isNonEmptyBridgedContainer);
                            return (
                              <div className="mt-3 pt-2.5 border-t border-slate-100 dark:border-slate-800/80">
                                <div className="text-[11px] font-semibold text-slate-700 dark:text-slate-200">
                                  Pulling locally from macOS Contacts containers:
                                </div>
                                {activeContainers.length > 0 ? (
                                  <BridgedContainerPills containers={activeContainers} />
                                ) : (
                                  <p className="text-xs text-slate-600 dark:text-slate-300 mt-1">
                                    On My Mac &amp; enabled macOS Internet Accounts (iCloud, Exchange, Google).
                                  </p>
                                )}
                                <p className="text-[11px] text-slate-500 dark:text-slate-400 mt-1.5">
                                  Mirrored accounts are deduplicated automatically—keep direct cloud connections active for two-way group sync, or pause them to pull via macOS only.
                                </p>
                              </div>
                            );
                          })()}
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center gap-2 shrink-0">
                        {showReconnect && (
                          <button
                            type="button"
                            onClick={() => handleReconnect(acc)}
                            disabled={busy}
                            className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-semibold bg-amber-600 hover:bg-amber-700 text-white disabled:opacity-50 shadow-xs"
                          >
                            {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
                            {busy ? 'Reconnecting...' : 'Reconnect'}
                          </button>
                        )}
                        <select
                          value={acc.sync_direction}
                          disabled={busy}
                          onChange={(e) => updateAccount(acc, { sync_direction: e.target.value as SyncDirection }, `Sync mode updated for ${PROVIDERS[p].shortLabel}`)}
                          className="text-xs font-medium bg-slate-50 dark:bg-slate-900/70 border border-slate-200 dark:border-slate-700/80 rounded-lg px-2.5 py-1.5 text-slate-800 dark:text-slate-200"
                        >
                          <option value="two_way">Two-Way Sync</option>
                          <option value="pull_only">One-Way Pull</option>
                          <option value="push_only">One-Way Push</option>
                        </select>
                        <button
                          type="button"
                          onClick={() => handleSyncSingle(acc)}
                          disabled={busy}
                          className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 dark:border-slate-700/80 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 disabled:opacity-50"
                        >
                          {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />} Sync Now
                        </button>
                        <button
                          type="button"
                          onClick={() => updateAccount(acc, { enabled: false, last_error: null }, 'Source paused')}
                          disabled={busy}
                          className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 dark:border-slate-700/80 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 disabled:opacity-50"
                        >
                          <Pause className="w-3.5 h-3.5" /> Pause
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

        {/* Section 2: Paused Sources (Not Pulling) */}
        {pausedAccounts.length > 0 && (
          <section className="space-y-3">
            <div className="flex items-center gap-2">
              <span className="w-2 h-2 rounded-full bg-amber-400" />
              <h2 className="text-xs font-bold uppercase tracking-wider text-slate-600 dark:text-slate-300">
                Paused — Not Pulling ({pausedAccounts.length})
              </h2>
            </div>
            <div className="space-y-2.5">
              {pausedAccounts.map((acc) => {
                const p = asProvider(acc.type);
                const busy = busyId === acc.id;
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
                            <span className="text-sm font-semibold text-slate-700 dark:text-slate-200">{PROVIDERS[p].title}</span>
                            <span className="inline-flex items-center gap-1 text-[11px] font-semibold px-2 py-0.5 rounded-full bg-amber-100/80 dark:bg-amber-500/15 text-amber-800 dark:text-amber-300 border border-amber-200/80 dark:border-amber-500/30">
                              <Pause className="w-3 h-3" /> Paused · Not Pulling
                            </span>
                          </div>
                          <div className="text-xs text-slate-600 dark:text-slate-400 mt-0.5">
                            {countForProvider(p)} contacts cached · Resume to sync again
                          </div>
                        </div>
                      </div>
                      <div className="flex items-center gap-2 shrink-0">
                        <button
                          type="button"
                          onClick={() => updateAccount(acc, { enabled: true }, 'Source resumed')}
                          disabled={busy}
                          className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 disabled:opacity-45"
                        >
                          <Play className="w-3.5 h-3.5" /> Resume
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
                              {PROVIDERS[pid].shortLabel}
                            </div>
                            <span className="inline-flex items-center gap-1 mt-1 text-[10px] font-semibold px-2 py-0.5 rounded-full bg-slate-200/80 dark:bg-slate-800 text-slate-600 dark:text-slate-400 border border-slate-300/60 dark:border-slate-700/80">
                              <CircleSlash className="w-2.5 h-2.5" />
                              Disconnected
                            </span>
                          </div>
                        </div>
                        {isMac && onMac && (
                          <span className="inline-flex items-center gap-1 text-[10px] font-semibold px-2 py-0.5 rounded-full bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300 border border-blue-200/80 dark:border-blue-500/30 shrink-0">
                            <Sparkles className="w-2.5 h-2.5" /> Recommended
                          </span>
                        )}
                      </div>

                      <p className="text-xs text-slate-600 dark:text-slate-400 leading-relaxed">
                        {isMac
                          ? 'Zero passwords. Pulls On My Mac, iCloud, Exchange & Google configured in macOS Contacts.'
                          : isOAuth
                            ? 'Not connected. Connect directly via browser OAuth 2.0.'
                            : 'Not connected. Connect directly via Apple ID & App-Specific Password.'}
                      </p>
                    </div>

                    <div className="flex items-center justify-between gap-2 pt-1">
                      {isMac ? (
                        <button
                          type="button"
                          onClick={handleQuickConnectMacOS}
                          disabled={busyId === 'macos-quick'}
                          className="inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 flex-1 disabled:opacity-45 disabled:cursor-not-allowed"
                        >
                          {busyId === 'macos-quick' && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                          Connect macOS
                        </button>
                      ) : isOAuth ? (
                        <>
                          <button
                            type="button"
                            onClick={() => handleBrowserOAuth(pid)}
                            disabled={busyId === `oauth-${pid}`}
                            className="inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-300 dark:border-slate-700 bg-white/80 dark:bg-slate-900/70 text-slate-700 dark:text-slate-300 hover:bg-white dark:hover:bg-slate-800 flex-1 disabled:opacity-45 disabled:cursor-not-allowed"
                          >
                            {busyId === `oauth-${pid}` ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <ExternalLink className="w-3.5 h-3.5" />}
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
                            onClick={() => onOpenAddSource('icloud')}
                            className="inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-300 dark:border-slate-700 bg-white/80 dark:bg-slate-900/70 text-slate-700 dark:text-slate-300 hover:bg-white dark:hover:bg-slate-800 flex-1 disabled:opacity-45 disabled:cursor-not-allowed"
                          >
                            Connect iCloud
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

              <div className="flex items-center justify-end">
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
    </div>
  );
};
