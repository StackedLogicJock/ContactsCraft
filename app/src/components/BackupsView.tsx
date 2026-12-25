import React, { useCallback, useEffect, useState } from 'react';
import {
  Archive, Building2, Camera, Cloud, Download, Globe, Layers, Loader2, RefreshCw, RotateCcw, Shield, Trash2,
} from 'lucide-react';
import { createBackup, deleteBackup, getBackups, getBackupSettings, updateBackupSettings } from '../api';
import { BackupEntry, BackupProvider, BackupReason, BackupSettings, CanonicalContact, RestoreBackupResponse } from '../types';
import { RestoreBackupModal } from './RestoreBackupModal';

interface BackupsViewProps {
  contacts: CanonicalContact[];
  onRefreshAll: () => Promise<void>;
  onNotify: (message: string) => void;
}

type FilterTab = 'all' | BackupProvider;

const SOURCES: Array<{ id: BackupProvider; label: string; short: string; Icon: React.FC<{ className?: string }>; cls: string }> = [
  { id: 'unified', label: 'All / Unified', short: 'Unified', Icon: Layers, cls: 'bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 border-slate-200 dark:border-slate-700/80' },
  { id: 'icloud', label: 'iCloud Contacts', short: 'iCloud', Icon: Cloud, cls: 'bg-sky-50 dark:bg-sky-500/15 text-sky-700 dark:text-sky-300 border-sky-200 dark:border-sky-500/30' },
  { id: 'google', label: 'Google Contacts', short: 'Google', Icon: Globe, cls: 'bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-500/30' },
  { id: 'm365', label: 'Outlook / Microsoft 365', short: 'Microsoft 365', Icon: Building2, cls: 'bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300 border-indigo-200 dark:border-indigo-500/30' },
];

const TABS: Array<{ id: FilterTab; label: string }> = [
  { id: 'all', label: 'All' }, { id: 'icloud', label: 'iCloud' }, { id: 'google', label: 'Google' },
  { id: 'm365', label: 'Microsoft 365' }, { id: 'unified', label: 'Unified' },
];

const REASON_META: Record<BackupReason, { label: string; cls: string }> = {
  pre_sync: { label: 'Pre-Sync', cls: 'bg-sky-50 dark:bg-sky-500/15 text-sky-700 dark:text-sky-300 border-sky-200 dark:border-sky-500/30' },
  pre_merge: { label: 'Pre-Merge', cls: 'bg-violet-50 dark:bg-violet-500/15 text-violet-700 dark:text-violet-300 border-violet-200 dark:border-violet-500/30' },
  pre_import: { label: 'Pre-Import', cls: 'bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-500/30' },
  manual: { label: 'Manual', cls: 'bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 border-slate-200 dark:border-slate-700/80' },
};

const fmtSize = (b: number) => (b < 1024 ? `${b} B` : b < 1048576 ? `${(b / 1024).toFixed(1)} KB` : `${(b / 1048576).toFixed(2)} MB`);
const fmtTime = (iso: string) => { const d = new Date(iso); return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(); };

const downloadSnapshotVcf = (entry: BackupEntry, contacts: CanonicalContact[]) => {
  const scoped = entry.provider === 'unified' ? contacts
    : contacts.filter((c) => Boolean(c.source_accounts?.[entry.provider] || c.links?.[entry.provider]));
  const cards = (scoped.length ? scoped : contacts).map((c) => [
    'BEGIN:VCARD', 'VERSION:3.0', `FN:${`${c.first_name} ${c.last_name}`.trim() || 'Contact'}`, `N:${c.last_name};${c.first_name};;;`,
    ...(c.company ? [`ORG:${c.company}`] : []),
    ...c.emails.map((e) => `EMAIL;TYPE=${(e.label || 'WORK').toUpperCase()}:${e.email}`),
    ...c.phones.map((p) => `TEL;TYPE=${(p.label || 'CELL').toUpperCase()}:${p.number}`), 'END:VCARD',
  ].join('\r\n')).join('\r\n');
  const url = URL.createObjectURL(new Blob([cards || 'BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Empty Snapshot\r\nEND:VCARD\r\n'], { type: 'text/vcard;charset=utf-8' }));
  const a = document.createElement('a'); a.href = url; a.download = entry.filename; a.click(); URL.revokeObjectURL(url);
};

