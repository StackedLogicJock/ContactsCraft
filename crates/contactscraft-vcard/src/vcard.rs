//! vCard 3.0 / 4.0 and Apple CardDAV `KIND:group` parser and serializer.

use std::collections::HashSet;

use base64::Engine as _;
use base64::engine::general_purpose::STANDARD as BASE64_STANDARD;
use sha2::{Digest, Sha256};
use uuid::Uuid;

use crate::types::{
    ParsedAddress, ParsedContact, ParsedEmail, ParsedGroupVcard, ParsedPhone, ParsedPhoto,
    ParsedVcardEntry, VcardError, VcardVersion,
};

struct VcardLine {
    name: String,
    params: Vec<(String, String)>,
    value: String,
}

/// Normalize an iCloud CardDAV UID into a canonical RFC 4122 UUIDv4 string.
///
/// Preserves existing valid UUIDv4 strings, generates a random UUIDv4 when empty,
/// and deterministically hashes any other UID string into UUIDv4 format.
#[must_use]
pub fn normalize_icloud_uid(raw_uid: Option<&str>) -> String {
    let candidate = raw_uid.unwrap_or("").trim();
    if candidate.is_empty() {
        return Uuid::new_v4().to_string();
    }
    if let Ok(parsed) = Uuid::parse_str(candidate)
        && parsed.get_version_num() == 4
    {
        return parsed.to_string();
    }
    let digest = Sha256::digest(candidate.as_bytes());
    let mut bytes = [0u8; 16];
    bytes.copy_from_slice(&digest[..16]);
    bytes[6] = (bytes[6] & 0x0F) | 0x40;
    bytes[8] = (bytes[8] & 0x3F) | 0x80;
    Uuid::from_bytes(bytes).to_string()
}

/// Convert a CardDAV group UID (or fallback name) into a deterministic UUID.
#[must_use]
pub fn stable_group_uuid(raw_uid: Option<&str>, fallback_name: &str) -> Uuid {
    let candidate = raw_uid.unwrap_or("").trim();
    if !candidate.is_empty() {
        if let Ok(parsed) = Uuid::parse_str(candidate) {
            return parsed;
        }
        let key = format!("icloud-group:{candidate}");
        return Uuid::new_v5(&Uuid::NAMESPACE_DNS, key.as_bytes());
    }
    let key = format!("icloud-group-name:{}", fallback_name.trim().to_lowercase());
    Uuid::new_v5(&Uuid::NAMESPACE_DNS, key.as_bytes())
}

/// Unfold RFC 2426 / 6350 folded content lines (CRLF/LF followed by a single space or tab).
#[must_use]
pub fn unfold_lines(block: &str) -> Vec<String> {
    let normalized = block.replace("\r\n", "\n").replace('\r', "\n");
    let mut unfolded: Vec<String> = Vec::new();
    for line in normalized.split('\n') {
        if let Some(rest) = line.strip_prefix(' ').or_else(|| line.strip_prefix('\t'))
            && let Some(prev) = unfolded.last_mut()
        {
            prev.push_str(rest);
            continue;
        }
        if !line.is_empty() {
            unfolded.push(line.to_owned());
        }
    }
    unfolded
}

/// Escape a vCard text value according to RFC 2426 / 6350.
#[must_use]
pub fn escape_vcard_text(value: &str) -> String {
    let normalized = value.replace("\r\n", "\n").replace('\r', "\n");
    let mut out = String::with_capacity(normalized.len());
    for ch in normalized.chars() {
        match ch {
            '\\' => out.push_str("\\\\"),
            ',' => out.push_str("\\,"),
            ';' => out.push_str("\\;"),
            '\n' => out.push_str("\\n"),
            other => out.push(other),
        }
    }
    out
}

/// Unescape RFC 2426 / 6350 backslash escapes inside a vCard text value.
#[must_use]
pub fn unescape_vcard_text(value: &str) -> String {
    let mut out = String::with_capacity(value.len());
    let mut chars = value.chars();
    while let Some(ch) = chars.next() {
        if ch != '\\' {
            out.push(ch);
            continue;
        }
        match chars.next() {
            Some('n' | 'N') => out.push('\n'),
            Some('r' | 'R') => {}
            Some(escaped) => out.push(escaped),
            None => out.push('\\'),
        }
    }
    out
}

