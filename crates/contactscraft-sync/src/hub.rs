//! 3-way baseline `HubSyncEngine` with single-flight lock, echo suppression,
//! pre-pull deletions, tombstone non-resurrection, mass-deletion safety guard,
//! conflict reporting, and multi-account scoping.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::sync::Arc;

use chrono::{DateTime, Utc};
use contactscraft_core::{
    AccountConfig, AccountProfile, CanonicalContact, ContactGroup, ContactProfile,
    DeletedContactTombstone, DeletedGroupTombstone, GroupOrigin, GroupProviderKind, ProviderKind,
    ProviderLink, check_mass_deletion_guard, compute_contact_content_hash, compute_contact_hash,
    contact_matches_account_scope, normalize_email, phone_match_keys, prune_expired_trash,
};
use serde::{Deserialize, Serialize};
use tokio::sync::Mutex;
use uuid::Uuid;

use crate::types::{
    AccountSyncReport, ProviderClient, ProviderCredentials, PullResult, PushResult,
    RemoteContactRecord, SyncCycleReport, SyncError,
};

/// Mutable canonical state synchronized by `HubSyncEngine`.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct HubState {
    pub contacts: Vec<CanonicalContact>,
    pub groups: Vec<ContactGroup>,
    pub accounts: Vec<AccountConfig>,
    pub deleted_contacts: Vec<DeletedContactTombstone>,
    pub deleted_groups: Vec<DeletedGroupTombstone>,
    pub sync_tokens: BTreeMap<String, String>,
}

/// Async 3-way baseline hub-and-spoke sync orchestrator with single-flight locking.
#[derive(Clone, Default)]
pub struct HubSyncEngine {
    single_flight: Arc<Mutex<()>>,
}

const fn provider_priority(provider: ProviderKind) -> u8 {
    match provider {
        ProviderKind::Local => 5,
        ProviderKind::ICloud => 4,
        ProviderKind::MacOs => 3,
        ProviderKind::Google => 2,
        ProviderKind::M365 => 1,
    }
}

fn remote_to_canonical(rec: &RemoteContactRecord, now: DateTime<Utc>) -> CanonicalContact {
    CanonicalContact {
        id: Uuid::new_v4(),
        first_name: rec.first_name.clone(),
        last_name: rec.last_name.clone(),
        nick_name: rec.nick_name.clone(),
        company: rec.company.clone(),
        title: rec.title.clone(),
        emails: rec.emails.clone(),
        phones: rec.phones.clone(),
        addresses: rec.addresses.clone(),
        tags: rec.group_refs.clone(),
        birthday: rec.birthday.clone(),
        notes: rec.notes.clone(),
        raw_vcard: rec.raw_vcard.clone(),
        updated_at: rec.updated_at.or(Some(now)),
        avatar_hash: rec.avatar_hash.clone(),
        avatar_bytes: rec.avatar_bytes.clone(),
        ..CanonicalContact::default()
    }
}

fn names_compatible(a: &CanonicalContact, b: &RemoteContactRecord) -> bool {
    let af = a.first_name.trim().to_ascii_lowercase();
    let al = a.last_name.trim().to_ascii_lowercase();
    let bf = b.first_name.trim().to_ascii_lowercase();
    let bl = b.last_name.trim().to_ascii_lowercase();
    if (af.is_empty() && al.is_empty()) || (bf.is_empty() && bl.is_empty()) {
        return true;
    }
    if af == bf && al == bl {
        return true;
    }
    if !al.is_empty() && !bl.is_empty() && al != bl {
        return false;
    }
    if !af.is_empty() && !bf.is_empty() && !(af == bf || af.starts_with(&bf) || bf.starts_with(&af))
    {
        return false;
    }
    true
}

fn extract_bare_uid(remote_ref: &str) -> String {
    let trimmed = remote_ref.trim();
    let stripped = trimmed
        .strip_prefix("urn:uuid:")
        .unwrap_or(trimmed)
        .trim_end_matches('/');
    let last = stripped.rsplit('/').next().unwrap_or(stripped);
    last.strip_suffix(".vcf")
        .or_else(|| last.strip_suffix(".VCF"))
        .unwrap_or(last)
        .trim()
        .to_ascii_lowercase()
}

