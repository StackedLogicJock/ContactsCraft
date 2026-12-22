import React, { useEffect, useState } from 'react';
import {
  AlertCircle, ArrowLeft, Building2, CheckCircle2, ChevronDown, ChevronRight,
  Cloud, ExternalLink, Globe, Laptop, Loader2, PlugZap, ShieldCheck, Sparkles, X,
} from 'lucide-react';
import { connectAccount, oauthConnectAccount, testAccount } from '../api';
import { AccountConfig, ProviderId, SyncDirection } from '../types';
import { isMacOSPlatform, PROVIDERS } from './AccountSetupHelpers';

interface AddSourceModalProps {
  open: boolean;
  existingAccounts: AccountConfig[];
  initialProvider?: ProviderId | null;
  onClose: () => void;
  onConnected: () => void;
}

const PROVIDER_CARDS: {
  id: ProviderId; name: string; subtitle: string; badge: string;
  Icon: React.FC<{ className?: string }>; accent: string; featured?: boolean;
}[] = [
  { id: 'macos', name: 'Connect macOS Contacts (iCloud / Exchange / Google)', subtitle: 'Zero-credential native sync for iCloud, Google, Exchange, On My Mac & CNGroup lists.', badge: 'Recommended · 1-Click', Icon: Laptop, accent: 'bg-blue-600 text-white border-blue-600', featured: true },
  { id: 'google', name: 'Google Contacts', subtitle: 'Sign in with Google via standard OAuth 2.0 loopback (http://127.0.0.1).', badge: 'Browser OAuth', Icon: Globe, accent: 'bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-500/30' },
  { id: 'm365', name: 'Microsoft 365 / Exchange', subtitle: 'Sign in with Microsoft via MSAL interactive browser OAuth 2.0.', badge: 'Browser OAuth', Icon: Building2, accent: 'bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300 border-indigo-200 dark:border-indigo-500/30' },
  { id: 'icloud', name: 'Apple iCloud CardDAV', subtitle: 'Streamlined Apple ID + App-Specific Password with automatic CardDAV discovery.', badge: 'Auto CardDAV', Icon: Cloud, accent: 'bg-sky-50 dark:bg-sky-500/15 text-sky-700 dark:text-sky-300 border-sky-200 dark:border-sky-500/30' },
];

const SYNC_MODES: { value: SyncDirection; label: string; hint: string }[] = [
  { value: 'two_way', label: 'Two-Way', hint: 'Mirror edits in both directions' },
  { value: 'pull_only', label: 'One-Way Pull', hint: 'Read into ContactsCraft only' },
  { value: 'push_only', label: 'One-Way Push', hint: 'Push hub edits out only' },
];

