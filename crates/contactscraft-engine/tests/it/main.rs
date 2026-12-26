use std::fs;
use std::path::PathBuf;
use std::time::{SystemTime, UNIX_EPOCH};

use contactscraft_core::{
    AccountConfig, CanonicalContact, EmailEntry, HygieneIssueType, ProviderKind,
};
use contactscraft_engine::{
    AutomationRoots, Command, CommandOutput, Engine, EngineError, ExportFormat,
    InMemoryCredentialStore, MAX_ACCOUNTS_PER_PROVIDER,
};
use uuid::Uuid;

fn make_temp_dir(label: &str) -> Result<PathBuf, Box<dyn std::error::Error>> {
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos();
    let dir = std::env::temp_dir().join(format!(
        "contactscraft_engine_it_{label}_{}_{nanos}",
        std::process::id()
    ));
    fs::create_dir_all(&dir)?;
    Ok(dir)
}

fn fixture_path(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../tests/fixtures")
        .join(name)
}

#[test]
fn health_and_automation_roots_sandbox() -> Result<(), Box<dyn std::error::Error>> {
    let base = make_temp_dir("roots")?;
    let read_dir = base.join("read");
    let write_dir = base.join("write");
    let outside_dir = base.join("outside");
    fs::create_dir_all(&read_dir)?;
    fs::create_dir_all(&write_dir)?;
    fs::create_dir_all(&outside_dir)?;

    let allowed_read = read_dir.join("sample.vcf");
    let forbidden_read = outside_dir.join("secret.vcf");
    fs::write(&allowed_read, "BEGIN:VCARD\nEND:VCARD\n")?;
    fs::write(&forbidden_read, "BEGIN:VCARD\nEND:VCARD\n")?;

    let roots = AutomationRoots::new(&read_dir, &write_dir)?;
    assert!(
        roots
            .check_read_path(&allowed_read)?
            .starts_with(roots.read_root())
    );
    assert!(matches!(
        roots.check_read_path(&forbidden_read),
        Err(EngineError::PathOutsideRoot { access: "read", .. })
    ));
    assert!(matches!(
        roots.check_write_path(&write_dir.join("../outside/escape.csv")),
        Err(EngineError::PathOutsideRoot {
            access: "write",
            ..
        })
    ));

    let mut engine = Engine::with_automation_roots(roots);
    let CommandOutput::Health(report) = engine.dispatch(Command::Health)? else {
        return Err("expected health report".into());
    };
    assert_eq!(report.app, "ContactsCraft");
    assert_eq!(report.v1_providers.len(), 3);

    fs::remove_dir_all(&base)?;
    Ok(())
}

#[test]
fn sqlite_round_trip_trash_hygiene_and_account_cap() -> Result<(), Box<dyn std::error::Error>> {
    let base = make_temp_dir("sqlite")?;
    let db_path = base.join("hub.db");
    let backup_dir = base.join("backups");

    let created_id = {
        let mut engine = Engine::open(
            &db_path,
            backup_dir.clone(),
            None,
            Box::new(InMemoryCredentialStore::default()),
        )?;

        let c = CanonicalContact {
            id: Uuid::new_v4(),
            first_name: "Taylor".to_owned(),
            last_name: "Smith".to_owned(),
            emails: vec![
                EmailEntry {
                    label: "Work".to_owned(),
                    email: "taylor@example.com".to_owned(),
                },
                EmailEntry {
                    label: "Other".to_owned(),
                    email: "TAYLOR@example.com".to_owned(),
                },
            ],
            ..CanonicalContact::default()
        };
        let CommandOutput::Contact(saved) = engine.dispatch(Command::CreateContact {
            contact: Box::new(c),
        })?
        else {
            return Err("expected contact output".into());
        };
        let id = saved.id;

        // Hygiene fix removes duplicate email.
        let CommandOutput::HygieneApplied { changed, .. } =
            engine.dispatch(Command::ApplyHygieneFix {
                contact_id: id,
                issue_type: HygieneIssueType::DuplicateFields,
            })?
        else {
            return Err("expected hygiene output".into());
        };
        assert!(changed);

        // Enforce soft cap of 5 accounts per cloud provider.
        for i in 0..MAX_ACCOUNTS_PER_PROVIDER {
            engine.dispatch(Command::AddAccount {
                account: AccountConfig {
                    id: format!("g-{i}"),
                    name: format!("Google {i}"),
                    provider: ProviderKind::Google,
                    enabled: true,
                    sync_direction: contactscraft_core::SyncDirection::TwoWay,
                    auto_sync_minutes: 15,
                    account_profile: contactscraft_core::AccountProfile::All,
                    scoped_groups: Vec::new(),
                    account_email: None,
                    last_error: None,
                },
            })?;
        }
        assert!(matches!(
            engine.dispatch(Command::AddAccount {
                account: AccountConfig {
                    id: "g-overflow".to_owned(),
                    name: "Overflow".to_owned(),
                    provider: ProviderKind::Google,
                    enabled: true,
                    sync_direction: contactscraft_core::SyncDirection::TwoWay,
                    auto_sync_minutes: 15,
                    account_profile: contactscraft_core::AccountProfile::All,
                    scoped_groups: Vec::new(),
                    account_email: None,
                    last_error: None,
                },
            }),
            Err(EngineError::Validation(_))
        ));

        id
    };

    // Reopen from disk and verify persistence + 90-day Trash lifecycle.
    let mut reopened = Engine::open(
        &db_path,
        backup_dir,
        None,
        Box::new(InMemoryCredentialStore::default()),
    )?;
    let CommandOutput::Contact(found) =
        reopened.dispatch(Command::GetContact { id: created_id })?
    else {
        return Err("expected persisted contact".into());
    };
    assert_eq!(found.emails.len(), 1);

    reopened.dispatch(Command::DeleteContact { id: created_id })?;
    let CommandOutput::Trash { items } = reopened.dispatch(Command::ListTrash)? else {
        return Err("expected trash list".into());
    };
    assert_eq!(items.len(), 1);
    reopened.dispatch(Command::RestoreTrash {
        contact_id: created_id,
    })?;
    assert!(
        reopened
            .dispatch(Command::GetContact { id: created_id })
            .is_ok()
    );

    fs::remove_dir_all(&base)?;
    Ok(())
}

