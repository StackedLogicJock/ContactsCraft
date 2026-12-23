import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertCircle, Check, Copy, Download, FileText, Loader2, RefreshCw, ShieldCheck,
} from 'lucide-react';
import { getSyncLogs } from '../api';
import { AuditCategory, SyncLogEntry } from '../types';
import { ActivityLogItem } from './ActivityLogItem';

type ActivityFilter = 'all' | 'merge' | 'sync' | 'details';

interface SyncActivityLogPanelProps {
  refreshKey?: number;
  standalone?: boolean;
  onSelectContactById?: (contactId: string) => void;
  onNotify: (msg: string) => void;
}

const inferCategory = (entry: SyncLogEntry): AuditCategory => {
  if (entry.category === 'sync' || entry.category === 'merge' || entry.category === 'details' || entry.category === 'backup') {
    return entry.category;
  }
  const act = (entry.action || '').toLowerCase();
  if (act === 'merge') return 'merge';
  if (act === 'backup' || act === 'restore') return 'backup';
  if (act === 'edit' || act === 'photo' || act === 'avatar' || act === 'details' || act === 'group') return 'details';
  return 'sync';
};

const dateGroupLabel = (iso: string): string => {
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return 'Other';
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const target = new Date(dt.getFullYear(), dt.getMonth(), dt.getDate()).getTime();
  const diffDays = Math.round((today - target) / 86400000);
  if (diffDays === 0) return 'Today';
  if (diffDays === 1) return 'Yesterday';
  return dt.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
};

const formatDiagnosticsText = (entries: SyncLogEntry[], filter: ActivityFilter): string => {
  const header = [
    `ContactsCraft Sync & Audit Diagnostics (${new Date().toISOString()})`,
    `Filter: ${filter.toUpperCase()} | Entries: ${entries.length} | Tokens & Secrets Redacted`,
    '---',
  ];
  const body = entries.map((e) => {
    const base = `${e.timestamp} [${e.level}] [${inferCategory(e)}] [${e.provider}] (${e.action}) ${e.message}`;
    const diffs = (e.field_changes ?? []).map(
      (fc) => `    diff: ${fc.contact_name} · ${fc.field}: ${fc.old_value || '(empty)'} -> ${fc.new_value || '(empty)'}`,
    );
    return diffs.length ? [base, ...diffs].join('\n') : base;
  });
  return [...header, ...(body.length ? body : ['(no log entries)'])].join('\n');
};

