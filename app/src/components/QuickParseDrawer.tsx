import React, { useState } from 'react';
import { ArrowRight, Check, Loader2, Sparkles, X } from 'lucide-react';
import { parseSignature } from '../api';
import { CanonicalContact, ParsedContactPatch } from '../types';

interface QuickParseDrawerProps {
  current: CanonicalContact;
  onApply: (patch: ParsedContactPatch) => void;
  onClose: () => void;
}

interface DiffRow {
  label: string;
  before: string;
  after: string;
}

export const QuickParseDrawer: React.FC<QuickParseDrawerProps> = ({
  current,
  onApply,
  onClose,
}) => {
  const [rawText, setRawText] = useState('');
  const [parsing, setParsing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [parsed, setParsed] = useState<ParsedContactPatch | null>(null);

  const handleParse = async () => {
    if (!rawText.trim()) return;
    setParsing(true);
    setError(null);
    try {
      const result = await parseSignature(rawText);
      setParsed(result);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to parse signature');
    } finally {
      setParsing(false);
    }
  };

  const buildDiffs = (patch: ParsedContactPatch): DiffRow[] => {
    const rows: DiffRow[] = [];
    if (patch.first_name && patch.first_name !== current.first_name) {
      rows.push({ label: 'First Name', before: current.first_name || '—', after: patch.first_name });
    }
    if (patch.last_name && patch.last_name !== current.last_name) {
      rows.push({ label: 'Last Name', before: current.last_name || '—', after: patch.last_name });
    }
    if (patch.company && patch.company !== (current.company ?? '')) {
      rows.push({ label: 'Company', before: current.company || '—', after: patch.company });
    }
    if (patch.title && patch.title !== (current.title ?? '')) {
      rows.push({ label: 'Title', before: current.title || '—', after: patch.title });
    }
    const existingEmails = new Set(current.emails.map((e) => e.email.toLowerCase()));
    const newEmails = patch.emails.filter((e) => !existingEmails.has(e.email.toLowerCase()));
    if (newEmails.length > 0) {
      rows.push({
        label: 'Add Emails',
        before: current.emails.map((e) => e.email).join(', ') || '—',
        after: newEmails.map((e) => e.email).join(', '),
      });
    }
    const existingPhones = new Set(current.phones.map((p) => p.number));
    const newPhones = patch.phones.filter((p) => !existingPhones.has(p.number));
    if (newPhones.length > 0) {
      rows.push({
        label: 'Add Phones',
        before: current.phones.map((p) => p.number).join(', ') || '—',
        after: newPhones.map((p) => p.number).join(', '),
      });
    }
    return rows;
  };

  const diffs = parsed ? buildDiffs(parsed) : [];

  return (
    <div className="border border-indigo-200 dark:border-indigo-500/30 bg-indigo-50/50 rounded-xl p-3.5 space-y-3">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-1.5 text-xs font-semibold text-indigo-800">
          <Sparkles className="w-3.5 h-3.5" />
          Quick Parse Email Signature (POST /parse)
        </div>
        <button type="button" onClick={onClose} className="text-slate-400 dark:text-slate-500 hover:text-slate-600">
          <X className="w-4 h-4" />
        </button>
      </div>

      <textarea
        rows={4}
        value={rawText}
        onChange={(e) => setRawText(e.target.value)}
        placeholder={'Paste an email signature...\nJane Doe\nVP Engineering at Acme Corp\njane@acme.io | +1 415-555-0199'}
        className="w-full text-xs p-2.5 rounded-lg border border-indigo-200 dark:border-indigo-500/30 bg-white dark:bg-[#111827] focus:outline-none focus:ring-2 focus:ring-indigo-400/40"
      />

      <div className="flex items-center justify-between gap-2">
        <span className="text-[11px] text-slate-500 dark:text-slate-400">
          {parsed?.sourceNote ?? 'Extracts name, title, company, phones & emails'}
        </span>
        <button
          type="button"
          onClick={handleParse}
          disabled={parsing || !rawText.trim()}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-indigo-600 text-white hover:bg-indigo-700 disabled:opacity-50"
        >
          {parsing ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
          Parse
        </button>
      </div>

      {error && <p className="text-xs text-rose-600 dark:text-rose-400 font-medium">{error}</p>}

      {parsed && (
        <div className="bg-white dark:bg-[#111827] border border-indigo-200 dark:border-indigo-500/30 rounded-lg p-2.5 space-y-2">
          <div className="text-[11px] font-semibold text-slate-600 dark:text-slate-400 uppercase tracking-wide">
            Field Diff Preview
          </div>
          {diffs.length === 0 ? (
            <p className="text-xs text-slate-500 dark:text-slate-400">No new field differences detected.</p>
          ) : (
            <div className="space-y-1.5">
              {diffs.map((row) => (
                <div key={row.label} className="text-xs flex items-center gap-1.5 flex-wrap">
                  <span className="font-semibold text-slate-700 dark:text-slate-300 min-w-[78px]">{row.label}:</span>
                  <span className="text-slate-400 dark:text-slate-500 line-through truncate max-w-[110px]">{row.before}</span>
                  <ArrowRight className="w-3 h-3 text-indigo-500 shrink-0" />
                  <span className="text-emerald-700 dark:text-emerald-300 font-medium bg-emerald-50 dark:bg-emerald-500/15 px-1.5 py-0.5 rounded">
                    {row.after}
                  </span>
                </div>
              ))}
            </div>
          )}
          {diffs.length > 0 && (
            <button
              type="button"
              onClick={() => onApply(parsed)}
              className="w-full inline-flex items-center justify-center gap-1.5 py-1.5 rounded-lg text-xs font-semibold bg-emerald-600 text-white hover:bg-emerald-700"
            >
              <Check className="w-3.5 h-3.5" />
              Apply Diff to Contact
            </button>
          )}
        </div>
      )}
    </div>
  );
};