#[test]
fn sandboxed_import_linkedin_csv_and_export() -> Result<(), Box<dyn std::error::Error>> {
    let base = make_temp_dir("io")?;
    let read_dir = base.join("read");
    let write_dir = base.join("write");
    fs::create_dir_all(&read_dir)?;
    fs::create_dir_all(&write_dir)?;

    let in_csv = read_dir.join("linkedin.csv");
    fs::copy(fixture_path("sample_linkedin_connections.csv"), &in_csv)?;

    let roots = AutomationRoots::new(&read_dir, &write_dir)?;
    let mut engine = Engine::open(
        &base.join("hub.db"),
        base.join("backups"),
        Some(roots),
        Box::new(InMemoryCredentialStore::default()),
    )?;

    let CommandOutput::Imported(imp) = engine.dispatch(Command::ImportFile { path: in_csv })?
    else {
        return Err("expected import report".into());
    };
    assert_eq!(imp.imported, 3);

    // Export inside write root succeeds; outside fails.
    let out_vcf = write_dir.join("out.vcf");
    let CommandOutput::Exported(exp) = engine.dispatch(Command::ExportFile {
        path: out_vcf.clone(),
        format: ExportFormat::Vcf,
    })?
    else {
        return Err("expected export report".into());
    };
    assert_eq!(exp.exported, 3);
    assert!(out_vcf.is_file());

    assert!(matches!(
        engine.dispatch(Command::ExportFile {
            path: base.join("outside.csv"),
            format: ExportFormat::Csv,
        }),
        Err(EngineError::PathOutsideRoot {
            access: "write",
            ..
        })
    ));

    fs::remove_dir_all(&base)?;
    Ok(())
}

#[test]
fn save_account_credentials_and_status_are_redacted() -> Result<(), Box<dyn std::error::Error>> {
    let mut engine = Engine::new();
    let secret = "fake-app-password-should-not-appear-in-log";

    engine.dispatch(Command::AddAccount {
        account: AccountConfig {
            id: "icloud-test".to_owned(),
            name: "Test iCloud".to_owned(),
            provider: ProviderKind::ICloud,
            enabled: true,
            sync_direction: contactscraft_core::SyncDirection::TwoWay,
            auto_sync_minutes: 15,
            account_profile: contactscraft_core::AccountProfile::Personal,
            scoped_groups: Vec::new(),
            account_email: None,
            last_error: None,
        },
    })?;

    assert!(matches!(
        engine.dispatch(Command::SaveAccountCredentials {
            account_id: "missing-account".to_owned(),
            credentials: contactscraft_engine::ProviderCredentials::LocalOs,
        }),
        Err(EngineError::NotFound(_))
    ));

    let CommandOutput::CredentialsSaved { account_id } =
        engine.dispatch(Command::SaveAccountCredentials {
            account_id: "icloud-test".to_owned(),
            credentials: contactscraft_engine::ProviderCredentials::AppPassword {
                apple_id: "synthetic@example.com".to_owned(),
                app_password: secret.to_owned(),
            },
        })?
    else {
        return Err("expected CredentialsSaved output".into());
    };
    assert_eq!(account_id, "icloud-test");

    let CommandOutput::CredentialStatuses { account_ids } =
        engine.dispatch(Command::ListCredentialStatuses)?
    else {
        return Err("expected CredentialStatuses output".into());
    };
    assert_eq!(account_ids, vec!["icloud-test".to_owned()]);

    let CommandOutput::Activity { events } =
        engine.dispatch(Command::ListActivity { limit: Some(10) })?
    else {
        return Err("expected Activity output".into());
    };
    assert!(!events.is_empty());
    assert!(events.iter().all(|e| !e.detail.contains(secret)));
    Ok(())
}

