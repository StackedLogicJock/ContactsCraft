//! 90-day Trash retention, tombstone management, restore, and purge logic.

use std::collections::BTreeMap;

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::model::{
    AccountConfig, CanonicalContact, ContactGroup, DeletedContactTombstone, TRASH_RETENTION_DAYS,
    contact_display_name,
};
use crate::planner::contact_matches_account_scope;

/// Recoverable Trash entry exposed to UI/CLI/MCP views.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TrashedContactView {
    pub contact_id: String,
    pub display_name: String,
    pub first_name: String,
    pub last_name: String,
    pub company: Option<String>,
    pub emails: Vec<String>,
    pub phones: Vec<String>,
    pub deleted_at: DateTime<Utc>,
    pub days_remaining: i64,
}

fn tombstone_age_days(deleted_at: DateTime<Utc>, now: DateTime<Utc>) -> i64 {
    let delta = now.signed_duration_since(deleted_at);
    delta.num_days().max(0)
}

/// Create a full tombstone snapshot for a deleted contact.
#[must_use]
pub fn create_tombstone(contact: &CanonicalContact, now: DateTime<Utc>) -> DeletedContactTombstone {
    let mut provider_ids: BTreeMap<String, String> = contact
        .source_accounts
        .iter()
        .filter(|(key, _)| !contact.links.get(*key).is_some_and(|l| l.read_only))
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect();
    for (key, link) in &contact.links {
        if !link.read_only && !link.remote_id.trim().is_empty() {
            provider_ids
                .entry(key.clone())
                .or_insert_with(|| link.remote_id.clone());
        }
    }

    DeletedContactTombstone {
        contact_id: contact.id.to_string(),
        display_name: Some(contact_display_name(contact)),
        first_name: Some(contact.first_name.clone()),
        last_name: Some(contact.last_name.clone()),
        company: contact.company.clone(),
        emails: contact.emails.iter().map(|e| e.email.clone()).collect(),
        phones: contact.phones.iter().map(|p| p.number.clone()).collect(),
        provider_ids,
        links: contact.links.clone(),
        deleted_provider_ids: BTreeMap::new(),
        deleted_at: now,
        snapshot: Some(contact.clone()),
    }
}

/// Remove tombstones older than 90 days only when no pending remote deletions remain.
pub fn prune_expired_trash(
    tombstones: &mut Vec<DeletedContactTombstone>,
    now: DateTime<Utc>,
) -> usize {
    let before = tombstones.len();
    tombstones.retain(|t| {
        let age = tombstone_age_days(t.deleted_at, now);
        !(age > TRASH_RETENTION_DAYS && t.provider_ids.is_empty())
    });
    before - tombstones.len()
}

/// List recoverable contacts within the 90-day retention window, newest first.
#[must_use]
pub fn list_trash(
    tombstones: &[DeletedContactTombstone],
    now: DateTime<Utc>,
) -> Vec<TrashedContactView> {
    let mut items: Vec<TrashedContactView> = tombstones
        .iter()
        .filter_map(|t| {
            let age = tombstone_age_days(t.deleted_at, now);
            if age > TRASH_RETENTION_DAYS {
                return None;
            }
            let display_name = t.display_name.clone().unwrap_or_else(|| {
                let joined = format!(
                    "{} {}",
                    t.first_name.as_deref().unwrap_or(""),
                    t.last_name.as_deref().unwrap_or("")
                )
                .trim()
                .to_owned();
                if joined.is_empty() {
                    "Unnamed Contact".to_owned()
                } else {
                    joined
                }
            });
            Some(TrashedContactView {
                contact_id: t.contact_id.clone(),
                display_name,
                first_name: t.first_name.clone().unwrap_or_default(),
                last_name: t.last_name.clone().unwrap_or_default(),
                company: t.company.clone(),
                emails: t.emails.clone(),
                phones: t.phones.clone(),
                deleted_at: t.deleted_at,
                days_remaining: (TRASH_RETENTION_DAYS - age).max(0),
            })
        })
        .collect();
    items.sort_by_key(|a| std::cmp::Reverse(a.deleted_at));
    items
}

/// Restore a contact from 90-day Trash, clearing deleted remote links and queueing re-creation.
pub fn restore_from_trash(
    tombstones: &mut Vec<DeletedContactTombstone>,
    contact_id: Uuid,
    active_push_accounts: &[AccountConfig],
    groups: &[ContactGroup],
    now: DateTime<Utc>,
) -> Option<CanonicalContact> {
    let target = contact_id.to_string();
    let idx = tombstones.iter().position(|t| t.contact_id == target)?;
    let tombstone = tombstones.remove(idx);

    let mut restored = tombstone.snapshot.unwrap_or_else(|| {
        let id = Uuid::parse_str(&tombstone.contact_id).unwrap_or_else(|_| Uuid::new_v4());
        CanonicalContact {
            id,
            first_name: tombstone.first_name.unwrap_or_else(|| "Unknown".to_owned()),
            last_name: tombstone.last_name.unwrap_or_default(),
            company: tombstone.company,
            emails: tombstone
                .emails
                .into_iter()
                .map(|email| crate::model::EmailEntry {
                    label: "Other".to_owned(),
                    email,
                })
                .collect(),
            phones: tombstone
                .phones
                .into_iter()
                .map(|number| crate::model::PhoneEntry {
                    label: "Mobile".to_owned(),
                    number,
                    country_code: None,
                })
                .collect(),
            ..CanonicalContact::default()
        }
    });

    for deleted_key in tombstone.deleted_provider_ids.keys() {
        restored.links.remove(deleted_key);
        restored.source_accounts.remove(deleted_key);
    }

    restored.updated_at = Some(now);
    for acc in active_push_accounts {
        if acc.enabled
            && acc.sync_direction.pushes()
            && contact_matches_account_scope(acc, &restored, groups)
        {
            let key = acc.id.trim().to_ascii_lowercase();
            if !restored.dirty_providers.contains(&key) {
                restored.dirty_providers.push(key.clone());
            }
            if !restored.create_in_providers.contains(&key) {
                restored.create_in_providers.push(key);
            }
        }
    }

    Some(restored)
}

/// Permanently remove one contact (or all contacts when `None`) from local Trash.
pub fn purge_trash(
    tombstones: &mut Vec<DeletedContactTombstone>,
    contact_id: Option<Uuid>,
) -> usize {
    match contact_id {
        None => {
            let count = tombstones.len();
            tombstones.clear();
            count
        }
        Some(id) => {
            let target = id.to_string();
            let before = tombstones.len();
            tombstones.retain(|t| t.contact_id != target);
            before - tombstones.len()
        }
    }
}