fn find_matching_contact_idx(
    contacts: &[CanonicalContact],
    link_key: &str,
    rec: &RemoteContactRecord,
) -> Option<usize> {
    if let Some(idx) = contacts.iter().position(|c| {
        c.links
            .get(link_key)
            .is_some_and(|l| l.remote_id == rec.remote_id)
            || c.source_accounts
                .get(link_key)
                .is_some_and(|id| id == &rec.remote_id)
    }) {
        return Some(idx);
    }

    let rec_emails: Vec<String> = rec
        .emails
        .iter()
        .map(|e| normalize_email(&e.email))
        .filter(|s| !s.is_empty())
        .collect();
    if !rec_emails.is_empty()
        && let Some(idx) = contacts.iter().position(|c| {
            c.emails
                .iter()
                .any(|e| rec_emails.contains(&normalize_email(&e.email)))
        })
    {
        return Some(idx);
    }

    let rec_phones: Vec<String> = rec
        .phones
        .iter()
        .flat_map(|p| phone_match_keys(&p.number, p.country_code.as_deref()))
        .collect();
    if rec_phones.is_empty() {
        return None;
    }
    contacts.iter().position(|c| {
        names_compatible(c, rec)
            && c.phones.iter().any(|p| {
                phone_match_keys(&p.number, p.country_code.as_deref())
                    .iter()
                    .any(|k| rec_phones.contains(k))
            })
    })
}

fn is_remote_id_tombstoned(
    deleted: &[DeletedContactTombstone],
    link_key: &str,
    provider_key: &str,
    remote_id: &str,
) -> bool {
    if remote_id.trim().is_empty() {
        return false;
    }
    deleted.iter().any(|tomb| {
        tomb.provider_ids.get(link_key).map(String::as_str) == Some(remote_id)
            || tomb.provider_ids.get(provider_key).map(String::as_str) == Some(remote_id)
            || tomb.deleted_provider_ids.get(link_key).map(String::as_str) == Some(remote_id)
            || tomb
                .deleted_provider_ids
                .get(provider_key)
                .map(String::as_str)
                == Some(remote_id)
    })
}

fn is_baseline_unchanged(
    existing: &ProviderLink,
    matched: &CanonicalContact,
    rec: &RemoteContactRecord,
    remote_hash: &str,
    remote_content_hash: &str,
) -> bool {
    let etag_matches = existing
        .etag
        .as_deref()
        .zip(rec.etag.as_deref())
        .is_some_and(|(a, b)| !a.is_empty() && a == b)
        && existing.last_synced_hash.is_some();
    if etag_matches {
        return true;
    }
    if existing.last_synced_hash.as_deref() == Some(remote_hash) {
        return true;
    }
    let prev_remote = existing
        .metadata
        .get("last_synced_remote_hash")
        .map(String::as_str);
    let avatar_unchanged = rec.avatar_hash.as_deref().is_none_or(|av| {
        existing.last_synced_avatar_hash.as_deref() == Some(av)
            || matched.avatar_hash.as_deref() == Some(av)
    });
    if prev_remote == Some(remote_content_hash) && avatar_unchanged {
        return true;
    }
    prev_remote.is_none()
        && compute_contact_content_hash(matched) == remote_content_hash
        && avatar_unchanged
}

/// Apply remote fields to `target`. Returns `true` when remote won and was applied,
/// or `false` when local state won and should be pushed back in Phase 3.
fn merge_remote_record(
    target: &mut CanonicalContact,
    rec: &RemoteContactRecord,
    provider: ProviderKind,
    existing_link: Option<&ProviderLink>,
) -> bool {
    let link_pushed = existing_link
        .and_then(|l| l.last_pushed_at)
        .or(target.last_pushed_at);
    let unpushed_local = target
        .updated_at
        .is_some_and(|upd| link_pushed.is_none_or(|p| upd > p));
    let local_wins = match (target.updated_at, rec.updated_at) {
        (Some(l_ts), Some(r_ts)) if l_ts != r_ts => l_ts > r_ts,
        (Some(_), None) => unpushed_local,
        _ => provider_priority(ProviderKind::Local) > provider_priority(provider) && unpushed_local,
    };
    if local_wins {
        return false;
    }

    if !rec.first_name.trim().is_empty() {
        target.first_name = rec.first_name.clone();
    }
    if !rec.last_name.trim().is_empty() {
        target.last_name = rec.last_name.clone();
    }
    if rec.nick_name.is_some() {
        target.nick_name = rec.nick_name.clone();
    }
    if rec.company.is_some() {
        target.company = rec.company.clone();
    }
    if rec.title.is_some() {
        target.title = rec.title.clone();
    }
    if !rec.emails.is_empty() {
        target.emails = rec.emails.clone();
    }
    if !rec.phones.is_empty() {
        target.phones = rec.phones.clone();
    }
    if !rec.addresses.is_empty() {
        target.addresses = rec.addresses.clone();
    }
    if rec.birthday.is_some() {
        target.birthday = rec.birthday.clone();
    }
    if rec.notes.is_some() {
        target.notes = rec.notes.clone();
    }
    if let Some(ts) = rec.updated_at {
        target.updated_at = Some(ts);
    }
    if rec.avatar_bytes.is_some() {
        target.avatar_bytes = rec.avatar_bytes.clone();
        target.avatar_hash = rec.avatar_hash.clone();
    }
    true
}