#[test]
fn dual_engine_reload_and_no_stale_overwrite() -> Result<(), Box<dyn std::error::Error>> {
    let base = make_temp_dir("dual_engine")?;
    let db_path = base.join("hub.db");
    let backup_dir = base.join("backups");

    let mut ui_engine = Engine::open(
        &db_path,
        backup_dir.clone(),
        None,
        Box::new(InMemoryCredentialStore::default()),
    )?;
    let mut bg_engine = Engine::open(
        &db_path,
        backup_dir,
        None,
        Box::new(InMemoryCredentialStore::default()),
    )?;

    let bg_contact = CanonicalContact {
        id: Uuid::new_v4(),
        first_name: "FromBackground".to_owned(),
        last_name: "Sync".to_owned(),
        ..CanonicalContact::default()
    };
    bg_engine.dispatch(Command::CreateContact {
        contact: Box::new(bg_contact.clone()),
    })?;

    // UI engine detects external DB commit automatically via PRAGMA data_version.
    let ui_contact = CanonicalContact {
        id: Uuid::new_v4(),
        first_name: "FromUi".to_owned(),
        last_name: "Edit".to_owned(),
        ..CanonicalContact::default()
    };
    ui_engine.dispatch(Command::CreateContact {
        contact: Box::new(ui_contact.clone()),
    })?;

    let CommandOutput::Contacts { contacts } = bg_engine.dispatch(Command::ListContacts {
        query: None,
        group_id: None,
        profile: None,
    })?
    else {
        return Err("expected contacts list".into());
    };
    assert_eq!(contacts.len(), 2);
    assert!(contacts.iter().any(|c| c.id == bg_contact.id));
    assert!(contacts.iter().any(|c| c.id == ui_contact.id));

    fs::remove_dir_all(&base)?;
    Ok(())
}

#[test]
fn sandbox_rejects_dangling_symlink_and_allows_nested_write_dir()
-> Result<(), Box<dyn std::error::Error>> {
    let base = make_temp_dir("sandbox_nested")?;
    let read_dir = base.join("read");
    let write_dir = base.join("write");
    let outside_dir = base.join("outside");
    fs::create_dir_all(&read_dir)?;
    fs::create_dir_all(&write_dir)?;
    fs::create_dir_all(&outside_dir)?;

    let roots = AutomationRoots::new(&read_dir, &write_dir)?;
    let nested = write_dir.join("deep/sub/dir/export.vcf");
    let checked = roots.check_write_path(&nested)?;
    assert!(checked.starts_with(roots.write_root()));

    #[cfg(unix)]
    {
        let dangling = write_dir.join("escape.vcf");
        std::os::unix::fs::symlink(outside_dir.join("never_existed.vcf"), &dangling)?;
        assert!(matches!(
            roots.check_write_path(&dangling),
            Err(EngineError::PathOutsideRoot {
                access: "write",
                ..
            })
        ));
    }

    fs::remove_dir_all(&base)?;
    Ok(())
}

#[test]
fn file_credential_store_concurrent_writes_and_owner_only_mode()
-> Result<(), Box<dyn std::error::Error>> {
    use contactscraft_engine::{CredentialStore, FileCredentialStore};

    let base = make_temp_dir("creds_concurrent")?;
    let cred_path = base.join("credentials.json");

    let mut handles = Vec::new();
    for i in 0..8 {
        let p = cred_path.clone();
        handles.push(std::thread::spawn(move || -> Result<(), EngineError> {
            let mut store = FileCredentialStore::new(p);
            store.set(
                &format!("acct-{i}"),
                contactscraft_engine::ProviderCredentials::AppPassword {
                    apple_id: format!("u{i}@example.com"),
                    app_password: format!("pw-{i}"),
                },
            )
        }));
    }
    for h in handles {
        h.join().map_err(|_| "thread panicked")??;
    }

    let verifier = FileCredentialStore::new(cred_path.clone());
    let all = verifier.load_all()?;
    assert_eq!(all.len(), 8);

    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = fs::metadata(&cred_path)?.permissions().mode() & 0o777;
        assert_eq!(mode, 0o600);
    }

    fs::remove_dir_all(&base)?;
    Ok(())
}

