import React, { useEffect, useMemo, useState } from 'react';
import { Check, Copy, Download, Mail, Sparkles, X } from 'lucide-react';

export const CSV_TEMPLATE_FILENAME = 'contactscraft-template.csv';

export const CSV_TEMPLATE_HEADERS =
  'First Name,Last Name,Email,Phone,Mobile Phone,Company,Job Title,Street,City,State,Postal Code,Country,Groups,Notes';

const CSV_TEMPLATE_EXAMPLE_ROW =
  'Jane,Doe,jane.doe@example.com,+1-403-555-0142,+1-403-555-0199,Acme Corp,Director of Engineering,100 Main St,Calgary,AB,T2P 1J9,Canada,Partners,Met at Q4 summit';

export const CSV_TEMPLATE_CONTENT = `${CSV_TEMPLATE_HEADERS}\n${CSV_TEMPLATE_EXAMPLE_ROW}\n`;

export function downloadCsvTemplate(): void {
  const blob = new Blob([CSV_TEMPLATE_CONTENT], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = CSV_TEMPLATE_FILENAME;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export type CopilotTimeframe = '30d' | '90d' | '6m';

const TIMEFRAME_OPTIONS: Array<{ id: CopilotTimeframe; label: string; phrase: string }> = [
  { id: '30d', label: 'Last 30 days', phrase: 'the last 30 days' },
  { id: '90d', label: 'Last 90 days', phrase: 'the last 90 days' },
  { id: '6m', label: 'Last 6 months', phrase: 'the last 6 months' },
];

export function buildCopilotEmailPrompt(timeframe: CopilotTimeframe): string {
  const option = TIMEFRAME_OPTIONS.find((item) => item.id === timeframe) ?? TIMEFRAME_OPTIONS[1];
  return [
    `Review my Microsoft 365 emails from ${option.phrase} and extract contact details from real human email signatures and sender headers.`,
    '',
    'Rules:',
    '- Include only real people I exchanged email with or received direct human messages from.',
    '- Exclude automated, system, noreply, no-reply, donotreply, newsletter, marketing, receipt, billing, and calendar notification emails.',
    '- Deduplicate by email address, keeping the most recent and complete signature details.',
    '- Leave unknown fields completely blank. Do not invent or guess missing values.',
    '- Put direct/office numbers in Phone and cell/mobile numbers in Mobile Phone.',
    '- Use standard RFC 4180 CSV formatting and wrap any value containing a comma or quote in double quotes.',
    '- Output ONLY a single fenced csv code block with no commentary before or after.',
    '',
    'Use this exact header row:',
    CSV_TEMPLATE_HEADERS,
  ].join('\n');
}

interface CopilotPromptModalProps {
  open: boolean;
  onClose: () => void;
  onNotify: (msg: string) => void;
}

export const CopilotPromptModal: React.FC<CopilotPromptModalProps> = ({
  open,
  onClose,
  onNotify,
}) => {
  const [timeframe, setTimeframe] = useState<CopilotTimeframe>('90d');
  const [copied, setCopied] = useState(false);

  const promptText = useMemo(() => buildCopilotEmailPrompt(timeframe), [timeframe]);

  useEffect(() => {
    if (!open) return;
    setCopied(false);
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(promptText);
      setCopied(true);
      onNotify('Copied Copilot email-signature prompt');
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      const textarea = document.createElement('textarea');
      textarea.value = promptText;
      textarea.style.position = 'fixed';
      textarea.style.opacity = '0';
      document.body.appendChild(textarea);
      textarea.select();
      document.execCommand('copy');
      document.body.removeChild(textarea);
      setCopied(true);
      onNotify('Copied Copilot email-signature prompt');
      window.setTimeout(() => setCopied(false), 2000);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 bg-slate-900/50 dark:bg-slate-950/75 backdrop-blur-sm flex items-center justify-center p-4"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="copilot-prompt-title"
        className="bg-white dark:bg-[#111827] rounded-2xl shadow-2xl border border-slate-200 dark:border-slate-700/80 w-full max-w-xl overflow-hidden"
      >
        <div className="px-6 py-4 border-b border-slate-200 dark:border-slate-800 flex items-start justify-between gap-3">
          <div className="flex items-start gap-3 min-w-0">
            <div className="w-10 h-10 rounded-xl bg-indigo-50 dark:bg-indigo-500/15 border border-indigo-200 dark:border-indigo-500/30 text-indigo-600 dark:text-indigo-400 flex items-center justify-center shrink-0 mt-0.5">
              <Sparkles className="w-5 h-5" />
            </div>
            <div className="min-w-0">
              <h2
                id="copilot-prompt-title"
                className="text-base font-bold text-slate-900 dark:text-slate-50"
              >
                Extract Contacts from Email (Copilot)
              </h2>
              <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
                Copy this prompt into Microsoft 365 Copilot, save the result as a{' '}
                <span className="font-mono">.csv</span> file, then upload it via Import.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close modal"
            className="p-1.5 rounded-lg text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-6 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-700 dark:text-slate-300">
              <Mail className="w-3.5 h-3.5 text-indigo-500" />
              Email timeframe
            </span>
            <div className="inline-flex items-center rounded-xl border border-slate-200 dark:border-slate-700/80 bg-slate-50 dark:bg-slate-900/70 p-0.5">
              {TIMEFRAME_OPTIONS.map((opt) => {
                const active = opt.id === timeframe;
                return (
                  <button
                    key={opt.id}
                    type="button"
                    onClick={() => {
                      setTimeframe(opt.id);
                      setCopied(false);
                    }}
                    className={`px-2.5 py-1 rounded-lg text-xs font-semibold transition-colors ${
                      active
                        ? 'bg-white dark:bg-slate-800 text-indigo-600 dark:text-indigo-300 shadow-sm'
                        : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200'
                    }`}
                  >
                    {opt.label}
                  </button>
                );
              })}
            </div>
          </div>

          <pre className="w-full max-h-64 overflow-y-auto whitespace-pre-wrap break-words rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950/70 p-3.5 text-xs font-mono leading-relaxed text-slate-700 dark:text-slate-200 select-all">
            {promptText}
          </pre>

          <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
            <button
              type="button"
              onClick={() => {
                downloadCsvTemplate();
                onNotify(`Downloaded ${CSV_TEMPLATE_FILENAME}`);
              }}
              className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs font-semibold text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-slate-100 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
            >
              <Download className="w-3.5 h-3.5" />
              Download Template CSV
            </button>

            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={onClose}
                className="px-3.5 py-2 rounded-xl text-xs font-semibold text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
              >
                Close
              </button>
              <button
                type="button"
                onClick={handleCopy}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold bg-indigo-600 hover:bg-indigo-700 text-white shadow-sm transition-colors"
              >
                {copied ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                {copied ? 'Copied!' : 'Copy Prompt'}
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
