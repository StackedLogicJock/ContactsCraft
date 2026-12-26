//! Google People API connector enforcing ETag source filtering, batch dedup,
//! HTTP status checking on batchDelete, 429 backoff, and photo loop protection.

use std::collections::{BTreeMap, HashSet};
use std::time::Duration;

use base64::Engine as _;
use base64::engine::general_purpose::STANDARD as BASE64_STANDARD;
use contactscraft_core::{
    AddressEntry, CanonicalContact, EmailEntry, PhoneEntry, ProviderKind, ProviderLink,
    normalize_email, normalize_phone_e164, phone_match_keys,
};
use serde_json::{Value, json};

use crate::oauth::build_sync_http_client;
use crate::photo::compute_photo_sha256;
use crate::types::{
    BoxFuture, ProviderClient, ProviderCredentials, PullResult, PushResult, RemoteContactRecord,
    RemoteGroupRecord, SyncError,
};

/// Default Google People API v1 base URL.
pub const GOOGLE_PEOPLE_API_BASE: &str = "https://people.googleapis.com/v1";

/// Batch size limits documented by Google People API.
pub const GOOGLE_BATCH_CREATE_CHUNK_SIZE: usize = 200;
pub const GOOGLE_BATCH_UPDATE_CHUNK_SIZE: usize = 200;
pub const GOOGLE_BATCH_DELETE_CHUNK_SIZE: usize = 500;

/// Person fields requested during `connections.list`.
pub const GOOGLE_PERSON_FIELDS: &str = "names,nicknames,emailAddresses,phoneNumbers,organizations,addresses,biographies,birthdays,photos,memberships,metadata";

const SYSTEM_GROUPS: &[&str] = &[
    "contactGroups/myContacts",
    "contactGroups/starred",
    "contactGroups/all",
    "contactGroups/friends",
    "contactGroups/family",
    "contactGroups/coworkers",
    "contactGroups/blocked",
    "contactGroups/chatBuddies",
    "contactGroups/chatContacts",
];

/// Return `true` if the Google contactGroup resource name is a system group.
#[must_use]
pub fn is_system_group_resource(resource_name: &str) -> bool {
    SYSTEM_GROUPS.contains(&resource_name.trim())
}

/// Extract ETag strictly from `metadata.sources[]` entries with `type == "CONTACT"`.
#[must_use]
pub fn extract_google_contact_source_etag(person: &Value) -> Option<String> {
    let sources = person.get("metadata")?.get("sources")?.as_array()?;
    for src in sources {
        let src_type = src.get("type").and_then(Value::as_str).unwrap_or("");
        if src_type == "CONTACT"
            && let Some(etag) = src.get("etag").and_then(Value::as_str)
            && !etag.trim().is_empty()
        {
            return Some(etag.trim().to_owned());
        }
    }
    None
}

