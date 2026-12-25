import React, { useState } from 'react';
import { ArrowLeftRight, BookOpen, Cloud, Keyboard, ShieldCheck, X } from 'lucide-react';
import { isMacOSPlatform } from './AccountSetupHelpers';

interface HelpModalProps {
  open: boolean;
  isMacOS?: boolean;
  onClose: () => void;
  onOpenAccounts: () => void;
}

type HelpTab = 'sync' | 'cloud' | 'safety';

const TABS: { id: HelpTab; label: string; icon: React.ReactNode }[] = [
  { id: 'sync', label: 'Sync Modes & Hub Architecture', icon: <ArrowLeftRight className="w-3.5 h-3.5" /> },
  { id: 'cloud', label: 'Cloud Account Setup Checklists', icon: <Cloud className="w-3.5 h-3.5" /> },
  { id: 'safety', label: 'Backups, ETag & Shortcuts', icon: <Keyboard className="w-3.5 h-3.5" /> },
];

const SHORTCUTS: [string, string][] = [
  ['/', 'Focus global contact search bar'],
  ['n', 'Open inspector to create a new contact'],
  ['Esc', 'Close active modal, help dialog, or inspector drawer'],
];

export const HelpModal: React.FC<HelpModalProps> = ({ open, isMacOS, onClose, onOpenAccounts }) => {
  const [tab, setTab] = useState<HelpTab>('sync');
  const onMac = isMacOS ?? isMacOSPlatform();

  if (!open) return null;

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
                <h3 className="text-sm font-bold text-emerald-900 flex items-center gap-1.5">
                  <ShieldCheck className="w-4 h-4 text-emerald-600 dark:text-emerald-400" /> Why Your Contacts Stay on 127.0.0.1
                </h3>
                <p className="text-emerald-900/90">
                  ContactsCraft runs a private local hub on <span className="font-mono">http://127.0.0.1:8765</span>{' '}
                  (and optional local Ollama signature parsing on <span className="font-mono">127.0.0.1:11434</span>).
                  Your credentials, address book, and <span className="font-mono">.vcf</span> backups never touch any
                  third-party SaaS relay — traffic goes directly from your computer to Apple, Google, or Microsoft.
                </p>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-3.5 space-y-1">
                  <div className="font-bold text-slate-900 dark:text-slate-100">Two-Way Sync</div>
                  <p className="text-slate-600 dark:text-slate-400">
                    Pulls remote edits into your canonical hub and pushes local changes back to the provider with ETag
                    conflict verification.
                  </p>
                </div>
                <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-3.5 space-y-1">
                  <div className="font-bold text-slate-900 dark:text-slate-100">One-Way Pull (Read Only)</div>
                  <p className="text-slate-600 dark:text-slate-400">
                    Imports contacts from the cloud provider into ContactsCraft without ever modifying or deleting
                    records on the remote server.
                  </p>
                </div>
                <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-3.5 space-y-1">
                  <div className="font-bold text-slate-900 dark:text-slate-100">One-Way Push (Mirror Out)</div>
                  <p className="text-slate-600 dark:text-slate-400">
                    Publishes your clean, deduplicated local hub outward to a target provider while ignoring upstream
                    edits from that provider.
                  </p>
                </div>
              </div>

              <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 bg-slate-50 dark:bg-slate-900/60 p-4 space-y-1.5">
                <h4 className="font-bold text-slate-900 dark:text-slate-100">Echo Suppression & Provider Links</h4>
                <p className="text-slate-600 dark:text-slate-400">
                  Each canonical contact stores a per-provider link (<span className="font-mono">remote_id</span>,{' '}
                  <span className="font-mono">etag</span>, and <span className="font-mono">last_synced_hash</span>).
                  Before pushing, the hub compares content hashes so changes pulled from iCloud or Google are not
                  echoed back in infinite sync loops.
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
                    <strong>Direct Cloud Connectors</strong> (Google, Microsoft 365, Apple iCloud CardDAV) are{' '}
                    <strong>recommended</strong> for full two-way sync, high-resolution photos, and native labels/categories.{' '}
                    <strong>Local macOS Contacts</strong> is an <strong>optional macOS fallback</strong> for zero-setup iCloud /{' '}
                    &ldquo;On My Mac&rdquo; cards or pulling from IT-restricted corporate Exchange / Google Workspace accounts where
                    third-party OAuth is blocked.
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
                            Full two-way sync across <span className="font-mono text-[11px]">Two-Way</span>,{' '}
                            <span className="font-mono text-[11px]">One-Way Pull</span>, and{' '}
                            <span className="font-mono text-[11px]">One-Way Push</span>.
                          </td>
                          <td className="py-2.5 px-3 align-top">
                            Pull-only fallback for mirrored Google/Exchange accounts (including IT-locked OAuth accounts) because Apple&apos;s{' '}
                            <span className="font-mono text-[11px]">Contacts.framework</span> blocks cross-container writes.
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
                <h3 className="text-sm font-bold text-slate-900 dark:text-slate-100">1. Apple iCloud CardDAV</h3>
                <ol className="list-decimal list-inside space-y-1 text-slate-600 dark:text-slate-400">
                  <li>Sign in at <span className="font-mono text-slate-800 dark:text-slate-200">account.apple.com</span> and verify Two-Factor Authentication is enabled.</li>
                  <li>Go to <strong>Sign-In and Security → App-Specific Passwords</strong> and create a password for ContactsCraft.</li>
                  <li>Enter your Apple ID, the 16-character <span className="font-mono">xxxx-xxxx-xxxx-xxxx</span> password, and <span className="font-mono">https://contacts.icloud.com</span>.</li>
                </ol>
              </div>

              <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-4 space-y-1.5">
                <h3 className="text-sm font-bold text-slate-900 dark:text-slate-100">2. Google People API</h3>
                <ol className="list-decimal list-inside space-y-1 text-slate-600 dark:text-slate-400">
                  <li>In <strong>Google Cloud Console</strong>, enable the <strong>Google People API</strong> and add yourself as a Test User.</li>
                  <li>Create a <strong>Desktop OAuth 2.0 Client ID</strong> (scope <span className="font-mono">https://www.googleapis.com/auth/contacts</span>) and download <span className="font-mono">credentials.json</span>.</li>
                  <li>Paste <span className="font-mono">client_id</span>, <span className="font-mono">client_secret</span>, and your Refresh Token into Accounts and run <strong>Test Connection</strong>.</li>
                </ol>
              </div>

              <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-4 space-y-1.5">
                <h3 className="text-sm font-bold text-slate-900 dark:text-slate-100">3. Microsoft 365 Graph (Entra ID)</h3>
                <ol className="list-decimal list-inside space-y-1 text-slate-600 dark:text-slate-400">
                  <li>Open <strong>Microsoft Entra admin center → App registrations</strong> and create a registration to obtain your Client ID and Tenant ID.</li>
                  <li>Add Microsoft Graph permission <span className="font-mono">Contacts.ReadWrite</span> and grant user/admin consent.</li>
                  <li>Paste Tenant ID, Client ID, and your Graph Bearer Access Token in Accounts and verify with <strong>Test Connection</strong>.</li>
                </ol>
              </div>

              <div className="flex justify-end">
                <button
                  type="button"
                  onClick={() => { onClose(); onOpenAccounts(); }}
                  className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700"
                >
                  <Cloud className="w-3.5 h-3.5" /> Open Connected Accounts
                </button>
              </div>
            </div>
          )}

          {tab === 'safety' && (
            <div className="space-y-4">
              <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-4 space-y-1.5">
                <h3 className="text-sm font-bold text-slate-900 dark:text-slate-100">Automatic .vcf Backups & Restore</h3>
                <p className="text-slate-600 dark:text-slate-400">
                  Before destructive merges, bulk deletes, or sync writes, the local bridge writes timestamped vCard
                  snapshots to <span className="font-mono text-slate-800 dark:text-slate-200">~/Backups/Contacts</span>. Restore any
                  snapshot in one click from <strong>Accounts → Recent .vcf Backups</strong>.
                </p>
              </div>

              <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 p-4 space-y-1.5">
                <h3 className="text-sm font-bold text-slate-900 dark:text-slate-100">ETag Conflict Protection & Mass-Delete Guard</h3>
                <p className="text-slate-600 dark:text-slate-400">
                  Every synced record tracks an ETag. If a contact changed remotely while you edited it locally, the
                  bridge returns <span className="font-mono text-slate-800 dark:text-slate-200">HTTP 409</span> so you can load the latest
                  version or explicitly force overwrite. Mass deletions above the safety threshold are blocked unless
                  explicitly confirmed.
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
        </div>
      </div>
    </div>
  );
};
