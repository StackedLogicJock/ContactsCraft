import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle, ArrowLeft, Building2, Loader2, RefreshCw, Save, Sparkles, Trash2, X,
} from 'lucide-react';
import { AddressEntry, CanonicalContact, ContactGroup, ParsedContactPatch } from '../types';
import { ContactAvatar } from './ContactAvatar';
import { QuickParseDrawer } from './QuickParseDrawer';
import {
  InlineEditableField, KeyValueList, ProviderBadges, QuickActionBar,
} from './InspectorHelpers';

interface InspectorDrawerProps {
  contact: CanonicalContact | null;
  isNew: boolean;
  initialShowParse?: boolean;
  expandCanvas?: boolean;
  backLabel?: string;
  directICloudEnabled?: boolean;
  groups?: ContactGroup[];
  saving: boolean;
  conflictMessage: string | null;
  onSave: (draft: CanonicalContact) => Promise<void>;
  onDelete: (contactId: string) => Promise<void>;
  onUploadAvatar?: (contactId: string, file: File) => Promise<CanonicalContact>;
  onReloadConflict: () => Promise<void>;
  onFilterCompany?: (company: string) => void;
  onClose: () => void;
}

const formatAddress = (a: AddressEntry): string =>
  (a.formatted ?? '').trim() || [a.street, a.city, a.state, a.zip, a.country].filter(Boolean).join(', ');