/// Parse a Google People API `person` JSON object into a `RemoteContactRecord`.
#[must_use]
pub fn person_json_to_record(person: &Value) -> Option<RemoteContactRecord> {
    let remote_id = person.get("resourceName")?.as_str()?.trim().to_owned();
    if remote_id.is_empty() {
        return None;
    }
    let deleted = person
        .get("metadata")
        .and_then(|m| m.get("deleted"))
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let etag = extract_google_contact_source_etag(person);

    let (first_name, last_name) = person
        .get("names")
        .and_then(Value::as_array)
        .and_then(|arr| arr.first())
        .map(|n| {
            (
                n.get("givenName")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_owned(),
                n.get("familyName")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_owned(),
            )
        })
        .unwrap_or_default();

    let nick_name = person
        .get("nicknames")
        .and_then(Value::as_array)
        .and_then(|arr| arr.first())
        .and_then(|n| n.get("value"))
        .and_then(Value::as_str)
        .map(str::to_owned);

    let (company, title) = person
        .get("organizations")
        .and_then(Value::as_array)
        .and_then(|arr| arr.first())
        .map(|o| {
            (
                o.get("name").and_then(Value::as_str).map(str::to_owned),
                o.get("title").and_then(Value::as_str).map(str::to_owned),
            )
        })
        .unwrap_or((None, None));

    let emails = person
        .get("emailAddresses")
        .and_then(Value::as_array)
        .map(|arr| {
            arr.iter()
                .filter_map(|e| {
                    let val = e.get("value")?.as_str()?.trim();
                    if val.is_empty() {
                        return None;
                    }
                    let label = e.get("type").and_then(Value::as_str).unwrap_or("Other");
                    Some(EmailEntry {
                        label: label.to_owned(),
                        email: val.to_owned(),
                    })
                })
                .collect()
        })
        .unwrap_or_default();

    let phones = person
        .get("phoneNumbers")
        .and_then(Value::as_array)
        .map(|arr| {
            arr.iter()
                .filter_map(|p| {
                    let val = p.get("value")?.as_str()?.trim();
                    if val.is_empty() {
                        return None;
                    }
                    let label = p.get("type").and_then(Value::as_str).unwrap_or("Mobile");
                    Some(PhoneEntry {
                        label: label.to_owned(),
                        number: val.to_owned(),
                        country_code: None,
                    })
                })
                .collect()
        })
        .unwrap_or_default();

    let addresses = person
        .get("addresses")
        .and_then(Value::as_array)
        .map(|arr| {
            arr.iter()
                .map(|a| AddressEntry {
                    label: a
                        .get("type")
                        .and_then(Value::as_str)
                        .unwrap_or("Other")
                        .to_owned(),
                    street: a
                        .get("streetAddress")
                        .and_then(Value::as_str)
                        .map(str::to_owned),
                    city: a.get("city").and_then(Value::as_str).map(str::to_owned),
                    state: a.get("region").and_then(Value::as_str).map(str::to_owned),
                    zip: a
                        .get("postalCode")
                        .and_then(Value::as_str)
                        .map(str::to_owned),
                    country: a.get("country").and_then(Value::as_str).map(str::to_owned),
                    formatted: a
                        .get("formattedValue")
                        .and_then(Value::as_str)
                        .map(str::to_owned),
                })
                .collect()
        })
        .unwrap_or_default();

    let notes = person
        .get("biographies")
        .and_then(Value::as_array)
        .and_then(|arr| arr.first())
        .and_then(|b| b.get("value"))
        .and_then(Value::as_str)
        .map(str::to_owned);

    let birthday = person
        .get("birthdays")
        .and_then(Value::as_array)
        .and_then(|arr| arr.first())
        .and_then(|b| b.get("date"))
        .and_then(|d| {
            let m = d.get("month").and_then(Value::as_u64)?;
            let day = d.get("day").and_then(Value::as_u64)?;
            match d.get("year").and_then(Value::as_u64) {
                Some(y) if y > 0 => Some(format!("{y:04}-{m:02}-{day:02}")),
                _ => Some(format!("--{m:02}-{day:02}")),
            }
        });

    let group_refs = person
        .get("memberships")
        .and_then(Value::as_array)
        .map(|arr| {
            arr.iter()
                .filter_map(|m| {
                    m.get("contactGroupMembership")
                        .and_then(|g| g.get("contactGroupResourceName"))
                        .and_then(Value::as_str)
                        .filter(|rn| !is_system_group_resource(rn))
                        .map(str::to_owned)
                })
                .collect()
        })
        .unwrap_or_default();

    let mut metadata = BTreeMap::new();
    if let Some(photo_url) = person
        .get("photos")
        .and_then(Value::as_array)
        .and_then(|arr| {
            arr.iter().find(|p| {
                !p.get("default").and_then(Value::as_bool).unwrap_or(false)
                    && p.get("url")
                        .and_then(Value::as_str)
                        .is_some_and(|u| !u.is_empty())
            })
        })
        .and_then(|p| p.get("url"))
        .and_then(Value::as_str)
    {
        metadata.insert("photo_url".to_owned(), photo_url.to_owned());
    }

    Some(RemoteContactRecord {
        provider: Some(ProviderKind::Google),
        remote_id,
        etag,
        deleted,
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
        metadata,
        ..RemoteContactRecord::default()
    })
}

fn clean_google_type(raw: &str) -> Option<String> {
    let cleaned: String = raw
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || matches!(c, ' ' | '_' | '-'))
        .collect();
    let lower = cleaned.trim().to_ascii_lowercase();
    if lower.is_empty() {
        None
    } else if lower == "cell" {
        Some("mobile".to_owned())
    } else {
        Some(lower.chars().take(32).collect())
    }
}

