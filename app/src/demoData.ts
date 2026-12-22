import {
  AccountConfig,
  CanonicalContact,
  ContactGroup,
  DuplicateCluster,
  ParsedContactPatch,
  ParseRawResponse,
} from './types';

export const DEMO_GROUPS: ContactGroup[] = [
  { id: 'grp-vip', name: 'VIP Clients', members: ['c-101', 'c-103'] },
  { id: 'grp-eng', name: 'Engineering', members: ['c-102', 'c-104'] },
  { id: 'grp-inv', name: 'Investors', members: ['c-105'] },
];

export const DEMO_CONTACTS: CanonicalContact[] = [
  {
    id: 'c-101',
    first_name: 'Elena',
    last_name: 'Rostova',
    company: 'Northstar Systems',
    title: 'VP of Product',
    emails: [{ label: 'Work', email: 'elena.rostova@northstar.io' }],
    phones: [{ label: 'Mobile', number: '+14155550192', country_code: 'US' }],
    addresses: [{ label: 'Work', formatted: '548 Market St, San Francisco, CA 94104' }],
    groups: ['grp-vip'],
    tags: ['VIP', 'Product'],
    notes: 'Met at SaaS Summit. Prefers Signal or email.',
    etag: 'etag-101-v3',
    last_modified: Date.now() / 1000 - 3600,
    source_accounts: { icloud: 'ic-991', google: 'g-442' },
    links: {
      icloud: { provider: 'icloud', remote_id: 'ic-991', etag: 'etag-101-v3' },
      google: { provider: 'google', remote_id: 'g-442', etag: 'etag-101-g2' },
    },
    pinned: true,
  },
  {
    id: 'c-102',
    first_name: 'Marcus',
    last_name: 'Vance',
    company: 'CloudForge Labs',
    title: 'Staff Infrastructure Engineer',
    emails: [{ label: 'Work', email: 'mvance@cloudforge.dev' }],
    phones: [{ label: 'Work', number: '+12065550148', country_code: 'US' }],
    addresses: [],
    groups: ['grp-eng'],
    tags: ['Rust', 'Infra'],
    notes: 'CardDAV sync testing partner.',
    etag: 'etag-102-v1',
    last_modified: Date.now() / 1000 - 7200,
    source_accounts: { google: 'g-778', m365: 'ms-120' },
    links: {
      google: { provider: 'google', remote_id: 'g-778', etag: 'etag-102-v1' },
      m365: { provider: 'm365', remote_id: 'ms-120', etag: 'etag-102-m1' },
    },
  },
  {
    id: 'c-103',
    first_name: 'Elena',
    last_name: 'Rostova',
    company: 'Northstar Systems Inc.',
    title: 'Vice President, Product',
    emails: [
      { label: 'Work', email: 'elena.rostova@northstar.io' },
      { label: 'Personal', email: 'elena.r@icloud.com' },
    ],
    phones: [{ label: 'Mobile', number: '+14155550192', country_code: 'US' }],
    addresses: [],
    groups: ['grp-vip'],
    tags: ['VIP'],
    notes: 'Imported from M365 Global Address List.',
    etag: 'etag-103-v2',
    last_modified: Date.now() / 1000 - 1800,
    source_accounts: { m365: 'ms-882' },
    links: { m365: { provider: 'm365', remote_id: 'ms-882', etag: 'etag-103-v2' } },
  },
  {
    id: 'c-104',
    first_name: 'Priya',
    last_name: 'Nair',
    company: 'Kestrel AI',
    title: 'Principal ML Architect',
    emails: [{ label: 'Work', email: 'priya@kestrel.ai' }],
    phones: [{ label: 'Mobile', number: '+442079460958', country_code: 'GB' }],
    addresses: [],
    groups: ['grp-eng'],
    tags: ['AI', 'London'],
    notes: 'Advising on local Ollama entity extraction.',
    etag: 'etag-104-v1',
    last_modified: Date.now() / 1000 - 14400,
    source_accounts: { icloud: 'ic-305' },
    links: { icloud: { provider: 'icloud', remote_id: 'ic-305', etag: 'etag-104-v1' } },
  },
  {
    id: 'c-105',
    first_name: 'David',
    last_name: 'Kim',
    company: 'Meridian Ventures',
    title: 'General Partner',
    emails: [{ label: 'Work', email: 'dkim@meridianvc.com' }],
    phones: [{ label: 'Direct', number: '+16505550177', country_code: 'US' }],
    addresses: [],
    groups: ['grp-inv'],
    tags: ['Seed', 'Board'],
    notes: 'Quarterly sync on product roadmap.',
    etag: 'etag-105-v4',
    last_modified: Date.now() / 1000 - 86400,
    source_accounts: { google: 'g-901' },
    links: { google: { provider: 'google', remote_id: 'g-901', etag: 'etag-105-v4' } },
  },
];

export const DEMO_DUPLICATES: DuplicateCluster[] = [
  {
    cluster_id: 'dup-cluster-1',
    contacts: ['c-101', 'c-103'],
    confidence: 0.96,
    reason: 'Exact E.164 phone (+14155550192) & email match; Jaro-Winkler name 1.00',
  },
];

export const DEMO_ACCOUNTS: AccountConfig[] = [];

export function extractSignatureLocally(text: string, raw?: ParseRawResponse): ParsedContactPatch {
  const emailRegex = /[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+/g;
  const phoneRegex = /\+?\d[\d\s().-]{6,16}\d/g;

  const foundEmails = Array.from(
    new Set([...(raw?.detected_emails ?? []), ...(text.match(emailRegex) ?? [])])
  );
  const foundPhones = Array.from(
    new Set(
      [...(raw?.detected_phones ?? []), ...(text.match(phoneRegex) ?? [])].map((p) =>
        p.replace(/[^\d+]/g, '')
      )
    )
  ).filter((p) => p.length >= 7);

  const lines = text
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => l.length > 0 && !l.includes('@') && !phoneRegex.test(l));

  let first_name: string | undefined;
  let last_name: string | undefined;
  let title: string | undefined;
  let company: string | undefined;

  if (lines[0]) {
    const parts = lines[0].replace(/^(Best|Thanks|Regards),?\s*/i, '').trim().split(/\s+/);
    if (parts.length >= 2 && /^[A-Z]/.test(parts[0])) {
      first_name = parts[0];
      last_name = parts.slice(1).join(' ');
    }
  }
  if (lines[1]) {
    const atSplit = lines[1].split(/\s+(?:at|@|\||—|-)\s+/i);
    if (atSplit.length >= 2) {
      title = atSplit[0].trim();
      company = atSplit.slice(1).join(' ').trim();
    } else {
      title = lines[1];
    }
  }
  if (!company && lines[2]) {
    company = lines[2];
  }

  return {
    first_name,
    last_name,
    company,
    title,
    emails: foundEmails.map((email, idx) => ({ label: idx === 0 ? 'Work' : 'Other', email })),
    phones: foundPhones.map((number, idx) => ({ label: idx === 0 ? 'Mobile' : 'Work', number })),
    sourceNote: raw?.note ?? (raw?.response ? 'Parsed via local LLM bridge' : 'Parsed locally in Demo Mode'),
  };
}
