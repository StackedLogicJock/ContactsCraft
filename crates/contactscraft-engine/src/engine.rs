//! Command-first application engine coordinating state, SQLite storage, backups,
//! automation path sandboxing, redacted audit logging, and sync dispatch.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use chrono::Utc;
use contactscraft_core::{
    AuditFieldChange, BackupProvider, BackupReason, BackupSettings, CanonicalContact, ContactGroup,
    ContactProfile, DeletedGroupTombstone, GroupOrigin, HygieneFixOutcome, MASS_DELETE_THRESHOLD,
    ProviderKind, TRASH_RETENTION_DAYS, apply_hygiene_fix, compute_contact_field_changes,
    contact_display_name, create_snapshot, create_tombstone, evaluate_smart_filter,
    find_duplicates, find_hygiene_issues, jaro_winkler_similarity, list_snapshots, list_trash,
    load_snapshot_contacts, merge_all_exact, merge_contacts, normalize_email, phone_match_keys,
    prune_expired_trash, purge_trash, redact_secrets, restore_from_trash,
};
use contactscraft_sync::{
    GoogleConnector, HubSyncEngine, ICloudConnector, M365Connector, ProviderClient,
    ProviderCredentials, SyncError, SyncRunParams, V1Provider, build_oauth_http_client,
    oauth_token_url, refresh_oauth_token,
};
use contactscraft_vcard::{
    VcardVersion, parse_csv, parse_signature, parse_vcards, serialize_contact_vcard,
    write_contacts_csv,
};
use uuid::Uuid;

use crate::commands::{
    ActivityEvent, Command, CommandOutput, EngineError, ExportFormat, ExportReport, HealthReport,
    ImportReport, MAX_ACCOUNTS_PER_PROVIDER, MergeExactReport,
};
use crate::credentials::{CredentialStore, InMemoryCredentialStore};
use crate::sandbox::AutomationRoots;
use crate::store::{HubStore, LoadedWorkspace};

/// Single command-first engine shared identically by GUI, CLI, and MCP server.
pub struct Engine {
    store: HubStore,
    workspace: LoadedWorkspace,
    last_data_version: i64,
    backup_settings: BackupSettings,
    automation_roots: Option<AutomationRoots>,
    credentials: Box<dyn CredentialStore>,
    connectors: HashMap<String, Arc<dyn ProviderClient>>,
    sync_engine: HubSyncEngine,
}

impl std::fmt::Debug for Engine {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Engine")
            .field("contacts", &self.workspace.hub.contacts.len())
            .field("groups", &self.workspace.hub.groups.len())
            .field("accounts", &self.workspace.hub.accounts.len())
            .finish_non_exhaustive()
    }
}

impl Default for Engine {
    fn default() -> Self {
        Self::new()
    }
}

impl Engine {
    /// Create a lightweight in-memory engine (never panics; falls back to an isolated temp db only
    /// if in-memory initialization ever failed).
    #[must_use]
    pub fn new() -> Self {
        let store = match HubStore::open_in_memory() {
            Ok(s) => s,
            Err(_) => {
                let fallback = std::env::temp_dir().join("contactscraft_fallback.db");
                match HubStore::open(&fallback) {
                    Ok(s) => s,
                    Err(_) => {
                        // In-memory sqlite only fails under OS OOM; unreachable in practice.
                        std::process::abort();
                    }
                }
            }
        };
        let backup_settings = BackupSettings {
            retention_count: 30,
            auto_backup_before_sync: true,
            backup_dir: std::env::temp_dir().join("contactscraft_backups"),
        };
        let last_data_version = store.data_version().unwrap_or(0);
        Self {
            store,
            workspace: LoadedWorkspace::default(),
            last_data_version,
            backup_settings,
            automation_roots: None,
            credentials: Box::new(InMemoryCredentialStore::default()),
            connectors: HashMap::new(),
            sync_engine: HubSyncEngine::new(),
        }
    }

    /// Open a persistent engine backed by SQLite at `db_path` and backups at `backup_dir`.
    pub fn open(
        db_path: &Path,
        backup_dir: PathBuf,
        automation_roots: Option<AutomationRoots>,
        credentials: Box<dyn CredentialStore>,
    ) -> Result<Self, EngineError> {
        let store = HubStore::open(db_path)?;
        let workspace = store.load_workspace()?;
        let last_data_version = store.data_version().unwrap_or(0);
        let mut engine = Self {
            store,
            workspace,
            last_data_version,
            backup_settings: BackupSettings {
                retention_count: 30,
                auto_backup_before_sync: true,
                backup_dir,
            },
            automation_roots,
            credentials,
            connectors: HashMap::new(),
            sync_engine: HubSyncEngine::new(),
        };
        engine.dedup_singleton_accounts()?;
        Ok(engine)
    }

    /// Consolidate any legacy duplicate singleton accounts (e.g., multiple `ProviderKind::MacOs`
    /// connections created before the duplicate-account guard) into a single source and migrate
    /// contact links cleanly.
    fn dedup_singleton_accounts(&mut self) -> Result<(), EngineError> {
        let mut changed = false;
        for kind in [ProviderKind::MacOs, ProviderKind::Local] {
            let matching: Vec<String> = self
                .workspace
                .hub
                .accounts
                .iter()
                .filter(|a| a.provider == kind)
                .map(|a| a.id.clone())
                .collect();
            if matching.len() <= 1 {
                continue;
            }
            let keeper_id = self
                .workspace
                .hub
                .accounts
                .iter()
                .find(|a| a.provider == kind && a.enabled)
                .map_or_else(|| matching[0].clone(), |a| a.id.clone());
            let dup_ids: HashSet<String> =
                matching.into_iter().filter(|id| id != &keeper_id).collect();

            self.workspace
                .hub
                .accounts
                .retain(|a| !dup_ids.contains(&a.id));
            for dup_id in &dup_ids {
                self.workspace.hub.sync_tokens.remove(dup_id);
                let _ = self.credentials.remove(dup_id);
            }
            for contact in &mut self.workspace.hub.contacts {
                for dup_id in &dup_ids {
                    if let Some(link) = contact.links.remove(dup_id) {
                        contact.links.entry(keeper_id.clone()).or_insert(link);
                    }
                    if let Some(remote_id) = contact.source_accounts.remove(dup_id) {
                        contact
                            .source_accounts
                            .entry(keeper_id.clone())
                            .or_insert(remote_id);
                    }
                    contact.create_in_providers.retain(|p| p != dup_id);
                }
            }
            for group in &mut self.workspace.hub.groups {
                for dup_id in &dup_ids {
                    if let Some(remote_id) = group.remote_ids.remove(dup_id) {
                        group
                            .remote_ids
                            .entry(keeper_id.clone())
                            .or_insert(remote_id);
                    }
                }
            }
            changed = true;
        }
        if changed {
            self.persist()?;
        }
        Ok(())
    }

    /// Reload workspace state from SQLite and update the tracked `PRAGMA data_version`.
    pub fn reload(&mut self) -> Result<(), EngineError> {
        self.workspace = self.store.load_workspace()?;
        self.last_data_version = self.store.data_version().unwrap_or(self.last_data_version);
        Ok(())
    }

    fn sync_if_db_changed(&mut self) -> Result<(), EngineError> {
        let ver = self.store.data_version()?;
        if ver != self.last_data_version {
            self.reload()?;
        }
        Ok(())
    }

