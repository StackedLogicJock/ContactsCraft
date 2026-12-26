//! Shared sync types, credentials, reports, and connector trait.

use std::collections::BTreeMap;
use std::future::Future;
use std::pin::Pin;

use chrono::{DateTime, Duration, Utc};
use contactscraft_core::{
    AddressEntry, CanonicalContact, CoreError, EmailEntry, PhoneEntry, ProviderKind,
};
use contactscraft_vcard::VcardError;
use serde::{Deserialize, Serialize};
use thiserror::Error;

/// Cloud providers targeted for V1 pure-Rust sync support.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum V1Provider {
    Google,
    #[serde(rename = "icloud", alias = "i_cloud")]
    ICloud,
    M365,
}

impl V1Provider {
    /// Return all cloud providers included in V1 scope.
    #[must_use]
    pub const fn all() -> [Self; 3] {
        [Self::Google, Self::ICloud, Self::M365]
    }

    /// Map to the canonical provider identifier.
    #[must_use]
    pub const fn as_provider_kind(self) -> ProviderKind {
        match self {
            Self::Google => ProviderKind::Google,
            Self::ICloud => ProviderKind::ICloud,
            Self::M365 => ProviderKind::M365,
        }
    }
}

/// Errors returned by sync planning, auth, or provider connectors.
#[derive(Debug, Error, PartialEq, Eq)]
pub enum SyncError {
    /// Planned deletions exceeded the safety threshold without `force`.
    #[error(
        "mass-deletion safety guard blocked sync: {planned} deletions exceed limit {threshold}"
    )]
    MassDeletionBlocked { planned: usize, threshold: usize },

    /// Core domain error.
    #[error(transparent)]
    Core(#[from] CoreError),

    /// vCard/CardDAV/CSV codec error.
    #[error(transparent)]
    Vcard(#[from] VcardError),

    /// HTTP / transport failure.
    #[error("http error: {0}")]
    Http(String),

    /// Authentication or token refresh error.
    #[error("auth error: {0}")]
    Auth(String),

    /// Remote ETag / version conflict.
    #[error("{provider} conflict for {remote_id}: {detail}")]
    Conflict {
        provider: String,
        remote_id: String,
        detail: String,
    },

    /// Single-flight sync lock is already held.
    #[error("sync already in progress")]
    Busy,

    /// Image or local I/O error.
    #[error("io error: {0}")]
    Io(String),

    /// Operation is not yet supported.
    #[error("not yet implemented: {0}")]
    Unsupported(&'static str),
}

/// Credentials stored per sync account.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "auth_type", rename_all = "snake_case")]
pub enum ProviderCredentials {
    OAuth2 {
        client_id: String,
        #[serde(default)]
        client_secret: Option<String>,
        #[serde(default)]
        tenant_id: Option<String>,
        access_token: String,
        #[serde(default)]
        refresh_token: Option<String>,
        #[serde(default)]
        expires_at: Option<DateTime<Utc>>,
        #[serde(default)]
        email: Option<String>,
    },
    AppPassword {
        apple_id: String,
        app_password: String,
    },
    /// Local OS-managed address book permissions (no stored secret token).
    LocalOs,
}

impl ProviderCredentials {
    /// Check whether an OAuth2 access token is expired within `leeway_secs`.
    #[must_use]
    pub fn is_token_expired(&self, now: DateTime<Utc>, leeway_secs: i64) -> bool {
        match self {
            Self::OAuth2 {
                access_token,
                refresh_token,
                expires_at,
                ..
            } => {
                if access_token.trim().is_empty() {
                    return true;
                }
                match expires_at {
                    Some(exp) => *exp <= now + Duration::seconds(leeway_secs),
                    None => refresh_token
                        .as_deref()
                        .is_some_and(|rt| !rt.trim().is_empty()),
                }
            }
            Self::AppPassword { .. } | Self::LocalOs => false,
        }
    }

    /// Return the bearer access token if this is an OAuth2 credential.
    #[must_use]
    pub fn access_token(&self) -> Option<&str> {
        match self {
            Self::OAuth2 { access_token, .. } => Some(access_token.as_str()),
            Self::AppPassword { .. } | Self::LocalOs => None,
        }
    }
}

/// Contact record pulled from a remote provider.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct RemoteContactRecord {
    pub provider: Option<ProviderKind>,
    pub remote_id: String,
    pub etag: Option<String>,
    pub deleted: bool,
    pub first_name: String,
    pub last_name: String,
    pub nick_name: Option<String>,
    pub company: Option<String>,
    pub title: Option<String>,
    pub emails: Vec<EmailEntry>,
    pub phones: Vec<PhoneEntry>,
    pub addresses: Vec<AddressEntry>,
    pub birthday: Option<String>,
    pub notes: Option<String>,
    pub group_refs: Vec<String>,
    pub raw_vcard: Option<String>,
    pub avatar_bytes: Option<Vec<u8>>,
    pub avatar_hash: Option<String>,
    pub updated_at: Option<DateTime<Utc>>,
    pub metadata: BTreeMap<String, String>,
}

/// Group / label / category pulled from a remote provider.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RemoteGroupRecord {
    pub remote_id: String,
    pub name: String,
    pub member_remote_ids: Vec<String>,
}

