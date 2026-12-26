//! Shared codec data types for `contactscraft-vcard`.

use serde::{Deserialize, Serialize};
use thiserror::Error;
use uuid::Uuid;

/// Supported vCard serialization versions.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum VcardVersion {
    /// RFC 2426 (vCard 3.0), used by Apple iCloud CardDAV and legacy exports.
    V3_0,
    /// RFC 6350 (vCard 4.0).
    V4_0,
}

/// Errors produced by vCard, CardDAV XML, CSV, or signature codecs.
#[derive(Debug, Error, PartialEq, Eq)]
pub enum VcardError {
    /// Input text did not conform to the expected format.
    #[error("invalid format: {0}")]
    InvalidFormat(String),

    /// CardDAV XML document was malformed, oversized, or rejected.
    #[error("carddav xml error: {0}")]
    Xml(String),

    /// Operation is not yet supported.
    #[error("not yet implemented: {0}")]
    Unsupported(&'static str),
}

/// Parsed email entry from a vCard or CSV row.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ParsedEmail {
    pub label: String,
    pub email: String,
}

/// Parsed phone number entry from a vCard or CSV row.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ParsedPhone {
    pub label: String,
    pub number: String,
    pub country_code: Option<String>,
}

/// Parsed postal address entry from a vCard or CSV row.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ParsedAddress {
    pub label: String,
    pub street: Option<String>,
    pub city: Option<String>,
    pub state: Option<String>,
    pub zip: Option<String>,
    pub country: Option<String>,
    pub formatted: Option<String>,
}

/// Embedded contact photo bytes extracted from a vCard `PHOTO` property.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ParsedPhoto {
    pub bytes: Vec<u8>,
    pub media_type: String,
}

/// Parsed contact record returned by vCard or CSV codecs.
#[derive(Debug, Clone, PartialEq, Eq, Default, Serialize, Deserialize)]
pub struct ParsedContact {
    pub uid: Option<String>,
    pub first_name: String,
    pub last_name: String,
    pub nick_name: Option<String>,
    pub company: Option<String>,
    pub title: Option<String>,
    pub emails: Vec<ParsedEmail>,
    pub phones: Vec<ParsedPhone>,
    pub addresses: Vec<ParsedAddress>,
    pub birthday: Option<String>,
    pub notes: Option<String>,
    pub groups: Vec<String>,
    pub photo: Option<ParsedPhoto>,
    pub rev: Option<String>,
    pub raw_vcard: Option<String>,
}

/// Parsed Apple CardDAV group vCard (`KIND:group` / `X-ADDRESSBOOKSERVER-KIND:group`).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ParsedGroupVcard {
    pub uid: Option<String>,
    pub stable_id: Uuid,
    pub name: String,
    pub member_uids: Vec<String>,
    pub raw_vcard: String,
}

/// Entry parsed from a `.vcf` stream (either a person contact or a CardDAV group).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub enum ParsedVcardEntry {
    Contact(Box<ParsedContact>),
    Group(ParsedGroupVcard),
}
