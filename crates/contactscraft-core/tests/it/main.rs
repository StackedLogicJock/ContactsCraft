use std::collections::BTreeMap;
use std::fs;
use std::path::PathBuf;
use std::time::{SystemTime, UNIX_EPOCH};

use chrono::{DateTime, Duration, Utc};
use contactscraft_core::{
    AccountConfig, AccountProfile, BackupProvider, BackupReason, BackupSettings, CanonicalContact,
    ContactGroup, ContactProfile, CoreError, DeletedGroupTombstone, EmailEntry, GroupOrigin,
    GroupProviderKind, HygieneFixOutcome, HygieneIssueType, IgnoredPairs, MASS_DELETE_THRESHOLD,
    MatchMode, PendingChangeReason, PhoneEntry, ProviderKind, ProviderLink, SmartFilter,
    SmartFilterField, SmartFilterOperator, SmartFilterRule, SyncDirection, TRASH_RETENTION_DAYS,
    apply_hygiene_fix, check_mass_deletion_guard, compute_contact_content_hash,
    compute_contact_field_changes, compute_contact_hash, compute_dry_run_plan, create_snapshot,
    create_tombstone, evaluate_smart_filter, find_duplicates, find_hygiene_issues,
    jaro_winkler_similarity, list_snapshots, list_trash, load_snapshot_contacts, merge_all_exact,
    merge_contacts, normalize_contact_notes, normalize_phone_e164, phone_match_keys,
    prune_expired_trash, purge_trash, redact_secrets, restore_from_trash,
};
use uuid::Uuid;

fn fixed_now() -> Result<DateTime<Utc>, Box<dyn std::error::Error>> {
    Ok(DateTime::parse_from_rfc3339("2026-12-25T12:00:00Z")?.to_utc())
}

fn make_temp_dir(label: &str) -> Result<PathBuf, Box<dyn std::error::Error>> {
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos();
    let dir = std::env::temp_dir().join(format!(
        "contactscraft_core_it_{label}_{}_{nanos}",
        std::process::id()
    ));
    fs::create_dir_all(&dir)?;
    Ok(dir)
}

fn make_contact(first: &str, last: &str, email: &str, phone: &str) -> CanonicalContact {
    CanonicalContact {
        id: Uuid::new_v4(),
        first_name: first.to_owned(),
        last_name: last.to_owned(),
        emails: if email.is_empty() {
            Vec::new()
        } else {
            vec![EmailEntry {
                label: "Work".to_owned(),
                email: email.to_owned(),
            }]
        },
        phones: if phone.is_empty() {
            Vec::new()
        } else {
            vec![PhoneEntry {
                label: "Mobile".to_owned(),
                number: phone.to_owned(),
                country_code: None,
            }]
        },
        ..CanonicalContact::default()
    }
}

#[test]
fn profile_isolation_matrix() -> Result<(), Box<dyn std::error::Error>> {
    assert!(AccountProfile::All.allows_contact(ContactProfile::Shared));
    assert!(AccountProfile::All.allows_contact(ContactProfile::Work));
    assert!(AccountProfile::All.allows_contact(ContactProfile::Personal));
    assert!(AccountProfile::Work.allows_contact(ContactProfile::Shared));
    assert!(AccountProfile::Work.allows_contact(ContactProfile::Work));
    assert!(!AccountProfile::Work.allows_contact(ContactProfile::Personal));
    assert!(AccountProfile::Personal.allows_contact(ContactProfile::Shared));
    assert!(AccountProfile::Personal.allows_contact(ContactProfile::Personal));
    assert!(!AccountProfile::Personal.allows_contact(ContactProfile::Work));
    Ok(())
}

