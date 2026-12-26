//! Apple iCloud CardDAV connector (RFC 6352 discovery, `KIND:group`, <=135 KB JPEG photos).

use std::collections::BTreeMap;

use contactscraft_core::{
    AddressEntry, CanonicalContact, EmailEntry, PhoneEntry, ProviderKind, ProviderLink,
};
use contactscraft_vcard::{
    ParsedContact, ParsedVcardEntry, VcardVersion, embed_vcard_photo,
    extract_addressbook_home_href, extract_principal_href, normalize_icloud_uid,
    parse_carddav_multistatus, parse_vcard_entries, serialize_contact_vcard, serialize_group_vcard,
};
use reqwest::Method;

use crate::oauth::build_sync_http_client;
use crate::photo::{compute_photo_sha256, prepare_icloud_photo_jpeg};
use crate::types::{
    BoxFuture, ProviderClient, ProviderCredentials, PullResult, PushResult, RemoteContactRecord,
    RemoteGroupRecord, SyncError,
};

/// Default Apple iCloud CardDAV endpoint.
pub const ICLOUD_CARDDAV_BASE: &str = "https://contacts.icloud.com";

const PROPFIND_PRINCIPAL_BODY: &str = r#"<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:"><d:prop><d:current-user-principal/></d:prop></d:propfind>"#;

const PROPFIND_HOME_BODY: &str = r#"<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">
  <d:prop><card:addressbook-home-set/></d:prop>
</d:propfind>"#;

const PROPFIND_BOOKS_BODY: &str = r#"<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:" xmlns:cs="http://calendarserver.org/ns/">
  <d:prop><d:resourcetype/><d:displayname/><cs:getctag/></d:prop>
</d:propfind>"#;

const REPORT_ADDRESSBOOK_QUERY: &str = r#"<?xml version="1.0" encoding="utf-8"?>
<card:addressbook-query xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">
  <d:prop><d:getetag/><card:address-data/></d:prop>
</card:addressbook-query>"#;

/// Pure-Rust Apple iCloud CardDAV connector.
#[derive(Clone)]
pub struct ICloudConnector {
    client: reqwest::Client,
    base_url: String,
    addressbook_url: Option<String>,
}

impl Default for ICloudConnector {
    fn default() -> Self {
        Self::new(ICLOUD_CARDDAV_BASE)
    }
}

impl ICloudConnector {
    /// Construct a CardDAV connector targeting `base_url`.
    #[must_use]
    pub fn new(base_url: &str) -> Self {
        Self {
            client: build_sync_http_client(),
            base_url: base_url.trim_end_matches('/').to_owned(),
            addressbook_url: None,
        }
    }

    /// Pin a discovered or test addressbook URL directly.
    #[must_use]
    pub fn with_addressbook_url(mut self, url: &str) -> Self {
        self.addressbook_url = Some(url.trim_end_matches('/').to_owned());
        self
    }

    fn resolve_url(&self, href: &str) -> String {
        if href.starts_with("http://") || href.starts_with("https://") {
            return href.to_owned();
        }
        let origin = self
            .addressbook_url
            .as_deref()
            .and_then(|u| url::Url::parse(u).ok())
            .map(|parsed| parsed.origin().ascii_serialization());
        let base = origin.as_deref().unwrap_or(&self.base_url);
        format!(
            "{}/{}",
            base.trim_end_matches('/'),
            href.trim_start_matches('/')
        )
    }

    fn basic_auth(creds: &ProviderCredentials) -> Result<(&str, &str), SyncError> {
        match creds {
            ProviderCredentials::AppPassword {
                apple_id,
                app_password,
            } if !apple_id.trim().is_empty() && !app_password.trim().is_empty() => {
                Ok((apple_id.trim(), app_password.trim()))
            }
            _ => Err(SyncError::Auth(
                "iCloud CardDAV requires Apple ID and app-specific password".to_owned(),
            )),
        }
    }

