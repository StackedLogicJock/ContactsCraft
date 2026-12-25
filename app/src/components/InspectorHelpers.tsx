import React, { useEffect, useRef, useState } from 'react';
import {
  Check, Copy, Filter, Mail, MapPin, Pencil, Phone, Pin, PinOff, Plus, X,
} from 'lucide-react';
import { CanonicalContact, ProviderId } from '../types';
import { ProviderIcon } from './ProviderIcon';

export const PROVIDER_BADGE_STYLES: Record<ProviderId, { label: string; className: string; dot: string }> = {
  google: {
    label: 'Google',
    className: 'bg-emerald-50/90 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 ring-1 ring-inset ring-emerald-200/90 dark:ring-emerald-500/35',
    dot: 'bg-emerald-500',
  },
  m365: {
    label: 'M365',
    className: 'bg-violet-50/90 dark:bg-violet-500/15 text-violet-700 dark:text-violet-300 ring-1 ring-inset ring-violet-200/90 dark:ring-violet-500/35',
    dot: 'bg-violet-500',
  },
  icloud: {
    label: 'iCloud',
    className: 'bg-sky-50/90 dark:bg-sky-500/15 text-sky-700 dark:text-sky-300 ring-1 ring-inset ring-sky-200/90 dark:ring-sky-500/35',
    dot: 'bg-sky-500',
  },
  macos: {
    label: 'macOS (Local)',
    className: 'bg-slate-100/90 dark:bg-slate-800/80 text-slate-700 dark:text-slate-300 ring-1 ring-inset ring-slate-200/90 dark:ring-slate-700/80',
    dot: 'bg-slate-500',
  },
};

const PROVIDER_DISPLAY_ORDER: ProviderId[] = ['google', 'm365', 'icloud', 'macos'];

export interface DisplayProviderBadge {
  provider: ProviderId;
  label: string;
  detail?: string;
  bridgedViaMacOS?: boolean;
}

export function getLinkedProviders(
  contact: CanonicalContact,
  directICloudEnabled = false,
): DisplayProviderBadge[] {
  const seen = new Map<ProviderId, string | undefined>();
  for (const [key, link] of Object.entries(contact.links ?? {})) {
    const provider = (link?.provider ?? key).toLowerCase() as ProviderId;
    if (provider in PROVIDER_BADGE_STYLES) {
      seen.set(provider, link?.remote_id ? `ID: ${link.remote_id}` : undefined);
    }
  }
  for (const [src, remoteId] of Object.entries(contact.source_accounts ?? {})) {
    const key = src.toLowerCase() as ProviderId;
    if (key in PROVIDER_BADGE_STYLES && !seen.has(key)) {
      seen.set(key, remoteId ? `ID: ${remoteId}` : undefined);
    }
  }

  const collapseICloudMacOS = !directICloudEnabled && seen.has('icloud') && seen.has('macos');
  const badges: DisplayProviderBadge[] = [];
  for (const provider of PROVIDER_DISPLAY_ORDER) {
    if (!seen.has(provider)) continue;
    if (collapseICloudMacOS && provider === 'macos') continue;
    if (collapseICloudMacOS && provider === 'icloud') {
      const detail = [seen.get('icloud'), seen.get('macos')].filter(Boolean).join(' · ') || undefined;
      badges.push({
        provider: 'icloud',
        label: 'iCloud · macOS (Local)',
        detail,
        bridgedViaMacOS: true,
      });
      continue;
    }
    badges.push({
      provider,
      label: PROVIDER_BADGE_STYLES[provider].label,
      detail: seen.get(provider),
    });
  }
  return badges;
}