/// Serialize a `CanonicalContact` into a sanitized Google People API `person` JSON payload.
/// Strips empty entries and never emits `null` subfields.
#[must_use]
pub fn canonical_to_google_person_payload(contact: &CanonicalContact, etag: Option<&str>) -> Value {
    let mut body = serde_json::Map::new();

    let first = contact.first_name.trim();
    let last = contact.last_name.trim();
    if !first.is_empty() || !last.is_empty() {
        let mut name_obj = serde_json::Map::new();
        if !first.is_empty() {
            name_obj.insert("givenName".to_owned(), json!(first));
        }
        if !last.is_empty() {
            name_obj.insert("familyName".to_owned(), json!(last));
        }
        body.insert(
            "names".to_owned(),
            Value::Array(vec![Value::Object(name_obj)]),
        );
    }

    let emails: Vec<Value> = contact
        .emails
        .iter()
        .filter_map(|e| {
            let val = e.email.trim();
            if val.is_empty() {
                return None;
            }
            let mut obj = serde_json::Map::new();
            obj.insert("value".to_owned(), json!(val));
            if let Some(t) = clean_google_type(&e.label) {
                obj.insert("type".to_owned(), json!(t));
            }
            Some(Value::Object(obj))
        })
        .collect();
    if !emails.is_empty() {
        body.insert("emailAddresses".to_owned(), Value::Array(emails));
    }

    let phones: Vec<Value> = contact
        .phones
        .iter()
        .filter_map(|p| {
            let raw = p.number.trim();
            if raw.is_empty() {
                return None;
            }
            let normalized = normalize_phone_e164(raw, p.country_code.as_deref());
            if normalized.trim().is_empty() {
                return None;
            }
            let mut obj = serde_json::Map::new();
            obj.insert("value".to_owned(), json!(normalized));
            if let Some(t) = clean_google_type(&p.label) {
                obj.insert("type".to_owned(), json!(t));
            }
            Some(Value::Object(obj))
        })
        .collect();
    if !phones.is_empty() {
        body.insert("phoneNumbers".to_owned(), Value::Array(phones));
    }

    let addresses: Vec<Value> = contact
        .addresses
        .iter()
        .filter_map(|a| {
            let mut obj = serde_json::Map::new();
            for (key, val) in [
                ("streetAddress", a.street.as_deref()),
                ("city", a.city.as_deref()),
                ("region", a.state.as_deref()),
                ("postalCode", a.zip.as_deref()),
                ("country", a.country.as_deref()),
            ] {
                if let Some(s) = val.map(str::trim).filter(|s| !s.is_empty()) {
                    obj.insert(key.to_owned(), json!(s));
                }
            }
            if obj.is_empty() {
                return None;
            }
            if let Some(t) = clean_google_type(&a.label) {
                obj.insert("type".to_owned(), json!(t));
            }
            Some(Value::Object(obj))
        })
        .collect();
    if !addresses.is_empty() {
        body.insert("addresses".to_owned(), Value::Array(addresses));
    }

    if let Some(nick) = contact
        .nick_name
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
    {
        body.insert("nicknames".to_owned(), json!([{ "value": nick }]));
    }
    let company = contact
        .company
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty());
    let title = contact
        .title
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty());
    if company.is_some() || title.is_some() {
        let mut org = serde_json::Map::new();
        if let Some(c) = company {
            org.insert("name".to_owned(), json!(c));
        }
        if let Some(t) = title {
            org.insert("title".to_owned(), json!(t));
        }
        body.insert(
            "organizations".to_owned(),
            Value::Array(vec![Value::Object(org)]),
        );
    }
    if let Some(notes) = contact
        .notes
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
    {
        body.insert(
            "biographies".to_owned(),
            json!([{ "value": notes, "contentType": "TEXT_PLAIN" }]),
        );
    }
    if let Some(bday) = contact.birthday.as_deref()
        && let Some(date_obj) = parse_google_birthday(bday)
    {
        body.insert("birthdays".to_owned(), json!([{ "date": date_obj }]));
    }
    if let Some(et) = etag.map(str::trim).filter(|s| !s.is_empty()) {
        body.insert("etag".to_owned(), json!(et));
    }
    Value::Object(body)
}

