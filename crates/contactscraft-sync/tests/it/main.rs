use std::collections::{BTreeMap, HashMap};
use std::io::Cursor;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use chrono::Utc;
use contactscraft_core::{
    AccountConfig, AccountProfile, CanonicalContact, ContactProfile, EmailEntry,
    MASS_DELETE_THRESHOLD, PhoneEntry, ProviderKind, ProviderLink, SyncDirection,
};
use contactscraft_sync::{
    BoxFuture, GoogleConnector, HubState, HubSyncEngine, ICloudConnector, LoopbackOAuthListener,
    M365Connector, PkcePair, ProviderClient, ProviderCredentials, PullResult, PushResult,
    RemoteContactRecord, SyncError, SyncRunParams, V1Provider, build_google_auth_url,
    build_m365_auth_url, extract_google_contact_source_etag, find_existing_google_match,
    graph_json_to_record, is_system_group_resource, prepare_icloud_photo_jpeg,
    prepare_m365_photo_jpeg,
};
use image::{ImageFormat, Rgb, RgbImage};
use serde_json::json;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;
use uuid::Uuid;

fn tiny_png_bytes(width: u32, height: u32) -> Result<Vec<u8>, Box<dyn std::error::Error>> {
    let mut img = RgbImage::new(width, height);
    for (x, y, px) in img.enumerate_pixels_mut() {
        *px = Rgb([(x % 255) as u8, (y % 255) as u8, 128]);
    }
    let mut buf = Vec::new();
    img.write_to(&mut Cursor::new(&mut buf), ImageFormat::Png)?;
    Ok(buf)
}

async fn spawn_mock_server(
    handler: impl Fn(String, String) -> (u16, String, String, Vec<(String, String)>)
    + Send
    + Sync
    + 'static,
) -> Result<(String, Arc<Mutex<Vec<String>>>), Box<dyn std::error::Error>> {
    let listener = TcpListener::bind("127.0.0.1:0").await?;
    let port = listener.local_addr()?.port();
    let seen = Arc::new(Mutex::new(Vec::new()));
    let seen_clone = Arc::clone(&seen);
    let handler = Arc::new(handler);

    tokio::spawn(async move {
        while let Ok((mut sock, _)) = listener.accept().await {
            let mut buf = vec![0u8; 65_536];
            let Ok(n) = sock.read(&mut buf).await else {
                continue;
            };
            let req = String::from_utf8_lossy(&buf[..n]).into_owned();
            let first_line = req.lines().next().unwrap_or("").to_owned();
            let mut parts = first_line.split_whitespace();
            let method = parts.next().unwrap_or("").to_owned();
            let path = parts.next().unwrap_or("").to_owned();
            if let Ok(mut guard) = seen_clone.lock() {
                guard.push(format!("{method} {path}"));
            }
            let (status, content_type, body, extra_headers) = handler(method, path);
            let mut resp = format!(
                "HTTP/1.1 {status} OK\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\nConnection: close\r\n",
                body.len()
            );
            for (k, v) in extra_headers {
                resp.push_str(&format!("{k}: {v}\r\n"));
            }
            resp.push_str("\r\n");
            resp.push_str(&body);
            let _ = sock.write_all(resp.as_bytes()).await;
            let _ = sock.shutdown().await;
        }
    });

    Ok((format!("http://127.0.0.1:{port}"), seen))
}

fn oauth_creds() -> ProviderCredentials {
    ProviderCredentials::OAuth2 {
        client_id: "synthetic-client".to_owned(),
        client_secret: None,
        tenant_id: Some("common".to_owned()),
        access_token: "synthetic-token".to_owned(),
        refresh_token: Some("synthetic-refresh".to_owned()),
        expires_at: Some(Utc::now() + chrono::Duration::hours(1)),
        email: Some("user@example.com".to_owned()),
    }
}

#[test]
fn v1_providers_and_photo_sizing() -> Result<(), Box<dyn std::error::Error>> {
    let kinds: Vec<ProviderKind> = V1Provider::all()
        .into_iter()
        .map(V1Provider::as_provider_kind)
        .collect();
    assert!(kinds.contains(&ProviderKind::Google));
    assert!(kinds.contains(&ProviderKind::ICloud));
    assert!(kinds.contains(&ProviderKind::M365));

    let png = tiny_png_bytes(800, 600)?;
    let icloud_jpeg = prepare_icloud_photo_jpeg(&png)?;
    assert!(icloud_jpeg.len() <= 135_000);

    let m365_jpeg = prepare_m365_photo_jpeg(&png)?;
    let decoded = image::load_from_memory(&m365_jpeg)?;
    assert!(decoded.width() <= 512 && decoded.height() <= 512);
    Ok(())
}

#[test]
fn google_etag_and_system_group_rules() -> Result<(), Box<dyn std::error::Error>> {
    let person = json!({
        "metadata": {
            "sources": [
                { "type": "PROFILE", "etag": "profile-etag-wrong" },
                { "type": "CONTACT", "etag": "contact-etag-right" }
            ]
        }
    });
    assert_eq!(
        extract_google_contact_source_etag(&person).as_deref(),
        Some("contact-etag-right")
    );
    assert!(is_system_group_resource("contactGroups/myContacts"));
    assert!(!is_system_group_resource("contactGroups/user123"));

    let existing = vec![RemoteContactRecord {
        remote_id: "people/42".to_owned(),
        phones: vec![PhoneEntry {
            label: "Mobile".to_owned(),
            number: "+14155550199".to_owned(),
            country_code: None,
        }],
        ..RemoteContactRecord::default()
    }];
    let cand = CanonicalContact {
        first_name: "Casey".to_owned(),
        last_name: "Example".to_owned(),
        phones: vec![PhoneEntry {
            label: "Mobile".to_owned(),
            number: "(415) 555-0199".to_owned(),
            country_code: None,
        }],
        ..CanonicalContact::default()
    };
    assert_eq!(
        find_existing_google_match(&cand, &existing).as_deref(),
        Some("people/42")
    );
    Ok(())
}

