import {
  AccountConfig, BackupEntry, BackupPreview, BackupProvider, BackupReason,
  BackupSettings, CanonicalContact, RestoreBackupRequest, RestoreBackupResponse,
} from './types';
import { DEMO_CONTACTS } from './demoData';

const now = Date.now();
const isoAgo = (mins: number) => new Date(now - mins * 60_000).toISOString();

const filterByProvider = (contacts: CanonicalContact[], provider: BackupProvider): CanonicalContact[] =>
  provider === 'unified'
    ? contacts
    : contacts.filter((c) => Boolean(c.source_accounts?.[provider] || c.links?.[provider]));

const makeFilename = (provider: BackupProvider, reason: BackupReason, date = new Date()): string => {
  const stamp = date.toISOString().replace(/[-:]/g, '').replace(/\.\d+Z$/, '').replace('T', '-');
  return `${provider}_${stamp}_${reason}.vcf`;
};

const sampleNamesFor = (contacts: CanonicalContact[], limit = 10): string[] =>
  contacts.slice(0, limit).map((c) => `${c.first_name} ${c.last_name}`.trim() || c.emails[0]?.email || 'Unknown');

const initialEntry = (
  provider: BackupProvider,
  reason: BackupReason,
  minsAgo: number,
  count: number,
  sizeBytes: number,
): BackupEntry => {
  const created_at = isoAgo(minsAgo);
  const filename = makeFilename(provider, reason, new Date(now - minsAgo * 60_000));
  return {
    id: `${provider}:${filename}`,
    provider,
    reason,
    filename,
    path: `~/Backups/Contacts/${provider}/${filename}`,
    created_at,
    contact_count: count,
    size_bytes: sizeBytes,
  };
};

let demoSettings: BackupSettings = {
  retention_count: 30,
  auto_backup_before_sync: true,
  backup_dir: '~/Backups/Contacts',
};

let demoBackups: BackupEntry[] = [
  initialEntry('unified', 'pre_sync', 22, DEMO_CONTACTS.length, 19_480),
  initialEntry('icloud', 'pre_sync', 22, filterByProvider(DEMO_CONTACTS, 'icloud').length || 3, 7_620),
  initialEntry('google', 'pre_sync', 22, filterByProvider(DEMO_CONTACTS, 'google').length || 3, 8_140),
  initialEntry('m365', 'manual', 95, filterByProvider(DEMO_CONTACTS, 'm365').length || 2, 5_390),
  initialEntry('unified', 'pre_merge', 240, DEMO_CONTACTS.length + 1, 20_840),
  initialEntry('icloud', 'manual', 1440, filterByProvider(DEMO_CONTACTS, 'icloud').length || 3, 7_410),
  initialEntry('google', 'pre_merge', 1620, filterByProvider(DEMO_CONTACTS, 'google').length || 3, 8_490),
];

const pruneProvider = (provider: BackupProvider) => {
  const keptForProvider = demoBackups
    .filter((b) => b.provider === provider)
    .sort((a, b) => b.created_at.localeCompare(a.created_at))
    .slice(0, Math.max(1, demoSettings.retention_count));
  const keptIds = new Set(keptForProvider.map((b) => b.id));
  demoBackups = demoBackups.filter((b) => b.provider !== provider || keptIds.has(b.id));
};

export const demoBackupStore = {
  getBackups: (provider?: BackupProvider): BackupEntry[] => {
    const items = provider ? demoBackups.filter((b) => b.provider === provider) : demoBackups;
    return structuredClone([...items].sort((a, b) => b.created_at.localeCompare(a.created_at)));
  },

  createBackup: (
    provider: BackupProvider,
    reason: BackupReason,
    contacts: CanonicalContact[],
    pushActivity: (action: string, detail: string, count?: number) => void,
  ): BackupEntry => {
    const scoped = filterByProvider(contacts, provider);
    const filename = makeFilename(provider, reason);
    const entry: BackupEntry = {
      id: `${provider}:${filename}`,
      provider,
      reason,
      filename,
      path: `${demoSettings.backup_dir}/${provider}/${filename}`,
      created_at: new Date().toISOString(),
      contact_count: scoped.length,
      size_bytes: Math.max(512, scoped.length * 1_640),
    };
    demoBackups = [entry, ...demoBackups];
    pruneProvider(provider);
    pushActivity('backup', `Created ${provider} backup (${filename})`, scoped.length);
    return structuredClone(entry);
  },

  previewBackup: (provider: BackupProvider, filename: string, contacts: CanonicalContact[]): BackupPreview => {
    const entry = demoBackups.find((b) => b.provider === provider && b.filename === filename);
    if (!entry) throw new Error(`Backup not found: ${provider}/${filename}`);
    const scoped = filterByProvider(contacts.length ? contacts : DEMO_CONTACTS, provider);
    return {
      ...structuredClone(entry),
      sample_names: sampleNamesFor(scoped.length ? scoped : DEMO_CONTACTS, 10),
    };
  },

  restoreBackup: (
    req: RestoreBackupRequest,
    contacts: CanonicalContact[],
    accounts: AccountConfig[],
    onResetContacts: () => number,
    onPauseOutbound: (providers: string[]) => string[],
    pushActivity: (action: string, detail: string, count?: number) => void,
  ): RestoreBackupResponse => {
    const safety = demoBackupStore.createBackup(req.provider, 'manual', contacts, pushActivity);
    const restoredCount = onResetContacts();
    const targetIds = req.provider === 'unified'
      ? accounts.filter((a) => a.enabled).map((a) => a.type)
      : [req.provider];
    const updatedDirs = req.mode === 'local_only' ? onPauseOutbound(targetIds) : [];
    const modeLabel = req.mode === 'local_only' ? 'local only (outbound paused)' : 'pushed to cloud';
    pushActivity('restore', `Restored ${req.provider} snapshot ${req.filename} (${modeLabel})`, restoredCount);
    return {
      status: 'restored',
      provider: req.provider,
      filename: req.filename,
      mode: req.mode,
      restored_count: restoredCount,
      safety_backup: safety,
      sync_directions_updated: updatedDirs,
    };
  },

  deleteBackup: (
    provider: BackupProvider,
    filename: string,
    pushActivity: (action: string, detail: string, count?: number) => void,
  ) => {
    demoBackups = demoBackups.filter((b) => !(b.provider === provider && b.filename === filename));
    pushActivity('backup', `Deleted ${provider} backup (${filename})`, 1);
    return { status: 'deleted', provider, filename };
  },

  getSettings: (): BackupSettings => structuredClone(demoSettings),

  updateSettings: (settings: BackupSettings): BackupSettings => {
    demoSettings = {
      retention_count: Math.max(1, Math.min(500, Math.round(settings.retention_count || 30))),
      auto_backup_before_sync: Boolean(settings.auto_backup_before_sync),
      backup_dir: settings.backup_dir || '~/Backups/Contacts',
    };
    (['unified', 'icloud', 'google', 'm365'] as BackupProvider[]).forEach(pruneProvider);
    return structuredClone(demoSettings);
  },
};
