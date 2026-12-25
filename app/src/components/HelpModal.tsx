import React, { useEffect, useState } from 'react';
import {
  ArrowLeftRight, BookOpen, Check, Cloud, Copy, ExternalLink, Info, Keyboard, Loader2, RefreshCw, ShieldCheck, X,
} from 'lucide-react';
import { checkForUpdates } from '../api';
import { UpdateCheckResult } from '../types';
import { isMacOSPlatform } from './AccountSetupHelpers';
import { APP_VERSION } from '../version';

export type HelpTab = 'sync' | 'cloud' | 'safety' | 'about';

interface HelpModalProps {
  open: boolean;
  initialTab?: HelpTab;
  isMacOS?: boolean;
  diagnosticsInfo?: {
    totalContacts: number;
    connectedSources: number;
    isOffline: boolean;
  };
  onClose: () => void;
  onOpenAccounts: () => void;
}

const TABS: { id: HelpTab; label: string; icon: React.ReactNode }[] = [
  { id: 'sync', label: 'How Sync Works', icon: <ArrowLeftRight className="w-3.5 h-3.5" /> },
  { id: 'cloud', label: 'Connecting Accounts', icon: <Cloud className="w-3.5 h-3.5" /> },
  { id: 'safety', label: 'Backups, Safety & Shortcuts', icon: <Keyboard className="w-3.5 h-3.5" /> },
  { id: 'about', label: 'About', icon: <Info className="w-3.5 h-3.5" /> },
];

const SHORTCUTS: [string, string][] = [
  ['⌘K / /', 'Focus global contact search bar'],
  ['n', 'Open inspector to create a new contact'],
  ['Esc', 'Close active modal, help dialog, or inspector drawer'],
];

function detectPlatformLabel(onMac: boolean): string {
  if (onMac) return 'macOS';
  if (typeof navigator !== 'undefined') {
    const ua = navigator.userAgent.toLowerCase();
    if (ua.includes('win')) return 'Windows';
    if (ua.includes('linux')) return 'Linux';
  }
  return 'Desktop / Web';
}

