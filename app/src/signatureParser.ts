import { ParsedContactPatch, ParseRawResponse } from './types';

export function extractSignatureLocally(text: string, raw?: ParseRawResponse): ParsedContactPatch {
  const emailRegex = /[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+/g;
  const phoneRegex = /\+?\d[\d\s().-]{6,16}\d/g;

  const foundEmails = Array.from(
    new Set([...(raw?.detected_emails ?? []), ...(text.match(emailRegex) ?? [])]),
  );
  const foundPhones = Array.from(
    new Set(
      [...(raw?.detected_phones ?? []), ...(text.match(phoneRegex) ?? [])].map((p) =>
        p.replace(/[^\d+]/g, ''),
      ),
    ),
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
    sourceNote: raw?.note ?? (raw?.response ? 'Parsed via local LLM bridge' : 'Parsed locally in browser'),
  };
}
