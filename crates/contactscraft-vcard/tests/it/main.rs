use std::fs;
use std::path::PathBuf;

use contactscraft_vcard::{
    ParsedContact, ParsedEmail, ParsedPhone, ParsedVcardEntry, VcardVersion, embed_vcard_photo,
    extract_addressbook_home_href, extract_principal_href, extract_vcard_photo, is_group_vcard,
    normalize_icloud_uid, parse_carddav_multistatus, parse_csv, parse_signature,
    parse_vcard_entries, parse_vcards, serialize_contact_vcard, serialize_group_vcard,
    stable_group_uuid, write_contacts_csv,
};

fn fixture_path(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../tests/fixtures")
        .join(name)
}

#[test]
fn parses_sample_contacts_and_group_vcards() -> Result<(), Box<dyn std::error::Error>> {
    let raw = fs::read_to_string(fixture_path("sample_contacts.vcf"))?;
    let entries = parse_vcard_entries(&raw)?;

    let mut contacts = Vec::new();
    let mut groups = Vec::new();
    for entry in entries {
        match entry {
            ParsedVcardEntry::Contact(c) => contacts.push(*c),
            ParsedVcardEntry::Group(g) => groups.push(g),
        }
    }

    assert_eq!(contacts.len(), 2);
    assert_eq!(groups.len(), 1);

    let ada = &contacts[0];
    assert_eq!(ada.first_name, "Ada");
    assert_eq!(ada.last_name, "Lovelace");
    assert_eq!(ada.company.as_deref(), Some("Analytical Engines Ltd"));
    assert_eq!(ada.title.as_deref(), Some("Chief Mathematician"));
    assert_eq!(ada.emails.len(), 1);
    assert_eq!(ada.emails[0].label, "Work");
    assert_eq!(ada.emails[0].email, "ada@example.org");
    assert_eq!(ada.phones.len(), 1);
    assert_eq!(ada.addresses.len(), 1);
    assert_eq!(ada.addresses[0].city.as_deref(), Some("London"));
    assert!(
        ada.notes
            .as_deref()
            .is_some_and(|n| n.contains("folded continuation") && n.contains(", with comma"))
    );
    assert!(ada.photo.is_some());

    let grace = &contacts[1];
    assert_eq!(grace.first_name, "Grace");
    assert_eq!(grace.last_name, "Hopper");
    assert!(
        grace
            .photo
            .as_ref()
            .is_some_and(|p| p.media_type == "image/png")
    );

    let group = &groups[0];
    assert_eq!(group.name, "Engineering Team");
    assert_eq!(group.member_uids.len(), 2);
    assert!(is_group_vcard(&group.raw_vcard));
    Ok(())
}

#[test]
fn vcard_round_trip_and_photo_embed() -> Result<(), Box<dyn std::error::Error>> {
    let raw = fs::read_to_string(fixture_path("sample_contacts.vcf"))?;
    let contacts = parse_vcards(&raw)?;
    let ada = &contacts[0];

    let v3 = serialize_contact_vcard(ada, VcardVersion::V3_0);
    let reparsed_v3 = parse_vcards(&v3)?;
    assert_eq!(reparsed_v3.len(), 1);
    assert_eq!(reparsed_v3[0].first_name, ada.first_name);
    assert_eq!(reparsed_v3[0].emails[0].email, ada.emails[0].email);
    assert_eq!(reparsed_v3[0].notes, ada.notes);

    let v4 = serialize_contact_vcard(ada, VcardVersion::V4_0);
    assert!(v4.contains("VERSION:4.0"));
    assert!(v4.contains("PHOTO:data:"));

    let with_new_photo = embed_vcard_photo(&v3, b"fake-jpeg-bytes");
    let extracted =
        extract_vcard_photo(&with_new_photo).ok_or("expected embedded photo to round-trip")?;
    assert_eq!(extracted.bytes, b"fake-jpeg-bytes");

    let group_vcard = serialize_group_vcard(
        "33333333-3333-4333-8333-333333333333",
        "Core Team",
        &["11111111-1111-4111-8111-111111111111".to_owned()],
    );
    assert!(is_group_vcard(&group_vcard));
    let parsed_group = parse_vcard_entries(&group_vcard)?;
    assert!(matches!(
        parsed_group.first(),
        Some(ParsedVcardEntry::Group(g)) if g.name == "Core Team" && g.member_uids.len() == 1
    ));
    Ok(())
}

