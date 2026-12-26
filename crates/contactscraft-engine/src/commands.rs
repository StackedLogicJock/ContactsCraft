//! Command registry, response payloads, activity events, and engine errors.

use std::collections::BTreeMap;
use std::path::PathBuf;

use chrono::{DateTime, Utc};
use contactscraft_core::{
    AccountConfig, AuditFieldChange, BackupEntry, BackupProvider, BackupReason, CanonicalContact,
    ContactGroup, ContactProfile, CoreError, DryRunPlan, DuplicateCluster, GroupProviderKind,
    HygieneIssue, HygieneIssueType, MergeFieldOverrides, SmartFilter, TrashedContactView,
};
use contactscraft_sync::{ProviderCredentials, SyncCycleReport, SyncError, V1Provider};
use contactscraft_vcard::{ParsedSignature, VcardError};
use serde::{Deserialize, Serialize};
use thiserror::Error;
use uuid::Uuid;

/// Maximum accounts allowed per cloud provider (soft cap matching V1).
pub const MAX_ACCOUNTS_PER_PROVIDER: usize = 5;

/// Redacted activity log entry recorded on mutations and sync cycles.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ActivityEvent {
    pub id: String,
    pub timestamp: DateTime<Utc>,
    pub category: String,
    pub action: String,
    pub detail: String,
    pub provider: String,
    #[serde(default)]
    pub counts: BTreeMap<String, usize>,
    #[serde(default)]
    pub field_changes: Vec<AuditFieldChange>,
}

/// Supported file export formats.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ExportFormat {
    Vcf,
    Csv,
}

/// Errors returned by command dispatch, storage, or automation sandboxing.
#[derive(Debug, Error)]
pub enum EngineError {
    /// Required automation root directory does not exist or is not a directory.
    #[error("invalid automation {label} root: {}", path.display())]
    InvalidAutomationRoot { label: &'static str, path: PathBuf },

    /// Supplied path could not be resolved or canonicalized.
    #[error("invalid path {}: {reason}", path.display())]
    InvalidPath { path: PathBuf, reason: String },

    /// Supplied path escapes the configured automation root.
    #[error("{access} path {} is outside allowed root {}", path.display(), root.display())]
    PathOutsideRoot {
        access: &'static str,
        path: PathBuf,
        root: PathBuf,
    },

    /// Requested record was not found.
    #[error("not found: {0}")]
    NotFound(String),

    /// Validation failure (e.g. unsupported file extension, account cap exceeded).
    #[error("validation error: {0}")]
    Validation(String),

    /// Storage or SQLite failure.
    #[error("storage error: {0}")]
    Storage(String),

    /// Core domain error.
    #[error(transparent)]
    Core(#[from] CoreError),

    /// vCard / CSV codec error.
    #[error(transparent)]
    Vcard(#[from] VcardError),

    /// Sync engine error.
    #[error(transparent)]
    Sync(#[from] SyncError),

    /// Command is not yet supported in this mode.
    #[error("not yet implemented: {0}")]
    Unsupported(&'static str),
}

/// Registered engine commands shared identically by the GUI, CLI, and MCP server.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "command", rename_all = "snake_case")]
pub enum Command {
    /// Return workspace status, version, and safety invariants.
    Health,

    // Contacts
    ListContacts {
        #[serde(default)]
        query: Option<String>,
        #[serde(default)]
        group_id: Option<Uuid>,
        #[serde(default)]
        profile: Option<ContactProfile>,
    },
    GetContact {
        id: Uuid,
    },
    CreateContact {
        contact: Box<CanonicalContact>,
    },
    UpdateContact {
        contact: Box<CanonicalContact>,
    },
    DeleteContact {
        id: Uuid,
    },
    BulkDeleteContacts {
        contact_ids: Vec<Uuid>,
        #[serde(default)]
        force: bool,
    },
    SetContactAvatar {
        contact_id: Uuid,
        #[serde(default)]
        bytes: Option<Vec<u8>>,
    },
    BulkUpdateContacts {
        contact_ids: Vec<Uuid>,
        #[serde(default)]
        company: Option<String>,
        #[serde(default)]
        title: Option<String>,
        #[serde(default)]
        profile: Option<ContactProfile>,
        #[serde(default)]
        pinned: Option<bool>,
        #[serde(default)]
        add_group_ids: Vec<Uuid>,
        #[serde(default)]
        remove_group_ids: Vec<Uuid>,
        #[serde(default)]
        clear_notes: bool,
    },
    ParseSignature {
        text: String,
    },

    // Groups
    ListGroups,
    CreateGroup {
        name: String,
        #[serde(default)]
        provider: GroupProviderKind,
        #[serde(default)]
        member_ids: Vec<Uuid>,
    },
    UpdateGroup {
        id: Uuid,
        #[serde(default)]
        name: Option<String>,
        #[serde(default)]
        member_ids: Option<Vec<Uuid>>,
    },
    DeleteGroup {
        id: Uuid,
    },

    // Smart Filters
    ListSmartFilters,
    SaveSmartFilter {
        filter: SmartFilter,
    },
    DeleteSmartFilter {
        id: String,
    },
    EvaluateSmartFilter {
        id: String,
    },

    // Deduplication & Hygiene
    ScanDuplicates,
    MergeContacts {
        contact_ids: Vec<Uuid>,
        #[serde(default)]
        primary_id: Option<Uuid>,
        #[serde(default)]
        overrides: Option<MergeFieldOverrides>,
    },
    MergeAllExact,
    IgnoreDuplicatePair {
        a: Uuid,
        b: Uuid,
    },
    ScanHygiene,
    ApplyHygieneFix {
        contact_id: Uuid,
        issue_type: HygieneIssueType,
    },

    // Accounts & Sync
    ListAccounts,
    AddAccount {
        account: AccountConfig,
    },
    UpdateAccount {
        account: AccountConfig,
    },
    RemoveAccount {
        id: String,
    },
    SaveAccountCredentials {
        account_id: String,
        credentials: ProviderCredentials,
    },
    ListCredentialStatuses,
    SyncPreview,
    SyncRun {
        #[serde(default)]
        provider_filter: Option<String>,
        #[serde(default)]
        force: bool,
    },

    // Backups & Trash
    GetBackupSettings,
    UpdateBackupSettings {
        retention_count: usize,
        auto_backup_before_sync: bool,
    },
    ListBackups {
        #[serde(default)]
        provider: Option<BackupProvider>,
    },
    CreateBackup {
        provider: BackupProvider,
        reason: BackupReason,
    },
    RestoreBackup {
        provider: BackupProvider,
        filename: String,
        #[serde(default)]
        push_to_cloud: bool,
    },
    ListTrash,
    RestoreTrash {
        contact_id: Uuid,
    },
    PurgeTrash {
        #[serde(default)]
        contact_id: Option<Uuid>,
    },

    // Sandboxed File I/O & Audit
    ImportFile {
        path: PathBuf,
    },
    ExportFile {
        path: PathBuf,
        format: ExportFormat,
    },
    ListActivity {
        #[serde(default)]
        limit: Option<usize>,
    },
}

/// Health snapshot returned by `Command::Health`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct HealthReport {
    pub app: String,
    pub version: String,
    pub timestamp: DateTime<Utc>,
    pub mass_delete_threshold: usize,
    pub trash_retention_days: i64,
    pub v1_providers: Vec<V1Provider>,
    pub contact_count: usize,
    pub group_count: usize,
    pub account_count: usize,
    pub stage: String,
}

/// Import summary returned by `Command::ImportFile`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ImportReport {
    pub imported: usize,
    pub skipped: usize,
    pub backup_filename: String,
}

/// Export summary returned by `Command::ExportFile`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ExportReport {
    pub path: PathBuf,
    pub format: ExportFormat,
    pub exported: usize,
}

/// Exact merge summary returned by `Command::MergeAllExact`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct MergeExactReport {
    pub merged_clusters: usize,
    pub removed_contacts: usize,
    pub backup_filename: Option<String>,
}

/// Signature extraction result DTO.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SignatureReport {
    pub first_name: Option<String>,
    pub last_name: Option<String>,
    pub company: Option<String>,
    pub title: Option<String>,
    pub emails: Vec<(String, String)>,
    pub phones: Vec<(String, String)>,
}

