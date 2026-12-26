//! Union-Find duplicate detection, field-level merge, remote-duplicate tombstones, and hygiene.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs;
use std::path::Path;

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::model::{
    CanonicalContact, ContactProfile, CoreError, DeletedContactTombstone, DuplicateCluster,
    EmailEntry, HygieneIssue, HygieneIssueType, PhoneEntry, ProviderLink, contact_display_name,
};
use crate::normalize::{
    jaro_winkler_similarity, normalize_email, normalize_phone_e164, phone_match_keys,
};

const NAME_BUCKET_CAP: usize = 1000;

/// Persisted set of normalized `(min, max)` UUID pairs excluded from duplicate clustering.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct IgnoredPairs {
    pairs: BTreeSet<(Uuid, Uuid)>,
}

impl IgnoredPairs {
    /// Normalize two UUIDs into canonical `(min, max)` ordering.
    #[must_use]
    pub fn normalize(a: Uuid, b: Uuid) -> (Uuid, Uuid) {
        if a <= b { (a, b) } else { (b, a) }
    }

    /// Insert a pair of contact IDs as ignored.
    pub fn ignore_pair(&mut self, a: Uuid, b: Uuid) {
        if a != b {
            self.pairs.insert(Self::normalize(a, b));
        }
    }

    /// Check whether a pair is ignored.
    #[must_use]
    pub fn contains(&self, a: Uuid, b: Uuid) -> bool {
        self.pairs.contains(&Self::normalize(a, b))
    }

    /// Total number of ignored pairs.
    #[must_use]
    pub fn len(&self) -> usize {
        self.pairs.len()
    }

    /// Whether the ignored pair set is empty.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.pairs.is_empty()
    }

    /// Load ignored pairs from a JSON array of `[uuid_a, uuid_b]` pairs.
    pub fn load_from_path(path: &Path) -> Result<Self, CoreError> {
        if !path.is_file() {
            return Ok(Self::default());
        }
        let text = fs::read_to_string(path).map_err(|e| CoreError::Io(e.to_string()))?;
        let raw: Vec<[String; 2]> =
            serde_json::from_str(&text).map_err(|e| CoreError::Validation(e.to_string()))?;
        let mut set = Self::default();
        for [a, b] in raw {
            if let (Ok(ua), Ok(ub)) = (Uuid::parse_str(&a), Uuid::parse_str(&b)) {
                set.ignore_pair(ua, ub);
            }
        }
        Ok(set)
    }

    /// Atomically persist ignored pairs using `craft_atomic::atomic_write`.
    pub fn save_to_path(&self, path: &Path) -> Result<(), CoreError> {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).map_err(|e| CoreError::Io(e.to_string()))?;
        }
        let serialized: Vec<[String; 2]> = self
            .pairs
            .iter()
            .map(|(a, b)| [a.to_string(), b.to_string()])
            .collect();
        let bytes = serde_json::to_vec_pretty(&serialized)
            .map_err(|e| CoreError::Validation(e.to_string()))?;
        craft_atomic::atomic_write(path, &bytes).map_err(|e| CoreError::Io(e.to_string()))
    }
}

struct UnionFind {
    parent: Vec<usize>,
    best_edge: HashMap<usize, (f64, &'static str)>,
}

impl UnionFind {
    fn new(len: usize) -> Self {
        Self {
            parent: (0..len).collect(),
            best_edge: HashMap::new(),
        }
    }

    fn find(&mut self, mut x: usize) -> usize {
        while self.parent[x] != x {
            let grand = self.parent[self.parent[x]];
            self.parent[x] = grand;
            x = grand;
        }
        x
    }

    fn best_confidence(&mut self, x: usize) -> f64 {
        let root = self.find(x);
        self.best_edge.get(&root).map_or(0.0, |(c, _)| *c)
    }

