import React, { useEffect } from 'react';
import { Trash2, X } from 'lucide-react';
import { ContactGroup } from '../types';

interface ConfirmDeleteGroupModalProps {
  group: ContactGroup | null;
  deleting?: boolean;
  onClose: () => void;
  onConfirm: (group: ContactGroup) => void | Promise<void>;
}

export const ConfirmDeleteGroupModal: React.FC<ConfirmDeleteGroupModalProps> = ({
  group,
  deleting = false,
  onClose,
  onConfirm,
}) => {
  useEffect(() => {
    if (!group) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !deleting) {
        e.stopPropagation();
        onClose();
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [group, deleting, onClose]);

  if (!group) return null;

  return (
    <div
      className="fixed inset-0 z-50 bg-slate-900/40 backdrop-blur-sm flex items-center justify-center p-4"
      onClick={() => { if (!deleting) onClose(); }}
    >
      <div
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="confirm-delete-group-title"
        aria-describedby="confirm-delete-group-desc"
        className="bg-white dark:bg-[#111827] rounded-2xl border border-slate-200 dark:border-slate-700/80 shadow-2xl w-full max-w-md overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-4 border-b border-slate-200 dark:border-slate-700/80 flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-rose-50 dark:bg-rose-500/15 text-rose-600 dark:text-rose-400 flex items-center justify-center">
              <Trash2 className="w-4 h-4" />
            </div>
            <div>
              <h2 id="confirm-delete-group-title" className="text-sm font-bold text-slate-900 dark:text-slate-100">
                Delete Group
              </h2>
              <p className="text-xs text-slate-500 dark:text-slate-400">
                This action affects synced labels on next sync.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={deleting}
            aria-label="Close dialog"
            className="p-1.5 rounded-lg text-slate-400 hover:text-slate-700 hover:bg-slate-100 dark:hover:text-slate-200 dark:hover:bg-slate-800 disabled:opacity-50"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div id="confirm-delete-group-desc" className="p-5 text-xs text-slate-600 dark:text-slate-300 leading-relaxed">
          Delete group <span className="font-semibold text-slate-900 dark:text-slate-100">&ldquo;{group.name}&rdquo;</span>?{' '}
          This will remove the group/label from ContactsCraft and synced providers (contacts themselves will not be deleted).
        </div>

        <div className="px-5 py-3.5 bg-slate-50 dark:bg-slate-900/60 border-t border-slate-200 dark:border-slate-800 flex items-center justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            disabled={deleting}
            className="px-3.5 py-2 text-xs font-medium text-slate-600 hover:text-slate-900 dark:text-slate-300 dark:hover:text-white rounded-lg hover:bg-slate-200/60 dark:hover:bg-slate-800 transition-colors disabled:opacity-50"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={() => { void onConfirm(group); }}
            disabled={deleting}
            className="px-4 py-2 bg-rose-600 hover:bg-rose-700 disabled:opacity-50 text-white text-xs font-semibold rounded-lg transition-colors"
          >
            {deleting ? 'Deleting...' : 'Delete Group'}
          </button>
        </div>
      </div>
    </div>
  );
};