fn parse_google_birthday(bday: &str) -> Option<Value> {
    let trimmed = bday.trim();
    if let Some(rest) = trimmed.strip_prefix("--") {
        let (m, d) = rest.split_once('-')?;
        let month = m.parse::<u32>().ok()?;
        let day = d.parse::<u32>().ok()?;
        if !(1..=12).contains(&month) || !(1..=31).contains(&day) {
            return None;
        }
        return Some(json!({ "month": month, "day": day }));
    }
    let parts: Vec<&str> = trimmed.split('-').collect();
    if parts.len() == 3 {
        let year = parts[0].parse::<u32>().ok()?;
        let month = parts[1].parse::<u32>().ok()?;
        let day = parts[2].parse::<u32>().ok()?;
        if year == 0 || !(1..=12).contains(&month) || !(1..=31).contains(&day) {
            return None;
        }
        return Some(json!({ "year": year, "month": month, "day": day }));
    }
    None
}

async fn format_google_http_error(op: &str, resp: reqwest::Response) -> SyncError {
    let status = resp.status().as_u16();
    let text = resp.text().await.unwrap_or_default();
    let parsed_msg = serde_json::from_str::<Value>(&text)
        .ok()
        .and_then(|v| {
            v.get("error")
                .and_then(|e| e.get("message"))
                .and_then(Value::as_str)
                .map(str::to_owned)
        })
        .filter(|s| !s.trim().is_empty());
    let detail = parsed_msg
        .unwrap_or_else(|| text.trim().to_owned())
        .chars()
        .take(200)
        .collect::<String>();
    if detail.is_empty() {
        SyncError::Http(format!("Google {op} HTTP {status}"))
    } else {
        SyncError::Http(format!("Google {op} HTTP {status}: {detail}"))
    }
}

fn normalize_resource_name(rn: &str) -> String {
    let trimmed = rn.trim();
    if trimmed.starts_with("people/") {
        trimmed.to_owned()
    } else {
        format!("people/{trimmed}")
    }
}

/// Match an unlinked canonical contact against existing Google connections by normalized email,
/// last-10-digit phone, or normalized full name to prevent duplicate `batchCreateContacts`.
#[must_use]
pub fn find_existing_google_match(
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
    let full_name = format!("{} {}", contact.first_name.trim(), contact.last_name.trim())
        .trim()
        .to_ascii_lowercase();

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
        if !full_name.is_empty() && full_name != "unknown" {
            let rname = format!("{} {}", rec.first_name.trim(), rec.last_name.trim())
                .trim()
                .to_ascii_lowercase();
            if rname == full_name {
                return Some(rec.remote_id.clone());
            }
        }
    }
    None
}

/// Pure-Rust Google People API v1 connector.
#[derive(Clone)]
pub struct GoogleConnector {
    client: reqwest::Client,
    api_base: String,
    backoff_ms: Vec<u64>,
}

impl Default for GoogleConnector {
    fn default() -> Self {
        Self::new(GOOGLE_PEOPLE_API_BASE)
    }
}

impl GoogleConnector {
    /// Construct a Google connector targeting `api_base` with default `(5, 15, 35, 65)`s 429 backoff.
    #[must_use]
    pub fn new(api_base: &str) -> Self {
        Self {
            client: build_sync_http_client(),
            api_base: api_base.trim_end_matches('/').to_owned(),
            backoff_ms: vec![5_000, 15_000, 35_000, 65_000],
        }
    }

    /// Override retry backoff schedule (primarily for fast mock-HTTP tests).
    #[must_use]
    pub fn with_backoff_ms(mut self, backoff_ms: Vec<u64>) -> Self {
        self.backoff_ms = backoff_ms;
        self
    }

    fn bearer(creds: &ProviderCredentials) -> Result<&str, SyncError> {
        creds
            .access_token()
            .filter(|t| !t.is_empty())
            .ok_or_else(|| SyncError::Auth("Google connector requires OAuth2 token".to_owned()))
    }

