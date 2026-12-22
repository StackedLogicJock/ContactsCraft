import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Archive, Bookmark, Building2, Cloud, Download, Filter, GitMerge, LayoutDashboard,
  MailWarning, Moon, PhoneOff, Pin, RefreshCw, Search, Sparkles, Sun, UserPlus, Users, X,
} from 'lucide-react';
import { CanonicalContact, SmartFilter } from '../types';
import { SmartFilterId } from './DashboardView';

interface CommandPaletteModalProps {
  open: boolean;
  contacts: CanonicalContact[];
  customFilters?: SmartFilter[];
  onClose: () => void;
  onNewContact: () => void;
  onSyncNow: () => void;
  onOpenDuplicates: () => void;
  onOpenSmartFilter: () => void;
  onSelectSmartFilter?: (filter: SmartFilterId) => void;
  onSelectCustomFilter?: (filter: SmartFilter) => void;
  onFocusSearch?: () => void;
  onGoBackups: () => void;
  onGoDashboard?: () => void;
  onGoAllContacts?: () => void;
  onGoSyncSources?: () => void;
  onExportCsv: () => void;
  onExportVcf: () => void;
  isDark?: boolean;
  onToggleTheme?: () => void;
  onSelectContact: (contact: CanonicalContact) => void;
}

type PaletteSection = 'Quick Actions' | 'Smart Filters' | 'Contacts';

interface PaletteItem {
  id: string;
  section: PaletteSection;
  label: string;
  subtitle?: string;
  shortcut?: string;
  icon: React.FC<{ className?: string }>;
  run: () => void;
}

const SECTION_ORDER: PaletteSection[] = ['Quick Actions', 'Smart Filters', 'Contacts'];

