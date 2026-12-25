export interface AddressEntry {
  label: string;
  street?: string | null;
  city?: string | null;
  state?: string | null;
  region?: string | null;
  zip?: string | null;
  postal_code?: string | null;
  country?: string | null;
  formatted?: string | null;
  raw?: string | null;
}

export interface PhoneEntry {
  label: string;
  number: string;
  country_code?: string | null;
}

export interface EmailEntry {
  label: string;
  email: string;
}

export type GroupProvider = ProviderId | 'local' | 'all';

export interface ContactGroup {
  id: string;
  name: string;
  provider?: GroupProvider;
  remote_id?: string | null;
  remote_ids?: Record<string, string>;
  members: string[];
}

export interface CreateGroupRequest {
  name: string;
  provider?: GroupProvider;
  member_ids?: string[];
}

export interface UpdateGroupRequest {
  name?: string;
  provider?: GroupProvider;
  member_ids?: string[];
}

export type SmartFilterField =
  | 'provider' | 'group' | 'phone' | 'email' | 'company' | 'notes' | 'name' | 'title' | 'pinned'
  | 'city' | 'region' | 'country' | 'address' | 'birthday' | 'updated';

export type SmartFilterOperator =
  | 'is' | 'is_not' | 'contains' | 'not_contains' | 'is_empty' | 'is_not_empty';

export interface SmartFilterRule {
  field: SmartFilterField;
  operator: SmartFilterOperator;
  value: string;
}

export interface SmartFilter {
  id: string;
  name: string;
  match_mode: 'all' | 'any';
  rules: SmartFilterRule[];
}

export interface ProviderLink {
  provider: ProviderId;
  remote_id: string;
  etag?: string | null;
  last_synced_hash?: string | null;
  last_synced_avatar_hash?: string | null;
  last_pushed_at?: number | null;
  raw_vcard?: string | null;
}

export interface CanonicalContact {
  id: string;
  first_name: string;
  last_name: string;
  nick_name?: string | null;
  company?: string | null;
  title?: string | null;
  emails: EmailEntry[];
  phones: PhoneEntry[];
  addresses: AddressEntry[];
  groups: string[];
  group_ids?: string[];
  profile?: 'shared' | 'work' | 'personal';
  tags?: string[];
  birthday?: string | null;
  notes?: string | null;
  raw_vcard?: string | null;
  etag?: string | null;
  last_modified?: number | null;
  updated_at?: string | number | null;
  last_pushed_at?: number | null;
  is_unsynced?: boolean;
  source_accounts: Record<string, string>;
  pinned?: boolean;
  photo_url?: string | null;
  avatar_url?: string | null;
  avatar_hash?: string | null;
  links?: Record<string, ProviderLink>;
}

export interface DuplicateCluster {
  cluster_id: string;
  contacts: string[];
  confidence: number;
  reason: string;
}

export interface IgnoreDuplicateResponse {
  status: string;
  contact_ids: string[];
  total_ignored_pairs: number;
}

export interface MergeExactResponse {
  merged_clusters: number;
  removed_contacts: number;
  backup_filename?: string | null;
}

export type HygieneIssueType = 'duplicate_fields' | 'unformatted_phones' | 'empty_stub';

export interface HygieneIssue {
  contact_id: string;
  contact_name: string;
  issue_type: HygieneIssueType;
  summary: string;
  details: string;
}

export interface ApplyHygieneFixResponse {
  fixed_count: number;
  deleted_count: number;
}

export interface UpdateCheckResult {
  current_version: string;
  latest_version: string | null;
  update_available: boolean;
  release_url: string;
  published_at?: string | null;
  error?: string | null;
}

export interface TrashedContact {
  contact_id: string;
  display_name: string;
  first_name: string;
  last_name: string;
  company?: string | null;
  emails: string[];
  phones: string[];
  deleted_at: string;
  days_remaining: number;
}

export interface SyncStatus {
  provider_id: string;
  last_sync_token?: string | null;
  last_sync_timestamp: number;
  status: string;
}

export type ProviderId = 'macos' | 'icloud' | 'google' | 'm365';
export type SyncDirection = 'two_way' | 'pull_only' | 'push_only';

export interface AccountSyncStats {
  pulled: number;
  pushed: number;
  conflicts: number;
  remote_total?: number;
}

export interface BridgedContainer {
  identifier: string;
  name: string;
  raw_name?: string | null;
  type: 'local' | 'carddav' | 'exchange' | 'unassigned';
  contact_count: number;
  provider_hint?: string | null;
  display_label?: string | null;
  is_default?: boolean;
  is_empty?: boolean;
}

