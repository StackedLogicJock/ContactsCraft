//! CSV and LinkedIn `Connections.csv` parser/writer built on `craft-csv`.

use std::collections::{BTreeMap, HashSet};

use crate::types::{ParsedAddress, ParsedContact, ParsedEmail, ParsedPhone, VcardError};

/// Standard ContactsCraft CSV export/template header row.
pub const CSV_TEMPLATE_HEADERS: &str = "First Name,Last Name,Email,Phone,Mobile Phone,Company,Job Title,Street,City,State,Postal Code,Country,Groups,Notes";

const MAX_CSV_ROWS: usize = 50_000;
const MAX_CSV_FIELDS: usize = 128;

fn normalize_header(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len());
    let mut last_space = true;
    for ch in raw.chars() {
        if ch.is_alphanumeric() {
            for lc in ch.to_lowercase() {
                out.push(lc);
            }
            last_space = false;
        } else if !last_space {
            out.push(' ');
            last_space = true;
        }
    }
    out.trim().to_owned()
}

fn is_header_row(row: &[String]) -> bool {
    const MARKERS: &[&str] = &[
        "first name",
        "last name",
        "email",
        "email address",
        "phone",
        "mobile phone",
        "full name",
        "name",
        "company",
    ];
    let matched = row
        .iter()
        .map(|cell| normalize_header(cell))
        .filter(|h| MARKERS.contains(&h.as_str()))
        .count();
    matched >= 2
}

fn first_of<'a>(row: &'a BTreeMap<String, String>, keys: &[&str]) -> Option<&'a str> {
    keys.iter()
        .find_map(|k| row.get(*k).map(String::as_str))
        .filter(|v| !v.is_empty())
}

fn split_multi_values(raw: &str) -> Vec<String> {
    raw.split([';', ','])
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_owned)
        .collect()
}

fn build_csv_notes(map: &BTreeMap<String, String>) -> (Option<String>, bool) {
    let connected_on = first_of(map, &["connected on"]);
    let linkedin_url = first_of(map, &["url", "profile url", "linkedin url"]);
    let mut note_segments = Vec::new();
    if let Some(base) = first_of(map, &["notes", "note"]) {
        note_segments.push(base.to_owned());
    }
    if let Some(conn) = connected_on {
        note_segments.push(format!("Connected on LinkedIn: {conn}"));
    }
    if let Some(url) = linkedin_url
        && !note_segments.iter().any(|seg| seg.contains(url))
    {
        note_segments.push(format!("LinkedIn: {url}"));
    }
    let notes = (!note_segments.is_empty()).then(|| note_segments.join("\n"));
    (notes, connected_on.is_some())
}

fn parse_row_to_contact(headers: &[String], cells: &[String]) -> Option<ParsedContact> {
    let mut map: BTreeMap<String, String> = BTreeMap::new();
    let mut email_cols: Vec<(String, String)> = Vec::new();
    let mut phone_cols: Vec<(String, String)> = Vec::new();

    for (idx, header) in headers.iter().enumerate() {
        let Some(raw_val) = cells.get(idx) else {
            continue;
        };
        let val = raw_val.trim();
        if val.is_empty() {
            continue;
        }
        map.entry(header.clone()).or_insert_with(|| val.to_owned());

        let is_meta = header.contains("type") || header.contains("label");
        if (header.contains("email") || header.contains("e mail")) && !is_meta {
            let label = if header.contains("work") {
                "Work"
            } else if header.contains("home") {
                "Home"
            } else {
                "Other"
            };
            email_cols.push((label.to_owned(), val.to_owned()));
        } else if ["phone", "mobile", "cell", "tel", "telephone"]
            .iter()
            .any(|tok| header.contains(tok))
            && !is_meta
        {
            let label = if header.contains("work") {
                "Work"
            } else if header.contains("home") {
                "Home"
            } else {
                "Mobile"
            };
            phone_cols.push((label.to_owned(), val.to_owned()));
        }
    }

    let mut first_name = first_of(&map, &["first name", "first", "given name"])
        .unwrap_or("")
        .to_owned();
    let mut last_name = first_of(&map, &["last name", "last", "family name", "surname"])
        .unwrap_or("")
        .to_owned();
    let full_name = first_of(&map, &["name", "full name", "display name"]);
    if first_name.is_empty()
        && last_name.is_empty()
        && let Some(full) = full_name
    {
        let mut parts = full.splitn(2, char::is_whitespace);
        first_name = parts.next().unwrap_or("").trim().to_owned();
        last_name = parts.next().unwrap_or("").trim().to_owned();
    } else if first_name.is_empty()
        && let Some(full) = full_name
    {
        first_name = full.to_owned();
    }

    let company = first_of(
        &map,
        &["company", "organization", "organization name", "org"],
    )
    .map(str::to_owned);
    let title = first_of(
        &map,
        &[
            "position",
            "title",
            "job title",
            "organization title",
            "role",
        ],
    )
    .map(str::to_owned);

    let (notes, is_linkedin) = build_csv_notes(&map);

    let mut groups = Vec::new();
    if is_linkedin {
        groups.push("LinkedIn".to_owned());
    }
    if let Some(raw_groups) = first_of(&map, &["groups", "group", "tags", "tag"]) {
        for g in raw_groups.split([';', '|', ',']) {
            let trimmed = g.trim();
            if !trimmed.is_empty() && !groups.iter().any(|x| x.eq_ignore_ascii_case(trimmed)) {
                groups.push(trimmed.to_owned());
            }
        }
    }

    let street = first_of(&map, &["street", "address", "street address"]).map(str::to_owned);
    let city = first_of(&map, &["city"]).map(str::to_owned);
    let state = first_of(&map, &["state", "province", "region"]).map(str::to_owned);
    let zip = first_of(&map, &["postal code", "zip", "zip code", "postcode"]).map(str::to_owned);
    let country = first_of(&map, &["country"]).map(str::to_owned);
    let mut addresses = Vec::new();
    if street.is_some() || city.is_some() || state.is_some() || zip.is_some() || country.is_some() {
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
        addresses.push(ParsedAddress {
            label: "Work".to_owned(),
            street,
            city,
            state,
            zip,
            country,
            formatted: Some(formatted),
        });
    }

    let mut emails = Vec::new();
    let mut seen_emails = HashSet::new();
    for (label, raw) in email_cols {
        for addr in split_multi_values(&raw) {
            if addr.contains('@') && seen_emails.insert(addr.to_ascii_lowercase()) {
                emails.push(ParsedEmail {
                    label: label.clone(),
                    email: addr,
                });
            }
        }
    }

    let mut phones = Vec::new();
    let mut seen_phones = HashSet::new();
    for (label, raw) in phone_cols {
        for num in split_multi_values(&raw) {
            let digits: String = num.chars().filter(char::is_ascii_digit).collect();
            if digits.len() >= 7 && seen_phones.insert(digits) {
                phones.push(ParsedPhone {
                    label: label.clone(),
                    number: num,
                    country_code: None,
                });
            }
        }
    }

    if first_name.is_empty() && last_name.is_empty() && emails.is_empty() && phones.is_empty() {
        return None;
    }

    Some(ParsedContact {
        first_name,
        last_name,
        company,
        title,
        emails,
        phones,
        addresses,
        notes,
        groups,
        ..ParsedContact::default()
    })
}