    async fn propfind(
        &self,
        url: &str,
        apple_id: &str,
        app_password: &str,
        depth: &str,
        body: &str,
    ) -> Result<Vec<u8>, SyncError> {
        let method = Method::from_bytes(b"PROPFIND").map_err(|e| SyncError::Http(e.to_string()))?;
        let resp = self
            .client
            .request(method, url)
            .basic_auth(apple_id, Some(app_password))
            .header("Depth", depth)
            .header("Content-Type", "application/xml; charset=utf-8")
            .body(body.to_owned())
            .send()
            .await
            .map_err(|e| SyncError::Http(e.to_string()))?;
        if !resp.status().is_success() {
            return Err(SyncError::Http(format!(
                "iCloud PROPFIND failed with HTTP {}",
                resp.status().as_u16()
            )));
        }
        resp.bytes()
            .await
            .map(|b| b.to_vec())
            .map_err(|e| SyncError::Http(e.to_string()))
    }

    /// Discover the user's primary CardDAV addressbook URL via RFC 6352 `PROPFIND` chain.
    pub async fn discover_addressbook(
        &self,
        creds: &ProviderCredentials,
    ) -> Result<String, SyncError> {
        let (apple_id, app_password) = Self::basic_auth(creds)?;
        let root_xml = self
            .propfind(
                &format!("{}/", self.base_url),
                apple_id,
                app_password,
                "0",
                PROPFIND_PRINCIPAL_BODY,
            )
            .await?;
        let principal_href = extract_principal_href(&root_xml)?
            .ok_or_else(|| SyncError::Http("missing current-user-principal".to_owned()))?;

        let principal_xml = self
            .propfind(
                &self.resolve_url(&principal_href),
                apple_id,
                app_password,
                "0",
                PROPFIND_HOME_BODY,
            )
            .await?;
        let home_href = extract_addressbook_home_href(&principal_xml)?
            .ok_or_else(|| SyncError::Http("missing addressbook-home-set".to_owned()))?;

        let books_xml = self
            .propfind(
                &self.resolve_url(&home_href),
                apple_id,
                app_password,
                "1",
                PROPFIND_BOOKS_BODY,
            )
            .await?;
        let resources = parse_carddav_multistatus(&books_xml)?;
        let book = resources
            .into_iter()
            .find(|r| r.is_addressbook)
            .ok_or_else(|| SyncError::Http("no CardDAV addressbook found".to_owned()))?;
        Ok(self.resolve_url(&book.href))
    }

    async fn ensure_addressbook_url(
        &self,
        creds: &ProviderCredentials,
    ) -> Result<String, SyncError> {
        if let Some(url) = &self.addressbook_url {
            return Ok(url.clone());
        }
        self.discover_addressbook(creds).await
    }

    /// Pull contacts and Apple `KIND:group` vCards using CardDAV `REPORT`.
    pub async fn pull_addressbook(
        &self,
        creds: &ProviderCredentials,
    ) -> Result<PullResult, SyncError> {
        let (apple_id, app_password) = Self::basic_auth(creds)?;
        let book_url = self.ensure_addressbook_url(creds).await?;
        let method = Method::from_bytes(b"REPORT").map_err(|e| SyncError::Http(e.to_string()))?;
        let resp = self
            .client
            .request(method, &book_url)
            .basic_auth(apple_id, Some(app_password))
            .header("Depth", "1")
            .header("Content-Type", "application/xml; charset=utf-8")
            .body(REPORT_ADDRESSBOOK_QUERY.to_owned())
            .send()
            .await
            .map_err(|e| SyncError::Http(e.to_string()))?;
        if !resp.status().is_success() {
            return Err(SyncError::Http(format!(
                "iCloud REPORT failed with HTTP {}",
                resp.status().as_u16()
            )));
        }
        let xml_bytes = resp
            .bytes()
            .await
            .map_err(|e| SyncError::Http(e.to_string()))?;
        let resources = parse_carddav_multistatus(&xml_bytes)?;

        let mut records = Vec::new();
        let mut groups = Vec::new();
        for res in resources {
            let Some(vcard_text) = res.address_data else {
                continue;
            };
            let entries = parse_vcard_entries(&vcard_text)?;
            for entry in entries {
                match entry {
                    ParsedVcardEntry::Contact(c) => {
                        records.push(parsed_to_remote(*c, &res.href, res.etag.clone()));
                    }
                    ParsedVcardEntry::Group(g) => {
                        groups.push(RemoteGroupRecord {
                            remote_id: res.href.clone(),
                            name: g.name,
                            member_remote_ids: g.member_uids,
                        });
                    }
                }
            }
        }
        Ok(PullResult {
            records,
            deleted_remote_ids: Vec::new(),
            next_sync_token: None,
            groups,
        })
    }