#[test]
fn icloud_uid_normalization_is_deterministic_uuidv4() -> Result<(), Box<dyn std::error::Error>> {
    let existing_v4 = "11111111-1111-4111-8111-111111111111";
    assert_eq!(normalize_icloud_uid(Some(existing_v4)), existing_v4);

    let normalized_a = normalize_icloud_uid(Some("legacy-uid-42"));
    let normalized_b = normalize_icloud_uid(Some("legacy-uid-42"));
    assert_eq!(normalized_a, normalized_b);
    let parsed = uuid::Uuid::parse_str(&normalized_a)?;
    assert_eq!(parsed.get_version_num(), 4);

    assert_eq!(
        stable_group_uuid(Some("team-alpha"), "Team Alpha"),
        stable_group_uuid(Some("team-alpha"), "Different Name")
    );
    Ok(())
}

#[test]
fn duplicate_uids_in_single_vcf_are_reassigned() -> Result<(), Box<dyn std::error::Error>> {
    let vcf = "\
BEGIN:VCARD
VERSION:3.0
UID:11111111-1111-4111-8111-111111111111
FN:One Example
EMAIL:one@example.com
END:VCARD
BEGIN:VCARD
VERSION:3.0
UID:11111111-1111-4111-8111-111111111111
FN:Two Example
EMAIL:two@example.com
END:VCARD
";
    let parsed = parse_vcards(vcf)?;
    assert_eq!(parsed.len(), 2);
    assert_ne!(parsed[0].uid, parsed[1].uid);
    Ok(())
}

#[test]
fn carddav_multistatus_and_hostile_dtd_rejection() -> Result<(), Box<dyn std::error::Error>> {
    let xml = fs::read(fixture_path("sample_carddav_multistatus.xml"))?;
    let resources = parse_carddav_multistatus(&xml)?;
    assert_eq!(resources.len(), 2);
    assert!(resources[0].is_addressbook);
    assert_eq!(resources[0].ctag.as_deref(), Some("ctag-synthetic-42"));
    assert_eq!(resources[1].etag.as_deref(), Some("etag-abc-123"));
    assert!(resources[1].address_data.is_some());
    // 404 propstat displayname must be ignored.
    assert!(resources[1].display_name.is_none());

    let discovery_xml = br#"<?xml version="1.0" encoding="utf-8"?>
<d:multistatus xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">
  <d:response>
    <d:href>/</d:href>
    <d:propstat>
      <d:prop>
        <d:current-user-principal><d:href>/123/principal/</d:href></d:current-user-principal>
        <card:addressbook-home-set><d:href>/123/carddavhome/</d:href></card:addressbook-home-set>
      </d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
</d:multistatus>"#;
    assert_eq!(
        extract_principal_href(discovery_xml)?.as_deref(),
        Some("/123/principal/")
    );
    assert_eq!(
        extract_addressbook_home_href(discovery_xml)?.as_deref(),
        Some("/123/carddavhome/")
    );

    let hostile = br#"<!DOCTYPE foo [<!ENTITY xxe "boom">]><d:multistatus xmlns:d="DAV:"/>"#;
    assert!(parse_carddav_multistatus(hostile).is_err());
    Ok(())
}

#[test]
fn linkedin_csv_import_and_csv_round_trip() -> Result<(), Box<dyn std::error::Error>> {
    let raw = fs::read_to_string(fixture_path("sample_linkedin_connections.csv"))?;
    let contacts = parse_csv(&raw)?;
    assert_eq!(contacts.len(), 3);
    assert_eq!(contacts[0].first_name, "Elena");
    assert_eq!(contacts[0].last_name, "Rostova");
    assert_eq!(contacts[0].company.as_deref(), Some("Northstar Systems"));
    assert!(contacts[0].groups.contains(&"LinkedIn".to_owned()));
    assert!(
        contacts[0]
            .notes
            .as_deref()
            .is_some_and(|n| n.contains("Connected on LinkedIn: 15 Nov 2024"))
    );
    assert!(contacts[2].emails.is_empty());

    let exported = write_contacts_csv(&contacts);
    let reparsed = parse_csv(&exported)?;
    assert_eq!(reparsed.len(), 3);
    assert_eq!(reparsed[0].emails[0].email, contacts[0].emails[0].email);
    Ok(())
}