    async fn send_with_backoff(
        &self,
        make_req: impl Fn() -> reqwest::RequestBuilder,
    ) -> Result<reqwest::Response, SyncError> {
        let mut attempt = 0usize;
        loop {
            let resp = make_req()
                .send()
                .await
                .map_err(|e| SyncError::Http(e.to_string()))?;
            if resp.status().as_u16() == 429 && attempt < self.backoff_ms.len() {
                let retry_after_ms = resp
                    .headers()
                    .get(reqwest::header::RETRY_AFTER)
                    .and_then(|v| v.to_str().ok())
                    .and_then(|s| s.trim().parse::<u64>().ok())
                    .map(|secs| secs.clamp(1, 120) * 1000);
                let wait_ms = retry_after_ms.unwrap_or(self.backoff_ms[attempt]);
                attempt += 1;
                tokio::time::sleep(Duration::from_millis(wait_ms)).await;
                continue;
            }
            return Ok(resp);
        }
    }

    /// Pull paginated connections and user contact groups, automatically recovering once
    /// from HTTP `410 Gone` expired sync tokens.
    pub async fn pull_connections(
        &self,
        creds: &ProviderCredentials,
        sync_token: Option<&str>,
    ) -> Result<PullResult, SyncError> {
        let token = Self::bearer(creds)?;
        let mut active_sync_token = sync_token.filter(|s| !s.trim().is_empty());
        let mut retried_full = false;
        let mut records = Vec::new();
        let mut deleted_remote_ids = Vec::new();
        let mut page_token: Option<String> = None;
        let mut next_sync_token: Option<String> = None;

        loop {
            let url = format!("{}/people/me/connections", self.api_base);
            let resp = self
                .send_with_backoff(|| {
                    let mut req = self.client.get(&url).bearer_auth(token).query(&[
                        ("personFields", GOOGLE_PERSON_FIELDS),
                        ("pageSize", "1000"),
                        ("requestSyncToken", "true"),
                    ]);
                    if let Some(st) = active_sync_token {
                        req = req.query(&[("syncToken", st)]);
                    }
                    if let Some(pt) = page_token.as_deref() {
                        req = req.query(&[("pageToken", pt)]);
                    }
                    req
                })
                .await?;
            if resp.status().as_u16() == 410 && active_sync_token.is_some() && !retried_full {
                active_sync_token = None;
                page_token = None;
                records.clear();
                deleted_remote_ids.clear();
                retried_full = true;
                continue;
            }
            if !resp.status().is_success() {
                return Err(format_google_http_error("connections.list", resp).await);
            }
            let body: Value = resp
                .json()
                .await
                .map_err(|e| SyncError::Http(e.to_string()))?;
            if let Some(conns) = body.get("connections").and_then(Value::as_array) {
                for person in conns {
                    if let Some(mut rec) = person_json_to_record(person) {
                        if rec.deleted {
                            deleted_remote_ids.push(rec.remote_id);
                        } else {
                            if let Some(photo_url) = rec.metadata.get("photo_url").cloned()
                                && let Some(bytes) = self.download_photo(&photo_url).await
                            {
                                rec.avatar_hash = Some(compute_photo_sha256(&bytes));
                                rec.avatar_bytes = Some(bytes);
                            }
                            records.push(rec);
                        }
                    }
                }
            }
            if let Some(nst) = body.get("nextSyncToken").and_then(Value::as_str) {
                next_sync_token = Some(nst.to_owned());
            }
            match body.get("nextPageToken").and_then(Value::as_str) {
                Some(pt) if !pt.is_empty() => page_token = Some(pt.to_owned()),
                _ => break,
            }
        }

        let groups = self.pull_groups(token).await.unwrap_or_default();
        Ok(PullResult {
            records,
            deleted_remote_ids,
            next_sync_token,
            groups,
        })
    }

    async fn download_photo(&self, url: &str) -> Option<Vec<u8>> {
        let resp = self.client.get(url).send().await.ok()?;
        if !resp.status().is_success() {
            return None;
        }
        let bytes = resp.bytes().await.ok()?;
        (!bytes.is_empty()).then(|| bytes.to_vec())
    }