    /// Push a canonical contact as vCard 3.0 with `<= 135 KB` JPEG photo.
    ///
    /// Handles per-card HTTP 403 by returning `skipped: true`, and HTTP 404 by retrying `PUT`
    /// at the canonical normalized UUIDv4 path without `If-Match`.
    pub async fn push_contact(
        &self,
        creds: &ProviderCredentials,
        contact: &CanonicalContact,
        existing_link: Option<&ProviderLink>,
    ) -> Result<PushResult, SyncError> {
        let (apple_id, app_password) = Self::basic_auth(creds)?;
        let book_url = self.ensure_addressbook_url(creds).await?;

        let raw_uid = existing_link
            .map(|l| l.remote_id.as_str())
            .filter(|s| !s.trim().is_empty())
            .and_then(|rid| rid.rsplit('/').next())
            .map(|name| name.trim_end_matches(".vcf"));
        let canonical_uid = normalize_icloud_uid(raw_uid);

        let mut parsed = contact.to_parsed();
        parsed.uid = Some(canonical_uid.clone());
        parsed.photo = None;
        let mut vcard = serialize_contact_vcard(&parsed, VcardVersion::V3_0);
        if let Some(photo_bytes) = contact.avatar_bytes.as_deref() {
            let shrunk = prepare_icloud_photo_jpeg(photo_bytes)?;
            vcard = embed_vcard_photo(&vcard, &shrunk);
        }

        let target_url = match existing_link
            .map(|l| l.remote_id.trim())
            .filter(|s| !s.is_empty())
        {
            Some(rid) if rid.contains('/') || rid.starts_with("http") => self.resolve_url(rid),
            Some(rid) => format!("{book_url}/{}.vcf", rid.trim_end_matches(".vcf")),
            None => format!("{book_url}/{canonical_uid}.vcf"),
        };

        let mut req = self
            .client
            .put(&target_url)
            .basic_auth(apple_id, Some(app_password))
            .header("Content-Type", "text/vcard; charset=utf-8")
            .body(vcard.clone());
        if let Some(etag) = existing_link
            .and_then(|l| l.etag.as_deref())
            .filter(|s| !s.trim().is_empty())
        {
            let header_etag = if etag.starts_with('"') {
                etag.to_owned()
            } else {
                format!("\"{etag}\"")
            };
            req = req.header("If-Match", header_etag);
        }

        let resp = req
            .send()
            .await
            .map_err(|e| SyncError::Http(e.to_string()))?;
        let status = resp.status().as_u16();
        if status == 412 {
            return Ok(PushResult {
                remote_id: target_url,
                etag: existing_link.and_then(|l| l.etag.clone()),
                raw_vcard: Some(vcard),
                conflict: true,
                synced_avatar_hash: None,
                skipped: false,
                skip_reason: None,
                metadata: BTreeMap::new(),
            });
        }
        if status == 403 {
            return Ok(PushResult {
                remote_id: target_url,
                etag: existing_link.and_then(|l| l.etag.clone()),
                raw_vcard: Some(vcard),
                conflict: false,
                synced_avatar_hash: None,
                skipped: true,
                skip_reason: Some("forbidden_403".to_owned()),
                metadata: BTreeMap::new(),
            });
        }
        if status == 404 {
            let fallback_url = format!("{book_url}/{canonical_uid}.vcf");
            let retry = self
                .client
                .put(&fallback_url)
                .basic_auth(apple_id, Some(app_password))
                .header("Content-Type", "text/vcard; charset=utf-8")
                .body(vcard.clone())
                .send()
                .await
                .map_err(|e| SyncError::Http(e.to_string()))?;
            if !retry.status().is_success() {
                return Err(SyncError::Http(format!(
                    "iCloud fallback PUT failed with HTTP {}",
                    retry.status().as_u16()
                )));
            }
            let etag = extract_etag_header(retry.headers());
            return Ok(PushResult {
                remote_id: fallback_url,
                etag,
                raw_vcard: Some(vcard),
                conflict: false,
                synced_avatar_hash: contact.avatar_hash.clone(),
                skipped: false,
                skip_reason: None,
                metadata: BTreeMap::new(),
            });
        }
        if !resp.status().is_success() {
            return Err(SyncError::Http(format!(
                "iCloud PUT failed with HTTP {status}"
            )));
        }

        let etag = extract_etag_header(resp.headers());
        Ok(PushResult {
            remote_id: target_url,
            etag,
            raw_vcard: Some(vcard),
            conflict: false,
            synced_avatar_hash: contact.avatar_hash.clone(),
            skipped: false,
            skip_reason: None,
            metadata: BTreeMap::new(),
        })
    }

