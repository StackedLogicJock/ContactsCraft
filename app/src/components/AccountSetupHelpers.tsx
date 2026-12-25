import React, { useState } from 'react';
import { ArchiveRestore, ChevronDown, ChevronRight, HelpCircle, Loader2, RefreshCw } from 'lucide-react';
import { AccountSyncStats, BackupEntry, ProviderId, SyncDirection } from '../types';

export interface ProviderField {
  key: string;
  label: string;
  placeholder: string;
  secret?: boolean;
  defaultValue?: string;
}

export interface ProviderMeta {
  title: string;
  shortLabel: string;
  subtitle: string;
  fields: ProviderField[];
  steps: [string, string, string];
  remediationHint: string;
}

export const SYNC_MODES: { value: SyncDirection; label: string; short: string; description: string }[] = [
  {
    value: 'two_way',
    label: 'Two-Way Sync',
    short: 'Two-Way',
    description: 'Pulls remote changes into your local hub and pushes local edits back with ETag conflict checks.',
  },
  {
    value: 'pull_only',
    label: 'One-Way Pull (Read Only)',
    short: 'Pull Only',
    description: 'Reads contacts from this provider into ContactsCraft. Local edits are never pushed back.',
  },
  {
    value: 'push_only',
    label: 'One-Way Push (Mirror Out)',
    short: 'Push Only',
    description: 'Mirrors ContactsCraft edits out to this provider without importing remote changes.',
  },
];

export const isMacOSPlatform = (bridgePlatform?: string | null): boolean => {
  if (typeof bridgePlatform === 'string' && bridgePlatform.trim().length > 0) {
    return bridgePlatform.trim().toLowerCase() === 'darwin';
  }
  return typeof navigator !== 'undefined' && /Mac|Darwin/i.test(`${navigator.platform} ${navigator.userAgent}`);
};

export const PROVIDERS: Record<ProviderId, ProviderMeta> = {
  macos: {
    title: 'Local macOS Contacts',
    shortLabel: 'Local macOS Contacts',
    subtitle: 'Optional macOS fallback for zero-setup iCloud / "On My Mac" cards or pulling from IT-restricted Exchange/Google accounts where third-party OAuth is blocked.',
    fields: [],
    steps: [
      'Ensure iCloud, Google, or Exchange accounts are enabled in macOS System Settings -> Internet Accounts.',
      'Click Connect Local macOS Contacts and allow ContactsCraft when macOS prompts for Contacts permission.',
      'ContactsCraft syncs contacts, lists (CNGroup), and container names automatically with zero passwords.',
    ],
    remediationHint: 'Open System Settings -> Privacy & Security -> Contacts and enable ContactsCraft / Terminal.',
  },
  icloud: {
    title: 'Apple iCloud CardDAV',
    shortLabel: 'iCloud',
    subtitle: 'Direct cloud sync to iCloud via app-specific password—avoids local macOS unified-container lag when Google or M365 are also connected.',
    fields: [
      { key: 'apple_id', label: 'Apple ID', placeholder: 'you@icloud.com' },
      { key: 'app_password', label: 'App-Specific Password', placeholder: 'xxxx-xxxx-xxxx-xxxx', secret: true },
    ],
    steps: [
      'Open account.apple.com -> Sign-In and Security -> App-Specific Passwords.',
      'Generate a 16-character App-Specific Password for ContactsCraft.',
      'Enter your Apple ID and App-Specific Password below; CardDAV endpoints are discovered automatically.',
    ],
    remediationHint: 'Verify 2FA is enabled on account.apple.com and use an App-Specific Password.',
  },
  google: {
    title: 'Google Contacts',
    shortLabel: 'Google',
    subtitle: 'Browser OAuth 2.0 loopback flow (InstalledAppFlow)',
    fields: [
      { key: 'client_id', label: 'OAuth Client ID', placeholder: '123456.apps.googleusercontent.com' },
      { key: 'client_secret', label: 'Client Secret', placeholder: 'GOCSPX-...', secret: true },
      { key: 'refresh_token', label: 'Refresh Token (optional)', placeholder: '1//0g...', secret: true },
    ],
    steps: [
      'Click Sign in with Google to open Google OAuth in your browser on http://127.0.0.1.',
      'Approve Google Contacts access; token.json is saved locally under bridge/.state/.',
      'Using a custom Google Cloud app or manual token? Expand OAuth App Config below.',
    ],
    remediationHint: 'Ensure Google People API is enabled and GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET are set in .env or OAuth App Config.',
  },
  m365: {
    title: 'Microsoft 365 / Exchange',
    shortLabel: 'Microsoft 365',
    subtitle: 'Browser OAuth 2.0 interactive sign-in (MSAL)',
    fields: [
      { key: 'client_id', label: 'Application (Client) ID', placeholder: '00000000-0000-...' },
      { key: 'tenant_id', label: 'Tenant ID', placeholder: 'common', defaultValue: 'common' },
      { key: 'access_token', label: 'Graph Access Token (optional)', placeholder: 'eyJ0eXAi...', secret: true },
    ],
    steps: [
      'Click Sign in with Microsoft to open interactive Microsoft 365 sign-in in your browser.',
      'Approve Contacts.ReadWrite access; the MSAL token cache is persisted in bridge/.state/.',
      'Using a custom Azure app or raw token? Expand OAuth App Config below.',
    ],
    remediationHint: 'Confirm M365_CLIENT_ID is set in .env or OAuth App Config with http://localhost redirect URI enabled.',
  },
};