    fn link(&mut self, a: usize, b: usize, confidence: f64, reason: &'static str) {
        let ra = self.find(a);
        let rb = self.find(b);
        let ea = self.best_edge.get(&ra).copied().unwrap_or((0.0, ""));
        let eb = self.best_edge.get(&rb).copied().unwrap_or((0.0, ""));
        let new_root = if ra <= rb {
            self.parent[rb] = ra;
            ra
        } else {
            self.parent[ra] = rb;
            rb
        };
        let winner = [ea, eb, (confidence, reason)]
            .into_iter()
            .max_by(|x, y| x.0.total_cmp(&y.0))
            .unwrap_or((confidence, reason));
        self.best_edge.insert(new_root, winner);
    }
}

fn normalize_name_tokens(contact: &CanonicalContact) -> Vec<String> {
    let raw = format!("{} {}", contact.first_name, contact.last_name).to_lowercase();
    let cleaned: String = raw
        .chars()
        .map(|c| if c.is_alphanumeric() { c } else { ' ' })
        .collect();
    let tokens: Vec<String> = cleaned.split_whitespace().map(str::to_owned).collect();
    if tokens.len() == 1 && tokens[0] == "unknown" {
        return Vec::new();
    }
    tokens
}

fn evaluate_name_match(
    t1: &[String],
    ts1: &HashSet<&str>,
    n1: &str,
    t2: &[String],
    ts2: &HashSet<&str>,
    n2: &str,
) -> Option<(f64, &'static str)> {
    if t1.len() >= 2 && t2.len() >= 2 {
        if ts1 == ts2 {
            return Some((0.92, "Exact / swapped name match"));
        }
        if t1[0] == t2[0] && t1[t1.len() - 1] == t2[t2.len() - 1] {
            let (shorter, longer) = if t1.len() <= t2.len() {
                (t1, t2)
            } else {
                (t2, t1)
            };
            if shorter.len() == 2 && longer.len() == 3 && longer[1].len() == 1 {
                return Some((0.90, "Name match (middle initial)"));
            }
        }
    }
    if jaro_winkler_similarity(n1, n2) > 0.90 {
        return Some((0.85, "Fuzzy name match"));
    }
    None
}

fn cluster_exact_buckets(
    buckets: HashMap<String, Vec<usize>>,
    contacts: &[CanonicalContact],
    ignored: &IgnoredPairs,
    uf: &mut UnionFind,
    reason: &'static str,
) {
    for indices in buckets.into_values() {
        if indices.len() < 2 {
            continue;
        }
        if indices.len() <= 32 {
            for i in 0..indices.len() {
                let a = indices[i];
                for &b in &indices[i + 1..] {
                    if ignored.contains(contacts[a].id, contacts[b].id) {
                        continue;
                    }
                    if uf.find(a) != uf.find(b) || uf.best_confidence(a) < 1.0 {
                        uf.link(a, b, 1.0, reason);
                    }
                }
            }
        } else {
            let anchor = indices[0];
            for &other in &indices[1..] {
                if ignored.contains(contacts[anchor].id, contacts[other].id) {
                    continue;
                }
                if uf.find(anchor) != uf.find(other) || uf.best_confidence(anchor) < 1.0 {
                    uf.link(anchor, other, 1.0, reason);
                }
            }
        }
    }
}

fn cluster_name_matches(contacts: &[CanonicalContact], ignored: &IgnoredPairs, uf: &mut UnionFind) {
    let tokens_list: Vec<Vec<String>> = contacts.iter().map(normalize_name_tokens).collect();
    let joined_names: Vec<String> = tokens_list.iter().map(|t| t.join(" ")).collect();
    let mut prefix_buckets: HashMap<String, Vec<usize>> = HashMap::new();

    for (idx, toks) in tokens_list.iter().enumerate() {
        if toks.is_empty() || joined_names[idx].chars().count() < 2 {
            continue;
        }
        let mut keys = HashSet::new();
        for tok in toks {
            let prefix: String = tok.chars().take(2).collect();
            if tok.chars().count() >= 2 {
                keys.insert(format!("p:{prefix}"));
            } else {
                keys.insert(format!("t:{tok}"));
            }
        }
        for key in keys {
            prefix_buckets.entry(key).or_default().push(idx);
        }
    }

    let mut seen_pairs: HashSet<(usize, usize)> = HashSet::new();
    for bucket in prefix_buckets.into_values() {
        if bucket.len() < 2 || bucket.len() > NAME_BUCKET_CAP {
            continue;
        }
        for bi in 0..bucket.len() {
            let i = bucket[bi];
            for &j in &bucket[bi + 1..] {
                let pair = if i < j { (i, j) } else { (j, i) };
                if !seen_pairs.insert(pair) || ignored.contains(contacts[i].id, contacts[j].id) {
                    continue;
                }
                if uf.find(i) == uf.find(j) && uf.best_confidence(i) >= 0.92 {
                    continue;
                }
                let ts1: HashSet<&str> = tokens_list[i].iter().map(String::as_str).collect();
                let ts2: HashSet<&str> = tokens_list[j].iter().map(String::as_str).collect();
                if let Some((conf, reason)) = evaluate_name_match(
                    &tokens_list[i],
                    &ts1,
                    &joined_names[i],
                    &tokens_list[j],
                    &ts2,
                    &joined_names[j],
                ) {
                    uf.link(i, j, conf, reason);
                }
            }
        }
    }
}

/// Transitively cluster duplicate contacts via Union-Find (email, phone, swapped/fuzzy name).
#[must_use]
pub fn find_duplicates(
    contacts: &[CanonicalContact],
    ignored: &IgnoredPairs,
) -> Vec<DuplicateCluster> {
    if contacts.len() < 2 {
        return Vec::new();
    }

    let mut uf = UnionFind::new(contacts.len());
    let mut email_buckets: HashMap<String, Vec<usize>> = HashMap::new();
    let mut phone_buckets: HashMap<String, Vec<usize>> = HashMap::new();

    for (idx, c) in contacts.iter().enumerate() {
        for e in &c.emails {
            let norm = normalize_email(&e.email);
            if !norm.is_empty() {
                email_buckets.entry(norm).or_default().push(idx);
            }
        }
        for p in &c.phones {
            for key in phone_match_keys(&p.number, p.country_code.as_deref()) {
                phone_buckets.entry(key).or_default().push(idx);
            }
        }
    }

    cluster_exact_buckets(email_buckets, contacts, ignored, &mut uf, "Email match");
    cluster_exact_buckets(phone_buckets, contacts, ignored, &mut uf, "Phone match");
    cluster_name_matches(contacts, ignored, &mut uf);

    let mut grouped: HashMap<usize, Vec<usize>> = HashMap::new();
    for idx in 0..contacts.len() {
        let root = uf.find(idx);
        grouped.entry(root).or_default().push(idx);
    }

    let mut clusters: Vec<DuplicateCluster> = grouped
        .into_iter()
        .filter(|(_, members)| members.len() > 1)
        .map(|(root, members)| {
            let (confidence, reason) = uf
                .best_edge
                .get(&root)
                .copied()
                .unwrap_or((0.85, "Match detected"));
            let ids: Vec<Uuid> = members.into_iter().map(|i| contacts[i].id).collect();
            let cluster_id = Uuid::new_v5(&Uuid::NAMESPACE_DNS, ids[0].as_bytes());
            DuplicateCluster {
                cluster_id,
                contacts: ids,
                confidence,
                reason: reason.to_owned(),
            }
        })
        .collect();

    clusters.sort_by(|a, b| {
        b.confidence
            .total_cmp(&a.confidence)
            .then_with(|| a.contacts.len().cmp(&b.contacts.len()))
    });
    clusters
}

/// Optional field-level overrides selected by the user during side-by-side merge.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct MergeFieldOverrides {
    pub first_name: Option<String>,
    pub last_name: Option<String>,
    pub nick_name: Option<String>,
    pub company: Option<String>,
    pub title: Option<String>,
    pub notes: Option<String>,
    pub profile: Option<ContactProfile>,
    pub avatar_owner_id: Option<Uuid>,
}