    /// Push an Apple CardDAV `KIND:group` vCard.
    pub async fn push_group(
        &self,
        creds: &ProviderCredentials,
        group_uid: &str,
        name: &str,
        member_uids: &[String],
    ) -> Result<String, SyncError> {
        let (apple_id, app_password) = Self::basic_auth(creds)?;
        let book_url = self.ensure_addressbook_url(creds).await?;
        let canonical_uid = normalize_icloud_uid(Some(group_uid));
        let url = format!("{book_url}/{canonical_uid}.vcf");
        let vcard = serialize_group_vcard(&canonical_uid, name, member_uids);
        let resp = self
            .client
            .put(&url)
            .basic_auth(apple_id, Some(app_password))
            .header("Content-Type", "text/vcard; charset=utf-8")
            .body(vcard)
            .send()
            .await
            .map_err(|e| SyncError::Http(e.to_string()))?;
        if !resp.status().is_success() {
            return Err(SyncError::Http(format!(
                "iCloud group PUT failed with HTTP {}",
                resp.status().as_u16()
            )));
        }
        Ok(url)
    }

    /// Delete a contact or group vCard from iCloud CardDAV.
    pub async fn delete_resource(
        &self,
        creds: &ProviderCredentials,
        remote_id: &str,
    ) -> Result<bool, SyncError> {
        let (apple_id, app_password) = Self::basic_auth(creds)?;
        let book_url = self.ensure_addressbook_url(creds).await?;
        let trimmed = remote_id.trim();
        let url = if trimmed.starts_with("http://") || trimmed.starts_with("https://") {
            trimmed.to_owned()
        } else if trimmed.starts_with('/') {
            self.resolve_url(trimmed)
        } else {
            let name = if trimmed.to_ascii_lowercase().ends_with(".vcf") {
                trimmed.to_owned()
            } else {
                format!("{trimmed}.vcf")
            };
            format!("{book_url}/{name}")
        };
        let resp = self
            .client
            .delete(&url)
            .basic_auth(apple_id, Some(app_password))
            .send()
            .await
            .map_err(|e| SyncError::Http(e.to_string()))?;
        let code = resp.status().as_u16();
        if resp.status().is_success() || code == 404 || code == 410 {
            Ok(true)
        } else {
            Err(SyncError::Http(format!(
                "iCloud DELETE failed with HTTP {code}"
            )))
        }
    }
}

