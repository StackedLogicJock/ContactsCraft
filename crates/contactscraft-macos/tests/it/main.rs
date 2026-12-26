//! Synthetic integration tests for `contactscraft-macos` policy and HubSyncEngine
//! read-only link handling. Never touches live macOS Contacts or AddressBook stores.

use std::collections::{HashMap, HashSet};
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

use chrono::{TimeZone, Utc};
use contactscraft_core::{
    AccountConfig, AccountProfile, CanonicalContact, ProviderKind, SyncDirection,
};
use contactscraft_macos::{
    BridgedContainer, ContainerKind, MacOsSaveErrorKind, classify_macos_save_error,
    classify_macos_save_error_with_text, container_display_label, infer_provider_hint,
    is_apple_icloud_container, is_read_only_container, select_primary_write_container,
    should_skip_mirrored_container, skip_reason_label,
};
use contactscraft_sync::{
    BoxFuture, HubState, HubSyncEngine, ProviderClient, ProviderCredentials, PullResult,
    PushResult, RemoteContactRecord, SyncError, SyncRunParams,
};
use uuid::Uuid;

fn sample_containers() -> Vec<BridgedContainer> {
    vec![
        BridgedContainer {
            id: "c-local".to_owned(),
            name: "On My Mac".to_owned(),
            kind: ContainerKind::Local,
            is_default: false,
        },
        BridgedContainer {
            id: "c-icloud".to_owned(),
            name: "Card".to_owned(),
            kind: ContainerKind::CardDav,
            is_default: true,
        },
        BridgedContainer {
            id: "c-google".to_owned(),
            name: "Google".to_owned(),
            kind: ContainerKind::CardDav,
            is_default: false,
        },
        BridgedContainer {
            id: "c-exchange".to_owned(),
            name: "Work Exchange".to_owned(),
            kind: ContainerKind::Exchange,
            is_default: false,
        },
        BridgedContainer {
            id: "c-other-dav".to_owned(),
            name: "Custom CardDAV".to_owned(),
            kind: ContainerKind::CardDav,
            is_default: false,
        },
    ]
}

#[test]
fn container_classification_and_mirrored_skipping() {
    let containers = sample_containers();
    assert!(!is_apple_icloud_container(&containers[0]));
    assert!(is_apple_icloud_container(&containers[1]));
    assert!(!is_apple_icloud_container(&containers[2]));
    assert_eq!(infer_provider_hint(&containers[2]), Some("google"));
    assert_eq!(infer_provider_hint(&containers[3]), Some("m365"));
    assert_eq!(infer_provider_hint(&containers[1]), Some("icloud"));
    assert_eq!(infer_provider_hint(&containers[4]), None);

    assert_eq!(container_display_label(&containers[0]), "On My Mac");
    assert_eq!(container_display_label(&containers[1]), "iCloud");
    assert_eq!(container_display_label(&containers[2]), "Google (macOS)");
    assert_eq!(container_display_label(&containers[3]), "Exchange (macOS)");

    let direct: HashSet<String> = ["google", "m365", "icloud"]
        .into_iter()
        .map(str::to_owned)
        .collect();
    assert!(!should_skip_mirrored_container(&containers[0], &direct));
    assert!(should_skip_mirrored_container(&containers[1], &direct));
    assert!(should_skip_mirrored_container(&containers[2], &direct));
    assert!(should_skip_mirrored_container(&containers[3], &direct));
    assert!(!should_skip_mirrored_container(&containers[4], &direct));

    let empty = HashSet::new();
    assert!(!should_skip_mirrored_container(&containers[2], &empty));
}