#[test]
fn normalization_notes_hygiene_and_hash_stability() -> Result<(), Box<dyn std::error::Error>> {
    assert_eq!(normalize_phone_e164("(415) 555-0101", None), "+14155550101");
    assert_eq!(
        normalize_phone_e164("1-415-555-0101 ext 42", None),
        "+14155550101"
    );
    assert_eq!(
        normalize_phone_e164("07700 900123", Some("GB")),
        "+447700900123"
    );

    let keys = phone_match_keys("(415) 555-0101", None);
    assert!(keys.contains("+14155550101"));
    assert!(keys.contains("d10:4155550101"));

    let cleaned = normalize_contact_notes(
        Some("Account: google\nCompany: Acme\nMet at summit\nAccount: user@example.com"),
        Some("Acme"),
        Some("VP"),
    );
    assert_eq!(cleaned.as_deref(), Some("Met at summit"));

    let mut a = make_contact("Ada", "Lovelace", "ADA@example.org ", "(415) 555-0101");
    a.avatar_hash = Some("hash-1".to_owned());
    let mut b = make_contact("ada", "lovelace", "ada@example.org", "+14155550101");
    b.avatar_hash = Some("hash-2".to_owned());

    // Content hash ignores avatar differences and formatting/case differences.
    assert_eq!(
        compute_contact_content_hash(&a),
        compute_contact_content_hash(&b)
    );
    // Full hash detects avatar change.
    assert_ne!(compute_contact_hash(&a), compute_contact_hash(&b));
    assert!(jaro_winkler_similarity("martha", "marhta") > 0.90);
    Ok(())
}

#[test]
fn dedup_transitive_clustering_merge_and_ignored_pairs() -> Result<(), Box<dyn std::error::Error>> {
    let now = fixed_now()?;
    let mut a = make_contact("Alex", "Rivera", "alex@example.com", "");
    a.links.insert(
        "google".to_owned(),
        ProviderLink {
            provider: ProviderKind::Google,
            remote_id: "people/1".to_owned(),
            etag: None,
            last_synced_hash: Some("old-hash".to_owned()),
            last_synced_avatar_hash: Some("small-av".to_owned()),
            last_pushed_photo_hash: None,
            last_pushed_at: None,
            raw_vcard: None,
            read_only: false,
            read_only_reason: None,
            metadata: BTreeMap::new(),
        },
    );
    a.avatar_width = Some(64);
    a.avatar_height = Some(64);
    a.avatar_hash = Some("small-av".to_owned());

    let mut b = make_contact("Alex", "Rivera", "alex@example.com", "(415) 555-0199");
    b.links.insert(
        "google".to_owned(),
        ProviderLink {
            provider: ProviderKind::Google,
            remote_id: "people/2".to_owned(),
            etag: None,
            last_synced_hash: Some("other-hash".to_owned()),
            last_synced_avatar_hash: Some("big-av".to_owned()),
            last_pushed_photo_hash: None,
            last_pushed_at: None,
            raw_vcard: None,
            read_only: false,
            read_only_reason: None,
            metadata: BTreeMap::new(),
        },
    );
    b.avatar_width = Some(512);
    b.avatar_height = Some(512);
    b.avatar_hash = Some("big-av".to_owned());

    // Transitive bridge via phone number.
    let c = make_contact(
        "Alexander",
        "Rivera",
        "a.rivera@example.net",
        "+14155550199",
    );
    // Unrelated swapped/fuzzy name pair for tier 2.
    let d = make_contact("Sam", "Taylor", "", "");
    let e = make_contact("Taylor", "Sam", "", "");

    let contacts = vec![a.clone(), b.clone(), c.clone(), d.clone(), e.clone()];
    let mut ignored = IgnoredPairs::default();
    let clusters = find_duplicates(&contacts, &ignored);
    assert_eq!(clusters.len(), 2);
    assert_eq!(clusters[0].contacts.len(), 3);
    assert!(clusters[0].confidence >= 1.0);
    assert_eq!(clusters[1].contacts.len(), 2);
    assert_eq!(clusters[1].reason, "Exact / swapped name match");

    // Merge winner picks highest-res avatar, invalidates mismatched baseline, and tombstones dropped remote_id.
    let outcome = merge_contacts(&[a.clone(), b.clone(), c], Some(a.id), None, now)?;
    assert_eq!(outcome.merged.avatar_hash.as_deref(), Some("big-av"));
    assert!(outcome.merged.links["google"].last_synced_hash.is_none());
    assert_eq!(outcome.remote_deletion_tombstones.len(), 1);
    assert_eq!(
        outcome.remote_deletion_tombstones[0]
            .provider_ids
            .get("google")
            .map(String::as_str),
        Some("people/2")
    );

    // Ignoring pair removes the tier-2 cluster and persists atomically.
    let dir = make_temp_dir("ignored")?;
    let ignored_path = dir.join("ignored.json");
    ignored.ignore_pair(d.id, e.id);
    ignored.save_to_path(&ignored_path)?;
    let reloaded = IgnoredPairs::load_from_path(&ignored_path)?;
    assert!(reloaded.contains(e.id, d.id));
    let exact = merge_all_exact(&contacts, &reloaded, now);
    assert_eq!(exact.merged_clusters, 1);
    assert_eq!(exact.removed_contacts, 2);
    fs::remove_dir_all(&dir)?;
    Ok(())
}

