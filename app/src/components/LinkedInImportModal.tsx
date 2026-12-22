import React, { useEffect, useRef, useState } from 'react';
import {
  ArrowRight, ChevronDown, ChevronRight, Clock, ExternalLink, Loader2, ShieldCheck, X,
} from 'lucide-react';

interface LinkedInImportModalProps {
  open: boolean;
  onClose: () => void;
  onImportFile: (file: File) => Promise<void>;
}

const GUIDE_STEPS: Array<{ num: number; content: React.ReactNode }> = [
  {
    num: 1,
    content: (
      <>
        Go to{' '}
        <a
          href="https://www.linkedin.com"
          target="_blank"
          rel="noreferrer"
          className="inline-flex items-center gap-0.5 font-semibold text-[#0A66C2] dark:text-sky-400 hover:underline"
        >
          linkedin.com <ExternalLink className="w-3 h-3" />
        </a>{' '}
        and click your profile photo → <strong className="font-semibold text-slate-900 dark:text-slate-100">Me</strong>
      </>
    ),
  },
  {
    num: 2,
    content: (
      <>
        Select <strong className="font-semibold text-slate-900 dark:text-slate-100">Settings &amp; Privacy</strong> from the dropdown
      </>
    ),
  },
  {
    num: 3,
    content: (
      <>
        In the left sidebar, click <strong className="font-semibold text-slate-900 dark:text-slate-100">Data Privacy</strong>
      </>
    ),
  },
  {
    num: 4,
    content: (
      <>
        Click <strong className="font-semibold text-slate-900 dark:text-slate-100">Get a copy of your data</strong>
      </>
    ),
  },
  {
    num: 5,
    content: (
      <>
        Check the <strong className="font-semibold text-slate-900 dark:text-slate-100">Connections</strong> box, then click{' '}
        <strong className="font-semibold text-slate-900 dark:text-slate-100">Request archive</strong>
        <span className="block text-[11px] text-slate-500 dark:text-slate-400 mt-0.5">
          LinkedIn emails a download link with <span className="font-mono">Connections.csv</span>, usually within 10 minutes.
        </span>
      </>
    ),
  },
];

export const LinkedInBadgeIcon: React.FC<{ className?: string }> = ({ className = 'w-5 h-5' }) => (
  <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" className={className}>
    <path d="M19 3A2 2 0 0 1 21 5V19A2 2 0 0 1 19 21H5A2 2 0 0 1 3 19V5A2 2 0 0 1 5 3H19M8.34 17.34V10.17H5.96V17.34H8.34M7.15 9.19C7.92 9.19 8.53 8.57 8.53 7.81C8.53 7.05 7.92 6.43 7.15 6.43C6.39 6.43 5.77 7.05 5.77 7.81C5.77 8.57 6.39 9.19 7.15 9.19M18.04 17.34V13.4C18.04 11.3 16.92 10.02 15.11 10.02C13.76 10.02 13.06 10.76 12.71 11.31V10.17H10.33C10.36 10.85 10.33 17.34 10.33 17.34H12.71V13.34C12.71 13.12 12.73 12.91 12.79 12.76C12.97 12.33 13.36 11.89 14.03 11.89C14.89 11.89 15.26 12.55 15.26 13.52V17.34H18.04Z" />
  </svg>
);