#[tokio::test]
async fn google_connector_pull_update_delete_and_photo() -> Result<(), Box<dyn std::error::Error>> {
    let (base, seen) = spawn_mock_server(|method, path| {
        if method == "GET" && path.starts_with("/people/me/connections") {
            let body = json!({
                "connections": [{
                    "resourceName": "people/101",
                    "metadata": { "sources": [{ "type": "CONTACT", "etag": "etag-101" }] },
                    "names": [{ "givenName": "Ada", "familyName": "Lovelace" }],
                    "emailAddresses": [{ "value": "ada@example.org", "type": "work" }]
                }],
                "nextSyncToken": "tok-1"
            })
            .to_string();
            return (200, "application/json".to_owned(), body, Vec::new());
        }
        if method == "GET" && path.starts_with("/contactGroups") {
            let body = json!({
                "contactGroups": [
                    { "resourceName": "contactGroups/myContacts", "groupType": "SYSTEM_CONTACT_GROUP", "name": "My Contacts" },
                    { "resourceName": "contactGroups/vip", "groupType": "USER_CONTACT_GROUP", "name": "VIP" }
                ]
            })
            .to_string();
            return (200, "application/json".to_owned(), body, Vec::new());
        }
        if method == "POST" && path == "/people:batchUpdateContacts" {
            let body = json!({
                "updateResult": {
                    "people/101": { "person": { "metadata": { "sources": [{ "type": "CONTACT", "etag": "etag-102" }] } } }
                }
            })
            .to_string();
            return (200, "application/json".to_owned(), body, Vec::new());
        }
        if method == "POST" && path == "/people:batchDeleteContacts" {
            return (500, "application/json".to_owned(), "{}".to_owned(), Vec::new());
        }
        if method == "PATCH" && path.ends_with(":updateContactPhoto") {
            return (200, "application/json".to_owned(), "{}".to_owned(), Vec::new());
        }
        (404, "text/plain".to_owned(), "not found".to_owned(), Vec::new())
    })
    .await?;

    let creds = oauth_creds();
    let conn = GoogleConnector::new(&base).with_backoff_ms(vec![1]);

    let pulled = conn.pull_connections(&creds, None).await?;
    assert_eq!(pulled.records.len(), 1);
    assert_eq!(pulled.records[0].etag.as_deref(), Some("etag-101"));
    assert_eq!(pulled.groups.len(), 1);
    assert_eq!(pulled.groups[0].name, "VIP");

    // Non-2xx on batchDeleteContacts MUST surface an error.
    let del_res = conn
        .batch_delete_contacts(&creds, &["people/101".to_owned()])
        .await;
    assert!(del_res.is_err());

    // Photo upload returns local hash to prevent re-encoding loops.
    let av_hash = conn
        .update_contact_photo(&creds, "people/101", b"fake-jpeg", Some("local-sha-1"))
        .await?;
    assert_eq!(av_hash.as_deref(), Some("local-sha-1"));

    // Duplicate update keys are deduplicated before hitting batchUpdateContacts.
    let etags = conn
        .batch_update_contacts(
            &creds,
            &[
                ("people/101".to_owned(), json!({"names": []})),
                (
                    "people/101".to_owned(),
                    json!({"names": [{"givenName": "Ada"}]}),
                ),
            ],
        )
        .await?;
    assert_eq!(
        etags.get("people/101").and_then(|v| v.as_deref()),
        Some("etag-102")
    );
    assert!(seen.lock().ok().is_some_and(|v| v.len() >= 4));
    Ok(())
}

#[tokio::test]
async fn icloud_carddav_pull_403_skip_and_404_recreate() -> Result<(), Box<dyn std::error::Error>> {
    let calls = Arc::new(Mutex::new(0usize));
    let calls_clone = Arc::clone(&calls);
    let (base, _seen) = spawn_mock_server(move |method, path| {
        if method == "REPORT" {
            let xml = r#"<?xml version="1.0" encoding="utf-8"?>
<d:multistatus xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">
  <d:response>
    <d:href>/book/11111111-1111-4111-8111-111111111111.vcf</d:href>
    <d:propstat>
      <d:prop>
        <d:getetag>"etag-ic-1"</d:getetag>
        <card:address-data>BEGIN:VCARD
VERSION:3.0
UID:11111111-1111-4111-8111-111111111111
FN:Grace Hopper
EMAIL:grace@example.net
END:VCARD</card:address-data>
      </d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
</d:multistatus>"#;
            return (
                207,
                "application/xml".to_owned(),
                xml.to_owned(),
                Vec::new(),
            );
        }
        if method == "PUT" && path.contains("forbidden") {
            return (
                403,
                "text/plain".to_owned(),
                "forbidden".to_owned(),
                Vec::new(),
            );
        }
        if method == "PUT" {
            let mut count = 0usize;
            if let Ok(mut g) = calls_clone.lock() {
                *g += 1;
                count = *g;
            }
            if path.contains("stale-missing") && count == 1 {
                return (
                    404,
                    "text/plain".to_owned(),
                    "missing".to_owned(),
                    Vec::new(),
                );
            }
            return (
                201,
                "text/plain".to_owned(),
                String::new(),
                vec![("ETag".to_owned(), "\"etag-ic-new\"".to_owned())],
            );
        }
        (404, "text/plain".to_owned(), "nope".to_owned(), Vec::new())
    })
    .await?;

    let creds = ProviderCredentials::AppPassword {
        apple_id: "user@example.com".to_owned(),
        app_password: "abcd-efgh-ijkl-mnop".to_owned(),
    };
    let conn = ICloudConnector::new(&base).with_addressbook_url(&format!("{base}/book"));

    let pulled = conn.pull_addressbook(&creds).await?;
    assert_eq!(pulled.records.len(), 1);
    assert_eq!(pulled.records[0].first_name, "Grace");

    let contact = CanonicalContact {
        first_name: "Grace".to_owned(),
        last_name: "Hopper".to_owned(),
        avatar_bytes: Some(tiny_png_bytes(300, 300)?),
        avatar_hash: Some("av-ic".to_owned()),
        ..CanonicalContact::default()
    };

    // 403 skips cleanly without error.
    let forbidden_link = ProviderLink {
        provider: ProviderKind::ICloud,
        remote_id: "/book/forbidden.vcf".to_owned(),
        etag: None,
        last_synced_hash: None,
        last_synced_avatar_hash: None,
        last_pushed_photo_hash: None,
        last_pushed_at: None,
        raw_vcard: None,
        read_only: false,
        read_only_reason: None,
        metadata: BTreeMap::new(),
    };
    let skipped = conn
        .push_contact(&creds, &contact, Some(&forbidden_link))
        .await?;
    assert!(skipped.skipped);

    // 404 falls back to canonical UUIDv4 PUT.
    let missing_link = ProviderLink {
        remote_id: "/book/stale-missing.vcf".to_owned(),
        ..forbidden_link
    };
    let recreated = conn
        .push_contact(&creds, &contact, Some(&missing_link))
        .await?;
    assert!(!recreated.skipped);
    assert_eq!(recreated.etag.as_deref(), Some("etag-ic-new"));
    Ok(())
}