#[test]
fn hygiene_detection_and_fixes() -> Result<(), Box<dyn std::error::Error>> {
    let mut messy = make_contact("Case", "Example", "case@example.com", "(415) 555-0142");
    messy.emails.push(EmailEntry {
        label: "Other".to_owned(),
        email: "CASE@example.com".to_owned(),
    });
    let stub = make_contact("Unknown", "", "", "");

    let issues = find_hygiene_issues(&[messy.clone(), stub.clone()]);
    assert!(
        issues
            .iter()
            .any(|i| i.contact_id == messy.id && i.issue_type == HygieneIssueType::DuplicateFields)
    );
    assert!(
        issues.iter().any(
            |i| i.contact_id == messy.id && i.issue_type == HygieneIssueType::UnformattedPhones
        )
    );
    assert!(
        issues
            .iter()
            .any(|i| i.contact_id == stub.id && i.issue_type == HygieneIssueType::EmptyStub)
    );

    let deduped = apply_hygiene_fix(&messy, HygieneIssueType::DuplicateFields);
    assert!(matches!(deduped, HygieneFixOutcome::Updated(ref c) if c.emails.len() == 1));
    let formatted = apply_hygiene_fix(&messy, HygieneIssueType::UnformattedPhones);
    assert!(
        matches!(formatted, HygieneFixOutcome::Updated(ref c) if c.phones[0].number == "+14155550142")
    );
    assert_eq!(
        apply_hygiene_fix(&stub, HygieneIssueType::EmptyStub),
        HygieneFixOutcome::DeleteToTrash
    );
    Ok(())
}

#[test]
fn smart_filter_and_redacted_audit_diffs() -> Result<(), Box<dyn std::error::Error>> {
    let group_id = Uuid::new_v4();
    let groups = vec![ContactGroup {
        id: group_id,
        name: "VIP".to_owned(),
        origin: GroupOrigin::Local,
        provider: GroupProviderKind::All,
        remote_id: None,
        remote_ids: BTreeMap::new(),
        members: Vec::new(),
    }];

    let mut c = make_contact("Dana", "Example", "dana@example.com", "+14155550111");
    c.company = Some("Northstar".to_owned());
    c.groups.push(group_id);
    c.pinned = true;

    let filter = SmartFilter {
        id: "f1".to_owned(),
        name: "Pinned VIP".to_owned(),
        match_mode: MatchMode::All,
        rules: vec![
            SmartFilterRule {
                field: SmartFilterField::Group,
                operator: SmartFilterOperator::Is,
                value: "VIP".to_owned(),
            },
            SmartFilterRule {
                field: SmartFilterField::Pinned,
                operator: SmartFilterOperator::Is,
                value: "true".to_owned(),
            },
        ],
    };
    assert_eq!(
        evaluate_smart_filter(&[c.clone()], &filter, &groups),
        vec![c.id]
    );

    let mut after = c.clone();
    after.company = Some("Northstar Labs".to_owned());
    after.notes = Some("Authorization: Bearer super-secret-token-value".to_owned());
    let diffs = compute_contact_field_changes(&c, &after);
    assert!(diffs.iter().any(|d| d.field == "company"));
    let note_diff = diffs
        .iter()
        .find(|d| d.field == "notes")
        .ok_or("expected notes diff")?;
    assert!(
        note_diff
            .new_value
            .as_deref()
            .is_some_and(|v| !v.contains("super-secret-token-value") && v.contains("[REDACTED]"))
    );

    let redacted = redact_secrets("pw=abcd-efgh-ijkl-mnop token=ya29.abcdefghijklmno");
    assert!(!redacted.contains("abcd-efgh-ijkl-mnop"));
    assert!(!redacted.contains("ya29.abcdefghijklmno"));
    Ok(())
}