    /// Attach `AutomationRoots` enforcing Rule 18 path sandboxing.
    #[must_use]
    pub fn with_automation_roots(roots: AutomationRoots) -> Self {
        let mut engine = Self::new();
        engine.automation_roots = Some(roots);
        engine
    }

    /// Return configured automation roots, if active.
    #[must_use]
    pub fn automation_roots(&self) -> Option<&AutomationRoots> {
        self.automation_roots.as_ref()
    }

    /// Register a provider connector for `account_id`.
    pub fn register_connector(&mut self, account_id: String, connector: Arc<dyn ProviderClient>) {
        self.connectors.insert(account_id, connector);
    }

    /// Access mutable credential store.
    pub fn credentials_mut(&mut self) -> &mut dyn CredentialStore {
        self.credentials.as_mut()
    }

    fn sync_group_memberships(&mut self) {
        let valid_group_ids: HashSet<Uuid> =
            self.workspace.hub.groups.iter().map(|g| g.id).collect();
        for c in &mut self.workspace.hub.contacts {
            c.groups.retain(|gid| valid_group_ids.contains(gid));
        }
        for g in &mut self.workspace.hub.groups {
            g.members = self
                .workspace
                .hub
                .contacts
                .iter()
                .filter(|c| c.groups.contains(&g.id))
                .map(|c| c.id)
                .collect();
        }
    }

    /// Persist current workspace state to SQLite, reloading from disk on write failure so
    /// in-memory state does not silently diverge from the database.
    fn persist(&mut self) -> Result<(), EngineError> {
        self.sync_group_memberships();
        if let Err(err) = self.store.save_workspace(&self.workspace) {
            let _ = self.reload();
            return Err(err);
        }
        self.last_data_version = self.store.data_version().unwrap_or(self.last_data_version);
        Ok(())
    }

    fn record_activity(
        &mut self,
        category: &str,
        action: &str,
        detail: &str,
        provider: &str,
        field_changes: Vec<AuditFieldChange>,
    ) {
        let evt = ActivityEvent {
            id: Uuid::new_v4().to_string(),
            timestamp: Utc::now(),
            category: category.to_owned(),
            action: action.to_owned(),
            detail: redact_secrets(detail),
            provider: provider.to_owned(),
            counts: BTreeMap::new(),
            field_changes,
        };
        let _ = self.store.append_activity(&evt);
        self.workspace.activity_log.insert(0, evt);
        if self.workspace.activity_log.len() > 500 {
            self.workspace.activity_log.truncate(500);
        }
    }

    fn resolve_read_path(&self, path: &Path) -> Result<PathBuf, EngineError> {
        if let Some(roots) = &self.automation_roots {
            roots.check_read_path(path)
        } else {
            Ok(path.to_path_buf())
        }
    }

    fn resolve_write_path(&self, path: &Path) -> Result<PathBuf, EngineError> {
        if let Some(roots) = &self.automation_roots {
            roots.check_write_path(path)
        } else {
            Ok(path.to_path_buf())
        }
    }

    /// Dispatch a synchronous registered command.
    pub fn dispatch(&mut self, command: Command) -> Result<CommandOutput, EngineError> {
        self.sync_if_db_changed()?;
        match command {
            Command::Health => Ok(CommandOutput::Health(HealthReport {
                app: "ContactsCraft".to_owned(),
                version: env!("CARGO_PKG_VERSION").to_owned(),
                timestamp: Utc::now(),
                mass_delete_threshold: MASS_DELETE_THRESHOLD,
                trash_retention_days: TRASH_RETENTION_DAYS,
                v1_providers: V1Provider::all().to_vec(),
                contact_count: self.workspace.hub.contacts.len(),
                group_count: self.workspace.hub.groups.len(),
                account_count: self.workspace.hub.accounts.len(),
                stage: "v2-rust-pure".to_owned(),
            })),
            Command::ListContacts {
                query,
                group_id,
                profile,
            } => Ok(self.list_contacts(query.as_deref(), group_id, profile)),
            Command::GetContact { id } => self.get_contact(id),
            Command::CreateContact { contact } => self.create_contact(*contact),
            Command::UpdateContact { contact } => self.update_contact(*contact),
            Command::DeleteContact { id } => self.delete_contact(id),
            Command::BulkDeleteContacts { contact_ids, force } => {
                self.bulk_delete_contacts(contact_ids, force)
            }
            Command::SetContactAvatar { contact_id, bytes } => {
                self.set_contact_avatar(contact_id, bytes)
            }
            Command::BulkUpdateContacts {
                contact_ids,
                company,
                title,
                profile,
                pinned,
                add_group_ids,
                remove_group_ids,
                clear_notes,
            } => self.bulk_update(BulkUpdateArgs {
                contact_ids,
                company,
                title,
                profile,
                pinned,
                add_group_ids,
                remove_group_ids,
                clear_notes,
            }),
            Command::ParseSignature { text } => {
                Ok(CommandOutput::Signature(parse_signature(&text).into()))
            }
            Command::ListGroups => Ok(CommandOutput::Groups {
                groups: self.workspace.hub.groups.clone(),
            }),
            Command::CreateGroup {
                name,
                provider,
                member_ids,
            } => self.create_group(name, provider, member_ids),
            Command::UpdateGroup {
                id,
                name,
                member_ids,
            } => self.update_group(id, name, member_ids),
            Command::DeleteGroup { id } => self.delete_group(id),
            Command::ListSmartFilters => Ok(CommandOutput::SmartFilters {
                filters: self.workspace.smart_filters.clone(),
            }),
            Command::SaveSmartFilter { filter } => self.save_smart_filter(filter),
            Command::DeleteSmartFilter { id } => self.delete_smart_filter(&id),
            Command::EvaluateSmartFilter { id } => self.evaluate_filter(&id),
            Command::ScanDuplicates => Ok(CommandOutput::Duplicates {
                clusters: find_duplicates(
                    &self.workspace.hub.contacts,
                    &self.workspace.ignored_pairs,
                ),
            }),
            Command::MergeContacts {
                contact_ids,
                primary_id,
                overrides,
            } => self.merge_cluster(&contact_ids, primary_id, overrides.as_ref()),
            Command::MergeAllExact => self.merge_exact(),
            Command::IgnoreDuplicatePair { a, b } => {
                self.workspace.ignored_pairs.ignore_pair(a, b);
                self.persist()?;
                Ok(CommandOutput::Ignored {
                    total_pairs: self.workspace.ignored_pairs.len(),
                })
            }
            Command::ScanHygiene => Ok(CommandOutput::HygieneIssues {
                issues: find_hygiene_issues(&self.workspace.hub.contacts),
            }),
            Command::ApplyHygieneFix {
                contact_id,
                issue_type,
            } => self.apply_hygiene(contact_id, issue_type),
            Command::ListAccounts => {
                let mut accounts = self.workspace.hub.accounts.clone();
                let creds = self.credentials.load_all().unwrap_or_default();
                for acc in &mut accounts {
                    if acc
                        .account_email
                        .as_deref()
                        .is_none_or(|s| s.trim().is_empty())
                        && let Some(c) = creds.get(&acc.id)
                    {
                        acc.account_email = credential_display_email(c);
                    }
                }
                Ok(CommandOutput::Accounts { accounts })
            }
            Command::AddAccount { account } => self.add_account(account),
            Command::UpdateAccount { account } => self.update_account(account),
            Command::RemoveAccount { id } => self.remove_account(&id),
            Command::SaveAccountCredentials {
                account_id,
                credentials,
            } => self.save_account_credentials(account_id, credentials),
            Command::ListCredentialStatuses => self.list_credential_statuses(),
            Command::SyncPreview => {
                let plan = contactscraft_core::compute_dry_run_plan(
                    &self.workspace.hub.contacts,
                    &self.workspace.hub.groups,
                    &self.workspace.hub.deleted_contacts,
                    &self.workspace.hub.deleted_groups,
                    &self.workspace.hub.accounts,
                );
                Ok(CommandOutput::SyncPreview(Box::new(plan)))
            }
            Command::SyncRun { .. } => Err(EngineError::Unsupported(
                "use dispatch_async() to execute SyncRun",
            )),
            Command::GetBackupSettings => Ok(CommandOutput::BackupSettings {
                retention_count: self.backup_settings.retention_count,
                auto_backup_before_sync: self.backup_settings.auto_backup_before_sync,
                backup_dir: self.backup_settings.backup_dir.display().to_string(),
            }),
            Command::UpdateBackupSettings {
                retention_count,
                auto_backup_before_sync,
            } => {
                self.backup_settings.retention_count = retention_count.clamp(1, 500);
                self.backup_settings.auto_backup_before_sync = auto_backup_before_sync;
                Ok(CommandOutput::BackupSettings {
                    retention_count: self.backup_settings.retention_count,
                    auto_backup_before_sync: self.backup_settings.auto_backup_before_sync,
                    backup_dir: self.backup_settings.backup_dir.display().to_string(),
                })
            }
            Command::ListBackups { provider } => Ok(CommandOutput::Backups {
                backups: list_snapshots(provider, &self.backup_settings)?,
            }),
            Command::CreateBackup { provider, reason } => {
                let entry = create_snapshot(
                    provider,
                    reason,
                    &self.workspace.hub.contacts,
                    &self.backup_settings,
                    Utc::now(),
                )?;
                self.record_activity(
                    "backup",
                    "backup_created",
                    &format!("Saved backup {}", entry.filename),
                    provider.as_dir_name(),
                    Vec::new(),
                );
                Ok(CommandOutput::Backup(entry))
            }
            Command::RestoreBackup {
                provider,
                filename,
                push_to_cloud,
            } => self.restore_backup(provider, &filename, push_to_cloud),
            Command::ListTrash => {
                prune_expired_trash(&mut self.workspace.hub.deleted_contacts, Utc::now());
                Ok(CommandOutput::Trash {
                    items: list_trash(&self.workspace.hub.deleted_contacts, Utc::now()),
                })
            }
            Command::RestoreTrash { contact_id } => self.restore_trash(contact_id),
            Command::PurgeTrash { contact_id } => {
                let removed = purge_trash(&mut self.workspace.hub.deleted_contacts, contact_id);
                self.persist()?;
                Ok(CommandOutput::Purged {
                    removed_count: removed,
                })
            }
            Command::ImportFile { path } => self.import_file(&path),
            Command::ExportFile { path, format } => self.export_file(&path, format),
            Command::ListActivity { limit } => {
                let max = limit.unwrap_or(100);
                let events = self
                    .workspace
                    .activity_log
                    .iter()
                    .take(max)
                    .cloned()
                    .collect();
                Ok(CommandOutput::Activity { events })
            }
        }
    }

