import React from 'react';
import { AccountConfig, BridgedContainer, ProviderId } from '../types';

export type ProviderIconKind = ProviderId | 'local' | 'system' | 'unified' | string;

interface ProviderIconProps {
  provider: ProviderIconKind;
  className?: string;
}

export const ProviderIcon: React.FC<ProviderIconProps> = ({ provider, className = 'w-4 h-4' }) => {
  const gradId = React.useId();
  const key = (provider || '').toLowerCase();

  if (key === 'google') {
    return (
      <svg viewBox="0 0 24 24" fill="none" className={className} aria-hidden="true">
        <path
          d="M21.8 12.23c0-.72-.06-1.41-.19-2.08H12v3.94h5.49a4.7 4.7 0 0 1-2.04 3.08v2.56h3.3c1.93-1.78 3.05-4.4 3.05-7.5Z"
          fill="#4285F4"
        />
        <path
          d="M12 22c2.76 0 5.07-.91 6.76-2.47l-3.3-2.56c-.91.61-2.08.98-3.46.98-2.66 0-4.92-1.8-5.73-4.21H2.86v2.64A10.2 10.2 0 0 0 12 22Z"
          fill="#34A853"
        />
        <path
          d="M6.27 13.74a6.13 6.13 0 0 1 0-3.48V7.62H2.86a10.2 10.2 0 0 0 0 8.76l3.41-2.64Z"
          fill="#FBBC05"
        />
        <path
          d="M12 6.05c1.5 0 2.85.52 3.91 1.53l2.93-2.93C17.06 2.99 14.76 2 12 2a10.2 10.2 0 0 0-9.14 5.62l3.41 2.64c.81-2.41 3.07-4.21 5.73-4.21Z"
          fill="#EA4335"
        />
      </svg>
    );
  }

  if (key === 'm365' || key === 'microsoft' || key === 'exchange' || key === 'outlook') {
    return (
      <svg viewBox="0 0 24 24" fill="none" className={className} aria-hidden="true">
        <rect x="2.5" y="2.5" width="9" height="9" rx="1.2" fill="#F25022" />
        <rect x="12.5" y="2.5" width="9" height="9" rx="1.2" fill="#7FBA00" />
        <rect x="2.5" y="12.5" width="9" height="9" rx="1.2" fill="#00A4EF" />
        <rect x="12.5" y="12.5" width="9" height="9" rx="1.2" fill="#FFB900" />
      </svg>
    );
  }

  if (key === 'icloud' || key === 'apple') {
    return (
      <svg viewBox="0 0 24 24" fill="none" className={className} aria-hidden="true">
        <defs>
          <linearGradient id={gradId} x1="3" y1="6" x2="21" y2="19" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#38BDF8" />
            <stop offset="100%" stopColor="#0284C7" />
          </linearGradient>
        </defs>
        <path
          d="M7.2 19h10.25a4.3 4.3 0 0 0 .82-8.52A5.85 5.85 0 0 0 6.86 8.95 4.85 4.85 0 0 0 7.2 19Z"
          fill={`url(#${gradId})`}
        />
        <path
          d="M17.45 19H7.2a4.85 4.85 0 0 1-.34-9.69 5.85 5.85 0 0 1 11.41 1.17A4.3 4.3 0 0 1 17.45 19Z"
          stroke="white"
          strokeOpacity="0.28"
          strokeWidth="0.7"
        />
      </svg>
    );
  }

  if (key === 'macos') {
    return (
      <svg viewBox="0 0 24 24" fill="none" className={className} aria-hidden="true">
        <rect x="3" y="2.5" width="15.5" height="19" rx="2.6" fill="#8B6F4E" />
        <rect x="4.5" y="3.8" width="12.5" height="16.4" rx="1.6" fill="#F8F5F0" />
        <circle cx="10.75" cy="9.4" r="2.35" fill="#64748B" />
        <path
          d="M6.9 16.4c.42-2.05 1.98-3.25 3.85-3.25s3.43 1.2 3.85 3.25"
          fill="#64748B"
        />
        <rect x="18.5" y="4.5" width="2.5" height="3.6" rx="0.8" fill="#3B82F6" />
        <rect x="18.5" y="9" width="2.5" height="3.6" rx="0.8" fill="#22C55E" />
        <rect x="18.5" y="13.5" width="2.5" height="3.6" rx="0.8" fill="#F59E0B" />
      </svg>
    );
  }

  return (
    <svg viewBox="0 0 24 24" fill="none" className={className} aria-hidden="true">
      <rect x="3" y="4" width="18" height="16" rx="3" stroke="currentColor" strokeWidth="1.8" />
      <circle cx="12" cy="10" r="2.2" fill="currentColor" />
      <path d="M8.2 16.5c.6-1.7 2-2.7 3.8-2.7s3.2 1 3.8 2.7" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
    </svg>
  );
};

