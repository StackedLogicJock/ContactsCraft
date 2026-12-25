import React from 'react';
import {
  Activity, ArrowRight, Building2, CheckCircle2, Cloud, GitMerge,
  MailWarning, PauseCircle, PhoneOff, Plus, RefreshCw, Sparkles, Upload, Wand2,
} from 'lucide-react';
import { AccountConfig, ActivityEvent, BridgeMode, CanonicalContact, ProviderId, SyncingTarget } from '../types';
import { PROVIDERS } from './AccountSetupHelpers';
import { PROVIDER_BADGE_STYLES } from './InspectorHelpers';
import { BridgedContainerPills, getProviderExclusivityMessage, ProviderIcon } from './ProviderIcon';

export type SmartFilterId = 'all' | 'pinned' | 'missing_phone' | 'missing_email' | 'no_company';

interface DashboardViewProps {
  mode: BridgeMode;
  contacts: CanonicalContact[];
  accounts: AccountConfig[];
  duplicateCount: number;
  fixCount?: number;
  activity: ActivityEvent[];
  syncing: boolean;
  syncingTarget?: SyncingTarget;
  onSyncAll: () => void;
  onOpenSyncSources: () => void;
  onOpenAddSource: () => void;
  onOpenBridgeSettings: () => void;
  onImportFile?: (file: File) => void;
  onOpenQuickParse: () => void;
  onOpenDuplicates: () => void;
  onOpenFixCleanup?: () => void;
  onSelectHygieneFilter: (filter: SmartFilterId) => void;
  onAddContact?: () => void;
}

const DIRECTION_LABELS: Record<AccountConfig['sync_direction'], string> = {
  two_way: 'Two-Way',
  pull_only: 'Pull Only',
  push_only: 'Push Only',
};

const formatRelTime = (iso?: string | null): string => {
  if (!iso) return '';
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return iso;
  const diff = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (diff < 60) return 'Just now';
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return new Date(ts).toLocaleDateString();
};

const ALL_PROVIDERS: ProviderId[] = ['macos', 'google', 'm365', 'icloud'];
const cardCls = 'rounded-xl border border-slate-200/80 dark:border-slate-800 bg-white dark:bg-[#111827] p-5 flex flex-col min-w-0';
const kickerCls = 'text-[11px] font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400';

