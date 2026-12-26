//! Microsoft 365 Graph API connector (Categories <-> ContactGroups, <=512x512 JPEG photos,
//! and pre-create duplicate consolidation).

use std::collections::{BTreeMap, HashSet};
use std::time::Duration;

use chrono::DateTime;
use contactscraft_core::{
    AddressEntry, CanonicalContact, EmailEntry, PhoneEntry, ProviderKind, ProviderLink,
    normalize_email, normalize_phone_e164, phone_match_keys,
};
use serde_json::{Value, json};

use crate::oauth::build_sync_http_client;
use crate::photo::{compute_photo_sha256, prepare_m365_photo_jpeg};
use crate::types::{
    BoxFuture, ProviderClient, ProviderCredentials, PullResult, PushResult, RemoteContactRecord,
    RemoteGroupRecord, SyncError,
};

/// Default Microsoft Graph v1.0 base URL.
pub const GRAPH_API_BASE: &str = "https://graph.microsoft.com/v1.0";

fn parse_graph_address(label: &str, obj: &Value) -> Option<AddressEntry> {
    let street = obj
        .get("street")
        .and_then(Value::as_str)
        .filter(|s| !s.trim().is_empty())
        .map(str::to_owned);
    let city = obj
        .get("city")
        .and_then(Value::as_str)
        .filter(|s| !s.trim().is_empty())
        .map(str::to_owned);
    let state = obj
        .get("state")
        .and_then(Value::as_str)
        .filter(|s| !s.trim().is_empty())
        .map(str::to_owned);
    let zip = obj
        .get("postalCode")
        .and_then(Value::as_str)
        .filter(|s| !s.trim().is_empty())
        .map(str::to_owned);
    let country = obj
        .get("countryOrRegion")
        .and_then(Value::as_str)
        .filter(|s| !s.trim().is_empty())
        .map(str::to_owned);
    if street.is_none() && city.is_none() && state.is_none() && zip.is_none() && country.is_none() {
        return None;
    }
    let formatted_parts: Vec<&str> = [
        street.as_deref(),
        city.as_deref(),
        state.as_deref(),
        zip.as_deref(),
        country.as_deref(),
    ]
    .into_iter()
    .flatten()
    .collect();
    let formatted = formatted_parts.join(", ");
    Some(AddressEntry {
        label: label.to_owned(),
        street,
        city,
        state,
        zip,
        country,
        formatted: Some(formatted),
    })
}

