import { AddressEntry, CanonicalContact } from './types';

export interface ParsedAddressParts {
  street: string;
  city: string;
  region: string;
  postalCode: string;
  country: string;
  summary: string;
}

const EMPTY_ADDRESS: ParsedAddressParts = {
  street: '',
  city: '',
  region: '',
  postalCode: '',
  country: '',
  summary: '',
};

const cleanStr = (val: unknown): string => (typeof val === 'string' ? val.trim() : '');

// Matches US ZIP (12345 / 12345-6789), Canadian postal (T2P 1J9), UK/general alphanumeric postal codes
const POSTAL_ONLY_RE = /^(?:\d{4,6}(?:-\d{4})?|[A-Z]\d[A-Z]\s?\d[A-Z]\d|[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2})$/i;
// Matches "AB", "CA 92101", "AB T2P 1J9", "Ontario M5V 2T6", "NY 10001-1234"
const REGION_POSTAL_RE = /^([A-Za-z][A-Za-z.\s-]{0,24}?)(?:\s+(\d{4,6}(?:-\d{4})?|[A-Z]\d[A-Z]\s?\d[A-Z]\d|[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2}))?$/i;
const SHORT_REGION_RE = /^[A-Z]{2,3}$/;
const STREET_START_RE = /^\d+\s+\S/;

const splitRegionPostal = (segment: string): { region: string; postalCode: string; matched: boolean } => {
  const trimmed = segment.trim();
  if (!trimmed) return { region: '', postalCode: '', matched: false };
  if (POSTAL_ONLY_RE.test(trimmed)) return { region: '', postalCode: trimmed, matched: true };
  const m = trimmed.match(REGION_POSTAL_RE);
  if (!m) return { region: '', postalCode: '', matched: false };
  const candidateRegion = m[1].trim();
  const candidatePostal = (m[2] ?? '').trim();
  if (candidatePostal) {
    return { region: candidateRegion, postalCode: candidatePostal, matched: true };
  }
  if (SHORT_REGION_RE.test(candidateRegion)) {
    return { region: candidateRegion, postalCode: '', matched: true };
  }
  return { region: '', postalCode: '', matched: false };
};

const parseRawAddressString = (raw: string): Omit<ParsedAddressParts, 'summary'> => {
  const segments = raw
    .replace(/\r\n/g, '\n')
    .split(/[\n,]+/)
    .map((s) => s.trim())
    .filter(Boolean);

  if (segments.length === 0) {
    return { street: '', city: '', region: '', postalCode: '', country: '' };
  }

  let street = '';
  let city = '';
  let region = '';
  let postalCode = '';
  let country = '';

  if (segments.length === 1) {
    if (STREET_START_RE.test(segments[0])) street = segments[0];
    else city = segments[0];
    return { street, city, region, postalCode, country };
  }

  if (segments.length === 2) {
    const second = splitRegionPostal(segments[1]);
    if (second.matched) {
      city = segments[0];
      region = second.region;
      postalCode = second.postalCode;
    } else if (STREET_START_RE.test(segments[0])) {
      street = segments[0];
      city = segments[1];
    } else {
      city = segments[0];
      country = segments[1];
    }
    return { street, city, region, postalCode, country };
  }

  if (segments.length === 3) {
    const mid = splitRegionPostal(segments[1]);
    const last = splitRegionPostal(segments[2]);
    if (mid.matched && !last.matched) {
      city = segments[0];
      region = mid.region;
      postalCode = mid.postalCode;
      country = segments[2];
    } else if (last.matched) {
      street = segments[0];
      city = segments[1];
      region = last.region;
      postalCode = last.postalCode;
    } else {
      street = segments[0];
      city = segments[1];
      country = segments[2];
    }
    return { street, city, region, postalCode, country };
  }

  // 4+ segments: e.g. "123 Main St, Calgary, AB T2P 1J9, Canada" or "123 Main St, Suite 2, San Diego, CA 92101, USA"
  const lastIdx = segments.length - 1;
  const last = splitRegionPostal(segments[lastIdx]);
  const prev = splitRegionPostal(segments[lastIdx - 1]);

  if (last.matched && !last.region && last.postalCode) {
    // Ends with standalone postal code (e.g., "123 Main St, Calgary, AB, T2P 1J9")
    postalCode = last.postalCode;
    region = prev.region || segments[lastIdx - 1];
    city = segments[lastIdx - 2] ?? '';
    street = segments.slice(0, Math.max(0, lastIdx - 2)).join(', ');
  } else if (last.matched) {
    region = last.region;
    postalCode = last.postalCode;
    city = segments[lastIdx - 1];
    street = segments.slice(0, lastIdx - 1).join(', ');
  } else if (prev.matched) {
    country = segments[lastIdx];
    region = prev.region;
    postalCode = prev.postalCode;
    city = segments[lastIdx - 2] ?? '';
    street = segments.slice(0, Math.max(0, lastIdx - 2)).join(', ');
  } else {
    country = segments[lastIdx];
    region = segments[lastIdx - 1];
    city = segments[lastIdx - 2] ?? '';
    street = segments.slice(0, Math.max(0, lastIdx - 2)).join(', ');
  }

  return { street, city, region, postalCode, country };
};

export const parseAddressEntry = (addr?: AddressEntry | null): ParsedAddressParts => {
  if (!addr) return EMPTY_ADDRESS;

  const rawFormatted = cleanStr(addr.formatted) || cleanStr(addr.raw);
  const structuredStreet = cleanStr(addr.street);
  const structuredCity = cleanStr(addr.city);
  const structuredRegion = cleanStr(addr.region) || cleanStr(addr.state);
  const structuredPostal = cleanStr(addr.postal_code) || cleanStr(addr.zip);
  const structuredCountry = cleanStr(addr.country);

  const parsed = rawFormatted ? parseRawAddressString(rawFormatted) : EMPTY_ADDRESS;

  const street = structuredStreet || parsed.street;
  const city = structuredCity || parsed.city;
  const region = structuredRegion || parsed.region;
  const postalCode = structuredPostal || parsed.postalCode;
  const country = structuredCountry || parsed.country;

  const regionPostal = [region, postalCode].filter(Boolean).join(' ');
  const structuredSummary = [street, city, regionPostal, country].filter(Boolean).join(', ');
  const normalizedRaw = rawFormatted.replace(/\s*\r?\n\s*/g, ', ').replace(/\s{2,}/g, ' ').trim();
  const summary = structuredSummary || normalizedRaw;

  return { street, city, region, postalCode, country, summary };
};

export const getPrimaryAddressParts = (contact: CanonicalContact): ParsedAddressParts =>
  parseAddressEntry(contact.addresses?.[0]);

export const getContactCity = (contact: CanonicalContact): string =>
  getPrimaryAddressParts(contact).city;

export const getContactRegion = (contact: CanonicalContact): string =>
  getPrimaryAddressParts(contact).region;

export const getContactCountry = (contact: CanonicalContact): string =>
  getPrimaryAddressParts(contact).country;

export const getContactAddressSummary = (contact: CanonicalContact): string =>
  getPrimaryAddressParts(contact).summary;