const fn group_provider_for(provider: ProviderKind) -> GroupProviderKind {
    match provider {
        ProviderKind::Google => GroupProviderKind::Google,
        ProviderKind::ICloud => GroupProviderKind::ICloud,
        ProviderKind::M365 => GroupProviderKind::M365,
        ProviderKind::MacOs => GroupProviderKind::MacOs,
        ProviderKind::Local => GroupProviderKind::Local,
    }
}

fn group_matches_account(group: &ContactGroup, provider: ProviderKind) -> bool {
    group.provider == GroupProviderKind::All || group.provider == group_provider_for(provider)
}

fn reconcile_pulled_groups(state: &mut HubState, account: &AccountConfig, pull: &PullResult) {
    if pull.groups.is_empty() {
        return;
    }
    let link_key = account.id.trim().to_ascii_lowercase();
    let provider_key = account.provider.as_key();
    for rg in &pull.groups {
        let tombstoned = state.deleted_groups.iter().any(|dg| {
            dg.remote_ids.get(&link_key) == Some(&rg.remote_id)
                || dg.remote_ids.get(provider_key) == Some(&rg.remote_id)
                || dg.deleted_provider_ids.get(&link_key) == Some(&rg.remote_id)
                || dg.deleted_provider_ids.get(provider_key) == Some(&rg.remote_id)
        });
        if tombstoned {
            continue;
        }
        let name_low = rg.name.trim().to_ascii_lowercase();
        let group_idx = if let Some(idx) = state
            .groups
            .iter()
            .position(|g| g.remote_ids.get(&link_key) == Some(&rg.remote_id))
        {
            idx
        } else if let Some(idx) = state
            .groups
            .iter()
            .position(|g| g.name.trim().to_ascii_lowercase() == name_low)
        {
            idx
        } else {
            state.groups.push(ContactGroup {
                id: Uuid::new_v4(),
                name: rg.name.trim().to_owned(),
                origin: GroupOrigin::Sync,
                provider: group_provider_for(account.provider),
                remote_id: Some(rg.remote_id.clone()),
                remote_ids: BTreeMap::new(),
                members: Vec::new(),
            });
            state.groups.len() - 1
        };

        let group_id = state.groups[group_idx].id;
        state.groups[group_idx]
            .remote_ids
            .insert(link_key.clone(), rg.remote_id.clone());

        let member_bare_uids: HashSet<String> = rg
            .member_remote_ids
            .iter()
            .map(|m| extract_bare_uid(m))
            .filter(|s| !s.is_empty())
            .collect();
        for contact in &mut state.contacts {
            let link_rid = contact.links.get(&link_key).map(|l| l.remote_id.as_str());
            let in_member_list = link_rid.is_some_and(|rid| {
                rg.member_remote_ids.iter().any(|m| m == rid)
                    || member_bare_uids.contains(&extract_bare_uid(rid))
            });
            let in_tags = contact
                .tags
                .iter()
                .any(|t| t == &rg.remote_id || t.eq_ignore_ascii_case(&rg.name));
            if in_member_list || in_tags {
                if !contact.groups.contains(&group_id) {
                    contact.groups.push(group_id);
                }
                if !state.groups[group_idx].members.contains(&contact.id) {
                    state.groups[group_idx].members.push(contact.id);
                }
            }
        }
    }
}

async fn push_account_groups(
    state: &mut HubState,
    acc: &AccountConfig,
    client: &Arc<dyn ProviderClient>,
    creds: &ProviderCredentials,
) {
    let link_key = acc.id.trim().to_ascii_lowercase();
    for group in &mut state.groups {
        if !group_matches_account(group, acc.provider) {
            continue;
        }
        let member_remote_ids: Vec<String> = state
            .contacts
            .iter()
            .filter(|c| c.groups.contains(&group.id) || group.members.contains(&c.id))
            .filter_map(|c| c.links.get(&link_key).map(|l| l.remote_id.clone()))
            .collect();
        let existing_rid = group.remote_ids.get(&link_key).cloned();
        let gid_str = group.id.to_string();
        if let Ok(Some(remote_id)) = client
            .push_group(
                creds,
                &gid_str,
                &group.name,
                existing_rid.as_deref(),
                &member_remote_ids,
            )
            .await
        {
            group.remote_ids.insert(link_key.clone(), remote_id);
        }
    }
}