/// Result of pulling deltas from a provider.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct PullResult {
    pub records: Vec<RemoteContactRecord>,
    pub deleted_remote_ids: Vec<String>,
    pub next_sync_token: Option<String>,
    pub groups: Vec<RemoteGroupRecord>,
}

/// Result of pushing one canonical contact to a provider.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PushResult {
    pub remote_id: String,
    pub etag: Option<String>,
    pub raw_vcard: Option<String>,
    pub conflict: bool,
    pub synced_avatar_hash: Option<String>,
    pub skipped: bool,
    pub skip_reason: Option<String>,
    pub metadata: BTreeMap<String, String>,
}

/// Per-account sync metrics returned by `HubSyncEngine`.
#[derive(Debug, Clone, PartialEq, Eq, Default, Serialize, Deserialize)]
pub struct AccountSyncReport {
    pub account_id: String,
    pub pulled: usize,
    pub pushed: usize,
    pub conflicts: usize,
    pub deleted: usize,
    pub skipped: usize,
    pub error: Option<String>,
}

/// Summary report returned after a full sync cycle.
#[derive(Debug, Clone, PartialEq, Eq, Default, Serialize, Deserialize)]
pub struct SyncCycleReport {
    pub timestamp: DateTime<Utc>,
    pub active_accounts: usize,
    pub pulled: usize,
    pub pushed: usize,
    pub conflicts: usize,
    pub deleted: usize,
    pub accounts: BTreeMap<String, AccountSyncReport>,
}

/// Minimal health trait implemented by sync connectors.
pub trait SyncConnector {
    /// Provider identifier handled by this connector.
    fn provider(&self) -> ProviderKind;

    /// Check connector connectivity without mutating remote contacts.
    fn check_health(&self) -> Result<(), SyncError>;
}

/// Boxed async future alias to avoid requiring the `async-trait` proc macro crate.
pub type BoxFuture<'a, T> = Pin<Box<dyn Future<Output = T> + Send + 'a>>;

/// Async connector interface consumed by `HubSyncEngine`.
pub trait ProviderClient: Send + Sync {
    /// Provider kind handled by this client.
    fn provider(&self) -> ProviderKind;

    /// Pull active records, deletions, and groups from the remote provider.
    fn pull<'a>(
        &'a self,
        creds: &'a ProviderCredentials,
        sync_token: Option<&'a str>,
    ) -> BoxFuture<'a, Result<PullResult, SyncError>>;

    /// Push a single canonical contact (create or update).
    fn push<'a>(
        &'a self,
        creds: &'a ProviderCredentials,
        contact: &'a CanonicalContact,
        existing_link: Option<&'a contactscraft_core::ProviderLink>,
        existing_remote: &'a [RemoteContactRecord],
        group_names: &'a [String],
    ) -> BoxFuture<'a, Result<PushResult, SyncError>>;

    /// Delete a contact record on the remote provider.
    fn delete_contact<'a>(
        &'a self,
        creds: &'a ProviderCredentials,
        remote_id: &'a str,
    ) -> BoxFuture<'a, Result<bool, SyncError>>;

    /// Delete a group / label on the remote provider.
    fn delete_group<'a>(
        &'a self,
        _creds: &'a ProviderCredentials,
        _remote_id: &'a str,
    ) -> BoxFuture<'a, Result<bool, SyncError>> {
        Box::pin(async { Ok(true) })
    }

    /// Create or update a group/label and synchronize its member remote IDs.
    /// Returns `Ok(Some(remote_id))` when the provider returns or confirms a remote ID.
    fn push_group<'a>(
        &'a self,
        _creds: &'a ProviderCredentials,
        _group_id: &'a str,
        _name: &'a str,
        _existing_remote_id: Option<&'a str>,
        _member_remote_ids: &'a [String],
    ) -> BoxFuture<'a, Result<Option<String>, SyncError>> {
        Box::pin(async { Ok(None) })
    }
}