#[test]
fn primary_write_container_selection_never_targets_mirrored_or_third_party() {
    let containers = sample_containers();

    // Direct iCloud disabled -> prefers primary iCloud container.
    let no_icloud: HashSet<String> = ["google", "m365"].into_iter().map(str::to_owned).collect();
    let picked = select_primary_write_container(&containers, &no_icloud);
    assert_eq!(picked.as_ref().map(|c| c.id.as_str()), Some("c-icloud"));

    // Direct iCloud enabled -> falls back to verified On My Mac local container.
    let with_icloud: HashSet<String> = ["google", "m365", "icloud"]
        .into_iter()
        .map(str::to_owned)
        .collect();
    let picked_local = select_primary_write_container(&containers, &with_icloud);
    assert_eq!(
        picked_local.as_ref().map(|c| c.id.as_str()),
        Some("c-local")
    );

    // Only third-party / mirrored containers -> returns None.
    let non_primary = &containers[2..];
    assert!(select_primary_write_container(non_primary, &with_icloud).is_none());
}

#[test]
fn save_error_classification_matches_macos_framework_codes() {
    assert_eq!(
        classify_macos_save_error("CNErrorDomain", 206),
        MacOsSaveErrorKind::SkippedReadOnly
    );
    assert_eq!(
        classify_macos_save_error("CNErrorDomain", 205),
        MacOsSaveErrorKind::ReadOnlyContainer
    );
    assert_eq!(
        classify_macos_save_error("NSCocoaErrorDomain", 134092),
        MacOsSaveErrorKind::MirroredOrFaultingContainer
    );
    assert_eq!(
        classify_macos_save_error("CNErrorDomain", 200),
        MacOsSaveErrorKind::RecordNotFound
    );
    assert_eq!(
        classify_macos_save_error("CNErrorDomain", 999),
        MacOsSaveErrorKind::Other
    );

    assert_eq!(
        skip_reason_label(MacOsSaveErrorKind::SkippedReadOnly),
        Some("skipped_read_only")
    );
    assert_eq!(
        skip_reason_label(MacOsSaveErrorKind::ReadOnlyContainer),
        Some("read_only_container")
    );
    assert_eq!(
        skip_reason_label(MacOsSaveErrorKind::MirroredOrFaultingContainer),
        Some("mirrored_or_faulting_container")
    );
    assert_eq!(skip_reason_label(MacOsSaveErrorKind::RecordNotFound), None);
}

struct ReadOnlyMockConnector {
    push_calls: AtomicUsize,
}

impl ProviderClient for ReadOnlyMockConnector {
    fn provider(&self) -> ProviderKind {
        ProviderKind::MacOs
    }

