import React, { useEffect, useRef, useState } from 'react';
import { ChevronDown, Loader2, RefreshCw, X } from 'lucide-react';
import { getPendingChanges } from '../api';
import { PendingChangeItem } from '../types';
import { ProviderIcon } from './ProviderIcon';

interface PendingChangesPopoverProps {
  pendingChanges: number;
  syncing?: boolean;
  onSyncNow: () => void | Promise<void>;
  align?: 'left' | 'right';
  className?: string;
}

const PROVIDER_META: Record<string, { label: string; cls: string }> = {
  google: {
    label: 'Google',
    cls: 'bg-emerald-50 text-emerald-700 border-emerald-200/80 dark:bg-emerald-500/15 dark:text-emerald-300 dark:border-emerald-500/30',
  },
  icloud: {
    label: 'iCloud',
    cls: 'bg-sky-50 text-sky-700 border-sky-200/80 dark:bg-sky-500/15 dark:text-sky-300 dark:border-sky-500/30',
  },
  m365: {
    label: 'M365',
    cls: 'bg-indigo-50 text-indigo-700 border-indigo-200/80 dark:bg-indigo-500/15 dark:text-indigo-300 dark:border-indigo-500/30',
  },
  macos: {
    label: 'macOS',
    cls: 'bg-blue-50 text-blue-700 border-blue-200/80 dark:bg-blue-500/15 dark:text-blue-300 dark:border-blue-500/30',
  },
};

