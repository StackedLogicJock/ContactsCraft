import React from 'react';
import { CanonicalContact, ContactGroup } from '../types';
import {
  ColumnId,
  formatCompactUpdated,
  formatFullUpdatedTooltip,
  getContactAddressSummary,
  getContactCity,
  getContactCountry,
  getContactGroupEntries,
  getContactRegion,
} from '../tableColumns';
import { InlineEditableCell, InlineEditField } from './InlineEditableCell';
import { ProviderBadges } from './InspectorHelpers';

interface ContactExtraCellProps {
  col: Exclude<ColumnId, 'name'>;
  compact?: boolean;
  contact: CanonicalContact;
  groups: ContactGroup[];
  directICloudEnabled: boolean;
  activeGroupFilterIds?: string[];
  onClickGroupPill?: (groupId: string) => void;
  editingField?: InlineEditField | null;
  inlineSaving?: boolean;
  onEditableCellClick?: (e: React.MouseEvent, contact: CanonicalContact) => void;
  onStartInlineEdit?: (contactId: string, field: InlineEditField) => void;
  onCommitInlineEdit?: (contact: CanonicalContact, field: InlineEditField, value: string) => void;
  onCancelInlineEdit?: () => void;
}

const dash = <span className="text-slate-300 dark:text-slate-600 font-sans">—</span>;
const CELL_BORDER = 'border-b border-slate-100/90 dark:border-slate-800/80';