/// Result of merging a duplicate cluster.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MergeOutcome {
    pub merged: CanonicalContact,
    pub dropped_ids: Vec<Uuid>,
    pub remote_deletion_tombstones: Vec<DeletedContactTombstone>,
}

fn avatar_rank(c: &CanonicalContact) -> (u8, u64, usize, u8) {
    let area = u64::from(c.avatar_width.unwrap_or(0)) * u64::from(c.avatar_height.unwrap_or(0));
    let byte_len = c.avatar_bytes.as_ref().map_or(0, Vec::len);
    let has_photo = u8::from(area > 0 || byte_len > 0 || c.avatar_hash.is_some());
    let is_manual = u8::from(has_photo == 1 && c.avatar_source.as_deref() == Some("manual"));
    (has_photo, area, byte_len, is_manual)
}

fn queue_dropped_remote_tombstones(
    merged: &CanonicalContact,
    dropped: &[&CanonicalContact],
    now: DateTime<Utc>,
) -> Vec<DeletedContactTombstone> {
    let mut tombstones = Vec::new();
    for other in dropped {
        let mut dup_provider_ids: BTreeMap<String, String> = BTreeMap::new();
        let mut dup_links: BTreeMap<String, ProviderLink> = BTreeMap::new();

        for (key, link) in &other.links {
            let rid = link.remote_id.trim();
            if rid.is_empty() || link.read_only {
                continue;
            }
            let kept_rid = merged
                .links
                .get(key)
                .map(|l| l.remote_id.trim())
                .or_else(|| merged.source_accounts.get(key).map(|s| s.trim()));
            if kept_rid != Some(rid) {
                dup_provider_ids.insert(key.clone(), rid.to_owned());
                dup_links.insert(key.clone(), link.clone());
            }
        }
        for (key, raw_rid) in &other.source_accounts {
            let rid = raw_rid.trim();
            if rid.is_empty() || dup_provider_ids.contains_key(key) {
                continue;
            }
            let kept_rid = merged
                .links
                .get(key)
                .map(|l| l.remote_id.trim())
                .or_else(|| merged.source_accounts.get(key).map(|s| s.trim()));
            if kept_rid != Some(rid) {
                dup_provider_ids.insert(key.clone(), rid.to_owned());
            }
        }

        if !dup_provider_ids.is_empty() {
            tombstones.push(DeletedContactTombstone {
                contact_id: other.id.to_string(),
                display_name: Some(contact_display_name(other)),
                first_name: Some(other.first_name.clone()),
                last_name: Some(other.last_name.clone()),
                company: other.company.clone(),
                emails: other.emails.iter().map(|e| e.email.clone()).collect(),
                phones: other.phones.iter().map(|p| p.number.clone()).collect(),
                provider_ids: dup_provider_ids,
                links: dup_links,
                deleted_provider_ids: BTreeMap::new(),
                deleted_at: now,
                snapshot: Some((*other).clone()),
            });
        }
    }
    tombstones
}