#[test]
fn dry_run_plan_scoping_and_mass_delete_guard() -> Result<(), Box<dyn std::error::Error>> {
    let now = fixed_now()?;
    let work_group = ContactGroup {
        id: Uuid::new_v4(),
        name: "WorkTeam".to_owned(),
        origin: GroupOrigin::Local,
        provider: GroupProviderKind::All,
        remote_id: None,
        remote_ids: BTreeMap::new(),
        members: Vec::new(),
    };

    let work_acc = AccountConfig {
        id: "google-work".to_owned(),
        name: "Work Google".to_owned(),
        provider: ProviderKind::Google,
        enabled: true,
        sync_direction: SyncDirection::TwoWay,
        auto_sync_minutes: 15,
        account_profile: AccountProfile::Work,
        scoped_groups: vec!["WorkTeam".to_owned()],
        account_email: None,
        last_error: None,
    };

    let mut personal_contact = make_contact("Pat", "Home", "pat@example.net", "");
    personal_contact.profile = ContactProfile::Personal;
    personal_contact.dirty_providers = vec!["google".to_owned()];

    let mut work_contact = make_contact("Morgan", "Work", "morgan@example.com", "");
    work_contact.profile = ContactProfile::Work;
    work_contact.groups = vec![work_group.id];
    work_contact.create_in_providers = vec!["google".to_owned()];

    let deleted_group = DeletedGroupTombstone {
        group_id: Uuid::new_v4().to_string(),
        name: "OldGroup".to_owned(),
        origin: GroupOrigin::Local,
        provider: GroupProviderKind::All,
        remote_ids: BTreeMap::from([("google".to_owned(), "contactGroups/99".to_owned())]),
        deleted_provider_ids: BTreeMap::new(),
        deleted_at: now,
    };

    let plan = compute_dry_run_plan(
        &[personal_contact, work_contact.clone()],
        &[work_group],
        &[],
        &[deleted_group],
        &[work_acc],
    );
    assert_eq!(plan.unsynced_contacts, 1);
    assert_eq!(plan.pending_deleted_groups, 1);
    assert!(
        plan.items
            .iter()
            .any(|item| item.contact_id == work_contact.id.to_string()
                && item.reason == PendingChangeReason::NewLocalContact)
    );

    assert!(check_mass_deletion_guard(MASS_DELETE_THRESHOLD, false).is_ok());
    assert!(matches!(
        check_mass_deletion_guard(MASS_DELETE_THRESHOLD + 1, false),
        Err(CoreError::MassDeletionBlocked { .. })
    ));
    assert!(check_mass_deletion_guard(MASS_DELETE_THRESHOLD + 1, true).is_ok());
    Ok(())
}

#[test]
fn ninety_day_trash_lifecycle() -> Result<(), Box<dyn std::error::Error>> {
    let now = fixed_now()?;
    let old_ts = now - Duration::days(TRASH_RETENTION_DAYS + 5);

    let mut local_only = make_contact("Old", "Local", "old@example.com", "");
    local_only.id = Uuid::new_v4();
    let old_local_tombstone = create_tombstone(&local_only, old_ts);

    let mut pending_remote = make_contact("Old", "Remote", "remote@example.com", "");
    pending_remote
        .source_accounts
        .insert("google".to_owned(), "people/77".to_owned());
    let old_remote_tombstone = create_tombstone(&pending_remote, old_ts);

    let mut recent = make_contact("New", "Entry", "new@example.com", "");
    recent
        .source_accounts
        .insert("m365".to_owned(), "msg-1".to_owned());
    let recent_tombstone = create_tombstone(&recent, now - Duration::days(10));

    let mut tombstones = vec![old_local_tombstone, old_remote_tombstone, recent_tombstone];
    let pruned = prune_expired_trash(&mut tombstones, now);
    // Only old tombstone with no pending remote deletions is pruned.
    assert_eq!(pruned, 1);
    assert_eq!(tombstones.len(), 2);

    let listed = list_trash(&tombstones, now);
    assert_eq!(listed.len(), 1);
    assert_eq!(listed[0].days_remaining, TRASH_RETENTION_DAYS - 10);

    let push_acc = AccountConfig {
        id: "m365".to_owned(),
        name: "M365".to_owned(),
        provider: ProviderKind::M365,
        enabled: true,
        sync_direction: SyncDirection::TwoWay,
        auto_sync_minutes: 15,
        account_profile: AccountProfile::All,
        scoped_groups: Vec::new(),
        account_email: None,
        last_error: None,
    };
    let restored = restore_from_trash(&mut tombstones, recent.id, &[push_acc], &[], now)
        .ok_or("expected recent contact to restore")?;
    assert!(restored.create_in_providers.contains(&"m365".to_owned()));
    assert_eq!(purge_trash(&mut tombstones, None), 1);
    assert!(tombstones.is_empty());
    Ok(())
}