#[tokio::test]
async fn m365_graph_pull_categories_push_and_photo() -> Result<(), Box<dyn std::error::Error>> {
    let (base, seen) = spawn_mock_server(|method, path| {
        if method == "GET" && path.starts_with("/me/contacts") {
            let body = json!({
                "value": [{
                    "id": "m365-1",
                    "@odata.etag": "W/\"etag-m1\"",
                    "givenName": "Elena",
                    "surname": "Rostova",
                    "emailAddresses": [{ "address": "elena@example.io" }],
                    "categories": ["Partners"]
                }]
            })
            .to_string();
            return (200, "application/json".to_owned(), body, Vec::new());
        }
        if method == "PATCH" && path == "/me/contacts/m365-1" {
            let body = json!({ "@odata.etag": "W/\"etag-m2\"" }).to_string();
            return (200, "application/json".to_owned(), body, Vec::new());
        }
        if method == "PUT" && path == "/me/contacts/m365-1/photo/$value" {
            return (200, "text/plain".to_owned(), String::new(), Vec::new());
        }
        (404, "text/plain".to_owned(), "nope".to_owned(), Vec::new())
    })
    .await?;

    let creds = oauth_creds();
    let conn = M365Connector::new(&base);

    let pulled = conn.pull_contacts(&creds).await?;
    assert_eq!(pulled.records.len(), 1);
    assert_eq!(pulled.groups.len(), 1);
    assert_eq!(pulled.groups[0].name, "Partners");
    assert!(
        graph_json_to_record(&json!({"id": "x", "givenName": "Test"}))
            .is_some_and(|r| r.remote_id == "x")
    );

    let contact = CanonicalContact {
        first_name: "Elena".to_owned(),
        last_name: "Rostova".to_owned(),
        emails: vec![EmailEntry {
            label: "Work".to_owned(),
            email: "elena@example.io".to_owned(),
        }],
        avatar_bytes: Some(tiny_png_bytes(600, 600)?),
        avatar_hash: Some("av-m365".to_owned()),
        ..CanonicalContact::default()
    };

    // Pre-matches existing Graph record by email instead of calling POST.
    let pushed = conn
        .push_contact(
            &creds,
            &contact,
            None,
            &pulled.records,
            &["Partners".to_owned()],
        )
        .await?;
    assert_eq!(pushed.remote_id, "m365-1");
    assert_eq!(pushed.synced_avatar_hash.as_deref(), Some("av-m365"));
    assert!(seen.lock().ok().is_some_and(|v| {
        v.iter()
            .any(|r| r == "PUT /me/contacts/m365-1/photo/$value")
    }));
    Ok(())
}

#[tokio::test]
async fn oauth_pkce_loopback_validates_state() -> Result<(), Box<dyn std::error::Error>> {
    let pkce = PkcePair::generate();
    assert!(
        build_google_auth_url("cid", "http://localhost:8080/callback", &pkce)?.contains("S256")
    );
    assert!(
        build_m365_auth_url("cid", "common", "http://localhost:8080/callback", &pkce)?
            .contains("Contacts.ReadWrite")
    );

    let listener = LoopbackOAuthListener::bind().await?;
    let redirect = listener.redirect_uri().to_owned();
    let expected_state = pkce.state.clone();
    let server = tokio::spawn(async move {
        listener
            .wait_for_code(&expected_state, Duration::from_secs(5))
            .await
    });

    let client = reqwest::Client::new();
    let resp = client
        .get(format!("{redirect}?code=auth-code-99&state={}", pkce.state))
        .send()
        .await?;
    assert_eq!(resp.status().as_u16(), 200);
    let code = server.await??;
    assert_eq!(code, "auth-code-99");
    Ok(())
}

struct FakeProvider {
    pull_result: PullResult,
    pushed: Arc<Mutex<Vec<String>>>,
}

impl ProviderClient for FakeProvider {
    fn provider(&self) -> ProviderKind {
        ProviderKind::Google
    }