export const BackupsView: React.FC<BackupsViewProps> = ({ contacts, onRefreshAll, onNotify }) => {
  const [backups, setBackups] = useState<BackupEntry[]>([]);
  const [settings, setSettings] = useState<BackupSettings>({ retention_count: 30, auto_backup_before_sync: true, backup_dir: '~/Backups/Contacts' });
  const [retentionDraft, setRetentionDraft] = useState('30');
  const [activeTab, setActiveTab] = useState<FilterTab>('all');
  const [loading, setLoading] = useState(true);
  const [busyProvider, setBusyProvider] = useState<BackupProvider | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [savingSettings, setSavingSettings] = useState(false);
  const [restoreTarget, setRestoreTarget] = useState<BackupEntry | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [list, cfg] = await Promise.all([getBackups(), getBackupSettings()]);
      setBackups(list); setSettings(cfg); setRetentionDraft(String(cfg.retention_count));
    } catch (err) { onNotify(err instanceof Error ? err.message : 'Failed to load backups.'); }
    finally { setLoading(false); }
  }, [onNotify]);

  useEffect(() => { loadData(); }, [loadData]);

  const handleCreate = async (provider: BackupProvider) => {
    setBusyProvider(provider);
    try {
      const entry = await createBackup(provider, 'manual');
      await Promise.all([loadData(), onRefreshAll()]);
      onNotify(`Saved ${entry.provider} snapshot (${entry.contact_count} contacts)`);
    } catch (err) { onNotify(err instanceof Error ? err.message : 'Backup failed.'); }
    finally { setBusyProvider(null); }
  };

  const handleDelete = async (entry: BackupEntry) => {
    setDeletingId(entry.id);
    try {
      await deleteBackup(entry.provider, entry.filename);
      await Promise.all([loadData(), onRefreshAll()]);
      onNotify(`Deleted ${entry.filename}`);
    } catch (err) { onNotify(err instanceof Error ? err.message : 'Delete failed.'); }
    finally { setDeletingId(null); }
  };

  const saveRetention = async (next: BackupSettings) => {
    setSavingSettings(true);
    try {
      const saved = await updateBackupSettings(next);
      setSettings(saved); setRetentionDraft(String(saved.retention_count));
      await loadData(); onNotify('Backup retention settings saved');
    } catch (err) { onNotify(err instanceof Error ? err.message : 'Could not update settings.'); }
    finally { setSavingSettings(false); }
  };

  const handleRestored = async (res: RestoreBackupResponse) => {
    await Promise.all([loadData(), onRefreshAll()]);
    onNotify(`Restored ${res.restored_count} contacts (${res.mode === 'local_only' ? 'local only, outbound paused' : 'pushed to cloud'})`);
  };

  const filtered = activeTab === 'all' ? backups : backups.filter((b) => b.provider === activeTab);
  const sourceMeta = (p: BackupProvider) => SOURCES.find((s) => s.id === p) ?? SOURCES[0];

  return (
    <main className="flex-1 overflow-y-auto bg-slate-50/70 dark:bg-slate-900/60 p-6 custom-scrollbar">
      <div className="max-w-5xl mx-auto space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-bold text-slate-900 dark:text-slate-100 flex items-center gap-2"><Archive className="w-5 h-5 text-blue-600 dark:text-blue-400" /> Backups &amp; Snapshots</h1>
            <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">Snapshot and safely restore iCloud, Google, Microsoft 365, or Unified contacts independently.</p>
          </div>
          <button type="button" onClick={loadData} disabled={loading} className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-white dark:bg-[#111827] border border-slate-200 dark:border-slate-700/80 text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 transition">
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} /> Refresh
          </button>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
          {SOURCES.map(({ id, label, Icon, cls }) => {
            const latest = backups.find((b) => b.provider === id);
            const liveCount = id === 'unified' ? contacts.length : contacts.filter((c) => Boolean(c.source_accounts?.[id] || c.links?.[id])).length;
            const busy = busyProvider === id;
            return (
              <div key={id} className="rounded-xl bg-white dark:bg-[#111827] border border-slate-200 dark:border-slate-700/80 p-4 flex flex-col justify-between gap-3 shadow-sm">
                <div className="space-y-2">
                  <span className={`inline-flex items-center gap-1.5 px-2 py-1 rounded-lg text-xs font-bold border ${cls}`}><Icon className="w-3.5 h-3.5" /> {label}</span>
                  <div className="text-xs text-slate-600 dark:text-slate-400">
                    <div className="font-semibold text-slate-900 dark:text-slate-100">{latest ? latest.contact_count : liveCount} contacts</div>
                    <div className="text-[11px] text-slate-400 dark:text-slate-500 mt-0.5">{latest ? `Latest: ${fmtTime(latest.created_at)}` : 'No snapshots yet'}</div>
                  </div>
                </div>
                <button type="button" onClick={() => handleCreate(id)} disabled={busy} className="w-full inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-60 transition">
                  {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Camera className="w-3.5 h-3.5" />}
                  {busy ? 'Snapshotting...' : 'Backup Now'}
                </button>
              </div>
            );
          })}
        </div>

        <div className="rounded-xl bg-white dark:bg-[#111827] border border-slate-200 dark:border-slate-700/80 px-4 py-3 flex flex-wrap items-center justify-between gap-4 shadow-sm">
          <div className="flex items-center gap-2.5 text-xs">
            <Shield className="w-4 h-4 text-emerald-600 dark:text-emerald-400 shrink-0" />
            <label className="flex items-center gap-2 font-semibold text-slate-800 dark:text-slate-200 cursor-pointer">
              <input type="checkbox" checked={settings.auto_backup_before_sync} disabled={savingSettings}
                onChange={(e) => saveRetention({ ...settings, auto_backup_before_sync: e.target.checked })} className="accent-blue-600 rounded" />
              Auto-backup before every sync
            </label>
            <span className="hidden md:inline text-[11px] text-slate-400 dark:text-slate-500 font-mono">{settings.backup_dir}</span>
          </div>
          <form onSubmit={(e) => { e.preventDefault(); saveRetention({ ...settings, retention_count: Math.max(1, Number(retentionDraft) || 30) }); }} className="flex items-center gap-2 text-xs">
            <span className="text-slate-600 dark:text-slate-400 font-medium">Keep max</span>
            <input type="number" min={1} max={500} value={retentionDraft} onChange={(e) => setRetentionDraft(e.target.value)}
              className="w-16 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700/80 bg-white dark:bg-slate-900 text-xs font-semibold text-slate-900 dark:text-slate-100 focus:outline-none focus:ring-2 focus:ring-blue-500/30" />
            <span className="text-slate-600 dark:text-slate-400">snapshots / provider</span>
            <button type="submit" disabled={savingSettings} className="px-2.5 py-1 rounded-lg text-xs font-semibold bg-slate-900 text-white hover:bg-slate-800 dark:bg-slate-100 dark:text-slate-900 dark:hover:bg-white disabled:opacity-60 transition">Save</button>
          </form>
        </div>

        <div className="rounded-xl bg-white dark:bg-[#111827] border border-slate-200 dark:border-slate-700/80 shadow-sm overflow-hidden">
          <div className="px-4 py-3 border-b border-slate-200 dark:border-slate-700/80 flex flex-wrap items-center justify-between gap-2 bg-slate-50/60 dark:bg-slate-900/50">
            <div className="flex flex-wrap items-center gap-1">
              {TABS.map((t) => {
                const count = t.id === 'all' ? backups.length : backups.filter((b) => b.provider === t.id).length;
                const active = activeTab === t.id;
                return (
                  <button key={t.id} type="button" onClick={() => setActiveTab(t.id)}
                    className={`px-2.5 py-1 rounded-lg text-xs font-semibold transition ${active ? 'bg-blue-600 text-white' : 'text-slate-600 dark:text-slate-400 hover:bg-slate-200/70 dark:hover:bg-slate-700/70'}`}>
                    {t.label} <span className={`ml-1 text-[10px] ${active ? 'text-blue-100' : 'text-slate-400 dark:text-slate-500'}`}>{count}</span>
                  </button>
                );
              })}
            </div>
            <span className="text-[11px] text-slate-500 dark:text-slate-400">{filtered.length} snapshot{filtered.length === 1 ? '' : 's'}</span>
          </div>

          {filtered.length === 0 ? (
            <div className="p-8 text-center text-xs text-slate-500 dark:text-slate-400">No snapshots for this filter yet. Click <span className="font-semibold">Backup Now</span> above to capture one.</div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="border-b border-slate-200 dark:border-slate-700/80 text-[10px] font-bold uppercase tracking-wider text-slate-400 dark:text-slate-500 bg-slate-50/40 dark:bg-slate-900/40">
                    <th className="py-2.5 px-4">Snapshot</th><th className="py-2.5 px-3">Provider</th><th className="py-2.5 px-3">Trigger</th>
                    <th className="py-2.5 px-3">Contacts</th><th className="py-2.5 px-3">Size</th><th className="py-2.5 px-4 text-right">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 dark:divide-slate-800/80 text-xs">
                  {filtered.map((entry) => {
                    const src = sourceMeta(entry.provider); const badge = REASON_META[entry.reason] ?? REASON_META.manual;
                    return (
                      <tr key={entry.id} className="hover:bg-slate-50/80 dark:hover:bg-slate-800/70 transition">
                        <td className="py-2.5 px-4"><div className="font-semibold text-slate-900 dark:text-slate-100">{fmtTime(entry.created_at)}</div><div className="text-[11px] text-slate-400 dark:text-slate-500 font-mono truncate max-w-xs">{entry.filename}</div></td>
                        <td className="py-2.5 px-3"><span className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-semibold border ${src.cls}`}>{src.short}</span></td>
                        <td className="py-2.5 px-3"><span className={`inline-flex whitespace-nowrap px-2 py-0.5 rounded-full text-[10px] font-bold border ${badge.cls}`}>{badge.label}</span></td>
                        <td className="py-2.5 px-3 font-semibold text-slate-700 dark:text-slate-300">{entry.contact_count}</td>
                        <td className="py-2.5 px-3 text-slate-500 dark:text-slate-400">{fmtSize(entry.size_bytes)}</td>
                        <td className="py-2.5 px-4"><div className="flex items-center justify-end gap-1.5">
                          <button type="button" onClick={() => downloadSnapshotVcf(entry, contacts)} className="inline-flex items-center gap-1 whitespace-nowrap px-2.5 py-1 rounded-lg text-[11px] font-semibold text-slate-700 dark:text-slate-300 bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 transition"><Download className="w-3 h-3 shrink-0" /> Download .vcf</button>
                          <button type="button" onClick={() => setRestoreTarget(entry)} title="Restore into your local workspace first; cloud accounts only update when you run Sync" className="inline-flex items-center gap-1 whitespace-nowrap px-2.5 py-1 rounded-lg text-[11px] font-semibold text-blue-700 dark:text-blue-300 bg-blue-50 dark:bg-blue-500/15 hover:bg-blue-100 dark:hover:bg-blue-500/25 border border-blue-200/70 transition"><RotateCcw className="w-3 h-3 shrink-0" /> Restore</button>
                          <button type="button" onClick={() => handleDelete(entry)} disabled={deletingId === entry.id} title="Delete snapshot" className="p-1.5 rounded-lg text-slate-400 dark:text-slate-500 hover:text-rose-600 hover:bg-rose-50 dark:hover:bg-rose-500/20 disabled:opacity-50 transition">{deletingId === entry.id ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Trash2 className="w-3.5 h-3.5" />}</button>
                        </div></td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
      <RestoreBackupModal backup={restoreTarget} onClose={() => setRestoreTarget(null)} onRestored={handleRestored} />
    </main>
  );
};