export const SyncActivityLogPanel: React.FC<SyncActivityLogPanelProps> = ({
  refreshKey = 0, onSelectContactById, onNotify,
}) => {
  const [filter, setFilter] = useState<ActivityFilter>('all');
  const [logs, setLogs] = useState<SyncLogEntry[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const fetchLogs = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const entries = await getSyncLogs(200);
      setLogs(Array.isArray(entries) ? entries : []);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : 'Unable to load sync logs');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void fetchLogs();
  }, [refreshKey, fetchLogs]);

  const counts = useMemo(() => {
    const c = { all: logs.length, merge: 0, sync: 0, details: 0 };
    for (const e of logs) {
      const cat = inferCategory(e);
      if (cat === 'merge') c.merge += 1;
      else if (cat === 'details') c.details += 1;
      else c.sync += 1;
    }
    return c;
  }, [logs]);

  const filteredLogs = useMemo(() => (
    filter === 'all'
      ? logs
      : logs.filter((e) => {
          const cat = inferCategory(e);
          return filter === 'sync' ? (cat === 'sync' || cat === 'backup') : cat === filter;
        })
  ), [logs, filter]);

  const groupedLogs = useMemo(() => {
    const groups: Array<{ label: string; items: SyncLogEntry[] }> = [];
    const byLabel = new Map<string, SyncLogEntry[]>();
    for (const entry of filteredLogs) {
      const label = dateGroupLabel(entry.timestamp);
      let bucket = byLabel.get(label);
      if (!bucket) {
        bucket = [];
        byLabel.set(label, bucket);
        groups.push({ label, items: bucket });
      }
      bucket.push(entry);
    }
    return groups;
  }, [filteredLogs]);

  const handleCopyDiagnostics = async () => {
    try {
      await navigator.clipboard.writeText(formatDiagnosticsText(filteredLogs, filter));
      setCopied(true);
      onNotify('Copied sync diagnostics to clipboard');
      setTimeout(() => setCopied(false), 2000);
    } catch {
      onNotify('Clipboard access denied by browser');
    }
  };

  const handleExportDiagnostics = () => {
    const text = formatDiagnosticsText(filteredLogs, filter);
    const stamp = new Date().toISOString().slice(0, 10);
    const blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `contactscraft-diagnostics-${stamp}.txt`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    onNotify(`Exported ${filteredLogs.length} diagnostics ${filteredLogs.length === 1 ? 'entry' : 'entries'}`);
  };

  const pills: Array<{ id: ActivityFilter; label: string; count: number }> = [
    { id: 'all', label: 'All', count: counts.all },
    { id: 'merge', label: 'Merges', count: counts.merge },
    { id: 'sync', label: 'Sync', count: counts.sync },
    { id: 'details', label: 'Details', count: counts.details },
  ];

  return (
    <div className="bg-white dark:bg-[#111827] rounded-2xl border border-slate-200 dark:border-slate-700/80 shadow-sm overflow-hidden">
      <div className="px-5 py-3.5 border-b border-slate-200/80 dark:border-slate-800 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0">
          <div className="w-8 h-8 rounded-xl bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 flex items-center justify-center shrink-0">
            <FileText className="w-4 h-4" />
          </div>
          <div className="flex items-center gap-2 flex-wrap min-w-0">
            <span className="text-sm font-bold text-slate-900 dark:text-slate-100">Recent Sync &amp; Audit Log</span>
            <span className="inline-flex items-center gap-1 text-[10px] font-semibold px-2 py-0.5 rounded-full bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-500/30">
              <ShieldCheck className="w-3 h-3" /> Secrets Redacted
            </span>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => void fetchLogs()}
            disabled={loading}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 dark:border-slate-700/80 text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800/70 disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} /> Refresh
          </button>
          <button
            type="button"
            onClick={() => void handleCopyDiagnostics()}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 dark:border-slate-700/80 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800"
          >
            {copied ? <Check className="w-3.5 h-3.5 text-emerald-500" /> : <Copy className="w-3.5 h-3.5" />}
            {copied ? 'Copied' : 'Copy'}
          </button>
          <button
            type="button"
            onClick={handleExportDiagnostics}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 dark:border-slate-700/80 bg-slate-50 dark:bg-slate-800/70 text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800"
          >
            <Download className="w-3.5 h-3.5" />
            Export Diagnostics
          </button>
        </div>
      </div>

      <div className="p-5 space-y-3">
        <div className="inline-flex items-center gap-1 p-1 rounded-xl bg-slate-100 dark:bg-slate-900/70 border border-slate-200 dark:border-slate-800">
          {pills.map((pill) => {
            const active = filter === pill.id;
            return (
              <button
                key={pill.id}
                type="button"
                onClick={() => setFilter(pill.id)}
                className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-lg text-xs font-semibold transition-colors ${
                  active ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 shadow-sm' : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200'
                }`}
              >
                <span>{pill.label}</span>
                <span className={`text-[10px] tabular-nums px-1.5 py-0.5 rounded-full leading-none ${active ? 'bg-slate-100 dark:bg-slate-700 text-slate-700 dark:text-slate-200' : 'text-slate-400 dark:text-slate-500'}`}>
                  {pill.count}
                </span>
              </button>
            );
          })}
        </div>

        {loadError && (
          <div className="text-xs text-rose-700 dark:text-rose-300 bg-rose-50 dark:bg-rose-500/15 border border-rose-200 dark:border-rose-500/30 rounded-xl px-3 py-2 flex items-center gap-2">
            <AlertCircle className="w-4 h-4 shrink-0" /><span>{loadError}</span>
          </div>
        )}

        {loading && logs.length === 0 ? (
          <div className="py-10 flex items-center justify-center gap-2 text-xs text-slate-500 dark:text-slate-400">
            <Loader2 className="w-4 h-4 animate-spin" /> Loading audit log...
          </div>
        ) : groupedLogs.length === 0 ? (
          <div className="py-10 text-center text-xs text-slate-500 dark:text-slate-400 bg-slate-50/70 dark:bg-slate-900/40 rounded-xl border border-dashed border-slate-200 dark:border-slate-800">
            No matching sync or contact activity recorded yet.
          </div>
        ) : (
          <div className="max-h-[calc(100vh-260px)] overflow-y-auto custom-scrollbar space-y-3">
            {groupedLogs.map((group) => (
              <div key={group.label} className="rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/50 dark:bg-slate-950/40 overflow-hidden">
                <div className="px-3.5 py-1.5 bg-slate-100/80 dark:bg-slate-900/80 border-b border-slate-200/80 dark:border-slate-800 flex items-center justify-between">
                  <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400">{group.label}</span>
                  <span className="text-[10px] font-medium text-slate-400 dark:text-slate-500 tabular-nums">
                    {group.items.length} {group.items.length === 1 ? 'event' : 'events'}
                  </span>
                </div>
                <div className="divide-y divide-slate-100 dark:divide-slate-800/80">
                  {group.items.map((entry, idx) => (
                    <ActivityLogItem key={`${entry.timestamp}-${entry.action}-${idx}`} entry={entry} onSelectContactById={onSelectContactById} />
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};