    fn pull<'a>(
        &'a self,
        _creds: &'a ProviderCredentials,
        _sync_token: Option<&'a str>,
    ) -> BoxFuture<'a, Result<PullResult, SyncError>> {
        let res = self.pull_result.clone();
        Box::pin(async move { Ok(res) })
    }

    fn push<'a>(
        &'a self,
        _creds: &'a ProviderCredentials,
        contact: &'a CanonicalContact,
        existing_link: Option<&'a ProviderLink>,
        _existing_remote: &'a [RemoteContactRecord],
        _group_names: &'a [String],
    ) -> BoxFuture<'a, Result<PushResult, SyncError>> {
        if let Ok(mut g) = self.pushed.lock() {
            g.push(contact.first_name.clone());
        }
        let remote_id = existing_link
            .map(|l| l.remote_id.clone())
            .unwrap_or_else(|| format!("people/{}", contact.id));
        let av_hash = contact.avatar_hash.clone();
        Box::pin(async move {
            Ok(PushResult {
                remote_id,
                etag: Some("etag-next".to_owned()),
                raw_vcard: None,
                conflict: false,
                synced_avatar_hash: av_hash,
                skipped: false,
                skip_reason: None,
                metadata: BTreeMap::new(),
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
async fn hub_sync_enforces_mass_delete_guard_and_isolation()
-> Result<(), Box<dyn std::error::Error>> {
    let engine = HubSyncEngine::new();
    let acc = AccountConfig {
        id: "google-work".to_owned(),
        name: "Work Google".to_owned(),
        provider: ProviderKind::Google,
        enabled: true,
        sync_direction: SyncDirection::TwoWay,
        auto_sync_minutes: 15,
        account_profile: AccountProfile::Work,
        scoped_groups: Vec::new(),
        last_error: None,
    };

    let mut contacts = Vec::new();
    let mut deleted_ids = Vec::new();
    for i in 0..=MASS_DELETE_THRESHOLD {
        let rid = format!("people/{i}");
        let mut c = CanonicalContact {
            id: Uuid::new_v4(),
            first_name: format!("User{i}"),
            profile: ContactProfile::Work,
            ..CanonicalContact::default()
        };
        c.links.insert(
            "google-work".to_owned(),
            ProviderLink {
                provider: ProviderKind::Google,
                remote_id: rid.clone(),
                etag: None,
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
        contacts.push(c);
        deleted_ids.push(rid);
    }

    let mut state = HubState {
        contacts,
        accounts: vec![acc],
        ..HubState::default()
    };
    let pushed = Arc::new(Mutex::new(Vec::new()));
    let mut connectors: HashMap<String, Arc<dyn ProviderClient>> = HashMap::new();
    connectors.insert(
        "google-work".to_owned(),
        Arc::new(FakeProvider {
            pull_result: PullResult {
                deleted_remote_ids: deleted_ids,
                ..PullResult::default()
            },
            pushed,
        }),
    );
    let mut creds = HashMap::new();
    creds.insert("google-work".to_owned(), oauth_creds());

    let blocked = engine
        .sync_with_connectors(
            &mut state,
            &connectors,
            &creds,
            SyncRunParams {
                provider_filter: None,
                force: false,
                now: Utc::now(),
            },
        )
        .await;
    assert!(matches!(
        blocked,
        Err(SyncError::MassDeletionBlocked { .. })
    ));
    assert_eq!(state.contacts.len(), MASS_DELETE_THRESHOLD + 1);

    let forced = engine
        .sync_with_connectors(
            &mut state,
            &connectors,
            &creds,
            SyncRunParams {
                provider_filter: None,
                force: true,
                now: Utc::now(),
            },
        )
        .await?;
    assert_eq!(forced.deleted, MASS_DELETE_THRESHOLD + 1);
    assert!(state.contacts.is_empty());
    Ok(())
}

#[test]
fn v1_provider_icloud_serde_canonical_and_alias() -> Result<(), Box<dyn std::error::Error>> {
    assert_eq!(serde_json::to_string(&V1Provider::ICloud)?, "\"icloud\"");
    assert_eq!(
        serde_json::from_str::<V1Provider>("\"icloud\"")?,
        V1Provider::ICloud
    );
    assert_eq!(
        serde_json::from_str::<V1Provider>("\"i_cloud\"")?,
        V1Provider::ICloud
    );
    Ok(())
}

struct FlexibleMockClient {
    provider: ProviderKind,
    pull_records: Vec<RemoteContactRecord>,
    push_response: PushResult,
    delete_response: bool,
    pushes: Arc<Mutex<Vec<String>>>,
    deletes: Arc<Mutex<Vec<String>>>,
}

impl ProviderClient for FlexibleMockClient {
    fn provider(&self) -> ProviderKind {
        self.provider
    }

    fn pull<'a>(
        &'a self,
        _creds: &'a ProviderCredentials,
        _sync_token: Option<&'a str>,
    ) -> BoxFuture<'a, Result<PullResult, SyncError>> {
        let records = self.pull_records.clone();
        Box::pin(async move {
            Ok(PullResult {
                records,
                ..PullResult::default()
            })
        })
    }

    fn push<'a>(
        &'a self,
        _creds: &'a ProviderCredentials,
        contact: &'a CanonicalContact,
        _existing_link: Option<&'a ProviderLink>,
        _existing_remote: &'a [RemoteContactRecord],
        _group_names: &'a [String],
    ) -> BoxFuture<'a, Result<PushResult, SyncError>> {
        if let Ok(mut g) = self.pushes.lock() {
            g.push(contact.first_name.clone());
        }
        let resp = self.push_response.clone();
        Box::pin(async move { Ok(resp) })
    }

    fn delete_contact<'a>(
        &'a self,
        _creds: &'a ProviderCredentials,
        remote_id: &'a str,
    ) -> BoxFuture<'a, Result<bool, SyncError>> {
        if let Ok(mut g) = self.deletes.lock() {
            g.push(remote_id.to_owned());
        }
        let ok = self.delete_response;
        Box::pin(async move { Ok(ok) })
    }
}

