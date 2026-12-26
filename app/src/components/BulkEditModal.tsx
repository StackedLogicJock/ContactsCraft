import React, { useEffect, useState } from 'react';
import { Check, Pencil, Pin, Shield, Users, X } from 'lucide-react';
import { BulkUpdatePayload } from '../api';
import { ContactGroup } from '../types';

interface Props {
  open: boolean;
  selectedIds: string[];
  groups: ContactGroup[];
  onClose: () => void;
  onApply: (payload: BulkUpdatePayload) => Promise<void>;
}

type FieldMode = 'keep' | 'set' | 'clear';
type ProfileChoice = 'keep' | 'shared' | 'work' | 'personal';
type PinChoice = 'keep' | 'pin' | 'unpin';
type NotesMode = 'keep' | 'append' | 'replace' | 'clear';

export const BulkEditModal: React.FC<Props> = ({
  open,
  selectedIds,
  groups,
  onClose,
  onApply,
}) => {
  const [companyMode, setCompanyMode] = useState<FieldMode>('keep');
  const [companyVal, setCompanyVal] = useState('');

  const [titleMode, setTitleMode] = useState<FieldMode>('keep');
  const [titleVal, setTitleVal] = useState('');

  const [profileChoice, setProfileChoice] = useState<ProfileChoice>('keep');
  const [pinChoice, setPinChoice] = useState<PinChoice>('keep');

  const [notesMode, setNotesMode] = useState<NotesMode>('keep');
  const [notesVal, setNotesVal] = useState('');

  const [addGroupIds, setAddGroupIds] = useState<Set<string>>(new Set());
  const [removeGroupIds, setRemoveGroupIds] = useState<Set<string>>(new Set());

  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setCompanyMode('keep');
    setCompanyVal('');
    setTitleMode('keep');
    setTitleVal('');
    setProfileChoice('keep');
    setPinChoice('keep');
    setNotesMode('keep');
    setNotesVal('');
    setAddGroupIds(new Set());
    setRemoveGroupIds(new Set());
    setSaving(false);
    setError(null);
  }, [open]);

  if (!open) return null;

  const hasChanges =
    companyMode !== 'keep' ||
    titleMode !== 'keep' ||
    profileChoice !== 'keep' ||
    pinChoice !== 'keep' ||
    notesMode !== 'keep' ||
    addGroupIds.size > 0 ||
    removeGroupIds.size > 0;

  const toggleGroupAction = (groupId: string, action: 'add' | 'remove') => {
    if (action === 'add') {
      setAddGroupIds((prev) => {
        const next = new Set(prev);
        if (next.has(groupId)) next.delete(groupId);
        else next.add(groupId);
        return next;
      });
      setRemoveGroupIds((prev) => {
        if (!prev.has(groupId)) return prev;
        const next = new Set(prev);
        next.delete(groupId);
        return next;
      });
    } else {
      setRemoveGroupIds((prev) => {
        const next = new Set(prev);
        if (next.has(groupId)) next.delete(groupId);
        else next.add(groupId);
        return next;
      });
      setAddGroupIds((prev) => {
        if (!prev.has(groupId)) return prev;
        const next = new Set(prev);
        next.delete(groupId);
        return next;
      });
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (saving || !hasChanges || selectedIds.length === 0) return;

    const payload: BulkUpdatePayload = {
      contact_ids: selectedIds,
    };

    if (companyMode === 'set') payload.company = companyVal.trim();
    else if (companyMode === 'clear') payload.company = '';

    if (titleMode === 'set') payload.title = titleVal.trim();
    else if (titleMode === 'clear') payload.title = '';

    if (profileChoice !== 'keep') payload.profile = profileChoice;
    if (pinChoice === 'pin') payload.pinned = true;
    else if (pinChoice === 'unpin') payload.pinned = false;

    if (notesMode !== 'keep') {
      payload.notes_mode = notesMode;
      if (notesMode === 'append' || notesMode === 'replace') {
        payload.notes = notesVal;
      }
    }

    if (addGroupIds.size > 0) payload.add_group_ids = Array.from(addGroupIds);
    if (removeGroupIds.size > 0) payload.remove_group_ids = Array.from(removeGroupIds);

    setSaving(true);
    setError(null);
    try {
      await onApply(payload);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Bulk edit failed');
    } finally {
      setSaving(false);
    }
  };

  const countLabel = `${selectedIds.length} ${selectedIds.length === 1 ? 'contact' : 'contacts'}`;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 backdrop-blur-[2px] p-4"
      onClick={(e) => { if (e.target === e.currentTarget && !saving) onClose(); }}
    >
      <div className="w-full max-w-lg rounded-2xl bg-white dark:bg-[#111827] border border-slate-200/90 dark:border-slate-700/80 shadow-2xl overflow-hidden flex flex-col max-h-[90vh]">
        <div className="px-5 py-4 border-b border-slate-200/80 dark:border-slate-800 flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-blue-50 dark:bg-blue-500/15 text-blue-600 dark:text-blue-400 flex items-center justify-center">
              <Pencil className="w-4 h-4" />
            </div>
            <div>
              <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                Bulk Edit {countLabel}
              </h2>
              <p className="text-[11px] text-slate-500 dark:text-slate-400">
                Only changed fields apply. A .vcf backup is saved automatically.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={saving}
            aria-label="Close bulk edit modal"
            className="p-1.5 rounded-lg text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="flex-1 overflow-y-auto px-5 py-4 space-y-4 text-xs">
          {/* Company */}
          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <label className="font-medium text-slate-700 dark:text-slate-200">Company</label>
              <div className="inline-flex rounded-lg border border-slate-200 dark:border-slate-700 p-0.5 bg-slate-50 dark:bg-slate-900">
                {(['keep', 'set', 'clear'] as FieldMode[]).map((m) => (
                  <button
                    key={m}
                    type="button"
                    onClick={() => setCompanyMode(m)}
                    className={`px-2 py-0.5 rounded-md text-[11px] font-medium capitalize transition-colors ${
                      companyMode === m
                        ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 shadow-sm'
                        : 'text-slate-500 dark:text-slate-400 hover:text-slate-700 dark:hover:text-slate-200'
                    }`}
                  >
                    {m === 'keep' ? 'Keep' : m}
                  </button>
                ))}
              </div>
            </div>
            {companyMode === 'set' && (
              <input
                type="text"
                value={companyVal}
                onChange={(e) => setCompanyVal(e.target.value)}
                placeholder="Enter company name..."
                className="w-full h-8 px-2.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-900 dark:text-slate-100 focus:outline-none focus:border-blue-500"
              />
            )}
          </div>

          {/* Job Title */}
          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <label className="font-medium text-slate-700 dark:text-slate-200">Job Title</label>
              <div className="inline-flex rounded-lg border border-slate-200 dark:border-slate-700 p-0.5 bg-slate-50 dark:bg-slate-900">
                {(['keep', 'set', 'clear'] as FieldMode[]).map((m) => (
                  <button
                    key={m}
                    type="button"
                    onClick={() => setTitleMode(m)}
                    className={`px-2 py-0.5 rounded-md text-[11px] font-medium capitalize transition-colors ${
                      titleMode === m
                        ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 shadow-sm'
                        : 'text-slate-500 dark:text-slate-400 hover:text-slate-700 dark:hover:text-slate-200'
                    }`}
                  >
                    {m === 'keep' ? 'Keep' : m}
                  </button>
                ))}
              </div>
            </div>
            {titleMode === 'set' && (
              <input
                type="text"
                value={titleVal}
                onChange={(e) => setTitleVal(e.target.value)}
                placeholder="Enter job title..."
                className="w-full h-8 px-2.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-900 dark:text-slate-100 focus:outline-none focus:border-blue-500"
              />
            )}
          </div>

          {/* Workspace Profile */}
          <div className="space-y-1.5">
            <label className="font-medium text-slate-700 dark:text-slate-200 flex items-center gap-1.5">
              <Shield className="w-3.5 h-3.5 text-slate-400" /> Workspace Separation
            </label>
            <div className="grid grid-cols-4 gap-1.5">
              {(
                [
                  { id: 'keep', label: 'Keep' },
                  { id: 'shared', label: 'Shared (All)' },
                  { id: 'work', label: 'Work' },
                  { id: 'personal', label: 'Personal' },
                ] as { id: ProfileChoice; label: string }[]
              ).map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => setProfileChoice(opt.id)}
                  className={`h-8 px-2 rounded-lg border text-[11px] font-medium transition-colors ${
                    profileChoice === opt.id
                      ? 'border-blue-500 bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300'
                      : 'border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800'
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>

          {/* Pin status */}
          <div className="space-y-1.5">
            <label className="font-medium text-slate-700 dark:text-slate-200 flex items-center gap-1.5">
              <Pin className="w-3.5 h-3.5 text-slate-400" /> Pin Status
            </label>
            <div className="grid grid-cols-3 gap-1.5">
              {(
                [
                  { id: 'keep', label: 'Keep existing' },
                  { id: 'pin', label: 'Pin all' },
                  { id: 'unpin', label: 'Unpin all' },
                ] as { id: PinChoice; label: string }[]
              ).map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => setPinChoice(opt.id)}
                  className={`h-8 px-2 rounded-lg border text-[11px] font-medium transition-colors ${
                    pinChoice === opt.id
                      ? 'border-blue-500 bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300'
                      : 'border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800'
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>

          {/* Groups */}
          {groups.length > 0 && (
            <div className="space-y-1.5">
              <label className="font-medium text-slate-700 dark:text-slate-200 flex items-center gap-1.5">
                <Users className="w-3.5 h-3.5 text-slate-400" /> Groups & Lists
              </label>
              <div className="max-h-32 overflow-y-auto rounded-lg border border-slate-200 dark:border-slate-700 divide-y divide-slate-100 dark:divide-slate-800">
                {groups.map((g) => {
                  const isAdd = addGroupIds.has(g.id);
                  const isRem = removeGroupIds.has(g.id);
                  return (
                    <div key={g.id} className="px-2.5 py-1.5 flex items-center justify-between gap-2">
                      <span className="truncate text-slate-700 dark:text-slate-200 font-medium">{g.name}</span>
                      <div className="inline-flex items-center gap-1 shrink-0">
                        <button
                          type="button"
                          onClick={() => toggleGroupAction(g.id, 'add')}
                          className={`px-2 py-0.5 rounded text-[11px] font-medium border transition-colors ${
                            isAdd
                              ? 'border-emerald-500 bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
                              : 'border-slate-200 dark:border-slate-700 text-slate-500 dark:text-slate-400 hover:bg-slate-50 dark:hover:bg-slate-800'
                          }`}
                        >
                          {isAdd ? '✓ Add' : '+ Add'}
                        </button>
                        <button
                          type="button"
                          onClick={() => toggleGroupAction(g.id, 'remove')}
                          className={`px-2 py-0.5 rounded text-[11px] font-medium border transition-colors ${
                            isRem
                              ? 'border-rose-500 bg-rose-50 dark:bg-rose-500/15 text-rose-700 dark:text-rose-300'
                              : 'border-slate-200 dark:border-slate-700 text-slate-500 dark:text-slate-400 hover:bg-slate-50 dark:hover:bg-slate-800'
                          }`}
                        >
                          {isRem ? '✓ Remove' : 'Remove'}
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {/* Notes */}
          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <label className="font-medium text-slate-700 dark:text-slate-200">Notes</label>
              <div className="inline-flex rounded-lg border border-slate-200 dark:border-slate-700 p-0.5 bg-slate-50 dark:bg-slate-900">
                {(
                  [
                    { id: 'keep', label: 'Keep' },
                    { id: 'append', label: 'Append' },
                    { id: 'replace', label: 'Replace' },
                    { id: 'clear', label: 'Clear' },
                  ] as { id: NotesMode; label: string }[]
                ).map((m) => (
                  <button
                    key={m.id}
                    type="button"
                    onClick={() => setNotesMode(m.id)}
                    className={`px-2 py-0.5 rounded-md text-[11px] font-medium transition-colors ${
                      notesMode === m.id
                        ? 'bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 shadow-sm'
                        : 'text-slate-500 dark:text-slate-400 hover:text-slate-700 dark:hover:text-slate-200'
                    }`}
                  >
                    {m.label}
                  </button>
                ))}
              </div>
            </div>
            {(notesMode === 'append' || notesMode === 'replace') && (
              <textarea
                rows={2}
                value={notesVal}
                onChange={(e) => setNotesVal(e.target.value)}
                placeholder={notesMode === 'append' ? 'Line to append to existing notes...' : 'Replacement note for all selected contacts...'}
                className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-900 dark:text-slate-100 focus:outline-none focus:border-blue-500 resize-none"
              />
            )}
          </div>

          {error && (
            <div className="px-3 py-2 rounded-lg bg-rose-50 dark:bg-rose-500/15 border border-rose-200 dark:border-rose-500/30 text-rose-700 dark:text-rose-300 text-[11px]">
              {error}
            </div>
          )}

          <div className="pt-2 flex items-center justify-end gap-2 border-t border-slate-200/80 dark:border-slate-800">
            <button
              type="button"
              onClick={onClose}
              disabled={saving}
              className="h-8 px-3 rounded-lg text-xs font-medium text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={!hasChanges || saving}
              className="inline-flex items-center gap-1.5 h-8 px-4 rounded-lg text-xs font-semibold bg-[#2563EB] text-white hover:bg-blue-700 disabled:opacity-45 disabled:pointer-events-none transition-colors"
            >
              <Check className="w-3.5 h-3.5" />
              {saving ? 'Applying...' : `Apply to ${countLabel}`}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
};
