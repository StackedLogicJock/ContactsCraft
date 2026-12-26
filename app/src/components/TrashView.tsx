import React, { useEffect, useState } from 'react';
import { Loader2, RefreshCw, RotateCcw, Trash2 } from 'lucide-react';
import { emptyTrash, getTrash, purgeTrashContact, restoreTrashContact } from '../api';
import { TrashedContact } from '../types';

interface TrashViewProps {
  onRefreshAll: () => Promise<void>;
  onNotify: (msg: string) => void;
}

export const TrashView: React.FC<TrashViewProps> = ({ onRefreshAll, onNotify }) => {
  const [items, setItems] = useState<TrashedContact[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyIds, setBusyIds] = useState<Set<string>>(() => new Set());
  const [confirmEmpty, setConfirmEmpty] = useState(false);

  const markBusy = (id: string, busy: boolean) => {
    setBusyIds((prev) => {
      const next = new Set(prev);
      if (busy) next.add(id);
      else next.delete(id);
      return next;
    });
  };
  const anyBusy = busyIds.size > 0;

  const loadTrash = async () => {
    setLoading(true);
    try {
      setItems(await getTrash());
    } catch (err) {
      onNotify(err instanceof Error ? err.message : 'Failed to load Trash');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadTrash();
  }, []);

  const handleRestore = async (item: TrashedContact) => {
    markBusy(item.contact_id, true);
    try {
      await restoreTrashContact(item.contact_id);
      setItems((prev) => prev.filter((x) => x.contact_id !== item.contact_id));
      await onRefreshAll();
      onNotify(`Restored ${item.display_name}`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : 'Failed to restore contact');
    } finally {
      markBusy(item.contact_id, false);
    }
  };

  const handlePurge = async (item: TrashedContact) => {
    markBusy(item.contact_id, true);
    try {
      await purgeTrashContact(item.contact_id);
      setItems((prev) => prev.filter((x) => x.contact_id !== item.contact_id));
      await onRefreshAll();
      onNotify(`Permanently removed ${item.display_name}`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : 'Failed to delete permanently');
    } finally {
      markBusy(item.contact_id, false);
    }
  };

  const handleEmptyTrash = async () => {
    markBusy('__empty__', true);
    try {
      const res = await emptyTrash();
      setItems([]);
      setConfirmEmpty(false);
      await onRefreshAll();
      onNotify(`Emptied Trash (${res.removed_count} removed)`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : 'Failed to empty Trash');
    } finally {
      markBusy('__empty__', false);
    }
  };

  return (
    <div className="flex-1 h-full overflow-y-auto bg-slate-50/70 dark:bg-[#0B0F1A] p-6 custom-scrollbar">
      <div className="max-w-5xl mx-auto space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-xl font-bold text-slate-900 dark:text-slate-50">Recently Deleted (90-Day Trash)</h1>
            <p className="text-xs text-slate-600 dark:text-slate-300 mt-0.5">
              Deleted contacts are kept for 90 days so you can restore them anytime before permanent removal.
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={loadTrash}
              disabled={loading || anyBusy}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 dark:border-slate-700 bg-white dark:bg-[#111827] text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 disabled:opacity-50"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} /> Refresh
            </button>
            {items.length > 0 && (
              confirmEmpty ? (
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={handleEmptyTrash}
                    disabled={anyBusy}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-rose-600 text-white hover:bg-rose-700 disabled:opacity-50"
                  >
                    {busyIds.has('__empty__') ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Trash2 className="w-3.5 h-3.5" />}
                    Confirm Empty ({items.length})
                  </button>
                  <button
                    type="button"
                    onClick={() => setConfirmEmpty(false)}
                    className="px-2.5 py-1.5 rounded-lg text-xs font-medium text-slate-600 dark:text-slate-300 hover:bg-slate-200/60 dark:hover:bg-slate-800"
                  >
                    Cancel
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  onClick={() => setConfirmEmpty(true)}
                  disabled={anyBusy}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-rose-200 dark:border-rose-500/40 text-rose-700 dark:text-rose-300 bg-white dark:bg-[#111827] hover:bg-rose-50 dark:hover:bg-rose-500/15 disabled:opacity-50"
                >
                  <Trash2 className="w-3.5 h-3.5" /> Empty Trash
                </button>
              )
            )}
          </div>
        </div>

        {loading ? (
          <div className="py-16 flex items-center justify-center gap-2 text-sm text-slate-500 dark:text-slate-400">
            <Loader2 className="w-4 h-4 animate-spin" /> Loading Trash...
          </div>
        ) : items.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-slate-300 dark:border-slate-700 bg-white/80 dark:bg-[#111827]/70 p-12 text-center space-y-2">
            <Trash2 className="w-9 h-9 text-slate-400 mx-auto" />
            <div className="text-sm font-semibold text-slate-800 dark:text-slate-100">Trash is empty</div>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              Contacts you delete will appear here for 90 days in case you need to restore them.
            </p>
          </div>
        ) : (
          <div className="rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-[#111827] divide-y divide-slate-200 dark:divide-slate-800 overflow-hidden shadow-xs">
            {items.map((item) => {
              const isBusy = busyIds.has(item.contact_id) || busyIds.has('__empty__');
              return (
                <div key={item.contact_id} className="p-4 flex flex-wrap items-center justify-between gap-4">
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-semibold text-slate-900 dark:text-slate-100 truncate">
                        {item.display_name}
                      </span>
                      {item.company && (
                        <span className="text-xs text-slate-500 dark:text-slate-400 truncate">· {item.company}</span>
                      )}
                      <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300 border border-amber-200/80 dark:border-amber-500/30 tabular-nums">
                        {item.days_remaining}d left
                      </span>
                    </div>
                    <div className="text-xs text-slate-500 dark:text-slate-400 flex flex-wrap gap-x-3 gap-y-0.5">
                      {item.emails.length > 0 && <span>{item.emails.join(', ')}</span>}
                      {item.phones.length > 0 && <span className="font-mono">{item.phones.join(', ')}</span>}
                      <span>Deleted {new Date(item.deleted_at).toLocaleDateString()}</span>
                    </div>
                  </div>
                  <div className="flex items-center gap-2 shrink-0">
                    <button
                      type="button"
                      onClick={() => handleRestore(item)}
                      disabled={isBusy}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50"
                    >
                      {isBusy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RotateCcw className="w-3.5 h-3.5" />}
                      Restore
                    </button>
                    <button
                      type="button"
                      onClick={() => handlePurge(item)}
                      disabled={isBusy}
                      className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-semibold text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-500/10 disabled:opacity-50"
                      title="Delete permanently"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
};