export const AddSourceModal: React.FC<AddSourceModalProps> = ({
  open, existingAccounts, initialProvider = null, onClose, onConnected,
}) => {
  const onMac = isMacOSPlatform();
  const [step, setStep] = useState<1 | 2>(1);
  const [provider, setProvider] = useState<ProviderId>(onMac ? 'macos' : 'google');
  const [syncDirection, setSyncDirection] = useState<SyncDirection>('two_way');
  const [syncLabels, setSyncLabels] = useState(true);
  const [includeOther, setIncludeOther] = useState(false);
  const [creds, setCreds] = useState<Record<string, string>>({});
  const [showOAuthConfig, setShowOAuthConfig] = useState(false);
  const [testing, setTesting] = useState(false);
  const [oauthLoading, setOauthLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [status, setStatus] = useState<{ ok: boolean; message: string } | null>(null);

  const loadProviderDraft = (pid: ProviderId) => {
    const existing = existingAccounts.find((a) => a.type === pid);
    const next: Record<string, string> = {};
    PROVIDERS[pid].fields.forEach((f) => {
      const val = existing?.credentials?.[f.key];
      next[f.key] = typeof val === 'string' && val ? val : (f.defaultValue ?? '');
    });
    setProvider(pid);
    setSyncDirection(existing?.sync_direction ?? 'two_way');
    setSyncLabels(existing?.sync_labels ?? true);
    setIncludeOther(existing?.include_other_contacts ?? false);
    setCreds(next);
    setShowOAuthConfig(false);
    setStatus(null);
  };

  useEffect(() => {
    if (!open) return;
    if (initialProvider) { loadProviderDraft(initialProvider); setStep(2); }
    else { setStep(1); setStatus(null); }
  }, [open, initialProvider]);

  if (!open) return null;
  const meta = PROVIDERS[provider];
  const isOAuth = provider === 'google' || provider === 'm365';
  const isICloud = provider === 'icloud';
  const oauthButtonLabel = provider === 'google' ? 'Sign in with Google' : 'Sign in with Microsoft';

  const handleChooseProvider = async (pid: ProviderId) => {
    if (pid === 'macos') {
      setSaving(true); setStatus(null);
      try {
        await connectAccount('macos', { name: 'macOS Contacts', enabled: true, sync_direction: 'two_way', credentials: {} });
        onConnected(); onClose();
        return;
      } catch (err) {
        loadProviderDraft('macos'); setStep(2);
        setStatus({ ok: false, message: err instanceof Error ? err.message : 'Unable to connect macOS Contacts.' });
      } finally { setSaving(false); }
      return;
    }
    loadProviderDraft(pid); setStep(2);
  };

  const handleBrowserOAuth = async () => {
    if (provider !== 'google' && provider !== 'm365') return;
    setOauthLoading(true); setStatus(null);
    try {
      await oauthConnectAccount(provider, {
        client_id: creds.client_id || undefined,
        client_secret: creds.client_secret || undefined,
        tenant_id: creds.tenant_id || undefined,
        sync_direction: syncDirection,
        ...(provider === 'google' ? { sync_labels: syncLabels, include_other_contacts: includeOther } : {}),
      });
      onConnected();
      onClose();
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Browser sign-in failed.';
      setStatus({ ok: false, message: msg });
      if (/client_id|client id|credentials\.json/i.test(msg)) setShowOAuthConfig(true);
    } finally { setOauthLoading(false); }
  };

  const handleTest = async () => {
    setTesting(true); setStatus(null);
    try {
      const res = await testAccount(provider, creds);
      setStatus({ ok: res.ok, message: res.detail });
    } catch (err) {
      setStatus({ ok: false, message: err instanceof Error ? err.message : 'Connection test failed.' });
    } finally { setTesting(false); }
  };

  const handleConnect = async (e: React.FormEvent) => {
    e.preventDefault(); setSaving(true); setStatus(null);
    try {
      const extra = provider === 'google' ? { sync_labels: syncLabels, include_other_contacts: includeOther } : {};
      const credentials = provider === 'macos'
        ? {}
        : isICloud
          ? { apple_id: creds.apple_id ?? '', app_password: creds.app_password ?? '' }
          : creds;
      await connectAccount(provider, {
        name: meta.title, enabled: true, sync_direction: syncDirection, credentials, ...extra,
      });
      onConnected(); onClose();
    } catch (err) {
      setStatus({ ok: false, message: err instanceof Error ? err.message : 'Failed to connect source.' });
    } finally { setSaving(false); }
  };

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/50 dark:bg-slate-950/70 backdrop-blur-sm flex items-center justify-center p-4">
      <div className="bg-white dark:bg-[#111827] rounded-2xl shadow-2xl border border-slate-200 dark:border-slate-700/80 w-full max-w-2xl max-h-[90vh] flex flex-col overflow-hidden">
        <div className="px-6 py-4 border-b border-slate-200 dark:border-slate-700/80 flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            {step === 2 && (
              <button type="button" onClick={() => setStep(1)} className="p-1.5 rounded-lg text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800" title="Back to providers">
                <ArrowLeft className="w-4 h-4" />
              </button>
            )}
            <div>
              <h2 className="text-base font-bold text-slate-900 dark:text-slate-100">{step === 1 ? 'Connect a Sync Source' : `Connect ${meta.title}`}</h2>
              <p className="text-xs text-slate-500 dark:text-slate-400">
                {step === 1 ? 'Choose macOS 1-click sync or a cloud provider' : isICloud ? 'Apple ID + App-Specific Password with automatic CardDAV discovery' : 'Browser OAuth 2.0 loopback sign-in or expand OAuth App Config'}
              </p>
            </div>
          </div>
          <button type="button" onClick={onClose} className="p-1.5 rounded-lg text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800">
            <X className="w-5 h-5" />
          </button>
        </div>

        {step === 1 ? (
          <div className="p-6 space-y-3 overflow-y-auto">
            {PROVIDER_CARDS.map(({ id, name, subtitle, badge, Icon, accent, featured }) => {
              const linked = existingAccounts.some((a) => a.type === id && a.enabled);
              return (
                <button key={id} type="button" disabled={saving} onClick={() => handleChooseProvider(id)}
                  className={`w-full text-left p-4 rounded-2xl border transition flex items-start gap-4 group ${
                    featured
                      ? 'border-2 border-blue-300 dark:border-blue-500/50 bg-blue-50/40 dark:bg-blue-950/25 hover:border-blue-500'
                      : 'border-slate-200 dark:border-slate-700/80 hover:border-blue-400 hover:bg-blue-50/30 dark:hover:bg-blue-500/10'
                  }`}>
                  <div className={`w-11 h-11 rounded-xl border flex items-center justify-center shrink-0 ${accent}`}><Icon className="w-5 h-5" /></div>
                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-sm font-bold text-slate-900 dark:text-slate-100 group-hover:text-blue-700">{name}</span>
                      <span className={`inline-flex items-center gap-1 text-[10px] font-semibold px-2 py-0.5 rounded-full ${featured ? 'bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-300' : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-400'}`}>
                        {featured && <Sparkles className="w-2.5 h-2.5" />} {badge}
                      </span>
                      {linked && <span className="text-[10px] font-semibold px-2 py-0.5 rounded-full bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-500/30">Connected</span>}
                    </div>
                    <p className="text-xs text-slate-500 dark:text-slate-400 mt-1 leading-relaxed">{subtitle}</p>
                  </div>
                </button>
              );
            })}
            <p className="text-[11px] text-slate-400 dark:text-slate-500 flex items-center gap-1.5 pt-2">
              <ShieldCheck className="w-4 h-4 text-emerald-600 dark:text-emerald-400 shrink-0" /> Credentials and tokens stay local on your machine under bridge/.state/.
            </p>
          </div>
        ) : (
          <form onSubmit={handleConnect} className="p-6 space-y-4 overflow-y-auto custom-scrollbar">
            {isOAuth && (
              <div className="rounded-xl bg-blue-50/60 dark:bg-blue-500/10 border border-blue-200 dark:border-blue-500/30 p-4 flex flex-wrap items-center justify-between gap-3">
                <div className="text-xs text-slate-700 dark:text-slate-300 flex-1">
                  <div className="font-bold text-slate-900 dark:text-slate-100">Browser OAuth 2.0 Loopback</div>
                  {provider === 'google'
                    ? 'Opens Google sign-in on http://127.0.0.1 and saves token.json automatically.'
                    : 'Opens Microsoft interactive browser sign-in (Contacts.ReadWrite) and persists the MSAL token cache.'}
                </div>
                <button type="button" onClick={handleBrowserOAuth} disabled={oauthLoading}
                  className="inline-flex items-center gap-2 px-4 py-2.5 rounded-lg text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50 shadow-sm shrink-0">
                  {oauthLoading ? <Loader2 className="w-4 h-4 animate-spin" /> : <ExternalLink className="w-4 h-4" />}
                  {oauthLoading ? 'Waiting for browser…' : oauthButtonLabel}
                </button>
              </div>
            )}

            {isICloud && (
              <div className="rounded-xl bg-sky-50/50 dark:bg-sky-500/10 border border-sky-200/80 dark:border-sky-500/30 p-4 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="text-slate-700 dark:text-slate-300">
                    Automatic CardDAV discovery via <code className="font-mono text-[11px]">contacts.icloud.com</code>.
                  </span>
                  <a href="https://account.apple.com" target="_blank" rel="noreferrer"
                    className="inline-flex items-center gap-1 font-semibold text-blue-600 dark:text-blue-400 hover:underline">
                    Generate App-Specific Password <ExternalLink className="w-3.5 h-3.5" />
                  </a>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  {meta.fields.map((field) => (
                    <label key={field.key} className="block">
                      <span className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">{field.label}</span>
                      <input type={field.secret ? 'password' : 'text'} value={creds[field.key] ?? ''} placeholder={field.placeholder}
                        onChange={(e) => setCreds((prev) => ({ ...prev, [field.key]: e.target.value }))}
                        className="w-full px-3 py-2 text-sm bg-white dark:bg-[#0B0F1A] border border-slate-200 dark:border-slate-700 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/30" />
                    </label>
                  ))}
                </div>
              </div>
            )}

            {isOAuth && meta.fields.length > 0 && (
              <div className="border border-slate-200 dark:border-slate-700/80 rounded-xl overflow-hidden">
                <button type="button" onClick={() => setShowOAuthConfig((v) => !v)}
                  className="w-full px-4 py-2.5 flex items-center justify-between text-xs font-bold text-slate-700 dark:text-slate-300 bg-slate-50 dark:bg-slate-900/60 hover:bg-slate-100 dark:hover:bg-slate-800/70">
                  <span>OAuth App Config</span>
                  {showOAuthConfig ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
                </button>
                {showOAuthConfig && (
                  <div className="p-4 space-y-3 bg-white dark:bg-[#111827] border-t border-slate-200 dark:border-slate-800">
                    {meta.fields.map((field) => (
                      <label key={field.key} className="block">
                        <span className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">{field.label}</span>
                        <input type={field.secret ? 'password' : 'text'} value={creds[field.key] ?? ''} placeholder={field.placeholder}
                          onChange={(e) => setCreds((prev) => ({ ...prev, [field.key]: e.target.value }))}
                          className="w-full px-3 py-2 text-sm bg-white dark:bg-[#0B0F1A] border border-slate-200 dark:border-slate-700 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/30" />
                      </label>
                    ))}
                  </div>
                )}
              </div>
            )}

            {provider === 'google' && (
              <div className="rounded-xl bg-emerald-50/50 dark:bg-emerald-500/10 border border-emerald-200/70 dark:border-emerald-500/30 p-3.5 space-y-2 text-xs text-slate-700 dark:text-slate-300">
                <div className="text-[10px] font-bold uppercase tracking-wider text-emerald-800 dark:text-emerald-300">Google Contacts Options</div>
                <label className="flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={syncLabels} onChange={(e) => setSyncLabels(e.target.checked)} className="rounded border-slate-300 text-blue-600" />
                  <span className="font-medium">Sync Personal Labels as Tags</span>
                </label>
                <label className="flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" checked={includeOther} onChange={(e) => setIncludeOther(e.target.checked)} className="rounded border-slate-300 text-blue-600" />
                  <span className="font-medium">Include Google Other Contacts</span>
                </label>
              </div>
            )}

            <div className="grid grid-cols-3 gap-2">
              {SYNC_MODES.map((m) => (
                <button key={m.value} type="button" onClick={() => setSyncDirection(m.value)}
                  className={`text-left p-2.5 rounded-xl border transition ${syncDirection === m.value ? 'border-blue-500 bg-blue-50/60 dark:bg-blue-500/15 text-blue-900 dark:text-blue-200' : 'border-slate-200 dark:border-slate-700/80 hover:bg-slate-50 dark:hover:bg-slate-800/70 text-slate-700 dark:text-slate-300'}`}>
                  <div className="text-xs font-bold">{m.label}</div>
                  <div className="text-[11px] text-slate-500 dark:text-slate-400 mt-0.5">{m.hint}</div>
                </button>
              ))}
            </div>

            {status && (
              <div className={`flex items-start gap-2 text-xs p-3 rounded-xl border ${status.ok ? 'bg-emerald-50 dark:bg-emerald-500/15 border-emerald-200 dark:border-emerald-500/30 text-emerald-800 dark:text-emerald-300' : 'bg-rose-50 dark:bg-rose-500/15 border-rose-200 dark:border-rose-500/30 text-rose-800 dark:text-rose-300'}`}>
                {status.ok ? <CheckCircle2 className="w-4 h-4 shrink-0 mt-0.5" /> : <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />}
                <span>{status.message}</span>
              </div>
            )}

            <div className="flex items-center justify-between pt-2 border-t border-slate-100 dark:border-slate-800/80">
              <button type="button" onClick={handleTest} disabled={testing}
                className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-semibold border border-slate-300 dark:border-slate-700 text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800/70 disabled:opacity-50">
                {testing ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <PlugZap className="w-3.5 h-3.5" />} Test Connection
              </button>
              <button type="submit" disabled={saving}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50 shadow-sm">
                {saving && <Loader2 className="w-3.5 h-3.5 animate-spin" />} Connect Source
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
};
