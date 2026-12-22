import React, { useEffect, useState } from 'react';
import {
  AlertCircle, CheckCircle2, HardDrive, Loader2, RefreshCw, Server, Trash2, Upload, X,
} from 'lucide-react';
import {
  getActiveBridgeUrl, getBridgeUrl, getLastBridgeError, getStrictLiveMode,
  resetLocalWorkspaceData, setBridgeUrl, setStrictLiveMode,
} from '../api';
import { BridgeMode } from '../types';

interface BridgeStatusModalProps {
  open: boolean;
  mode: BridgeMode;
  onClose: () => void;
  onRetryBridge: () => Promise<BridgeMode>;
  onImportFile: (file: File) => Promise<void>;
  onNotify: (msg: string) => void;
}

export const BridgeStatusModal: React.FC<BridgeStatusModalProps> = ({
  open, mode, onClose, onRetryBridge, onImportFile, onNotify,
}) => {
  const [urlDraft, setUrlDraft] = useState(getBridgeUrl());
  const [strictLive, setStrictLive] = useState(getStrictLiveMode());
  const [checking, setChecking] = useState(false);
  const [lastErr, setLastErr] = useState<string | null>(getLastBridgeError());

  useEffect(() => {
    if (!open) return;
    setUrlDraft(getBridgeUrl());
    setStrictLive(getStrictLiveMode());
    setLastErr(getLastBridgeError());
  }, [open, mode]);

  if (!open) return null;

  const isLive = mode === 'live';

  const handleTestAndConnect = async (e?: React.FormEvent) => {
    e?.preventDefault();
    setBridgeUrl(urlDraft);
    setChecking(true);
    try {
      const nextMode = await onRetryBridge();
      setLastErr(getLastBridgeError());
      if (nextMode === 'live') {
        onNotify(`Connected to live bridge at ${getActiveBridgeUrl()}`);
        onClose();
      } else {
        onNotify('Bridge unreachable — staying in Local Workspace');
      }
    } finally {
      setChecking(false);
    }
  };

  const handleToggleStrict = (next: boolean) => {
    setStrictLive(next);
    setStrictLiveMode(next);
    onNotify(next ? 'Strict Live Mode enabled (local fallback disabled)' : 'Local browser fallback enabled');
  };

  const handleClearLocal = async () => {
    resetLocalWorkspaceData();
    await onRetryBridge();
    onNotify('Cleared local browser workspace');
    onClose();
  };

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/50 dark:bg-slate-950/70 backdrop-blur-sm flex items-center justify-center p-4">
      <div className="bg-white dark:bg-[#111827] rounded-2xl shadow-2xl border border-slate-200 dark:border-slate-700/80 w-full max-w-lg overflow-hidden">
        <div className="px-6 py-4 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className={`w-8 h-8 rounded-lg flex items-center justify-center ${
              isLive
                ? 'bg-emerald-50 dark:bg-emerald-500/15 text-emerald-600 dark:text-emerald-400'
                : 'bg-blue-50 dark:bg-blue-500/15 text-blue-600 dark:text-blue-400'
            }`}>
              {isLive ? <Server className="w-4 h-4" /> : <HardDrive className="w-4 h-4" />}
            </div>
            <div>
              <h2 className="text-sm font-bold text-slate-900 dark:text-slate-100">Workspace &amp; Local Bridge</h2>
              <p className="text-xs text-slate-500 dark:text-slate-400">
                {isLive ? 'Synced directly with your local desktop bridge' : 'Persisting locally in browser storage'}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded-lg text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-6 space-y-5">
          <div className={`rounded-xl border p-3.5 flex items-start gap-3 ${
            isLive
              ? 'border-emerald-200 dark:border-emerald-500/30 bg-emerald-50/60 dark:bg-emerald-500/10'
              : 'border-slate-200 dark:border-slate-800 bg-slate-50/80 dark:bg-slate-900/50'
          }`}>
            {isLive ? (
              <CheckCircle2 className="w-4 h-4 text-emerald-600 dark:text-emerald-400 shrink-0 mt-0.5" />
            ) : (
              <AlertCircle className="w-4 h-4 text-slate-500 dark:text-slate-400 shrink-0 mt-0.5" />
            )}
            <div className="min-w-0 text-xs space-y-1">
              <div className="font-semibold text-slate-900 dark:text-slate-100">
                {isLive ? `Live Bridge Connected (${getActiveBridgeUrl()})` : 'Local Workspace Active (Bridge Offline)'}
              </div>
              <p className="text-slate-600 dark:text-slate-300 leading-relaxed">
                {isLive
                  ? 'macOS Contacts, iCloud, Google, and Microsoft 365 sync run through your local bridge.'
                  : 'Contacts, groups, filters, and .vcf snapshots are saved locally in your browser. Start the ContactsCraft Bridge to enable live macOS & cloud sync.'}
              </p>
              {!isLive && lastErr && (
                <p className="text-[11px] font-mono text-slate-500 dark:text-slate-400 break-all pt-0.5">
                  {lastErr}
                </p>
              )}
            </div>
          </div>

          <form onSubmit={handleTestAndConnect} className="space-y-2">
            <label className="block text-xs font-semibold text-slate-700 dark:text-slate-200">
              Local Bridge URL
            </label>
            <div className="flex items-center gap-2">
              <input
                type="url"
                value={urlDraft}
                onChange={(e) => setUrlDraft(e.target.value)}
                placeholder="http://127.0.0.1:8765"
                className="flex-1 h-9 px-3 rounded-lg text-xs font-mono bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 text-slate-900 dark:text-slate-100 focus:outline-none focus:ring-2 focus:ring-blue-500/30 focus:border-blue-500"
              />
              <button
                type="submit"
                disabled={checking}
                className="inline-flex items-center gap-1.5 h-9 px-3.5 rounded-lg text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50 shrink-0"
              >
                {checking ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
                Connect Bridge
              </button>
            </div>
          </form>

          <label className="flex items-start justify-between gap-3 p-3 rounded-xl border border-slate-200/80 dark:border-slate-800 bg-slate-50/50 dark:bg-slate-900/40 cursor-pointer">
            <div className="space-y-0.5">
              <div className="text-xs font-semibold text-slate-800 dark:text-slate-200">Strict Live Bridge Mode</div>
              <div className="text-[11px] text-slate-500 dark:text-slate-400">
                Disable automatic local browser fallback when the bridge is unreachable.
              </div>
            </div>
            <input
              type="checkbox"
              checked={strictLive}
              onChange={(e) => handleToggleStrict(e.target.checked)}
              className="mt-0.5 rounded border-slate-300 text-blue-600 focus:ring-blue-500"
            />
          </label>

          {!isLive && (
            <div className="pt-2 border-t border-slate-200 dark:border-slate-800 flex flex-wrap items-center justify-between gap-2">
              <label className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 cursor-pointer">
                <Upload className="w-3.5 h-3.5" />
                Import .vcf / .csv
                <input
                  type="file"
                  accept=".vcf,.vcard,.csv,text/vcard,text/csv"
                  className="hidden"
                  onChange={async (e) => {
                    const f = e.target.files?.[0];
                    if (f) {
                      await onImportFile(f);
                      onClose();
                    }
                    e.target.value = '';
                  }}
                />
              </label>

              <button
                type="button"
                onClick={handleClearLocal}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-500/10"
              >
                <Trash2 className="w-3.5 h-3.5" />
                Clear Local Data
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