export const ProviderWalkthrough: React.FC<{ provider: ProviderId }> = ({ provider }) => {
  const [expanded, setExpanded] = useState(false);
  const { steps } = PROVIDERS[provider];
  return (
    <div className="bg-blue-50/70 dark:bg-blue-500/15 border border-blue-200/80 dark:border-blue-500/30 rounded-lg overflow-hidden">
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        aria-expanded={expanded}
        className="w-full px-3 py-2 flex items-center justify-between text-[11px] font-bold text-blue-800 dark:text-blue-300 uppercase tracking-wide hover:bg-blue-100/50 transition"
      >
        <span className="inline-flex items-center gap-1.5">
          <HelpCircle className="w-3.5 h-3.5" /> Step-by-Step Setup Guide
        </span>
        {expanded ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
      </button>
      {expanded && (
        <ol className="px-3 pb-3 pt-1 list-decimal list-inside space-y-1 text-xs text-blue-900/90 border-t border-blue-200/60">
          {steps.map((step, i) => (
            <li key={i}>{step}</li>
          ))}
        </ol>
      )}
    </div>
  );
};

export const SyncModeSelector: React.FC<{
  value: SyncDirection;
  onChange: (next: SyncDirection) => void;
}> = ({ value, onChange }) => {
  const active = SYNC_MODES.find((m) => m.value === value) ?? SYNC_MODES[0];
  return (
    <div className="rounded-lg border border-slate-200 dark:border-slate-700/80 bg-white dark:bg-[#111827] p-3 space-y-2">
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-semibold text-slate-700 dark:text-slate-300">Sync Mode</span>
        <div className="grid grid-cols-3 gap-1">
          {SYNC_MODES.map((mode) => (
            <button
              key={mode.value}
              type="button"
              onClick={() => onChange(mode.value)}
              className={`px-2 py-1 rounded-md text-[11px] font-semibold border transition ${
                value === mode.value
                  ? 'bg-blue-600 text-white border-blue-600'
                  : 'bg-slate-50 dark:bg-slate-900/60 text-slate-600 dark:text-slate-400 border-slate-200 dark:border-slate-700/80 hover:bg-slate-100 dark:hover:bg-slate-800'
              }`}
            >
              {mode.short}
            </button>
          ))}
        </div>
      </div>
      <p className="text-[11px] text-slate-500 dark:text-slate-400 leading-relaxed">
        <span className="font-semibold text-slate-700 dark:text-slate-300">{active.label}:</span> {active.description}
      </p>
    </div>
  );
};

export const SyncStatsBar: React.FC<{ stats?: AccountSyncStats }> = ({ stats }) => {
  const s = stats ?? { pulled: 0, pushed: 0, conflicts: 0 };
  return (
    <div className="grid grid-cols-3 gap-2">
      <div className="rounded-lg border border-slate-200 dark:border-slate-700/80 bg-white dark:bg-[#111827] px-2.5 py-1.5 text-center">
        <div className="text-[10px] font-semibold uppercase tracking-wide text-slate-400 dark:text-slate-500">Pulled</div>
        <div className="text-sm font-bold text-slate-800 dark:text-slate-200">{s.pulled}</div>
      </div>
      <div className="rounded-lg border border-slate-200 dark:border-slate-700/80 bg-white dark:bg-[#111827] px-2.5 py-1.5 text-center">
        <div className="text-[10px] font-semibold uppercase tracking-wide text-slate-400 dark:text-slate-500">Pushed</div>
        <div className="text-sm font-bold text-slate-800 dark:text-slate-200">{s.pushed}</div>
      </div>
      <div className="rounded-lg border border-slate-200 dark:border-slate-700/80 bg-white dark:bg-[#111827] px-2.5 py-1.5 text-center">
        <div className="text-[10px] font-semibold uppercase tracking-wide text-slate-400 dark:text-slate-500">Conflicts</div>
        <div className={`text-sm font-bold ${s.conflicts > 0 ? 'text-amber-600 dark:text-amber-400' : 'text-slate-800 dark:text-slate-200'}`}>{s.conflicts}</div>
      </div>
    </div>
  );
};

interface BackupsSectionProps {
  backups: BackupEntry[];
  loading: boolean;
  restoringFile: string | null;
  onRefresh: () => void;
  onRestore: (filename: string) => void;
}

export const BackupsSection: React.FC<BackupsSectionProps> = ({
  backups, loading, restoringFile, onRefresh, onRestore,
}) => (
  <div className="border-t border-slate-200 dark:border-slate-700/80 pt-4 space-y-2.5">
    <div className="flex items-center justify-between">
      <div>
        <h3 className="text-xs font-bold uppercase tracking-wider text-slate-600 dark:text-slate-400">Recent .vcf Backups</h3>
        <p className="text-[11px] text-slate-400 dark:text-slate-500">Snapshots stored in ~/Backups/Contacts</p>
      </div>
      <button type="button" onClick={onRefresh}
        className="inline-flex items-center gap-1 text-xs font-medium text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white">
        <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} /> Refresh
      </button>
    </div>
    {backups.length === 0 ? (
      <p className="text-xs text-slate-400 dark:text-slate-500 italic">No .vcf snapshots found yet.</p>
    ) : (
      <div className="divide-y divide-slate-100 dark:divide-slate-800/80 border border-slate-200 dark:border-slate-700/80 rounded-xl overflow-hidden max-h-36 overflow-y-auto">
        {backups.map((b) => (
          <div key={b.filename} className="px-3 py-2 bg-white dark:bg-[#111827] flex items-center justify-between gap-2 text-xs">
            <div className="min-w-0">
              <div className="font-mono font-medium text-slate-800 dark:text-slate-200 truncate">{b.filename}</div>
              <div className="text-[11px] text-slate-400 dark:text-slate-500">
                {new Date(b.created_at).toLocaleString()} · {(b.size_bytes / 1024).toFixed(1)} KB
              </div>
            </div>
            <button type="button" disabled={restoringFile === b.filename} onClick={() => onRestore(b.filename)}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md border border-slate-200 dark:border-slate-700/80 text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800/70 font-semibold shrink-0 disabled:opacity-50">
              {restoringFile === b.filename ? <Loader2 className="w-3 h-3 animate-spin" /> : <ArchiveRestore className="w-3 h-3" />}
              Restore
            </button>
          </div>
        ))}
      </div>
    )}
  </div>
);