#[test]
fn sync_lease_blocks_concurrent_sync_across_engines() -> Result<(), Box<dyn std::error::Error>> {
    let base = make_temp_dir("sync_lease")?;
    let db_path = base.join("hub.db");
    let mut store_a = contactscraft_engine::HubStore::open(&db_path)?;
    let mut store_b = contactscraft_engine::HubStore::open(&db_path)?;
    let now = chrono::Utc::now();

    assert!(store_a.try_acquire_sync_lease("owner-a", now, 900)?);
    assert!(!store_b.try_acquire_sync_lease("owner-b", now, 900)?);
    store_a.release_sync_lease("owner-a")?;
    assert!(store_b.try_acquire_sync_lease("owner-b", now, 900)?);
    store_b.release_sync_lease("owner-b")?;

    fs::remove_dir_all(&base)?;
    Ok(())
}

#[test]
fn engine_rejects_duplicate_account_syncs_groups_and_bumps_hygiene_timestamp()
-> Result<(), Box<dyn std::error::Error>> {
    let mut engine = Engine::new();
    let acc = AccountConfig {
        id: "dup-acc".to_owned(),
        name: "First".to_owned(),
        provider: ProviderKind::Google,
        enabled: true,
        sync_direction: contactscraft_core::SyncDirection::TwoWay,
        auto_sync_minutes: 15,
        account_profile: contactscraft_core::AccountProfile::All,
        scoped_groups: Vec::new(),
        account_email: None,
        last_error: None,
    };
    engine.dispatch(Command::AddAccount {
        account: acc.clone(),
    })?;
    assert!(matches!(
        engine.dispatch(Command::AddAccount { account: acc }),
        Err(EngineError::Validation(_))
    ));

    let CommandOutput::Contact(c) = engine.dispatch(Command::CreateContact {
        contact: Box::new(CanonicalContact {
            id: Uuid::new_v4(),
            first_name: "Group".to_owned(),
            last_name: "Member".to_owned(),
            emails: vec![
                EmailEntry {
                    label: "Work".to_owned(),
                    email: "gm@example.org".to_owned(),
                },
                EmailEntry {
                    label: "Other".to_owned(),
                    email: "GM@example.org".to_owned(),
                },
            ],
            ..CanonicalContact::default()
        }),
    })?
    else {
        return Err("expected contact".into());
    };
    let cid = c.id;
    let CommandOutput::Group(g) = engine.dispatch(Command::CreateGroup {
        name: "Friends".to_owned(),
        provider: contactscraft_core::GroupProviderKind::All,
        member_ids: vec![cid],
    })?
    else {
        return Err("expected group".into());
    };
    assert_eq!(g.members, vec![cid]);

    // Hygiene fix bumps updated_at.
    engine.dispatch(Command::ApplyHygieneFix {
        contact_id: cid,
        issue_type: HygieneIssueType::DuplicateFields,
    })?;
    let CommandOutput::Contact(after_hyg) = engine.dispatch(Command::GetContact { id: cid })?
    else {
        return Err("expected contact".into());
    };
    assert!(after_hyg.updated_at.is_some());

    // Deleting contact keeps group.members synchronized.
    engine.dispatch(Command::DeleteContact { id: cid })?;
    let CommandOutput::Groups { groups } = engine.dispatch(Command::ListGroups)? else {
        return Err("expected groups".into());
    };
    assert!(groups[0].members.is_empty());
    Ok(())
}

#[test]
fn set_contact_avatar_hashes_clears_raw_vcard_and_removes_cleanly()
-> Result<(), Box<dyn std::error::Error>> {
    let mut engine = Engine::new();
    let CommandOutput::Contact(created) = engine.dispatch(Command::CreateContact {
        contact: Box::new(CanonicalContact {
            id: Uuid::new_v4(),
            first_name: "Ada".to_owned(),
            last_name: "Photo".to_owned(),
            raw_vcard: Some("BEGIN:VCARD\r\nFN:Ada Photo\r\nEND:VCARD\r\n".to_owned()),
            ..CanonicalContact::default()
        }),
    })?
    else {
        return Err("expected contact".into());
    };
    let raw = b"fake-synthetic-png-bytes".to_vec();
    let CommandOutput::Contact(updated) = engine.dispatch(Command::SetContactAvatar {
        contact_id: created.id,
        bytes: Some(raw.clone()),
    })?
    else {
        return Err("expected updated contact".into());
    };
    assert_eq!(updated.avatar_bytes.as_deref(), Some(raw.as_slice()));
    assert_eq!(
        updated.avatar_hash.as_deref(),
        Some(contactscraft_core::compute_avatar_hash(&raw).as_str())
    );
    assert!(updated.raw_vcard.is_none());

    let CommandOutput::Contact(cleared) = engine.dispatch(Command::SetContactAvatar {
        contact_id: created.id,
        bytes: None,
    })?
    else {
        return Err("expected cleared contact".into());
    };
    assert!(cleared.avatar_bytes.is_none());
    assert!(cleared.avatar_hash.is_none());
    Ok(())
}