/// Parse UTF-8 CSV or LinkedIn `Connections.csv` text into `ParsedContact` records.
pub fn parse_csv(content: &str) -> Result<Vec<ParsedContact>, VcardError> {
    let decoded = craft_csv::decode_utf8(content.as_bytes())
        .map_err(|e| VcardError::InvalidFormat(e.to_string()))?;
    let text = decoded.strip_prefix('\u{feff}').unwrap_or(&decoded);
    if text.trim().is_empty() {
        return Ok(Vec::new());
    }
    let delimiter = char::from(craft_csv::sniff_csv_delimiter(text, '"'));
    let rows = craft_csv::records(text, delimiter, '"', MAX_CSV_ROWS, MAX_CSV_FIELDS);
    if rows.is_empty() {
        return Ok(Vec::new());
    }

    let header_idx = rows.iter().position(|r| is_header_row(r)).unwrap_or(0);
    let headers: Vec<String> = rows
        .get(header_idx)
        .map(|row| row.iter().map(|h| normalize_header(h)).collect())
        .unwrap_or_default();
    if headers.is_empty() {
        return Ok(Vec::new());
    }

    let contacts = rows
        .iter()
        .skip(header_idx + 1)
        .filter_map(|row| parse_row_to_contact(&headers, row))
        .collect();
    Ok(contacts)
}

fn push_csv_row(out: &mut String, fields: &[&str]) {
    for (idx, field) in fields.iter().enumerate() {
        if idx > 0 {
            out.push(',');
        }
        craft_csv::push_field(out, field, ',');
    }
    out.push('\n');
}

/// Serialize `ParsedContact` records to standard RFC 4180 CSV matching `CSV_TEMPLATE_HEADERS`.
#[must_use]
pub fn write_contacts_csv(contacts: &[ParsedContact]) -> String {
    let mut out = String::from(CSV_TEMPLATE_HEADERS);
    out.push('\n');

    for c in contacts {
        let email = c.emails.first().map(|e| e.email.as_str()).unwrap_or("");
        let primary_phone = c
            .phones
            .iter()
            .find(|p| !p.label.eq_ignore_ascii_case("mobile"))
            .map(|p| p.number.as_str())
            .unwrap_or("");
        let mobile_phone = c
            .phones
            .iter()
            .find(|p| p.label.eq_ignore_ascii_case("mobile"))
            .or_else(|| primary_phone.is_empty().then(|| c.phones.first()).flatten())
            .map(|p| p.number.as_str())
            .unwrap_or("");
        let addr = c.addresses.first();
        let groups_joined = c.groups.join("; ");

        push_csv_row(
            &mut out,
            &[
                &c.first_name,
                &c.last_name,
                email,
                primary_phone,
                mobile_phone,
                c.company.as_deref().unwrap_or(""),
                c.title.as_deref().unwrap_or(""),
                addr.and_then(|a| a.street.as_deref()).unwrap_or(""),
                addr.and_then(|a| a.city.as_deref()).unwrap_or(""),
                addr.and_then(|a| a.state.as_deref()).unwrap_or(""),
                addr.and_then(|a| a.zip.as_deref()).unwrap_or(""),
                addr.and_then(|a| a.country.as_deref()).unwrap_or(""),
                &groups_joined,
                c.notes.as_deref().unwrap_or(""),
            ],
        );
    }

    out
}