#[test]
fn smart_fill_signature_parser_extracts_fields() -> Result<(), Box<dyn std::error::Error>> {
    let sig = "\
Best regards,
Jordan Mercer
VP of Operations | Northwind Dynamics
jordan.mercer@example.com
+1 (415) 555-0192
";
    let parsed = parse_signature(sig);
    assert_eq!(parsed.first_name.as_deref(), Some("Jordan"));
    assert_eq!(parsed.last_name.as_deref(), Some("Mercer"));
    assert_eq!(parsed.title.as_deref(), Some("VP of Operations"));
    assert_eq!(parsed.company.as_deref(), Some("Northwind Dynamics"));
    assert_eq!(parsed.emails.len(), 1);
    assert_eq!(parsed.phones.len(), 1);
    assert_eq!(parsed.phones[0].number, "+14155550192");
    Ok(())
}

#[test]
fn quoted_colon_param_crlf_sanitization_and_csv_single_phone()
-> Result<(), Box<dyn std::error::Error>> {
    // Quoted colon in parameter must not break value splitting.
    let vcf = "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:abc\r\nFN:Quoted Test\r\nN:Test;Quoted;;;\r\nADR;LABEL=\"Home: Apt 4\";TYPE=HOME:;;123 Main St;Austin;TX;78701;USA\r\nEND:VCARD\r\n";
    let parsed = parse_vcards(vcf)?;
    assert_eq!(parsed.len(), 1);
    assert_eq!(
        parsed[0].addresses[0].street.as_deref(),
        Some("123 Main St")
    );

    // Line-injection characters in single-line vCard fields are stripped.
    let mut dirty = ParsedContact {
        uid: Some("uid-1\r\nNOTE:injected".to_owned()),
        first_name: "Safe".to_owned(),
        last_name: "User".to_owned(),
        emails: vec![ParsedEmail {
            label: "Work\r\nX-BAD:1".to_owned(),
            email: "safe@example.org\r\nFN:Evil".to_owned(),
        }],
        phones: vec![ParsedPhone {
            label: "Work".to_owned(),
            number: "415-555-0100".to_owned(),
            country_code: None,
        }],
        ..ParsedContact::default()
    };
    let serialized = serialize_contact_vcard(&dirty, VcardVersion::V3_0);
    assert!(!serialized.contains("\nNOTE:injected"));
    assert!(!serialized.contains("\nFN:Evil"));
    assert!(!serialized.contains("\nX-BAD:1"));

    // Single non-mobile phone must appear only in Phone, not duplicated into Mobile Phone.
    dirty.emails.clear();
    let csv = write_contacts_csv(&[dirty]);
    let data_line = csv.lines().nth(1).ok_or("missing csv row")?;
    let cols: Vec<&str> = data_line.split(',').collect();
    assert_eq!(cols.get(3).copied(), Some("415-555-0100"));
    assert_eq!(cols.get(4).copied(), Some(""));
    Ok(())
}