fn count_planned_outbound_deletions(state: &HubState, active_accounts: &[AccountConfig]) -> usize {
    let push_keys: HashSet<String> = active_accounts
        .iter()
        .filter(|a| a.sync_direction.pushes())
        .map(|a| a.id.trim().to_ascii_lowercase())
        .collect();
    if push_keys.is_empty() {
        return 0;
    }
    state
        .deleted_contacts
        .iter()
        .filter(|t| {
            t.provider_ids.keys().any(|k| {
                let low = k.trim().to_ascii_lowercase();
                push_keys.contains(&low)
                    && !t.links.get(&low).is_some_and(|l| l.read_only)
                    && !t.deleted_provider_ids.contains_key(&low)
            })
        })
        .count()
}

fn count_planned_deletions(
    state: &HubState,
    active_accounts: &[AccountConfig],
    pulls: &BTreeMap<String, PullResult>,
) -> usize {
    let mut count = count_planned_outbound_deletions(state, active_accounts);
    for contact in &state.contacts {
        if contact.pinned {
            continue;
        }
        let mut all_keys: HashSet<&str> = contact.links.keys().map(String::as_str).collect();
        all_keys.extend(contact.source_accounts.keys().map(String::as_str));
        let mut removed_keys: HashSet<&str> = HashSet::new();

        for (link_key, pull) in pulls {
            for rid in &pull.deleted_remote_ids {
                let matches = contact
                    .links
                    .get(link_key)
                    .is_some_and(|l| &l.remote_id == rid)
                    || contact
                        .source_accounts
                        .get(link_key)
                        .is_some_and(|id| id == rid);
                if matches {
                    removed_keys.insert(link_key.as_str());
                }
            }
        }
        if !removed_keys.is_empty() && removed_keys.len() >= all_keys.len() {
            count += 1;
        }
    }
    count
}

fn clear_provider_queue_flags(
    list: &mut Vec<String>,
    link_key: &str,
    provider_key: &str,
    clear_generic_provider_key: bool,
) {
    list.retain(|entry| {
        let low = entry.trim().to_ascii_lowercase();
        low != link_key && !(clear_generic_provider_key && low == provider_key)
    });
}