#[test]
fn bulk_delete_enforces_mass_deletion_guard_unless_forced() -> Result<(), Box<dyn std::error::Error>>
{
    let mut engine = Engine::new();
    let mut ids = Vec::new();
    for i in 0..26 {
        let CommandOutput::Contact(c) = engine.dispatch(Command::CreateContact {
            contact: Box::new(CanonicalContact {
                id: Uuid::new_v4(),
                first_name: format!("Bulk{i}"),
                last_name: "User".to_owned(),
                ..CanonicalContact::default()
            }),
        })?
        else {
            return Err("expected contact".into());
        };
        ids.push(c.id);
    }

    // > 25 without force must be blocked.
    let blocked = engine.dispatch(Command::BulkDeleteContacts {
        contact_ids: ids.clone(),
        force: false,
    });
    assert!(matches!(
        blocked,
        Err(EngineError::Core(
            contactscraft_core::CoreError::MassDeletionBlocked {
                planned: 26,
                threshold: 25
            }
        ))
    ));

    // With force = true, all 26 move to Trash.
    let CommandOutput::BulkDeleted { deleted_count, .. } =
        engine.dispatch(Command::BulkDeleteContacts {
            contact_ids: ids,
            force: true,
        })?
    else {
        return Err("expected bulk deleted".into());
    };
    assert_eq!(deleted_count, 26);

    let CommandOutput::Trash { items } = engine.dispatch(Command::ListTrash)? else {
        return Err("expected trash".into());
    };
    assert_eq!(items.len(), 26);
    Ok(())
}

#[test]
fn app_prefs_store_round_trips_via_craft_settings() -> Result<(), Box<dyn std::error::Error>> {
    let dir = make_temp_dir("app_prefs")?;
    {
        let mut store = contactscraft_engine::open_prefs_store(
            contactscraft_engine::SettingsLocation::Dir(dir.clone()),
        );
        store.update(|p| {
            p.theme = "dark".to_owned();
            p.density = "compact".to_owned();
            p.name_format = "last_first".to_owned();
            p.visible_columns = vec!["name".to_owned(), "email".to_owned()];
        });
        store.flush()?;
    }

    let reloaded = contactscraft_engine::open_prefs_store(
        contactscraft_engine::SettingsLocation::Dir(dir.clone()),
    );
    assert_eq!(reloaded.get().theme, "dark");
    assert_eq!(reloaded.get().density, "compact");
    assert_eq!(reloaded.get().name_format, "last_first");
    assert_eq!(reloaded.get().visible_columns, vec!["name", "email"]);

    fs::remove_dir_all(&dir)?;
    Ok(())
}

#[test]
fn rejects_duplicate_account_connections() -> Result<(), Box<dyn std::error::Error>> {
    let mut engine = Engine::new();
    let make_acc = |id: &str, name: &str, provider: ProviderKind| AccountConfig {
        id: id.to_owned(),
        name: name.to_owned(),
        provider,
        enabled: true,
        sync_direction: contactscraft_core::SyncDirection::TwoWay,
        auto_sync_minutes: 15,
        account_profile: contactscraft_core::AccountProfile::All,
        scoped_groups: Vec::new(),
        account_email: None,
        last_error: None,
    };

    // Only one Local macOS Contacts source is allowed.
    engine.dispatch(Command::AddAccount {
        account: make_acc("macos-1", "Local macOS Contacts", ProviderKind::MacOs),
    })?;
    assert!(matches!(
        engine.dispatch(Command::AddAccount {
            account: make_acc("macos-2", "Second Mac", ProviderKind::MacOs),
        }),
        Err(EngineError::Validation(_))
    ));

    // Same provider + same name (case/whitespace-insensitive) is rejected.
    engine.dispatch(Command::AddAccount {
        account: make_acc("icloud-1", "Personal iCloud", ProviderKind::ICloud),
    })?;
    assert!(matches!(
        engine.dispatch(Command::AddAccount {
            account: make_acc("icloud-2", "  personal icloud  ", ProviderKind::ICloud),
        }),
        Err(EngineError::Validation(_))
    ));

    // Distinct name on same provider is allowed, unless credentials reuse the same Apple ID.
    engine.dispatch(Command::AddAccount {
        account: make_acc("icloud-2", "Work iCloud", ProviderKind::ICloud),
    })?;
    engine.dispatch(Command::SaveAccountCredentials {
        account_id: "icloud-1".to_owned(),
        credentials: contactscraft_engine::ProviderCredentials::AppPassword {
            apple_id: "alex@example.com".to_owned(),
            app_password: "aaaa-bbbb-cccc-dddd".to_owned(),
        },
    })?;
    assert!(matches!(
        engine.dispatch(Command::SaveAccountCredentials {
            account_id: "icloud-2".to_owned(),
            credentials: contactscraft_engine::ProviderCredentials::AppPassword {
                apple_id: "ALEX@example.com".to_owned(),
                app_password: "eeee-ffff-gggg-hhhh".to_owned(),
            },
        }),
        Err(EngineError::Validation(_))
    ));

    // Renaming an account to collide with another same-provider account is rejected.
    assert!(matches!(
        engine.dispatch(Command::UpdateAccount {
            account: make_acc("icloud-2", "Personal iCloud", ProviderKind::ICloud),
        }),
        Err(EngineError::Validation(_))
    ));

    // Same name on a different provider is allowed.
    engine.dispatch(Command::AddAccount {
        account: make_acc("google-1", "Personal iCloud", ProviderKind::Google),
    })?;
    Ok(())
}