export const LinkedInImportModal: React.FC<LinkedInImportModalProps> = ({
  open,
  onClose,
  onImportFile,
}) => {
  const [guideOpen, setGuideOpen] = useState(true);
  const [importing, setImporting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!open) return;
    setError(null);
    setImporting(false);
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !importing) onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, importing, onClose]);

  if (!open) return null;

  const handleFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    setError(null);
    setImporting(true);
    try {
      await onImportFile(file);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to import LinkedIn CSV file.');
    } finally {
      setImporting(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 bg-slate-900/50 dark:bg-slate-950/75 backdrop-blur-sm flex items-center justify-center p-4"
      onClick={(e) => {
        if (e.target === e.currentTarget && !importing) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="linkedin-import-title"
        className="bg-white dark:bg-[#111827] rounded-2xl shadow-2xl border border-slate-200 dark:border-slate-700/80 w-full max-w-lg overflow-hidden"
      >
        <div className="px-6 py-4 border-b border-slate-200 dark:border-slate-800 flex items-start justify-between gap-3">
          <div className="flex items-start gap-3 min-w-0">
            <div className="w-10 h-10 rounded-xl bg-[#0A66C2]/10 dark:bg-[#0A66C2]/20 border border-[#0A66C2]/25 dark:border-sky-500/30 text-[#0A66C2] dark:text-sky-400 flex items-center justify-center shrink-0 mt-0.5">
              <LinkedInBadgeIcon className="w-5 h-5" />
            </div>
            <div className="min-w-0 space-y-1">
              <div className="flex items-center gap-2 flex-wrap">
                <h2 id="linkedin-import-title" className="text-sm font-bold text-slate-900 dark:text-slate-100">
                  Import LinkedIn Connections
                </h2>
                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 border border-slate-200/80 dark:border-slate-700">
                  <Clock className="w-3 h-3" /> ~10 minutes · One-time setup
                </span>
              </div>
              <p className="text-xs text-slate-500 dark:text-slate-400 leading-relaxed">
                Bring your LinkedIn connections into ContactsCraft safely via official CSV export
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={importing}
            aria-label="Close modal"
            className="p-1.5 rounded-lg text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 disabled:opacity-45 shrink-0"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-6 space-y-4">
          <div className="rounded-xl border border-emerald-200/80 dark:border-emerald-500/25 bg-emerald-50/60 dark:bg-emerald-500/10 px-3.5 py-3 flex items-start gap-2.5">
            <ShieldCheck className="w-4 h-4 text-emerald-600 dark:text-emerald-400 shrink-0 mt-0.5" />
            <p className="text-xs text-slate-700 dark:text-slate-300 leading-relaxed">
              <strong className="font-semibold text-slate-900 dark:text-slate-100">Why official CSV export?</strong>{' '}
              It is safe, local, and read-only — your file is parsed on your machine with zero browser scraping, no third-party extensions, and no risk to your LinkedIn account.
            </p>
          </div>

          <div className="rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/60 dark:bg-slate-900/40 overflow-hidden">
            <button
              type="button"
              onClick={() => setGuideOpen((v) => !v)}
              aria-expanded={guideOpen}
              className="w-full px-4 py-3 flex items-center justify-between gap-2 text-left hover:bg-slate-100/70 dark:hover:bg-slate-800/50 transition-colors"
            >
              <span className="text-xs font-bold text-slate-800 dark:text-slate-100">
                How to export Connections.csv from LinkedIn (5 steps)
              </span>
              {guideOpen ? (
                <ChevronDown className="w-4 h-4 text-slate-500 dark:text-slate-400 shrink-0" />
              ) : (
                <ChevronRight className="w-4 h-4 text-slate-500 dark:text-slate-400 shrink-0" />
              )}
            </button>

            {guideOpen && (
              <ol className="px-4 pb-4 pt-1 space-y-2.5 border-t border-slate-200/70 dark:border-slate-800/80">
                {GUIDE_STEPS.map((step) => (
                  <li key={step.num} className="flex items-start gap-2.5 text-xs text-slate-700 dark:text-slate-300 leading-relaxed">
                    <span className="w-5 h-5 rounded-full bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 text-[11px] font-bold text-slate-700 dark:text-slate-200 flex items-center justify-center shrink-0 mt-0.5">
                      {step.num}
                    </span>
                    <div className="min-w-0">{step.content}</div>
                  </li>
                ))}
              </ol>
            )}
          </div>

          <p className="text-[11px] text-slate-500 dark:text-slate-400 leading-relaxed">
            Automatically maps <span className="font-mono text-slate-700 dark:text-slate-300">First Name</span>,{' '}
            <span className="font-mono text-slate-700 dark:text-slate-300">Last Name</span>,{' '}
            <span className="font-mono text-slate-700 dark:text-slate-300">Email Address</span>,{' '}
            <span className="font-mono text-slate-700 dark:text-slate-300">Company</span>,{' '}
            <span className="font-mono text-slate-700 dark:text-slate-300">Position</span>, and{' '}
            <span className="font-mono text-slate-700 dark:text-slate-300">Connected On</span> with duplicate detection and a pre-import backup.
          </p>

          {error && (
            <div className="text-xs text-rose-700 dark:text-rose-300 bg-rose-50 dark:bg-rose-500/15 border border-rose-200 dark:border-rose-500/30 rounded-xl px-3 py-2">
              {error}
            </div>
          )}
        </div>

        <div className="px-6 py-3.5 border-t border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-900/40 flex items-center justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            disabled={importing}
            className="px-3.5 py-2 rounded-xl text-xs font-semibold border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 disabled:opacity-45"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={() => fileInputRef.current?.click()}
            disabled={importing}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold bg-[#0A66C2] hover:bg-[#004182] text-white shadow-sm disabled:opacity-55 transition-colors"
          >
            {importing ? (
              <>
                <Loader2 className="w-3.5 h-3.5 animate-spin" /> Importing…
              </>
            ) : (
              <>
                Select Connections.csv <ArrowRight className="w-3.5 h-3.5" />
              </>
            )}
          </button>
          <input
            ref={fileInputRef}
            type="file"
            accept=".csv,text/csv"
            className="hidden"
            onChange={handleFileChange}
          />
        </div>
      </div>
    </div>
  );
};
