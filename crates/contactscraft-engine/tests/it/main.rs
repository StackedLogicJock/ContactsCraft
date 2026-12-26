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