#[test]
fn vcard_crlf_folding_ablabel_quoted_printable_and_compact_bday()
-> Result<(), Box<dyn std::error::Error>> {
    // 1. CRLF + 75-octet UTF-8-safe folding with multi-byte Unicode and embedded photo.
    let contact = ParsedContact {
        uid: Some("44444444-4444-4444-8444-444444444444".to_owned()),
        first_name: "Jürgen".to_owned(),
        last_name: "Müller".to_owned(),
        notes: Some(
            "Café résumé — 東京 — naïve — über — "
                .repeat(5)
                .trim()
                .to_owned(),
        ),
        photo: Some(contactscraft_vcard::ParsedPhoto {
            bytes: vec![0xAA; 90],
            media_type: "image/jpeg".to_owned(),
        }),
        ..ParsedContact::default()
    };
    let serialized = serialize_contact_vcard(&contact, VcardVersion::V3_0);
    assert!(serialized.contains("\r\n"));
    for physical in serialized.split("\r\n") {
        assert!(
            physical.len() <= 75,
            "physical line exceeded 75 bytes ({}): {physical}",
            physical.len()
        );
    }
    let reparsed = parse_vcards(&serialized)?;
    assert_eq!(reparsed.len(), 1);
    assert_eq!(reparsed[0].first_name, "Jürgen");
    assert_eq!(reparsed[0].notes, contact.notes);
    assert_eq!(reparsed[0].photo.as_ref().map(|p| p.bytes.len()), Some(90));

    // 2. Apple itemN.X-ABLabel binding, QUOTED-PRINTABLE (UTF-8 + soft break + Latin-1),
    //    and compact/timestamp BDAY normalization.
    let tricky = concat!(
        "BEGIN:VCARD\r\n",
        "VERSION:3.0\r\n",
        "N;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:=4D=C3=BCller;=4A=C3=BCrgen;;;\r\n",
        "FN;CHARSET=ISO-8859-1;ENCODING=QUOTED-PRINTABLE:Caf=E9\r\n",
        "NOTE;ENCODING=QUOTED-PRINTABLE:Line1=\r\nContinued\r\n",
        "item1.EMAIL:work@example.org\r\n",
        "item1.X-ABLabel:_$!<Work>!$_\r\n",
        "item2.TEL:+14155550101\r\n",
        "item2.X-ABLabel:Assistant\r\n",
        "item3.ADR:;;77 Studio Way;Berlin;;;DE\r\n",
        "item3.X-ABLabel:Studio\r\n",
        "BDAY:19850322\r\n",
        "END:VCARD\r\n",
        "BEGIN:VCARD\r\n",
        "VERSION:4.0\r\n",
        "FN:Month Day\r\n",
        "BDAY:--0322\r\n",
        "END:VCARD\r\n",
        "BEGIN:VCARD\r\n",
        "VERSION:4.0\r\n",
        "FN:Timestamp Bday\r\n",
        "BDAY:1985-03-22T00:00:00Z\r\n",
        "END:VCARD\r\n",
    );
    let cards = parse_vcards(tricky)?;
    assert_eq!(cards.len(), 3);
    assert_eq!(cards[0].last_name, "Müller");
    assert_eq!(cards[0].first_name, "Jürgen");
    assert_eq!(cards[0].notes.as_deref(), Some("Line1Continued"));
    assert_eq!(cards[0].emails[0].label, "Work");
    assert_eq!(cards[0].phones[0].label, "Assistant");
    assert_eq!(cards[0].addresses[0].label, "Studio");
    assert_eq!(cards[0].birthday.as_deref(), Some("1985-03-22"));
    assert_eq!(cards[1].birthday.as_deref(), Some("--03-22"));
    assert_eq!(cards[2].birthday.as_deref(), Some("1985-03-22"));

    let latin_only = "BEGIN:VCARD\r\nVERSION:2.1\r\nFN;CHARSET=ISO-8859-1;ENCODING=QUOTED-PRINTABLE:Caf=E9\r\nEND:VCARD\r\n";
    let latin_cards = parse_vcards(latin_only)?;
    assert_eq!(latin_cards[0].first_name, "Café");
    Ok(())
}

#[test]
fn linkedin_csv_bom_preamble_url_and_quoted_commas() -> Result<(), Box<dyn std::error::Error>> {
    let raw = concat!(
        "\u{feff}Notes:\n",
        "\"When exporting your connections, some emails may be missing.\"\n",
        "\n",
        "First Name,Last Name,URL,Email Address,Company,Position,Connected On\n",
        "Elena,Rostova,https://www.linkedin.com/in/elena-example,elena@example.org,\"Northstar, Inc.\",\"VP, Product\",15 Nov 2024\n",
        "Priya,Nair,https://www.linkedin.com/in/priya-example,,Kestrel AI,Principal Architect,22 Aug 2024\n",
    );
    let contacts = parse_csv(raw)?;
    assert_eq!(contacts.len(), 2);
    assert_eq!(contacts[0].company.as_deref(), Some("Northstar, Inc."));
    assert_eq!(contacts[0].title.as_deref(), Some("VP, Product"));
    assert!(
        contacts[0]
            .notes
            .as_deref()
            .is_some_and(|n| n.contains("LinkedIn: https://www.linkedin.com/in/elena-example"))
    );
    assert!(contacts[1].emails.is_empty());
    assert!(
        contacts[1]
            .notes
            .as_deref()
            .is_some_and(|n| n.contains("LinkedIn: https://www.linkedin.com/in/priya-example"))
    );
    Ok(())
}