#[test]
fn partitioned_vcf_snapshots_round_trip_and_reject_traversal()
-> Result<(), Box<dyn std::error::Error>> {
    let dir = make_temp_dir("snapshots")?;
    let settings = BackupSettings {
        retention_count: 2,
        auto_backup_before_sync: true,
        backup_dir: dir.clone(),
    };
    let base = fixed_now()?;

    let mut c1 = make_contact("Alice", "One", "alice@example.com", "+14155550101");
    c1.source_accounts
        .insert("icloud".to_owned(), "uid-1".to_owned());
    let c2 = make_contact("Bob", "Two", "bob@example.com", "+14155550102");

    let s1 = create_snapshot(
        BackupProvider::Unified,
        BackupReason::PreSync,
        &[c1.clone(), c2.clone()],
        &settings,
        base,
    )?;
    let _s2 = create_snapshot(
        BackupProvider::Unified,
        BackupReason::PreMerge,
        &[c1.clone()],
        &settings,
        base + Duration::seconds(1),
    )?;
    let s3 = create_snapshot(
        BackupProvider::Unified,
        BackupReason::Manual,
        &[c1.clone(), c2],
        &settings,
        base + Duration::seconds(2),
    )?;

    let listed = list_snapshots(Some(BackupProvider::Unified), &settings)?;
    assert_eq!(listed.len(), 2);
    assert_eq!(listed[0].filename, s3.filename);

    let icloud_snap = create_snapshot(
        BackupProvider::ICloud,
        BackupReason::PreSync,
        &[c1],
        &settings,
        base + Duration::seconds(3),
    )?;
    assert_eq!(icloud_snap.contact_count, 1);

    let restored = load_snapshot_contacts(BackupProvider::Unified, &s3.filename, &settings, base)?;
    assert_eq!(restored.len(), 2);
    assert_ne!(s1.filename, s3.filename);

    assert!(
        load_snapshot_contacts(BackupProvider::Unified, "../escape.vcf", &settings, base).is_err()
    );
    fs::remove_dir_all(&dir)?;
    Ok(())
}

#[test]
fn provider_enum_serde_canonical_names_and_legacy_aliases() -> Result<(), Box<dyn std::error::Error>>
{
    assert_eq!(serde_json::to_string(&ProviderKind::ICloud)?, "\"icloud\"");
    assert_eq!(serde_json::to_string(&ProviderKind::MacOs)?, "\"macos\"");
    assert_eq!(
        serde_json::from_str::<ProviderKind>("\"i_cloud\"")?,
        ProviderKind::ICloud
    );
    assert_eq!(
        serde_json::from_str::<ProviderKind>("\"mac_os\"")?,
        ProviderKind::MacOs
    );
    assert_eq!(
        serde_json::from_str::<ProviderKind>("\"icloud\"")?,
        ProviderKind::ICloud
    );
    assert_eq!(
        serde_json::from_str::<ProviderKind>("\"macos\"")?,
        ProviderKind::MacOs
    );

    assert_eq!(
        serde_json::to_string(&GroupProviderKind::ICloud)?,
        "\"icloud\""
    );
    assert_eq!(
        serde_json::to_string(&GroupProviderKind::MacOs)?,
        "\"macos\""
    );
    assert_eq!(
        serde_json::from_str::<GroupProviderKind>("\"i_cloud\"")?,
        GroupProviderKind::ICloud
    );
    assert_eq!(
        serde_json::from_str::<GroupProviderKind>("\"mac_os\"")?,
        GroupProviderKind::MacOs
    );

    assert_eq!(
        serde_json::to_string(&BackupProvider::ICloud)?,
        "\"icloud\""
    );
    assert_eq!(serde_json::to_string(&BackupProvider::MacOs)?, "\"macos\"");
    assert_eq!(
        serde_json::from_str::<BackupProvider>(" \"i_cloud\" ")?,
        BackupProvider::ICloud
    );
    assert_eq!(
        serde_json::from_str::<BackupProvider>(" \"mac_os\" ")?,
        BackupProvider::MacOs
    );
    Ok(())
}