export const InspectorDrawer: React.FC<InspectorDrawerProps> = ({
  contact, isNew, initialShowParse = false, expandCanvas = false, backLabel = 'Back',
  directICloudEnabled = false, groups = [],
  saving, conflictMessage, onSave, onDelete, onUploadAvatar, onReloadConflict, onFilterCompany, onClose,
}) => {
  const [draft, setDraft] = useState<CanonicalContact | null>(contact);
  const [showParse, setShowParse] = useState(initialShowParse);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [avatarUploading, setAvatarUploading] = useState(false);
  const [avatarError, setAvatarError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const lastContactKeyRef = useRef<string | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  const isDirty = useMemo(
    () => Boolean(contact && draft && (isNew || JSON.stringify(draft) !== JSON.stringify(contact))),
    [contact, draft, isNew],
  );

  useEffect(() => {
    const nextKey = contact ? `${contact.id}:${isNew ? '1' : '0'}:${initialShowParse ? '1' : '0'}` : null;
    if (!contact) {
      lastContactKeyRef.current = null;
      setDraft(null);
      setShowParse(false);
      setAvatarError(null);
      return;
    }
    const isSameSelection = lastContactKeyRef.current === nextKey;
    lastContactKeyRef.current = nextKey;

    if (!isSameSelection) {
      setDraft(structuredClone(contact));
      setShowParse(initialShowParse);
      setAvatarError(null);
      return;
    }

    // Same contact updated in the background (e.g. auto-sync or avatar upload):
    // preserve unsaved draft edits if dirty; otherwise refresh cleanly.
    setDraft((prev) => {
      if (!prev) return structuredClone(contact);
      const dirtyNow = isNew || JSON.stringify(prev) !== JSON.stringify(contact);
      if (!dirtyNow) return structuredClone(contact);
      return {
        ...prev,
        photo_url: contact.photo_url,
        avatar_url: contact.avatar_url,
        avatar_hash: contact.avatar_hash,
        etag: contact.etag,
        is_unsynced: contact.is_unsynced,
        links: contact.links,
        source_accounts: contact.source_accounts,
      };
    });
  }, [contact, isNew, initialShowParse]);

  useEffect(() => () => {
    if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
  }, []);

  if (!draft) return null;

  const handleAvatarFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file || !onUploadAvatar || isNew) return;
    setAvatarUploading(true);
    setAvatarError(null);
    try {
      const updated = await onUploadAvatar(draft.id, file);
      setDraft((prev) => (
        prev
          ? {
            ...prev,
            photo_url: updated.photo_url,
            avatar_url: updated.avatar_url,
            avatar_hash: updated.avatar_hash,
            is_unsynced: updated.is_unsynced,
          }
          : prev
      ));
    } catch (err) {
      setAvatarError(err instanceof Error ? err.message : 'Photo upload failed');
    } finally {
      setAvatarUploading(false);
    }
  };

  const handleCopy = (key: string, text: string) => {
    navigator.clipboard?.writeText(text).catch(() => {});
    setCopiedKey(key);
    if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
    copyTimerRef.current = window.setTimeout(() => {
      copyTimerRef.current = null;
      setCopiedKey((prev) => (prev === key ? null : prev));
    }, 1500);
  };

  const applyParsedDiff = (patch: ParsedContactPatch) => {
    setDraft((prev) => {
      if (!prev) return prev;
      const existingEmails = new Set(prev.emails.map((e) => e.email.toLowerCase()));
      const existingPhones = new Set(prev.phones.map((p) => p.number));
      return {
        ...prev,
        first_name: patch.first_name || prev.first_name,
        last_name: patch.last_name || prev.last_name,
        company: patch.company || prev.company,
        title: patch.title || prev.title,
        emails: [...prev.emails, ...patch.emails.filter((e) => !existingEmails.has(e.email.toLowerCase()))],
        phones: [...prev.phones, ...patch.phones.filter((p) => !existingPhones.has(p.number))],
      };
    });
    setShowParse(false);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (saving) return;
    await onSave(draft);
  };

  const fullName = `${draft.first_name} ${draft.last_name}`.trim() || 'Unnamed Contact';
  const companyName = (draft.company ?? '').trim();
  const assignedGroupIds = draft.groups ?? [];
  const assignedGroups = groups.filter((g) => assignedGroupIds.includes(g.id));
  const availableGroups = groups.filter((g) => !assignedGroupIds.includes(g.id));
  const addresses = draft.addresses ?? [];

  return (
    <aside className={`${expandCanvas ? 'flex-1 min-w-0' : 'w-full max-w-md shrink-0'} overflow-x-hidden border-l border-slate-200/80 dark:border-slate-800 bg-white dark:bg-[#111827] flex flex-col h-full`}>
      <div className="h-12 px-4 border-b border-slate-200/80 dark:border-slate-800 flex items-center justify-between gap-2 bg-[#F8FAFC] dark:bg-[#0B0F17] shrink-0">
        <div className="flex items-center gap-2 min-w-0">
          <button
            type="button"
            onClick={onClose}
            className="inline-flex items-center gap-1 h-7 px-2 rounded-md text-xs font-medium text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white hover:bg-slate-200/60 dark:hover:bg-slate-700/70 transition-colors shrink-0"
          >
            <ArrowLeft className="w-3.5 h-3.5" />
            <span>{backLabel}</span>
          </button>
          <span className="h-3.5 w-px bg-slate-200/90 dark:bg-slate-700/80 shrink-0" />
          <h2 className="text-xs font-semibold text-slate-900 dark:text-slate-100 truncate">
            {isNew ? 'New Contact' : fullName}
          </h2>
          {isDirty && !isNew && (
            <span className="inline-flex items-center px-1.5 py-0.5 rounded-[5px] text-[10px] font-medium bg-amber-50/90 text-amber-700 dark:text-amber-300 ring-1 ring-inset ring-amber-200/80 dark:ring-amber-500/30 shrink-0">
              Unsaved
            </span>
          )}
          {!isNew && contact?.is_unsynced && (
            <span
              title="Local changes have not been pushed to connected sources yet"
              className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-[5px] text-[10px] font-medium bg-amber-50/80 text-amber-700 dark:bg-amber-500/15 dark:text-amber-300 ring-1 ring-inset ring-amber-200/80 dark:ring-amber-500/30 shrink-0"
            >
              <span className="w-1.5 h-1.5 rounded-full bg-amber-500" aria-hidden="true" />
              Unsynced
            </span>
          )}
        </div>
        <div className="flex items-center gap-1 shrink-0">
          <button
            type="button"
            onClick={() => setShowParse((v) => !v)}
            className={`inline-flex items-center gap-1 h-7 px-2.5 rounded-md text-xs font-medium border transition-colors ${
              showParse
                ? 'bg-slate-900 text-white border-slate-900 dark:bg-slate-100 dark:text-slate-900 dark:border-slate-100'
                : 'bg-white dark:bg-[#111827] text-slate-700 dark:text-slate-300 border-slate-200/80 dark:border-slate-800 hover:bg-slate-50 dark:hover:bg-slate-800/70 hover:border-slate-300 dark:hover:border-slate-600'
            }`}
          >
            <Sparkles className="w-3 h-3" />
            <span>Smart Fill</span>
          </button>
          <button
            type="button"
            onClick={onClose}
            className="inline-flex items-center justify-center w-7 h-7 rounded-md text-slate-400 dark:text-slate-500 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-200/60 dark:hover:bg-slate-700/70 transition-colors"
            title="Close inspector"
            aria-label="Close inspector"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      <QuickActionBar
        contact={draft}
        copiedKey={copiedKey}
        onCopy={handleCopy}
        onTogglePin={() => setDraft({ ...draft, pinned: !draft.pinned })}
      />

      <form onSubmit={handleSubmit} className="flex-1 overflow-y-auto custom-scrollbar flex flex-col">
        <div className="p-5 space-y-5 flex-1 max-w-2xl w-full">
          {/* Identity Header */}
          <div className="flex items-start gap-3.5 pb-4 border-b border-slate-100 dark:border-slate-800/80">
            <div className="shrink-0">
              <ContactAvatar
                contact={draft}
                size="lg"
                uploading={avatarUploading}
                onClick={!isNew && onUploadAvatar ? () => fileInputRef.current?.click() : undefined}
                title={isNew ? 'Save contact first to upload a photo' : 'Click to upload photo'}
              />
              <input
                ref={fileInputRef}
                type="file"
                accept="image/*"
                onChange={handleAvatarFileChange}
                className="hidden"
                aria-label="Upload contact photo"
              />
            </div>
            <div className="min-w-0 flex-1 space-y-1.5">
              {avatarError && (
                <p className="text-[11px] text-rose-600 dark:text-rose-400">{avatarError}</p>
              )}
              <div className="text-base font-semibold tracking-tight text-slate-900 dark:text-slate-100 truncate">
                {isNew && !draft.first_name && !draft.last_name ? 'New Contact' : fullName}
              </div>
              <div className="flex flex-wrap items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400">
                {(draft.title ?? '').trim() && (
                  <span className="truncate">{draft.title}</span>
                )}
                {(draft.title ?? '').trim() && companyName && (
                  <span className="text-slate-300 dark:text-slate-600">·</span>
                )}
                {companyName && (
                  onFilterCompany ? (
                    <button
                      type="button"
                      onClick={() => onFilterCompany(companyName)}
                      title={`Filter contact list to everyone at ${companyName}`}
                      className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-xs font-medium bg-slate-100/90 dark:bg-slate-800/80 text-slate-700 dark:text-slate-300 ring-1 ring-inset ring-slate-200/90 dark:ring-slate-700/80 hover:bg-blue-50 dark:hover:bg-blue-500/20 hover:text-blue-700 hover:ring-blue-200/80 transition-colors"
                    >
                      <Building2 className="w-3 h-3 shrink-0" />
                      <span className="truncate max-w-[200px]">{companyName}</span>
                    </button>
                  ) : (
                    <span className="inline-flex items-center gap-1 text-slate-700 dark:text-slate-300 font-medium">
                      <Building2 className="w-3 h-3 text-slate-400 dark:text-slate-500" />
                      {companyName}
                    </span>
                  )
                )}
              </div>
              <div className="pt-0.5">
                <ProviderBadges contact={draft} directICloudEnabled={directICloudEnabled} />
              </div>
            </div>
          </div>

          {conflictMessage && (
            <div className="rounded-xl border border-amber-200/90 bg-amber-50/70 p-3 space-y-2">
              <div className="flex items-start gap-2 text-xs text-amber-900">
                <AlertTriangle className="w-4 h-4 text-amber-600 dark:text-amber-400 shrink-0 mt-0.5" />
                <div>
                  <p className="font-semibold">409 ETag Sync Conflict</p>
                  <p className="text-amber-800/90 mt-0.5">{conflictMessage}</p>
                </div>
              </div>
              <button
                type="button"
                onClick={onReloadConflict}
                className="inline-flex items-center gap-1.5 h-7 px-2.5 rounded-md text-xs font-medium bg-white dark:bg-[#111827] border border-amber-300/80 text-amber-800 dark:text-amber-300 hover:bg-amber-100/60 transition-colors"
              >
                <RefreshCw className="w-3 h-3" /> Reload Latest Version
              </button>
            </div>
          )}

          {showParse && (
            <QuickParseDrawer current={draft} onApply={applyParsedDiff} onClose={() => setShowParse(false)} />
          )}

          {/* Core Identity Fields — Click to Edit Inline */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <InlineEditableField
              label="First Name"
              value={draft.first_name}
              placeholder="Add first name..."
              required
              startEditing={isNew && !draft.first_name}
              onCommit={(val) => setDraft({ ...draft, first_name: val })}
            />
            <InlineEditableField
              label="Last Name"
              value={draft.last_name}
              placeholder="Add last name..."
              startEditing={isNew && !draft.last_name}
              onCommit={(val) => setDraft({ ...draft, last_name: val })}
            />
            <InlineEditableField
              label="Title"
              value={draft.title ?? ''}
              placeholder="Add role or title..."
              onCommit={(val) => setDraft({ ...draft, title: val })}
            />
            <InlineEditableField
              label="Company"
              value={draft.company ?? ''}
              placeholder="Add company..."
              onCommit={(val) => setDraft({ ...draft, company: val })}
              onFilterAction={onFilterCompany && companyName ? () => onFilterCompany(companyName) : undefined}
              filterActionTitle={companyName ? `Show all contacts at ${companyName}` : undefined}
            />
          </div>

          <div className="border-t border-slate-100 dark:border-slate-800/80 pt-4 space-y-4">
            <KeyValueList
              title="Emails"
              placeholder="name@company.com"
              actionKind="email"
              copiedKey={copiedKey}
              startEditing={isNew}
              onCopy={handleCopy}
              items={draft.emails.map((e) => ({ label: e.label, value: e.email }))}
              onAdd={() => setDraft({ ...draft, emails: [...draft.emails, { label: 'Work', email: '' }] })}
              onChange={(i, field, val) => setDraft({
                ...draft,
                emails: draft.emails.map((x, idx) => (idx === i ? { ...x, [field === 'label' ? 'label' : 'email']: val } : x)),
              })}
              onRemove={(i) => setDraft({ ...draft, emails: draft.emails.filter((_, idx) => idx !== i) })}
            />

            <KeyValueList
              title="Phone Numbers"
              placeholder="+14155550100"
              mono
              actionKind="phone"
              copiedKey={copiedKey}
              startEditing={isNew}
              onCopy={handleCopy}
              items={draft.phones.map((p) => ({ label: p.label, value: p.number }))}
              onAdd={() => setDraft({ ...draft, phones: [...draft.phones, { label: 'Mobile', number: '' }] })}
              onChange={(i, field, val) => setDraft({
                ...draft,
                phones: draft.phones.map((x, idx) => (idx === i ? { ...x, [field === 'label' ? 'label' : 'number']: val } : x)),
              })}
              onRemove={(i) => setDraft({ ...draft, phones: draft.phones.filter((_, idx) => idx !== i) })}
            />

            <KeyValueList
              title="Addresses"
              placeholder="Street, City, State ZIP"
              actionKind="address"
              copiedKey={copiedKey}
              onCopy={handleCopy}
              items={addresses.map((a) => ({ label: a.label, value: formatAddress(a) }))}
              onAdd={() => setDraft({ ...draft, addresses: [...addresses, { label: 'Work', formatted: '' }] })}
              onChange={(i, field, val) => setDraft({
                ...draft,
                addresses: addresses.map((x, idx) => (
                  idx === i
                    ? field === 'label'
                      ? { ...x, label: val }
                      : { ...x, formatted: val, street: null, city: null, state: null, zip: null, country: null }
                    : x
                )),
              })}
              onRemove={(i) => setDraft({ ...draft, addresses: addresses.filter((_, idx) => idx !== i) })}
            />
          </div>

          {/* Workspace Profile (Work / Personal / Shared) */}
          <div className="border-t border-slate-100 dark:border-slate-800/80 pt-4 space-y-1.5">
            <div className="flex items-center justify-between">
              <span className="text-[11px] font-medium text-slate-500 dark:text-slate-400">Workspace Separation</span>
              <span className="text-[10px] text-slate-400 dark:text-slate-500">Controls which accounts sync this contact</span>
            </div>
            <div className="inline-flex rounded-lg border border-slate-200 dark:border-slate-700/80 bg-slate-50 dark:bg-slate-900/60 p-0.5">
              {([
                ['shared', 'Shared (All)'],
                ['work', 'Work'],
                ['personal', 'Personal'],
              ] as const).map(([val, label]) => {
                const active = (draft.profile ?? 'shared') === val;
                return (
                  <button
                    key={val}
                    type="button"
                    onClick={() => setDraft({ ...draft, profile: val })}
                    className={`px-2.5 py-1 rounded-md text-xs font-semibold transition ${
                      active
                        ? val === 'work'
                          ? 'bg-indigo-600 text-white shadow-xs'
                          : val === 'personal'
                            ? 'bg-teal-600 text-white shadow-xs'
                            : 'bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 shadow-xs'
                        : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200'
                    }`}
                  >
                    {label}
                  </button>
                );
              })}
            </div>
          </div>

          {/* Groups & Lists */}
          {groups.length > 0 && (
            <div className="border-t border-slate-100 dark:border-slate-800/80 pt-4 space-y-2">
              <span className="text-[11px] font-medium text-slate-500 dark:text-slate-400">Groups &amp; Lists</span>
              {assignedGroups.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {assignedGroups.map((grp) => (
                    <span
                      key={grp.id}
                      className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-medium bg-slate-100/90 dark:bg-slate-800/80 text-slate-700 dark:text-slate-300 ring-1 ring-inset ring-slate-200/80 dark:ring-slate-700/80"
                    >
                      {grp.name}
                      <button
                        type="button"
                        onClick={() => setDraft({ ...draft, groups: assignedGroupIds.filter((id) => id !== grp.id) })}
                        aria-label={`Remove from ${grp.name}`}
                        className="text-slate-400 dark:text-slate-500 hover:text-slate-700 dark:hover:text-slate-200 transition-colors"
                      >
                        <X className="w-3 h-3" />
                      </button>
                    </span>
                  ))}
                </div>
              )}
              {availableGroups.length > 0 && (
                <select
                  value=""
                  aria-label="Add to group or list"
                  onChange={(e) => {
                    const gid = e.target.value;
                    if (!gid || assignedGroupIds.includes(gid)) return;
                    setDraft({ ...draft, groups: [...assignedGroupIds, gid] });
                  }}
                  className="w-full h-8 px-2.5 text-xs bg-white dark:bg-[#111827] border border-slate-200/80 dark:border-slate-800 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-400 text-slate-700 dark:text-slate-300"
                >
                  <option value="">Add to group...</option>
                  {availableGroups.map((g) => (
                    <option key={g.id} value={g.id}>{g.name}</option>
                  ))}
                </select>
              )}
            </div>
          )}

          {/* Notes — Click to Edit Inline */}
          <div className="border-t border-slate-100 dark:border-slate-800/80 pt-4">
            <InlineEditableField
              label="Notes"
              value={draft.notes ?? ''}
              placeholder="Click to add context, meeting notes, or reminders..."
              multiline
              onCommit={(val) => setDraft({ ...draft, notes: val })}
            />
          </div>
        </div>

        {/* Sticky Footer Bar */}
        <div className="sticky bottom-0 px-5 py-3 border-t border-slate-200/80 dark:border-slate-800 bg-white/95 dark:bg-[#111827]/95 backdrop-blur-sm flex items-center justify-between gap-2 shrink-0">
          {!isNew ? (
            <button
              type="button"
              onClick={() => onDelete(draft.id)}
              className="inline-flex items-center gap-1.5 h-8 px-2.5 rounded-lg text-xs font-medium text-slate-500 dark:text-slate-400 hover:text-rose-600 hover:bg-rose-50 dark:hover:bg-rose-500/20 transition-colors"
            >
              <Trash2 className="w-3.5 h-3.5" />
              <span>Delete</span>
            </button>
          ) : (
            <span className="text-[11px] text-slate-400 dark:text-slate-500">Click any field to edit · Esc cancels</span>
          )}
          <div className="flex items-center gap-2">
            {isDirty && !isNew && (
              <button
                type="button"
                onClick={() => setDraft(contact ? structuredClone(contact) : null)}
                className="h-8 px-3 rounded-lg text-xs font-medium text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
              >
                Revert
              </button>
            )}
            <button
              type="submit"
              disabled={saving}
              className="inline-flex items-center gap-1.5 h-8 px-3.5 rounded-lg text-xs font-medium bg-[#2563EB] text-white hover:bg-blue-700 active:bg-blue-800 disabled:opacity-50 transition-colors"
            >
              {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
              <span>{isNew ? 'Create Contact' : 'Save Changes'}</span>
            </button>
          </div>
        </div>
      </form>
    </aside>
  );
};
