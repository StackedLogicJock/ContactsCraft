import React, { useMemo, useState } from 'react';
import {
  AlertCircle, Building2, CheckCircle2, Cloud, ExternalLink, Globe, Laptop,
  Loader2, Pause, Play, Plus, RefreshCw, Sparkles, Unplug,
} from 'lucide-react';
import { connectAccount, disconnectAccount, oauthConnectAccount, triggerSync } from '../api';
import { AccountConfig, CanonicalContact, ProviderId, SyncDirection } from '../types';
import { isMacOSPlatform, PROVIDERS } from './AccountSetupHelpers';
import { SyncActivityLogPanel } from './SyncActivityLogPanel';

interface SyncSourcesViewProps {
  accounts: AccountConfig[];
  contacts: CanonicalContact[];
  onOpenAddSource: (provider?: ProviderId) => void;
  onRefreshAll: () => Promise<void>;
  onNotify: (msg: string) => void;
}

const PROVIDER_ICON: Record<ProviderId, { Icon: React.FC<{ className?: string }>; cls: string }> = {
  macos: { Icon: Laptop, cls: 'bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300 border-blue-200 dark:border-blue-500/30' },
  google: { Icon: Globe, cls: 'bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-500/30' },
  icloud: { Icon: Cloud, cls: 'bg-sky-50 dark:bg-sky-500/15 text-sky-700 dark:text-sky-300 border-sky-200 dark:border-sky-500/30' },
  m365: { Icon: Building2, cls: 'bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300 border-indigo-200 dark:border-indigo-500/30' },
};

const asProvider = (val: string): ProviderId =>
  val === 'macos' || val === 'google' || val === 'icloud' || val === 'm365' ? val : 'macos';

