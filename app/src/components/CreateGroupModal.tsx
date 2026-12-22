import React, { useEffect, useMemo, useState } from 'react';
import { FolderPlus, Search, Users, X } from 'lucide-react';
import { createGroup, updateGroup } from '../api';
import { CanonicalContact, ContactGroup, GroupProvider } from '../types';

interface CreateGroupModalProps {
  open: boolean;
  initialGroup?: ContactGroup | null;
  initialMemberIds?: string[];
  contacts: CanonicalContact[];
  onClose: () => void;
  onSaved: (group: ContactGroup, isEdit: boolean) => void | Promise<void>;
}

const SYNC_SOURCES: { value: GroupProvider; label: string; hint: string }[] = [
  { value: 'local', label: 'Local / All', hint: 'Stored locally across all contacts' },
  { value: 'icloud', label: 'iCloud', hint: 'Sync as CardDAV group' },
  { value: 'google', label: 'Google', hint: 'Sync as Google Contact label' },
  { value: 'm365', label: 'Microsoft 365', hint: 'Sync as Outlook category / folder' },
];

const displayName = (c: CanonicalContact) =>
  `${c.first_name ?? ''} ${c.last_name ?? ''}`.trim() || c.company || c.emails[0]?.email || 'Unnamed';

export const CreateGroupModal: React.FC<CreateGroupModalProps> = ({
  open, initialGroup, initialMemberIds, contacts, onClose, onSaved,
}) => {
  const [name, setName] = useState('');
  const [provider, setProvider] = useState<GroupProvider>('local');
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [memberSearch, setMemberSearch] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    if (initialGroup) {
      setName(initialGroup.name);
      setProvider(initialGroup.provider ?? 'local');
      const existingIds = new Set<string>(initialGroup.members ?? []);
      contacts.forEach((c) => { if (c.groups.includes(initialGroup.id)) existingIds.add(c.id); });
      setSelectedIds(existingIds);
    } else {
      setName('');
      setProvider('local');
      setSelectedIds(new Set(initialMemberIds ?? []));
    }
    setMemberSearch('');
    setError(null);
  }, [open, initialGroup, initialMemberIds, contacts]);

  const visibleContacts = useMemo(() => {
    const q = memberSearch.trim().toLowerCase();
    return contacts.filter((c) => {
      if (!q) return true;
      return [displayName(c), c.company, c.emails[0]?.email].filter(Boolean).join(' ').toLowerCase().includes(q);
    });
  }, [contacts, memberSearch]);

  if (!open) return null;

  const toggleId = (id: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) { setError('Enter a group name.'); return; }
    setSaving(true);
    setError(null);
    try {
      const member_ids = Array.from(selectedIds);
      const saved = initialGroup
        ? await updateGroup(initialGroup.id, { name: trimmed, provider, member_ids })
        : await createGroup({ name: trimmed, provider, member_ids });
      await onSaved(saved, Boolean(initialGroup));
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to save group');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/40 backdrop-blur-sm flex items-center justify-center p-4" onClick={onClose}>
      <div className="bg-white dark:bg-[#111827] rounded-2xl border border-slate-200 dark:border-slate-700/80 shadow-2xl w-full max-w-lg overflow-hidden" onClick={(e) => e.stopPropagation()}>
        <div className="px-5 py-4 border-b border-slate-200 dark:border-slate-700/80 flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-blue-50 dark:bg-blue-500/15 text-blue-600 dark:text-blue-400 flex items-center justify-center"><FolderPlus className="w-4 h-4" /></div>
            <div>
              <h2 className="text-sm font-bold text-slate-900 dark:text-slate-100">{initialGroup ? 'Edit Group / List' : 'New Group / List'}</h2>
              <p className="text-xs text-slate-500 dark:text-slate-400">Organize contacts and optionally target a sync source.</p>
            </div>
          </div>
          <button type="button" onClick={onClose} className="p-1.5 rounded-lg text-slate-400 dark:text-slate-500 hover:text-slate-600 hover:bg-slate-100 dark:hover:bg-slate-800"><X className="w-4 h-4" /></button>
        </div>

        <form onSubmit={handleSubmit} className="p-5 space-y-4">
          <div>
            <label className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">Group Name</label>
            <input
              type="text" autoFocus value={name} onChange={(e) => setName(e.target.value)}
              placeholder="e.g. Board Advisors, Austin Team..."
              className="w-full px-3 py-2 text-sm border border-slate-200 dark:border-slate-700/80 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/30 focus:border-blue-500"
            />
          </div>

          <div>
            <label className="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1.5">Target Sync Source</label>
            <div className="grid grid-cols-2 gap-2">
              {SYNC_SOURCES.map((src) => (
                <button key={src.value} type="button" onClick={() => setProvider(src.value)}
                  className={`text-left px-3 py-2 rounded-xl border transition ${
                    provider === src.value
                      ? 'bg-blue-50 dark:bg-blue-500/15 border-blue-500 text-blue-800 dark:text-blue-300'
                      : 'bg-white dark:bg-[#111827] border-slate-200 dark:border-slate-700/80 text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800/70'
                  }`}>
                  <div className="text-xs font-semibold">{src.label}</div>
                  <div className="text-[11px] text-slate-500 dark:text-slate-400 truncate">{src.hint}</div>
                </button>
              ))}
            </div>
          </div>

          <div>
            <div className="flex items-center justify-between mb-1.5">
              <label className="text-xs font-semibold text-slate-700 dark:text-slate-300">Initial Contacts <span className="text-slate-400 dark:text-slate-500 font-normal">(optional)</span></label>
              <span className="text-[11px] font-semibold text-blue-600 dark:text-blue-400">{selectedIds.size} selected</span>
            </div>
            <div className="relative mb-2">
              <Search className="w-3.5 h-3.5 text-slate-400 dark:text-slate-500 absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
              <input
                type="text" value={memberSearch} onChange={(e) => setMemberSearch(e.target.value)}
                placeholder="Filter contacts..."
                className="w-full pl-8 pr-3 py-1.5 text-xs bg-slate-50 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-700/80 rounded-lg focus:outline-none focus:border-blue-500 focus:bg-white dark:focus:bg-slate-900"
              />
            </div>
            <div className="max-h-44 overflow-y-auto border border-slate-200 dark:border-slate-700/80 rounded-xl divide-y divide-slate-100 dark:divide-slate-800/80">
              {visibleContacts.length === 0 ? (
                <div className="px-3 py-4 text-center text-xs text-slate-400 dark:text-slate-500">No contacts match.</div>
              ) : visibleContacts.map((c) => {
                const checked = selectedIds.has(c.id);
                return (
                  <label key={c.id} className={`flex items-center gap-2.5 px-3 py-2 cursor-pointer text-xs transition ${checked ? 'bg-blue-50/60 dark:bg-blue-500/15' : 'hover:bg-slate-50 dark:hover:bg-slate-800/70'}`}>
                    <input type="checkbox" checked={checked} onChange={() => toggleId(c.id)} className="rounded border-slate-300 dark:border-slate-700 text-blue-600 dark:text-blue-400 focus:ring-blue-500" />
                    <div className="min-w-0 flex-1">
                      <div className="font-semibold text-slate-800 dark:text-slate-200 truncate">{displayName(c)}</div>
                      {(c.company || c.emails[0]?.email) && (
                        <div className="text-[11px] text-slate-400 dark:text-slate-500 truncate">{c.company || c.emails[0]?.email}</div>
                      )}
                    </div>
                  </label>
                );
              })}
            </div>
          </div>

          {error && <div className="text-xs font-medium text-rose-600 dark:text-rose-400 bg-rose-50 dark:bg-rose-500/15 border border-rose-200 dark:border-rose-500/30 rounded-lg px-3 py-2">{error}</div>}

          <div className="pt-3 border-t border-slate-200 dark:border-slate-700/80 flex items-center justify-between gap-3">
            <div className="inline-flex items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400">
              <Users className="w-3.5 h-3.5" /> {selectedIds.size} member{selectedIds.size === 1 ? '' : 's'}
            </div>
            <div className="flex items-center gap-2">
              <button type="button" onClick={onClose} className="px-3.5 py-2 text-xs font-semibold text-slate-600 dark:text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800 rounded-lg">Cancel</button>
              <button type="submit" disabled={saving}
                className="px-4 py-2 text-xs font-semibold text-white bg-blue-600 hover:bg-blue-700 disabled:opacity-60 rounded-lg shadow-sm">
                {saving ? 'Saving...' : initialGroup ? 'Save Group' : 'Create Group'}
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
};