    /// Dispatch a command including async `Command::SyncRun`.
    pub async fn dispatch_async(&mut self, command: Command) -> Result<CommandOutput, EngineError> {
        match command {
            Command::SyncRun {
                provider_filter,
                force,
            } => {
                self.run_sync_command(provider_filter.as_deref(), force)
                    .await
            }
            other => self.dispatch(other),
        }
    }

    async fn run_sync_command(
        &mut self,
        provider_filter: Option<&str>,
        force: bool,
    ) -> Result<CommandOutput, EngineError> {
        let lease_owner = Uuid::new_v4().to_string();
        if !self
            .store
            .try_acquire_sync_lease(&lease_owner, Utc::now(), 900)?
        {
            return Err(EngineError::Sync(SyncError::Busy));
        }

        let res = self.run_sync_inner(provider_filter, force).await;
        let _ = self.store.release_sync_lease(&lease_owner);
        res
    }

    fn build_sync_connectors_and_creds(
        &self,
        creds: &mut HashMap<String, ProviderCredentials>,
    ) -> HashMap<String, Arc<dyn ProviderClient>> {
        let enabled_cloud_providers: HashSet<String> = self
            .workspace
            .hub
            .accounts
            .iter()
            .filter(|a| {
                a.enabled
                    && matches!(
                        a.provider,
                        ProviderKind::Google | ProviderKind::ICloud | ProviderKind::M365
                    )
            })
            .map(|a| a.provider.as_key().to_owned())
            .collect();

        let mut effective_connectors = self.connectors.clone();
        for acc in &self.workspace.hub.accounts {
            if !acc.enabled {
                continue;
            }
            if !effective_connectors.contains_key(&acc.id) {
                let default_client: Option<Arc<dyn ProviderClient>> = match acc.provider {
                    ProviderKind::Google => Some(Arc::new(GoogleConnector::default())),
                    ProviderKind::ICloud => Some(Arc::new(ICloudConnector::default())),
                    ProviderKind::M365 => Some(Arc::new(M365Connector::default())),
                    ProviderKind::MacOs => {
                        Some(Arc::new(contactscraft_macos::MacOsContactsConnector::new(
                            enabled_cloud_providers.clone(),
                        )))
                    }
                    ProviderKind::Local => None,
                };
                if let Some(client) = default_client {
                    effective_connectors.insert(acc.id.clone(), client);
                }
            }
            if acc.provider == ProviderKind::MacOs && !creds.contains_key(&acc.id) {
                creds.insert(acc.id.clone(), ProviderCredentials::LocalOs);
            }
        }
        effective_connectors
    }

    async fn refresh_expired_oauth_creds(
        &mut self,
        provider_filter: Option<&str>,
        creds: &mut HashMap<String, ProviderCredentials>,
    ) -> BTreeMap<String, String> {
        let mut refresh_errors = BTreeMap::new();
        let accounts = self.workspace.hub.accounts.clone();
        let now = Utc::now();
        for acc in &accounts {
            if !acc.enabled
                || !provider_filter.is_none_or(|f| acc.id == f || acc.provider.as_key() == f)
            {
                continue;
            }
            let Some(current) = creds.get(&acc.id).cloned() else {
                continue;
            };
            if !current.is_token_expired(now, 300) {
                continue;
            }
            let tenant_id = match &current {
                ProviderCredentials::OAuth2 { tenant_id, .. } => tenant_id.as_deref(),
                _ => continue,
            };
            let (Ok(token_url), Ok(http)) = (
                oauth_token_url(acc.provider, tenant_id),
                build_oauth_http_client(),
            ) else {
                continue;
            };
            match refresh_oauth_token(&http, &token_url, &current, now).await {
                Ok(refreshed) => {
                    if let Err(err) = self.credentials.set(&acc.id, refreshed.clone()) {
                        refresh_errors.insert(
                            acc.id.clone(),
                            format!("failed saving refreshed token: {err}"),
                        );
                    } else {
                        creds.insert(acc.id.clone(), refreshed);
                    }
                }
                Err(err) => {
                    refresh_errors.insert(acc.id.clone(), err.to_string());
                }
            }
        }
        refresh_errors
    }