#[tokio::test]
async fn local_wins_push_preserves_edit_and_readonly_links()
-> Result<(), Box<dyn std::error::Error>> {
    let now = Utc::now();
    let older = now - chrono::Duration::hours(2);
    let newer = now - chrono::Duration::minutes(5);
    let pushes = Arc::new(Mutex::new(Vec::new()));
    let client = Arc::new(FlexibleMockClient {
        provider: ProviderKind::Google,
        pull_records: vec![RemoteContactRecord {
            provider: Some(ProviderKind::Google),
            remote_id: "people/42".to_owned(),
            etag: Some("etag-new".to_owned()),
            first_name: "RemoteName".to_owned(),
            last_name: "Old".to_owned(),
            emails: vec![EmailEntry {
                label: "Work".to_owned(),
                email: "alice@example.org".to_owned(),
            }],
            updated_at: Some(older),
            ..RemoteContactRecord::default()
        }],
        push_response: PushResult {
            remote_id: "people/42".to_owned(),
            etag: Some("etag-after".to_owned()),
            raw_vcard: None,
            conflict: false,
            synced_avatar_hash: None,
            skipped: false,
            skip_reason: None,
            metadata: BTreeMap::new(),
        },
        delete_response: true,
        pushes: Arc::clone(&pushes),
        deletes: Arc::new(Mutex::new(Vec::new())),
    });

    let mut local = CanonicalContact {
        id: Uuid::new_v4(),
        first_name: "LocalWins".to_owned(),
        last_name: "Edit".to_owned(),
        emails: vec![EmailEntry {
            label: "Work".to_owned(),
            email: "alice@example.org".to_owned(),
        }],
        updated_at: Some(newer),
        last_pushed_at: Some(older),
        ..CanonicalContact::default()
    };
    local.links.insert(
        "google-1".to_owned(),
        ProviderLink {
            provider: ProviderKind::Google,
            remote_id: "people/42".to_owned(),
            etag: Some("etag-old".to_owned()),
            last_synced_hash: Some("stale".to_owned()),
            last_synced_avatar_hash: None,
            last_pushed_photo_hash: None,
            last_pushed_at: Some(older),
            raw_vcard: None,
            read_only: false,
            read_only_reason: None,
            metadata: BTreeMap::new(),
        },
    );

    let mut state = HubState {
        accounts: vec![AccountConfig {
            id: "google-1".to_owned(),
            name: "Google".to_owned(),
            provider: ProviderKind::Google,
            enabled: true,
            sync_direction: SyncDirection::TwoWay,
            auto_sync_minutes: 15,
            account_profile: AccountProfile::All,
            scoped_groups: Vec::new(),
            last_error: None,
        }],
        contacts: vec![local],
        ..HubState::default()
    };
    let mut connectors: HashMap<String, Arc<dyn ProviderClient>> = HashMap::new();
    connectors.insert("google-1".to_owned(), client);
    let mut creds = HashMap::new();
    creds.insert("google-1".to_owned(), oauth_creds());

    let engine = HubSyncEngine::new();
    let report = engine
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
    assert_eq!(state.contacts[0].first_name, "LocalWins");
    assert_eq!(report.pushed, 1);
    assert_eq!(
        *pushes.lock().map_err(|e| e.to_string())?,
        vec!["LocalWins"]
    );
    Ok(())
}

#[tokio::test]
async fn pre_pull_deletion_and_tombstone_prevents_resurrection()
-> Result<(), Box<dyn std::error::Error>> {
    let deletes = Arc::new(Mutex::new(Vec::new()));
    let client = Arc::new(FlexibleMockClient {
        provider: ProviderKind::Google,
        pull_records: vec![RemoteContactRecord {
            provider: Some(ProviderKind::Google),
            remote_id: "people/deleted".to_owned(),
            first_name: "Ghost".to_owned(),
            last_name: "User".to_owned(),
            ..RemoteContactRecord::default()
        }],
        push_response: PushResult {
            remote_id: "people/unused".to_owned(),
            etag: None,
            raw_vcard: None,
            conflict: false,
            synced_avatar_hash: None,
            skipped: false,
            skip_reason: None,
            metadata: BTreeMap::new(),
        },
        delete_response: true,
        pushes: Arc::new(Mutex::new(Vec::new())),
        deletes: Arc::clone(&deletes),
    });

    let mut provider_ids = BTreeMap::new();
    provider_ids.insert("google-1".to_owned(), "people/deleted".to_owned());
    let mut state = HubState {
        accounts: vec![AccountConfig {
            id: "google-1".to_owned(),
            name: "Google".to_owned(),
            provider: ProviderKind::Google,
            enabled: true,
            sync_direction: SyncDirection::TwoWay,
            auto_sync_minutes: 15,
            account_profile: AccountProfile::All,
            scoped_groups: Vec::new(),
            last_error: None,
        }],
        deleted_contacts: vec![contactscraft_core::DeletedContactTombstone {
            contact_id: Uuid::new_v4().to_string(),
            display_name: Some("Ghost User".to_owned()),
            first_name: Some("Ghost".to_owned()),
            last_name: Some("User".to_owned()),
            company: None,
            emails: Vec::new(),
            phones: Vec::new(),
            provider_ids,
            links: BTreeMap::new(),
            deleted_provider_ids: BTreeMap::new(),
            deleted_at: Utc::now(),
            snapshot: None,
        }],
        ..HubState::default()
    };

    let mut connectors: HashMap<String, Arc<dyn ProviderClient>> = HashMap::new();
    connectors.insert("google-1".to_owned(), client);
    let mut creds = HashMap::new();
    creds.insert("google-1".to_owned(), oauth_creds());

    let report = HubSyncEngine::new()
        .sync_with_connectors(
            &mut state,
            &connectors,
            &creds,
            SyncRunParams {
                provider_filter: None,
                force: false,
                now: Utc::now(),
            },
        )
        .await?;
    assert_eq!(report.deleted, 1);
    assert!(state.contacts.is_empty());
    assert_eq!(
        *deletes.lock().map_err(|e| e.to_string())?,
        vec!["people/deleted"]
    );
    Ok(())
}