export interface AccountConfig {
  id: string;
  name: string;
  type: string;
  credentials: Record<string, unknown>;
  enabled: boolean;
  paused?: boolean;
  sync_direction: SyncDirection;
  auto_sync_minutes?: number;
  account_profile?: 'all' | 'work' | 'personal';
  scoped_groups?: string[];
  last_error?: string | null;
  status?: 'healthy' | 'paused' | 'error';
  credentials_present?: boolean;
  credentials_expired?: boolean;
  stats?: AccountSyncStats;
  include_other_contacts?: boolean;
  sync_labels?: boolean;
  bridged_containers?: BridgedContainer[];
  add_new?: boolean;
}

export interface ViewPreferences { nameFormat: 'first_last' | 'last_first'; sortBy: 'name' | 'company' | 'updated_at'; density?: 'comfy' | 'compact'; }
export interface AccountTestResult {
  ok: boolean;
  provider: string;
  status_code?: number;
  detail: string;
  guidance?: string;
  containers?: (BridgedContainer | string)[];
  groups_count?: number;
}
export interface OAuthStartResponse {
  ok: boolean;
  status: 'pending' | 'needs_client_id' | 'completed' | 'error';
  provider: 'google' | 'm365';
  auth_url?: string;
  redirect_uri?: string;
  state?: string;
  detail?: string;
  setup_url?: string;
}
export interface OAuthStatusResponse {
  provider: 'google' | 'm365';
  status: 'idle' | 'pending' | 'completed' | 'error';
  detail?: string;
  error?: string;
  auth_url?: string;
  redirect_uri?: string;
}
export type BackupProvider = ProviderId | 'unified';
export type BackupReason = 'pre_sync' | 'pre_merge' | 'pre_import' | 'manual';
export type RestoreMode = 'local_only' | 'push_to_cloud';
export interface BackupEntry { id: string; provider: BackupProvider; reason: BackupReason; filename: string; path: string; created_at: string; contact_count: number; size_bytes: number; }
export interface BackupPreview extends BackupEntry { sample_names: string[]; }
export interface RestoreBackupRequest { provider: BackupProvider; filename: string; mode: RestoreMode; }
export interface RestoreBackupResponse { status: string; provider?: BackupProvider; filename: string; mode?: RestoreMode; restored_count: number; safety_backup?: BackupEntry | null; sync_directions_updated?: string[]; }
export interface BackupSettings { retention_count: number; auto_backup_before_sync: boolean; backup_dir: string; }
export interface HealthResponse { status: string; pending_changes?: number; platform?: string; }
export type SyncingTarget = null | 'all' | string;
export interface SyncAccountReport {
  pulled?: number;
  pushed?: number;
  conflicts?: number;
  deleted?: number;
  error?: string | null;
}
export interface SyncResponse {
  status: string;
  pending_changes?: number;
  last_synced?: string | null;
  active_accounts?: number;
  totals?: {
    pulled?: number;
    pushed?: number;
    conflicts?: number;
    deleted?: number;
    groups_pruned?: number;
  };
  accounts?: Record<string, SyncAccountReport>;
}
export interface SyncStatusSummary {
  status: string;
  pending_changes: number;
  unsynced_contacts?: number;
  pending_deleted_contacts?: number;
  pending_deleted_groups?: number;
  active_push_providers?: string[];
  last_synced?: string | null;
}
export interface PendingChangeItem {
  contact_id: string;
  name: string;
  provider: string;
  reason: string;
}
export interface PendingChangesResponse {
  total: number;
  items: PendingChangeItem[];
}
export interface ActivityEvent { id: string; timestamp: string; action: string; detail: string; count?: number; }
export type SyncLogLevel = 'INFO' | 'WARN' | 'ERROR';
export type AuditCategory = 'sync' | 'merge' | 'details' | 'backup';
export interface AffectedContactRef {
  id: string;
  name: string;
}
export interface AuditFieldChange {
  contact_name: string;
  field: string;
  old_value?: string | null;
  new_value?: string | null;
}
export interface SyncLogEntry {
  timestamp: string;
  level: SyncLogLevel;
  category?: AuditCategory;
  provider: string;
  action: string;
  message: string;
  details?: Record<string, unknown>;
  affected_contacts?: AffectedContactRef[];
  field_changes?: AuditFieldChange[];
}
export interface ImportContactsResponse { imported: number; skipped: number; }
export interface ParseRawResponse { response?: string; detected_emails?: string[]; detected_phones?: string[]; note?: string; }

export interface ParsedContactPatch {
  first_name?: string;
  last_name?: string;
  company?: string;
  title?: string;
  emails: EmailEntry[];
  phones: PhoneEntry[];
  notes?: string;
  sourceNote?: string;
}

export type BridgeMode = 'live' | 'local';

export class EtagConflictError extends Error {
  readonly status = 409;
  readonly serverContact?: CanonicalContact;

  constructor(message = 'Contact was modified remotely (HTTP 409 ETag conflict).', serverContact?: CanonicalContact) {
    super(message);
    this.name = 'EtagConflictError';
    this.serverContact = serverContact;
  }
}