fn apply_pull_result(
    state: &mut HubState,
    account: &AccountConfig,
    pull: &PullResult,
    report: &mut AccountSyncReport,
    now: DateTime<Utc>,
) {
    let link_key = account.id.trim().to_ascii_lowercase();
    let provider = account.provider;
    let provider_key = provider.as_key();

    for rid in &pull.deleted_remote_ids {
        for tomb in &mut state.deleted_contacts {
            if tomb.provider_ids.get(&link_key).map(String::as_str) == Some(rid.as_str())
                || tomb.provider_ids.get(provider_key).map(String::as_str) == Some(rid.as_str())
            {
                tomb.deleted_provider_ids
                    .insert(link_key.clone(), rid.clone());
            }
        }
        let mut remaining = Vec::with_capacity(state.contacts.len());
        for mut c in state.contacts.drain(..) {
            let matches = c.links.get(&link_key).is_some_and(|l| &l.remote_id == rid)
                || c.source_accounts.get(&link_key).is_some_and(|id| id == rid);
            if !matches {
                remaining.push(c);
                continue;
            }
            c.links.remove(&link_key);
            c.source_accounts.remove(&link_key);
            if c.pinned || !c.links.is_empty() {
                remaining.push(c);
            } else {
                report.deleted += 1;
            }
        }
        state.contacts = remaining;
    }

    for rec in &pull.records {
        if rec.deleted
            || is_remote_id_tombstoned(
                &state.deleted_contacts,
                &link_key,
                provider_key,
                &rec.remote_id,
            )
        {
            continue;
        }
        let candidate = remote_to_canonical(rec, now);
        let remote_hash = compute_contact_hash(&candidate);
        let remote_content_hash = compute_contact_content_hash(&candidate);

        if let Some(idx) = find_matching_contact_idx(&state.contacts, &link_key, rec) {
            let matched = &mut state.contacts[idx];
            if let Some(existing_link) = matched.links.get(&link_key).cloned()
                && is_baseline_unchanged(
                    &existing_link,
                    matched,
                    rec,
                    &remote_hash,
                    &remote_content_hash,
                )
            {
                if matched.avatar_bytes.is_none() && rec.avatar_bytes.is_some() {
                    matched.avatar_bytes = rec.avatar_bytes.clone();
                    matched.avatar_hash = rec.avatar_hash.clone();
                }
                if let Some(link) = matched.links.get_mut(&link_key) {
                    if let Some(et) = &rec.etag {
                        link.etag = Some(et.clone());
                    }
                    if link.last_synced_avatar_hash.is_none() && rec.avatar_hash.is_some() {
                        link.last_synced_avatar_hash = rec.avatar_hash.clone();
                    }
                    link.metadata
                        .insert("last_synced_remote_hash".to_owned(), remote_content_hash);
                }
                continue;
            }

            let prev_link = matched.links.get(&link_key).cloned();
            let remote_applied = merge_remote_record(matched, rec, provider, prev_link.as_ref());
            if !remote_applied && matched.avatar_bytes.is_none() && rec.avatar_bytes.is_some() {
                matched.avatar_bytes = rec.avatar_bytes.clone();
                matched.avatar_hash = rec.avatar_hash.clone();
            }
            let mut metadata = prev_link
                .as_ref()
                .map(|l| l.metadata.clone())
                .unwrap_or_default();
            metadata.insert("last_synced_remote_hash".to_owned(), remote_content_hash);

            let baseline_hash = if remote_applied {
                compute_contact_hash(matched)
            } else {
                // Local edits won: keep the remote baseline hash so Phase 3 pushes local state.
                remote_hash.clone()
            };
            let prev_avatar = prev_link
                .as_ref()
                .and_then(|l| l.last_synced_avatar_hash.clone());
            let link = ProviderLink {
                provider,
                remote_id: rec.remote_id.clone(),
                etag: rec.etag.clone(),
                last_synced_hash: Some(baseline_hash),
                last_synced_avatar_hash: rec.avatar_hash.clone().or(prev_avatar),
                last_pushed_photo_hash: prev_link
                    .as_ref()
                    .and_then(|l| l.last_pushed_photo_hash.clone()),
                last_pushed_at: prev_link.as_ref().and_then(|l| l.last_pushed_at),
                raw_vcard: rec.raw_vcard.clone(),
                read_only: prev_link.as_ref().is_some_and(|l| l.read_only),
                read_only_reason: prev_link.as_ref().and_then(|l| l.read_only_reason.clone()),
                metadata,
            };
            matched.links.insert(link_key.clone(), link);
            matched
                .source_accounts
                .insert(link_key.clone(), rec.remote_id.clone());
            if remote_applied {
                report.pulled += 1;
            }
        } else {
            let mut created = candidate;
            created.profile = match account.account_profile {
                AccountProfile::Work => ContactProfile::Work,
                AccountProfile::Personal => ContactProfile::Personal,
                AccountProfile::All => ContactProfile::Shared,
            };
            let mut metadata = BTreeMap::new();
            metadata.insert("last_synced_remote_hash".to_owned(), remote_content_hash);
            created.links.insert(
                link_key.clone(),
                ProviderLink {
                    provider,
                    remote_id: rec.remote_id.clone(),
                    etag: rec.etag.clone(),
                    last_synced_hash: Some(remote_hash),
                    last_synced_avatar_hash: rec.avatar_hash.clone(),
                    last_pushed_photo_hash: None,
                    last_pushed_at: None,
                    raw_vcard: rec.raw_vcard.clone(),
                    read_only: false,
                    read_only_reason: None,
                    metadata,
                },
            );
            created
                .source_accounts
                .insert(link_key.clone(), rec.remote_id.clone());
            state.contacts.push(created);
            report.pulled += 1;
        }
    }

    if let Some(token) = &pull.next_sync_token {
        state.sync_tokens.insert(account.id.clone(), token.clone());
    }
    reconcile_pulled_groups(state, account, pull);
}

fn contact_group_names(contact: &CanonicalContact, groups: &[ContactGroup]) -> Vec<String> {
    let by_id: HashMap<Uuid, &str> = groups.iter().map(|g| (g.id, g.name.as_str())).collect();
    contact
        .groups
        .iter()
        .filter_map(|id| by_id.get(id).map(|n| (*n).to_owned()))
        .collect()
}