#[tokio::test]
async fn multi_account_same_provider_pushes_to_both_accounts()
-> Result<(), Box<dyn std::error::Error>> {
    let p1 = Arc::new(Mutex::new(Vec::new()));
    let p2 = Arc::new(Mutex::new(Vec::new()));
    let c1 = Arc::new(FlexibleMockClient {
        provider: ProviderKind::Google,
        pull_records: Vec::new(),
        push_response: PushResult {
            remote_id: "people/a".to_owned(),
            etag: Some("e1".to_owned()),
            raw_vcard: None,
            conflict: false,
            synced_avatar_hash: None,
            skipped: false,
            skip_reason: None,
            metadata: BTreeMap::new(),
        },
        delete_response: true,
        pushes: Arc::clone(&p1),
        deletes: Arc::new(Mutex::new(Vec::new())),
    });
    let c2 = Arc::new(FlexibleMockClient {
        provider: ProviderKind::Google,
        pull_records: Vec::new(),
        push_response: PushResult {
            remote_id: "people/b".to_owned(),
            etag: Some("e2".to_owned()),
            raw_vcard: None,
            conflict: false,
            synced_avatar_hash: None,
            skipped: false,
            skip_reason: None,
            metadata: BTreeMap::new(),
        },
        delete_response: true,
        pushes: Arc::clone(&p2),
        deletes: Arc::new(Mutex::new(Vec::new())),
    });

    let mut state = HubState {
        accounts: vec![
            AccountConfig {
                id: "google-a".to_owned(),
                name: "Google A".to_owned(),
                provider: ProviderKind::Google,
                enabled: true,
                sync_direction: SyncDirection::TwoWay,
                auto_sync_minutes: 15,
                account_profile: AccountProfile::All,
                scoped_groups: Vec::new(),
                last_error: None,
            },
            AccountConfig {
                id: "google-b".to_owned(),
                name: "Google B".to_owned(),
                provider: ProviderKind::Google,
                enabled: true,
                sync_direction: SyncDirection::TwoWay,
                auto_sync_minutes: 15,
                account_profile: AccountProfile::All,
                scoped_groups: Vec::new(),
                last_error: None,
            },
        ],
        contacts: vec![CanonicalContact {
            id: Uuid::new_v4(),
            first_name: "Shared".to_owned(),
            last_name: "Person".to_owned(),
            create_in_providers: vec!["google".to_owned()],
            ..CanonicalContact::default()
        }],
        ..HubState::default()
    };
    let mut connectors: HashMap<String, Arc<dyn ProviderClient>> = HashMap::new();
    connectors.insert("google-a".to_owned(), c1);
    connectors.insert("google-b".to_owned(), c2);
    let mut creds = HashMap::new();
    creds.insert("google-a".to_owned(), oauth_creds());
    creds.insert("google-b".to_owned(), oauth_creds());

    let report = HubSyncEngine::new()
        .sync_with_connectors(
            &mut state,
            &connectors,
            &creds,
            SyncRunParams {
                provider_filter: None,
                force: false,
                now: Utc::now(),
            },
        )
        .await?;
    assert_eq!(report.pushed, 2);
    assert_eq!(p1.lock().map_err(|e| e.to_string())?.len(), 1);
    assert_eq!(p2.lock().map_err(|e| e.to_string())?.len(), 1);
    Ok(())
}

#[tokio::test]
async fn push_conflict_and_readonly_delete_false_handled_properly()
-> Result<(), Box<dyn std::error::Error>> {
    let client = Arc::new(FlexibleMockClient {
        provider: ProviderKind::MacOs,
        pull_records: Vec::new(),
        push_response: PushResult {
            remote_id: "cn-1".to_owned(),
            etag: None,
            raw_vcard: None,
            conflict: true,
            synced_avatar_hash: None,
            skipped: false,
            skip_reason: None,
            metadata: BTreeMap::new(),
        },
        delete_response: false,
        pushes: Arc::new(Mutex::new(Vec::new())),
        deletes: Arc::new(Mutex::new(Vec::new())),
    });

    let mut provider_ids = BTreeMap::new();
    provider_ids.insert("macos-local".to_owned(), "cn-ro".to_owned());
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
            last_error: None,
        }],
        contacts: vec![CanonicalContact {
            id: Uuid::new_v4(),
            first_name: "Conflict".to_owned(),
            last_name: "Card".to_owned(),
            create_in_providers: vec!["macos-local".to_owned()],
            ..CanonicalContact::default()
        }],
        deleted_contacts: vec![contactscraft_core::DeletedContactTombstone {
            contact_id: Uuid::new_v4().to_string(),
            display_name: Some("RO".to_owned()),
            first_name: Some("RO".to_owned()),
            last_name: None,
            company: None,
            emails: Vec::new(),
            phones: Vec::new(),
            provider_ids,
            links: BTreeMap::new(),
            deleted_provider_ids: BTreeMap::new(),
            deleted_at: Utc::now(),
            snapshot: None,
        }],
        ..HubState::default()
    };

    let mut connectors: HashMap<String, Arc<dyn ProviderClient>> = HashMap::new();
    connectors.insert("macos-local".to_owned(), client);
    let mut creds = HashMap::new();
    creds.insert("macos-local".to_owned(), ProviderCredentials::LocalOs);

    let report = HubSyncEngine::new()
        .sync_with_connectors(
            &mut state,
            &connectors,
            &creds,
            SyncRunParams {
                provider_filter: None,
                force: false,
                now: Utc::now(),
            },
        )
        .await?;
    assert_eq!(report.conflicts, 1);
    assert_eq!(report.pushed, 0);
    assert_eq!(report.deleted, 0);
    assert_eq!(report.accounts["macos-local"].skipped, 1);
    assert!(
        state.deleted_contacts[0]
            .provider_ids
            .contains_key("macos-local")
    );
    Ok(())
}

#[tokio::test]
async fn oauth_loopback_ignores_favicon_and_handles_callback()
-> Result<(), Box<dyn std::error::Error>> {
    let listener = LoopbackOAuthListener::bind().await?;
    let redirect = listener.redirect_uri().to_owned();
    assert!(redirect.starts_with("http://127.0.0.1:"));
    let port = url::Url::parse(&redirect)?
        .port()
        .ok_or("missing loopback port")?;
    let state = "csrf-ok-123";

    let sender = tokio::spawn(async move {
        let client = reqwest::Client::new();
        let _ = client
            .get(format!("http://127.0.0.1:{port}/favicon.ico"))
            .send()
            .await;
        let _ = client
            .get(format!(
                "http://127.0.0.1:{port}/callback?code=auth-code-99&state=csrf-ok-123"
            ))
            .send()
            .await;
    });

    let code = listener
        .wait_for_code(state, Duration::from_secs(5))
        .await?;
    sender.await?;
    assert_eq!(code, "auth-code-99");
    Ok(())
}