    fn pull<'a>(
        &'a self,
        _creds: &'a ProviderCredentials,
        _sync_token: Option<&'a str>,
    ) -> BoxFuture<'a, Result<PullResult, SyncError>> {
        Box::pin(async { Ok(PullResult::default()) })
    }

    fn push<'a>(
        &'a self,
        _creds: &'a ProviderCredentials,
        _contact: &'a CanonicalContact,
        _existing_link: Option<&'a contactscraft_core::ProviderLink>,
        _existing_remote: &'a [RemoteContactRecord],
        _group_names: &'a [String],
    ) -> BoxFuture<'a, Result<PushResult, SyncError>> {
        self.push_calls.fetch_add(1, Ordering::SeqCst);
        Box::pin(async {
            Ok(PushResult {
                remote_id: "cn-readonly-1".to_owned(),
                etag: None,
                raw_vcard: None,
                conflict: false,
                synced_avatar_hash: None,
                skipped: true,
                skip_reason: Some("skipped_read_only".to_owned()),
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

#[tokio::test]
async fn read_only_skip_marks_link_and_does_not_requeue() -> Result<(), Box<dyn std::error::Error>>
{
    let now = Utc.with_ymd_and_hms(2026, 5, 1, 12, 0, 0).unwrap();
    let mock = Arc::new(ReadOnlyMockConnector {
        push_calls: AtomicUsize::new(0),
    });

    let mut state = HubState {
        accounts: vec![AccountConfig {
            id: "macos-local".to_owned(),
            name: "Local macOS Contacts".to_owned(),
            provider: ProviderKind::MacOs,
            enabled: true,
            sync_direction: SyncDirection::TwoWay,
            auto_sync_minutes: 15,
            account_profile: AccountProfile::All,
            scoped_groups: Vec::new(),
            account_email: None,
            last_error: None,
        }],
        contacts: vec![CanonicalContact {
            id: Uuid::new_v4(),
            first_name: "Casey".to_owned(),
            last_name: "Rivera".to_owned(),
            create_in_providers: vec!["macos".to_owned()],
            dirty_providers: vec!["macos-local".to_owned()],
            ..CanonicalContact::default()
        }],
        ..HubState::default()
    };

    let mut connectors: HashMap<String, Arc<dyn ProviderClient>> = HashMap::new();
    connectors.insert("macos-local".to_owned(), mock.clone());
    let mut creds = HashMap::new();
    creds.insert("macos-local".to_owned(), ProviderCredentials::LocalOs);

    let engine = HubSyncEngine::new();
    let first = engine
        .sync_with_connectors(
            &mut state,
            &connectors,
            &creds,
            SyncRunParams {
                provider_filter: None,
                force: false,
                now,
            },
        )
        .await?;
    assert_eq!(first.accounts["macos-local"].skipped, 1);
    assert_eq!(mock.push_calls.load(Ordering::SeqCst), 1);
    let link = state.contacts[0]
        .links
        .get("macos-local")
        .ok_or("expected read-only link")?;
    assert!(link.read_only);
    assert_eq!(link.read_only_reason.as_deref(), Some("skipped_read_only"));
    assert!(state.contacts[0].create_in_providers.is_empty());
    assert!(state.contacts[0].dirty_providers.is_empty());

    // Second cycle must NOT re-queue the read-only link.
    let second = engine
        .sync_with_connectors(
            &mut state,
            &connectors,
            &creds,
            SyncRunParams {
                provider_filter: None,
                force: false,
                now,
            },
        )
        .await?;
    assert_eq!(second.accounts["macos-local"].skipped, 0);
    assert_eq!(mock.push_calls.load(Ordering::SeqCst), 1);
    Ok(())
}

#[test]
fn policy_excludes_read_only_and_non_default_card_containers() {
    let non_default_card = BridgedContainer {
        id: "c-other-card".to_owned(),
        name: "Card".to_owned(),
        kind: ContainerKind::CardDav,
        is_default: false,
    };
    let mobileme = BridgedContainer {
        id: "c-mobileme".to_owned(),
        name: "MobileMe".to_owned(),
        kind: ContainerKind::CardDav,
        is_default: false,
    };
    let siri = BridgedContainer {
        id: "c-siri".to_owned(),
        name: "Found in Apps (Siri Suggestions)".to_owned(),
        kind: ContainerKind::Local,
        is_default: false,
    };
    let birthdays = BridgedContainer {
        id: "c-bday".to_owned(),
        name: "Birthdays".to_owned(),
        kind: ContainerKind::Local,
        is_default: false,
    };

    assert!(!is_apple_icloud_container(&non_default_card));
    assert!(is_apple_icloud_container(&mobileme));
    assert!(is_read_only_container(&siri));
    assert!(is_read_only_container(&birthdays));

    let empty = HashSet::new();
    let only_ro = vec![non_default_card, siri, birthdays];
    assert!(select_primary_write_container(&only_ro, &empty).is_none());
}

#[test]
fn error_classification_unwraps_wrapped_underlying_text() {
    assert_eq!(
        classify_macos_save_error_with_text(
            "CNErrorDomain",
            1,
            "Save failed: Error Domain=NSCocoaErrorDomain Code=134092 UserInfo={reason=fault}"
        ),
        MacOsSaveErrorKind::MirroredOrFaultingContainer
    );
    assert_eq!(
        classify_macos_save_error_with_text(
            "WrapperDomain",
            0,
            "NSUnderlyingError=Error Domain=CNErrorDomain Code=205"
        ),
        MacOsSaveErrorKind::ReadOnlyContainer
    );
    assert_eq!(
        classify_macos_save_error_with_text(
            "WrapperDomain",
            0,
            "NSUnderlyingError=Error Domain=CNErrorDomain Code=206"
        ),
        MacOsSaveErrorKind::SkippedReadOnly
    );
    assert_eq!(
        classify_macos_save_error_with_text("OtherDomain", 42, "unrelated failure for id 205123"),
        MacOsSaveErrorKind::Other
    );
}