fn record_skipped_push(
    contact: &mut CanonicalContact,
    acc: &AccountConfig,
    link_key: &str,
    clear_generic: bool,
    res: PushResult,
) {
    let reason = res
        .skip_reason
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| "read_only".to_owned());
    if let Some(link) = contact.links.get_mut(link_key) {
        link.read_only = true;
        link.read_only_reason = Some(reason);
    } else if !res.remote_id.is_empty() {
        contact.links.insert(
            link_key.to_owned(),
            ProviderLink {
                provider: acc.provider,
                remote_id: res.remote_id,
                etag: res.etag,
                last_synced_hash: None,
                last_synced_avatar_hash: None,
                last_pushed_photo_hash: None,
                last_pushed_at: None,
                raw_vcard: res.raw_vcard,
                read_only: true,
                read_only_reason: Some(reason),
                metadata: res.metadata,
            },
        );
    }
    let pkey = acc.provider.as_key();
    clear_provider_queue_flags(&mut contact.dirty_providers, link_key, pkey, clear_generic);
    clear_provider_queue_flags(
        &mut contact.create_in_providers,
        link_key,
        pkey,
        clear_generic,
    );
}

fn record_push_success(
    contact: &mut CanonicalContact,
    acc: &AccountConfig,
    link_key: &str,
    clear_generic: bool,
    now: DateTime<Utc>,
    res: PushResult,
) {
    let new_hash = compute_contact_hash(contact);
    let content_hash = compute_contact_content_hash(contact);
    let prev = contact.links.get(link_key).cloned();
    let av_hash = res
        .synced_avatar_hash
        .clone()
        .or_else(|| {
            prev.as_ref()
                .and_then(|p| p.last_synced_avatar_hash.clone())
        })
        .or_else(|| contact.avatar_hash.clone());
    let mut metadata = prev
        .as_ref()
        .map(|p| p.metadata.clone())
        .unwrap_or_default();
    metadata.extend(res.metadata);
    metadata.insert("last_synced_remote_hash".to_owned(), content_hash);
    contact.links.insert(
        link_key.to_owned(),
        ProviderLink {
            provider: acc.provider,
            remote_id: res.remote_id.clone(),
            etag: res
                .etag
                .or_else(|| prev.as_ref().and_then(|p| p.etag.clone())),
            last_synced_hash: Some(new_hash),
            last_synced_avatar_hash: av_hash.clone(),
            last_pushed_photo_hash: contact.avatar_hash.clone().or(av_hash),
            last_pushed_at: Some(now),
            raw_vcard: res
                .raw_vcard
                .or_else(|| prev.as_ref().and_then(|p| p.raw_vcard.clone())),
            read_only: false,
            read_only_reason: None,
            metadata,
        },
    );
    contact
        .source_accounts
        .insert(link_key.to_owned(), res.remote_id);
    contact.last_pushed_at = Some(now);
    let pkey = acc.provider.as_key();
    clear_provider_queue_flags(&mut contact.dirty_providers, link_key, pkey, clear_generic);
    clear_provider_queue_flags(
        &mut contact.create_in_providers,
        link_key,
        pkey,
        clear_generic,
    );
}

fn should_push_contact(
    contact: &CanonicalContact,
    account: &AccountConfig,
    groups: &[ContactGroup],
) -> bool {
    if !contact_matches_account_scope(account, contact, groups) {
        return false;
    }
    let link_key = account.id.trim().to_ascii_lowercase();
    let provider_key = account.provider.as_key();
    if let Some(link) = contact.links.get(&link_key)
        && !link.remote_id.trim().is_empty()
    {
        if link.read_only {
            return false;
        }
        let hash = compute_contact_hash(contact);
        if link.last_synced_hash.as_deref() != Some(hash.as_str()) {
            return true;
        }
        return contact.avatar_hash.as_deref().is_some_and(|av| {
            link.last_synced_avatar_hash.as_deref() != Some(av)
                && link.last_pushed_photo_hash.as_deref() != Some(av)
        });
    }
    // Any in-scope unlinked contact should be pushed to active pushing accounts
    // (connectors match against existing remote contacts before creating).
    let _ = provider_key;
    true
}

fn provider_account_counts(accounts: &[AccountConfig]) -> HashMap<ProviderKind, usize> {
    let mut counts = HashMap::new();
    for acc in accounts {
        *counts.entry(acc.provider).or_insert(0) += 1;
    }
    counts
}