fn address_dedupe_key(a: &crate::model::AddressEntry) -> String {
    if let Some(f) = a.formatted.as_deref()
        && !f.trim().is_empty()
    {
        return f.trim().to_ascii_lowercase();
    }
    format!(
        "{}|{}",
        a.street
            .as_deref()
            .unwrap_or("")
            .trim()
            .to_ascii_lowercase(),
        a.city.as_deref().unwrap_or("").trim().to_ascii_lowercase()
    )
}

fn merge_member_into(
    merged: &mut CanonicalContact,
    other: &CanonicalContact,
    seen_emails: &mut HashSet<String>,
    seen_phones: &mut HashSet<String>,
    seen_addrs: &mut HashSet<String>,
    notes_parts: &mut Vec<String>,
) {
    if (merged.first_name.trim().is_empty() || merged.first_name == "Unknown")
        && !other.first_name.trim().is_empty()
    {
        merged.first_name = other.first_name.clone();
    }
    if merged.last_name.trim().is_empty() && !other.last_name.trim().is_empty() {
        merged.last_name = other.last_name.clone();
    }
    if merged.nick_name.is_none() && other.nick_name.is_some() {
        merged.nick_name = other.nick_name.clone();
    }
    if merged.company.is_none() && other.company.is_some() {
        merged.company = other.company.clone();
    }
    if merged.title.is_none() && other.title.is_some() {
        merged.title = other.title.clone();
    }
    if merged.birthday.is_none() && other.birthday.is_some() {
        merged.birthday = other.birthday.clone();
    }
    for e in &other.emails {
        let key = normalize_email(&e.email);
        if !key.is_empty() && seen_emails.insert(key) {
            merged.emails.push(e.clone());
        }
    }
    for p in &other.phones {
        let keys = phone_match_keys(&p.number, p.country_code.as_deref());
        if keys.is_empty() {
            continue;
        }
        if keys.iter().any(|k| seen_phones.contains(k)) {
            continue;
        }
        for k in keys {
            seen_phones.insert(k);
        }
        merged.phones.push(p.clone());
    }
    for a in &other.addresses {
        let key = address_dedupe_key(a);
        if seen_addrs.insert(key) {
            merged.addresses.push(a.clone());
        }
    }
    for &gid in &other.groups {
        if !merged.groups.contains(&gid) {
            merged.groups.push(gid);
        }
    }
    for tag in &other.tags {
        if !merged.tags.iter().any(|t| t.eq_ignore_ascii_case(tag)) {
            merged.tags.push(tag.clone());
        }
    }
    if let Some(n) = other
        .notes
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        && !notes_parts.iter().any(|p| p == n)
    {
        notes_parts.push(n.to_owned());
    }
    if other.pinned {
        merged.pinned = true;
    }
    for (prov, rid) in &other.source_accounts {
        merged
            .source_accounts
            .entry(prov.clone())
            .or_insert_with(|| rid.clone());
    }
    for (prov, link) in &other.links {
        merged
            .links
            .entry(prov.clone())
            .or_insert_with(|| link.clone());
    }
}

