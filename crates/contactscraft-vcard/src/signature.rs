//! Deterministic Smart Fill signature parser.

use std::collections::HashSet;
use std::sync::OnceLock;

use regex::Regex;

use crate::types::{ParsedEmail, ParsedPhone};

/// Structured contact fields extracted from a raw email signature or text block.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct ParsedSignature {
    pub first_name: Option<String>,
    pub last_name: Option<String>,
    pub company: Option<String>,
    pub title: Option<String>,
    pub emails: Vec<ParsedEmail>,
    pub phones: Vec<ParsedPhone>,
}

fn email_regex() -> Option<&'static Regex> {
    static RE: OnceLock<Option<Regex>> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+").ok())
        .as_ref()
}

fn phone_regex() -> Option<&'static Regex> {
    static RE: OnceLock<Option<Regex>> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\+?\d[\d\s().-]{6,16}\d").ok())
        .as_ref()
}

fn is_standalone_greeting(line: &str) -> bool {
    let cleaned = line
        .trim()
        .trim_end_matches([',', '.', '!'])
        .trim()
        .to_ascii_lowercase();
    matches!(
        cleaned.as_str(),
        "best"
            | "best regards"
            | "kind regards"
            | "warm regards"
            | "regards"
            | "thanks"
            | "thank you"
            | "many thanks"
            | "cheers"
            | "sincerely"
    )
}

fn strip_greeting_prefix(line: &str) -> &str {
    const PREFIXES: &[&str] = &["best,", "best", "thanks,", "thanks", "regards,", "regards"];
    let trimmed = line.trim();
    let lower = trimmed.to_ascii_lowercase();
    for prefix in PREFIXES {
        if lower.starts_with(prefix) {
            let rest = trimmed[prefix.len()..].trim_start();
            if !rest.is_empty()
                && lower
                    .chars()
                    .nth(prefix.len())
                    .is_some_and(char::is_whitespace)
            {
                return rest;
            }
        }
    }
    trimmed
}

fn split_title_and_company(line: &str) -> (String, Option<String>) {
    const SEPS: &[&str] = &[" at ", " @ ", " | ", " — ", " - "];
    let lower = line.to_ascii_lowercase();
    for sep in SEPS {
        if let Some(pos) = lower.find(sep) {
            let title = line[..pos].trim().to_owned();
            let company = line[pos + sep.len()..].trim().to_owned();
            if !title.is_empty() && !company.is_empty() {
                return (title, Some(company));
            }
        }
    }
    (line.trim().to_owned(), None)
}

/// Deterministically extract name, role, company, emails, and phones from freeform signature text.
#[must_use]
pub fn parse_signature(text: &str) -> ParsedSignature {
    let mut seen_emails = HashSet::new();
    let mut emails = Vec::new();
    if let Some(re) = email_regex() {
        for m in re.find_iter(text) {
            let addr = m.as_str().trim();
            if seen_emails.insert(addr.to_ascii_lowercase()) {
                let label = if emails.is_empty() { "Work" } else { "Other" };
                emails.push(ParsedEmail {
                    label: label.to_owned(),
                    email: addr.to_owned(),
                });
            }
        }
    }

    let mut seen_phones = HashSet::new();
    let mut phones = Vec::new();
    if let Some(re) = phone_regex() {
        for m in re.find_iter(text) {
            let compact: String = m
                .as_str()
                .chars()
                .filter(|c| c.is_ascii_digit() || *c == '+')
                .collect();
            let digit_count = compact.chars().filter(char::is_ascii_digit).count();
            if digit_count >= 7 && seen_phones.insert(compact.clone()) {
                let label = if phones.is_empty() { "Mobile" } else { "Work" };
                phones.push(ParsedPhone {
                    label: label.to_owned(),
                    number: compact,
                    country_code: None,
                });
            }
        }
    }

    let lines: Vec<&str> = text
        .lines()
        .map(str::trim)
        .filter(|l| {
            !l.is_empty()
                && !l.contains('@')
                && !is_standalone_greeting(l)
                && !phone_regex().is_some_and(|re| re.is_match(l))
        })
        .collect();

    let mut first_name = None;
    let mut last_name = None;
    let mut title = None;
    let mut company = None;

    if let Some(first_line) = lines.first() {
        let cleaned = strip_greeting_prefix(first_line);
        let parts: Vec<&str> = cleaned.split_whitespace().collect();
        if parts.len() >= 2 && parts[0].starts_with(|c: char| c.is_ascii_uppercase()) {
            first_name = Some(parts[0].to_owned());
            last_name = Some(parts[1..].join(" "));
        }
    }

    if let Some(second_line) = lines.get(1) {
        let (parsed_title, parsed_company) = split_title_and_company(second_line);
        if !parsed_title.is_empty() {
            title = Some(parsed_title);
        }
        company = parsed_company;
    }

    if company.is_none()
        && let Some(third_line) = lines.get(2)
    {
        company = Some((*third_line).to_owned());
    }

    ParsedSignature {
        first_name,
        last_name,
        company,
        title,
        emails,
        phones,
    }
}