async fn execute_pre_pull_deletions(
    state: &mut HubState,
    active_accounts: &[AccountConfig],
    connectors: &HashMap<String, Arc<dyn ProviderClient>>,
    credentials: &HashMap<String, ProviderCredentials>,
    report: &mut SyncCycleReport,
) {
    let counts = provider_account_counts(&state.accounts);
    for acc in active_accounts {
        if !acc.sync_direction.pushes() {
            continue;
        }
        let (Some(client), Some(creds)) = (connectors.get(&acc.id), credentials.get(&acc.id))
        else {
            continue;
        };
        let link_key = acc.id.trim().to_ascii_lowercase();
        let pkey = acc.provider.as_key();
        let clear_generic = counts.get(&acc.provider).copied().unwrap_or(0) <= 1;

        for dg in &mut state.deleted_groups {
            if let Some(rid) = dg
                .remote_ids
                .get(&link_key)
                .or_else(|| dg.remote_ids.get(pkey))
                .cloned()
                && client.delete_group(creds, &rid).await.is_ok()
            {
                dg.remote_ids.remove(&link_key);
                if clear_generic {
                    dg.remote_ids.remove(pkey);
                }
                dg.deleted_provider_ids.insert(link_key.clone(), rid);
            }
        }

        let acc_report =
            report
                .accounts
                .entry(acc.id.clone())
                .or_insert_with(|| AccountSyncReport {
                    account_id: acc.id.clone(),
                    ..AccountSyncReport::default()
                });
        for tomb in &mut state.deleted_contacts {
            let Some(rid) = tomb
                .provider_ids
                .get(&link_key)
                .or_else(|| tomb.provider_ids.get(pkey))
                .cloned()
            else {
                continue;
            };
            match client.delete_contact(creds, &rid).await {
                Ok(true) => {
                    tomb.provider_ids.remove(&link_key);
                    if clear_generic {
                        tomb.provider_ids.remove(pkey);
                    }
                    tomb.deleted_provider_ids.insert(link_key.clone(), rid);
                    acc_report.deleted += 1;
                }
                Ok(false) => {
                    acc_report.skipped += 1;
                }
                Err(err) => {
                    acc_report.error = Some(err.to_string());
                }
            }
        }
    }
}

struct PushAccountCtx<'a> {
    acc: &'a AccountConfig,
    client: &'a Arc<dyn ProviderClient>,
    creds: &'a ProviderCredentials,
    remote_snapshot: &'a [RemoteContactRecord],
    clear_generic: bool,
    now: DateTime<Utc>,
}

async fn execute_account_push(
    state: &mut HubState,
    ctx: PushAccountCtx<'_>,
    acc_report: &mut AccountSyncReport,
) {
    let link_key = ctx.acc.id.trim().to_ascii_lowercase();
    let groups_snapshot = state.groups.clone();
    for contact in &mut state.contacts {
        if !should_push_contact(contact, ctx.acc, &groups_snapshot) {
            continue;
        }
        let existing_link = contact.links.get(&link_key).cloned();
        let group_names = contact_group_names(contact, &groups_snapshot);
        match ctx
            .client
            .push(
                ctx.creds,
                contact,
                existing_link.as_ref(),
                ctx.remote_snapshot,
                &group_names,
            )
            .await
        {
            Ok(res) if res.skipped => {
                acc_report.skipped += 1;
                record_skipped_push(contact, ctx.acc, &link_key, ctx.clear_generic, res);
            }
            Ok(res) if res.conflict => {
                acc_report.conflicts += 1;
            }
            Ok(res) => {
                record_push_success(contact, ctx.acc, &link_key, ctx.clear_generic, ctx.now, res);
                acc_report.pushed += 1;
            }
            Err(err) => {
                acc_report.conflicts += 1;
                acc_report.error = Some(err.to_string());
            }
        }
    }
}

/// Parameters passed to `HubSyncEngine::sync_with_connectors`.
pub struct SyncRunParams<'a> {
    pub provider_filter: Option<&'a str>,
    pub force: bool,
    pub now: DateTime<Utc>,
}

impl HubSyncEngine {
    /// Create a new `HubSyncEngine` with an unlocked single-flight mutex.
    #[must_use]
    pub fn new() -> Self {
        Self::default()
    }

