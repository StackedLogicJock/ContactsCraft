import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertCircle, AlertTriangle, Check, ChevronDown, ChevronRight,
  Copy, FileText, Info, Loader2, RefreshCw, ShieldCheck,
} from 'lucide-react';
import { getSyncLogs } from '../api';
import { SyncLogEntry, SyncLogLevel } from '../types';

interface SyncActivityLogPanelProps {
  refreshKey?: number;
  onNotify: (msg: string) => void;
}

const LEVEL_STYLES: Record<SyncLogLevel, { badge: string; Icon: React.FC<{ className?: string }> }> = {
  INFO: {
    badge: 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 border-slate-200 dark:border-slate-700',
    Icon: Info,
  },
  WARN: {
    badge: 'bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-500/30',
    Icon: AlertTriangle,
  },
  ERROR: {
    badge: 'bg-rose-50 dark:bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-200 dark:border-rose-500/30',
    Icon: AlertCircle,
  },
};

const PROVIDER_BADGE: Record<string, string> = {
  icloud: 'bg-sky-50 dark:bg-sky-500/15 text-sky-700 dark:text-sky-300',
  google: 'bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300',
  m365: 'bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300',
  macos: 'bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300',
  system: 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300',
};

const formatTimestamp = (iso: string): string => {
  try {
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso;
    return dt.toLocaleString(undefined, {
      month: 'short',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });
  } catch {
    return iso;
  }
};