fn split_unescaped_semicolons(value: &str) -> Vec<String> {
    let mut parts = Vec::new();
    let mut current = String::new();
    let mut escaped = false;
    for ch in value.chars() {
        if escaped {
            current.push('\\');
            current.push(ch);
            escaped = false;
        } else if ch == '\\' {
            escaped = true;
        } else if ch == ';' {
            parts.push(current);
            current = String::new();
        } else {
            current.push(ch);
        }
    }
    if escaped {
        current.push('\\');
    }
    parts.push(current);
    parts
}

fn split_unescaped_commas(value: &str) -> Vec<String> {
    let mut parts = Vec::new();
    let mut current = String::new();
    let mut escaped = false;
    for ch in value.chars() {
        if escaped {
            current.push('\\');
            current.push(ch);
            escaped = false;
        } else if ch == '\\' {
            escaped = true;
        } else if ch == ',' {
            parts.push(current);
            current = String::new();
        } else {
            current.push(ch);
        }
    }
    if escaped {
        current.push('\\');
    }
    parts.push(current);
    parts
}

fn split_outside_quotes(raw: &str, needle: char) -> Option<(&str, &str)> {
    let mut in_quotes = false;
    for (idx, ch) in raw.char_indices() {
        if ch == '"' {
            in_quotes = !in_quotes;
        } else if ch == needle && !in_quotes {
            return Some((&raw[..idx], &raw[idx + ch.len_utf8()..]));
        }
    }
    None
}

fn sanitize_single_line(raw: &str) -> String {
    raw.chars()
        .filter(|c| !matches!(c, '\r' | '\n'))
        .collect::<String>()
        .trim()
        .to_owned()
}

fn sanitize_param_token(raw: &str) -> String {
    raw.chars()
        .filter(|c| !matches!(c, '\r' | '\n' | ':' | ';'))
        .collect::<String>()
        .trim()
        .to_ascii_uppercase()
}

fn parse_content_line(raw: &str) -> Option<VcardLine> {
    let (lhs, value) = split_outside_quotes(raw, ':')?;
    let mut segments = lhs.split(';');
    let raw_name = segments.next()?.trim();
    let stripped_name = raw_name
        .rsplit_once('.')
        .map_or(raw_name, |(_group, prop)| prop);
    let name = stripped_name.trim().to_ascii_uppercase();
    if name.is_empty() {
        return None;
    }

    let mut params = Vec::new();
    for seg in segments {
        let seg = seg.trim();
        if seg.is_empty() {
            continue;
        }
        if let Some((k, v)) = seg.split_once('=') {
            params.push((k.trim().to_ascii_uppercase(), v.trim().to_owned()));
        } else {
            params.push(("TYPE".to_owned(), seg.to_owned()));
        }
    }

    Some(VcardLine {
        name,
        params,
        value: value.to_owned(),
    })
}

fn has_type(params: &[(String, String)], needle: &str) -> bool {
    params.iter().any(|(k, v)| {
        k == "TYPE"
            && v.split(',')
                .any(|part| part.trim().eq_ignore_ascii_case(needle))
    })
}

fn param_value<'a>(params: &'a [(String, String)], key: &str) -> Option<&'a str> {
    params
        .iter()
        .find(|(k, _)| k.eq_ignore_ascii_case(key))
        .map(|(_, v)| v.as_str())
}

fn infer_email_label(params: &[(String, String)]) -> String {
    if has_type(params, "WORK") {
        "Work".to_owned()
    } else if has_type(params, "HOME") {
        "Home".to_owned()
    } else {
        "Other".to_owned()
    }
}

fn infer_phone_label(params: &[(String, String)]) -> String {
    if has_type(params, "WORK") {
        "Work".to_owned()
    } else if has_type(params, "HOME") {
        "Home".to_owned()
    } else {
        "Mobile".to_owned()
    }
}

fn infer_address_label(params: &[(String, String)]) -> String {
    if has_type(params, "WORK") {
        "Work".to_owned()
    } else if has_type(params, "HOME") {
        "Home".to_owned()
    } else {
        "Other".to_owned()
    }
}

/// Return `true` if a vCard block represents a CardDAV group (`KIND:group`).
#[must_use]
pub fn is_group_vcard(vcard_text: &str) -> bool {
    for raw in unfold_lines(vcard_text) {
        if let Some(line) = parse_content_line(&raw)
            && matches!(line.name.as_str(), "KIND" | "X-ADDRESSBOOKSERVER-KIND")
            && line.value.trim().eq_ignore_ascii_case("group")
        {
            return true;
        }
    }
    false
}