    async fn pull_groups(&self, token: &str) -> Result<Vec<RemoteGroupRecord>, SyncError> {
        let url = format!("{}/contactGroups", self.api_base);
        let resp = self
            .send_with_backoff(|| self.client.get(&url).bearer_auth(token))
            .await?;
        if !resp.status().is_success() {
            return Ok(Vec::new());
        }
        let body: Value = resp
            .json()
            .await
            .map_err(|e| SyncError::Http(e.to_string()))?;
        let groups = body
            .get("contactGroups")
            .and_then(Value::as_array)
            .map(|arr| {
                arr.iter()
                    .filter_map(|g| {
                        let rn = g.get("resourceName")?.as_str()?;
                        if is_system_group_resource(rn) {
                            return None;
                        }
                        let gtype = g.get("groupType").and_then(Value::as_str).unwrap_or("");
                        if gtype == "SYSTEM_CONTACT_GROUP" {
                            return None;
                        }
                        let name = g.get("name").and_then(Value::as_str).unwrap_or(rn);
                        Some(RemoteGroupRecord {
                            remote_id: rn.to_owned(),
                            name: name.to_owned(),
                            member_remote_ids: Vec::new(),
                        })
                    })
                    .collect()
            })
            .unwrap_or_default();
        Ok(groups)
    }

    async fn fetch_person_etag(&self, token: &str, resource_name: &str) -> Option<String> {
        let rn = normalize_resource_name(resource_name);
        let url = format!("{}/{rn}", self.api_base);
        let resp = self
            .send_with_backoff(|| {
                self.client
                    .get(&url)
                    .bearer_auth(token)
                    .query(&[("personFields", "metadata")])
            })
            .await
            .ok()?;
        if !resp.status().is_success() {
            return None;
        }
        let body: Value = resp.json().await.ok()?;
        extract_google_contact_source_etag(&body)
    }

    /// Deduplicate updates by `resourceName` and execute `people:batchUpdateContacts` in chunks of 200.
    pub async fn batch_update_contacts(
        &self,
        creds: &ProviderCredentials,
        updates: &[(String, Value)],
    ) -> Result<BTreeMap<String, Option<String>>, SyncError> {
        let token = Self::bearer(creds)?;
        let mut deduped: BTreeMap<String, Value> = BTreeMap::new();
        for (rn, payload) in updates {
            let norm_rn = normalize_resource_name(rn);
            let mut person = payload.clone();
            if let Some(obj) = person.as_object_mut() {
                obj.insert("resourceName".to_owned(), json!(norm_rn));
                obj.remove("metadata");
            }
            deduped.insert(norm_rn, person);
        }

        let entries: Vec<(String, Value)> = deduped.into_iter().collect();
        let mut etags = BTreeMap::new();
        for chunk in entries.chunks(GOOGLE_BATCH_UPDATE_CHUNK_SIZE) {
            let mut contacts_map = serde_json::Map::new();
            for (rn, payload) in chunk {
                contacts_map.insert(rn.clone(), payload.clone());
            }
            let body = json!({
                "contacts": contacts_map,
                "updateMask": "names,nicknames,emailAddresses,phoneNumbers,organizations,addresses,biographies,birthdays",
                "readMask": "metadata",
            });
            let url = format!("{}/people:batchUpdateContacts", self.api_base);
            let resp = self
                .send_with_backoff(|| self.client.post(&url).bearer_auth(token).json(&body))
                .await?;
            if !resp.status().is_success() {
                return Err(format_google_http_error("batchUpdateContacts", resp).await);
            }
            let json_body: Value = resp
                .json()
                .await
                .map_err(|e| SyncError::Http(e.to_string()))?;
            if let Some(results) = json_body.get("updateResult").and_then(Value::as_object) {
                for (rn, entry) in results {
                    let etag = entry
                        .get("person")
                        .and_then(extract_google_contact_source_etag);
                    etags.insert(rn.clone(), etag);
                }
            }
        }
        Ok(etags)
    }

    /// Create unlinked contacts via `people:batchCreateContacts` in chunks of 200.
    pub async fn batch_create_contacts(
        &self,
        creds: &ProviderCredentials,
        payloads: &[Value],
    ) -> Result<Vec<(String, Option<String>)>, SyncError> {
        let token = Self::bearer(creds)?;
        let mut created = Vec::new();
        for chunk in payloads.chunks(GOOGLE_BATCH_CREATE_CHUNK_SIZE) {
            let body = json!({
                "contacts": chunk.iter().map(|p| json!({ "contactPerson": p })).collect::<Vec<_>>(),
                "readMask": "metadata",
            });
            let url = format!("{}/people:batchCreateContacts", self.api_base);
            let resp = self
                .send_with_backoff(|| self.client.post(&url).bearer_auth(token).json(&body))
                .await?;
            if !resp.status().is_success() {
                return Err(format_google_http_error("batchCreateContacts", resp).await);
            }
            let json_body: Value = resp
                .json()
                .await
                .map_err(|e| SyncError::Http(e.to_string()))?;
            if let Some(arr) = json_body.get("createdPeople").and_then(Value::as_array) {
                for item in arr {
                    if let Some(person) = item.get("person")
                        && let Some(rn) = person.get("resourceName").and_then(Value::as_str)
                    {
                        created.push((rn.to_owned(), extract_google_contact_source_etag(person)));
                    }
                }
            }
        }
        Ok(created)
    }