export const SyncActivityLogPanel: React.FC<SyncActivityLogPanelProps> = ({ refreshKey = 0, onNotify }) => {
  const [expanded, setExpanded] = useState(false);
  const [filter, setFilter] = useState<'all' | 'errors'>('all');
  const [logs, setLogs] = useState<SyncLogEntry[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const fetchLogs = useCallback(async (activeFilter: 'all' | 'errors' = filter) => {
    setLoading(true);
    setLoadError(null);
    try {
      const levelParam = activeFilter === 'errors' ? 'ERROR' : undefined;
      const entries = await getSyncLogs(100, levelParam);
      setLogs(Array.isArray(entries) ? entries : []);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : 'Unable to load sync logs');
    } finally {
      setLoading(false);
    }
  }, [filter]);

  useEffect(() => {
    if (expanded) {
      void fetchLogs(filter);
    }
  }, [expanded, filter, refreshKey, fetchLogs]);

  const handleCopyDiagnostics = async () => {
    const header = [
      `ContactsCraft Sync Diagnostics (${new Date().toISOString()})`,
      `Filter: ${filter.toUpperCase()} | Entries: ${logs.length} | PII & Secrets Redacted`,
      '---',
    ];
    const body = logs.map((entry) =>
      `${entry.timestamp} [${entry.level}] [${entry.provider}] (${entry.action}) ${entry.message}`,
    );
    const payload = [...header, ...(body.length > 0 ? body : ['(no log entries)'])].join('\n');
    try {
      await navigator.clipboard.writeText(payload);
      setCopied(true);
      onNotify('Copied PII-safe sync diagnostics to clipboard');
      setTimeout(() => setCopied(false), 2000);
    } catch {
      onNotify('Clipboard access denied by browser');
    }
  };

  return (
    <div className="bg-white dark:bg-[#111827] rounded-2xl border border-slate-200 dark:border-slate-700/80 shadow-sm overflow-hidden">
      <button
        type="button"
        onClick={() => setExpanded((prev) => !prev)}
        className="w-full flex items-center justify-between gap-3 px-5 py-4 text-left hover:bg-slate-50/70 dark:hover:bg-slate-800/40 transition-colors"
      >
        <div className="flex items-center gap-3 min-w-0">
          <div className="w-9 h-9 rounded-xl bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 flex items-center justify-center shrink-0">
            <FileText className="w-4 h-4" />
          </div>
          <div className="min-w-0">
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-sm font-bold text-slate-900 dark:text-slate-100">
                Recent Sync &amp; Audit Log
              </span>
              <span className="inline-flex items-center gap-1 text-[10px] font-semibold px-2 py-0.5 rounded-full bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-500/30">
                <ShieldCheck className="w-3 h-3" /> PII-Safe
              </span>
            </div>
            <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
              Rotating local sync, OAuth, conflict, and backup audit trail (tokens &amp; secrets redacted).
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2 shrink-0 text-slate-500 dark:text-slate-400">
          {expanded && logs.length > 0 && (
            <span className="text-[11px] font-medium px-2 py-0.5 rounded-full bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300">
              {logs.length}
            </span>
          )}
          {expanded ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
        </div>
      </button>

      {expanded && (
        <div className="border-t border-slate-200 dark:border-slate-800 px-5 py-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="inline-flex items-center gap-1 p-1 rounded-xl bg-slate-100 dark:bg-slate-900/70 border border-slate-200 dark:border-slate-800">
              {(['all', 'errors'] as const).map((pill) => {
                const active = filter === pill;
                return (
                  <button
                    key={pill}
                    type="button"
                    onClick={() => setFilter(pill)}
                    className={`px-3 py-1 rounded-lg text-xs font-semibold transition-colors ${
                      active
                        ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 shadow-sm'
                        : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200'
                    }`}
                  >
                    {pill === 'all' ? 'All' : 'Errors'}
                  </button>
                );
              })}
            </div>

            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => void fetchLogs(filter)}
                disabled={loading}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 dark:border-slate-700/80 text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800/70 disabled:opacity-50"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
                Refresh
              </button>
              <button
                type="button"
                onClick={() => void handleCopyDiagnostics()}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 dark:border-slate-700/80 bg-slate-50 dark:bg-slate-800/70 text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800"
              >
                {copied ? <Check className="w-3.5 h-3.5 text-emerald-500" /> : <Copy className="w-3.5 h-3.5" />}
                {copied ? 'Copied' : 'Copy Diagnostics'}
              </button>
            </div>
          </div>

          {loadError && (
            <div className="text-xs text-rose-700 dark:text-rose-300 bg-rose-50 dark:bg-rose-500/15 border border-rose-200 dark:border-rose-500/30 rounded-xl px-3 py-2 flex items-center gap-2">
              <AlertCircle className="w-4 h-4 shrink-0" />
              <span>{loadError}</span>
            </div>
          )}

          {loading && logs.length === 0 ? (
            <div className="py-8 flex items-center justify-center gap-2 text-xs text-slate-500 dark:text-slate-400">
              <Loader2 className="w-4 h-4 animate-spin" /> Loading audit log...
            </div>
          ) : logs.length === 0 ? (
            <div className="py-8 text-center text-xs text-slate-500 dark:text-slate-400 bg-slate-50/70 dark:bg-slate-900/40 rounded-xl border border-dashed border-slate-200 dark:border-slate-800">
              {filter === 'errors' ? 'No error entries recorded.' : 'No sync or audit events recorded yet.'}
            </div>
          ) : (
            <div className="max-h-72 overflow-y-auto custom-scrollbar divide-y divide-slate-100 dark:divide-slate-800/80 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/50 dark:bg-slate-950/40">
              {logs.map((entry, idx) => {
                const lvl = LEVEL_STYLES[entry.level] ?? LEVEL_STYLES.INFO;
                const LvlIcon = lvl.Icon;
                const provCls = PROVIDER_BADGE[entry.provider] ?? PROVIDER_BADGE.system;
                return (
                  <div key={`${entry.timestamp}-${idx}`} className="px-3.5 py-2.5 flex flex-wrap items-start gap-2 text-xs">
                    <span className="font-mono text-[11px] text-slate-400 dark:text-slate-500 shrink-0 pt-0.5">
                      {formatTimestamp(entry.timestamp)}
                    </span>
                    <span className={`inline-flex items-center gap-1 text-[10px] font-bold uppercase px-1.5 py-0.5 rounded border shrink-0 ${lvl.badge}`}>
                      <LvlIcon className="w-3 h-3" /> {entry.level}
                    </span>
                    <span className={`text-[10px] font-semibold uppercase px-1.5 py-0.5 rounded shrink-0 ${provCls}`}>
                      {entry.provider}
                    </span>
                    <span className="font-mono text-[10px] text-slate-500 dark:text-slate-400 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 px-1.5 py-0.5 rounded shrink-0">
                      {entry.action}
                    </span>
                    <span className="text-slate-700 dark:text-slate-200 break-words min-w-0 flex-1">
                      {entry.message}
                    </span>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
};