#[tokio::test]
async fn google_pull_requests_sync_token_recovers_from_410_and_parses_birthday()
-> Result<(), Box<dyn std::error::Error>> {
    let hits = Arc::new(Mutex::new(0usize));
    let hits_clone = Arc::clone(&hits);
    let (base_url, seen) = spawn_mock_server(move |_method, path| {
        if path.contains("/contactGroups") {
            return (
                200,
                "application/json".to_owned(),
                json!({ "contactGroups": [] }).to_string(),
                Vec::new(),
            );
        }
        let mut count = hits_clone.lock().unwrap_or_else(|e| e.into_inner());
        *count += 1;
        if *count == 1 && path.contains("syncToken=expired") {
            return (
                410,
                "application/json".to_owned(),
                json!({ "error": { "message": "syncToken expired" } }).to_string(),
                Vec::new(),
            );
        }
        (
            200,
            "application/json".to_owned(),
            json!({
                "connections": [{
                    "resourceName": "people/bday1",
                    "metadata": { "sources": [{ "type": "CONTACT", "etag": "e-bday" }] },
                    "names": [{ "givenName": "Sam", "familyName": "Lee" }],
                    "birthdays": [{ "date": { "year": 1990, "month": 7, "day": 14 } }],
                    "photos": [{ "default": true, "url": "https://example.invalid/default.png" }]
                }],
                "nextSyncToken": "fresh-token"
            })
            .to_string(),
            Vec::new(),
        )
    })
    .await?;

    let connector = GoogleConnector::new(&base_url).with_backoff_ms(vec![1]);
    let pulled = connector
        .pull_connections(&oauth_creds(), Some("expired"))
        .await?;
    assert_eq!(pulled.next_sync_token.as_deref(), Some("fresh-token"));
    assert_eq!(pulled.records.len(), 1);
    assert_eq!(pulled.records[0].birthday.as_deref(), Some("1990-07-14"));
    assert!(pulled.records[0].avatar_bytes.is_none());
    let reqs = seen.lock().map_err(|e| e.to_string())?.clone();
    assert!(reqs.iter().any(|r| r.contains("requestSyncToken=true")));
    Ok(())
}

#[tokio::test]
async fn icloud_pull_computes_avatar_hash_strips_weak_etag_and_maps_412_conflict()
-> Result<(), Box<dyn std::error::Error>> {
    let tiny = tiny_png_bytes(8, 8)?;
    let b64 = base64::Engine::encode(&base64::engine::general_purpose::STANDARD, &tiny);
    let vcard = format!(
        "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:11111111-1111-4111-8111-111111111111\r\nFN:Photo User\r\nN:User;Photo;;;\r\nPHOTO;ENCODING=b;TYPE=PNG:{b64}\r\nEND:VCARD\r\n"
    );
    let xml = format!(
        r#"<?xml version="1.0" encoding="utf-8"?>
<d:multistatus xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">
  <d:response>
    <d:href>/book/photo.vcf</d:href>
    <d:propstat>
      <d:prop>
        <d:getetag>W/"weak-etag-1"</d:getetag>
        <card:address-data>{vcard}</card:address-data>
      </d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
</d:multistatus>"#
    );

    let (base_url, _seen) = spawn_mock_server(move |method, _path| {
        if method == "REPORT" {
            return (200, "application/xml".to_owned(), xml.clone(), Vec::new());
        }
        if method == "PUT" {
            return (
                412,
                "text/plain".to_owned(),
                "Precondition Failed".to_owned(),
                vec![("ETag".to_owned(), "W/\"new-etag\"".to_owned())],
            );
        }
        (404, "text/plain".to_owned(), String::new(), Vec::new())
    })
    .await?;

    let connector =
        ICloudConnector::new(&base_url).with_addressbook_url(&format!("{base_url}/book"));
    let creds = ProviderCredentials::AppPassword {
        apple_id: "user@example.com".to_owned(),
        app_password: "synthetic-app-password".to_owned(),
    };
    let pulled = connector.pull_addressbook(&creds).await?;
    assert_eq!(pulled.records.len(), 1);
    assert!(pulled.records[0].avatar_bytes.is_some());
    assert!(pulled.records[0].avatar_hash.is_some());

    let contact = CanonicalContact {
        id: Uuid::new_v4(),
        first_name: "Photo".to_owned(),
        last_name: "User".to_owned(),
        ..CanonicalContact::default()
    };
    let link = ProviderLink {
        provider: ProviderKind::ICloud,
        remote_id: "/book/photo.vcf".to_owned(),
        etag: Some("stale".to_owned()),
        last_synced_hash: None,
        last_synced_avatar_hash: None,
        last_pushed_photo_hash: None,
        last_pushed_at: None,
        raw_vcard: None,
        read_only: false,
        read_only_reason: None,
        metadata: BTreeMap::new(),
    };
    let pushed = connector
        .push_contact(&creds, &contact, Some(&link))
        .await?;
    assert!(pushed.conflict);
    Ok(())
}