export const CommandPaletteModal: React.FC<CommandPaletteModalProps> = ({
  open, contacts, customFilters = [], onClose, onNewContact, onSyncNow, onOpenDuplicates,
  onOpenSmartFilter, onSelectSmartFilter, onSelectCustomFilter, onFocusSearch,
  onGoBackups, onGoDashboard, onGoAllContacts, onGoSyncSources, onExportCsv, onExportVcf,
  isDark = false, onToggleTheme, onSelectContact,
}) => {
  const [query, setQuery] = useState('');
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const itemRefs = useRef<Record<string, HTMLButtonElement | null>>({});

  useEffect(() => {
    if (!open) return;
    setQuery('');
    setActiveIndex(0);
    window.setTimeout(() => inputRef.current?.focus(), 0);
  }, [open]);

  const items = useMemo<PaletteItem[]>(() => {
    const q = query.trim().toLowerCase();

    const quickActions: PaletteItem[] = ([
      { id: 'act-new', section: 'Quick Actions', label: 'New Contact', subtitle: 'Create a contact in your hub', shortcut: 'N', icon: UserPlus, run: onNewContact },
      { id: 'act-search', section: 'Quick Actions', label: 'Focus Search', subtitle: 'Filter visible contacts', shortcut: '/', icon: Search, run: () => onFocusSearch?.() },
      { id: 'act-sync', section: 'Quick Actions', label: 'Sync Now', subtitle: 'Pull & push connected providers', shortcut: 'S', icon: RefreshCw, run: onSyncNow },
      { id: 'act-dedupe', section: 'Quick Actions', label: 'Review Duplicates', subtitle: 'Open merge workbench', icon: Sparkles, run: onOpenDuplicates },
      { id: 'act-sf', section: 'Quick Actions', label: 'New Smart Filter', subtitle: 'Save rules to the sidebar', icon: Filter, run: onOpenSmartFilter },
      ...(onGoDashboard ? [{ id: 'act-dash', section: 'Quick Actions' as const, label: 'Go to Dashboard', subtitle: 'Overview & data hygiene', icon: LayoutDashboard, run: onGoDashboard }] : []),
      ...(onGoAllContacts ? [{ id: 'act-all', section: 'Quick Actions' as const, label: 'Go to All Contacts', subtitle: 'Open full contact list', icon: Users, run: onGoAllContacts }] : []),
      ...(onGoSyncSources ? [{ id: 'act-sources', section: 'Quick Actions' as const, label: 'Go to Sync Sources', subtitle: 'Manage connected accounts', icon: Cloud, run: onGoSyncSources }] : []),
      { id: 'act-backups', section: 'Quick Actions', label: 'Go to Backups', subtitle: 'Restore snapshots or import files', icon: Archive, run: onGoBackups },
      { id: 'act-csv', section: 'Quick Actions', label: 'Export Visible as CSV', subtitle: 'Download spreadsheet', icon: Download, run: onExportCsv },
      { id: 'act-vcf', section: 'Quick Actions', label: 'Export Visible as vCard (.vcf)', subtitle: 'Download portable address book', icon: Download, run: onExportVcf },
      ...(onToggleTheme ? [{
        id: 'act-theme',
        section: 'Quick Actions' as const,
        label: isDark ? 'Switch to Light Mode' : 'Switch to Dark Mode',
        subtitle: 'Toggle workspace color theme',
        icon: isDark ? Sun : Moon,
        run: onToggleTheme,
      }] : []),
    ] as PaletteItem[]).filter((a) => !q || a.label.toLowerCase().includes(q) || (a.subtitle ?? '').toLowerCase().includes(q));

    const builtInFilters: PaletteItem[] = onSelectSmartFilter ? [
      { id: 'sf-pinned', section: 'Smart Filters', label: 'Pinned Contacts', subtitle: 'Contacts pinned to top of list', icon: Pin, run: () => onSelectSmartFilter('pinned') },
      { id: 'sf-dupes', section: 'Smart Filters', label: 'Duplicates', subtitle: 'Potential duplicate clusters', icon: GitMerge, run: onOpenDuplicates },
      { id: 'sf-missing-phone', section: 'Smart Filters', label: 'Missing Phone', subtitle: 'Contacts without a phone number', icon: PhoneOff, run: () => onSelectSmartFilter('missing_phone') },
      { id: 'sf-missing-email', section: 'Smart Filters', label: 'Missing Email', subtitle: 'Contacts without an email address', icon: MailWarning, run: () => onSelectSmartFilter('missing_email') },
      { id: 'sf-no-company', section: 'Smart Filters', label: 'No Company', subtitle: 'Contacts missing an organization', icon: Building2, run: () => onSelectSmartFilter('no_company') },
    ] : [];

    const savedFilters: PaletteItem[] = onSelectCustomFilter
      ? customFilters.map((sf) => ({
          id: `sf-custom-${sf.id}`,
          section: 'Smart Filters' as const,
          label: sf.name,
          subtitle: `${sf.rules.length} ${sf.rules.length === 1 ? 'rule' : 'rules'} (${sf.match_mode})`,
          icon: Bookmark,
          run: () => onSelectCustomFilter(sf),
        }))
      : [];

    const smartFilters = [...builtInFilters, ...savedFilters].filter(
      (f) => !q || f.label.toLowerCase().includes(q) || (f.subtitle ?? '').toLowerCase().includes(q),
    );

    const matchedContacts: PaletteItem[] = contacts
      .filter((c) => {
        if (!q) return true;
        const hay = `${c.first_name} ${c.last_name} ${c.company ?? ''} ${c.title ?? ''} ${c.emails.map((e) => e.email).join(' ')}`.toLowerCase();
        return hay.includes(q);
      })
      .slice(0, q ? 12 : 6)
      .map((c) => ({
        id: `c-${c.id}`,
        section: 'Contacts',
        label: `${c.first_name} ${c.last_name}`.trim() || 'Unnamed Contact',
        subtitle: [c.company, c.emails[0]?.email].filter(Boolean).join(' · ') || 'No details',
        icon: Search,
        run: () => onSelectContact(c),
      }));

    return [...quickActions, ...smartFilters, ...matchedContacts];
  }, [
    contacts, customFilters, onExportCsv, onExportVcf, onFocusSearch, onGoAllContacts,
    onGoBackups, onGoDashboard, onGoSyncSources, onNewContact, onOpenDuplicates,
    onOpenSmartFilter, onSelectContact, onSelectCustomFilter, onSelectSmartFilter,
    onSyncNow, query,
  ]);

  useEffect(() => {
    setActiveIndex(0);
  }, [query]);

  useEffect(() => {
    const activeItem = items[activeIndex];
    if (activeItem) {
      itemRefs.current[activeItem.id]?.scrollIntoView({ block: 'nearest' });
    }
  }, [activeIndex, items]);

  if (!open) return null;

  const runItem = (item?: PaletteItem) => {
    if (!item) return;
    onClose();
    item.run();
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      e.preventDefault();
      onClose();
    } else if (e.key === 'ArrowDown') {
      e.preventDefault();
      setActiveIndex((i) => Math.min(items.length - 1, i + 1));
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      setActiveIndex((i) => Math.max(0, i - 1));
    } else if (e.key === 'Enter') {
      e.preventDefault();
      runItem(items[activeIndex]);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 bg-slate-900/35 dark:bg-slate-950/70 backdrop-blur-sm flex items-start justify-center pt-[12vh] px-4"
      onMouseDown={onClose}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Command palette"
        className="w-full max-w-xl bg-white dark:bg-[#111827] rounded-2xl border border-slate-200/80 dark:border-slate-800 shadow-[0_24px_60px_-15px_rgba(15,23,42,0.28)] overflow-hidden animate-palette-in"
        onMouseDown={(e) => e.stopPropagation()}
        onKeyDown={handleKeyDown}
      >
        <div className="flex items-center gap-2.5 px-4 h-12 border-b border-slate-200/80 dark:border-slate-800">
          <Search className="w-4 h-4 text-slate-400 dark:text-slate-500 shrink-0" />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Jump to a contact, smart filter, or command..."
            className="flex-1 text-sm text-slate-900 dark:text-slate-100 placeholder:text-slate-400 dark:placeholder:text-slate-500 focus:outline-none bg-transparent"
          />
          <kbd className="kbd-cap">⌘K</kbd>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close command palette"
            className="p-1 rounded-md text-slate-400 dark:text-slate-500 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="max-h-[56vh] overflow-y-auto custom-scrollbar p-2">
          {items.length === 0 ? (
            <div className="py-10 text-center text-xs text-slate-400 dark:text-slate-500">
              No actions, filters, or contacts match “{query}”.
            </div>
          ) : (
            SECTION_ORDER.map((section) => {
              const sectionItems = items
                .map((item, idx) => ({ item, idx }))
                .filter(({ item }) => item.section === section);
              if (sectionItems.length === 0) return null;
              return (
                <div key={section} className="mb-2 last:mb-0">
                  <div className="px-2.5 pt-2 pb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-400 dark:text-slate-500">
                    {section}
                  </div>
                  <div className="space-y-0.5">
                    {sectionItems.map(({ item, idx }) => {
                      const Icon = item.icon;
                      const active = idx === activeIndex;
                      return (
                        <button
                          key={item.id}
                          ref={(el) => { itemRefs.current[item.id] = el; }}
                          type="button"
                          onMouseEnter={() => setActiveIndex(idx)}
                          onClick={() => runItem(item)}
                          className={`w-full flex items-center gap-2.5 px-2.5 py-2 rounded-lg text-left transition-colors ${
                            active ? 'bg-slate-100 dark:bg-slate-800 text-slate-900 dark:text-slate-100' : 'text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800/70'
                          }`}
                        >
                          <span
                            className={`w-7 h-7 rounded-lg flex items-center justify-center shrink-0 ring-1 ring-inset transition-colors ${
                              active
                                ? 'bg-white dark:bg-[#111827] text-slate-900 dark:text-slate-100 ring-slate-200/90 dark:ring-slate-700/80 shadow-[0_1px_2px_rgba(15,23,42,0.04)]'
                                : 'bg-slate-50 dark:bg-slate-900/60 text-slate-500 dark:text-slate-400 ring-slate-200/60 dark:ring-slate-700/70'
                            }`}
                          >
                            <Icon className="w-3.5 h-3.5" />
                          </span>
                          <div className="min-w-0 flex-1">
                            <div className="text-xs font-medium truncate">{item.label}</div>
                            {item.subtitle && (
                              <div className="text-[11px] text-slate-400 dark:text-slate-500 truncate mt-0.5">{item.subtitle}</div>
                            )}
                          </div>
                          {item.shortcut ? (
                            <kbd className="kbd-cap">{item.shortcut}</kbd>
                          ) : active ? (
                            <kbd className="kbd-cap">↵</kbd>
                          ) : null}
                        </button>
                      );
                    })}
                  </div>
                </div>
              );
            })
          )}
        </div>

        <div className="px-4 py-2 border-t border-slate-100 dark:border-slate-800/80 bg-[#F8FAFC] dark:bg-[#0B0F17] flex items-center justify-between text-[11px] text-slate-400 dark:text-slate-500">
          <div className="flex items-center gap-3">
            <span className="inline-flex items-center gap-1"><kbd className="kbd-cap">↑↓</kbd> Navigate</span>
            <span className="inline-flex items-center gap-1"><kbd className="kbd-cap">↵</kbd> Run</span>
            <span className="inline-flex items-center gap-1"><kbd className="kbd-cap">Esc</kbd> Close</span>
          </div>
          <div className="hidden sm:flex items-center gap-2">
            <span className="inline-flex items-center gap-1"><kbd className="kbd-cap">/</kbd> Search</span>
            <span className="inline-flex items-center gap-1"><kbd className="kbd-cap">N</kbd> New</span>
            <span className="inline-flex items-center gap-1"><kbd className="kbd-cap">S</kbd> Sync</span>
          </div>
        </div>
      </div>
    </div>
  );
};