/// Merge duplicate contacts into one canonical record, ranking avatars and queueing
/// remote deletion tombstones for dropped secondary remote IDs.
pub fn merge_contacts(
    contacts: &[CanonicalContact],
    primary_id: Option<Uuid>,
    overrides: Option<&MergeFieldOverrides>,
    now: DateTime<Utc>,
) -> Result<MergeOutcome, CoreError> {
    if contacts.is_empty() {
        return Err(CoreError::Validation(
            "cannot merge an empty list of contacts".to_owned(),
        ));
    }
    let primary = primary_id
        .and_then(|pid| contacts.iter().find(|c| c.id == pid))
        .unwrap_or(&contacts[0]);
    let dropped: Vec<&CanonicalContact> = contacts.iter().filter(|c| c.id != primary.id).collect();
    if dropped.is_empty() {
        return Ok(MergeOutcome {
            merged: primary.clone(),
            dropped_ids: Vec::new(),
            remote_deletion_tombstones: Vec::new(),
        });
    }

    let mut merged = primary.clone();
    let mut seen_emails: HashSet<String> = merged
        .emails
        .iter()
        .map(|e| normalize_email(&e.email))
        .filter(|s| !s.is_empty())
        .collect();
    let mut seen_phones: HashSet<String> = merged
        .phones
        .iter()
        .flat_map(|p| phone_match_keys(&p.number, p.country_code.as_deref()))
        .collect();
    let mut seen_addrs: HashSet<String> = merged.addresses.iter().map(address_dedupe_key).collect();
    let mut notes_parts: Vec<String> = merged
        .notes
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(|s| vec![s.to_owned()])
        .unwrap_or_default();

    for other in &dropped {
        merge_member_into(
            &mut merged,
            other,
            &mut seen_emails,
            &mut seen_phones,
            &mut seen_addrs,
            &mut notes_parts,
        );
    }

    merged.notes = (!notes_parts.is_empty()).then(|| notes_parts.join("\n---\n"));

    let chosen_avatar = overrides
        .and_then(|o| o.avatar_owner_id)
        .and_then(|id| contacts.iter().find(|c| c.id == id))
        .or_else(|| {
            contacts
                .iter()
                .filter(|c| avatar_rank(c).0 == 1)
                .max_by_key(|c| avatar_rank(c))
        });

    if let Some(winner) = chosen_avatar {
        merged.avatar_hash = winner.avatar_hash.clone();
        merged.avatar_source = winner.avatar_source.clone();
        merged.avatar_width = winner.avatar_width;
        merged.avatar_height = winner.avatar_height;
        merged.avatar_bytes = winner.avatar_bytes.clone();
        if let Some(winning_hash) = merged.avatar_hash.as_deref() {
            for link in merged.links.values_mut() {
                if link.last_synced_avatar_hash.as_deref() != Some(winning_hash) {
                    link.last_synced_hash = None;
                }
            }
        }
    }

    if let Some(ov) = overrides {
        if let Some(v) = &ov.first_name {
            merged.first_name = v.clone();
        }
        if let Some(v) = &ov.last_name {
            merged.last_name = v.clone();
        }
        if ov.nick_name.is_some() {
            merged.nick_name = ov.nick_name.clone();
        }
        if ov.company.is_some() {
            merged.company = ov.company.clone();
        }
        if ov.title.is_some() {
            merged.title = ov.title.clone();
        }
        if ov.notes.is_some() {
            merged.notes = ov.notes.clone();
        }
        if let Some(prof) = ov.profile {
            merged.profile = prof;
        }
    }

    merged.updated_at = Some(now);
    let remote_deletion_tombstones = queue_dropped_remote_tombstones(&merged, &dropped, now);
    let dropped_ids = dropped.iter().map(|c| c.id).collect();

    Ok(MergeOutcome {
        merged,
        dropped_ids,
        remote_deletion_tombstones,
    })
}

