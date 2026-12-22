import { CanonicalContact, ContactGroup } from './types';

const getContactGroupNames = (contact: CanonicalContact, groups: ContactGroup[]): string[] => {
  const nameById = new Map(groups.map((g) => [g.id, g.name]));
  const names = new Set<string>();
  for (const gid of contact.groups ?? []) {
    const name = nameById.get(gid);
    if (name) names.add(name);
  }
  for (const g of groups) {
    if (g.members?.includes(contact.id) && g.name) names.add(g.name);
  }
  return Array.from(names);
};

const csvEscape = (value: unknown): string => {
  const str = String(value ?? '');
  if (/[",\r\n]/.test(str)) return `"${str.replace(/"/g, '""')}"`;
  return str;
};

const vcfEscape = (value: string): string =>
  value
    .replace(/\\/g, '\\\\')
    .replace(/\r?\n/g, '\\n')
    .replace(/;/g, '\\;')
    .replace(/,/g, '\\,');

const triggerDownload = (content: string, filename: string, mimeType: string): void => {
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  document.body.removeChild(anchor);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};

const dateStamp = (): string => new Date().toISOString().slice(0, 10);

export const buildContactsCsv = (contacts: CanonicalContact[], groups: ContactGroup[] = []): string => {
  const headers = [
    'First Name',
    'Last Name',
    'Company',
    'Title',
    'Primary Email',
    'All Emails',
    'Primary Phone',
    'All Phones',
    'Groups',
    'Sources',
    'Notes',
  ];
  const rows = contacts.map((c) => [
    c.first_name ?? '',
    c.last_name ?? '',
    c.company ?? '',
    c.title ?? '',
    c.emails[0]?.email ?? '',
    c.emails.map((e) => e.email).filter(Boolean).join('; '),
    c.phones[0]?.number ?? '',
    c.phones.map((p) => p.number).filter(Boolean).join('; '),
    getContactGroupNames(c, groups).join('; '),
    Object.keys(c.source_accounts ?? {}).join('; '),
    c.notes ?? '',
  ]);
  return [headers, ...rows].map((row) => row.map(csvEscape).join(',')).join('\r\n');
};

export const buildContactsVcf = (contacts: CanonicalContact[], groups: ContactGroup[] = []): string =>
  contacts
    .map((c) => {
      const first = (c.first_name ?? '').trim();
      const last = (c.last_name ?? '').trim();
      const full = `${first} ${last}`.trim() || c.company || c.emails[0]?.email || 'Unnamed';
      const lines: string[] = [
        'BEGIN:VCARD',
        'VERSION:3.0',
        `UID:${vcfEscape(c.id)}`,
        `N:${vcfEscape(last)};${vcfEscape(first)};;;`,
        `FN:${vcfEscape(full)}`,
      ];
      if (c.company) lines.push(`ORG:${vcfEscape(c.company)}`);
      if (c.title) lines.push(`TITLE:${vcfEscape(c.title)}`);
      for (const e of c.emails) {
        if (!e.email.trim()) continue;
        const type = (e.label || 'INTERNET').toUpperCase().replace(/[^A-Z0-9]/g, '');
        lines.push(`EMAIL;TYPE=${type || 'INTERNET'}:${e.email.trim()}`);
      }
      for (const p of c.phones) {
        if (!p.number.trim()) continue;
        const type = (p.label || 'CELL').toUpperCase().replace(/[^A-Z0-9]/g, '');
        lines.push(`TEL;TYPE=${type || 'CELL'}:${p.number.trim()}`);
      }
      for (const a of c.addresses ?? []) {
        const parts = [
          '',
          '',
          vcfEscape(a.street ?? a.formatted ?? ''),
          vcfEscape(a.city ?? ''),
          vcfEscape(a.state ?? ''),
          vcfEscape(a.zip ?? ''),
          vcfEscape(a.country ?? ''),
        ];
        if (parts.some(Boolean)) {
          const type = (a.label || 'HOME').toUpperCase().replace(/[^A-Z0-9]/g, '');
          lines.push(`ADR;TYPE=${type || 'HOME'}:${parts.join(';')}`);
        }
      }
      const groupNames = getContactGroupNames(c, groups);
      if (groupNames.length > 0) {
        lines.push(`CATEGORIES:${groupNames.map(vcfEscape).join(',')}`);
      }
      if (c.notes) lines.push(`NOTE:${vcfEscape(c.notes)}`);
      lines.push('END:VCARD');
      return lines.join('\r\n');
    })
    .join('\r\n');

export const exportContactsCsv = (contacts: CanonicalContact[], groups: ContactGroup[] = [], filename?: string): number => {
  const csv = buildContactsCsv(contacts, groups);
  triggerDownload(csv, filename ?? `contactscraft-export-${dateStamp()}.csv`, 'text/csv;charset=utf-8');
  return contacts.length;
};

export const exportContactsVcf = (contacts: CanonicalContact[], groups: ContactGroup[] = [], filename?: string): number => {
  const vcf = buildContactsVcf(contacts, groups);
  triggerDownload(vcf, filename ?? `contactscraft-export-${dateStamp()}.vcf`, 'text/vcard;charset=utf-8');
  return contacts.length;
};