impl From<ParsedSignature> for SignatureReport {
    fn from(s: ParsedSignature) -> Self {
        Self {
            first_name: s.first_name,
            last_name: s.last_name,
            company: s.company,
            title: s.title,
            emails: s.emails.into_iter().map(|e| (e.label, e.email)).collect(),
            phones: s.phones.into_iter().map(|p| (p.label, p.number)).collect(),
        }
    }
}

/// Structured result emitted by `Engine::dispatch`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum CommandOutput {
    Health(HealthReport),
    Contacts {
        contacts: Vec<CanonicalContact>,
    },
    Contact(Box<CanonicalContact>),
    Deleted {
        id: String,
    },
    BulkDeleted {
        deleted_count: usize,
        backup_filename: Option<String>,
    },
    BulkUpdated {
        updated_count: usize,
    },
    Signature(SignatureReport),
    Groups {
        groups: Vec<ContactGroup>,
    },
    Group(ContactGroup),
    SmartFilters {
        filters: Vec<SmartFilter>,
    },
    SmartFilter(SmartFilter),
    FilterMatches {
        ids: Vec<Uuid>,
    },
    Duplicates {
        clusters: Vec<DuplicateCluster>,
    },
    MergeExact(MergeExactReport),
    HygieneIssues {
        issues: Vec<HygieneIssue>,
    },
    HygieneApplied {
        changed: bool,
        deleted_to_trash: bool,
    },
    Accounts {
        accounts: Vec<AccountConfig>,
    },
    Account(AccountConfig),
    CredentialsSaved {
        account_id: String,
    },
    CredentialStatuses {
        account_ids: Vec<String>,
    },
    SyncPreview(Box<DryRunPlan>),
    SyncResult(Box<SyncCycleReport>),
    Backups {
        backups: Vec<BackupEntry>,
    },
    BackupSettings {
        retention_count: usize,
        auto_backup_before_sync: bool,
        backup_dir: String,
    },
    Backup(BackupEntry),
    BackupRestored {
        restored_count: usize,
    },
    Trash {
        items: Vec<TrashedContactView>,
    },
    Purged {
        removed_count: usize,
    },
    Imported(ImportReport),
    Exported(ExportReport),
    Activity {
        events: Vec<ActivityEvent>,
    },
    Ignored {
        total_pairs: usize,
    },
}