export const ContactExtraCell: React.FC<ContactExtraCellProps> = ({
  col,
  compact = false,
  contact,
  groups,
  directICloudEnabled,
  activeGroupFilterIds = [],
  onClickGroupPill,
  editingField = null,
  inlineSaving = false,
  onEditableCellClick,
  onStartInlineEdit,
  onCommitInlineEdit,
  onCancelInlineEdit,
}) => {
  const pyCls = compact ? 'py-1' : 'py-2';
  const canEdit = Boolean(onStartInlineEdit && onCommitInlineEdit && onCancelInlineEdit);

  const renderEditableTd = (
    field: Exclude<InlineEditField, 'name'>,
    value: string,
    ariaLabel: string,
    placeholder: string,
    tdClassName: string,
    content: React.ReactNode,
    inputClassName?: string,
    title?: string,
  ) => {
    const isEditing = editingField === field;
    return (
      <td
        className={`${CELL_BORDER} ${tdClassName}`}
        title={isEditing ? undefined : title}
        onClick={
          canEdit
            ? (e) => {
                if (isEditing) {
                  e.stopPropagation();
                  return;
                }
                onEditableCellClick?.(e, contact);
              }
            : undefined
        }
        onDoubleClick={
          canEdit
            ? (e) => {
                e.stopPropagation();
                onStartInlineEdit?.(contact.id, field);
              }
            : undefined
        }
      >
        {canEdit ? (
          <InlineEditableCell
            isEditing={isEditing}
            value={value}
            ariaLabel={ariaLabel}
            placeholder={placeholder}
            saving={inlineSaving}
            inputClassName={inputClassName}
            onStartEdit={() => onStartInlineEdit?.(contact.id, field)}
            onCommit={(nextVal) => onCommitInlineEdit?.(contact, field, nextVal)}
            onCancel={() => onCancelInlineEdit?.()}
          >
            {content}
          </InlineEditableCell>
        ) : (
          content
        )}
      </td>
    );
  };

  switch (col) {
    case 'company': {
      const company = (contact.company ?? '').trim();
      return renderEditableTd(
        'company',
        company,
        'Company',
        'Company',
        `${pyCls} px-2 text-xs text-slate-700 dark:text-slate-300 align-middle`,
        <span className={compact ? 'block truncate whitespace-nowrap' : 'line-clamp-2 break-words whitespace-normal leading-snug'}>
          {company || dash}
        </span>,
        undefined,
        company || undefined,
      );
    }

    case 'email': {
      const primaryEmail = (contact.emails[0]?.email ?? '').trim();
      return renderEditableTd(
        'email',
        primaryEmail,
        'Email',
        'name@company.com',
        `${pyCls} px-2 text-xs text-slate-600 dark:text-slate-400 align-middle`,
        <span className="block truncate">{primaryEmail || dash}</span>,
        undefined,
        primaryEmail || undefined,
      );
    }

    case 'phone': {
      const primaryPhone = (contact.phones[0]?.number ?? '').trim();
      return renderEditableTd(
        'phone',
        primaryPhone,
        'Phone',
        '+1 555 0100',
        `${pyCls} px-2 text-[11px] font-mono tabular-nums text-slate-600 dark:text-slate-400 whitespace-nowrap align-middle`,
        <span className="block truncate">{primaryPhone || dash}</span>,
        'font-mono text-[11px]',
        primaryPhone || undefined,
      );
    }

    case 'groups': {
      const entries = getContactGroupEntries(contact, groups);
      if (entries.length === 0) {
        return <td className={`${CELL_BORDER} ${pyCls} px-2 text-xs align-middle`}>{dash}</td>;
      }
      const visible = entries.slice(0, 3);
      const overflow = entries.length - visible.length;
      const allNames = entries.map((e) => e.name).join(', ');
      return (
        <td className={`${CELL_BORDER} ${pyCls} px-2 align-middle`} title={allNames}>
          <div className="flex flex-wrap items-center gap-1">
            {visible.map((entry) => {
              const isFiltered = activeGroupFilterIds.includes(entry.id);
              const pillCls = isFiltered
                ? 'bg-blue-50 dark:bg-blue-500/20 text-blue-700 dark:text-blue-300 ring-blue-200/90 dark:ring-blue-500/40'
                : 'bg-slate-100/90 dark:bg-slate-800 text-slate-700 dark:text-slate-200 ring-slate-200/80 dark:ring-slate-700/80 hover:bg-slate-200/80 dark:hover:bg-slate-700';
              return onClickGroupPill ? (
                <button
                  key={entry.id}
                  type="button"
                  onClick={(e) => { e.stopPropagation(); onClickGroupPill(entry.id); }}
                  title={isFiltered ? `Remove "${entry.name}" filter` : `Filter by "${entry.name}"`}
                  className={`inline-flex items-center px-1.5 py-0.5 rounded-full text-[10px] font-medium ring-1 ring-inset leading-tight max-w-[110px] truncate transition-colors ${pillCls}`}
                >
                  <span className="truncate">{entry.name}</span>
                </button>
              ) : (
                <span
                  key={entry.id}
                  className={`inline-flex items-center px-1.5 py-0.5 rounded-full text-[10px] font-medium ring-1 ring-inset leading-tight max-w-[110px] truncate ${pillCls}`}
                >
                  <span className="truncate">{entry.name}</span>
                </span>
              );
            })}
            {overflow > 0 && (
              <span className="inline-flex items-center px-1.5 py-0.5 rounded-full text-[10px] font-medium bg-slate-100 dark:bg-slate-800 text-slate-500 dark:text-slate-400 tabular-nums">
                +{overflow}
              </span>
            )}
          </div>
        </td>
      );
    }

    case 'city': {
      const city = getContactCity(contact);
      return renderEditableTd(
        'city',
        city,
        'City',
        'City',
        `${pyCls} px-2 text-xs text-slate-700 dark:text-slate-300 align-middle`,
        <span className="block truncate">{city || dash}</span>,
        undefined,
        city || undefined,
      );
    }

    case 'region': {
      const region = getContactRegion(contact);
      return (
        <td className={`${CELL_BORDER} ${pyCls} px-2 text-xs text-slate-600 dark:text-slate-400 truncate align-middle`} title={region || undefined}>
          {region || dash}
        </td>
      );
    }

    case 'country': {
      const country = getContactCountry(contact);
      return (
        <td className={`${CELL_BORDER} ${pyCls} px-2 text-xs text-slate-600 dark:text-slate-400 truncate align-middle`} title={country || undefined}>
          {country || dash}
        </td>
      );
    }

    case 'address': {
      const address = getContactAddressSummary(contact);
      return (
        <td className={`${CELL_BORDER} ${pyCls} px-2 text-xs text-slate-600 dark:text-slate-400 align-middle`} title={address || undefined}>
          <span className="line-clamp-2 break-words whitespace-normal leading-snug">{address || dash}</span>
        </td>
      );
    }

    case 'title': {
      const title = (contact.title ?? '').trim();
      return renderEditableTd(
        'title',
        title,
        'Job Title',
        'Job title',
        `${pyCls} px-2 text-xs text-slate-700 dark:text-slate-300 align-middle`,
        <span className={compact ? 'block truncate whitespace-nowrap' : 'line-clamp-2 break-words whitespace-normal leading-snug'}>
          {title || dash}
        </span>,
        undefined,
        title || undefined,
      );
    }

    case 'birthday': {
      const birthday = (contact.birthday ?? '').trim();
      return (
        <td className={`${CELL_BORDER} ${pyCls} px-2 text-xs text-slate-600 dark:text-slate-400 whitespace-nowrap tabular-nums align-middle`}>
          {birthday || dash}
        </td>
      );
    }

    case 'notes': {
      const preview = (contact.notes ?? '').replace(/\s+/g, ' ').trim();
      return (
        <td
          className={`${CELL_BORDER} ${pyCls} px-2 text-xs text-slate-500 dark:text-slate-400 align-middle`}
          title={contact.notes?.trim() || undefined}
        >
          <span className="line-clamp-2 break-words whitespace-normal leading-snug">{preview || dash}</span>
        </td>
      );
    }

    case 'updated': {
      const label = formatCompactUpdated(contact);
      return (
        <td
          className={`${CELL_BORDER} ${pyCls} px-2 text-[11px] text-slate-500 dark:text-slate-400 whitespace-nowrap tabular-nums align-middle`}
          title={formatFullUpdatedTooltip(contact)}
        >
          {label || dash}
        </td>
      );
    }

    case 'sources':
      return (
        <td className={`${CELL_BORDER} ${pyCls} pl-2 pr-3 text-right whitespace-nowrap align-middle overflow-hidden`}>
          <div className={`flex justify-end overflow-hidden ${compact ? '[&>div]:flex-nowrap' : ''}`}>
            <ProviderBadges contact={contact} compact directICloudEnabled={directICloudEnabled} />
          </div>
        </td>
      );
  }
};
