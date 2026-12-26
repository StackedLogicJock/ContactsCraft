//! Sync Dry-Run Preview planner, account scoping, and mass-deletion safety guard.

use std::collections::{BTreeSet, HashMap};

use serde::{Deserialize, Serialize};

use crate::model::{
    AccountConfig, CanonicalContact, ContactGroup, CoreError, DeletedContactTombstone,
    DeletedGroupTombstone, MASS_DELETE_THRESHOLD, contact_display_name,
};
use crate::normalize::compute_contact_hash;

/// Classification of a pending outbound sync operation.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PendingChangeReason {
    NewLocalContact,
    EditedLocally,
    PhotoUpdated,
    EditedLocallyAndPhotoUpdated,
    PendingDelete,
}

impl PendingChangeReason {
    /// User-facing label matching V1 Dry-Run Preview copy.
    #[must_use]
    pub const fn label(self) -> &'static str {
        match self {
            Self::NewLocalContact => "New local contact",
            Self::EditedLocally => "Edited locally",
            Self::PhotoUpdated => "Photo updated",
            Self::EditedLocallyAndPhotoUpdated => "Edited locally & photo updated",
            Self::PendingDelete => "Pending delete",
        }
    }
}

/// Single item displayed in the Sync Dry-Run Preview.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PendingChangeItem {
    pub contact_id: String,
    pub name: String,
    pub provider: String,
    pub reason: PendingChangeReason,
}

/// Read-only summary of pending outbound mutations across active push accounts.
#[derive(Debug, Clone, PartialEq, Eq, Default, Serialize, Deserialize)]
pub struct DryRunPlan {
    pub total: usize,
    pub unsynced_contacts: usize,
    pub pending_deleted_contacts: usize,
    pub pending_deleted_groups: usize,
    pub active_push_providers: Vec<String>,
    pub items: Vec<PendingChangeItem>,
}

/// Check if an account's profile (`All`/`Work`/`Personal`) and `scoped_groups` allow a contact.
#[must_use]
pub fn contact_matches_account_scope(
    account: &AccountConfig,
    contact: &CanonicalContact,
    groups: &[ContactGroup],
) -> bool {
    if !account.account_profile.allows_contact(contact.profile) {
        return false;
    }
    let scope_set: BTreeSet<String> = account
        .scoped_groups
        .iter()
        .map(|s| s.trim().to_ascii_lowercase())
        .filter(|s| !s.is_empty())
        .collect();
    if scope_set.is_empty() {
        return true;
    }

    let name_by_id: HashMap<String, String> = groups
        .iter()
        .map(|g| {
            (
                g.id.to_string().to_ascii_lowercase(),
                g.name.trim().to_ascii_lowercase(),
            )
        })
        .collect();

    for gid in &contact.groups {
        let key = gid.to_string().to_ascii_lowercase();
        if scope_set.contains(&key) {
            return true;
        }
        if let Some(name) = name_by_id.get(&key)
            && scope_set.contains(name)
        {
            return true;
        }
    }
    for tag in &contact.tags {
        if scope_set.contains(&tag.trim().to_ascii_lowercase()) {
            return true;
        }
    }
    false
}

fn is_unlinked_create_queued(
    contact: &CanonicalContact,
    provider_key: &str,
    link_key: &str,
) -> bool {
    let matches_key = |items: &[String]| {
        items.iter().any(|k| {
            let low = k.trim().to_ascii_lowercase();
            low == provider_key || low == link_key
        })
    };
    matches_key(&contact.create_in_providers) || matches_key(&contact.dirty_providers)
}

fn pending_reason_for_link(
    contact: &CanonicalContact,
    account: &AccountConfig,
    current_hash: &mut Option<String>,
) -> Option<PendingChangeReason> {
    let provider_key = account.provider.as_key();
    let link_key = account.id.trim().to_ascii_lowercase();
    let existing = contact
        .links
        .get(&link_key)
        .or_else(|| contact.links.get(provider_key));

    if let Some(link) = existing
        && link.read_only
    {
        return None;
    }

    match existing {
        None => is_unlinked_create_queued(contact, provider_key, &link_key)
            .then_some(PendingChangeReason::NewLocalContact),
        Some(link) if link.remote_id.trim().is_empty() => {
            is_unlinked_create_queued(contact, provider_key, &link_key)
                .then_some(PendingChangeReason::NewLocalContact)
        }
        Some(link) => {
            let link_pushed = link.last_pushed_at.or(contact.last_pushed_at);
            let updated_after = match (contact.updated_at, link_pushed) {
                (Some(upd), None) => {
                    let _ = upd;
                    true
                }
                (Some(upd), Some(pushed)) => upd > pushed,
                (None, _) => false,
            };
            let hash_val = current_hash.get_or_insert_with(|| compute_contact_hash(contact));
            let hash_mismatch = link.last_synced_hash.as_deref() != Some(hash_val.as_str());
            let avatar_dirty = contact.avatar_hash.as_deref().is_some_and(|av| {
                link.last_synced_avatar_hash.as_deref() != Some(av)
                    && link.last_pushed_photo_hash.as_deref() != Some(av)
            });

            if avatar_dirty && !hash_mismatch && !updated_after {
                Some(PendingChangeReason::PhotoUpdated)
            } else if avatar_dirty && (hash_mismatch || updated_after) {
                Some(PendingChangeReason::EditedLocallyAndPhotoUpdated)
            } else if updated_after || hash_mismatch {
                Some(PendingChangeReason::EditedLocally)
            } else {
                None
            }
        }
    }
}