/// Result of batch-merging all exact-match (`confidence >= 1.0`) duplicate clusters.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ExactMergeResult {
    pub contacts: Vec<CanonicalContact>,
    pub merged_clusters: usize,
    pub removed_contacts: usize,
    pub remote_deletion_tombstones: Vec<DeletedContactTombstone>,
}

/// Batch-merge all exact-match (`confidence >= 1.0`) clusters.
#[must_use]
pub fn merge_all_exact(
    contacts: &[CanonicalContact],
    ignored: &IgnoredPairs,
    now: DateTime<Utc>,
) -> ExactMergeResult {
    let clusters: Vec<DuplicateCluster> = find_duplicates(contacts, ignored)
        .into_iter()
        .filter(|c| c.confidence >= 1.0 && c.contacts.len() >= 2)
        .collect();
    if clusters.is_empty() {
        return ExactMergeResult {
            contacts: contacts.to_vec(),
            merged_clusters: 0,
            removed_contacts: 0,
            remote_deletion_tombstones: Vec::new(),
        };
    }

    let by_id: HashMap<Uuid, &CanonicalContact> = contacts.iter().map(|c| (c.id, c)).collect();
    let mut replacements: HashMap<Uuid, CanonicalContact> = HashMap::new();
    let mut removed: HashSet<Uuid> = HashSet::new();
    let mut tombstones = Vec::new();
    let mut merged_clusters = 0usize;

    for cluster in clusters {
        let members: Vec<CanonicalContact> = cluster
            .contacts
            .iter()
            .filter_map(|id| {
                if removed.contains(id) {
                    return None;
                }
                by_id.get(id).map(|c| (*c).clone())
            })
            .collect();
        if members.len() < 2 {
            continue;
        }
        if let Ok(outcome) = merge_contacts(&members, Some(members[0].id), None, now) {
            for dropped in &outcome.dropped_ids {
                removed.insert(*dropped);
            }
            tombstones.extend(outcome.remote_deletion_tombstones);
            replacements.insert(outcome.merged.id, outcome.merged);
            merged_clusters += 1;
        }
    }

    let updated_contacts = contacts
        .iter()
        .filter(|c| !removed.contains(&c.id))
        .map(|c| replacements.remove(&c.id).unwrap_or_else(|| c.clone()))
        .collect();

    ExactMergeResult {
        contacts: updated_contacts,
        merged_clusters,
        removed_contacts: removed.len(),
        remote_deletion_tombstones: tombstones,
    }
}

