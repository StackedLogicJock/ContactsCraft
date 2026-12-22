import React, { useEffect, useState } from 'react';
import {
  AlertCircle, CheckCircle2, ChevronDown, ChevronRight, ExternalLink, Info,
  Loader2, PlugZap, RefreshCw, Sparkles, X,
} from 'lucide-react';
import { connectAccount, oauthConnectAccount, testAccount } from '../api';
import { AccountConfig, AccountTestResult, BackupEntry, ProviderId, SyncDirection } from '../types';
import {
  BackupsSection, isMacOSPlatform, PROVIDERS, ProviderWalkthrough,
  SYNC_MODES, SyncModeSelector, SyncStatsBar,
} from './AccountSetupHelpers';
import { BridgedContainerPills, getProviderExclusivityMessage, ProviderIcon } from './ProviderIcon';

interface AccountsModalProps {
  open: boolean;
  initialProvider?: ProviderId;
  accounts: AccountConfig[];
  backups: BackupEntry[];
  backupsLoading: boolean;
  restoringFile: string | null;
  onClose: () => void;
  onSaved: () => void;
  onRefreshBackups: () => void;
  onRestoreBackup: (filename: string) => void;
}

export const AccountsModal: React.FC<AccountsModalProps> = ({
  open, initialProvider, accounts, backups, backupsLoading, restoringFile,
  onClose, onSaved, onRefreshBackups, onRestoreBackup,
}) => {
  const onMac = isMacOSPlatform();
  const [activeProvider, setActiveProvider] = useState<ProviderId>(initialProvider ?? (onMac ? 'macos' : 'google'));
  const [enabled, setEnabled] = useState(true);
  const [syncDirection, setSyncDirection] = useState<SyncDirection>('two_way');
  const [credentials, setCredentials] = useState<Record<string, string>>({});
  const [showOAuthConfig, setShowOAuthConfig] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [oauthLoading, setOauthLoading] = useState(false);
  const [testResult, setTestResult] = useState<AccountTestResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  const existing = accounts.find((a) => a.type === activeProvider);
  const meta = PROVIDERS[activeProvider];
  const isOAuthProvider = activeProvider === 'google' || activeProvider === 'm365';
  const isICloud = activeProvider === 'icloud';
  const exclusivityMessage = getProviderExclusivityMessage(activeProvider, accounts);
  const isBlockedForEnable = Boolean(exclusivityMessage);

  useEffect(() => {
    if (open && initialProvider) setActiveProvider(initialProvider);
  }, [open, initialProvider]);

  useEffect(() => {
    if (!open) return;
    const next: Record<string, string> = {};
    PROVIDERS[activeProvider].fields.forEach((f) => {
      const savedVal = existing?.credentials?.[f.key];
      next[f.key] = typeof savedVal === 'string' && savedVal ? savedVal : (f.defaultValue ?? '');
    });
    const blocked = Boolean(getProviderExclusivityMessage(activeProvider, accounts));
    setEnabled(blocked ? false : (existing ? existing.enabled : true));
    setSyncDirection(existing?.sync_direction ?? 'two_way');
    setCredentials(next);
    setShowOAuthConfig(false);
    setTestResult(null);
    setError(null);
  }, [activeProvider, open, existing?.id, accounts]);

  if (!open) return null;

  const handleTest = async () => {
    setTesting(true); setError(null); setTestResult(null);
    try { setTestResult(await testAccount(activeProvider, credentials)); }
    catch (err) { setError(err instanceof Error ? err.message : 'Connection test failed'); }
    finally { setTesting(false); }
  };

  const handleBrowserOAuth = async () => {
    if (activeProvider !== 'google' && activeProvider !== 'm365') return;
    if (exclusivityMessage) { setError(exclusivityMessage); return; }
    setOauthLoading(true); setError(null); setTestResult(null);
    try {
      const connected = await oauthConnectAccount(activeProvider, {
        client_id: credentials.client_id || undefined,
        client_secret: credentials.client_secret || undefined,
        tenant_id: credentials.tenant_id || undefined,
        sync_direction: syncDirection,
      });
      setTestResult({
        ok: true,
        provider: activeProvider,
        detail: `Connected ${connected.name || meta.title} via browser OAuth 2.0.`,
      });
      onSaved();
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Browser OAuth sign-in failed';
      setError(msg);
      if (/client_id|client id|credentials\.json/i.test(msg)) setShowOAuthConfig(true);
    } finally { setOauthLoading(false); }
  };

  const handleSave = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    if (enabled && exclusivityMessage) { setError(exclusivityMessage); return; }
    setSaving(true); setError(null);
    try {
      const credsToSave = activeProvider === 'macos'
        ? {}
        : isICloud
          ? { apple_id: credentials.apple_id ?? '', app_password: credentials.app_password ?? '' }
          : credentials;
      await connectAccount(activeProvider, {
        name: meta.title, enabled, sync_direction: syncDirection, credentials: credsToSave,
      });
      onSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to save account');
    } finally { setSaving(false); }
  };

  const macExisting = accounts.find((a) => a.type === 'macos');
  const oauthButtonLabel = activeProvider === 'google' ? 'Sign in with Google' : 'Sign in with Microsoft';

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/45 dark:bg-slate-950/70 backdrop-blur-sm flex items-center justify-center p-4">
      <div className="bg-white dark:bg-[#111827] rounded-2xl shadow-2xl border border-slate-200 dark:border-slate-700/80 w-full max-w-2xl max-h-[90vh] flex flex-col overflow-hidden">
        <div className="px-6 py-4 border-b border-slate-200 dark:border-slate-700/80 flex items-center justify-between">
          <div>
            <h2 className="text-base font-bold text-slate-900 dark:text-slate-100">Connected Accounts &amp; Sync Hub</h2>
            <p className="text-xs text-slate-500 dark:text-slate-400">Browser OAuth 2.0 for Google &amp; Microsoft 365, streamlined iCloud CardDAV, or macOS Native Contacts.</p>
          </div>
          <button onClick={onClose} className="p-1.5 rounded-lg text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800">
            <X className="w-5 h-5" />
          </button>
        </div>

        <div className="p-6 overflow-y-auto space-y-5 custom-scrollbar">
          <button type="button" onClick={() => setActiveProvider('macos')}
            className={`w-full text-left p-3.5 rounded-xl border-2 transition flex items-start justify-between gap-3 ${
              activeProvider === 'macos'
                ? 'border-blue-600 bg-blue-50/70 dark:bg-blue-500/15'
                : 'border-blue-200/80 dark:border-blue-500/30 bg-blue-50/30 dark:bg-blue-950/20 hover:border-blue-400'
            }`}>
            <div className="flex items-start gap-3 min-w-0">
              <div className="w-9 h-9 rounded-lg bg-white dark:bg-slate-900 border border-blue-200/80 dark:border-blue-500/30 flex items-center justify-center shrink-0 shadow-sm">
                <ProviderIcon provider="macos" className="w-5 h-5" />
              </div>
              <div className="min-w-0">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="text-xs font-bold text-slate-900 dark:text-slate-100">macOS Contacts (iCloud / Exchange / Google)</span>
                  {macExisting?.enabled ? (
                    <span className="inline-flex items-center gap-1 text-[10px] font-semibold px-1.5 py-0.5 rounded-full bg-emerald-100 dark:bg-emerald-500/20 text-emerald-700 dark:text-emerald-300">
                      Connected · Pulling
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1 text-[10px] font-bold px-1.5 py-0.5 rounded-full bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-300">
                      <Sparkles className="w-2.5 h-2.5" /> {onMac ? 'Recommended' : 'macOS'}
                    </span>
                  )}
                </div>
                <p className="text-[11px] text-slate-600 dark:text-slate-400 truncate">Zero credentials · Syncs iCloud, Google, Exchange, On My Mac &amp; groups</p>
                <BridgedContainerPills containers={macExisting?.bridged_containers} />
              </div>
            </div>
            <span className={`w-2.5 h-2.5 rounded-full shrink-0 mt-1 ${macExisting?.enabled ? 'bg-emerald-500' : 'bg-slate-300 dark:bg-slate-600'}`} />
          </button>

          <div className="grid grid-cols-3 gap-2">
            {(['google', 'm365', 'icloud'] as ProviderId[]).map((pid) => {
              const acc = accounts.find((a) => a.type === pid);
              const modeShort = SYNC_MODES.find((m) => m.value === (acc?.sync_direction ?? 'two_way'))?.short;
              const blockedMsg = getProviderExclusivityMessage(pid, accounts);
              return (
                <button key={pid} type="button" onClick={() => setActiveProvider(pid)}
                  className={`text-left p-3 rounded-xl border transition ${
                    activeProvider === pid
                      ? 'border-blue-600 bg-blue-50/60 dark:bg-blue-500/15'
                      : !acc?.enabled
                        ? 'border-slate-200/80 dark:border-slate-800 bg-slate-100/80 dark:bg-slate-900/45 opacity-75 hover:opacity-100'
                        : 'border-emerald-200 dark:border-emerald-500/35 bg-white dark:bg-[#111827] hover:border-emerald-400'
                  }`}>
                  <div className="flex items-center justify-between gap-1.5">
                    <div className="flex items-center gap-1.5 min-w-0">
                      <ProviderIcon provider={pid} className={`w-4 h-4 shrink-0 ${acc?.enabled ? '' : 'grayscale opacity-55'}`} />
                      <span className={`text-xs font-bold truncate ${acc?.enabled ? 'text-slate-900 dark:text-slate-100' : 'text-slate-600 dark:text-slate-400'}`}>{PROVIDERS[pid].shortLabel}</span>
                    </div>
                    <span className={`w-2 h-2 rounded-full shrink-0 ${acc?.enabled ? 'bg-emerald-500' : 'bg-slate-300 dark:bg-slate-600'}`} />
                  </div>
                  <div className="text-[11px] text-slate-600 dark:text-slate-400 mt-1 truncate">
                    {blockedMsg ? 'Via macOS · Disconnected' : acc?.enabled ? `Pulling · ${modeShort}` : 'Disconnected'}
                  </div>
                </button>
              );
            })}
          </div>

          <form onSubmit={handleSave} className="space-y-4 bg-slate-50/80 dark:bg-slate-900/50 border border-slate-200 dark:border-slate-700/80 rounded-xl p-4">
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2.5 min-w-0">
                <div className="w-8 h-8 rounded-lg bg-white dark:bg-[#111827] border border-slate-200 dark:border-slate-700 flex items-center justify-center shrink-0">
                  <ProviderIcon provider={activeProvider} className="w-4 h-4" />
                </div>
                <div className="min-w-0">
                  <h3 className="text-sm font-bold text-slate-900 dark:text-slate-100">{meta.title}</h3>
                  <p className="text-xs text-slate-500 dark:text-slate-400">{meta.subtitle}</p>
                </div>
              </div>
              <label className={`inline-flex items-center gap-2 text-xs font-medium shrink-0 ${isBlockedForEnable ? 'text-slate-400 dark:text-slate-500 cursor-not-allowed' : 'text-slate-700 dark:text-slate-300 cursor-pointer'}`}>
                <input type="checkbox" checked={enabled} disabled={isBlockedForEnable} onChange={(e) => setEnabled(e.target.checked)} className="rounded border-slate-300 text-blue-600 disabled:opacity-50" />
                Enabled
              </label>
            </div>

            {exclusivityMessage && (
              <div className="rounded-xl bg-amber-50/90 dark:bg-amber-500/15 border border-amber-200 dark:border-amber-500/30 p-3 flex items-start gap-2.5 text-xs text-amber-900 dark:text-amber-200">
                <Info className="w-4 h-4 shrink-0 mt-0.5 text-amber-600 dark:text-amber-400" />
                <span>{exclusivityMessage}</span>
              </div>
            )}

            {activeProvider === 'macos' && (
              <div className="rounded-xl bg-white dark:bg-[#111827] border border-blue-200/70 dark:border-blue-500/30 p-3.5 space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <p className="text-xs text-slate-600 dark:text-slate-400 flex-1">
                    Reads and writes contacts, <code className="font-mono text-[11px]">CNGroup</code> lists, and container names directly via macOS Contacts.
                  </p>
                  <button type="button" onClick={() => handleSave()} disabled={saving || isBlockedForEnable}
                    className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50">
                    {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <ProviderIcon provider="macos" className="w-3.5 h-3.5" />}
                    Connect macOS Contacts
                  </button>
                </div>
                <BridgedContainerPills containers={macExisting?.bridged_containers} />
              </div>
            )}

            {isOAuthProvider && (
              <div className="rounded-xl bg-white dark:bg-[#111827] border border-slate-200 dark:border-slate-700/80 p-4 flex flex-wrap items-center justify-between gap-3">
                <div className="text-xs text-slate-600 dark:text-slate-400 flex-1">
                  {activeProvider === 'google'
                    ? 'Opens Google sign-in in your default browser on http://127.0.0.1 and saves token.json automatically.'
                    : 'Opens Microsoft interactive browser sign-in (Contacts.ReadWrite) and persists the MSAL token cache automatically.'}
                </div>
                <button type="button" onClick={handleBrowserOAuth} disabled={oauthLoading || isBlockedForEnable}
                  className="inline-flex items-center gap-2 px-4 py-2.5 rounded-lg text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50 shadow-sm shrink-0">
                  {oauthLoading ? <Loader2 className="w-4 h-4 animate-spin" /> : <ExternalLink className="w-4 h-4" />}
                  {oauthLoading ? 'Waiting for browser…' : oauthButtonLabel}
                </button>
              </div>
            )}

            {isICloud && (
              <div className={`rounded-xl bg-white dark:bg-[#111827] border border-slate-200 dark:border-slate-700/80 p-4 space-y-3 ${isBlockedForEnable ? 'opacity-60' : ''}`}>
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="text-slate-600 dark:text-slate-400">
                    CardDAV server is discovered automatically (<code className="font-mono text-[11px]">contacts.icloud.com</code>).
                  </span>
                  <a href="https://account.apple.com" target="_blank" rel="noreferrer"
                    className="inline-flex items-center gap-1 font-semibold text-blue-600 dark:text-blue-400 hover:underline">
                    Create App-Specific Password at account.apple.com <ExternalLink className="w-3.5 h-3.5" />
                  </a>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  {meta.fields.map((field) => (
                    <label key={field.key} className="block">
                      <span className="block text-xs font-medium text-slate-700 dark:text-slate-300 mb-1">{field.label}</span>
                      <input type={field.secret ? 'password' : 'text'} disabled={isBlockedForEnable} value={credentials[field.key] ?? ''} placeholder={field.placeholder}
                        onChange={(e) => setCredentials((prev) => ({ ...prev, [field.key]: e.target.value }))}
                        className="w-full px-3 py-2 text-sm bg-white dark:bg-[#0B0F1A] border border-slate-200 dark:border-slate-700 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/30 disabled:cursor-not-allowed" />
                    </label>
                  ))}
                </div>
              </div>
            )}

            <ProviderWalkthrough provider={activeProvider} />
            <SyncModeSelector value={syncDirection} onChange={setSyncDirection} />
            {existing && <SyncStatsBar stats={existing.stats} />}

            {isOAuthProvider && meta.fields.length > 0 && (
              <div className="border border-slate-200 dark:border-slate-700/80 rounded-lg bg-white dark:bg-[#111827] overflow-hidden">
                <button type="button" onClick={() => setShowOAuthConfig((v) => !v)}
                  className="w-full px-3 py-2 flex items-center justify-between text-xs font-semibold text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800/60">
                  <span>OAuth App Config</span>
                  {showOAuthConfig ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
                </button>
                {showOAuthConfig && (
                  <div className="p-3 pt-2 space-y-2.5 border-t border-slate-100 dark:border-slate-800">
                    {meta.fields.map((field) => (
                      <label key={field.key} className="block">
                        <span className="block text-xs font-medium text-slate-700 dark:text-slate-300 mb-1">{field.label}</span>
                        <input type={field.secret ? 'password' : 'text'} value={credentials[field.key] ?? ''} placeholder={field.placeholder}
                          onChange={(e) => setCredentials((prev) => ({ ...prev, [field.key]: e.target.value }))}
                          className="w-full px-3 py-2 text-sm bg-white dark:bg-[#0B0F1A] border border-slate-200 dark:border-slate-700 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/30" />
                      </label>
                    ))}
                  </div>
                )}
              </div>
            )}

            {testResult && (
              <div className={`text-xs px-3 py-2 rounded-lg border flex items-start gap-2 ${testResult.ok ? 'bg-emerald-50 dark:bg-emerald-500/15 border-emerald-200 dark:border-emerald-500/30 text-emerald-800 dark:text-emerald-300' : 'bg-rose-50 dark:bg-rose-500/15 border-rose-200 dark:border-rose-500/30 text-rose-800 dark:text-rose-300'}`}>
                {testResult.ok ? <CheckCircle2 className="w-4 h-4 shrink-0 mt-0.5" /> : <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />}
                <span>{testResult.detail}</span>
              </div>
            )}
            {error && (
              <div className="text-xs text-rose-700 dark:text-rose-300 bg-rose-50 dark:bg-rose-500/15 border border-rose-200 dark:border-rose-500/30 px-3 py-2 rounded-lg flex items-center gap-2">
                <AlertCircle className="w-4 h-4 shrink-0" /> {error}
              </div>
            )}

            <div className="flex items-center justify-between gap-2 pt-1">
              <button type="button" onClick={handleTest} disabled={testing}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg text-xs font-semibold border border-slate-300 dark:border-slate-700 bg-white dark:bg-[#111827] text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800 disabled:opacity-50">
                {testing ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <PlugZap className="w-3.5 h-3.5" />} Test Connection
              </button>
              <button type="submit" disabled={saving || (enabled && isBlockedForEnable)}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50 shadow-sm">
                {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />} Save Settings
              </button>
            </div>
          </form>

          <BackupsSection backups={backups} loading={backupsLoading} restoringFile={restoringFile} onRefresh={onRefreshBackups} onRestore={onRestoreBackup} />
        </div>
      </div>
    </div>
  );
};