export function formatBridgedLabel(container: BridgedContainer): string {
  if (container.display_label) return container.display_label;
  const hint = (container.provider_hint || '').toLowerCase();
  if (hint === 'icloud') return 'iCloud (via macOS)';
  if (hint === 'google') return 'Google (via macOS)';
  if (hint === 'm365') return 'Exchange / Microsoft (via macOS)';
  if (hint === 'local' || container.type === 'local') return 'Local Mac';
  return `${container.name} (via macOS)`;
}

export function isNonEmptyBridgedContainer(container: BridgedContainer): boolean {
  return !container.is_empty && container.contact_count > 0;
}

export function getProviderExclusivityMessage(
  _provider: ProviderId,
  _accounts: AccountConfig[],
): string | null {
  // Direct cloud connections (Google, Microsoft 365, iCloud) are always allowed
  // alongside Local macOS Contacts because containers are deduplicated automatically.
  return null;
}

const getMirroredDirectProvider = (container: BridgedContainer): 'google' | 'm365' | null => {
  const hint = (container.provider_hint || '').toLowerCase();
  if (hint === 'google') return 'google';
  if (hint === 'm365' || hint === 'exchange' || hint === 'microsoft' || container.type === 'exchange') {
    return 'm365';
  }
  return null;
};

export const BridgedContainerPills: React.FC<{
  containers?: BridgedContainer[];
  compact?: boolean;
  accounts?: AccountConfig[];
  showMirrorStatus?: boolean;
}> = ({
  containers,
  compact = false,
  accounts = [],
  showMirrorStatus = false,
}) => {
  const visible = (containers ?? []).filter(isNonEmptyBridgedContainer);
  if (visible.length === 0) return null;
  const activeDirect = new Set(
    accounts
      .filter((a) => a.enabled && a.status !== 'paused' && !a.paused && (a.type === 'google' || a.type === 'm365'))
      .map((a) => a.type),
  );
  return (
    <div className={`flex flex-wrap items-center ${compact ? 'gap-1 mt-1' : 'gap-1.5 mt-2'}`}>
      {visible.map((c) => {
        const hint = (c.provider_hint || (c.type === 'local' ? 'local' : 'macos')).toLowerCase();
        const label = formatBridgedLabel(c);
        const mirroredProvider = showMirrorStatus ? getMirroredDirectProvider(c) : null;
        const directActive = mirroredProvider ? activeDirect.has(mirroredProvider) : false;
        const providerLabel = mirroredProvider === 'google' ? 'Google' : 'Microsoft 365';
        const mirrorStatusText = mirroredProvider
          ? directActive
            ? `Skipped · Synced via direct ${providerLabel}`
            : `Pull-only · Enable ${providerLabel} Cloud for two-way sync`
          : null;
        const pillCls =
          mirroredProvider && directActive
            ? 'bg-slate-100 dark:bg-slate-800/80 text-slate-600 dark:text-slate-300 border-slate-200 dark:border-slate-700'
            : mirroredProvider && !directActive
              ? 'bg-amber-50/80 dark:bg-amber-500/10 text-amber-800 dark:text-amber-300 border-amber-200/80 dark:border-amber-500/30'
              : hint === 'icloud'
                ? 'bg-sky-50 dark:bg-sky-500/15 text-sky-700 dark:text-sky-300 border-sky-200 dark:border-sky-500/30'
                : hint === 'm365'
                  ? 'bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300 border-indigo-200 dark:border-indigo-500/30'
                  : hint === 'google'
                    ? 'bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-500/30'
                    : 'bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 border-slate-200 dark:border-slate-700';
        return (
          <span
            key={c.identifier}
            title={`${c.raw_name || c.name} · ${c.type} · ${c.contact_count} contact(s)${mirrorStatusText ? ` — ${mirrorStatusText}` : ''}`}
            className={`inline-flex flex-wrap items-center rounded-full font-medium border ${
              compact ? 'gap-1 px-1.5 py-0.5 text-[10px]' : 'gap-1.5 px-2.5 py-0.5 text-[11px]'
            } ${pillCls}`}
          >
            <ProviderIcon provider={hint} className={compact ? 'w-2.5 h-2.5 shrink-0' : 'w-3 h-3 shrink-0'} />
            <span>{label}</span>
            <span className="opacity-70 tabular-nums">({c.contact_count})</span>
            {mirrorStatusText && (
              <>
                <span className="opacity-50" aria-hidden="true">·</span>
                <span className="font-semibold">{mirrorStatusText}</span>
              </>
            )}
          </span>
        );
      })}
    </div>
  );
};