export const ProviderBadges: React.FC<{
  contact: CanonicalContact;
  compact?: boolean;
  directICloudEnabled?: boolean;
}> = ({
  contact, compact = false, directICloudEnabled = false,
}) => {
  const providers = getLinkedProviders(contact, directICloudEnabled);
  if (providers.length === 0) {
    return compact ? (
      <span className="inline-flex items-center px-1.5 py-0.5 rounded-[5px] text-[10px] font-medium bg-slate-100/80 dark:bg-slate-800/80 text-slate-500 dark:text-slate-400 ring-1 ring-inset ring-slate-200/80 dark:ring-slate-700/80 leading-none">
        Local
      </span>
    ) : (
      <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-[6px] text-[10px] font-medium bg-slate-100/80 dark:bg-slate-800/80 text-slate-500 dark:text-slate-400 ring-1 ring-inset ring-slate-200/80 dark:ring-slate-700/80">
        Local Hub Only
      </span>
    );
  }
  return (
    <div className="flex flex-wrap items-center gap-1">
      {providers.map(({ provider, label, detail, bridgedViaMacOS }) => {
        const style = PROVIDER_BADGE_STYLES[provider];
        const tooltip = bridgedViaMacOS
          ? detail
            ? `iCloud bridged via Local macOS Contacts (${detail})`
            : 'iCloud bridged via Local macOS Contacts'
          : detail
            ? `${label} (${detail})`
            : `Synced with ${label}`;
        return (
          <span
            key={provider}
            title={tooltip}
            className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded-[5px] text-[10px] font-medium leading-none whitespace-nowrap ${style.className}`}
          >
            <ProviderIcon provider={provider} className={compact ? 'w-3 h-3 shrink-0' : 'w-3.5 h-3.5 shrink-0'} />
            {label}
          </span>
        );
      })}
    </div>
  );
};

export function formatVCardSummary(c: CanonicalContact): string {
  const lines = [
    `${c.first_name} ${c.last_name}`.trim(),
    [c.title, c.company].filter(Boolean).join(' · '),
    ...c.phones.filter((p) => p.number).map((p) => `${p.label}: ${p.number}`),
    ...c.emails.filter((e) => e.email).map((e) => `${e.label}: ${e.email}`),
    ...c.addresses
      .map((a) => a.formatted || [a.street, a.city, a.state, a.zip, a.country].filter(Boolean).join(', '))
      .filter(Boolean)
      .map((addr) => `Address: ${addr}`),
  ].filter(Boolean);
  return lines.join('\n');
}

interface QuickActionBarProps {
  contact: CanonicalContact;
  copiedKey: string | null;
  onCopy: (key: string, text: string) => void;
  onTogglePin: () => void;
}

export const QuickActionBar: React.FC<QuickActionBarProps> = ({
  contact, copiedKey, onCopy, onTogglePin,
}) => {
  const primaryEmail = contact.emails.find((e) => e.email.trim())?.email;
  const primaryPhone = contact.phones.find((p) => p.number.trim())?.number;
  const summaryCopied = copiedKey === 'summary';

  const baseCls =
    'flex items-center justify-center gap-1.5 h-8 px-2 rounded-lg text-[11px] font-medium transition-colors border';
  const enabledCls = 'bg-white dark:bg-[#111827] border-slate-200/80 dark:border-slate-800 text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800/70 hover:border-slate-300/90 dark:hover:border-slate-600 hover:text-slate-900 dark:hover:text-white';
  const disabledCls = 'bg-slate-50/70 dark:bg-slate-900/60 border-slate-200/50 dark:border-slate-800/70 text-slate-300 dark:text-slate-600 cursor-not-allowed';

  return (
    <div className="px-4 py-2.5 border-b border-slate-200/80 dark:border-slate-800 bg-[#F8FAFC] dark:bg-[#0B0F17] grid grid-cols-4 gap-1.5 shrink-0">
      <a
        href={primaryEmail ? `mailto:${primaryEmail}` : undefined}
        aria-disabled={!primaryEmail}
        onClick={(e) => !primaryEmail && e.preventDefault()}
        className={`${baseCls} ${primaryEmail ? enabledCls : disabledCls}`}
      >
        <Mail className="w-3.5 h-3.5 shrink-0" />
        <span className="truncate">Email</span>
      </a>
      <a
        href={primaryPhone ? `tel:${primaryPhone}` : undefined}
        aria-disabled={!primaryPhone}
        onClick={(e) => !primaryPhone && e.preventDefault()}
        className={`${baseCls} ${primaryPhone ? enabledCls : disabledCls}`}
      >
        <Phone className="w-3.5 h-3.5 shrink-0" />
        <span className="truncate">Call</span>
      </a>
      <button
        type="button"
        title="Copy Contact Summary"
        onClick={() => onCopy('summary', formatVCardSummary(contact))}
        className={`${baseCls} ${summaryCopied ? 'bg-emerald-50/80 dark:bg-emerald-500/15 border-emerald-200/80 dark:border-emerald-500/30 text-emerald-700 dark:text-emerald-300' : enabledCls}`}
      >
        {summaryCopied ? <Check className="w-3.5 h-3.5 shrink-0" /> : <Copy className="w-3.5 h-3.5 shrink-0" />}
        <span className="truncate">{summaryCopied ? 'Copied' : 'Copy'}</span>
      </button>
      <button
        type="button"
        onClick={onTogglePin}
        className={`${baseCls} ${
          contact.pinned
            ? 'bg-amber-50/80 dark:bg-amber-500/15 border-amber-200/80 dark:border-amber-500/30 text-amber-800 dark:text-amber-300 hover:bg-amber-100/80'
            : enabledCls
        }`}
      >
        {contact.pinned ? <PinOff className="w-3.5 h-3.5 shrink-0" /> : <Pin className="w-3.5 h-3.5 shrink-0" />}
        <span className="truncate">{contact.pinned ? 'Unpin' : 'Pin'}</span>
      </button>
    </div>
  );
};

interface InlineEditableFieldProps {
  label: string;
  value: string;
  placeholder: string;
  multiline?: boolean;
  mono?: boolean;
  required?: boolean;
  startEditing?: boolean;
  onCommit: (next: string) => void;
  onFilterAction?: () => void;
  filterActionTitle?: string;
}

export const InlineEditableField: React.FC<InlineEditableFieldProps> = ({
  label,
  value,
  placeholder,
  multiline = false,
  mono = false,
  required = false,
  startEditing = false,
  onCommit,
  onFilterAction,
  filterActionTitle,
}) => {
  const [editing, setEditing] = useState(startEditing);
  const [draft, setDraft] = useState(value);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const areaRef = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    setDraft(value);
  }, [value]);

  useEffect(() => {
    if (startEditing) setEditing(true);
  }, [startEditing]);

  useEffect(() => {
    if (!editing) return;
    if (multiline) areaRef.current?.focus();
    else {
      inputRef.current?.focus();
      inputRef.current?.select();
    }
  }, [editing, multiline]);

  const commit = () => {
    const trimmed = draft;
    if (required && !trimmed.trim()) {
      setDraft(value);
      setEditing(false);
      return;
    }
    if (trimmed !== value) onCommit(trimmed);
    setEditing(false);
  };

  const cancel = () => {
    setDraft(value);
    setEditing(false);
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      cancel();
      return;
    }
    if (e.key === 'Enter' && (!multiline || e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      e.stopPropagation();
      commit();
    }
  };

  const editorCls =
    `w-full px-2.5 py-1.5 text-xs bg-white dark:bg-[#111827] border border-blue-400 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/20 text-slate-900 dark:text-slate-100 ${mono ? 'font-mono tabular-nums' : ''}`;

  return (
    <div className="space-y-1 min-w-0">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[11px] font-medium text-slate-500 dark:text-slate-400">{label}</span>
        {onFilterAction && value.trim() && !editing && (
          <button
            type="button"
            onClick={onFilterAction}
            title={filterActionTitle}
            className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-[5px] text-[10px] font-medium text-slate-500 dark:text-slate-400 hover:text-blue-700 dark:hover:text-blue-300 hover:bg-blue-50/80 dark:hover:bg-blue-500/15 ring-1 ring-inset ring-transparent hover:ring-blue-200/70 dark:hover:ring-blue-500/30 transition-colors"
          >
            <Filter className="w-2.5 h-2.5" />
            <span>Filter org</span>
          </button>
        )}
      </div>

      {editing ? (
        multiline ? (
          <div className="space-y-1">
            <textarea
              ref={areaRef}
              rows={3}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onBlur={commit}
              onKeyDown={handleKeyDown}
              placeholder={placeholder}
              className={editorCls}
            />
            <div className="flex items-center justify-end gap-2 text-[10px] text-slate-400 dark:text-slate-500">
              <span><kbd className="font-mono">⌘↵</kbd> commit</span>
              <span><kbd className="font-mono">Esc</kbd> cancel</span>
            </div>
          </div>
        ) : (
          <input
            ref={inputRef}
            type="text"
            value={draft}
            required={required}
            onChange={(e) => setDraft(e.target.value)}
            onBlur={commit}
            onKeyDown={handleKeyDown}
            placeholder={placeholder}
            className={editorCls}
          />
        )
      ) : (
        <div
          role="button"
          tabIndex={0}
          onClick={() => setEditing(true)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' || e.key === ' ') {
              e.preventDefault();
              setEditing(true);
            }
          }}
          title="Click to edit inline"
          className={`group flex items-start justify-between gap-2 px-2.5 py-1.5 rounded-lg border border-transparent hover:border-slate-200/90 hover:bg-slate-50/90 cursor-text transition-colors ${
            multiline ? 'min-h-[60px]' : 'min-h-[32px] items-center'
          }`}
        >
          <span
            className={`text-xs flex-1 min-w-0 break-words ${
              value.trim() ? 'text-slate-900 dark:text-slate-100' : 'text-slate-400 dark:text-slate-500'
            } ${mono ? 'font-mono tabular-nums' : ''} ${multiline ? 'whitespace-pre-wrap leading-relaxed' : 'truncate'}`}
          >
            {value.trim() || placeholder}
          </span>
          <Pencil className="w-3 h-3 text-slate-300 dark:text-slate-600 opacity-0 group-hover:opacity-100 transition-opacity shrink-0 mt-0.5" />
        </div>
      )}
    </div>
  );
};

interface KeyValueListProps {
  title: string;
  placeholder: string;
  mono?: boolean;
  actionKind?: 'email' | 'phone' | 'address';
  copiedKey: string | null;
  items: { label: string; value: string }[];
  startEditing?: boolean;
  onCopy: (key: string, text: string) => void;
  onAdd: () => void;
  onChange: (idx: number, field: 'label' | 'value', val: string) => void;
  onRemove: (idx: number) => void;
}

export const KeyValueList: React.FC<KeyValueListProps> = ({
  title,
  placeholder,
  mono,
  actionKind,
  copiedKey,
  items,
  startEditing = false,
  onCopy,
  onAdd,
  onChange,
  onRemove,
}) => {
  const [editingIdx, setEditingIdx] = useState<number | null>(null);
  const [draftValue, setDraftValue] = useState('');
  const [draftLabel, setDraftLabel] = useState('');
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (editingIdx !== null) {
      inputRef.current?.focus();
      inputRef.current?.select();
    }
  }, [editingIdx]);

  const beginEdit = (idx: number, item: { label: string; value: string }) => {
    setEditingIdx(idx);
    setDraftValue(item.value);
    setDraftLabel(item.label);
  };

  const commitEdit = (idx: number) => {
    const cur = items[idx];
    if (cur) {
      if (draftLabel !== cur.label) onChange(idx, 'label', draftLabel);
      if (draftValue !== cur.value) onChange(idx, 'value', draftValue);
    }
    setEditingIdx(null);
  };

  const cancelEdit = () => {
    setEditingIdx(null);
  };

  const handleAddClick = () => {
    const nextIdx = items.length;
    onAdd();
    setDraftLabel(actionKind === 'email' ? 'Work' : actionKind === 'phone' ? 'Mobile' : 'Work');
    setDraftValue('');
    setEditingIdx(nextIdx);
  };

  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between">
        <span className="text-[11px] font-medium text-slate-500 dark:text-slate-400">{title}</span>
        <button
          type="button"
          onClick={handleAddClick}
          className="inline-flex items-center gap-0.5 text-[11px] font-medium text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white transition-colors"
        >
          <Plus className="w-3 h-3" /> Add
        </button>
      </div>

      {items.length === 0 ? (
        <button
          type="button"
          onClick={handleAddClick}
          className="w-full px-2.5 py-2 rounded-lg border border-dashed border-slate-200/90 dark:border-slate-700/80 text-left text-xs text-slate-400 dark:text-slate-500 hover:border-slate-300 dark:hover:border-slate-600 hover:text-slate-600 transition-colors"
        >
          + Add {title.toLowerCase()}
        </button>
      ) : (
        <div className="space-y-1">
          {items.map((item, i) => {
            const key = `${title}-${i}`;
            const isCopied = copiedKey === key;
            const isRowEditing = editingIdx === i || (startEditing && !item.value.trim());
            const trimmedVal = item.value.trim();

            if (isRowEditing) {
              return (
                <div key={i} className="flex items-center gap-1.5">
                  <input
                    value={editingIdx === i ? draftLabel : item.label}
                    onChange={(e) => {
                      if (editingIdx === i) setDraftLabel(e.target.value);
                      else onChange(i, 'label', e.target.value);
                    }}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        e.preventDefault();
                        e.stopPropagation();
                        commitEdit(i);
                      } else if (e.key === 'Escape') {
                        e.preventDefault();
                        e.stopPropagation();
                        cancelEdit();
                      }
                    }}
                    className="w-20 px-2 py-1.5 border border-slate-200/90 dark:border-slate-700/80 rounded-lg text-[11px] font-medium text-slate-600 dark:text-slate-400 bg-white dark:bg-[#111827] focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-400"
                    placeholder="Label"
                  />
                  <input
                    ref={editingIdx === i ? inputRef : undefined}
                    value={editingIdx === i ? draftValue : item.value}
                    onChange={(e) => {
                      if (editingIdx === i) setDraftValue(e.target.value);
                      else onChange(i, 'value', e.target.value);
                    }}
                    onBlur={() => {
                      if (editingIdx === i) commitEdit(i);
                    }}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        e.preventDefault();
                        e.stopPropagation();
                        commitEdit(i);
                      } else if (e.key === 'Escape') {
                        e.preventDefault();
                        e.stopPropagation();
                        cancelEdit();
                      }
                    }}
                    className={`flex-1 min-w-0 px-2.5 py-1.5 border border-blue-400 rounded-lg text-xs bg-white dark:bg-[#111827] text-slate-900 dark:text-slate-100 focus:outline-none focus:ring-2 focus:ring-blue-500/20 ${mono ? 'font-mono tabular-nums' : ''}`}
                    placeholder={placeholder}
                  />
                  <button
                    type="button"
                    onMouseDown={(e) => e.preventDefault()}
                    onClick={() => onRemove(i)}
                    title="Remove"
                    className="p-1.5 rounded-md text-slate-400 dark:text-slate-500 hover:text-rose-600 hover:bg-rose-50 dark:hover:bg-rose-500/20 transition-colors"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
              );
            }

            return (
              <div
                key={i}
                className="group flex items-center gap-1.5 pl-2.5 pr-1 py-1 rounded-lg border border-transparent hover:border-slate-200/90 hover:bg-slate-50/90 transition-colors"
              >
                <span className="w-16 shrink-0 text-[11px] font-medium text-slate-400 dark:text-slate-500 truncate">
                  {item.label || 'Other'}
                </span>
                <button
                  type="button"
                  onClick={() => beginEdit(i, item)}
                  title="Click to edit inline"
                  className={`flex-1 min-w-0 text-left text-xs truncate ${trimmedVal ? 'text-slate-800 dark:text-slate-200' : 'text-slate-400 dark:text-slate-500'} ${mono ? 'font-mono tabular-nums' : ''}`}
                >
                  {trimmedVal || placeholder}
                </button>

                <div className="flex items-center gap-0.5 shrink-0">
                  {trimmedVal && actionKind === 'email' && (
                    <a
                      href={`mailto:${trimmedVal}`}
                      title={`Email ${trimmedVal}`}
                      className="p-1 rounded-md text-slate-400 dark:text-slate-500 hover:text-blue-600 hover:bg-white dark:hover:bg-slate-800 transition-colors"
                    >
                      <Mail className="w-3.5 h-3.5" />
                    </a>
                  )}
                  {trimmedVal && actionKind === 'phone' && (
                    <a
                      href={`tel:${trimmedVal}`}
                      title={`Call ${trimmedVal}`}
                      className="p-1 rounded-md text-slate-400 dark:text-slate-500 hover:text-blue-600 hover:bg-white dark:hover:bg-slate-800 transition-colors"
                    >
                      <Phone className="w-3.5 h-3.5" />
                    </a>
                  )}
                  {trimmedVal && actionKind === 'address' && (
                    <span title="Street address" className="p-1 text-slate-300 dark:text-slate-600">
                      <MapPin className="w-3.5 h-3.5" />
                    </span>
                  )}
                  {trimmedVal && (
                    <button
                      type="button"
                      title={isCopied ? 'Copied' : `Copy ${title.toLowerCase()}`}
                      onClick={() => onCopy(key, trimmedVal)}
                      className={`inline-flex items-center gap-1 px-1.5 py-1 rounded-md text-[10px] font-medium transition-colors ${
                        isCopied
                          ? 'text-emerald-700 dark:text-emerald-300 bg-emerald-50/90 dark:bg-emerald-500/15 ring-1 ring-inset ring-emerald-200/80 dark:ring-emerald-500/30'
                          : 'text-slate-400 dark:text-slate-500 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-white dark:hover:bg-slate-800'
                      }`}
                    >
                      {isCopied ? (
                        <>
                          <Check className="w-3 h-3" />
                          <span>Copied</span>
                        </>
                      ) : (
                        <Copy className="w-3 h-3" />
                      )}
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => onRemove(i)}
                    title="Remove"
                    className="p-1 rounded-md text-slate-300 dark:text-slate-600 opacity-0 group-hover:opacity-100 hover:text-rose-600 hover:bg-rose-50 dark:hover:bg-rose-500/20 transition-all"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