    fn merge_concurrent_local_edits(&mut self, latest: LoadedWorkspace) {
        let synced_contact_ids: HashSet<Uuid> =
            self.workspace.hub.contacts.iter().map(|c| c.id).collect();
        for latest_contact in latest.hub.contacts {
            if !synced_contact_ids.contains(&latest_contact.id) {
                self.workspace.hub.contacts.push(latest_contact);
            } else if let Some(slot) = self
                .workspace
                .hub
                .contacts
                .iter_mut()
                .find(|c| c.id == latest_contact.id)
                && latest_contact.updated_at > slot.updated_at
            {
                let mut merged = latest_contact;
                for (k, v) in &slot.links {
                    merged.links.insert(k.clone(), v.clone());
                }
                for (k, v) in &slot.source_accounts {
                    merged.source_accounts.insert(k.clone(), v.clone());
                }
                *slot = merged;
            }
        }
        let synced_group_ids: HashSet<Uuid> =
            self.workspace.hub.groups.iter().map(|g| g.id).collect();
        for g in latest.hub.groups {
            if !synced_group_ids.contains(&g.id) {
                self.workspace.hub.groups.push(g);
            }
        }
        let synced_filter_ids: HashSet<String> = self
            .workspace
            .smart_filters
            .iter()
            .map(|f| f.id.clone())
            .collect();
        for f in latest.smart_filters {
            if !synced_filter_ids.contains(&f.id) {
                self.workspace.smart_filters.push(f);
            }
        }
    }