export const SyncSourcesView: React.FC<SyncSourcesViewProps> = ({
  accounts, contacts, onOpenAddSource, onRefreshAll, onNotify,
}) => {
  const [busyId, setBusyId] = useState<string | null>(null);
  const [syncingAll, setSyncingAll] = useState(false);
  const [logRefreshKey, setLogRefreshKey] = useState(0);
  const onMac = useMemo(() => isMacOSPlatform(), []);
  const macAccount = accounts.find((a) => a.type === 'macos');

  const countForProvider = (provider: ProviderId) => {
    const linked = contacts.filter((c) => Boolean(c.links?.[provider])).length;
    if (linked > 0) return linked;
    const acc = accounts.find((a) => a.type === provider);
    return (acc?.stats?.pulled ?? 0) + (acc?.stats?.pushed ?? 0);
  };

  const updateAccount = async (acc: AccountConfig, patch: Partial<AccountConfig>, label: string) => {
    setBusyId(acc.id);
    try {
      await connectAccount(asProvider(acc.type), { ...acc, ...patch });
      await onRefreshAll();
      onNotify(label);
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
    } finally { setBusyId(null); setLogRefreshKey((k) => k + 1); }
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
    } finally { setBusyId(null); setLogRefreshKey((k) => k + 1); }
  };

  const handleSyncSingle = async (acc: AccountConfig) => {
    setBusyId(acc.id);
    try {
      await triggerSync();
      await onRefreshAll();
      onNotify(`Synced ${PROVIDERS[asProvider(acc.type)].shortLabel}`);
    } finally { setBusyId(null); setLogRefreshKey((k) => k + 1); }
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
    } finally { setSyncingAll(false); setLogRefreshKey((k) => k + 1); }
  };

  const sortedAccounts = [...accounts].sort((a, b) => (a.type === 'macos' ? -1 : b.type === 'macos' ? 1 : 0));

  return (
    <div className="h-full overflow-y-auto bg-slate-50/70 dark:bg-[#0B0F1A] p-6 custom-scrollbar">
      <div className="max-w-5xl mx-auto space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-xl font-bold text-slate-900 dark:text-slate-100">Sync Sources</h1>
            <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
              Connect macOS Native Contacts in 1 click or sign in via browser OAuth for Google &amp; Microsoft 365.
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button type="button" onClick={handleSyncAll} disabled={syncingAll || accounts.length === 0}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-semibold border border-slate-200 dark:border-slate-700/80 bg-white dark:bg-[#111827] text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800/70 disabled:opacity-50 shadow-sm">
              <RefreshCw className={`w-3.5 h-3.5 ${syncingAll ? 'animate-spin' : ''}`} /> Sync All
            </button>
            <button type="button" onClick={() => onOpenAddSource()}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 shadow-sm">
              <Plus className="w-3.5 h-3.5" /> Add Source
            </button>
          </div>
        </div>

        {/* Recommended 1-Click macOS Native Contacts Banner */}
        <div className="rounded-2xl border-2 border-blue-200 dark:border-blue-500/40 bg-gradient-to-r from-blue-50 via-white to-indigo-50/60 dark:from-blue-950/40 dark:via-[#111827] dark:to-indigo-950/30 p-5 shadow-sm">
          <div className="flex flex-wrap items-center justify-between gap-4">
            <div className="flex items-start gap-3.5 min-w-0">
              <div className="w-11 h-11 rounded-xl bg-blue-600 text-white flex items-center justify-center shrink-0 shadow-sm">
                <Laptop className="w-5 h-5" />
              </div>
              <div className="min-w-0">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="text-sm font-bold text-slate-900 dark:text-slate-100">
                    Connect macOS Contacts (iCloud / Exchange / Google)
                  </span>
                  <span className="inline-flex items-center gap-1 text-[10px] font-bold uppercase tracking-wider px-2 py-0.5 rounded-full bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-300">
                    <Sparkles className="w-3 h-3" /> {onMac ? 'Recommended on macOS' : 'macOS Zero-Credential'}
                  </span>
                </div>
                <p className="text-xs text-slate-600 dark:text-slate-400 mt-1">
                  Zero passwords, zero CardDAV URLs. Automatically syncs iCloud, Google, Exchange, On My Mac, and CNGroup lists already configured on your Mac.
                </p>
              </div>
            </div>
            {macAccount?.enabled ? (
              <span className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-semibold bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-500/30">
                <CheckCircle2 className="w-4 h-4" /> Connected
              </span>
            ) : (
              <button type="button" onClick={handleQuickConnectMacOS} disabled={busyId === 'macos-quick'}
                className="inline-flex items-center gap-2 px-4 py-2.5 rounded-xl text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50 shadow-sm shrink-0">
                {busyId === 'macos-quick' ? <Loader2 className="w-4 h-4 animate-spin" /> : <Laptop className="w-4 h-4" />}
                Connect macOS Contacts (1-Click)
              </button>
            )}
          </div>
        </div>

        {/* Browser OAuth 2.0 Quick Bar for Google & Microsoft 365 + iCloud */}
        <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
          {(['google', 'm365'] as const).map((pid) => {
            const { Icon, cls } = PROVIDER_ICON[pid];
            const linked = accounts.some((a) => a.type === pid && a.enabled);
            const btnLabel = pid === 'google' ? 'Sign in with Google' : 'Sign in with Microsoft';
            return (
              <div key={pid} className="bg-white dark:bg-[#111827] rounded-2xl border border-slate-200 dark:border-slate-700/80 p-4 flex flex-col justify-between gap-3">
                <div className="flex items-center gap-3 min-w-0">
                  <div className={`w-10 h-10 rounded-xl border flex items-center justify-center shrink-0 ${cls}`}>
                    <Icon className="w-4 h-4" />
                  </div>
                  <div className="min-w-0">
                    <div className="text-xs font-bold text-slate-900 dark:text-slate-100 truncate">{PROVIDERS[pid].title}</div>
                    <div className="text-[11px] text-slate-500 dark:text-slate-400 truncate">
                      {linked ? 'Connected · Browser OAuth 2.0' : 'Loopback browser OAuth 2.0'}
                    </div>
                  </div>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <button type="button" onClick={() => handleBrowserOAuth(pid)} disabled={busyId === `oauth-${pid}`}
                    className="inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 flex-1 disabled:opacity-50 shadow-sm">
                    {busyId === `oauth-${pid}` ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <ExternalLink className="w-3.5 h-3.5" />}
                    {btnLabel}
                  </button>
                  <button type="button" onClick={() => onOpenAddSource(pid)}
                    className="px-2.5 py-1.5 rounded-lg text-[11px] font-semibold border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800 shrink-0">
                    OAuth Config
                  </button>
                </div>
              </div>
            );
          })}
          <div className="bg-white dark:bg-[#111827] rounded-2xl border border-slate-200 dark:border-slate-700/80 p-4 flex flex-col justify-between gap-3">
            <div className="flex items-center gap-3 min-w-0">
              <div className={`w-10 h-10 rounded-xl border flex items-center justify-center shrink-0 ${PROVIDER_ICON.icloud.cls}`}>
                <Cloud className="w-4 h-4" />
              </div>
              <div className="min-w-0">
                <div className="text-xs font-bold text-slate-900 dark:text-slate-100 truncate">Apple iCloud</div>
                <div className="text-[11px] text-slate-500 dark:text-slate-400 truncate">
                  Apple ID + App-Specific Password
                </div>
              </div>
            </div>
            <div className="flex items-center justify-between gap-2">
              <button type="button" onClick={() => onOpenAddSource('icloud')}
                className="inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 flex-1">
                Connect iCloud
              </button>
              <a href="https://account.apple.com" target="_blank" rel="noreferrer"
                className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-[11px] font-semibold text-blue-600 dark:text-blue-400 hover:bg-blue-50 dark:hover:bg-blue-500/10 shrink-0">
                apple.com <ExternalLink className="w-3 h-3" />
              </a>
            </div>
          </div>
        </div>

        {sortedAccounts.length > 0 && (
          <div className="space-y-3">
            {sortedAccounts.map((acc) => {
              const p = asProvider(acc.type);
              const { Icon, cls } = PROVIDER_ICON[p];
              const busy = busyId === acc.id;
              const isPaused = !acc.enabled;
              const hasErr = Boolean(acc.last_error);
              return (
                <div key={acc.id} className="bg-white dark:bg-[#111827] rounded-2xl border border-slate-200 dark:border-slate-700/80 p-5 shadow-sm space-y-4">
                  <div className="flex flex-wrap items-start justify-between gap-4">
                    <div className="flex items-start gap-3.5 min-w-0">
                      <div className={`w-11 h-11 rounded-xl border flex items-center justify-center shrink-0 ${cls}`}>
                        <Icon className="w-5 h-5" />
                      </div>
                      <div className="min-w-0">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="text-sm font-bold text-slate-900 dark:text-slate-100">{PROVIDERS[p].title}</span>
                          {hasErr ? (
                            <span className="inline-flex items-center gap-1 text-[10px] font-semibold px-2 py-0.5 rounded-full bg-rose-50 dark:bg-rose-500/15 text-rose-700 dark:text-rose-300 border border-rose-200 dark:border-rose-500/30"><AlertCircle className="w-3 h-3" /> Error</span>
                          ) : isPaused ? (
                            <span className="inline-flex items-center gap-1 text-[10px] font-semibold px-2 py-0.5 rounded-full bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300 border border-amber-200 dark:border-amber-500/30"><Pause className="w-3 h-3" /> Paused</span>
                          ) : (
                            <span className="inline-flex items-center gap-1 text-[10px] font-semibold px-2 py-0.5 rounded-full bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-500/30"><CheckCircle2 className="w-3 h-3" /> Connected</span>
                          )}
                        </div>
                        <div className="text-xs text-slate-500 dark:text-slate-400 mt-1 flex flex-wrap items-center gap-x-3 gap-y-1">
                          <span>{countForProvider(p)} contacts</span><span>·</span>
                          <span>Pulled {acc.stats?.pulled ?? 0} · Pushed {acc.stats?.pushed ?? 0}</span>
                        </div>
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <select value={acc.sync_direction} disabled={busy}
                        onChange={(e) => updateAccount(acc, { sync_direction: e.target.value as SyncDirection }, `Sync mode updated for ${PROVIDERS[p].shortLabel}`)}
                        className="text-xs font-medium bg-slate-50 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-700/80 rounded-lg px-2.5 py-1.5 text-slate-700 dark:text-slate-300">
                        <option value="two_way">Two-Way Sync</option>
                        <option value="pull_only">One-Way Pull</option>
                        <option value="push_only">One-Way Push</option>
                      </select>
                      <button type="button" onClick={() => handleSyncSingle(acc)} disabled={busy || isPaused}
                        className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 dark:border-slate-700/80 text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800/70 disabled:opacity-50">
                        {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />} Sync Now
                      </button>
                      <button type="button" onClick={() => updateAccount(acc, { enabled: !acc.enabled }, acc.enabled ? 'Source paused' : 'Source resumed')} disabled={busy}
                        className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 dark:border-slate-700/80 text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800/70">
                        {isPaused ? <Play className="w-3.5 h-3.5" /> : <Pause className="w-3.5 h-3.5" />} {isPaused ? 'Resume' : 'Pause'}
                      </button>
                      <button type="button" onClick={() => handleDisconnect(acc)} disabled={busy}
                        className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-semibold text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-500/10" title="Disconnect source">
                        <Unplug className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </div>
                  {acc.last_error && (
                    <div className="text-xs text-rose-700 dark:text-rose-300 bg-rose-50 dark:bg-rose-500/15 border border-rose-200 dark:border-rose-500/30 rounded-xl px-3 py-2 flex items-start gap-2">
                      <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" /> <span>{acc.last_error}</span>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}

        <SyncActivityLogPanel refreshKey={logRefreshKey} onNotify={onNotify} />
      </div>
    </div>
  );
};