#[test]
fn linkedin_csv_import_preserves_fields_and_deduplicates_reimport()
-> Result<(), Box<dyn std::error::Error>> {
    let base = make_temp_dir("linkedin_reimport")?;
    let read_dir = base.join("read");
    let write_dir = base.join("write");
    fs::create_dir_all(&read_dir)?;
    fs::create_dir_all(&write_dir)?;

    let in_csv = read_dir.join("Connections.csv");
    fs::copy(fixture_path("sample_linkedin_connections.csv"), &in_csv)?;

    let roots = AutomationRoots::new(&read_dir, &write_dir)?;
    let mut engine = Engine::open(
        &base.join("hub.db"),
        base.join("backups"),
        Some(roots),
        Box::new(InMemoryCredentialStore::default()),
    )?;

    let CommandOutput::Imported(first) = engine.dispatch(Command::ImportFile {
        path: in_csv.clone(),
    })?
    else {
        return Err("expected first import report".into());
    };
    assert_eq!(first.imported, 3);
    assert_eq!(first.skipped, 0);

    let CommandOutput::Contacts { contacts } = engine.dispatch(Command::ListContacts {
        query: None,
        group_id: None,
        profile: None,
    })?
    else {
        return Err("expected contacts list".into());
    };
    assert_eq!(contacts.len(), 3);

    let elena = contacts
        .iter()
        .find(|c| c.first_name == "Elena" && c.last_name == "Rostova")
        .ok_or("missing Elena Rostova")?;
    assert_eq!(elena.company.as_deref(), Some("Northstar Systems"));
    assert_eq!(elena.title.as_deref(), Some("VP of Product"));
    assert_eq!(elena.emails[0].email, "elena.rostova@northstar.io");
    assert!(
        elena
            .notes
            .as_deref()
            .is_some_and(|n| n.contains("https://www.linkedin.com/in/elena-rostova-example"))
    );

    let priya = contacts
        .iter()
        .find(|c| c.first_name == "Priya" && c.last_name == "Nair")
        .ok_or("missing Priya Nair")?;
    assert_eq!(priya.company.as_deref(), Some("Kestrel AI"));
    assert!(priya.emails.is_empty());

    // Re-importing the exact same Connections.csv skips all 3 duplicates.
    let CommandOutput::Imported(second) = engine.dispatch(Command::ImportFile { path: in_csv })?
    else {
        return Err("expected second import report".into());
    };
    assert_eq!(second.imported, 0);
    assert_eq!(second.skipped, 3);

    let CommandOutput::Contacts { contacts: after } = engine.dispatch(Command::ListContacts {
        query: None,
        group_id: None,
        profile: None,
    })?
    else {
        return Err("expected contacts list after reimport".into());
    };
    assert_eq!(after.len(), 3);

    fs::remove_dir_all(&base)?;
    Ok(())
}

