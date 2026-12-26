//! CardDAV XML multistatus parser built on `storytold/craft-libs`'s `craft-dav`.

use crate::types::VcardError;

/// Parsed resource entry from a WebDAV / CardDAV `d:multistatus` XML response.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CardDavResource {
    pub href: String,
    pub etag: Option<String>,
    pub address_data: Option<String>,
    pub display_name: Option<String>,
    pub is_addressbook: bool,
    pub ctag: Option<String>,
}

fn strip_etag_quotes(raw: &str) -> String {
    let trimmed = raw.trim();
    trimmed
        .strip_prefix('"')
        .and_then(|s| s.strip_suffix('"'))
        .unwrap_or(trimmed)
        .to_owned()
}

/// Parse a CardDAV `PROPFIND` or `REPORT` multistatus XML document into bounded resources.
///
/// Fails closed on DTDs, entity expansion, malformed XML, or oversized documents.
pub fn parse_carddav_multistatus(xml_bytes: &[u8]) -> Result<Vec<CardDavResource>, VcardError> {
    let root =
        craft_dav::parse_multistatus(xml_bytes).map_err(|e| VcardError::Xml(e.to_string()))?;
    let mut resources = Vec::new();

    for response in craft_dav::responses(&root) {
        let Some(resource_href) = craft_dav::href(response) else {
            continue;
        };
        let mut etag: Option<String> = None;
        let mut address_data: Option<String> = None;
        let mut display_name: Option<String> = None;
        let mut is_addressbook = false;
        let mut ctag: Option<String> = None;

        for prop in craft_dav::properties(response) {
            match prop.name.as_str() {
                "d:getetag" => {
                    let val = strip_etag_quotes(&prop.text());
                    if !val.is_empty() {
                        etag = Some(val);
                    }
                }
                "card:address-data" => {
                    let val = prop.text().trim().to_owned();
                    if !val.is_empty() {
                        address_data = Some(val);
                    }
                }
                "d:displayname" => {
                    let val = prop.text().trim().to_owned();
                    if !val.is_empty() {
                        display_name = Some(val);
                    }
                }
                "cs:getctag" => {
                    let val = prop.text().trim().to_owned();
                    if !val.is_empty() {
                        ctag = Some(val);
                    }
                }
                "d:resourcetype" if prop.elements().any(|el| el.name == "card:addressbook") => {
                    is_addressbook = true;
                }
                _ => {}
            }
        }

        resources.push(CardDavResource {
            href: resource_href,
            etag,
            address_data,
            display_name,
            is_addressbook,
            ctag,
        });
    }

    Ok(resources)
}

/// Extract the `d:current-user-principal` href from a CardDAV `PROPFIND` response.
pub fn extract_principal_href(xml_bytes: &[u8]) -> Result<Option<String>, VcardError> {
    let root =
        craft_dav::parse_multistatus(xml_bytes).map_err(|e| VcardError::Xml(e.to_string()))?;
    for response in craft_dav::responses(&root) {
        for prop in craft_dav::properties(response) {
            if prop.name == "d:current-user-principal"
                && let Some(val) = prop.child_text("d:href")
            {
                let trimmed = val.trim();
                if !trimmed.is_empty() {
                    return Ok(Some(trimmed.to_owned()));
                }
            }
        }
    }
    Ok(None)
}

/// Extract the `card:addressbook-home-set` href from a CardDAV `PROPFIND` response.
pub fn extract_addressbook_home_href(xml_bytes: &[u8]) -> Result<Option<String>, VcardError> {
    let root =
        craft_dav::parse_multistatus(xml_bytes).map_err(|e| VcardError::Xml(e.to_string()))?;
    for response in craft_dav::responses(&root) {
        for prop in craft_dav::properties(response) {
            if prop.name == "card:addressbook-home-set"
                && let Some(val) = prop.child_text("d:href")
            {
                let trimmed = val.trim();
                if !trimmed.is_empty() {
                    return Ok(Some(trimmed.to_owned()));
                }
            }
        }
    }
    Ok(None)
}