/// Convert a Microsoft Graph contact JSON item into a `RemoteContactRecord`.
#[must_use]
pub fn graph_json_to_record(item: &Value) -> Option<RemoteContactRecord> {
    let remote_id = item.get("id")?.as_str()?.trim().to_owned();
    if remote_id.is_empty() {
        return None;
    }
    let etag = item
        .get("@odata.etag")
        .and_then(Value::as_str)
        .map(str::to_owned);
    let first_name = item
        .get("givenName")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_owned();
    let last_name = item
        .get("surname")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_owned();
    let nick_name = item
        .get("nickName")
        .and_then(Value::as_str)
        .map(str::to_owned);
    let company = item
        .get("companyName")
        .and_then(Value::as_str)
        .map(str::to_owned);
    let title = item
        .get("jobTitle")
        .and_then(Value::as_str)
        .map(str::to_owned);
    let notes = item
        .get("personalNotes")
        .and_then(Value::as_str)
        .map(str::to_owned);

    let emails = item
        .get("emailAddresses")
        .and_then(Value::as_array)
        .map(|arr| {
            arr.iter()
                .filter_map(|e| {
                    let addr = e.get("address")?.as_str()?.trim();
                    (!addr.is_empty()).then(|| EmailEntry {
                        label: "Work".to_owned(),
                        email: addr.to_owned(),
                    })
                })
                .collect()
        })
        .unwrap_or_default();

    let mut phones = Vec::new();
    if let Some(m) = item
        .get("mobilePhone")
        .and_then(Value::as_str)
        .filter(|s| !s.trim().is_empty())
    {
        phones.push(PhoneEntry {
            label: "Mobile".to_owned(),
            number: m.trim().to_owned(),
            country_code: None,
        });
    }
    for (field, label) in [("businessPhones", "Work"), ("homePhones", "Home")] {
        if let Some(arr) = item.get(field).and_then(Value::as_array) {
            for p in arr {
                if let Some(num) = p.as_str().filter(|s| !s.trim().is_empty()) {
                    phones.push(PhoneEntry {
                        label: label.to_owned(),
                        number: num.trim().to_owned(),
                        country_code: None,
                    });
                }
            }
        }
    }

    let mut addresses = Vec::new();
    for (field, label) in [("homeAddress", "Home"), ("businessAddress", "Work")] {
        if let Some(obj) = item.get(field)
            && let Some(addr) = parse_graph_address(label, obj)
        {
            addresses.push(addr);
        }
    }

    let group_refs = item
        .get("categories")
        .and_then(Value::as_array)
        .map(|arr| {
            arr.iter()
                .filter_map(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_default();

    let birthday = item
        .get("birthday")
        .and_then(Value::as_str)
        .and_then(|s| s.get(..10))
        .filter(|s| s.len() == 10 && s.contains('-'))
        .map(str::to_owned);

    let updated_at = item
        .get("lastModifiedDateTime")
        .and_then(Value::as_str)
        .and_then(|s| DateTime::parse_from_rfc3339(s).ok())
        .map(|dt| dt.to_utc());

    Some(RemoteContactRecord {
        provider: Some(ProviderKind::M365),
        remote_id,
        etag,
        deleted: false,
        first_name,
        last_name,
        nick_name,
        company,
        title,
        emails,
        phones,
        addresses,
        birthday,
        notes,
        group_refs,
        updated_at,
        ..RemoteContactRecord::default()
    })
}

/// Percent-encode a Graph contact ID for safe interpolation inside a URL path segment.
fn encode_path_segment(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len());
    for byte in raw.bytes() {
        let safe = byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.' | b'~');
        if safe {
            out.push(byte as char);
        } else {
            out.push_str(&format!("%{byte:02X}"));
        }
    }
    out
}

/// Serialize a `CanonicalContact` and its unified group names into a Microsoft Graph contact JSON body.
#[must_use]
pub fn canonical_to_graph_payload(contact: &CanonicalContact, group_names: &[String]) -> Value {
    let mut mobile: Option<String> = None;
    let mut business: Vec<String> = Vec::new();
    let mut home: Vec<String> = Vec::new();

    for p in &contact.phones {
        let e164 = normalize_phone_e164(&p.number, p.country_code.as_deref());
        let label = p.label.trim().to_ascii_lowercase();
        if label == "mobile" && mobile.is_none() {
            mobile = Some(e164);
        } else if label == "home" && home.len() < 2 {
            home.push(e164);
        } else if business.len() < 2 {
            business.push(e164);
        } else if home.len() < 2 {
            home.push(e164);
        }
    }

    let display = format!("{} {}", contact.first_name.trim(), contact.last_name.trim())
        .trim()
        .to_owned();
    let mut body = json!({
        "givenName": contact.first_name,
        "surname": contact.last_name,
        "displayName": display,
        "nickName": contact.nick_name,
        "companyName": contact.company,
        "jobTitle": contact.title,
        "personalNotes": contact.notes,
        "emailAddresses": contact.emails.iter().map(|e| json!({
            "address": e.email,
            "name": display,
        })).collect::<Vec<_>>(),
        "businessPhones": business,
        "homePhones": home,
        "categories": group_names,
    });
    if let Some(m) = mobile {
        body["mobilePhone"] = json!(m);
    }
    if let Some(bday) = contact.birthday.as_deref()
        && bday.len() == 10
        && !bday.starts_with("--")
    {
        body["birthday"] = json!(format!("{bday}T00:00:00Z"));
    }
    if let Some(addr) = contact.addresses.first() {
        let field = if addr.label.eq_ignore_ascii_case("home") {
            "homeAddress"
        } else {
            "businessAddress"
        };
        body[field] = json!({
            "street": addr.street,
            "city": addr.city,
            "state": addr.state,
            "postalCode": addr.zip,
            "countryOrRegion": addr.country,
        });
    }
    body
}

/// Match an unlinked canonical contact against existing Graph contacts to avoid creating duplicates.
#[must_use]
pub fn find_existing_m365_match(
    contact: &CanonicalContact,
    existing: &[RemoteContactRecord],
) -> Option<String> {
    let emails: HashSet<String> = contact
        .emails
        .iter()
        .map(|e| normalize_email(&e.email))
        .filter(|s| !s.is_empty())
        .collect();
    let phones: HashSet<String> = contact
        .phones
        .iter()
        .flat_map(|p| phone_match_keys(&p.number, p.country_code.as_deref()))
        .collect();

    for rec in existing {
        if rec.deleted {
            continue;
        }
        if rec
            .emails
            .iter()
            .any(|e| emails.contains(&normalize_email(&e.email)))
        {
            return Some(rec.remote_id.clone());
        }
        if rec.phones.iter().any(|p| {
            phone_match_keys(&p.number, p.country_code.as_deref())
                .iter()
                .any(|k| phones.contains(k))
        }) {
            return Some(rec.remote_id.clone());
        }
    }
    None
}

/// Pure-Rust Microsoft 365 Graph API connector.
#[derive(Clone)]
pub struct M365Connector {
    client: reqwest::Client,
    api_base: String,
}

impl Default for M365Connector {
    fn default() -> Self {
        Self::new(GRAPH_API_BASE)
    }
}

impl M365Connector {
    /// Construct a Microsoft 365 Graph connector targeting `api_base`.
    #[must_use]
    pub fn new(api_base: &str) -> Self {
        Self {
            client: build_sync_http_client(),
            api_base: api_base.trim_end_matches('/').to_owned(),
        }
    }

    fn bearer(creds: &ProviderCredentials) -> Result<&str, SyncError> {
        creds
            .access_token()
            .filter(|t| !t.is_empty())
            .ok_or_else(|| SyncError::Auth("M365 connector requires OAuth2 token".to_owned()))
    }

    async fn send_with_backoff(
        &self,
        make_req: impl Fn() -> reqwest::RequestBuilder,
    ) -> Result<reqwest::Response, SyncError> {
        const BACKOFF_MS: [u64; 3] = [1_000, 3_000, 8_000];
        let mut attempt = 0usize;
        loop {
            let resp = make_req()
                .send()
                .await
                .map_err(|e| SyncError::Http(e.to_string()))?;
            if resp.status().as_u16() == 429 && attempt < BACKOFF_MS.len() {
                let retry_ms = resp
                    .headers()
                    .get(reqwest::header::RETRY_AFTER)
                    .and_then(|v| v.to_str().ok())
                    .and_then(|s| s.trim().parse::<u64>().ok())
                    .map(|secs| secs.clamp(1, 120) * 1000)
                    .unwrap_or(BACKOFF_MS[attempt]);
                attempt += 1;
                tokio::time::sleep(Duration::from_millis(retry_ms)).await;
                continue;
            }
            return Ok(resp);
        }
    }

    async fn download_photo(&self, token: &str, encoded_id: &str) -> Option<Vec<u8>> {
        let url = format!("{}/me/contacts/{encoded_id}/photo/$value", self.api_base);
        let resp = self.client.get(&url).bearer_auth(token).send().await.ok()?;
        if !resp.status().is_success() {
            return None;
        }
        let bytes = resp.bytes().await.ok()?;
        (!bytes.is_empty()).then(|| bytes.to_vec())
    }

    /// Pull contacts via `/me/contacts/delta` (falling back to `/me/contacts?$top=100` if delta
    /// returns 404/405), tracking `@removed` deletions and `@odata.deltaLink`.
    pub async fn pull_contacts(
        &self,
        creds: &ProviderCredentials,
    ) -> Result<PullResult, SyncError> {
        self.pull_contacts_with_token(creds, None).await
    }

    /// Incremental variant of `pull_contacts` accepting a prior `@odata.deltaLink`.
    pub async fn pull_contacts_with_token(
        &self,
        creds: &ProviderCredentials,
        sync_token: Option<&str>,
    ) -> Result<PullResult, SyncError> {
        let token = Self::bearer(creds)?;
        let mut next_url = match sync_token.filter(|s| s.starts_with("http")) {
            Some(delta) => Some(delta.to_owned()),
            None => Some(format!("{}/me/contacts/delta", self.api_base)),
        };
        let mut tried_fallback = false;
        let mut next_sync_token: Option<String> = None;
        let mut deleted_remote_ids = Vec::new();
        let mut records = Vec::new();
        let mut group_members: BTreeMap<String, Vec<String>> = BTreeMap::new();

        while let Some(url) = next_url {
            let resp = self
                .send_with_backoff(|| self.client.get(&url).bearer_auth(token))
                .await?;
            let status = resp.status().as_u16();
            if matches!(status, 404 | 405) && !tried_fallback && url.contains("/delta") {
                tried_fallback = true;
                next_url = Some(format!("{}/me/contacts?$top=100", self.api_base));
                continue;
            }
            if !resp.status().is_success() {
                return Err(SyncError::Http(format!(
                    "M365 GET /me/contacts HTTP {status}"
                )));
            }
            let body: Value = resp
                .json()
                .await
                .map_err(|e| SyncError::Http(e.to_string()))?;
            if let Some(items) = body.get("value").and_then(Value::as_array) {
                for item in items {
                    if item.get("@removed").is_some() {
                        if let Some(rid) = item.get("id").and_then(Value::as_str) {
                            deleted_remote_ids.push(rid.to_owned());
                        }
                        continue;
                    }
                    if let Some(mut rec) = graph_json_to_record(item) {
                        let encoded = encode_path_segment(&rec.remote_id);
                        if let Some(bytes) = self.download_photo(token, &encoded).await {
                            rec.avatar_hash = Some(compute_photo_sha256(&bytes));
                            rec.avatar_bytes = Some(bytes);
                        }
                        for cat in &rec.group_refs {
                            group_members
                                .entry(cat.clone())
                                .or_default()
                                .push(rec.remote_id.clone());
                        }
                        records.push(rec);
                    }
                }
            }
            if let Some(delta_link) = body.get("@odata.deltaLink").and_then(Value::as_str) {
                next_sync_token = Some(delta_link.to_owned());
            }
            next_url = body
                .get("@odata.nextLink")
                .and_then(Value::as_str)
                .map(str::to_owned);
        }

        let groups = group_members
            .into_iter()
            .map(|(name, member_remote_ids)| RemoteGroupRecord {
                remote_id: name.clone(),
                name,
                member_remote_ids,
            })
            .collect();

        Ok(PullResult {
            records,
            deleted_remote_ids,
            next_sync_token,
            groups,
        })
    }

    /// Push a canonical contact via `POST /me/contacts` or `PATCH /me/contacts/{id}` and
    /// upload changed avatar bytes via `PUT /me/contacts/{id}/photo/$value` (`<= 512x512` JPEG).
    pub async fn push_contact(
        &self,
        creds: &ProviderCredentials,
        contact: &CanonicalContact,
        existing_link: Option<&ProviderLink>,
        existing_remote: &[RemoteContactRecord],
        group_names: &[String],
    ) -> Result<PushResult, SyncError> {
        let token = Self::bearer(creds)?;
        let payload = canonical_to_graph_payload(contact, group_names);
        let target_id = existing_link
            .map(|l| l.remote_id.clone())
            .filter(|id| !id.trim().is_empty())
            .or_else(|| find_existing_m365_match(contact, existing_remote));

        let (remote_id, etag) = if let Some(id) = target_id {
            let encoded = encode_path_segment(&id);
            let url = format!("{}/me/contacts/{encoded}", self.api_base);
            let resp = self
                .send_with_backoff(|| self.client.patch(&url).bearer_auth(token).json(&payload))
                .await?;
            if !resp.status().is_success() {
                return Err(SyncError::Http(format!(
                    "M365 PATCH /me/contacts HTTP {}",
                    resp.status().as_u16()
                )));
            }
            let body: Value = resp.json().await.unwrap_or(Value::Null);
            let next_etag = body
                .get("@odata.etag")
                .and_then(Value::as_str)
                .map(str::to_owned);
            (id, next_etag)
        } else {
            let url = format!("{}/me/contacts", self.api_base);
            let resp = self
                .client
                .post(&url)
                .bearer_auth(token)
                .json(&payload)
                .send()
                .await
                .map_err(|e| SyncError::Http(e.to_string()))?;
            if !resp.status().is_success() {
                return Err(SyncError::Http(format!(
                    "M365 POST /me/contacts HTTP {}",
                    resp.status().as_u16()
                )));
            }
            let body: Value = resp
                .json()
                .await
                .map_err(|e| SyncError::Http(e.to_string()))?;
            let id = body
                .get("id")
                .and_then(Value::as_str)
                .ok_or_else(|| SyncError::Http("M365 create response missing id".to_owned()))?
                .to_owned();
            let next_etag = body
                .get("@odata.etag")
                .and_then(Value::as_str)
                .map(str::to_owned);
            (id, next_etag)
        };

        let mut synced_avatar_hash = existing_link.and_then(|l| l.last_synced_avatar_hash.clone());
        if let Some(raw_photo) = contact.avatar_bytes.as_deref()
            && contact.avatar_hash.as_deref() != synced_avatar_hash.as_deref()
        {
            let jpeg = prepare_m365_photo_jpeg(raw_photo)?;
            let encoded = encode_path_segment(&remote_id);
            let photo_url = format!("{}/me/contacts/{encoded}/photo/$value", self.api_base);
            let resp = self
                .send_with_backoff(|| {
                    self.client
                        .put(&photo_url)
                        .bearer_auth(token)
                        .header("Content-Type", "image/jpeg")
                        .body(jpeg.clone())
                })
                .await?;
            if !resp.status().is_success() {
                return Err(SyncError::Http(format!(
                    "M365 photo upload HTTP {}",
                    resp.status().as_u16()
                )));
            }
            synced_avatar_hash = contact.avatar_hash.clone();
        }

        Ok(PushResult {
            remote_id,
            etag,
            raw_vcard: None,
            conflict: false,
            synced_avatar_hash,
            skipped: false,
            skip_reason: None,
            metadata: BTreeMap::new(),
        })
    }

    /// Delete a contact from Microsoft 365 Graph (`204`/`404` treated as success).
    pub async fn delete_contact_remote(
        &self,
        creds: &ProviderCredentials,
        remote_id: &str,
    ) -> Result<bool, SyncError> {
        let token = Self::bearer(creds)?;
        let encoded = encode_path_segment(remote_id);
        let url = format!("{}/me/contacts/{encoded}", self.api_base);
        let resp = self
            .send_with_backoff(|| self.client.delete(&url).bearer_auth(token))
            .await?;
        let code = resp.status().as_u16();
        if resp.status().is_success() || code == 404 {
            Ok(true)
        } else {
            Err(SyncError::Http(format!(
                "M365 DELETE failed with HTTP {code}"
            )))
        }
    }
}

impl ProviderClient for M365Connector {
    fn provider(&self) -> ProviderKind {
        ProviderKind::M365
    }

    fn pull<'a>(
        &'a self,
        creds: &'a ProviderCredentials,
        sync_token: Option<&'a str>,
    ) -> BoxFuture<'a, Result<PullResult, SyncError>> {
        Box::pin(self.pull_contacts_with_token(creds, sync_token))
    }

    fn push<'a>(
        &'a self,
        creds: &'a ProviderCredentials,
        contact: &'a CanonicalContact,
        existing_link: Option<&'a ProviderLink>,
        existing_remote: &'a [RemoteContactRecord],
        group_names: &'a [String],
    ) -> BoxFuture<'a, Result<PushResult, SyncError>> {
        Box::pin(self.push_contact(creds, contact, existing_link, existing_remote, group_names))
    }

    fn delete_contact<'a>(
        &'a self,
        creds: &'a ProviderCredentials,
        remote_id: &'a str,
    ) -> BoxFuture<'a, Result<bool, SyncError>> {
        Box::pin(self.delete_contact_remote(creds, remote_id))
    }
}