#[tokio::test]
async fn m365_delta_deletions_url_encoding_and_all_phone_labels()
-> Result<(), Box<dyn std::error::Error>> {
    let contact = CanonicalContact {
        id: Uuid::new_v4(),
        first_name: "Graph".to_owned(),
        last_name: "User".to_owned(),
        birthday: Some("1985-03-22".to_owned()),
        phones: vec![
            PhoneEntry {
                label: "Mobile".to_owned(),
                number: "415-555-0101".to_owned(),
                country_code: None,
            },
            PhoneEntry {
                label: "Other".to_owned(),
                number: "415-555-0102".to_owned(),
                country_code: None,
            },
            PhoneEntry {
                label: "Main".to_owned(),
                number: "415-555-0103".to_owned(),
                country_code: None,
            },
        ],
        ..CanonicalContact::default()
    };
    let payload = contactscraft_sync::canonical_to_graph_payload(&contact, &[]);
    assert_eq!(payload["birthday"], "1985-03-22T00:00:00Z");
    assert_eq!(payload["businessPhones"].as_array().map(Vec::len), Some(2));

    let (base_url, seen) = spawn_mock_server(move |method, path| {
        if method == "GET" && path.contains("/me/contacts/delta") {
            return (
                200,
                "application/json".to_owned(),
                json!({
                    "value": [
                        { "id": "id+with/eq=", "@removed": { "reason": "deleted" } },
                        { "id": "keep-1", "givenName": "Keep", "surname": "Me", "birthday": "1985-03-22T00:00:00Z" }
                    ],
                    "@odata.deltaLink": "http://example.invalid/delta?token=abc"
                })
                .to_string(),
                Vec::new(),
            );
        }
        if method == "DELETE" {
            return (204, "text/plain".to_owned(), String::new(), Vec::new());
        }
        (404, "text/plain".to_owned(), String::new(), Vec::new())
    })
    .await?;

    let connector = M365Connector::new(&base_url);
    let pulled = connector
        .pull_contacts_with_token(&oauth_creds(), None)
        .await?;
    assert_eq!(pulled.deleted_remote_ids, vec!["id+with/eq="]);
    assert_eq!(
        pulled.next_sync_token.as_deref(),
        Some("http://example.invalid/delta?token=abc")
    );
    assert_eq!(pulled.records[0].birthday.as_deref(), Some("1985-03-22"));

    assert!(
        connector
            .delete_contact_remote(&oauth_creds(), "id+with/eq=")
            .await?
    );
    let reqs = seen.lock().map_err(|e| e.to_string())?.clone();
    assert!(
        reqs.iter()
            .any(|r| r.contains("DELETE /me/contacts/id%2Bwith%2Feq%3D"))
    );
    Ok(())
}

type PushedGroupsLog = Arc<Mutex<Vec<(String, Vec<String>)>>>;

struct GroupAndAvatarMock {
    pushed_groups: PushedGroupsLog,
}

impl ProviderClient for GroupAndAvatarMock {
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
                    remote_id: "people/g1".to_owned(),
                    etag: Some("e1".to_owned()),
                    first_name: "Group".to_owned(),
                    last_name: "Member".to_owned(),
                    avatar_bytes: Some(vec![1, 2, 3, 4]),
                    avatar_hash: Some("hash-avatar-1".to_owned()),
                    ..RemoteContactRecord::default()
                }],
                groups: vec![contactscraft_sync::RemoteGroupRecord {
                    remote_id: "contactGroups/team".to_owned(),
                    name: "Team".to_owned(),
                    member_remote_ids: vec!["people/g1".to_owned()],
                }],
                ..PullResult::default()
            })
        })
    }

    fn push<'a>(
        &'a self,
        _creds: &'a ProviderCredentials,
        _contact: &'a CanonicalContact,
        _existing_link: Option<&'a ProviderLink>,
        _existing_remote: &'a [RemoteContactRecord],
        _group_names: &'a [String],
    ) -> BoxFuture<'a, Result<PushResult, SyncError>> {
        Box::pin(async {
            Ok(PushResult {
                remote_id: "people/g1".to_owned(),
                etag: Some("e2".to_owned()),
                raw_vcard: None,
                conflict: false,
                synced_avatar_hash: None,
                skipped: false,
                skip_reason: None,
                metadata: BTreeMap::new(),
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

    fn push_group<'a>(
        &'a self,
        _creds: &'a ProviderCredentials,
        _group_id: &'a str,
        name: &'a str,
        existing_remote_id: Option<&'a str>,
        member_remote_ids: &'a [String],
    ) -> BoxFuture<'a, Result<Option<String>, SyncError>> {
        if let Ok(mut g) = self.pushed_groups.lock() {
            g.push((name.to_owned(), member_remote_ids.to_vec()));
        }
        let rid = existing_remote_id
            .map(str::to_owned)
            .unwrap_or_else(|| "contactGroups/created".to_owned());
        Box::pin(async move { Ok(Some(rid)) })
    }
}

#[tokio::test]
async fn hub_sync_reconciles_pulled_and_pushed_groups_and_avatars()
-> Result<(), Box<dyn std::error::Error>> {
    let pushed_groups = Arc::new(Mutex::new(Vec::new()));
    let client = Arc::new(GroupAndAvatarMock {
        pushed_groups: Arc::clone(&pushed_groups),
    });
    let mut state = HubState {
        accounts: vec![AccountConfig {
            id: "google-g".to_owned(),
            name: "Google G".to_owned(),
            provider: ProviderKind::Google,
            enabled: true,
            sync_direction: SyncDirection::TwoWay,
            auto_sync_minutes: 15,
            account_profile: AccountProfile::All,
            scoped_groups: Vec::new(),
            last_error: None,
        }],
        ..HubState::default()
    };
    let mut connectors: HashMap<String, Arc<dyn ProviderClient>> = HashMap::new();
    connectors.insert("google-g".to_owned(), client);
    let mut creds = HashMap::new();
    creds.insert("google-g".to_owned(), oauth_creds());

    HubSyncEngine::new()
        .sync_with_connectors(
            &mut state,
            &connectors,
            &creds,
            SyncRunParams {
                provider_filter: None,
                force: false,
                now: Utc::now(),
            },
        )
        .await?;

    assert_eq!(state.groups.len(), 1);
    assert_eq!(state.groups[0].name, "Team");
    assert_eq!(state.groups[0].members.len(), 1);
    assert_eq!(state.contacts[0].groups, vec![state.groups[0].id]);
    assert_eq!(
        state.contacts[0].avatar_hash.as_deref(),
        Some("hash-avatar-1")
    );
    let pushed = pushed_groups.lock().map_err(|e| e.to_string())?.clone();
    assert_eq!(pushed.len(), 1);
    assert_eq!(pushed[0].0, "Team");
    assert_eq!(pushed[0].1, vec!["people/g1"]);
    Ok(())
}