    /// Delete contacts via `people:batchDeleteContacts` in chunks of 500, verifying HTTP status.
    pub async fn batch_delete_contacts(
        &self,
        creds: &ProviderCredentials,
        resource_names: &[String],
    ) -> Result<(), SyncError> {
        let token = Self::bearer(creds)?;
        for chunk in resource_names.chunks(GOOGLE_BATCH_DELETE_CHUNK_SIZE) {
            let body = json!({ "resourceNames": chunk });
            let url = format!("{}/people:batchDeleteContacts", self.api_base);
            let resp = self
                .send_with_backoff(|| self.client.post(&url).bearer_auth(token).json(&body))
                .await?;
            if !resp.status().is_success() {
                return Err(format_google_http_error("batchDeleteContacts", resp).await);
            }
        }
        Ok(())
    }

    /// Upload a contact photo via `updateContactPhoto`, returning the local `avatar_hash` on success
    /// so Google's JPEG re-encoding does not trigger infinite re-upload loops.
    pub async fn update_contact_photo(
        &self,
        creds: &ProviderCredentials,
        resource_name: &str,
        jpeg_bytes: &[u8],
        local_avatar_hash: Option<&str>,
    ) -> Result<Option<String>, SyncError> {
        let token = Self::bearer(creds)?;
        let url = format!("{}/{resource_name}:updateContactPhoto", self.api_base);
        let body = json!({
            "photoBytes": BASE64_STANDARD.encode(jpeg_bytes),
        });
        let resp = self
            .send_with_backoff(|| self.client.patch(&url).bearer_auth(token).json(&body))
            .await?;
        if !resp.status().is_success() {
            return Err(format_google_http_error("updateContactPhoto", resp).await);
        }
        Ok(local_avatar_hash.map(str::to_owned))
    }
}

impl ProviderClient for GoogleConnector {
    fn provider(&self) -> ProviderKind {
        ProviderKind::Google
    }