fn parse_photo_line(line: &VcardLine) -> Option<ParsedPhoto> {
    let val = line.value.trim();
    if val.is_empty() {
        return None;
    }
    let lower = val.to_ascii_lowercase();
    if lower.starts_with("data:")
        && let Some((meta, b64)) = val.split_once(";base64,")
    {
        let media_type = meta.strip_prefix("data:").unwrap_or("image/jpeg");
        let compact: String = b64.chars().filter(|c| !c.is_whitespace()).collect();
        let bytes = BASE64_STANDARD.decode(compact).ok()?;
        return Some(ParsedPhoto {
            bytes,
            media_type: media_type.to_owned(),
        });
    }

    let is_base64 = param_value(&line.params, "ENCODING")
        .is_some_and(|e| e.eq_ignore_ascii_case("b") || e.eq_ignore_ascii_case("base64"));
    if !is_base64 {
        return None;
    }
    let raw_type = param_value(&line.params, "TYPE")
        .map(|t| t.trim().to_ascii_lowercase())
        .unwrap_or_else(|| "jpeg".to_owned());
    let media_type = if raw_type.contains('/') {
        raw_type
    } else {
        format!("image/{raw_type}")
    };
    let compact: String = val.chars().filter(|c| !c.is_whitespace()).collect();
    let bytes = BASE64_STANDARD.decode(compact).ok()?;
    Some(ParsedPhoto { bytes, media_type })
}

/// Extract embedded inline photo bytes from a vCard block, if present.
#[must_use]
pub fn extract_vcard_photo(vcard: &str) -> Option<ParsedPhoto> {
    for raw in unfold_lines(vcard) {
        if let Some(line) = parse_content_line(&raw)
            && line.name == "PHOTO"
            && let Some(photo) = parse_photo_line(&line)
        {
            return Some(photo);
        }
    }
    None
}

/// Replace any existing `PHOTO` property in a vCard with base64-encoded JPEG bytes.
#[must_use]
pub fn embed_vcard_photo(vcard: &str, jpeg_bytes: &[u8]) -> String {
    let lines = unfold_lines(vcard);
    let mut kept = Vec::with_capacity(lines.len() + 1);
    let mut end_line: Option<String> = None;

    for raw in lines {
        if let Some(line) = parse_content_line(&raw) {
            if line.name == "PHOTO" {
                continue;
            }
            if line.name == "END" && line.value.trim().eq_ignore_ascii_case("VCARD") {
                end_line = Some("END:VCARD".to_owned());
                continue;
            }
        }
        kept.push(raw);
    }

    if !jpeg_bytes.is_empty() {
        let encoded = BASE64_STANDARD.encode(jpeg_bytes);
        kept.push(format!("PHOTO;ENCODING=b;TYPE=JPEG:{encoded}"));
    }
    kept.push(end_line.unwrap_or_else(|| "END:VCARD".to_owned()));
    let mut out = kept.join("\n");
    out.push('\n');
    out
}

fn parse_group_block(lines: &[VcardLine], raw_block: &str) -> ParsedGroupVcard {
    let mut uid: Option<String> = None;
    let mut fn_val: Option<String> = None;
    let mut n_val: Option<String> = None;
    let mut member_uids = Vec::new();
    let mut seen_members = HashSet::new();

    for line in lines {
        match line.name.as_str() {
            "UID" => {
                let v = line.value.trim();
                if !v.is_empty() {
                    uid = Some(v.to_owned());
                }
            }
            "FN" => {
                let v = unescape_vcard_text(line.value.trim());
                if !v.is_empty() {
                    fn_val = Some(v);
                }
            }
            "N" => {
                let v = unescape_vcard_text(line.value.trim());
                let clean = v.trim_matches(';').trim();
                if !clean.is_empty() {
                    n_val = Some(clean.to_owned());
                }
            }
            "X-ADDRESSBOOKSERVER-MEMBER" | "MEMBER" => {
                let raw_member = line.value.trim();
                let stripped = raw_member
                    .strip_prefix("urn:uuid:")
                    .or_else(|| raw_member.strip_prefix("URN:UUID:"))
                    .unwrap_or(raw_member)
                    .trim();
                if !stripped.is_empty() && seen_members.insert(stripped.to_ascii_lowercase()) {
                    member_uids.push(stripped.to_owned());
                }
            }
            _ => {}
        }
    }

    let name = fn_val
        .or(n_val)
        .or_else(|| uid.clone())
        .unwrap_or_else(|| "Untitled Group".to_owned());
    let stable_id = stable_group_uuid(uid.as_deref(), &name);

    ParsedGroupVcard {
        uid,
        stable_id,
        name,
        member_uids,
        raw_vcard: raw_block.to_owned(),
    }
}

