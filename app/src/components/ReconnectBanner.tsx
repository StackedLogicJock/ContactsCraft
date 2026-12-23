import React from 'react';
import { AlertTriangle, Loader2, RefreshCw } from 'lucide-react';
import { AccountConfig, ProviderId } from '../types';
import { ProviderIcon } from './ProviderIcon';

type CloudProviderId = Extract<ProviderId, 'google' | 'm365' | 'icloud'>;

const CLOUD_PROVIDER_LABELS: Record<CloudProviderId, string> = {
  google: 'Google Contacts',
  m365: 'Microsoft 365',
  icloud: 'iCloud',
};

const isCloudProvider = (val: string): val is CloudProviderId =>
  val === 'google' || val === 'm365' || val === 'icloud';

const AUTH_ERROR_PATTERN =
  /credentials not loaded|(?:^|\D)(?:401|403)(?:\D|$)|invalid_grant|expired|disconnected|oauth/i;

export const isAuthError = (message?: string | null): boolean =>
  Boolean(message && AUTH_ERROR_PATTERN.test(message));

export const needsReconnect = (acc: AccountConfig): boolean => {
  const ptype = (acc.type || '').toLowerCase();
  if (!acc.enabled || acc.status === 'paused' || !isCloudProvider(ptype)) return false;
  const status = String(acc.status || '').toLowerCase();
  const isDisconnected =
    status === 'disconnected'
    || acc.credentials_present === false
    || acc.credentials_expired === true;
  return isDisconnected || isAuthError(acc.last_error);
};

interface ReconnectBannerProps {
  accounts: AccountConfig[];
  reconnectingId: string | null;
  onReconnect: (account: AccountConfig) => void;
}

const reasonText = (acc: AccountConfig): string => {
  if (acc.credentials_present === false) return 'Credentials missing — reconnect to resume sync.';
  if (acc.credentials_expired === true) return 'Session expired — reconnect to resume sync.';
  if (acc.last_error) return acc.last_error;
  return 'Connection requires re-authentication.';
};

export const ReconnectBanner: React.FC<ReconnectBannerProps> = ({
  accounts,
  reconnectingId,
  onReconnect,
}) => {
  const unhealthy = accounts.filter(needsReconnect);
  if (unhealthy.length === 0) return null;

  return (
    <div
      role="alert"
      className="shrink-0 border-b border-amber-200/90 dark:border-amber-500/30 bg-amber-50/95 dark:bg-amber-950/40 px-4 py-2 space-y-1.5"
    >
      {unhealthy.map((acc) => {
        const ptype = acc.type.toLowerCase() as CloudProviderId;
        const providerTitle = CLOUD_PROVIDER_LABELS[ptype];
        const displayName =
          acc.name && acc.name.toLowerCase() !== providerTitle.toLowerCase()
            ? `${providerTitle} (${acc.name})`
            : providerTitle;
        const busy = reconnectingId === acc.id;

        return (
          <div key={acc.id} className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex items-center gap-2 min-w-0 flex-1">
              <AlertTriangle className="w-3.5 h-3.5 text-amber-600 dark:text-amber-400 shrink-0" />
              <ProviderIcon provider={ptype} className="w-3.5 h-3.5 shrink-0" />
              <span className="font-semibold text-amber-950 dark:text-amber-100 shrink-0">
                {displayName}
              </span>
              <span className="text-amber-800/90 dark:text-amber-200/85 truncate" title={reasonText(acc)}>
                — {reasonText(acc)}
              </span>
            </div>
            <button
              type="button"
              onClick={() => onReconnect(acc)}
              disabled={busy}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-amber-600 hover:bg-amber-700 text-white disabled:opacity-55 transition-colors shrink-0 shadow-xs"
            >
              {busy ? (
                <Loader2 className="w-3 h-3 animate-spin" />
              ) : (
                <RefreshCw className="w-3 h-3" />
              )}
              {busy ? 'Reconnecting...' : 'Reconnect'}
            </button>
          </div>
        );
      })}
    </div>
  );
};