    /// Run one full hub-and-spoke sync cycle across enabled accounts using the supplied connectors.
    pub async fn sync_with_connectors(
        &self,
        state: &mut HubState,
        connectors: &HashMap<String, Arc<dyn ProviderClient>>,
        credentials: &HashMap<String, ProviderCredentials>,
        params: SyncRunParams<'_>,
    ) -> Result<SyncCycleReport, SyncError> {
        let _guard = self.single_flight.try_lock().map_err(|_| SyncError::Busy)?;

        let active_accounts: Vec<AccountConfig> = state
            .accounts
            .iter()
            .filter(|acc| {
                acc.enabled
                    && params
                        .provider_filter
                        .is_none_or(|f| acc.id == f || acc.provider.as_key() == f)
            })
            .cloned()
            .collect();

        let mut report = SyncCycleReport {
            timestamp: params.now,
            active_accounts: active_accounts.len(),
            ..SyncCycleReport::default()
        };

        // Guard outbound mass deletions BEFORE mutating remote providers.
        let outbound_deletions = count_planned_outbound_deletions(state, &active_accounts);
        check_mass_deletion_guard(outbound_deletions, params.force).map_err(|err| match err {
            contactscraft_core::CoreError::MassDeletionBlocked { planned, threshold } => {
                SyncError::MassDeletionBlocked { planned, threshold }
            }
            other => SyncError::Core(other),
        })?;

        // Pre-pull: execute outbound group and contact tombstones before pulling so locally
        // deleted items cannot be resurrected.
        execute_pre_pull_deletions(
            state,
            &active_accounts,
            connectors,
            credentials,
            &mut report,
        )
        .await;

        // Phase 1: Pull from pull-capable accounts.
        let mut pull_results: BTreeMap<String, PullResult> = BTreeMap::new();
        for acc in &active_accounts {
            let acc_report =
                report
                    .accounts
                    .entry(acc.id.clone())
                    .or_insert_with(|| AccountSyncReport {
                        account_id: acc.id.clone(),
                        ..AccountSyncReport::default()
                    });
            if acc.sync_direction.pulls() {
                match (connectors.get(&acc.id), credentials.get(&acc.id)) {
                    (Some(client), Some(creds)) => {
                        let token = state.sync_tokens.get(&acc.id).map(String::as_str);
                        match client.pull(creds, token).await {
                            Ok(pull) => {
                                pull_results.insert(acc.id.to_ascii_lowercase(), pull);
                            }
                            Err(err) => {
                                acc_report.error = Some(err.to_string());
                            }
                        }
                    }
                    (None, _) => {
                        acc_report.error = Some("no connector registered".to_owned());
                    }
                    (_, None) => {
                        acc_report.error = Some("missing credentials".to_owned());
                    }
                }
            }
        }

        // Enforce mass-deletion guard BEFORE mutating state from pulls.
        let planned_deletions = count_planned_deletions(state, &active_accounts, &pull_results);
        check_mass_deletion_guard(planned_deletions, params.force).map_err(|err| match err {
            contactscraft_core::CoreError::MassDeletionBlocked { planned, threshold } => {
                SyncError::MassDeletionBlocked { planned, threshold }
            }
            other => SyncError::Core(other),
        })?;

        // Phase 2: Merge inbound pulls with 3-way baseline echo suppression.
        for acc in &active_accounts {
            let key = acc.id.to_ascii_lowercase();
            if let Some(pull) = pull_results.get(&key)
                && let Some(acc_report) = report.accounts.get_mut(&acc.id)
            {
                apply_pull_result(state, acc, pull, acc_report, params.now);
            }
        }

        // Phase 3: Push outbound mutations (skip accounts whose Phase 1 pull failed).
        let counts = provider_account_counts(&state.accounts);
        for acc in &active_accounts {
            if !acc.sync_direction.pushes() {
                continue;
            }
            if report
                .accounts
                .get(&acc.id)
                .is_some_and(|r| r.error.is_some())
            {
                continue;
            }
            let (Some(client), Some(creds)) = (connectors.get(&acc.id), credentials.get(&acc.id))
            else {
                continue;
            };
            let key = acc.id.trim().to_ascii_lowercase();
            let remote_snapshot = pull_results
                .get(&key)
                .map(|p| p.records.as_slice())
                .unwrap_or(&[]);
            let clear_generic = counts.get(&acc.provider).copied().unwrap_or(0) <= 1;
            let acc_report =
                report
                    .accounts
                    .entry(acc.id.clone())
                    .or_insert_with(|| AccountSyncReport {
                        account_id: acc.id.clone(),
                        ..AccountSyncReport::default()
                    });
            execute_account_push(
                state,
                PushAccountCtx {
                    acc,
                    client,
                    creds,
                    remote_snapshot,
                    clear_generic,
                    now: params.now,
                },
                acc_report,
            )
            .await;
            push_account_groups(state, acc, client, creds).await;
        }

        prune_expired_trash(&mut state.deleted_contacts, params.now);

        for acc_report in report.accounts.values() {
            report.pulled += acc_report.pulled;
            report.pushed += acc_report.pushed;
            report.conflicts += acc_report.conflicts;
            report.deleted += acc_report.deleted;
        }

        Ok(report)
    }
}