export const HelpModal: React.FC<HelpModalProps> = ({
  open,
  initialTab = 'sync',
  isMacOS,
  diagnosticsInfo,
  onClose,
  onOpenAccounts,
}) => {
  const [tab, setTab] = useState<HelpTab>(initialTab);
  const [copiedDiag, setCopiedDiag] = useState(false);
  const [checkingUpdate, setCheckingUpdate] = useState(false);
  const [updateResult, setUpdateResult] = useState<UpdateCheckResult | null>(null);
  const onMac = isMacOS ?? isMacOSPlatform();
  const platformLabel = detectPlatformLabel(onMac);

  useEffect(() => {
    if (open) {
      setTab(initialTab);
      setCopiedDiag(false);
    }
  }, [open, initialTab]);

  if (!open) return null;

  const handleCheckUpdates = async () => {
    setCheckingUpdate(true);
    try {
      setUpdateResult(await checkForUpdates());
    } finally {
      setCheckingUpdate(false);
    }
  };

  const handleCopyDiagnostics = async () => {
    const lines = [
      `ContactsCraft v${APP_VERSION}`,
      `Platform: ${platformLabel}`,
      `Storage Mode: ${diagnosticsInfo?.isOffline ? 'Browser Offline' : 'Local Hub'}`,
      `Connected Sources: ${diagnosticsInfo?.connectedSources ?? 0}`,
      `Contacts in Hub: ${diagnosticsInfo?.totalContacts ?? 0}`,
    ];
    try {
      await navigator.clipboard.writeText(lines.join('\n'));
      setCopiedDiag(true);
      window.setTimeout(() => setCopiedDiag(false), 2000);
    } catch {
      // Clipboard may be unavailable in restricted contexts.
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/50 dark:bg-slate-950/70 backdrop-blur-sm flex items-center justify-center p-4">
      <div className="bg-white dark:bg-[#111827] rounded-2xl shadow-2xl border border-slate-200 dark:border-slate-700/80 w-full max-w-3xl max-h-[88vh] flex flex-col overflow-hidden">
        <div className="px-6 py-4 border-b border-slate-200 dark:border-slate-700/80 flex items-center justify-between shrink-0">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-indigo-50 dark:bg-indigo-500/15 text-indigo-600 flex items-center justify-center">
              <BookOpen className="w-4 h-4" />
            </div>
            <div>
              <h2 className="text-base font-bold text-slate-900 dark:text-slate-100">ContactsCraft Help & Documentation</h2>
              <p className="text-xs text-slate-500 dark:text-slate-400">Sync modes, local hub architecture, cloud checklists & safety</p>
            </div>
          </div>
          <button type="button" onClick={onClose} className="p-2 text-slate-400 dark:text-slate-500 hover:text-slate-700 dark:hover:text-slate-200">
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="px-6 pt-3 border-b border-slate-200 dark:border-slate-700/80 bg-slate-50/70 dark:bg-slate-900/60 flex flex-wrap gap-1.5 shrink-0">
          {TABS.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => setTab(item.id)}
              className={`inline-flex items-center gap-1.5 px-3 py-2 text-xs font-semibold border-b-2 transition ${
                tab === item.id
                  ? 'border-blue-600 text-blue-700 dark:text-blue-300 bg-white dark:bg-[#111827] rounded-t-lg'
                  : 'border-transparent text-slate-500 dark:text-slate-400 hover:text-slate-800 dark:hover:text-slate-100'
              }`}
            >
              {item.icon} {item.label}
            </button>
          ))}
        </div>

        <div className="p-6 overflow-y-auto custom-scrollbar space-y-4 text-xs text-slate-700 dark:text-slate-300 leading-relaxed">
          {tab === 'sync' && (
            <>
              <div className="rounded-xl border border-emerald-200 dark:border-emerald-500/30 bg-emerald-50/60 dark:bg-emerald-500/15 p-4 space-y-1.5">
                <h3 className="text-sm font-bold text-emerald-900 dark:text-emerald-200 flex items-center gap-1.5">
                  <ShieldCheck className="w-4 h-4 text-emerald-600 dark:text-emerald-400" /> Your Contacts Stay Private on Your Computer
                </h3>
                <p className="text-emerald-900/90 dark:text-emerald-100/90">
                  ContactsCraft runs privately on your own computer with no third-party server or cloud relay. Your
                  contacts, photos, and backups go directly between your computer and Apple, Google, or Microsoft.
                </p>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-3.5 space-y-1">
                  <div className="font-bold text-slate-900 dark:text-slate-100">Two-Way Sync (Both ways)</div>
                  <p className="text-slate-600 dark:text-slate-400">
                    Keeps everything in sync in both directions: changes from your cloud account appear here, and edits
                    you make here are saved back to your cloud account.
                  </p>
                </div>
                <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-3.5 space-y-1">
                  <div className="font-bold text-slate-900 dark:text-slate-100">Download Only (One-way pull)</div>
                  <p className="text-slate-600 dark:text-slate-400">
                    Imports contacts from that account into ContactsCraft without ever changing or deleting anything in
                    the cloud account. Great for first-time setup or read-only sources.
                  </p>
                </div>
                <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-3.5 space-y-1">
                  <div className="font-bold text-slate-900 dark:text-slate-100">Upload Only (One-way push)</div>
                  <p className="text-slate-600 dark:text-slate-400">
                    Sends your clean, organized contacts outward to that account without pulling changes back from it.
                  </p>
                </div>
              </div>

              <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 bg-slate-50 dark:bg-slate-900/60 p-4 space-y-1.5">
                <h4 className="font-bold text-slate-900 dark:text-slate-100">Smart Duplicate &amp; Loop Protection</h4>
                <p className="text-slate-600 dark:text-slate-400">
                  ContactsCraft remembers what each account last synced so edits from iCloud, Google, or Microsoft 365
                  are not bounced back and forth or duplicated on repeat syncs.
                </p>
              </div>

              {onMac && (
                <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 overflow-hidden">
                  <div className="px-4 py-2.5 bg-slate-50 dark:bg-slate-900/60 border-b border-slate-200 dark:border-slate-700/80 flex items-center justify-between gap-2">
                    <h4 className="font-bold text-slate-900 dark:text-slate-100">
                      Direct Cloud Connectors vs. Local macOS Contacts
                    </h4>
                    <span className="text-[10px] font-semibold uppercase tracking-wider px-2 py-0.5 rounded-full bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300 border border-blue-200/80 dark:border-blue-500/30">
                      macOS Only
                    </span>
                  </div>
                  <div className="px-4 py-3 bg-blue-50/50 dark:bg-blue-950/25 border-b border-slate-200 dark:border-slate-700/80 text-xs text-slate-700 dark:text-slate-300 leading-relaxed">
                    <strong>Direct Cloud Connectors</strong> (Google, Microsoft 365, Apple iCloud) are{' '}
                    <strong>recommended</strong> for full two-way sync, high-resolution photos, and groups/labels.{' '}
                    <strong>Local macOS Contacts</strong> is an optional Mac fallback for iCloud / &ldquo;On My Mac&rdquo;
                    cards or pulling from work accounts where direct cloud sign-in is restricted.
                  </div>
                  <div className="overflow-x-auto">
                    <table className="w-full text-left border-collapse text-xs">
                      <thead>
                        <tr className="border-b border-slate-200 dark:border-slate-700/80 bg-slate-50/50 dark:bg-slate-900/30 text-slate-700 dark:text-slate-200">
                          <th className="py-2 px-3 font-semibold w-1/4">Capability</th>
                          <th className="py-2 px-3 font-semibold w-[37.5%]">Direct Cloud Connectors (Recommended)</th>
                          <th className="py-2 px-3 font-semibold w-[37.5%]">Local macOS Contacts (Optional Fallback)</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100 dark:divide-slate-800/80 text-slate-600 dark:text-slate-300">
                        <tr>
                          <td className="py-2.5 px-3 font-semibold text-slate-800 dark:text-slate-200 align-top">
                            Best Used For
                          </td>
                          <td className="py-2.5 px-3 align-top">
                            Primary daily sync across Google, Microsoft 365, and Apple iCloud CardDAV with full two-way support.
                          </td>
                          <td className="py-2.5 px-3 align-top">
                            Zero-setup iCloud / &ldquo;On My Mac&rdquo; cards, or pulling from IT-restricted corporate Exchange / Google Workspace accounts where third-party OAuth is blocked.
                          </td>
                        </tr>
                        <tr>
                          <td className="py-2.5 px-3 font-semibold text-slate-800 dark:text-slate-200 align-top">
                            iCloud &amp; On My Mac
                          </td>
                          <td className="py-2.5 px-3 align-top">
                            Direct iCloud CardDAV sync using an Apple ID &amp; App-Specific Password; avoids local container lag.
                          </td>
                          <td className="py-2.5 px-3 align-top">
                            Zero-setup two-way sync for iCloud &amp; On My Mac contacts, plus native iCloud groups (no app-specific password needed).
                          </td>
                        </tr>
                        <tr>
                          <td className="py-2.5 px-3 font-semibold text-slate-800 dark:text-slate-200 align-top">
                            Google &amp; Exchange Sync
                          </td>
                          <td className="py-2.5 px-3 align-top">
                            Full two-way sync across Two-Way, Download Only, and Upload Only.
                          </td>
                          <td className="py-2.5 px-3 align-top">
                            Download-only for Google/Exchange accounts in Apple Contacts; connect their cloud sources directly for two-way sync.
                          </td>
                        </tr>
                        <tr>
                          <td className="py-2.5 px-3 font-semibold text-slate-800 dark:text-slate-200 align-top">
                            Groups, Labels &amp; Categories
                          </td>
                          <td className="py-2.5 px-3 align-top">
                            Full support for native Google Labels, Microsoft Categories, and iCloud CardDAV groups.
                          </td>
                          <td className="py-2.5 px-3 align-top">
                            Syncs native iCloud &amp; On My Mac groups; mirrored Google Labels and Microsoft Categories are not writable locally.
                          </td>
                        </tr>
                        <tr>
                          <td className="py-2.5 px-3 font-semibold text-slate-800 dark:text-slate-200 align-top">
                            Photos &amp; Batch Updates
                          </td>
                          <td className="py-2.5 px-3 align-top">
                            Direct high-res photo sync and fast batch updates via Google People API, Microsoft Graph, and CardDAV.
                          </td>
                          <td className="py-2.5 px-3 align-top">
                            Photos synced within Apple&apos;s 224 KB photo / 256 KB vCard limits.
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </>
          )}

          {tab === 'cloud' && (
            <div className="space-y-3.5">
              <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-4 space-y-1.5">
                <h3 className="text-sm font-bold text-slate-900 dark:text-slate-100">1. Apple iCloud</h3>
                <ol className="list-decimal list-inside space-y-1 text-slate-600 dark:text-slate-400">
                  <li>Sign in at <span className="font-mono text-slate-800 dark:text-slate-200">account.apple.com</span> and make sure Two-Factor Authentication is turned on.</li>
                  <li>Go to <strong>Sign-In and Security → App-Specific Passwords</strong> and create a password for ContactsCraft.</li>
                  <li>In <strong>Sync Sources → Add Source → Apple iCloud</strong>, enter your Apple ID and that 16-character password.</li>
                </ol>
              </div>

              <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-4 space-y-1.5">
                <h3 className="text-sm font-bold text-slate-900 dark:text-slate-100">2. Google Contacts</h3>
                <ol className="list-decimal list-inside space-y-1 text-slate-600 dark:text-slate-400">
                  <li>Open <strong>Sync Sources → Add Source</strong> and click <strong>Sign in with Browser</strong>.</li>
                  <li>Choose your Google account and approve Contacts access in the browser window.</li>
                  <li>Repeat to add up to 5 Google accounts (each appears with its own email address).</li>
                </ol>
              </div>

              <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-4 space-y-1.5">
                <h3 className="text-sm font-bold text-slate-900 dark:text-slate-100">3. Microsoft 365 / Outlook.com</h3>
                <ol className="list-decimal list-inside space-y-1 text-slate-600 dark:text-slate-400">
                  <li>Open <strong>Sync Sources → Add Source</strong> and click <strong>Sign in with Browser</strong>.</li>
                  <li>Sign in with your Microsoft account and approve Contacts access.</li>
                </ol>
              </div>

              <div className="flex justify-end">
                <button
                  type="button"
                  onClick={() => { onClose(); onOpenAccounts(); }}
                  className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700"
                >
                  <Cloud className="w-3.5 h-3.5" /> Open Sync Sources
                </button>
              </div>
            </div>
          )}

          {tab === 'safety' && (
            <div className="space-y-4">
              <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-4 space-y-1.5">
                <h3 className="text-sm font-bold text-slate-900 dark:text-slate-100">Automatic Backups &amp; Restore</h3>
                <p className="text-slate-600 dark:text-slate-400">
                  Before syncs, merges, or bulk edits, ContactsCraft automatically saves a timestamped <span className="font-mono">.vcf</span> backup
                  snapshot on your computer. You can download or restore any snapshot anytime from <strong>Backups</strong> in the left sidebar—restoring recovers contacts locally first, and cloud accounts only update when you run Sync.
                </p>
              </div>

              <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-4 space-y-1.5">
                <h3 className="text-sm font-bold text-slate-900 dark:text-slate-100">Conflict &amp; Mass-Delete Protection</h3>
                <p className="text-slate-600 dark:text-slate-400">
                  If a contact is edited in two places at once, ContactsCraft protects your data from accidental overwrites.
                  Large batches of deletions above the safety threshold are also paused automatically unless you explicitly confirm them.
                </p>
              </div>

              <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 overflow-hidden">
                <div className="px-4 py-2.5 bg-slate-50 dark:bg-slate-900/60 border-b border-slate-200 dark:border-slate-700/80 font-bold text-slate-800 dark:text-slate-200">
                  Keyboard Shortcuts
                </div>
                <div className="divide-y divide-slate-100 dark:divide-slate-800/80">
                  {SHORTCUTS.map(([key, desc]) => (
                    <div key={key} className="px-4 py-2.5 flex items-center justify-between">
                      <span className="text-slate-600 dark:text-slate-400">{desc}</span>
                      <kbd className="px-2 py-0.5 rounded bg-slate-100 dark:bg-slate-800 border border-slate-300 dark:border-slate-700 font-mono text-[11px] font-bold text-slate-800 dark:text-slate-200">
                        {key}
                      </kbd>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          )}

          {tab === 'about' && (
            <div className="space-y-4">
              <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-4 flex flex-wrap items-center justify-between gap-3">
                <div>
                  <div className="flex items-center gap-2">
                    <h3 className="text-base font-bold text-slate-900 dark:text-slate-100">ContactsCraft</h3>
                    <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300 border border-blue-200/80 dark:border-blue-500/30">
                      v{APP_VERSION}
                    </span>
                  </div>
                  <p className="text-slate-600 dark:text-slate-400 mt-0.5">
                    Local-first contact manager, multi-provider sync hub, deduplication workspace, and backup tool.
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={handleCheckUpdates}
                    disabled={checkingUpdate}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800/80 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 disabled:opacity-60 transition"
                  >
                    {checkingUpdate ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
                    Check for Updates
                  </button>
                  <button
                    type="button"
                    onClick={handleCopyDiagnostics}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800/80 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 transition"
                    title="Copy version and system summary (no personal contact data)"
                  >
                    {copiedDiag ? <Check className="w-3.5 h-3.5 text-emerald-600" /> : <Copy className="w-3.5 h-3.5" />}
                    {copiedDiag ? 'Copied!' : 'Copy Diagnostics'}
                  </button>
                </div>
              </div>

              {updateResult && (
                <div
                  className={`rounded-xl border px-4 py-3 flex flex-wrap items-center justify-between gap-3 ${
                    updateResult.error
                      ? 'border-amber-200 dark:border-amber-500/30 bg-amber-50/70 dark:bg-amber-500/10 text-amber-800 dark:text-amber-200'
                      : updateResult.update_available
                        ? 'border-blue-200 dark:border-blue-500/30 bg-blue-50/70 dark:bg-blue-500/15 text-blue-900 dark:text-blue-200'
                        : 'border-emerald-200 dark:border-emerald-500/30 bg-emerald-50/70 dark:bg-emerald-500/10 text-emerald-800 dark:text-emerald-200'
                  }`}
                >
                  <div>
                    {updateResult.error ? (
                      <span>Could not check for updates: {updateResult.error}</span>
                    ) : updateResult.update_available ? (
                      <span>
                        <strong>ContactsCraft v{updateResult.latest_version}</strong> is available (you are on v{updateResult.current_version}).
                      </span>
                    ) : (
                      <span>
                        You are up to date (<strong>v{updateResult.current_version}</strong>).
                      </span>
                    )}
                  </div>
                  <a
                    href={updateResult.release_url}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 font-semibold underline hover:no-underline shrink-0"
                  >
                    {updateResult.update_available ? 'Download Update' : 'View Releases'}
                    <ExternalLink className="w-3 h-3" />
                  </a>
                </div>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-3.5">
                  <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500">Version</div>
                  <div className="text-sm font-semibold text-slate-900 dark:text-slate-100 mt-0.5">v{APP_VERSION}</div>
                </div>
                <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-3.5">
                  <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500">Platform</div>
                  <div className="text-sm font-semibold text-slate-900 dark:text-slate-100 mt-0.5">{platformLabel}</div>
                </div>
                <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-3.5">
                  <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500">License</div>
                  <div className="text-sm font-semibold text-slate-900 dark:text-slate-100 mt-0.5">MIT OR Apache-2.0</div>
                </div>
                <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-3.5">
                  <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500">Privacy</div>
                  <div className="text-sm font-semibold text-slate-900 dark:text-slate-100 mt-0.5">Local-only · No telemetry</div>
                </div>
              </div>

              <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-4 space-y-1.5">
                <h3 className="text-sm font-bold text-slate-900 dark:text-slate-100">Documentation, Licensing &amp; Privacy</h3>
                <p className="text-slate-600 dark:text-slate-400">
                  ContactsCraft is open-source software dual-licensed under <span className="font-mono">MIT</span> or <span className="font-mono">Apache-2.0</span>.
                  All contacts, backups, and sync records remain on your device—diagnostics copied above include only version, platform, and counts, never contact details or credentials.
                </p>
                <p className="text-slate-500 dark:text-slate-400 pt-1">
                  Repository docs: <span className="font-mono">docs/USER_GUIDE.md</span> · <span className="font-mono">PRIVACY.md</span> · <span className="font-mono">SECURITY.md</span> · <span className="font-mono">NOTICE</span>
                </p>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