export const PendingChangesPopover: React.FC<PendingChangesPopoverProps> = ({
  pendingChanges,
  syncing = false,
  onSyncNow,
  align = 'left',
  className = '',
}) => {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [items, setItems] = useState<PendingChangeItem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const containerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (pendingChanges <= 0) {
      setOpen(false);
    }
  }, [pendingChanges]);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    setError(null);
    getPendingChanges()
      .then((res) => {
        if (!cancelled) {
          setItems(Array.isArray(res.items) ? res.items : []);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : 'Failed to load pending changes');
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open, pendingChanges]);

  useEffect(() => {
    if (!open) return;
    const onMouseDown = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onMouseDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onMouseDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  if (pendingChanges <= 0) return null;

  return (
    <div ref={containerRef} className={`relative inline-flex ${className}`}>
      <button
        type="button"
        onClick={() => setOpen((prev) => !prev)}
        aria-expanded={open}
        aria-haspopup="dialog"
        title="View pending changes"
        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-medium bg-amber-50 text-amber-700 hover:bg-amber-100/90 dark:bg-amber-500/15 dark:text-amber-300 dark:hover:bg-amber-500/25 ring-1 ring-inset ring-amber-200/80 dark:ring-amber-500/30 transition-colors tabular-nums cursor-pointer"
      >
        <span className="w-1.5 h-1.5 rounded-full bg-amber-500 shrink-0" aria-hidden="true" />
        <span>{pendingChanges} pending</span>
        <ChevronDown className={`w-3 h-3 opacity-75 transition-transform ${open ? 'rotate-180' : ''}`} />
      </button>

      {open && (
        <div
          role="dialog"
          aria-label="Pending changes"
          className={`absolute top-full mt-1.5 w-80 max-w-[calc(100vw-2rem)] rounded-xl border border-slate-200 dark:border-slate-700/80 bg-white dark:bg-[#111827] shadow-xl z-50 overflow-hidden ${
            align === 'right' ? 'right-0' : 'left-0'
          }`}
        >
          <div className="px-3.5 py-2.5 border-b border-slate-100 dark:border-slate-800 flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <span className="text-xs font-semibold text-slate-900 dark:text-slate-100">
                Sync Dry-Run Preview
              </span>
              <span className="px-1.5 py-0.5 rounded-full text-[10px] font-semibold bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-200 tabular-nums">
                {pendingChanges}
              </span>
            </div>
            <button
              type="button"
              onClick={() => setOpen(false)}
              aria-label="Close pending changes"
              className="p-1 rounded-md text-slate-400 hover:text-slate-600 hover:bg-slate-100 dark:hover:text-slate-200 dark:hover:bg-slate-800 transition-colors"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>

          {items.length > 0 && !loading && !error && (
            <div className="px-3.5 py-2 border-b border-slate-100 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-900/50 flex flex-wrap items-center gap-2 text-[11px] font-semibold tabular-nums">
              {(() => {
                const creates = items.filter((i) => /new/i.test(i.reason || '')).length;
                const deletes = items.filter((i) => /delet/i.test(i.reason || '')).length;
                const updates = Math.max(0, items.length - creates - deletes);
                return (
                  <>
                    {creates > 0 && (
                      <span className="px-1.5 py-0.5 rounded bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300">
                        +{creates} Create
                      </span>
                    )}
                    {updates > 0 && (
                      <span className="px-1.5 py-0.5 rounded bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300">
                        ~{updates} Update
                      </span>
                    )}
                    {deletes > 0 && (
                      <span className="px-1.5 py-0.5 rounded bg-rose-50 dark:bg-rose-500/15 text-rose-700 dark:text-rose-300">
                        -{deletes} Delete
                      </span>
                    )}
                  </>
                );
              })()}
            </div>
          )}

          <div className="max-h-72 overflow-y-auto divide-y divide-slate-100 dark:divide-slate-800/80">
            {loading ? (
              <div className="px-4 py-6 flex items-center justify-center gap-2 text-xs text-slate-500 dark:text-slate-400">
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
                <span>Loading pending changes...</span>
              </div>
            ) : error ? (
              <div className="px-4 py-4 text-xs text-rose-600 dark:text-rose-400">{error}</div>
            ) : items.length === 0 ? (
              <div className="px-4 py-5 text-center text-xs text-slate-500 dark:text-slate-400">
                No pending changes waiting to push.
              </div>
            ) : (
              items.map((item, idx) => {
                const pKey = (item.provider || '').toLowerCase();
                const meta = PROVIDER_META[pKey] ?? {
                  label: item.provider || 'Provider',
                  cls: 'bg-slate-100 text-slate-700 border-slate-200 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700',
                };
                return (
                  <div
                    key={`${item.contact_id}-${pKey}-${idx}`}
                    className="px-3.5 py-2.5 flex items-center justify-between gap-2.5 hover:bg-slate-50/70 dark:hover:bg-slate-800/40"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="text-xs font-medium text-slate-900 dark:text-slate-100 truncate">
                        {item.name}
                      </div>
                      <div className="text-[11px] text-slate-500 dark:text-slate-400 truncate">
                        {item.reason}
                      </div>
                    </div>
                    <span
                      className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[10px] font-medium border shrink-0 ${meta.cls}`}
                    >
                      <ProviderIcon provider={pKey} className="w-3 h-3" />
                      <span>{meta.label}</span>
                    </span>
                  </div>
                );
              })
            )}
          </div>

          <div className="px-3.5 py-2.5 border-t border-slate-100 dark:border-slate-800 bg-slate-50/80 dark:bg-slate-900/50 flex items-center justify-between gap-2">
            <span className="text-[11px] text-slate-500 dark:text-slate-400">
              {items.length > 0 ? `${items.length} queued ${items.length === 1 ? 'update' : 'updates'}` : 'Ready to sync'}
            </span>
            <button
              type="button"
              disabled={syncing}
              onClick={() => {
                setOpen(false);
                void onSyncNow();
              }}
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50 shadow-sm transition-colors cursor-pointer"
            >
              <RefreshCw className={`w-3 h-3 ${syncing ? 'animate-spin' : ''}`} />
              <span>{syncing ? 'Syncing...' : 'Sync Now'}</span>
            </button>
          </div>
        </div>
      )}
    </div>
  );
};