    async fn run_sync_inner(
        &mut self,
        provider_filter: Option<&str>,
        force: bool,
    ) -> Result<CommandOutput, EngineError> {
        self.reload()?;
        let pre_sync_version = self.store.data_version()?;
        let pre_sync_was_empty = self.workspace.hub.contacts.is_empty();

        if self.backup_settings.auto_backup_before_sync
            && !pre_sync_was_empty
            && let Err(err) = create_snapshot(
                BackupProvider::Unified,
                BackupReason::PreSync,
                &self.workspace.hub.contacts,
                &self.backup_settings,
                Utc::now(),
            )
        {
            self.record_activity(
                "backup",
                "backup_failed",
                &format!("Pre-sync backup failed: {err}"),
                "hub",
                Vec::new(),
            );
        }

        let mut creds = self.credentials.load_all()?;
        let refresh_errors = self
            .refresh_expired_oauth_creds(provider_filter, &mut creds)
            .await;
        for failed_id in refresh_errors.keys() {
            creds.remove(failed_id);
        }
        let mut effective_connectors = self.build_sync_connectors_and_creds(&mut creds);
        for failed_id in refresh_errors.keys() {
            effective_connectors.remove(failed_id);
        }

        let report = self
            .sync_engine
            .sync_with_connectors(
                &mut self.workspace.hub,
                &effective_connectors,
                &creds,
                SyncRunParams {
                    provider_filter,
                    force,
                    now: Utc::now(),
                },
            )
            .await?;

        if self.store.data_version()? != pre_sync_version
            && let Ok(latest) = self.store.load_workspace()
        {
            self.merge_concurrent_local_edits(latest);
        }

        for acc in &mut self.workspace.hub.accounts {
            if let Some(err) = refresh_errors.get(&acc.id) {
                acc.last_error = Some(err.clone());
            } else if let Some(acc_report) = report.accounts.get(&acc.id) {
                acc.last_error = acc_report.error.as_deref().map(|err| {
                    if err == "missing credentials" {
                        "Not signed in — open Sync Sources and click Sign in".to_owned()
                    } else {
                        err.to_owned()
                    }
                });
            }
        }
        if self.backup_settings.auto_backup_before_sync
            && pre_sync_was_empty
            && !self.workspace.hub.contacts.is_empty()
            && let Err(err) = create_snapshot(
                BackupProvider::Unified,
                BackupReason::PreSync,
                &self.workspace.hub.contacts,
                &self.backup_settings,
                Utc::now(),
            )
        {
            self.record_activity(
                "backup",
                "backup_failed",
                &format!("Initial backup failed: {err}"),
                "hub",
                Vec::new(),
            );
        }
        let per_account_logs: Vec<(String, &'static str, String)> = self
            .workspace
            .hub
            .accounts
            .iter()
            .filter_map(|acc| {
                let acc_report = report.accounts.get(&acc.id)?;
                let (action, detail) = if let Some(err) = &acc_report.error {
                    ("sync_error", format!("{}: sync failed — {err}", acc.name))
                } else {
                    (
                        "account_synced",
                        format!(
                            "{}: {} pulled, {} pushed, {} conflicts",
                            acc.name, acc_report.pulled, acc_report.pushed, acc_report.conflicts
                        ),
                    )
                };
                Some((acc.provider.as_key().to_owned(), action, detail))
            })
            .collect();
        self.persist()?;
        for (provider_key, action, detail) in per_account_logs {
            self.record_activity("sync", action, &detail, &provider_key, Vec::new());
        }
        self.record_activity(
            "sync",
            "sync_completed",
            &format!(
                "Synced {} account(s): {} pulled, {} pushed, {} conflicts",
                report.active_accounts, report.pulled, report.pushed, report.conflicts
            ),
            provider_filter.unwrap_or("all"),
            Vec::new(),
        );
        Ok(CommandOutput::SyncResult(Box::new(report)))
    }

    fn list_contacts(
        &self,
        query: Option<&str>,
        group_id: Option<Uuid>,
        profile: Option<ContactProfile>,
    ) -> CommandOutput {
        let q = query
            .map(|s| s.trim().to_ascii_lowercase())
            .filter(|s| !s.is_empty());
        let contacts = self
            .workspace
            .hub
            .contacts
            .iter()
            .filter(|c| {
                if let Some(p) = profile
                    && c.profile != p
                {
                    return false;
                }
                if let Some(gid) = group_id
                    && !c.groups.contains(&gid)
                {
                    return false;
                }
                if let Some(needle) = q.as_deref() {
                    let hay = format!(
                        "{} {} {} {}",
                        c.first_name,
                        c.last_name,
                        c.company.as_deref().unwrap_or(""),
                        c.emails
                            .iter()
                            .map(|e| e.email.as_str())
                            .collect::<Vec<_>>()
                            .join(" ")
                    )
                    .to_ascii_lowercase();
                    return hay.contains(needle);
                }
                true
            })
            .cloned()
            .collect();
        CommandOutput::Contacts { contacts }
    }

    fn get_contact(&self, id: Uuid) -> Result<CommandOutput, EngineError> {
        let contact = self
            .workspace
            .hub
            .contacts
            .iter()
            .find(|c| c.id == id)
            .cloned()
            .ok_or_else(|| EngineError::NotFound(format!("contact {id}")))?;
        Ok(CommandOutput::Contact(Box::new(contact)))
    }

    fn create_contact(
        &mut self,
        mut contact: CanonicalContact,
    ) -> Result<CommandOutput, EngineError> {
        contact.updated_at = Some(Utc::now());
        for acc in &self.workspace.hub.accounts {
            if acc.enabled && acc.sync_direction.pushes() {
                let key = acc.id.trim().to_ascii_lowercase();
                if !contact.create_in_providers.contains(&key) {
                    contact.create_in_providers.push(key);
                }
            }
        }
        let display = contact_display_name(&contact);
        self.workspace.hub.contacts.insert(0, contact.clone());
        self.persist()?;
        self.record_activity(
            "details",
            "contact_created",
            &format!("Created {display}"),
            "local",
            Vec::new(),
        );
        Ok(CommandOutput::Contact(Box::new(contact)))
    }

    fn update_contact(
        &mut self,
        mut updated: CanonicalContact,
    ) -> Result<CommandOutput, EngineError> {
        let idx = self
            .workspace
            .hub
            .contacts
            .iter()
            .position(|c| c.id == updated.id)
            .ok_or_else(|| EngineError::NotFound(format!("contact {}", updated.id)))?;
        let before = self.workspace.hub.contacts[idx].clone();
        updated.updated_at = Some(Utc::now());
        updated.raw_vcard = None;
        let diffs = compute_contact_field_changes(&before, &updated);
        let display = contact_display_name(&updated);
        self.workspace.hub.contacts[idx] = updated.clone();
        self.persist()?;
        self.record_activity(
            "details",
            "contact_updated",
            &format!("Updated {display}"),
            "local",
            diffs,
        );
        Ok(CommandOutput::Contact(Box::new(updated)))
    }

    fn delete_contact(&mut self, id: Uuid) -> Result<CommandOutput, EngineError> {
        let idx = self
            .workspace
            .hub
            .contacts
            .iter()
            .position(|c| c.id == id)
            .ok_or_else(|| EngineError::NotFound(format!("contact {id}")))?;
        let removed = self.workspace.hub.contacts.remove(idx);
        let display = contact_display_name(&removed);
        self.workspace
            .hub
            .deleted_contacts
            .push(create_tombstone(&removed, Utc::now()));
        self.persist()?;
        self.record_activity(
            "details",
            "contact_deleted",
            &format!("Moved {display} to 90-day Trash"),
            "local",
            Vec::new(),
        );
        Ok(CommandOutput::Deleted { id: id.to_string() })
    }

    fn set_contact_avatar(
        &mut self,
        contact_id: Uuid,
        bytes: Option<Vec<u8>>,
    ) -> Result<CommandOutput, EngineError> {
        let idx = self
            .workspace
            .hub
            .contacts
            .iter()
            .position(|c| c.id == contact_id)
            .ok_or_else(|| EngineError::NotFound(format!("contact {contact_id}")))?;
        let action = {
            let contact = &mut self.workspace.hub.contacts[idx];
            let next = bytes.filter(|b| !b.is_empty());
            let act = if let Some(raw) = next {
                contact.avatar_hash = Some(contactscraft_core::compute_avatar_hash(&raw));
                contact.avatar_bytes = Some(raw);
                contact.avatar_source = Some("local".to_owned());
                contact.avatar_width = None;
                contact.avatar_height = None;
                "avatar_updated"
            } else {
                contact.avatar_bytes = None;
                contact.avatar_hash = None;
                contact.avatar_source = None;
                contact.avatar_width = None;
                contact.avatar_height = None;
                "avatar_removed"
            };
            contact.raw_vcard = None;
            contact.updated_at = Some(Utc::now());
            act
        };
        let updated = self.workspace.hub.contacts[idx].clone();
        let display = contact_display_name(&updated);
        self.persist()?;
        self.record_activity(
            "contact",
            action,
            &format!("Updated photo for {display}"),
            "local",
            Vec::new(),
        );
        Ok(CommandOutput::Contact(Box::new(updated)))
    }

    fn bulk_delete_contacts(
        &mut self,
        contact_ids: Vec<Uuid>,
        force: bool,
    ) -> Result<CommandOutput, EngineError> {
        let id_set: HashSet<Uuid> = contact_ids.into_iter().collect();
        let matching_count = self
            .workspace
            .hub
            .contacts
            .iter()
            .filter(|c| id_set.contains(&c.id))
            .count();
        if matching_count == 0 {
            return Ok(CommandOutput::BulkDeleted {
                deleted_count: 0,
                backup_filename: None,
            });
        }
        if matching_count > MASS_DELETE_THRESHOLD && !force {
            return Err(EngineError::Core(
                contactscraft_core::CoreError::MassDeletionBlocked {
                    planned: matching_count,
                    threshold: MASS_DELETE_THRESHOLD,
                },
            ));
        }
        let backup_filename = create_snapshot(
            BackupProvider::Unified,
            BackupReason::Manual,
            &self.workspace.hub.contacts,
            &self.backup_settings,
            Utc::now(),
        )
        .ok()
        .map(|entry| entry.filename);

        let now = Utc::now();
        let mut kept = Vec::with_capacity(self.workspace.hub.contacts.len() - matching_count);
        let mut deleted_count = 0usize;
        for contact in self.workspace.hub.contacts.drain(..) {
            if id_set.contains(&contact.id) {
                self.workspace
                    .hub
                    .deleted_contacts
                    .push(create_tombstone(&contact, now));
                deleted_count += 1;
            } else {
                kept.push(contact);
            }
        }
        self.workspace.hub.contacts = kept;
        self.persist()?;
        self.record_activity(
            "contact",
            "bulk_deleted",
            &format!("Moved {deleted_count} contact(s) to 90-day Trash"),
            "local",
            Vec::new(),
        );
        Ok(CommandOutput::BulkDeleted {
            deleted_count,
            backup_filename,
        })
    }

    fn bulk_update(&mut self, args: BulkUpdateArgs) -> Result<CommandOutput, EngineError> {
        let id_set: HashSet<Uuid> = args.contact_ids.into_iter().collect();
        if id_set.is_empty() {
            return Err(EngineError::Validation(
                "contact_ids is required".to_owned(),
            ));
        }
        if id_set.len() >= 2 && !self.workspace.hub.contacts.is_empty() {
            let _ = create_snapshot(
                BackupProvider::Unified,
                BackupReason::Manual,
                &self.workspace.hub.contacts,
                &self.backup_settings,
                Utc::now(),
            );
        }

        let now = Utc::now();
        let mut updated_count = 0usize;
        for contact in &mut self.workspace.hub.contacts {
            if !id_set.contains(&contact.id) {
                continue;
            }
            let mut changed = false;
            if let Some(ref company) = args.company {
                contact.company = (!company.trim().is_empty()).then(|| company.trim().to_owned());
                changed = true;
            }
            if let Some(ref title) = args.title {
                contact.title = (!title.trim().is_empty()).then(|| title.trim().to_owned());
                changed = true;
            }
            if let Some(prof) = args.profile {
                contact.profile = prof;
                changed = true;
            }
            if let Some(pin) = args.pinned {
                contact.pinned = pin;
                changed = true;
            }
            if args.clear_notes {
                contact.notes = None;
                changed = true;
            }
            for &gid in &args.add_group_ids {
                if !contact.groups.contains(&gid) {
                    contact.groups.push(gid);
                    changed = true;
                }
            }
            if !args.remove_group_ids.is_empty() {
                let before_len = contact.groups.len();
                contact
                    .groups
                    .retain(|gid| !args.remove_group_ids.contains(gid));
                if contact.groups.len() != before_len {
                    changed = true;
                }
            }
            if changed {
                contact.updated_at = Some(now);
                contact.raw_vcard = None;
                updated_count += 1;
            }
        }
        if updated_count > 0 {
            self.persist()?;
            self.record_activity(
                "details",
                "bulk_update",
                &format!("Bulk updated {updated_count} contact(s)"),
                "local",
                Vec::new(),
            );
        }
        Ok(CommandOutput::BulkUpdated { updated_count })
    }

    fn create_group(
        &mut self,
        name: String,
        provider: contactscraft_core::GroupProviderKind,
        member_ids: Vec<Uuid>,
    ) -> Result<CommandOutput, EngineError> {
        let trimmed = name.trim();
        if trimmed.is_empty() {
            return Err(EngineError::Validation("group name is required".to_owned()));
        }
        let group = ContactGroup {
            id: Uuid::new_v4(),
            name: trimmed.to_owned(),
            origin: GroupOrigin::Local,
            provider,
            remote_id: None,
            remote_ids: BTreeMap::new(),
            members: member_ids.clone(),
        };
        for c in &mut self.workspace.hub.contacts {
            if member_ids.contains(&c.id) && !c.groups.contains(&group.id) {
                c.groups.push(group.id);
            }
        }
        self.workspace.hub.groups.push(group.clone());
        self.persist()?;
        Ok(CommandOutput::Group(group))
    }

    fn update_group(
        &mut self,
        id: Uuid,
        name: Option<String>,
        member_ids: Option<Vec<Uuid>>,
    ) -> Result<CommandOutput, EngineError> {
        let idx = self
            .workspace
            .hub
            .groups
            .iter()
            .position(|g| g.id == id)
            .ok_or_else(|| EngineError::NotFound(format!("group {id}")))?;
        if let Some(n) = name.filter(|s| !s.trim().is_empty()) {
            self.workspace.hub.groups[idx].name = n.trim().to_owned();
        }
        if let Some(members) = member_ids {
            for c in &mut self.workspace.hub.contacts {
                let in_group = members.contains(&c.id);
                if in_group && !c.groups.contains(&id) {
                    c.groups.push(id);
                } else if !in_group {
                    c.groups.retain(|gid| *gid != id);
                }
            }
            self.workspace.hub.groups[idx].members = members;
        }
        let updated = self.workspace.hub.groups[idx].clone();
        self.persist()?;
        Ok(CommandOutput::Group(updated))
    }

    fn delete_group(&mut self, id: Uuid) -> Result<CommandOutput, EngineError> {
        let idx = self
            .workspace
            .hub
            .groups
            .iter()
            .position(|g| g.id == id)
            .ok_or_else(|| EngineError::NotFound(format!("group {id}")))?;
        let removed = self.workspace.hub.groups.remove(idx);
        for c in &mut self.workspace.hub.contacts {
            c.groups.retain(|gid| *gid != id);
        }
        self.workspace
            .hub
            .deleted_groups
            .push(DeletedGroupTombstone {
                group_id: removed.id.to_string(),
                name: removed.name,
                origin: removed.origin,
                provider: removed.provider,
                remote_ids: removed.remote_ids,
                deleted_provider_ids: BTreeMap::new(),
                deleted_at: Utc::now(),
            });
        self.persist()?;
        Ok(CommandOutput::Deleted { id: id.to_string() })
    }

    fn save_smart_filter(
        &mut self,
        filter: contactscraft_core::SmartFilter,
    ) -> Result<CommandOutput, EngineError> {
        if let Some(pos) = self
            .workspace
            .smart_filters
            .iter()
            .position(|f| f.id == filter.id)
        {
            self.workspace.smart_filters[pos] = filter.clone();
        } else {
            self.workspace.smart_filters.push(filter.clone());
        }
        self.persist()?;
        Ok(CommandOutput::SmartFilter(filter))
    }

    fn delete_smart_filter(&mut self, id: &str) -> Result<CommandOutput, EngineError> {
        let before = self.workspace.smart_filters.len();
        self.workspace.smart_filters.retain(|f| f.id != id);
        if self.workspace.smart_filters.len() == before {
            return Err(EngineError::NotFound(format!("smart filter {id}")));
        }
        self.persist()?;
        Ok(CommandOutput::Deleted { id: id.to_owned() })
    }

    fn evaluate_filter(&self, id: &str) -> Result<CommandOutput, EngineError> {
        let filter = self
            .workspace
            .smart_filters
            .iter()
            .find(|f| f.id == id)
            .ok_or_else(|| EngineError::NotFound(format!("smart filter {id}")))?;
        let ids = evaluate_smart_filter(
            &self.workspace.hub.contacts,
            filter,
            &self.workspace.hub.groups,
        );
        Ok(CommandOutput::FilterMatches { ids })
    }

    fn merge_cluster(
        &mut self,
        contact_ids: &[Uuid],
        primary_id: Option<Uuid>,
        overrides: Option<&contactscraft_core::MergeFieldOverrides>,
    ) -> Result<CommandOutput, EngineError> {
        let members: Vec<CanonicalContact> = self
            .workspace
            .hub
            .contacts
            .iter()
            .filter(|c| contact_ids.contains(&c.id))
            .cloned()
            .collect();
        if members.len() < 2 {
            return Err(EngineError::Validation(
                "at least 2 contacts are required to merge".to_owned(),
            ));
        }
        let _ = create_snapshot(
            BackupProvider::Unified,
            BackupReason::PreMerge,
            &self.workspace.hub.contacts,
            &self.backup_settings,
            Utc::now(),
        )?;
        let outcome = merge_contacts(&members, primary_id, overrides, Utc::now())?;
        let dropped: HashSet<Uuid> = outcome.dropped_ids.into_iter().collect();
        self.workspace
            .hub
            .contacts
            .retain(|c| !dropped.contains(&c.id));
        if let Some(slot) = self
            .workspace
            .hub
            .contacts
            .iter_mut()
            .find(|c| c.id == outcome.merged.id)
        {
            let mut merged = outcome.merged.clone();
            merged.raw_vcard = None;
            *slot = merged;
        }
        self.workspace
            .hub
            .deleted_contacts
            .extend(outcome.remote_deletion_tombstones);
        self.persist()?;
        self.record_activity(
            "merge",
            "contacts_merged",
            &format!(
                "Merged {} duplicate(s) into {}",
                dropped.len() + 1,
                contact_display_name(&outcome.merged)
            ),
            "hub",
            Vec::new(),
        );
        Ok(CommandOutput::Contact(Box::new(outcome.merged)))
    }

    fn merge_exact(&mut self) -> Result<CommandOutput, EngineError> {
        let backup = if !self.workspace.hub.contacts.is_empty() {
            Some(
                create_snapshot(
                    BackupProvider::Unified,
                    BackupReason::PreMerge,
                    &self.workspace.hub.contacts,
                    &self.backup_settings,
                    Utc::now(),
                )?
                .filename,
            )
        } else {
            None
        };
        let res = merge_all_exact(
            &self.workspace.hub.contacts,
            &self.workspace.ignored_pairs,
            Utc::now(),
        );
        if res.merged_clusters > 0 {
            self.workspace.hub.contacts = res.contacts;
            self.workspace
                .hub
                .deleted_contacts
                .extend(res.remote_deletion_tombstones);
            self.persist()?;
            self.record_activity(
                "merge",
                "merge_exact",
                &format!(
                    "Batch-merged {} exact cluster(s) ({} removed)",
                    res.merged_clusters, res.removed_contacts
                ),
                "hub",
                Vec::new(),
            );
        }
        Ok(CommandOutput::MergeExact(MergeExactReport {
            merged_clusters: res.merged_clusters,
            removed_contacts: res.removed_contacts,
            backup_filename: backup,
        }))
    }

    fn apply_hygiene(
        &mut self,
        contact_id: Uuid,
        issue_type: contactscraft_core::HygieneIssueType,
    ) -> Result<CommandOutput, EngineError> {
        let idx = self
            .workspace
            .hub
            .contacts
            .iter()
            .position(|c| c.id == contact_id)
            .ok_or_else(|| EngineError::NotFound(format!("contact {contact_id}")))?;
        let current = self.workspace.hub.contacts[idx].clone();
        match apply_hygiene_fix(&current, issue_type) {
            HygieneFixOutcome::Unchanged => Ok(CommandOutput::HygieneApplied {
                changed: false,
                deleted_to_trash: false,
            }),
            HygieneFixOutcome::Updated(mut updated) => {
                updated.updated_at = Some(Utc::now());
                updated.raw_vcard = None;
                self.workspace.hub.contacts[idx] = *updated;
                self.persist()?;
                Ok(CommandOutput::HygieneApplied {
                    changed: true,
                    deleted_to_trash: false,
                })
            }
            HygieneFixOutcome::DeleteToTrash => {
                let removed = self.workspace.hub.contacts.remove(idx);
                self.workspace
                    .hub
                    .deleted_contacts
                    .push(create_tombstone(&removed, Utc::now()));
                self.persist()?;
                Ok(CommandOutput::HygieneApplied {
                    changed: true,
                    deleted_to_trash: true,
                })
            }
        }
    }

    fn add_account(
        &mut self,
        account: contactscraft_core::AccountConfig,
    ) -> Result<CommandOutput, EngineError> {
        if self
            .workspace
            .hub
            .accounts
            .iter()
            .any(|a| a.id == account.id)
        {
            return Err(EngineError::Validation(format!(
                "account {} already exists",
                account.id
            )));
        }
        if matches!(account.provider, ProviderKind::MacOs | ProviderKind::Local)
            && self
                .workspace
                .hub
                .accounts
                .iter()
                .any(|a| a.provider == account.provider)
        {
            return Err(EngineError::Validation(format!(
                "{} is already connected. Edit or remove the existing source instead.",
                provider_display_label(account.provider)
            )));
        }
        let normalized_name = account.name.trim().to_ascii_lowercase();
        if !normalized_name.is_empty()
            && self.workspace.hub.accounts.iter().any(|a| {
                a.provider == account.provider
                    && a.name.trim().to_ascii_lowercase() == normalized_name
            })
        {
            return Err(EngineError::Validation(format!(
                "A {} source named \"{}\" already exists.",
                provider_display_label(account.provider),
                account.name.trim()
            )));
        }
        if matches!(
            account.provider,
            ProviderKind::Google | ProviderKind::ICloud | ProviderKind::M365
        ) {
            let count = self
                .workspace
                .hub
                .accounts
                .iter()
                .filter(|a| a.provider == account.provider)
                .count();
            if count >= MAX_ACCOUNTS_PER_PROVIDER {
                return Err(EngineError::Validation(format!(
                    "maximum of {MAX_ACCOUNTS_PER_PROVIDER} {} accounts reached",
                    account.provider.as_key()
                )));
            }
        }
        self.workspace.hub.accounts.push(account.clone());
        self.persist()?;
        Ok(CommandOutput::Account(account))
    }

    fn update_account(
        &mut self,
        account: contactscraft_core::AccountConfig,
    ) -> Result<CommandOutput, EngineError> {
        let idx = self
            .workspace
            .hub
            .accounts
            .iter()
            .position(|a| a.id == account.id)
            .ok_or_else(|| EngineError::NotFound(format!("account {}", account.id)))?;
        let normalized_name = account.name.trim().to_ascii_lowercase();
        if !normalized_name.is_empty()
            && self.workspace.hub.accounts.iter().any(|a| {
                a.id != account.id
                    && a.provider == account.provider
                    && a.name.trim().to_ascii_lowercase() == normalized_name
            })
        {
            return Err(EngineError::Validation(format!(
                "A {} source named \"{}\" already exists.",
                provider_display_label(account.provider),
                account.name.trim()
            )));
        }
        self.workspace.hub.accounts[idx] = account.clone();
        self.persist()?;
        Ok(CommandOutput::Account(account))
    }

    fn remove_account(&mut self, id: &str) -> Result<CommandOutput, EngineError> {
        let before = self.workspace.hub.accounts.len();
        self.workspace.hub.accounts.retain(|a| a.id != id);
        if self.workspace.hub.accounts.len() == before {
            return Err(EngineError::NotFound(format!("account {id}")));
        }
        let _ = self.credentials.remove(id);
        self.workspace.hub.sync_tokens.remove(id);
        self.persist()?;
        Ok(CommandOutput::Deleted { id: id.to_owned() })
    }

    fn save_account_credentials(
        &mut self,
        account_id: String,
        credentials: ProviderCredentials,
    ) -> Result<CommandOutput, EngineError> {
        let Some(provider_kind) = self
            .workspace
            .hub
            .accounts
            .iter()
            .find(|a| a.id == account_id)
            .map(|a| a.provider)
        else {
            return Err(EngineError::NotFound(format!("account {account_id}")));
        };
        if let Some(identity) = credential_identity(&credentials) {
            let existing = self.credentials.load_all()?;
            let duplicate = self.workspace.hub.accounts.iter().any(|other| {
                other.id != account_id
                    && other.provider == provider_kind
                    && existing
                        .get(&other.id)
                        .and_then(credential_identity)
                        .is_some_and(|other_id| other_id == identity)
            });
            if duplicate {
                return Err(EngineError::Validation(format!(
                    "A {} connection for {identity} already exists.",
                    provider_display_label(provider_kind)
                )));
            }
        }
        let provider = provider_kind.as_key().to_owned();
        let display_email = credential_display_email(&credentials);
        self.credentials.set(&account_id, credentials)?;
        if let Some(email) = display_email
            && let Some(acc) = self
                .workspace
                .hub
                .accounts
                .iter_mut()
                .find(|a| a.id == account_id)
            && acc.account_email.as_deref() != Some(email.as_str())
        {
            acc.account_email = Some(email);
            let _ = self.persist();
        }
        self.record_activity(
            "auth",
            "credentials_saved",
            &format!("Saved credentials for account {account_id}"),
            &provider,
            Vec::new(),
        );
        Ok(CommandOutput::CredentialsSaved { account_id })
    }

    fn list_credential_statuses(&self) -> Result<CommandOutput, EngineError> {
        let mut account_ids: Vec<String> = self.credentials.load_all()?.into_keys().collect();
        account_ids.sort();
        Ok(CommandOutput::CredentialStatuses { account_ids })
    }

    fn restore_backup(
        &mut self,
        provider: BackupProvider,
        filename: &str,
        push_to_cloud: bool,
    ) -> Result<CommandOutput, EngineError> {
        let restored =
            load_snapshot_contacts(provider, filename, &self.backup_settings, Utc::now())?;
        if !self.workspace.hub.contacts.is_empty() {
            let _ = create_snapshot(
                BackupProvider::Unified,
                BackupReason::Manual,
                &self.workspace.hub.contacts,
                &self.backup_settings,
                Utc::now(),
            )?;
        }
        let count = restored.len();
        self.workspace.hub.contacts = restored;
        if push_to_cloud {
            let push_keys: Vec<String> = self
                .workspace
                .hub
                .accounts
                .iter()
                .filter(|a| a.enabled && a.sync_direction.pushes())
                .map(|a| a.id.trim().to_ascii_lowercase())
                .collect();
            for c in &mut self.workspace.hub.contacts {
                c.create_in_providers = push_keys.clone();
            }
        }
        self.persist()?;
        self.record_activity(
            "backup",
            "backup_restored",
            &format!("Restored {count} contact(s) from {filename}"),
            provider.as_dir_name(),
            Vec::new(),
        );
        Ok(CommandOutput::BackupRestored {
            restored_count: count,
        })
    }

    fn restore_trash(&mut self, contact_id: Uuid) -> Result<CommandOutput, EngineError> {
        let restored = restore_from_trash(
            &mut self.workspace.hub.deleted_contacts,
            contact_id,
            &self.workspace.hub.accounts,
            &self.workspace.hub.groups,
            Utc::now(),
        )
        .ok_or_else(|| EngineError::NotFound(format!("trash entry {contact_id}")))?;
        self.workspace.hub.contacts.insert(0, restored.clone());
        self.persist()?;
        self.record_activity(
            "restore",
            "trash_restored",
            &format!(
                "Restored {} from 90-day Trash",
                contact_display_name(&restored)
            ),
            "local",
            Vec::new(),
        );
        Ok(CommandOutput::Contact(Box::new(restored)))
    }

    fn import_file(&mut self, path: &Path) -> Result<CommandOutput, EngineError> {
        let safe_path = self.resolve_read_path(path)?;
        let ext = safe_path
            .extension()
            .and_then(|e| e.to_str())
            .map(str::to_ascii_lowercase)
            .unwrap_or_default();
        let text = fs::read_to_string(&safe_path)
            .map_err(|e| EngineError::Storage(format!("failed reading import file: {e}")))?;

        let parsed = match ext.as_str() {
            "vcf" => parse_vcards(&text)?,
            "csv" => parse_csv(&text)?,
            _ => {
                return Err(EngineError::Validation(format!(
                    "unsupported file type '.{ext}'; expected .vcf or .csv"
                )));
            }
        };

        let backup = create_snapshot(
            BackupProvider::Unified,
            BackupReason::PreImport,
            &self.workspace.hub.contacts,
            &self.backup_settings,
            Utc::now(),
        )?;

        let now = Utc::now();
        let mut existing_emails: HashSet<String> = HashSet::new();
        let mut existing_phones: HashSet<String> = HashSet::new();
        let mut existing_names: Vec<String> = Vec::new();
        for c in &self.workspace.hub.contacts {
            for e in &c.emails {
                existing_emails.insert(normalize_email(&e.email));
            }
            for p in &c.phones {
                existing_phones.extend(phone_match_keys(&p.number, p.country_code.as_deref()));
            }
            let n = format!("{} {}", c.first_name.trim(), c.last_name.trim())
                .trim()
                .to_ascii_lowercase();
            if !n.is_empty() && n != "unknown" {
                existing_names.push(n);
            }
        }

        let push_keys: Vec<String> = self
            .workspace
            .hub
            .accounts
            .iter()
            .filter(|a| a.enabled && a.sync_direction.pushes())
            .map(|a| a.id.trim().to_ascii_lowercase())
            .collect();
        let mut imported = 0usize;
        let mut skipped = 0usize;
        for raw in parsed {
            let mut cand = CanonicalContact::from_parsed(raw, now);
            let email_dup = cand
                .emails
                .iter()
                .any(|e| existing_emails.contains(&normalize_email(&e.email)));
            let phone_dup = cand.phones.iter().any(|p| {
                phone_match_keys(&p.number, p.country_code.as_deref())
                    .iter()
                    .any(|k| existing_phones.contains(k))
            });
            let cname = format!("{} {}", cand.first_name.trim(), cand.last_name.trim())
                .trim()
                .to_ascii_lowercase();
            let name_dup = !cname.is_empty()
                && cname != "unknown"
                && existing_names
                    .iter()
                    .any(|ex| jaro_winkler_similarity(&cname, ex) > 0.90);
            if email_dup || phone_dup || name_dup {
                skipped += 1;
                continue;
            }
            for e in &cand.emails {
                existing_emails.insert(normalize_email(&e.email));
            }
            for p in &cand.phones {
                existing_phones.extend(phone_match_keys(&p.number, p.country_code.as_deref()));
            }
            if !cname.is_empty() && cname != "unknown" {
                existing_names.push(cname);
            }
            cand.create_in_providers = push_keys.clone();
            self.workspace.hub.contacts.push(cand);
            imported += 1;
        }
        if imported > 0 {
            self.persist()?;
        }
        self.record_activity(
            "backup",
            "contacts_imported",
            &format!("Imported {imported} contact(s), skipped {skipped} duplicate(s)"),
            "import",
            Vec::new(),
        );
        Ok(CommandOutput::Imported(ImportReport {
            imported,
            skipped,
            backup_filename: backup.filename,
        }))
    }

    fn export_file(
        &mut self,
        path: &Path,
        format: ExportFormat,
    ) -> Result<CommandOutput, EngineError> {
        let safe_path = self.resolve_write_path(path)?;
        let content = match format {
            ExportFormat::Vcf => self
                .workspace
                .hub
                .contacts
                .iter()
                .map(|c| serialize_contact_vcard(&c.to_parsed(), VcardVersion::V3_0))
                .collect::<String>(),
            ExportFormat::Csv => {
                let parsed: Vec<_> = self
                    .workspace
                    .hub
                    .contacts
                    .iter()
                    .map(CanonicalContact::to_parsed)
                    .collect();
                write_contacts_csv(&parsed)
            }
        };
        if let Some(parent) = safe_path.parent() {
            fs::create_dir_all(parent)
                .map_err(|e| EngineError::Storage(format!("failed creating export dir: {e}")))?;
        }
        craft_atomic::atomic_write(&safe_path, content.as_bytes())
            .map_err(|e| EngineError::Storage(format!("failed writing export file: {e}")))?;
        Ok(CommandOutput::Exported(ExportReport {
            path: safe_path,
            format,
            exported: self.workspace.hub.contacts.len(),
        }))
    }
}

struct BulkUpdateArgs {
    contact_ids: Vec<Uuid>,
    company: Option<String>,
    title: Option<String>,
    profile: Option<ContactProfile>,
    pinned: Option<bool>,
    add_group_ids: Vec<Uuid>,
    remove_group_ids: Vec<Uuid>,
    clear_notes: bool,
}

fn provider_display_label(provider: ProviderKind) -> &'static str {
    match provider {
        ProviderKind::Google => "Google Contacts",
        ProviderKind::ICloud => "Apple iCloud",
        ProviderKind::M365 => "Microsoft 365",
        ProviderKind::MacOs => "Local macOS Contacts",
        ProviderKind::Local => "Local",
    }
}

fn credential_display_email(creds: &ProviderCredentials) -> Option<String> {
    match creds {
        ProviderCredentials::AppPassword { apple_id, .. } => {
            let trimmed = apple_id.trim();
            (!trimmed.is_empty()).then(|| trimmed.to_owned())
        }
        ProviderCredentials::OAuth2 {
            email: Some(email), ..
        } => {
            let trimmed = email.trim();
            (!trimmed.is_empty()).then(|| trimmed.to_owned())
        }
        ProviderCredentials::OAuth2 { email: None, .. } | ProviderCredentials::LocalOs => None,
    }
}

fn credential_identity(creds: &ProviderCredentials) -> Option<String> {
    match creds {
        ProviderCredentials::AppPassword { apple_id, .. } => {
            let trimmed = apple_id.trim().to_ascii_lowercase();
            (!trimmed.is_empty()).then_some(trimmed)
        }
        ProviderCredentials::OAuth2 {
            email: Some(email), ..
        } => {
            let trimmed = email.trim().to_ascii_lowercase();
            (!trimmed.is_empty()).then_some(trimmed)
        }
        ProviderCredentials::OAuth2 { email: None, .. } | ProviderCredentials::LocalOs => None,
    }
}