/// Return `true` if the contact has pending outbound edits for any active push account.
#[must_use]
pub fn is_contact_unsynced(
    contact: &CanonicalContact,
    accounts: &[AccountConfig],
    groups: &[ContactGroup],
) -> bool {
    let mut current_hash = None;
    for acc in accounts {
        if !acc.enabled || !acc.sync_direction.pushes() {
            continue;
        }
        if !contact_matches_account_scope(acc, contact, groups) {
            continue;
        }
        if pending_reason_for_link(contact, acc, &mut current_hash).is_some() {
            return true;
        }
    }
    false
}

/// Compute a read-only Sync Dry-Run Preview across active push accounts.
#[must_use]
pub fn compute_dry_run_plan(
    contacts: &[CanonicalContact],
    groups: &[ContactGroup],
    deleted_contacts: &[DeletedContactTombstone],
    deleted_groups: &[DeletedGroupTombstone],
    accounts: &[AccountConfig],
) -> DryRunPlan {
    let push_accounts: Vec<&AccountConfig> = accounts
        .iter()
        .filter(|a| a.enabled && a.sync_direction.pushes())
        .collect();
    if push_accounts.is_empty() {
        return DryRunPlan::default();
    }

    let push_providers: BTreeSet<String> = push_accounts
        .iter()
        .map(|a| a.provider.as_key().to_owned())
        .collect();
    let mut push_account_keys = push_providers.clone();
    for acc in &push_accounts {
        let id = acc.id.trim().to_ascii_lowercase();
        if !id.is_empty() {
            push_account_keys.insert(id);
        }
    }

    let mut items = Vec::new();
    let mut unsynced_contacts = 0usize;
    for contact in contacts {
        let mut current_hash = None;
        let mut contact_has_pending = false;
        let display = contact_display_name(contact);
        for acc in &push_accounts {
            if !contact_matches_account_scope(acc, contact, groups) {
                continue;
            }
            if let Some(reason) = pending_reason_for_link(contact, acc, &mut current_hash) {
                contact_has_pending = true;
                items.push(PendingChangeItem {
                    contact_id: contact.id.to_string(),
                    name: display.clone(),
                    provider: acc.id.trim().to_ascii_lowercase(),
                    reason,
                });
            }
        }
        if contact_has_pending {
            unsynced_contacts += 1;
        }
    }

    let mut pending_deleted_contacts = 0usize;
    for t in deleted_contacts {
        let mut any = false;
        for prov in t.provider_ids.keys() {
            let pk = prov.trim().to_ascii_lowercase();
            let is_ro = t.links.get(&pk).is_some_and(|l| l.read_only);
            if push_account_keys.contains(&pk) && !is_ro {
                any = true;
                items.push(PendingChangeItem {
                    contact_id: t.contact_id.clone(),
                    name: t
                        .display_name
                        .clone()
                        .unwrap_or_else(|| t.contact_id.chars().take(8).collect()),
                    provider: pk,
                    reason: PendingChangeReason::PendingDelete,
                });
            }
        }
        if any {
            pending_deleted_contacts += 1;
        }
    }

    let mut pending_deleted_groups = 0usize;
    for dg in deleted_groups {
        let mut any = false;
        for prov in dg.remote_ids.keys() {
            let pk = prov.trim().to_ascii_lowercase();
            if push_account_keys.contains(&pk) || push_providers.contains(&pk) {
                any = true;
                items.push(PendingChangeItem {
                    contact_id: dg.group_id.clone(),
                    name: format!("Group: {}", dg.name),
                    provider: pk,
                    reason: PendingChangeReason::PendingDelete,
                });
            }
        }
        if any {
            pending_deleted_groups += 1;
        }
    }

    DryRunPlan {
        total: unsynced_contacts + pending_deleted_contacts + pending_deleted_groups,
        unsynced_contacts,
        pending_deleted_contacts,
        pending_deleted_groups,
        active_push_providers: push_providers.into_iter().collect(),
        items,
    }
}

/// Enforce the mass-deletion safety guard (`> 25` deletions blocked unless `force` is `true`).
pub const fn check_mass_deletion_guard(
    planned_deletions: usize,
    force: bool,
) -> Result<(), CoreError> {
    if planned_deletions > MASS_DELETE_THRESHOLD && !force {
        Err(CoreError::MassDeletionBlocked {
            planned: planned_deletions,
            threshold: MASS_DELETE_THRESHOLD,
        })
    } else {
        Ok(())
    }
}