#[test]
fn merge_overrides_tombstone_bulk_update_and_empty_stub_trash()
-> Result<(), Box<dyn std::error::Error>> {
    use std::collections::BTreeMap;

    let base = make_temp_dir("merge_bulk_stub")?;
    let mut engine = Engine::open(
        &base.join("hub.db"),
        base.join("backups"),
        None,
        Box::new(InMemoryCredentialStore::default()),
    )?;

    let mut links_a = BTreeMap::new();
    links_a.insert(
        "google-main".to_owned(),
        contactscraft_core::ProviderLink {
            provider: ProviderKind::Google,
            remote_id: "people/keep-a".to_owned(),
            etag: Some("etag-a".to_owned()),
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
    let mut links_b = BTreeMap::new();
    links_b.insert(
        "google-main".to_owned(),
        contactscraft_core::ProviderLink {
            provider: ProviderKind::Google,
            remote_id: "people/dup-b".to_owned(),
            etag: Some("etag-b".to_owned()),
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

    let CommandOutput::Contact(a) = engine.dispatch(Command::CreateContact {
        contact: Box::new(CanonicalContact {
            id: Uuid::new_v4(),
            first_name: "Jordan".to_owned(),
            last_name: "Lake".to_owned(),
            company: Some("Alpha Co".to_owned()),
            emails: vec![EmailEntry {
                label: "Work".to_owned(),
                email: "jordan@example.org".to_owned(),
            }],
            links: links_a,
            ..CanonicalContact::default()
        }),
    })?
    else {
        return Err("expected contact a".into());
    };
    let CommandOutput::Contact(b) = engine.dispatch(Command::CreateContact {
        contact: Box::new(CanonicalContact {
            id: Uuid::new_v4(),
            first_name: "Jordan".to_owned(),
            last_name: "Lake".to_owned(),
            company: Some("Beta Labs".to_owned()),
            title: Some("Lead".to_owned()),
            emails: vec![EmailEntry {
                label: "Work".to_owned(),
                email: "jordan@example.org".to_owned(),
            }],
            links: links_b,
            ..CanonicalContact::default()
        }),
    })?
    else {
        return Err("expected contact b".into());
    };

    // Merge with field-picker override choosing Beta Labs as company.
    let overrides = contactscraft_core::MergeFieldOverrides {
        first_name: None,
        last_name: None,
        nick_name: None,
        company: Some("Beta Labs".to_owned()),
        title: None,
        notes: None,
        profile: None,
        avatar_owner_id: None,
    };
    // Verify merge_contacts queues a remote deletion tombstone for dropped duplicate remote ID.
    let direct_outcome = contactscraft_core::merge_contacts(
        &[*a.clone(), *b.clone()],
        Some(a.id),
        Some(&overrides),
        chrono::Utc::now(),
    )?;
    assert!(direct_outcome.remote_deletion_tombstones.iter().any(|t| {
        t.provider_ids
            .get("google-main")
            .is_some_and(|v| v == "people/dup-b")
    }));

    let CommandOutput::Contact(merged) = engine.dispatch(Command::MergeContacts {
        contact_ids: vec![a.id, b.id],
        primary_id: Some(a.id),
        overrides: Some(overrides),
    })?
    else {
        return Err("expected merged contact".into());
    };
    assert_eq!(merged.company.as_deref(), Some("Beta Labs"));
    assert_eq!(merged.title.as_deref(), Some("Lead"));

    // Dropped remote ID is queued as a tombstone in 90-day Trash.
    let CommandOutput::Trash { items } = engine.dispatch(Command::ListTrash)? else {
        return Err("expected trash list".into());
    };
    assert!(
        items.iter().any(|t| t.contact_id == b.id.to_string()),
        "expected tombstone for dropped contact b in trash"
    );

    // Bulk update updates company, pinned, and group membership.
    let CommandOutput::Group(grp) = engine.dispatch(Command::CreateGroup {
        name: "VIPs".to_owned(),
        provider: contactscraft_core::GroupProviderKind::All,
        member_ids: Vec::new(),
    })?
    else {
        return Err("expected created group".into());
    };
    let CommandOutput::BulkUpdated { updated_count } =
        engine.dispatch(Command::BulkUpdateContacts {
            contact_ids: vec![merged.id],
            company: Some("Gamma Corp".to_owned()),
            title: None,
            profile: Some(contactscraft_core::ContactProfile::Work),
            pinned: Some(true),
            add_group_ids: vec![grp.id],
            remove_group_ids: Vec::new(),
            clear_notes: false,
        })?
    else {
        return Err("expected bulk update".into());
    };
    assert_eq!(updated_count, 1);

    let CommandOutput::Contact(reloaded) =
        engine.dispatch(Command::GetContact { id: merged.id })?
    else {
        return Err("expected reloaded contact".into());
    };
    assert_eq!(reloaded.company.as_deref(), Some("Gamma Corp"));
    assert_eq!(reloaded.profile, contactscraft_core::ContactProfile::Work);
    assert!(reloaded.pinned);
    assert!(reloaded.groups.contains(&grp.id));

    // Empty stub hygiene fix sends the stub to 90-day Trash.
    let CommandOutput::Contact(stub) = engine.dispatch(Command::CreateContact {
        contact: Box::new(CanonicalContact {
            id: Uuid::new_v4(),
            ..CanonicalContact::default()
        }),
    })?
    else {
        return Err("expected stub contact".into());
    };
    let CommandOutput::HygieneApplied {
        changed,
        deleted_to_trash,
    } = engine.dispatch(Command::ApplyHygieneFix {
        contact_id: stub.id,
        issue_type: HygieneIssueType::EmptyStub,
    })?
    else {
        return Err("expected hygiene applied".into());
    };
    assert!(changed);
    assert!(deleted_to_trash);
    assert!(
        engine
            .dispatch(Command::GetContact { id: stub.id })
            .is_err()
    );

    fs::remove_dir_all(&base)?;
    Ok(())
}

#[tokio::test]
async fn initial_sync_from_empty_hub_creates_automatic_backup_and_friendly_cred_error()
-> Result<(), Box<dyn std::error::Error>> {
    use contactscraft_sync::{
        BoxFuture, ProviderClient, ProviderCredentials, PullResult, PushResult,
        RemoteContactRecord, SyncError,
    };
    use std::sync::Arc;

    struct OnePullConnector;
    impl ProviderClient for OnePullConnector {
        fn provider(&self) -> ProviderKind {
            ProviderKind::Google
        }
        fn pull<'a>(
            &'a self,
            _creds: &'a ProviderCredentials,
            _sync_token: Option<&'a str>,
        ) -> BoxFuture<'a, Result<PullResult, SyncError>> {
            Box::pin(async {
                Ok(PullResult {
                    records: vec![RemoteContactRecord {
                        provider: Some(ProviderKind::Google),
                        remote_id: "people/init-1".to_owned(),
                        etag: Some("e1".to_owned()),
                        first_name: "Initial".to_owned(),
                        last_name: "Pull".to_owned(),
                        ..RemoteContactRecord::default()
                    }],
                    ..PullResult::default()
                })
            })
        }
        fn push<'a>(
            &'a self,
            _creds: &'a ProviderCredentials,
            _contact: &'a CanonicalContact,
            _existing_link: Option<&'a contactscraft_core::ProviderLink>,
            _existing_remote: &'a [RemoteContactRecord],
            _group_names: &'a [String],
        ) -> BoxFuture<'a, Result<PushResult, SyncError>> {
            Box::pin(async {
                Ok(PushResult {
                    remote_id: "people/init-1".to_owned(),
                    etag: Some("e2".to_owned()),
                    raw_vcard: None,
                    conflict: false,
                    synced_avatar_hash: None,
                    skipped: false,
                    skip_reason: None,
                    metadata: std::collections::BTreeMap::new(),
                })
            })
        }
        fn delete_contact<'a>(
            &'a self,
            _creds: &'a ProviderCredentials,
            _remote_id: &'a str,
        ) -> BoxFuture<'a, Result<bool, SyncError>> {
            Box::pin(async { Ok(true) })
        }
    }

    let base = make_temp_dir("initial_backup")?;
    let mut engine = Engine::open(
        &base.join("hub.db"),
        base.join("backups"),
        None,
        Box::new(InMemoryCredentialStore::default()),
    )?;
    engine.dispatch(Command::AddAccount {
        account: AccountConfig {
            id: "google-init".to_owned(),
            name: "Google Init".to_owned(),
            provider: ProviderKind::Google,
            enabled: true,
            sync_direction: contactscraft_core::SyncDirection::PullOnly,
            auto_sync_minutes: 15,
            account_profile: contactscraft_core::AccountProfile::All,
            scoped_groups: Vec::new(),
            account_email: None,
            last_error: None,
        },
    })?;
    engine.dispatch(Command::AddAccount {
        account: AccountConfig {
            id: "m365-missing".to_owned(),
            name: "Microsoft 365".to_owned(),
            provider: ProviderKind::M365,
            enabled: true,
            sync_direction: contactscraft_core::SyncDirection::PullOnly,
            auto_sync_minutes: 15,
            account_profile: contactscraft_core::AccountProfile::All,
            scoped_groups: Vec::new(),
            account_email: None,
            last_error: None,
        },
    })?;
    engine.dispatch(Command::SaveAccountCredentials {
        account_id: "google-init".to_owned(),
        credentials: ProviderCredentials::OAuth2 {
            client_id: "fake-client".to_owned(),
            client_secret: None,
            tenant_id: None,
            access_token: "fake-token".to_owned(),
            refresh_token: None,
            expires_at: Some(chrono::Utc::now() + chrono::Duration::hours(1)),
            email: Some("init@example.org".to_owned()),
        },
    })?;
    engine.register_connector("google-init".to_owned(), Arc::new(OnePullConnector));

    engine
        .dispatch_async(Command::SyncRun {
            provider_filter: None,
            force: false,
        })
        .await?;

    let CommandOutput::Backups { backups } =
        engine.dispatch(Command::ListBackups { provider: None })?
    else {
        return Err("expected backups list".into());
    };
    assert!(
        !backups.is_empty(),
        "expected automatic backup after initial pull from empty hub"
    );

    let CommandOutput::Accounts { accounts } = engine.dispatch(Command::ListAccounts)? else {
        return Err("expected accounts list".into());
    };
    let m365 = accounts
        .iter()
        .find(|a| a.id == "m365-missing")
        .ok_or("missing m365 account")?;
    assert!(
        m365.last_error
            .as_deref()
            .is_some_and(|e| e.contains("Not signed in")),
        "expected friendly sign-in error, got: {:?}",
        m365.last_error
    );

    fs::remove_dir_all(&base)?;
    Ok(())
}
