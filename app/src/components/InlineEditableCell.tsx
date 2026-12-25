import React, { useEffect, useRef, useState } from 'react';
import { Pencil } from 'lucide-react';
import { AddressEntry, CanonicalContact, ViewPreferences } from '../types';
import { parseAddressEntry } from '../addressUtils';

export type InlineEditField = 'name' | 'company' | 'email' | 'phone' | 'city' | 'title';

const formatDisplayName = (c: CanonicalContact, fmt: ViewPreferences['nameFormat']): string => {
  const first = (c.first_name ?? '').trim();
  const last = (c.last_name ?? '').trim();
  return fmt === 'last_first'
    ? [last, first].filter(Boolean).join(', ')
    : `${first} ${last}`.trim();
};

const buildFormattedAddress = (parts: {
  street?: string | null;
  city?: string | null;
  region?: string | null;
  postal?: string | null;
  country?: string | null;
}): string => {
  const regionPostal = [parts.region?.trim(), parts.postal?.trim()].filter(Boolean).join(' ');
  return [parts.street?.trim(), parts.city?.trim(), regionPostal, parts.country?.trim()]
    .filter(Boolean)
    .join(', ');
};

export const getInlineFieldValue = (
  contact: CanonicalContact,
  field: InlineEditField,
  nameFormat: ViewPreferences['nameFormat'],
): string => {
  switch (field) {
    case 'name':
      return formatDisplayName(contact, nameFormat);
    case 'company':
      return (contact.company ?? '').trim();
    case 'email':
      return (contact.emails[0]?.email ?? '').trim();
    case 'phone':
      return (contact.phones[0]?.number ?? '').trim();
    case 'city':
      return parseAddressEntry(contact.addresses?.[0]).city;
    case 'title':
      return (contact.title ?? '').trim();
  }
};

export const applyInlineEdit = (
  contact: CanonicalContact,
  field: InlineEditField,
  rawValue: string,
  nameFormat: ViewPreferences['nameFormat'],
): CanonicalContact | null => {
  const trimmed = rawValue.trim();
  const current = getInlineFieldValue(contact, field, nameFormat);
  if (trimmed === current) return null;

  switch (field) {
    case 'name': {
      if (!trimmed) return null;
      let firstName = '';
      let lastName = '';
      if (trimmed.includes(',')) {
        const idx = trimmed.indexOf(',');
        lastName = trimmed.slice(0, idx).trim();
        firstName = trimmed.slice(idx + 1).trim();
      } else {
        const parts = trimmed.split(/\s+/);
        firstName = parts[0] ?? '';
        lastName = parts.slice(1).join(' ');
      }
      return { ...contact, first_name: firstName, last_name: lastName };
    }

    case 'company':
      return { ...contact, company: trimmed || null };

    case 'title':
      return { ...contact, title: trimmed || null };

    case 'email': {
      const rest = contact.emails.slice(1);
      if (!trimmed) return { ...contact, emails: rest };
      const primary = contact.emails[0]
        ? { ...contact.emails[0], email: trimmed }
        : { label: 'work', email: trimmed };
      return { ...contact, emails: [primary, ...rest] };
    }

    case 'phone': {
      const rest = contact.phones.slice(1);
      if (!trimmed) return { ...contact, phones: rest };
      const primary = contact.phones[0]
        ? { ...contact.phones[0], number: trimmed }
        : { label: 'mobile', number: trimmed };
      return { ...contact, phones: [primary, ...rest] };
    }

    case 'city': {
      const existing = contact.addresses ?? [];
      const rest = existing.slice(1);
      if (existing.length === 0) {
        if (!trimmed) return null;
        const created: AddressEntry = { label: 'home', city: trimmed, formatted: trimmed };
        return { ...contact, addresses: [created] };
      }
      const first = existing[0];
      const parsed = parseAddressEntry(first);
      const street = first.street?.trim() || parsed.street || null;
      const region = first.region?.trim() || first.state?.trim() || parsed.region || null;
      const postal = first.postal_code?.trim() || first.zip?.trim() || parsed.postalCode || null;
      const country = first.country?.trim() || parsed.country || null;
      const city = trimmed || null;
      const formatted = buildFormattedAddress({ street, city, region, postal, country });
      if (!formatted && !street && !city && !region && !postal && !country) {
        return { ...contact, addresses: rest };
      }
      const updatedFirst: AddressEntry = {
        ...first,
        street,
        city,
        region,
        state: region,
        postal_code: postal,
        zip: postal,
        country,
        formatted: formatted || null,
        raw: null,
      };
      return { ...contact, addresses: [updatedFirst, ...rest] };
    }
  }
};

interface InlineEditableCellProps {
  isEditing: boolean;
  value: string;
  placeholder?: string;
  ariaLabel: string;
  saving?: boolean;
  onStartEdit: () => void;
  onCommit: (nextValue: string) => void;
  onCancel: () => void;
  children: React.ReactNode;
  inputClassName?: string;
  className?: string;
}

export const InlineEditableCell: React.FC<InlineEditableCellProps> = ({
  isEditing,
  value,
  placeholder,
  ariaLabel,
  saving = false,
  onStartEdit,
  onCommit,
  onCancel,
  children,
  inputClassName = '',
  className = '',
}) => {
  const [draft, setDraft] = useState(value);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const doneRef = useRef(false);

  useEffect(() => {
    if (!isEditing) return;
    setDraft(value);
    doneRef.current = false;
    const id = window.requestAnimationFrame(() => {
      inputRef.current?.focus();
      inputRef.current?.select();
    });
    return () => window.cancelAnimationFrame(id);
  }, [isEditing, value]);

  if (isEditing) {
    const commit = () => {
      if (doneRef.current) return;
      doneRef.current = true;
      onCommit(draft);
    };
    const cancel = () => {
      if (doneRef.current) return;
      doneRef.current = true;
      onCancel();
    };
    return (
      <input
        ref={inputRef}
        type="text"
        value={draft}
        disabled={saving}
        aria-label={ariaLabel}
        placeholder={placeholder}
        onChange={(e) => setDraft(e.target.value)}
        onClick={(e) => e.stopPropagation()}
        onDoubleClick={(e) => e.stopPropagation()}
        onBlur={commit}
        onKeyDown={(e) => {
          e.stopPropagation();
          if (e.key === 'Enter') {
            e.preventDefault();
            commit();
          } else if (e.key === 'Escape') {
            e.preventDefault();
            cancel();
          }
        }}
        className={`w-full min-w-[90px] h-7 px-1.5 rounded-md text-xs bg-white dark:bg-slate-900 text-slate-900 dark:text-slate-100 border border-blue-500 dark:border-blue-400 ring-2 ring-blue-500/20 focus:outline-none ${inputClassName}`}
      />
    );
  }

  return (
    <div className={`group/cell flex items-center gap-1 min-w-0 ${className}`}>
      <div className="min-w-0 flex-1">{children}</div>
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation();
          onStartEdit();
        }}
        onDoubleClick={(e) => e.stopPropagation()}
        title={`Edit ${ariaLabel.toLowerCase()}`}
        aria-label={`Edit ${ariaLabel.toLowerCase()}`}
        className="p-0.5 rounded shrink-0 text-slate-300 dark:text-slate-600 opacity-0 group-hover/cell:opacity-100 focus:opacity-100 hover:text-slate-600 dark:hover:text-slate-200 hover:bg-slate-200/70 dark:hover:bg-slate-700/80 transition-opacity"
      >
        <Pencil className="w-3 h-3" />
      </button>
    </div>
  );
};