export const DashboardView: React.FC<DashboardViewProps> = ({
  mode, contacts, accounts, duplicateCount, fixCount = 0, activity, syncing, syncingTarget = null,
  onSyncAll, onOpenSyncSources, onOpenAddSource, onOpenBridgeSettings,
  onImportFile, onOpenQuickParse, onOpenDuplicates, onOpenFixCleanup, onSelectHygieneFilter, onAddContact,
}) => {
  const isAnySyncing = syncing || syncingTarget !== null;
  const isSyncingAll = syncingTarget === 'all' || (syncing && syncingTarget === null);
  const activeProviders = accounts.filter((a) => a.enabled);
  const linkedCount = contacts.filter(
    (c) => Object.keys(c.links ?? {}).length > 0 || Object.keys(c.source_accounts ?? {}).length > 0,
  ).length;
  const missingPhoneCount = contacts.filter((c) => c.phones.filter((p) => p.number.trim()).length === 0).length;
  const missingEmailCount = contacts.filter((c) => c.emails.filter((e) => e.email.trim()).length === 0).length;
  const noCompanyCount = contacts.filter((c) => !(c.company ?? '').trim()).length;

  const emailCoverage = contacts.length > 0
    ? Math.round(((contacts.length - missingEmailCount) / contacts.length) * 100)
    : 0;
  const phoneCoverage = contacts.length > 0
    ? Math.round(((contacts.length - missingPhoneCount) / contacts.length) * 100)
    : 0;
  const companyCoverage = contacts.length > 0
    ? Math.round(((contacts.length - noCompanyCount) / contacts.length) * 100)
    : 0;

  const totalIssues = duplicateCount + missingPhoneCount + fixCount;

  const hygieneItems = [
    {
      id: 'dupes',
      label: 'Potential Duplicates',
      desc: duplicateCount > 0 ? 'Clusters ready for merge review' : 'No duplicate clusters detected',
      count: duplicateCount,
      icon: GitMerge,
      tone: duplicateCount > 0 ? 'text-rose-700 dark:text-rose-300 bg-rose-50/80 dark:bg-rose-500/15 ring-rose-200/80 dark:ring-rose-500/30' : 'text-slate-400 dark:text-slate-500 bg-slate-50 dark:bg-slate-900/60 ring-slate-200/70 dark:ring-slate-700/70',
      onClick: onOpenDuplicates,
    },
    {
      id: 'fix_cleanup',
      label: 'Fix & Clean Up',
      desc: fixCount > 0 ? 'Duplicate fields, unformatted phones, or empty cards' : 'Phone numbers and fields look clean',
      count: fixCount,
      icon: Wand2,
      tone: fixCount > 0 ? 'text-blue-700 dark:text-blue-300 bg-blue-50/80 dark:bg-blue-500/15 ring-blue-200/80 dark:ring-blue-500/30' : 'text-slate-400 dark:text-slate-500 bg-slate-50 dark:bg-slate-900/60 ring-slate-200/70 dark:ring-slate-700/70',
      onClick: onOpenFixCleanup ?? onOpenDuplicates,
    },
    {
      id: 'missing_email',
      label: 'Missing Email',
      desc: 'No email address saved',
      count: missingEmailCount,
      icon: MailWarning,
      tone: missingEmailCount > 0 ? 'text-amber-700 dark:text-amber-300 bg-amber-50/80 dark:bg-amber-500/15 ring-amber-200/80 dark:ring-amber-500/30' : 'text-slate-400 dark:text-slate-500 bg-slate-50 dark:bg-slate-900/60 ring-slate-200/70 dark:ring-slate-700/70',
      onClick: () => onSelectHygieneFilter('missing_email'),
    },
    {
      id: 'missing_phone',
      label: 'Missing Phone',
      desc: 'No phone number saved',
      count: missingPhoneCount,
      icon: PhoneOff,
      tone: missingPhoneCount > 0 ? 'text-amber-700 dark:text-amber-300 bg-amber-50/80 dark:bg-amber-500/15 ring-amber-200/80 dark:ring-amber-500/30' : 'text-slate-400 dark:text-slate-500 bg-slate-50 dark:bg-slate-900/60 ring-slate-200/70 dark:ring-slate-700/70',
      onClick: () => onSelectHygieneFilter('missing_phone'),
    },
    {
      id: 'no_company',
      label: 'No Company',
      desc: 'Missing organization field',
      count: noCompanyCount,
      icon: Building2,
      tone: noCompanyCount > 0 ? 'text-slate-700 dark:text-slate-300 bg-slate-100 dark:bg-slate-800 ring-slate-200/90 dark:ring-slate-700/80' : 'text-slate-400 dark:text-slate-500 bg-slate-50 dark:bg-slate-900/60 ring-slate-200/70 dark:ring-slate-700/70',
      onClick: () => onSelectHygieneFilter('no_company'),
    },
  ];

  return (
    <div className="flex-1 overflow-y-auto custom-scrollbar p-6 bg-[#F8FAFC] dark:bg-[#0B0F17]">
      <div className="max-w-5xl mx-auto space-y-4">
        {/* Workspace Overview Strip */}
        <section className="rounded-xl border border-slate-200/80 dark:border-slate-800 bg-white dark:bg-[#111827] p-5 flex flex-wrap items-center justify-between gap-4">
          <div className="min-w-[200px] flex-1">
            <div className={kickerCls}>Workspace Overview</div>
            <h2 className="text-xl font-semibold tracking-tight text-slate-900 dark:text-slate-100 mt-1 tabular-nums">
              {contacts.length} {contacts.length === 1 ? 'contact' : 'contacts'}
            </h2>
            <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5 tabular-nums">
              {linkedCount} linked across {activeProviders.length} active {activeProviders.length === 1 ? 'source' : 'sources'}
              {' · '}
              {totalIssues === 0 ? 'All hygiene checks clear' : `${totalIssues} items to review`}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2 min-w-0 max-w-full">
            <button
              type="button"
              onClick={onOpenQuickParse}
              className="inline-flex items-center gap-1.5 h-8 px-3 rounded-lg text-xs font-medium bg-white dark:bg-[#111827] border border-slate-200/80 dark:border-slate-800 text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800/70 hover:border-slate-300/90 dark:hover:border-slate-600 hover:text-slate-900 dark:hover:text-white transition-colors"
            >
              <Sparkles className="w-3.5 h-3.5 text-slate-500 dark:text-slate-400" />
              <span>Quick-Parse</span>
            </button>
            {onAddContact && (
              <button
                type="button"
                onClick={onAddContact}
                className="inline-flex items-center gap-1.5 h-8 px-3 rounded-lg text-xs font-medium bg-white dark:bg-[#111827] border border-slate-200/80 dark:border-slate-800 text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800/70 hover:border-slate-300/90 dark:hover:border-slate-600 hover:text-slate-900 dark:hover:text-white transition-colors"
              >
                <Plus className="w-3.5 h-3.5 text-slate-500 dark:text-slate-400" />
                <span>Add Contact</span>
              </button>
            )}
            {onImportFile && (
              <label className="inline-flex items-center gap-1.5 h-8 px-3 rounded-lg text-xs font-medium bg-white dark:bg-[#111827] border border-slate-200/80 dark:border-slate-800 text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800/70 hover:border-slate-300/90 dark:hover:border-slate-600 hover:text-slate-900 dark:hover:text-white transition-colors cursor-pointer">
                <Upload className="w-3.5 h-3.5 text-slate-500 dark:text-slate-400" />
                <span>Import .vcf/.csv</span>
                <input
                  type="file"
                  accept=".vcf,.vcard,.csv,text/vcard,text/csv"
                  className="hidden"
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    if (file) onImportFile(file);
                    e.target.value = '';
                  }}
                />
              </label>
            )}
            {mode === 'live' ? (
              <button
                type="button"
                onClick={onSyncAll}
                disabled={isAnySyncing}
                className="inline-flex items-center gap-1.5 h-8 px-3.5 rounded-lg text-xs font-medium bg-[#2563EB] text-white hover:bg-blue-700 active:bg-blue-800 disabled:opacity-60 transition-colors"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${isSyncingAll ? 'animate-spin' : ''}`} />
                <span>{isSyncingAll ? 'Syncing...' : 'Sync All Now'}</span>
              </button>
            ) : (
              <button
                type="button"
                onClick={onOpenBridgeSettings}
                className="inline-flex items-center gap-1.5 h-8 px-3.5 rounded-lg text-xs font-medium bg-[#2563EB] text-white hover:bg-blue-700 active:bg-blue-800 transition-colors"
              >
                <RefreshCw className="w-3.5 h-3.5" />
                <span>Connect Bridge</span>
              </button>
            )}
          </div>
        </section>

        {/* Strict 2×2 Grid */}
        <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
          {/* Card 1: Data Hygiene */}
          <section className={cardCls}>
            <div className="flex items-start justify-between gap-3 mb-4">
              <div>
                <div className={kickerCls}>Data Hygiene</div>
                <p className="text-xs text-slate-500 dark:text-slate-400 mt-1">Click any category to filter and clean up records.</p>
              </div>
              <span
                className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-[6px] text-[10px] font-semibold ring-1 ring-inset tabular-nums shrink-0 ${
                  totalIssues === 0
                    ? 'bg-emerald-50/80 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 ring-emerald-200/80 dark:ring-emerald-500/30'
                    : 'bg-amber-50/80 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300 ring-amber-200/80 dark:ring-amber-500/30'
                }`}
              >
                {totalIssues === 0 ? (
                  <>
                    <CheckCircle2 className="w-3 h-3" /> Clean
                  </>
                ) : (
                  `${totalIssues} open`
                )}
              </span>
            </div>
            <div className="space-y-1.5 flex-1">
              {hygieneItems.map((item) => {
                const Icon = item.icon;
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={item.onClick}
                    className="w-full flex items-center justify-between gap-3 px-3 py-2.5 rounded-lg border border-slate-200/70 dark:border-slate-800 bg-slate-50/40 dark:bg-slate-900/40 hover:bg-slate-50 dark:hover:bg-slate-800/70 hover:border-slate-300/80 dark:hover:border-slate-700 transition-colors text-left group"
                  >
                    <div className="flex items-center gap-2.5 min-w-0">
                      <span className={`w-7 h-7 rounded-lg flex items-center justify-center ring-1 ring-inset shrink-0 ${item.tone}`}>
                        <Icon className="w-3.5 h-3.5" />
                      </span>
                      <div className="min-w-0">
                        <div className="text-xs font-medium text-slate-900 dark:text-slate-100 truncate">{item.label}</div>
                        <div className="text-[11px] text-slate-500 dark:text-slate-400 truncate">{item.desc}</div>
                      </div>
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                      <span className={`text-sm font-semibold tabular-nums ${item.count > 0 ? 'text-slate-900 dark:text-slate-100' : 'text-slate-400 dark:text-slate-500'}`}>
                        {item.count}
                      </span>
                      <ArrowRight className="w-3.5 h-3.5 text-slate-400 dark:text-slate-500 group-hover:text-slate-600 dark:group-hover:text-slate-300 transition-colors" />
                    </div>
                  </button>
                );
              })}
            </div>
          </section>

          {/* Card 2: Sync Sources */}
          <section className={cardCls}>
            <div className="flex items-start justify-between gap-3 mb-4">
              <div>
                <div className={kickerCls}>Sync Sources</div>
                <p className="text-xs text-slate-600 dark:text-slate-300 mt-1">
                  {activeProviders.length > 0
                    ? `Syncing with ${activeProviders.length} active ${activeProviders.length === 1 ? 'source' : 'sources'}. Inactive sources are off or disconnected.`
                    : 'No active sources pulling. Connect a source below.'}
                </p>
              </div>
              <button
                type="button"
                onClick={onOpenSyncSources}
                className="text-xs font-medium text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white inline-flex items-center gap-1 transition-colors shrink-0"
              >
                Manage <ArrowRight className="w-3 h-3" />
              </button>
            </div>
            {accounts.length === 0 ? (
              <div className="flex-1 rounded-lg border border-dashed border-slate-200/90 dark:border-slate-700/80 bg-slate-50/50 dark:bg-slate-900/50 p-5 flex flex-col items-center justify-center text-center">
                <div className="w-9 h-9 rounded-lg bg-white dark:bg-[#111827] ring-1 ring-inset ring-slate-200/80 dark:ring-slate-700/80 text-slate-400 dark:text-slate-500 flex items-center justify-center mb-2.5">
                  <Cloud className="w-4 h-4" />
                </div>
                <p className="text-xs font-medium text-slate-800 dark:text-slate-200">
                  {mode === 'live' ? 'All sync sources disconnected' : 'Local Bridge is offline'}
                </p>
                <p className="text-[11px] text-slate-600 dark:text-slate-400 mt-1 mb-3.5 max-w-[260px]">
                  {mode === 'live'
                    ? 'Connect Local macOS Contacts, iCloud, Google, or Microsoft 365 to unify your address book.'
                    : 'Start the ContactsCraft Bridge to sync Local macOS Contacts, iCloud, Google, or Microsoft 365.'}
                </p>
                <button
                  type="button"
                  onClick={mode === 'live' ? onOpenAddSource : onOpenBridgeSettings}
                  className="inline-flex items-center gap-1.5 h-8 px-3 rounded-lg text-xs font-medium bg-white dark:bg-[#111827] border border-slate-200/90 dark:border-slate-700/80 text-slate-800 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800/70 hover:border-slate-300 dark:hover:border-slate-600 transition-colors"
                >
                  {mode === 'live' ? <Plus className="w-3.5 h-3.5" /> : <RefreshCw className="w-3.5 h-3.5" />}
                  <span>{mode === 'live' ? 'Connect a source' : 'Connect Local Bridge'}</span>
                </button>
              </div>
            ) : (
              <div className="space-y-1.5 flex-1">
                {accounts.map((acct) => {
                  const providerKey = acct.type.toLowerCase() as ProviderId;
                  const badge = PROVIDER_BADGE_STYLES[providerKey];
                  const stats = acct.stats;
                  const isActive = acct.enabled && acct.status !== 'paused' && !acct.paused;
                  const hasErr =
                    isActive
                    && (acct.status === 'error'
                      || Boolean(acct.last_error)
                      || acct.credentials_present === false
                      || acct.credentials_expired === true);
                  return (
                    <button
                      key={acct.id}
                      type="button"
                      onClick={onOpenSyncSources}
                      className={`w-full flex items-center justify-between gap-3 px-3 py-2.5 rounded-lg border transition-colors text-left ${
                        isActive
                          ? hasErr
                            ? 'border-rose-200 dark:border-rose-500/30 bg-rose-50/30 dark:bg-rose-500/5 hover:bg-rose-50/60 dark:hover:bg-rose-500/10'
                            : 'border-emerald-200/90 dark:border-emerald-500/30 bg-emerald-50/30 dark:bg-emerald-500/5 hover:bg-emerald-50/60 dark:hover:bg-emerald-500/10'
                          : 'border-slate-200/70 dark:border-slate-800 bg-slate-100/70 dark:bg-slate-900/40 opacity-75 hover:opacity-95'
                      }`}
                    >
                      <div className="flex items-start gap-2.5 min-w-0">
                        <div className="relative mt-0.5 shrink-0">
                          <ProviderIcon provider={providerKey} className={`w-4 h-4 ${isActive ? '' : 'grayscale opacity-60'}`} />
                          <span
                            className={`absolute -bottom-0.5 -right-0.5 w-2 h-2 rounded-full ring-2 ring-white dark:ring-[#111827] ${
                              !isActive ? 'bg-slate-400 dark:bg-slate-600' : hasErr ? 'bg-rose-500' : 'bg-emerald-500'
                            }`}
                          />
                        </div>
                        <div className="min-w-0">
                          <div className={`text-xs font-semibold truncate ${isActive ? 'text-slate-900 dark:text-slate-50' : 'text-slate-600 dark:text-slate-300'}`}>
                            {providerKey === 'macos' ? PROVIDERS.macos.title : acct.name}
                          </div>
                          <div className="text-[11px] text-slate-600 dark:text-slate-300 truncate mt-0.5 tabular-nums">
                            {DIRECTION_LABELS[acct.sync_direction]}
                            {stats ? ` · ${stats.pulled}↓ ${stats.pushed}↑` : ''}
                            {hasErr ? ' · Error' : ''}
                          </div>
                          {providerKey === 'macos' && <BridgedContainerPills containers={acct.bridged_containers} compact />}
                        </div>
                      </div>
                      {!isActive ? (
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-[5px] text-[10px] font-medium bg-slate-200/80 dark:bg-slate-800 text-slate-600 dark:text-slate-400 ring-1 ring-inset ring-slate-300/60 dark:ring-slate-700/80 shrink-0">
                          <PauseCircle className="w-2.5 h-2.5" /> Off
                        </span>
                      ) : badge ? (
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-[5px] text-[10px] font-semibold bg-emerald-100/80 dark:bg-emerald-500/20 text-emerald-800 dark:text-emerald-300 ring-1 ring-inset ring-emerald-200 dark:ring-emerald-500/30 shrink-0">
                          <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
                          Syncing
                        </span>
                      ) : (
                        <span className="inline-flex items-center px-1.5 py-0.5 rounded-[5px] text-[10px] font-medium bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 ring-1 ring-inset ring-slate-200/80 dark:ring-slate-700/80 shrink-0">
                          {acct.type}
                        </span>
                      )}
                    </button>
                  );
                })}

                {ALL_PROVIDERS.filter((pid) => !accounts.some((a) => a.type.toLowerCase() === pid)).map((pid) => {
                  const blockMsg = getProviderExclusivityMessage(pid, accounts);
                  return (
                    <button
                      key={pid}
                      type="button"
                      onClick={onOpenSyncSources}
                      className="w-full flex items-center justify-between gap-3 px-3 py-2 rounded-lg border border-slate-200/70 dark:border-slate-800/80 bg-slate-100/75 dark:bg-slate-900/45 opacity-75 hover:opacity-100 transition-opacity text-left"
                    >
                      <div className="flex items-center gap-2.5 min-w-0">
                        <ProviderIcon provider={pid} className="w-4 h-4 grayscale opacity-55 shrink-0" />
                        <div className="min-w-0">
                          <div className="text-xs font-medium text-slate-600 dark:text-slate-400 truncate">
                            {PROVIDERS[pid].shortLabel}
                          </div>
                          {blockMsg && (
                            <div className="text-[10px] text-slate-500 dark:text-slate-500 truncate">
                              Synced via Local macOS Contacts
                            </div>
                          )}
                        </div>
                      </div>
                      <span className="inline-flex items-center px-2 py-0.5 rounded-[5px] text-[10px] font-medium bg-slate-200/80 dark:bg-slate-800 text-slate-600 dark:text-slate-400 ring-1 ring-inset ring-slate-300/60 dark:ring-slate-700/80 shrink-0">
                        {blockMsg ? 'Handled via macOS' : 'Disconnected'}
                      </span>
                    </button>
                  );
                })}
                <button
                  type="button"
                  onClick={onOpenAddSource}
                  className="w-full flex items-center justify-center gap-1.5 h-8 rounded-lg border border-dashed border-slate-200/90 dark:border-slate-700/80 text-xs font-medium text-slate-500 dark:text-slate-400 hover:border-slate-300 dark:hover:border-slate-600 hover:text-slate-800 dark:hover:text-slate-100 hover:bg-slate-50/60 dark:hover:bg-slate-800/60 transition-colors mt-1"
                >
                  <Plus className="w-3.5 h-3.5" />
                  <span>Add another source</span>
                </button>
              </div>
            )}
          </section>

          {/* Card 3: Record Completeness */}
          <section className={cardCls}>
            <div className="flex items-start justify-between gap-3 mb-4">
              <div>
                <div className={kickerCls}>Record Completeness</div>
                <p className="text-xs text-slate-500 dark:text-slate-400 mt-1">Profile field coverage across your contact hub.</p>
              </div>
              <span className="text-[11px] font-medium text-slate-400 dark:text-slate-500 tabular-nums shrink-0">
                {contacts.length} total
              </span>
            </div>
            {contacts.length === 0 ? (
              <div className="flex-1 rounded-lg border border-dashed border-slate-200/90 dark:border-slate-700/80 bg-slate-50/50 dark:bg-slate-900/50 p-6 flex flex-col items-center justify-center text-center">
                <p className="text-xs font-medium text-slate-700 dark:text-slate-300">No contacts yet</p>
                <p className="text-[11px] text-slate-500 dark:text-slate-400 mt-1 mb-3.5 max-w-[220px]">
                  Create your first contact or paste an email signature to get started.
                </p>
                <button
                  type="button"
                  onClick={onOpenQuickParse}
                  className="inline-flex items-center gap-1.5 h-8 px-3 rounded-lg text-xs font-medium bg-white dark:bg-[#111827] border border-slate-200/90 dark:border-slate-700/80 text-slate-800 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800/70 hover:border-slate-300 dark:hover:border-slate-600 transition-colors"
                >
                  <Sparkles className="w-3.5 h-3.5 text-slate-500 dark:text-slate-400" />
                  <span>Open Quick-Parse</span>
                </button>
              </div>
            ) : (
              <div className="space-y-4 flex-1 flex flex-col justify-center">
                {[
                  { label: 'Email address', pct: emailCoverage, count: contacts.length - missingEmailCount },
                  { label: 'Phone number', pct: phoneCoverage, count: contacts.length - missingPhoneCount },
                  { label: 'Company', pct: companyCoverage, count: contacts.length - noCompanyCount },
                ].map((row) => (
                  <div key={row.label} className="space-y-1.5">
                    <div className="flex items-center justify-between text-xs">
                      <span className="font-medium text-slate-700 dark:text-slate-300">{row.label}</span>
                      <span className="text-slate-500 dark:text-slate-400 tabular-nums">
                        <span className="font-semibold text-slate-900 dark:text-slate-100">{row.pct}%</span>
                        <span className="text-slate-400 dark:text-slate-500"> ({row.count}/{contacts.length})</span>
                      </span>
                    </div>
                    <div className="h-1.5 w-full rounded-full bg-slate-100 dark:bg-slate-800 overflow-hidden">
                      <div
                        className="h-full rounded-full bg-slate-800 dark:bg-slate-200 transition-all duration-300"
                        style={{ width: `${row.pct}%` }}
                      />
                    </div>
                  </div>
                ))}
              </div>
            )}
          </section>

          {/* Card 4: Recent Activity */}
          <section className={cardCls}>
            <div className="flex items-center justify-between gap-2 mb-4">
              <div>
                <div className={kickerCls}>Recent Activity</div>
                <p className="text-xs text-slate-500 dark:text-slate-400 mt-1">Latest sync, import, and edit events.</p>
              </div>
              <Activity className="w-3.5 h-3.5 text-slate-400 dark:text-slate-500 shrink-0" />
            </div>
            {activity.length === 0 ? (
              <div className="flex-1 rounded-lg border border-dashed border-slate-200/90 dark:border-slate-700/80 bg-slate-50/50 dark:bg-slate-900/50 p-6 flex flex-col items-center justify-center text-center">
                <p className="text-xs font-medium text-slate-700 dark:text-slate-300">No activity recorded yet</p>
                <p className="text-[11px] text-slate-500 dark:text-slate-400 mt-1 max-w-[220px]">
                  Run a sync or edit a contact to populate the timeline.
                </p>
              </div>
            ) : (
              <ul className="divide-y divide-slate-100 dark:divide-slate-800/80 flex-1 overflow-y-auto custom-scrollbar max-h-52">
                {activity.slice(0, 6).map((evt) => (
                  <li key={evt.id} className="py-2 flex items-start justify-between gap-3 first:pt-0 last:pb-0">
                    <div className="min-w-0">
                      <span className="text-xs font-medium text-slate-800 dark:text-slate-200">{evt.action}</span>
                      <p className="text-[11px] text-slate-500 dark:text-slate-400 leading-relaxed truncate">{evt.detail}</p>
                    </div>
                    <span className="text-[11px] text-slate-400 dark:text-slate-500 whitespace-nowrap tabular-nums shrink-0 mt-0.5">
                      {formatRelTime(evt.timestamp)}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      </div>
    </div>
  );
};