#[test]
fn snapshot_filters_contacts_by_link_provider_for_account_ids()
-> Result<(), Box<dyn std::error::Error>> {
    let dir = make_temp_dir("snap_account_id")?;
    let settings = BackupSettings {
        retention_count: 5,
        auto_backup_before_sync: true,
        backup_dir: dir.clone(),
    };
    let mut c = make_contact("Morgan", "Lee", "morgan@example.org", "");
    c.links.insert(
        "google-1234abcd".to_owned(),
        ProviderLink {
            provider: ProviderKind::Google,
            remote_id: "people/1".to_owned(),
            etag: Some("e1".to_owned()),
            last_synced_hash: None,
            last_synced_avatar_hash: None,
            last_pushed_photo_hash: None,
            last_pushed_at: None,
            raw_vcard: None,
            read_only: false,
            read_only_reason: None,
            metadata: BTreeMap::new(),
        },
    );
    let snap = create_snapshot(
        BackupProvider::Google,
        BackupReason::Manual,
        &[c],
        &settings,
        fixed_now()?,
    )?;
    assert_eq!(snap.contact_count, 1);
    fs::remove_dir_all(&dir)?;
    Ok(())
}

#[test]
fn unicode_dedupe_e164_merge_notes_and_fresh_snapshot() -> Result<(), Box<dyn std::error::Error>> {
    // Unicode international names stay intact during dedup clustering.
    let u1 = make_contact("Lukas", "Müller", "", "");
    let u2 = make_contact("Lukas", "Müller", "", "");
    let clusters = find_duplicates(&[u1, u2], &IgnoredPairs::default());
    assert_eq!(clusters.len(), 1);

    // 3-way exact bucket: ignoring (A, B) still links (B, C).
    let a = make_contact("Alpha", "One", "shared@example.org", "");
    let b = make_contact("Beta", "Two", "shared@example.org", "");
    let c = make_contact("Gamma", "Three", "shared@example.org", "");
    let mut ignored = IgnoredPairs::default();
    ignored.ignore_pair(a.id, b.id);
    let tri_clusters = find_duplicates(&[a, b.clone(), c.clone()], &ignored);
    assert_eq!(tri_clusters.len(), 1);
    assert!(tri_clusters[0].contacts.contains(&b.id));
    assert!(tri_clusters[0].contacts.contains(&c.id));

    // Phone merge deduplicates equivalent E.164 and local formats.
    let p1 = make_contact("Pat", "Kim", "", "+1 415-555-0199");
    let p2 = make_contact("Pat", "Kim", "", "(415) 555-0199");
    let merged = merge_contacts(&[p1, p2], None, None, fixed_now()?)?;
    assert_eq!(merged.merged.phones.len(), 1);

    // Notes trimming preserves non-matching Title: line.
    let kept = normalize_contact_notes(
        Some("Title: Project Roadmap\nFollow up"),
        Some("Acme"),
        Some("VP"),
    );
    assert_eq!(kept.as_deref(), Some("Title: Project Roadmap\nFollow up"));

    // Snapshot ignores stale raw_vcard and reflects updated canonical fields.
    let dir = make_temp_dir("fresh_snap")?;
    let settings = BackupSettings {
        retention_count: 5,
        auto_backup_before_sync: true,
        backup_dir: dir.clone(),
    };
    let mut edited = make_contact("Fresh", "Name", "fresh@example.org", "");
    edited.raw_vcard = Some("BEGIN:VCARD\nVERSION:3.0\nFN:Stale Name\nEND:VCARD\n".to_owned());
    let snap = create_snapshot(
        BackupProvider::Unified,
        BackupReason::Manual,
        &[edited],
        &settings,
        fixed_now()?,
    )?;
    let content = fs::read_to_string(&snap.path)?;
    assert!(content.contains("Fresh Name"));
    assert!(!content.contains("Stale Name"));
    fs::remove_dir_all(&dir)?;
    Ok(())
}