/// Detect single-contact hygiene issues (`duplicate_fields`, `unformatted_phones`, `empty_stub`).
#[must_use]
pub fn find_hygiene_issues(contacts: &[CanonicalContact]) -> Vec<HygieneIssue> {
    let mut issues = Vec::new();
    for c in contacts {
        let raw_name = format!("{} {}", c.first_name.trim(), c.last_name.trim())
            .trim()
            .to_owned();
        let has_real_name = !raw_name.is_empty() && !raw_name.eq_ignore_ascii_case("unknown");
        let display_name = if has_real_name {
            raw_name
        } else {
            c.company
                .clone()
                .unwrap_or_else(|| "Unnamed Contact".to_owned())
        };

        let mut seen_emails = HashSet::new();
        let mut dup_emails = 0usize;
        for e in &c.emails {
            if !seen_emails.insert(normalize_email(&e.email)) {
                dup_emails += 1;
            }
        }
        let mut seen_phones: BTreeSet<String> = BTreeSet::new();
        let mut dup_phones = 0usize;
        for p in &c.phones {
            let keys = phone_match_keys(&p.number, p.country_code.as_deref());
            if !keys.is_empty() && keys.iter().any(|k| seen_phones.contains(k)) {
                dup_phones += 1;
            } else {
                seen_phones.extend(keys);
            }
        }
        if dup_emails > 0 || dup_phones > 0 {
            let mut parts = Vec::new();
            if dup_emails > 0 {
                parts.push(format!("{dup_emails} duplicate email(s)"));
            }
            if dup_phones > 0 {
                parts.push(format!("{dup_phones} duplicate phone(s)"));
            }
            issues.push(HygieneIssue {
                contact_id: c.id,
                contact_name: display_name.clone(),
                issue_type: HygieneIssueType::DuplicateFields,
                summary: format!("Repeated {} on this contact", parts.join(" and ")),
                details: "Remove redundant entries while keeping unique values.".to_owned(),
            });
        }

        let mut unformatted = Vec::new();
        for p in &c.phones {
            let e164 = normalize_phone_e164(&p.number, p.country_code.as_deref());
            if e164.starts_with('+') && e164 != p.number.trim() {
                unformatted.push(format!("{} -> {e164}", p.number.trim()));
            }
        }
        if !unformatted.is_empty() {
            let preview: Vec<&str> = unformatted.iter().take(3).map(String::as_str).collect();
            issues.push(HygieneIssue {
                contact_id: c.id,
                contact_name: display_name.clone(),
                issue_type: HygieneIssueType::UnformattedPhones,
                summary: format!(
                    "Format {} phone number(s) to standard E.164",
                    unformatted.len()
                ),
                details: preview.join(", "),
            });
        }

        if !has_real_name && c.emails.is_empty() && c.phones.is_empty() {
            issues.push(HygieneIssue {
                contact_id: c.id,
                contact_name: display_name,
                issue_type: HygieneIssueType::EmptyStub,
                summary: "Empty contact card with no name, email, or phone".to_owned(),
                details: "Safe to remove if no longer needed.".to_owned(),
            });
        }
    }
    issues
}

/// Outcome of applying a hygiene fix to a single contact.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum HygieneFixOutcome {
    Updated(Box<CanonicalContact>),
    Unchanged,
    DeleteToTrash,
}

/// Apply a hygiene fix to a single contact.
#[must_use]
pub fn apply_hygiene_fix(
    contact: &CanonicalContact,
    issue_type: HygieneIssueType,
) -> HygieneFixOutcome {
    match issue_type {
        HygieneIssueType::EmptyStub => HygieneFixOutcome::DeleteToTrash,
        HygieneIssueType::DuplicateFields => {
            let mut updated = contact.clone();
            let mut changed = false;

            let mut seen_e = HashSet::new();
            let mut new_emails: Vec<EmailEntry> = Vec::new();
            for e in updated.emails {
                let key = normalize_email(&e.email);
                if !key.is_empty() && seen_e.insert(key) {
                    new_emails.push(e);
                } else {
                    changed = true;
                }
            }

            let mut seen_p: BTreeSet<String> = BTreeSet::new();
            let mut new_phones: Vec<PhoneEntry> = Vec::new();
            for p in updated.phones {
                let keys = phone_match_keys(&p.number, p.country_code.as_deref());
                if !keys.is_empty() && keys.iter().any(|k| seen_p.contains(k)) {
                    changed = true;
                } else {
                    seen_p.extend(keys);
                    new_phones.push(p);
                }
            }

            if changed {
                updated.emails = new_emails;
                updated.phones = new_phones;
                HygieneFixOutcome::Updated(Box::new(updated))
            } else {
                HygieneFixOutcome::Unchanged
            }
        }
        HygieneIssueType::UnformattedPhones => {
            let mut updated = contact.clone();
            let mut changed = false;
            for p in &mut updated.phones {
                let e164 = normalize_phone_e164(&p.number, p.country_code.as_deref());
                if e164.starts_with('+') && e164 != p.number.trim() {
                    p.number = e164;
                    changed = true;
                }
            }
            if changed {
                HygieneFixOutcome::Updated(Box::new(updated))
            } else {
                HygieneFixOutcome::Unchanged
            }
        }
    }
}