fn extract_etag_header(headers: &reqwest::header::HeaderMap) -> Option<String> {
    headers
        .get(reqwest::header::ETAG)
        .and_then(|v| v.to_str().ok())
        .map(|s| {
            let trimmed = s.trim();
            let no_weak = trimmed
                .strip_prefix("W/")
                .or_else(|| trimmed.strip_prefix("w/"))
                .unwrap_or(trimmed);
            no_weak
                .strip_prefix('"')
                .and_then(|x| x.strip_suffix('"'))
                .unwrap_or(no_weak)
                .to_owned()
        })
        .filter(|s| !s.is_empty())
}

fn parsed_to_remote(
    parsed: ParsedContact,
    href: &str,
    etag: Option<String>,
) -> RemoteContactRecord {
    let avatar_bytes = parsed.photo.map(|p| p.bytes);
    let avatar_hash = avatar_bytes.as_deref().map(compute_photo_sha256);
    RemoteContactRecord {
        provider: Some(ProviderKind::ICloud),
        remote_id: href.to_owned(),
        etag,
        deleted: false,
        first_name: parsed.first_name,
        last_name: parsed.last_name,
        nick_name: parsed.nick_name,
        company: parsed.company,
        title: parsed.title,
        emails: parsed
            .emails
            .into_iter()
            .map(|e| EmailEntry {
                label: e.label,
                email: e.email,
            })
            .collect(),
        phones: parsed
            .phones
            .into_iter()
            .map(|p| PhoneEntry {
                label: p.label,
                number: p.number,
                country_code: p.country_code,
            })
            .collect(),
        addresses: parsed
            .addresses
            .into_iter()
            .map(|a| AddressEntry {
                label: a.label,
                street: a.street,
                city: a.city,
                state: a.state,
                zip: a.zip,
                country: a.country,
                formatted: a.formatted,
            })
            .collect(),
        birthday: parsed.birthday,
        notes: parsed.notes,
        group_refs: parsed.groups,
        raw_vcard: parsed.raw_vcard,
        avatar_bytes,
        avatar_hash,
        updated_at: None,
        metadata: BTreeMap::new(),
    }
}

impl ProviderClient for ICloudConnector {
    fn provider(&self) -> ProviderKind {
        ProviderKind::ICloud
    }

    fn pull<'a>(
        &'a self,
        creds: &'a ProviderCredentials,
        _sync_token: Option<&'a str>,
    ) -> BoxFuture<'a, Result<PullResult, SyncError>> {
        Box::pin(self.pull_addressbook(creds))
    }

    fn push<'a>(
        &'a self,
        creds: &'a ProviderCredentials,
        contact: &'a CanonicalContact,
        existing_link: Option<&'a ProviderLink>,
        _existing_remote: &'a [RemoteContactRecord],
        _group_names: &'a [String],
    ) -> BoxFuture<'a, Result<PushResult, SyncError>> {
        Box::pin(self.push_contact(creds, contact, existing_link))
    }

    fn delete_contact<'a>(
        &'a self,
        creds: &'a ProviderCredentials,
        remote_id: &'a str,
    ) -> BoxFuture<'a, Result<bool, SyncError>> {
        Box::pin(self.delete_resource(creds, remote_id))
    }

    fn delete_group<'a>(
        &'a self,
        creds: &'a ProviderCredentials,
        remote_id: &'a str,
    ) -> BoxFuture<'a, Result<bool, SyncError>> {
        Box::pin(self.delete_resource(creds, remote_id))
    }

    fn push_group<'a>(
        &'a self,
        creds: &'a ProviderCredentials,
        group_id: &'a str,
        name: &'a str,
        existing_remote_id: Option<&'a str>,
        member_remote_ids: &'a [String],
    ) -> BoxFuture<'a, Result<Option<String>, SyncError>> {
        let uid = existing_remote_id
            .filter(|s| !s.trim().is_empty())
            .and_then(|rid| rid.rsplit('/').next())
            .map(|s| s.trim_end_matches(".vcf"))
            .unwrap_or(group_id)
            .to_owned();
        let name_owned = name.to_owned();
        let members = member_remote_ids.to_vec();
        Box::pin(async move {
            let url = self.push_group(creds, &uid, &name_owned, &members).await?;
            Ok(Some(url))
        })
    }
}
