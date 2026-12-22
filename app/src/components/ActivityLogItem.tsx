import React, { useState } from 'react';
import {
  AlertCircle, AlertTriangle, ArrowRight, ChevronDown, ChevronRight, User,
} from 'lucide-react';
import { SyncLogEntry } from '../types';
import { ProviderIcon } from './ProviderIcon';

interface ActivityLogItemProps {
  entry: SyncLogEntry;
  onSelectContactById?: (contactId: string) => void;
}

const PROVIDER_BADGE: Record<string, string> = {
  icloud: 'bg-sky-50 dark:bg-sky-500/15 text-sky-700 dark:text-sky-300',
  google: 'bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300',
  m365: 'bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300',
  macos: 'bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300',
  local: 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300',
  system: 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300',
};

const formatTime = (iso: string): string => {
  try {
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso;
    return dt.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  } catch {
    return iso;
  }
};

const formatFieldName = (field: string): string =>
  field.replace(/_/g, ' ').replace(/\b\w/g, (m) => m.toUpperCase());

export const ActivityLogItem: React.FC<ActivityLogItemProps> = ({ entry, onSelectContactById }) => {
  const [openSection, setOpenSection] = useState<'none' | 'contacts' | 'details'>('none');
  const contacts = entry.affected_contacts ?? [];
  const changes = entry.field_changes ?? [];
  const provKey = (entry.provider || 'local').toLowerCase();
  const provCls = PROVIDER_BADGE[provKey] ?? PROVIDER_BADGE.local;

  const toggle = (target: 'contacts' | 'details') =>
    setOpenSection((prev) => (prev === target ? 'none' : target));

  return (
    <div className="px-3.5 py-2.5 text-xs space-y-2">
      <div className="flex flex-wrap items-start gap-2">
        <span className="font-mono text-[11px] text-slate-400 dark:text-slate-500 shrink-0 pt-0.5 tabular-nums">
          {formatTime(entry.timestamp)}
        </span>
        {entry.level === 'ERROR' && (
          <span className="inline-flex items-center gap-1 text-[10px] font-bold uppercase px-1.5 py-0.5 rounded border shrink-0 bg-rose-50 dark:bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-200 dark:border-rose-500/30">
            <AlertCircle className="w-3 h-3" /> ERROR
          </span>
        )}
        {entry.level === 'WARN' && (
          <span className="inline-flex items-center gap-1 text-[10px] font-bold uppercase px-1.5 py-0.5 rounded border shrink-0 bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-500/30">
            <AlertTriangle className="w-3 h-3" /> WARN
          </span>
        )}
        <span className={`inline-flex items-center gap-1 text-[10px] font-semibold uppercase px-1.5 py-0.5 rounded shrink-0 ${provCls}`}>
          <ProviderIcon provider={provKey} className="w-3 h-3 shrink-0" />
          {provKey}
        </span>
        <span className="text-slate-700 dark:text-slate-200 break-words min-w-0 flex-1 pt-0.5">
          {entry.message}
        </span>
        <div className="flex items-center gap-1.5 shrink-0">
          {contacts.length > 0 && (
            <button
              type="button"
              onClick={() => toggle('contacts')}
              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-medium border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-600 dark:text-slate-300 hover:text-blue-600 dark:hover:text-blue-400 hover:border-blue-300 dark:hover:border-blue-500/40 transition-colors"
            >
              {openSection === 'contacts' ? <ChevronDown className="w-3 h-3" /> : <ChevronRight className="w-3 h-3" />}
              {openSection === 'contacts' ? 'Hide' : 'Show'} {contacts.length}{' '}
              {contacts.length === 1 ? 'contact' : 'contacts'}
            </button>
          )}
          {changes.length > 0 && (
            <button
              type="button"
              onClick={() => toggle('details')}
              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-medium border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-600 dark:text-slate-300 hover:text-blue-600 dark:hover:text-blue-400 hover:border-blue-300 dark:hover:border-blue-500/40 transition-colors"
            >
              {openSection === 'details' ? <ChevronDown className="w-3 h-3" /> : <ChevronRight className="w-3 h-3" />}
              {openSection === 'details' ? 'Hide' : 'Show'} {changes.length}{' '}
              {changes.length === 1 ? 'detail' : 'details'}
            </button>
          )}
        </div>
      </div>

      {openSection === 'contacts' && contacts.length > 0 && (
        <div className="pl-2 border-l-2 border-slate-200 dark:border-slate-700/80 ml-2 flex flex-wrap gap-1.5">
          {contacts.map((c) => (
            <button
              key={c.id}
              type="button"
              onClick={() => onSelectContactById?.(c.id)}
              disabled={!onSelectContactById}
              className="inline-flex items-center gap-1 px-2 py-1 rounded-lg text-[11px] font-medium bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700/80 text-slate-700 dark:text-slate-200 hover:border-blue-400 hover:text-blue-600 dark:hover:border-blue-500/50 dark:hover:text-blue-300 disabled:cursor-default transition-colors"
              title={onSelectContactById ? `Open ${c.name}` : c.name}
            >
              <User className="w-3 h-3 text-slate-400 shrink-0" />
              <span className="truncate max-w-[180px]">{c.name}</span>
            </button>
          ))}
        </div>
      )}

      {openSection === 'details' && changes.length > 0 && (
        <div className="pl-2.5 border-l-2 border-slate-200 dark:border-slate-700/80 ml-2 space-y-1">
          {changes.map((fc, i) => (
            <div
              key={`${fc.contact_name}-${fc.field}-${i}`}
              className="flex flex-wrap items-center gap-1.5 text-[11px] bg-white dark:bg-slate-900/90 border border-slate-200/80 dark:border-slate-800 rounded-lg px-2.5 py-1.5"
            >
              <span className="font-semibold text-slate-800 dark:text-slate-100">{fc.contact_name}</span>
              <span className="px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 font-medium text-[10px]">
                {formatFieldName(fc.field)}
              </span>
              <span className="text-rose-600/90 dark:text-rose-300/90 line-through break-all">
                {fc.old_value ? fc.old_value : '(empty)'}
              </span>
              <ArrowRight className="w-3 h-3 text-slate-400 shrink-0" />
              <span className="text-emerald-700 dark:text-emerald-300 font-medium break-all">
                {fc.new_value ? fc.new_value : '(empty)'}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
};
