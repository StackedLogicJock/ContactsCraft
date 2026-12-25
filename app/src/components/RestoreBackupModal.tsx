import React, { useEffect, useState } from 'react';
import {
  AlertTriangle, CheckCircle2, CloudUpload, Loader2, RotateCcw, ShieldCheck, Users, X,
} from 'lucide-react';
import { previewBackup, restoreBackup } from '../api';
import {
  BackupEntry, BackupPreview, BackupProvider, RestoreBackupResponse, RestoreMode,
} from '../types';

interface RestoreBackupModalProps {
  backup: BackupEntry | null;
  onClose: () => void;
  onRestored: (res: RestoreBackupResponse) => Promise<void>;
}

const PROVIDER_LABELS: Record<BackupProvider, string> = {
  unified: 'All / Unified',
  macos: 'Local macOS Contacts',
  icloud: 'iCloud Contacts',
  google: 'Google Contacts',
  m365: 'Outlook / Microsoft 365',
};

const formatDate = (iso: string): string => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
};

export const RestoreBackupModal: React.FC<RestoreBackupModalProps> = ({
  backup, onClose, onRestored,
}) => {
  const [preview, setPreview] = useState<BackupPreview | null>(null);
  const [loading, setLoading] = useState(false);
  const [mode, setMode] = useState<RestoreMode>('local_only');
  const [restoring, setRestoring] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!backup) return;
    let active = true;
    setMode('local_only');
    setError(null);
    setPreview(null);
    setLoading(true);
    previewBackup(backup.provider, backup.filename)
      .then((res) => { if (active) setPreview(res); })
      .catch((err) => { if (active) setError(err instanceof Error ? err.message : 'Could not load snapshot preview.'); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [backup]);

  if (!backup) return null;

  const providerLabel = PROVIDER_LABELS[backup.provider] ?? backup.provider;
  const contactCount = preview?.contact_count ?? backup.contact_count;

  const handleConfirm = async () => {
    setRestoring(true);
    setError(null);
    try {
      const res = await restoreBackup({ provider: backup.provider, filename: backup.filename, mode });
      await onRestored(res);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Restore failed.');
    } finally {
      setRestoring(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 dark:bg-slate-950/70 backdrop-blur-sm p-4">
      <div className="w-full max-w-xl rounded-2xl bg-white dark:bg-[#111827] border border-slate-200 dark:border-slate-700/80 shadow-2xl overflow-hidden">
        <div className="flex items-start justify-between px-5 py-4 border-b border-slate-200 dark:border-slate-700/80 bg-slate-50/80 dark:bg-slate-900/70">
          <div>
            <div className="flex items-center gap-2 text-sm font-bold text-slate-900 dark:text-slate-100">
              <RotateCcw className="w-4 h-4 text-blue-600 dark:text-blue-400" />
              Restore Snapshot
            </div>
            <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
              {providerLabel} · <span className="font-mono">{backup.filename}</span>
            </p>
          </div>
          <button type="button" onClick={onClose} disabled={restoring}
            className="p-1.5 rounded-lg text-slate-400 dark:text-slate-500 hover:text-slate-600 hover:bg-slate-200/70 dark:hover:bg-slate-700/70 transition">
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-5 space-y-4">
          <div className="rounded-xl border border-slate-200 dark:border-slate-700/80 bg-slate-50/70 dark:bg-slate-900/60 p-3.5 space-y-2.5">
            <div className="flex items-center justify-between text-xs">
              <span className="font-semibold text-slate-700 dark:text-slate-300 flex items-center gap-1.5">
                <Users className="w-3.5 h-3.5 text-slate-500 dark:text-slate-400" />
                Snapshot Preview
              </span>
              <span className="text-slate-500 dark:text-slate-400">{formatDate(backup.created_at)}</span>
            </div>
            {loading ? (
              <div className="flex items-center gap-2 text-xs text-slate-500 dark:text-slate-400 py-2">
                <Loader2 className="w-3.5 h-3.5 animate-spin" /> Inspecting .vcf snapshot...
              </div>
            ) : (
              <>
                <div className="text-xs text-slate-700 dark:text-slate-300">
                  Contains <span className="font-bold text-slate-900 dark:text-slate-100">{contactCount}</span> contact{contactCount === 1 ? '' : 's'} ready to restore.
                </div>
                {preview?.sample_names && preview.sample_names.length > 0 && (
                  <div className="flex flex-wrap gap-1.5 pt-0.5">
                    {preview.sample_names.map((name, idx) => (
                      <span key={`${name}-${idx}`} className="px-2 py-0.5 rounded-full text-[11px] font-medium bg-white dark:bg-[#111827] border border-slate-200 dark:border-slate-700/80 text-slate-700 dark:text-slate-300">
                        {name}
                      </span>
                    ))}
                    {contactCount > preview.sample_names.length && (
                      <span className="px-2 py-0.5 rounded-full text-[11px] font-medium bg-slate-200/70 dark:bg-slate-700/70 text-slate-600 dark:text-slate-400">
                        +{contactCount - preview.sample_names.length} more
                      </span>
                    )}
                  </div>
                )}
              </>
            )}
          </div>

          <div className="space-y-2.5">
            <div className="text-xs font-bold uppercase tracking-wider text-slate-400 dark:text-slate-500">Restore Strategy</div>
            <label className={`flex items-start gap-3 p-3.5 rounded-xl border cursor-pointer transition ${
              mode === 'local_only' ? 'border-emerald-500 bg-emerald-50/60 dark:bg-emerald-500/15 ring-2 ring-emerald-500/20' : 'border-slate-200 dark:border-slate-700/80 hover:bg-slate-50 dark:hover:bg-slate-800/70'
            }`}>
              <input type="radio" name="restore_mode" checked={mode === 'local_only'} onChange={() => setMode('local_only')}
                className="mt-1 accent-emerald-600" />
              <div className="space-y-1">
                <div className="flex items-center gap-2 text-xs font-bold text-slate-900 dark:text-slate-100">
                  <ShieldCheck className="w-4 h-4 text-emerald-600 dark:text-emerald-400 shrink-0" />
                  Restore Locally Only (Safe Default)
                  <span className="px-1.5 py-0.5 rounded-full text-[10px] font-bold bg-emerald-100 text-emerald-800 dark:text-emerald-300">Recommended</span>
                </div>
                <p className="text-xs text-slate-600 dark:text-slate-400 leading-relaxed">
                  Restores {providerLabel} contacts inside ContactsCraft and automatically switches {backup.provider === 'unified' ? 'connected providers' : providerLabel} to{' '}
                  <span className="font-semibold text-slate-800 dark:text-slate-200">One-Way Pull (Outbound Paused)</span> so an accidental sync will not overwrite your cloud account.
                </p>
              </div>
            </label>

            <label className={`flex items-start gap-3 p-3.5 rounded-xl border cursor-pointer transition ${
              mode === 'push_to_cloud' ? 'border-amber-500 bg-amber-50/60 dark:bg-amber-500/15 ring-2 ring-amber-500/20' : 'border-slate-200 dark:border-slate-700/80 hover:bg-slate-50 dark:hover:bg-slate-800/70'
            }`}>
              <input type="radio" name="restore_mode" checked={mode === 'push_to_cloud'} onChange={() => setMode('push_to_cloud')}
                className="mt-1 accent-amber-600" />
              <div className="space-y-1">
                <div className="flex items-center gap-2 text-xs font-bold text-slate-900 dark:text-slate-100">
                  <CloudUpload className="w-4 h-4 text-amber-600 dark:text-amber-400 shrink-0" />
                  Restore &amp; Overwrite Cloud Account
                </div>
                <p className="text-xs text-slate-600 dark:text-slate-400 leading-relaxed">
                  Captures a fresh local safety backup first, restores this snapshot locally, and pushes it upstream to overwrite {providerLabel} in the cloud.
                </p>
              </div>
            </label>
          </div>

          {error && (
            <div className="flex items-start gap-2 p-3 rounded-xl bg-rose-50 dark:bg-rose-500/15 border border-rose-200 dark:border-rose-500/30 text-xs text-rose-700 dark:text-rose-300">
              <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
              <span>{error}</span>
            </div>
          )}
        </div>

        <div className="flex items-center justify-between px-5 py-3.5 border-t border-slate-200 dark:border-slate-700/80 bg-slate-50/80 dark:bg-slate-900/70">
          <span className="text-[11px] text-slate-500 dark:text-slate-400 flex items-center gap-1.5">
            <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400" />
            A safety snapshot is always saved before restoring.
          </span>
          <div className="flex items-center gap-2">
            <button type="button" onClick={onClose} disabled={restoring}
              className="px-3 py-1.5 rounded-lg text-xs font-semibold text-slate-600 dark:text-slate-400 hover:bg-slate-200/70 dark:hover:bg-slate-700/70 transition">
              Cancel
            </button>
            <button type="button" onClick={handleConfirm} disabled={restoring || loading}
              className={`inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-semibold text-white shadow-sm transition disabled:opacity-60 ${
                mode === 'push_to_cloud' ? 'bg-amber-600 hover:bg-amber-700' : 'bg-blue-600 hover:bg-blue-700'
              }`}>
              {restoring ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RotateCcw className="w-3.5 h-3.5" />}
              {restoring ? 'Restoring...' : mode === 'push_to_cloud' ? 'Backup & Overwrite Cloud' : 'Restore Locally'}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