    fn pull<'a>(
        &'a self,
        creds: &'a ProviderCredentials,
        sync_token: Option<&'a str>,
    ) -> BoxFuture<'a, Result<PullResult, SyncError>> {
        Box::pin(self.pull_connections(creds, sync_token))
    }

    fn push<'a>(
        &'a self,
        creds: &'a ProviderCredentials,
        contact: &'a CanonicalContact,
        existing_link: Option<&'a ProviderLink>,
        existing_remote: &'a [RemoteContactRecord],
        _group_names: &'a [String],
    ) -> BoxFuture<'a, Result<PushResult, SyncError>> {
        Box::pin(async move {
            let matched_rn = existing_link
                .map(|l| l.remote_id.clone())
                .filter(|id| !id.trim().is_empty())
                .or_else(|| find_existing_google_match(contact, existing_remote));

            let (remote_id, etag) = if let Some(rn) = matched_rn {
                let norm_rn = normalize_resource_name(&rn);
                let mut known_etag = existing_link
                    .and_then(|l| l.etag.clone())
                    .filter(|s| !s.trim().is_empty())
                    .or_else(|| {
                        existing_remote
                            .iter()
                            .find(|r| normalize_resource_name(&r.remote_id) == norm_rn)
                            .and_then(|r| r.etag.clone())
                            .filter(|s| !s.trim().is_empty())
                    });
                if known_etag.is_none()
                    && let Ok(token) = Self::bearer(creds)
                {
                    known_etag = self.fetch_person_etag(token, &norm_rn).await;
                }
                let payload = canonical_to_google_person_payload(contact, known_etag.as_deref());
                let map = match self
                    .batch_update_contacts(creds, &[(norm_rn.clone(), payload)])
                    .await
                {
                    Ok(m) => m,
                    Err(SyncError::Http(msg))
                        if (msg.contains("HTTP 400") || msg.contains("HTTP 412"))
                            && let Ok(token) = Self::bearer(creds)
                            && let Some(fresh_etag) =
                                self.fetch_person_etag(token, &norm_rn).await
                            && known_etag.as_deref() != Some(fresh_etag.as_str()) =>
                    {
                        let retry_payload =
                            canonical_to_google_person_payload(contact, Some(&fresh_etag));
                        self.batch_update_contacts(creds, &[(norm_rn.clone(), retry_payload)])
                            .await?
                    }
                    Err(err) => return Err(err),
                };
                let next_etag = map.get(&norm_rn).cloned().flatten();
                (norm_rn, next_etag)
            } else {
                let payload = canonical_to_google_person_payload(contact, None);
                let created = self.batch_create_contacts(creds, &[payload]).await?;
                created.into_iter().next().ok_or_else(|| {
                    SyncError::Http("Google batchCreateContacts returned empty response".to_owned())
                })?
            };

            let mut synced_avatar_hash =
                existing_link.and_then(|l| l.last_synced_avatar_hash.clone());
            if let Some(photo_bytes) = contact.avatar_bytes.as_deref()
                && contact.avatar_hash.as_deref() != synced_avatar_hash.as_deref()
            {
                synced_avatar_hash = self
                    .update_contact_photo(
                        creds,
                        &remote_id,
                        photo_bytes,
                        contact.avatar_hash.as_deref(),
                    )
                    .await?;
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
        })
    }

    fn delete_contact<'a>(
        &'a self,
        creds: &'a ProviderCredentials,
        remote_id: &'a str,
    ) -> BoxFuture<'a, Result<bool, SyncError>> {
        Box::pin(async move {
            self.batch_delete_contacts(creds, &[remote_id.to_owned()])
                .await?;
            Ok(true)
        })
    }

    fn delete_group<'a>(
        &'a self,
        creds: &'a ProviderCredentials,
        remote_id: &'a str,
    ) -> BoxFuture<'a, Result<bool, SyncError>> {
        let rid = remote_id.to_owned();
        Box::pin(async move {
            let token = Self::bearer(creds)?;
            let url = format!("{}/{rid}", self.api_base);
            let resp = self
                .send_with_backoff(|| self.client.delete(&url).bearer_auth(token))
                .await?;
            let code = resp.status().as_u16();
            if resp.status().is_success() || code == 404 {
                Ok(true)
            } else {
                Err(SyncError::Http(format!(
                    "Google delete contactGroup HTTP {code}"
                )))
            }
        })
    }

    fn push_group<'a>(
        &'a self,
        creds: &'a ProviderCredentials,
        _group_id: &'a str,
        name: &'a str,
        existing_remote_id: Option<&'a str>,
        member_remote_ids: &'a [String],
    ) -> BoxFuture<'a, Result<Option<String>, SyncError>> {
        let name_owned = name.to_owned();
        let existing_owned = existing_remote_id.map(str::to_owned);
        let members = member_remote_ids.to_vec();
        Box::pin(async move {
            let token = Self::bearer(creds)?;
            let resource_name = if let Some(rn) = existing_owned.filter(|s| !s.is_empty()) {
                rn
            } else {
                let url = format!("{}/contactGroups", self.api_base);
                let body = json!({ "contactGroup": { "name": name_owned } });
                let resp = self
                    .send_with_backoff(|| self.client.post(&url).bearer_auth(token).json(&body))
                    .await?;
                if !resp.status().is_success() {
                    return Err(SyncError::Http(format!(
                        "Google create contactGroup HTTP {}",
                        resp.status().as_u16()
                    )));
                }
                let created: Value = resp
                    .json()
                    .await
                    .map_err(|e| SyncError::Http(e.to_string()))?;
                let Some(rn) = created.get("resourceName").and_then(Value::as_str) else {
                    return Ok(None);
                };
                rn.to_owned()
            };
            if !members.is_empty() {
                let url = format!("{}/{resource_name}/members:modify", self.api_base);
                let body = json!({ "resourceNamesToAdd": members });
                let _ = self
                    .send_with_backoff(|| self.client.post(&url).bearer_auth(token).json(&body))
                    .await;
            }
            Ok(Some(resource_name))
        })
    }
}
