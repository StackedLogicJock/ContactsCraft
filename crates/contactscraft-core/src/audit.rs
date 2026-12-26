//! Field-level contact diffs and secret redaction for activity logs.

use std::sync::OnceLock;

use regex::Regex;
use serde::{Deserialize, Serialize};

use crate::model::{CanonicalContact, contact_display_name};

/// Maximum affected contacts recorded on a single audit event.
pub const MAX_AFFECTED_CONTACTS: usize = 50;

/// Maximum field changes recorded on a single audit event.
pub const MAX_FIELD_CHANGES: usize = 50;

const SECRET_FIELD_TOKENS: &[&str] = &[
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "authorization",
    "cookie",
    "api_key",
    "apikey",
    "credential",
];

/// Single field change entry on a redacted audit event.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AuditFieldChange {
    pub contact_name: String,
    pub field: String,
    pub old_value: Option<String>,
    pub new_value: Option<String>,
}

fn secret_patterns() -> &'static [(Regex, &'static str)] {
    static PATTERNS: OnceLock<Vec<(Regex, &'static str)>> = OnceLock::new();
    PATTERNS.get_or_init(|| {
        let specs: &[(&str, &str)] = &[
            (
                r"(?i)(authorization\s*[:=]\s*['\x22]?)(bearer|basic|digest|token)\s+[^\s,'\x22};]+",
                "${1}${2} [REDACTED]",
            ),
            (
                r"(?i)(authorization\s*[:=]\s*['\x22]?)[^\s,'\x22};]+",
                "${1}[REDACTED]",
            ),
            (
                r"(?i)\b(bearer|basic)\s+[A-Za-z0-9\-._~+/=]{8,}",
                "${1} [REDACTED]",
            ),
            (r"(https?://)([^:@/\s]+):([^@/\s]+)@", "${1}[REDACTED]:[REDACTED]@"),
            (
                r"(?i)(['\x22]?(?:app_password|password|passwd|client_secret|access_token|refresh_token|id_token|oauth_token|token|secret|api_key|authorization)['\x22]?\s*[:=]\s*['\x22]?)([^'\x22\s,&}]+)",
                "${1}[REDACTED]",
            ),
            (
                r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b",
                "[REDACTED_TOKEN]",
            ),
            (r"\bya29\.[A-Za-z0-9._-]{12,}\b", "[REDACTED_TOKEN]"),
            (
                r"\b[a-z]{4}-[a-z]{4}-[a-z]{4}-[a-z]{4}\b",
                "[REDACTED_PASSWORD]",
            ),
        ];
        specs
            .iter()
            .filter_map(|(pat, rep)| Regex::new(pat).ok().map(|re| (re, *rep)))
            .collect()
    })
}

/// Strip OAuth tokens, JWTs, app passwords, URL credentials, and auth headers from log text.
#[must_use]
pub fn redact_secrets(value: &str) -> String {
    let mut out = value.to_owned();
    for (re, rep) in secret_patterns() {
        out = re.replace_all(&out, *rep).into_owned();
    }
    out
}

fn truncate_clean(value: &str, limit: usize) -> Option<String> {
    let cleaned = redact_secrets(value).trim().to_owned();
    if cleaned.is_empty() {
        return None;
    }
    if cleaned.chars().count() > limit {
        let mut s: String = cleaned.chars().take(limit.saturating_sub(1)).collect();
        s.push('…');
        Some(s)
    } else {
        Some(cleaned)
    }
}

fn format_addresses(contact: &CanonicalContact) -> String {
    let parts: Vec<String> = contact
        .addresses
        .iter()
        .filter_map(|a| {
            if let Some(formatted) = a.formatted.as_deref()
                && !formatted.trim().is_empty()
            {
                return Some(formatted.trim().to_owned());
            }
            let segs: Vec<&str> = [
                a.street.as_deref(),
                a.city.as_deref(),
                a.state.as_deref(),
                a.zip.as_deref(),
                a.country.as_deref(),
            ]
            .into_iter()
            .flatten()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .collect();
            (!segs.is_empty()).then(|| segs.join(", "))
        })
        .collect();
    parts.join("; ")
}

fn format_photo(contact: &CanonicalContact) -> Option<String> {
    contact.avatar_hash.as_ref()?;
    let dims = match (contact.avatar_width, contact.avatar_height) {
        (Some(w), Some(h)) if w > 0 && h > 0 => format!("{w}x{h}"),
        _ => "photo".to_owned(),
    };
    match contact.avatar_source.as_deref() {
        Some(src) if !src.trim().is_empty() => Some(format!("{dims} ({})", src.trim())),
        _ => Some(dims),
    }
}

fn sanitize_change(name: &str, field: &str, old_v: &str, new_v: &str) -> AuditFieldChange {
    let lower_field = field.to_ascii_lowercase();
    let is_secret = SECRET_FIELD_TOKENS.iter().any(|t| lower_field.contains(t));
    let old_value = if is_secret {
        Some("[REDACTED]".to_owned())
    } else {
        truncate_clean(old_v, 160)
    };
    let new_value = if is_secret {
        Some("[REDACTED]".to_owned())
    } else {
        truncate_clean(new_v, 160)
    };
    AuditFieldChange {
        contact_name: truncate_clean(name, 120).unwrap_or_else(|| "Unnamed".to_owned()),
        field: field.to_owned(),
        old_value,
        new_value,
    }
}

/// Compare two contact snapshots and return redacted field-level diffs (capped at `MAX_FIELD_CHANGES`).
#[must_use]
pub fn compute_contact_field_changes(
    before: &CanonicalContact,
    after: &CanonicalContact,
) -> Vec<AuditFieldChange> {
    let name = {
        let after_name = contact_display_name(after);
        if after_name == "Unnamed" {
            contact_display_name(before)
        } else {
            after_name
        }
    };

    let before_emails: Vec<&str> = before
        .emails
        .iter()
        .map(|e| e.email.trim())
        .filter(|s| !s.is_empty())
        .collect();
    let after_emails: Vec<&str> = after
        .emails
        .iter()
        .map(|e| e.email.trim())
        .filter(|s| !s.is_empty())
        .collect();

    let before_phones: Vec<&str> = before
        .phones
        .iter()
        .map(|p| p.number.trim())
        .filter(|s| !s.is_empty())
        .collect();
    let after_phones: Vec<&str> = after
        .phones
        .iter()
        .map(|p| p.number.trim())
        .filter(|s| !s.is_empty())
        .collect();

    let mut before_groups: Vec<String> = before.groups.iter().map(ToString::to_string).collect();
    before_groups.sort();
    let mut after_groups: Vec<String> = after.groups.iter().map(ToString::to_string).collect();
    after_groups.sort();

    let checks: [(&str, String, String); 12] = [
        (
            "first_name",
            before.first_name.trim().to_owned(),
            after.first_name.trim().to_owned(),
        ),
        (
            "last_name",
            before.last_name.trim().to_owned(),
            after.last_name.trim().to_owned(),
        ),
        (
            "nick_name",
            before.nick_name.as_deref().unwrap_or("").trim().to_owned(),
            after.nick_name.as_deref().unwrap_or("").trim().to_owned(),
        ),
        (
            "company",
            before.company.as_deref().unwrap_or("").trim().to_owned(),
            after.company.as_deref().unwrap_or("").trim().to_owned(),
        ),
        (
            "title",
            before.title.as_deref().unwrap_or("").trim().to_owned(),
            after.title.as_deref().unwrap_or("").trim().to_owned(),
        ),
        (
            "birthday",
            before.birthday.as_deref().unwrap_or("").trim().to_owned(),
            after.birthday.as_deref().unwrap_or("").trim().to_owned(),
        ),
        (
            "notes",
            before.notes.as_deref().unwrap_or("").trim().to_owned(),
            after.notes.as_deref().unwrap_or("").trim().to_owned(),
        ),
        ("emails", before_emails.join(", "), after_emails.join(", ")),
        ("phones", before_phones.join(", "), after_phones.join(", ")),
        (
            "addresses",
            format_addresses(before),
            format_addresses(after),
        ),
        ("groups", before_groups.join(", "), after_groups.join(", ")),
        (
            "pinned",
            if before.pinned { "Yes" } else { "No" }.to_owned(),
            if after.pinned { "Yes" } else { "No" }.to_owned(),
        ),
    ];

    let mut changes = Vec::new();
    for (field, old_v, new_v) in checks {
        if old_v != new_v && changes.len() < MAX_FIELD_CHANGES {
            changes.push(sanitize_change(&name, field, &old_v, &new_v));
        }
    }

    if before.avatar_hash != after.avatar_hash && changes.len() < MAX_FIELD_CHANGES {
        changes.push(sanitize_change(
            &name,
            "photo",
            format_photo(before).as_deref().unwrap_or(""),
            format_photo(after).as_deref().unwrap_or(""),
        ));
    }

    changes
}