fn non_empty_unescaped(raw: Option<&String>) -> Option<String> {
    raw.map(|s| unescape_vcard_text(s.trim()))
        .filter(|s| !s.is_empty())
}

fn apply_address_line(line: &VcardLine, out: &mut Vec<ParsedAddress>) {
    let parts = split_unescaped_semicolons(&line.value);
    let street = non_empty_unescaped(parts.get(2));
    let city = non_empty_unescaped(parts.get(3));
    let state = non_empty_unescaped(parts.get(4));
    let zip = non_empty_unescaped(parts.get(5));
    let country = non_empty_unescaped(parts.get(6));
    if street.is_none() && city.is_none() && state.is_none() && zip.is_none() && country.is_none() {
        return;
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
    out.push(ParsedAddress {
        label: infer_address_label(&line.params),
        street,
        city,
        state,
        zip,
        country,
        formatted: Some(formatted),
    });
}

fn apply_contact_line(
    line: &VcardLine,
    contact: &mut ParsedContact,
    fn_value: &mut Option<String>,
) {
    match line.name.as_str() {
        "UID" => {
            let v = line.value.trim();
            if !v.is_empty() {
                contact.uid = Some(v.to_owned());
            }
        }
        "N" => {
            let segs = split_unescaped_semicolons(&line.value);
            if let Some(last) = non_empty_unescaped(segs.first()) {
                contact.last_name = last;
            }
            if let Some(first) = non_empty_unescaped(segs.get(1)) {
                contact.first_name = first;
            }
        }
        "FN" => {
            let v = unescape_vcard_text(line.value.trim());
            if !v.is_empty() {
                *fn_value = Some(v);
            }
        }
        "NICKNAME" => {
            let v = unescape_vcard_text(line.value.trim());
            if !v.is_empty() {
                contact.nick_name = Some(v);
            }
        }
        "ORG" => {
            let segs = split_unescaped_semicolons(&line.value);
            if let Some(org) = non_empty_unescaped(segs.first()) {
                contact.company = Some(org);
            }
        }
        "TITLE" => {
            let v = unescape_vcard_text(line.value.trim());
            if !v.is_empty() {
                contact.title = Some(v);
            }
        }
        "EMAIL" => {
            let v = line.value.trim();
            if !v.is_empty() {
                contact.emails.push(ParsedEmail {
                    label: infer_email_label(&line.params),
                    email: v.to_owned(),
                });
            }
        }
        "TEL" => {
            let v = line.value.trim();
            if !v.is_empty() {
                contact.phones.push(ParsedPhone {
                    label: infer_phone_label(&line.params),
                    number: v.to_owned(),
                    country_code: None,
                });
            }
        }
        "ADR" => apply_address_line(line, &mut contact.addresses),
        "BDAY" => {
            let v = line.value.trim();
            if !v.is_empty() {
                contact.birthday = Some(v.to_owned());
            }
        }
        "NOTE" => {
            let v = unescape_vcard_text(line.value.trim());
            if !v.is_empty() {
                contact.notes = Some(v);
            }
        }
        "CATEGORIES" => {
            for cat in split_unescaped_commas(&line.value) {
                let clean = unescape_vcard_text(cat.trim());
                if !clean.is_empty() && !contact.groups.contains(&clean) {
                    contact.groups.push(clean);
                }
            }
        }
        "REV" => {
            let v = line.value.trim();
            if !v.is_empty() {
                contact.rev = Some(v.to_owned());
            }
        }
        "PHOTO" if contact.photo.is_none() => {
            contact.photo = parse_photo_line(line);
        }
        _ => {}
    }
}

fn parse_contact_block(lines: &[VcardLine], raw_block: &str) -> Option<ParsedContact> {
    let mut contact = ParsedContact {
        raw_vcard: Some(raw_block.to_owned()),
        ..ParsedContact::default()
    };
    let mut fn_value: Option<String> = None;

    for line in lines {
        apply_contact_line(line, &mut contact, &mut fn_value);
    }

    if contact.first_name.is_empty()
        && contact.last_name.is_empty()
        && let Some(full) = fn_value
    {
        let mut parts = full.splitn(2, char::is_whitespace);
        contact.first_name = parts.next().unwrap_or("").trim().to_owned();
        contact.last_name = parts.next().unwrap_or("").trim().to_owned();
    }

    if contact.first_name.is_empty()
        && contact.last_name.is_empty()
        && contact.emails.is_empty()
        && contact.phones.is_empty()
    {
        return None;
    }

    if contact.first_name.is_empty()
        && contact.last_name.is_empty()
        && let Some(first_email) = contact.emails.first()
    {
        contact.first_name = first_email
            .email
            .split('@')
            .next()
            .unwrap_or("Unknown")
            .to_owned();
    }

    Some(contact)
}

fn extract_vcard_blocks(content: &str) -> Vec<String> {
    let cleaned = content.strip_prefix('\u{feff}').unwrap_or(content);
    let mut blocks = Vec::new();
    let mut current: Vec<&str> = Vec::new();
    let mut in_card = false;

    for line in cleaned.lines() {
        let trimmed = line.trim();
        if trimmed.eq_ignore_ascii_case("BEGIN:VCARD") {
            in_card = true;
            current.clear();
            current.push(line);
        } else if in_card {
            current.push(line);
            if trimmed.eq_ignore_ascii_case("END:VCARD") {
                blocks.push(current.join("\n").trim().to_owned());
                current.clear();
                in_card = false;
            }
        }
    }
    blocks
}

/// Parse a `.vcf` payload into contact and group vCard entries.
///
/// Deduplicates colliding contact UIDs within a single multi-card file by issuing
/// a fresh UUIDv4 for subsequent duplicates.
pub fn parse_vcard_entries(content: &str) -> Result<Vec<ParsedVcardEntry>, VcardError> {
    let blocks = extract_vcard_blocks(content);
    let mut entries = Vec::with_capacity(blocks.len());
    let mut seen_uids: HashSet<String> = HashSet::new();

    for block in blocks {
        let parsed_lines: Vec<VcardLine> = unfold_lines(&block)
            .into_iter()
            .filter_map(|raw| parse_content_line(&raw))
            .collect();
        let is_group = parsed_lines.iter().any(|l| {
            matches!(l.name.as_str(), "KIND" | "X-ADDRESSBOOKSERVER-KIND")
                && l.value.trim().eq_ignore_ascii_case("group")
        });
        if is_group {
            entries.push(ParsedVcardEntry::Group(parse_group_block(
                &parsed_lines,
                &block,
            )));
            continue;
        }
        if let Some(mut contact) = parse_contact_block(&parsed_lines, &block) {
            if let Some(uid) = contact.uid.as_deref()
                && !seen_uids.insert(uid.to_ascii_lowercase())
            {
                let fresh = Uuid::new_v4().to_string();
                seen_uids.insert(fresh.clone());
                contact.uid = Some(fresh);
            }
            entries.push(ParsedVcardEntry::Contact(Box::new(contact)));
        }
    }

    Ok(entries)
}

/// Parse a `.vcf` payload returning only contact entries (skipping group vCards).
pub fn parse_vcards(content: &str) -> Result<Vec<ParsedContact>, VcardError> {
    let entries = parse_vcard_entries(content)?;
    Ok(entries
        .into_iter()
        .filter_map(|entry| match entry {
            ParsedVcardEntry::Contact(contact) => Some(*contact),
            ParsedVcardEntry::Group(_) => None,
        })
        .collect())
}

/// Serialize a `ParsedContact` into RFC 2426 (vCard 3.0) or RFC 6350 (vCard 4.0) text.
#[must_use]
pub fn serialize_contact_vcard(contact: &ParsedContact, version: VcardVersion) -> String {
    let ver = match version {
        VcardVersion::V3_0 => "3.0",
        VcardVersion::V4_0 => "4.0",
    };
    let uid = sanitize_single_line(
        &contact
            .uid
            .clone()
            .unwrap_or_else(|| Uuid::new_v4().to_string()),
    );
    let full_name = format!("{} {}", contact.first_name.trim(), contact.last_name.trim())
        .trim()
        .to_owned();
    let fn_value = if full_name.is_empty() {
        "Unnamed Contact".to_owned()
    } else {
        full_name
    };

    let mut lines = vec![
        "BEGIN:VCARD".to_owned(),
        format!("VERSION:{ver}"),
        format!("UID:{uid}"),
        format!(
            "N:{};{};;;",
            escape_vcard_text(&contact.last_name),
            escape_vcard_text(&contact.first_name)
        ),
        format!("FN:{}", escape_vcard_text(&fn_value)),
    ];

    if let Some(nick) = contact.nick_name.as_deref().filter(|s| !s.is_empty()) {
        lines.push(format!("NICKNAME:{}", escape_vcard_text(nick)));
    }
    if let Some(company) = contact.company.as_deref().filter(|s| !s.is_empty()) {
        lines.push(format!("ORG:{}", escape_vcard_text(company)));
    }
    if let Some(title) = contact.title.as_deref().filter(|s| !s.is_empty()) {
        lines.push(format!("TITLE:{}", escape_vcard_text(title)));
    }
    for email in &contact.emails {
        let etype = if email.label.trim().is_empty() {
            "OTHER".to_owned()
        } else {
            sanitize_param_token(&email.label)
        };
        lines.push(format!(
            "EMAIL;TYPE=INTERNET,{etype}:{}",
            sanitize_single_line(&email.email)
        ));
    }
    for phone in &contact.phones {
        let ptype = if phone.label.trim().is_empty() {
            "CELL".to_owned()
        } else {
            sanitize_param_token(&phone.label)
        };
        lines.push(format!(
            "TEL;TYPE={ptype}:{}",
            sanitize_single_line(&phone.number)
        ));
    }
    for addr in &contact.addresses {
        let atype = if addr.label.trim().is_empty() {
            "HOME".to_owned()
        } else {
            sanitize_param_token(&addr.label)
        };
        lines.push(format!(
            "ADR;TYPE={atype}:;;{};{};{};{};{}",
            escape_vcard_text(addr.street.as_deref().unwrap_or("")),
            escape_vcard_text(addr.city.as_deref().unwrap_or("")),
            escape_vcard_text(addr.state.as_deref().unwrap_or("")),
            escape_vcard_text(addr.zip.as_deref().unwrap_or("")),
            escape_vcard_text(addr.country.as_deref().unwrap_or("")),
        ));
    }
    if let Some(bday) = contact.birthday.as_deref().filter(|s| !s.is_empty()) {
        lines.push(format!("BDAY:{}", sanitize_single_line(bday)));
    }
    if let Some(notes) = contact.notes.as_deref().filter(|s| !s.is_empty()) {
        lines.push(format!("NOTE:{}", escape_vcard_text(notes)));
    }
    if !contact.groups.is_empty() {
        let cats: Vec<String> = contact
            .groups
            .iter()
            .map(|g| escape_vcard_text(g))
            .collect();
        lines.push(format!("CATEGORIES:{}", cats.join(",")));
    }
    if let Some(photo) = &contact.photo
        && !photo.bytes.is_empty()
    {
        let encoded = BASE64_STANDARD.encode(&photo.bytes);
        match version {
            VcardVersion::V3_0 => {
                let sub = photo
                    .media_type
                    .split('/')
                    .nth(1)
                    .unwrap_or("JPEG")
                    .to_ascii_uppercase();
                lines.push(format!("PHOTO;ENCODING=b;TYPE={sub}:{encoded}"));
            }
            VcardVersion::V4_0 => {
                lines.push(format!("PHOTO:data:{};base64,{encoded}", photo.media_type));
            }
        }
    }
    lines.push("END:VCARD".to_owned());
    let mut out = lines.join("\n");
    out.push('\n');
    out
}

/// Serialize a contact group into an Apple CardDAV `KIND:group` vCard 3.0 block.
#[must_use]
pub fn serialize_group_vcard(uid: &str, name: &str, member_uids: &[String]) -> String {
    let clean_uid = uid.trim();
    let safe_name = if name.trim().is_empty() {
        "Untitled Group"
    } else {
        name.trim()
    };
    let mut lines = vec![
        "BEGIN:VCARD".to_owned(),
        "VERSION:3.0".to_owned(),
        format!("UID:{clean_uid}"),
        format!("N:{};;;;", escape_vcard_text(safe_name)),
        format!("FN:{}", escape_vcard_text(safe_name)),
        "KIND:group".to_owned(),
        "X-ADDRESSBOOKSERVER-KIND:group".to_owned(),
    ];
    for member_uid in member_uids {
        let trimmed = member_uid.trim();
        if !trimmed.is_empty() {
            lines.push(format!("X-ADDRESSBOOKSERVER-MEMBER:urn:uuid:{trimmed}"));
        }
    }
    lines.push("END:VCARD".to_owned());
    let mut out = lines.join("\n");
    out.push('\n');
    out
}
