use contactscraft_core::{
    AccountConfig, AccountProfile, BackupProvider, BackupReason, CanonicalContact, EmailEntry,
    GroupProviderKind, PhoneEntry, ProviderKind, SyncDirection,
};
use contactscraft_engine::{Command, CommandOutput, Engine};
use contactscraft_ui::{
    AccountDraft, ActiveModal, AvatarCache, Catalog, ColumnFilterMode, ColumnId, ConfirmAction,
    ContactDraft, ContactsCraftApp, DEFAULT_VISIBLE_COLUMNS, HelpTab, NameFormat, NavSection,
    RowDensity, SortColumn, ThemeMode, compute_rendered_column_widths, contact_initials,
    filtered_contacts, resolve_palette,
};
use craft_theme::Mode;
use egui::{Context, RawInput, Rect, pos2, vec2};
use uuid::Uuid;

fn seeded_app() -> Result<ContactsCraftApp, Box<dyn std::error::Error>> {
    let mut app = ContactsCraftApp::new(Engine::new());
    let c1 = CanonicalContact {
        id: Uuid::new_v4(),
        first_name: "Ada".to_owned(),
        last_name: "Lovelace".to_owned(),
        company: Some("Analytical Engines".to_owned()),
        title: Some("Chief Mathematician".to_owned()),
        emails: vec![EmailEntry {
            label: "Work".to_owned(),
            email: "ada@example.org".to_owned(),
        }],
        phones: vec![PhoneEntry {
            label: "Mobile".to_owned(),
            number: "(415) 555-0101".to_owned(),
            country_code: None,
        }],
        pinned: true,
        ..CanonicalContact::default()
    };
    let c2 = CanonicalContact {
        id: Uuid::new_v4(),
        first_name: "Ada".to_owned(),
        last_name: "Lovelace".to_owned(),
        emails: vec![EmailEntry {
            label: "Other".to_owned(),
            email: "ada@example.org".to_owned(),
        }],
        ..CanonicalContact::default()
    };
    let c3 = CanonicalContact {
        id: Uuid::new_v4(),
        first_name: "Grace".to_owned(),
        last_name: "Hopper".to_owned(),
        company: Some("Compiler Systems".to_owned()),
        ..CanonicalContact::default()
    };

    app.dispatch(Command::CreateContact {
        contact: Box::new(c1),
    })?;
    app.dispatch(Command::CreateContact {
        contact: Box::new(c2),
    })?;
    app.dispatch(Command::CreateContact {
        contact: Box::new(c3.clone()),
    })?;
    app.dispatch(Command::DeleteContact { id: c3.id })?;
    app.dispatch(Command::CreateGroup {
        name: "Core".to_owned(),
        provider: GroupProviderKind::All,
        member_ids: Vec::new(),
    })?;
    app.dispatch(Command::CreateBackup {
        provider: BackupProvider::Unified,
        reason: BackupReason::Manual,
    })?;
    app.dispatch(Command::AddAccount {
        account: AccountConfig {
            id: "google-main".to_owned(),
            name: "Main Google".to_owned(),
            provider: ProviderKind::Google,
            enabled: true,
            sync_direction: SyncDirection::TwoWay,
            auto_sync_minutes: 15,
            account_profile: AccountProfile::All,
            scoped_groups: Vec::new(),
            account_email: None,
            last_error: None,
        },
    })?;
    Ok(app)
}

fn render_once(ctx: &Context, app: &mut ContactsCraftApp) {
    let input = RawInput {
        screen_rect: Some(Rect::from_min_size(pos2(0.0, 0.0), vec2(1280.0, 800.0))),
        ..RawInput::default()
    };
    let mut output = ctx.run_ui(input, |ui| {
        app.render(ui);
    });
    output.textures_delta.clear();
}

#[test]
fn app_shell_initializes_from_engine() -> Result<(), Box<dyn std::error::Error>> {
    let mut app = ContactsCraftApp::new(Engine::new());
    assert!(app.status_line().contains("ContactsCraft"));
    let out = app.dispatch(Command::SyncPreview)?;
    assert!(matches!(out, CommandOutput::SyncPreview(plan) if plan.total == 0));
    Ok(())
}

#[test]
fn english_catalog_parses_cleanly_via_craft_i18n() -> Result<(), Box<dyn std::error::Error>> {
    let catalog = Catalog::english();
    assert!(
        catalog.parse_problems().is_empty(),
        "catalog parse problems: {:?}",
        catalog.parse_problems()
    );
    assert_eq!(catalog.tr("All Contacts"), "All Contacts");
    assert_eq!(catalog.tr("Untranslated Fallback"), "Untranslated Fallback");
    Ok(())
}

#[test]
fn craft_theme_resolves_light_and_dark_palettes() -> Result<(), Box<dyn std::error::Error>> {
    let light = resolve_palette(Mode::Light, RowDensity::Comfy);
    let dark = resolve_palette(Mode::Dark, RowDensity::Compact);
    assert_ne!(light.bg, dark.bg);
    assert_ne!(light.text, dark.text);
    Ok(())
}

#[test]
fn headless_egui_renders_all_views_and_modals() -> Result<(), Box<dyn std::error::Error>> {
    let ctx = Context::default();
    let mut app = seeded_app()?;

    // Contacts table (Comfy & Compact, A–Z filter, Inspector open)
    render_once(&ctx, &mut app);
    app.ui_state_mut().density = RowDensity::Compact;
    app.ui_state_mut().letter_filter = Some('A');
    app.ui_state_mut().inspector = Some(ContactDraft::new_empty());
    render_once(&ctx, &mut app);
    app.ui_state_mut().inspector = None;
    app.ui_state_mut().letter_filter = None;

    // All primary views
    for nav in [
        NavSection::Dashboard,
        NavSection::Pinned,
        NavSection::MissingPhone,
        NavSection::MissingEmail,
        NavSection::NoCompany,
        NavSection::Source("google-main".to_owned()),
        NavSection::SingleSource,
        NavSection::SyncSources,
        NavSection::Backups,
        NavSection::Trash,
        NavSection::Activity,
        NavSection::AllContacts,
    ] {
        app.set_nav(nav);
        render_once(&ctx, &mut app);
    }

    // All modals
    for modal in [
        ActiveModal::MergeAndFix,
        ActiveModal::DryRunPreview,
        ActiveModal::SmartFill,
        ActiveModal::BulkEdit,
        ActiveModal::CreateGroup,
        ActiveModal::SmartFilterEditor,
        ActiveModal::CommandPalette,
        ActiveModal::AddAccount,
        ActiveModal::Help,
        ActiveModal::None,
    ] {
        app.open_modal(modal);
        render_once(&ctx, &mut app);
    }

    // Exercise AddAccount modal across iCloud App-Password and Local macOS Contacts providers.
    app.open_modal(ActiveModal::AddAccount);
    for provider in [
        ProviderKind::Google,
        ProviderKind::ICloud,
        ProviderKind::M365,
        ProviderKind::MacOs,
    ] {
        app.ui_state_mut().account_draft.provider = provider;
        render_once(&ctx, &mut app);
    }
    app.open_modal(ActiveModal::None);

    // Exercise Help modal across all 4 documentation tabs.
    app.open_modal(ActiveModal::Help);
    for tab in [
        HelpTab::HowSyncWorks,
        HelpTab::ConnectingAccounts,
        HelpTab::SafetyAndShortcuts,
        HelpTab::About,
    ] {
        app.ui_state_mut().help_tab = tab;
        render_once(&ctx, &mut app);
    }
    app.open_modal(ActiveModal::None);

    assert!(!app.ui_state().duplicates.is_empty());
    assert!(!app.ui_state().trash.is_empty());
    assert!(!app.ui_state().backups.is_empty());
    Ok(())
}

#[test]
fn contact_draft_preserves_secondary_addresses_label_and_country_code() {
    let base = CanonicalContact {
        id: Uuid::new_v4(),
        first_name: "Elena".to_owned(),
        last_name: "Vance".to_owned(),
        phones: vec![PhoneEntry {
            label: "Mobile".to_owned(),
            number: "(415) 555-0142".to_owned(),
            country_code: Some("US".to_owned()),
        }],
        addresses: vec![
            contactscraft_core::AddressEntry {
                label: "Home".to_owned(),
                street: Some("100 Main St".to_owned()),
                city: Some("Austin".to_owned()),
                state: Some("TX".to_owned()),
                zip: Some("78701".to_owned()),
                country: Some("USA".to_owned()),
                formatted: None,
            },
            contactscraft_core::AddressEntry {
                label: "Vacation".to_owned(),
                street: Some("200 Beach Rd".to_owned()),
                city: Some("Maui".to_owned()),
                state: Some("HI".to_owned()),
                zip: Some("96753".to_owned()),
                country: Some("USA".to_owned()),
                formatted: None,
            },
        ],
        ..CanonicalContact::default()
    };

    let mut draft = ContactDraft::from_contact(&base);
    draft.city = "Dallas".to_owned();
    let updated = draft.to_contact(Some(&base));
    assert_eq!(updated.phones[0].country_code.as_deref(), Some("US"));
    assert_eq!(updated.addresses.len(), 2);
    assert_eq!(updated.addresses[0].label, "Home");
    assert_eq!(updated.addresses[0].city.as_deref(), Some("Dallas"));
    assert_eq!(updated.addresses[1].label, "Vacation");
}

#[test]
fn column_filters_and_hygiene_nav_filter_contacts() -> Result<(), Box<dyn std::error::Error>> {
    let mut app = seeded_app()?;
    app.ui_state_mut()
        .column_filters
        .insert(ColumnId::Company, ColumnFilterMode::Missing);
    assert_eq!(filtered_contacts(app.ui_state()).len(), 1);

    app.ui_state_mut().column_filters.clear();
    app.ui_state_mut()
        .column_filters
        .insert(ColumnId::Company, ColumnFilterMode::Present);
    assert_eq!(filtered_contacts(app.ui_state()).len(), 1);

    app.ui_state_mut().column_filters.clear();
    app.ui_state_mut().column_filters.insert(
        ColumnId::Email,
        ColumnFilterMode::Contains("example.org".to_owned()),
    );
    assert_eq!(filtered_contacts(app.ui_state()).len(), 2);

    app.ui_state_mut().column_filters.clear();
    app.set_nav(NavSection::MissingPhone);
    assert_eq!(filtered_contacts(app.ui_state()).len(), 1);

    app.set_nav(NavSection::NoCompany);
    assert_eq!(filtered_contacts(app.ui_state()).len(), 1);
    Ok(())
}

#[test]
fn apply_and_export_prefs_round_trips_display_settings() {
    let mut app = ContactsCraftApp::new(Engine::new());
    app.ui_state_mut().theme_mode = ThemeMode::Dark;
    app.ui_state_mut().density = RowDensity::Compact;
    app.ui_state_mut().name_format = NameFormat::LastFirst;
    app.ui_state_mut().visible_columns = vec![ColumnId::Name, ColumnId::Email, ColumnId::City];

    let prefs = app.export_prefs();
    let mut restored = ContactsCraftApp::new(Engine::new());
    restored.apply_prefs(&prefs);
    assert_eq!(restored.ui_state().theme_mode, ThemeMode::Dark);
    assert_eq!(restored.ui_state().density, RowDensity::Compact);
    assert_eq!(restored.ui_state().name_format, NameFormat::LastFirst);
    assert_eq!(
        restored.ui_state().visible_columns,
        vec![ColumnId::Name, ColumnId::Email, ColumnId::City]
    );
}

#[test]
fn avatar_cache_decodes_valid_png_and_survives_corrupt_bytes() {
    let ctx = Context::default();
    let mut cache = AvatarCache::default();

    let mut png_bytes = Vec::new();
    let img = image::RgbaImage::from_pixel(2, 2, image::Rgba([20, 120, 220, 255]));
    assert!(
        img.write_to(
            &mut std::io::Cursor::new(&mut png_bytes),
            image::ImageFormat::Png
        )
        .is_ok()
    );

    let valid_contact = CanonicalContact {
        id: Uuid::new_v4(),
        first_name: "Ada".to_owned(),
        last_name: "Lovelace".to_owned(),
        avatar_hash: Some("valid-hash".to_owned()),
        avatar_bytes: Some(png_bytes),
        ..CanonicalContact::default()
    };
    assert_eq!(contact_initials(&valid_contact), "AL");
    assert!(cache.texture_for(&ctx, &valid_contact).is_some());

    let corrupt_contact = CanonicalContact {
        id: Uuid::new_v4(),
        first_name: "Grace".to_owned(),
        last_name: "Hopper".to_owned(),
        avatar_hash: Some("corrupt-hash".to_owned()),
        avatar_bytes: Some(b"not-a-valid-image".to_vec()),
        ..CanonicalContact::default()
    };
    assert!(cache.texture_for(&ctx, &corrupt_contact).is_none());
}

#[test]
fn compute_rendered_column_widths_flexes_pins_and_clamps() {
    let cols = DEFAULT_VISIBLE_COLUMNS;
    let empty = std::collections::BTreeMap::new();

    // Wide viewport distributes surplus to fill container width.
    let (wide, wide_total) = compute_rendered_column_widths(cols, &empty, 1280.0);
    assert!((1278.0..=1282.0).contains(&wide_total));
    assert!(wide[&ColumnId::Name] > ColumnId::Name.default_width());

    // Custom resized column stays pinned.
    let mut custom = std::collections::BTreeMap::new();
    custom.insert(ColumnId::Company, 320.0);
    let (with_custom, _) = compute_rendered_column_widths(cols, &custom, 1280.0);
    assert_eq!(with_custom[&ColumnId::Company], 320.0);

    // Narrow viewport holds minimum widths for horizontal scrolling.
    let (narrow, narrow_total) = compute_rendered_column_widths(cols, &empty, 400.0);
    assert!(narrow_total > 400.0);
    assert_eq!(narrow[&ColumnId::Name], ColumnId::Name.min_width());
}

#[test]
fn search_matches_phone_digits_city_notes_and_groups_and_pins_float_first()
-> Result<(), Box<dyn std::error::Error>> {
    let mut app = seeded_app()?;
    let group_id = app.ui_state().groups[0].id;
    let mut extra = CanonicalContact {
        id: Uuid::new_v4(),
        first_name: "Alan".to_owned(),
        last_name: "Turing".to_owned(),
        phones: vec![PhoneEntry {
            label: "Mobile".to_owned(),
            number: "(212) 555-0142".to_owned(),
            country_code: None,
        }],
        addresses: vec![contactscraft_core::AddressEntry {
            label: "Work".to_owned(),
            street: None,
            city: Some("Bletchley".to_owned()),
            state: None,
            zip: None,
            country: Some("UK".to_owned()),
            formatted: Some("Bletchley, UK".to_owned()),
        }],
        notes: Some("Enigma cryptanalysis".to_owned()),
        groups: vec![group_id],
        pinned: false,
        ..CanonicalContact::default()
    };
    extra.emails.push(EmailEntry {
        label: "Work".to_owned(),
        email: "alan@example.org".to_owned(),
    });
    app.dispatch(Command::CreateContact {
        contact: Box::new(extra),
    })?;

    // Pinned contact ("Ada Lovelace") floats ahead of unpinned "Alan Turing" even when sorting by Name asc.
    let all = filtered_contacts(app.ui_state());
    assert!(all[0].pinned);

    // Digits-only phone search matches formatted phone number.
    app.ui_state_mut().search_query = "2125550142".to_owned();
    assert_eq!(filtered_contacts(app.ui_state()).len(), 1);
    assert_eq!(filtered_contacts(app.ui_state())[0].first_name, "Alan");

    // City search matches address city.
    app.ui_state_mut().search_query = "bletchley".to_owned();
    assert_eq!(filtered_contacts(app.ui_state()).len(), 1);

    // Notes search matches contact notes.
    app.ui_state_mut().search_query = "enigma".to_owned();
    assert_eq!(filtered_contacts(app.ui_state()).len(), 1);

    // Group name search matches member contacts.
    app.ui_state_mut().search_query = "core".to_owned();
    assert_eq!(filtered_contacts(app.ui_state()).len(), 1);

    // Sort by City works cleanly.
    app.ui_state_mut().search_query.clear();
    app.ui_state_mut().sort_column = SortColumn::City;
    assert!(!filtered_contacts(app.ui_state()).is_empty());
    Ok(())
}

#[test]
fn account_draft_auto_fills_and_confirm_and_credentials_modals_render()
-> Result<(), Box<dyn std::error::Error>> {
    let mut draft = AccountDraft::default();
    assert_eq!(draft.name, "Google Contacts");
    draft.set_provider(ProviderKind::MacOs);
    assert_eq!(draft.name, "Local macOS Contacts");
    draft.name = "My Work Account".to_owned();
    draft.set_provider(ProviderKind::ICloud);
    assert_eq!(draft.name, "My Work Account");

    let empty = ContactDraft::new_empty();
    assert!(!empty.has_minimum_identity());
    assert!(!empty.is_dirty(None));
    let mut named = empty.clone();
    named.first_name = "Ada".to_owned();
    assert!(named.has_minimum_identity());
    assert!(named.is_dirty(None));

    let ctx = Context::default();
    let mut app = seeded_app()?;
    let many_ids: Vec<Uuid> = (0..30).map(|_| Uuid::new_v4()).collect();
    for modal in [
        ActiveModal::Confirm(ConfirmAction::EmptyTrash { count: 2 }),
        ActiveModal::Confirm(ConfirmAction::BulkDelete { ids: many_ids }),
        ActiveModal::Confirm(ConfirmAction::RemoveAccount {
            id: "google-main".to_owned(),
            name: "Main Google".to_owned(),
        }),
        ActiveModal::EditCredentials("google-main".to_owned()),
    ] {
        app.open_modal(modal);
        render_once(&ctx, &mut app);
    }

    // Empty workspace onboarding + narrow 960px viewport render cleanly.
    let mut empty_app = ContactsCraftApp::new(Engine::new());
    let narrow = RawInput {
        screen_rect: Some(Rect::from_min_size(pos2(0.0, 0.0), vec2(960.0, 620.0))),
        ..RawInput::default()
    };
    let mut out = ctx.run_ui(narrow, |ui| empty_app.render(ui));
    out.textures_delta.clear();
    Ok(())
}

fn render_at_size(ctx: &Context, app: &mut ContactsCraftApp, width: f32, height: f32) {
    let input = RawInput {
        screen_rect: Some(Rect::from_min_size(pos2(0.0, 0.0), vec2(width, height))),
        ..RawInput::default()
    };
    let mut output = ctx.run_ui(input, |ui| {
        app.render(ui);
    });
    output.textures_delta.clear();
}

#[test]
fn end_to_end_workflows_and_all_screens_at_standard_and_narrow_sizes()
-> Result<(), Box<dyn std::error::Error>> {
    let ctx = Context::default();
    let mut app = seeded_app()?;

    // 1. Inspector dirty-draft discard guard: Esc once arms confirmation, Esc twice discards.
    let first = app.ui_state().contacts[0].clone();
    let mut draft = ContactDraft::from_contact(&first);
    draft.company = "Edited Corp".to_owned();
    app.ui_state_mut().inspector = Some(draft);
    let esc_input = RawInput {
        screen_rect: Some(Rect::from_min_size(pos2(0.0, 0.0), vec2(1240.0, 780.0))),
        events: vec![egui::Event::Key {
            key: egui::Key::Escape,
            physical_key: Some(egui::Key::Escape),
            pressed: true,
            repeat: false,
            modifiers: egui::Modifiers::NONE,
        }],
        ..RawInput::default()
    };
    let mut out1 = ctx.run_ui(esc_input.clone(), |ui| app.render(ui));
    out1.textures_delta.clear();
    assert!(app.ui_state().inspector.is_some());
    assert!(app.ui_state().inspector_discard_confirm);
    let mut out2 = ctx.run_ui(esc_input, |ui| app.render(ui));
    out2.textures_delta.clear();
    assert!(app.ui_state().inspector.is_none());
    assert!(!app.ui_state().inspector_discard_confirm);

    // 2. Smart Fill signature parsing populates emails & phones and renders preview cleanly.
    app.dispatch(Command::ParseSignature {
        text: "Jordan Lee\nVP Engineering, Orbit Labs\njordan@orbit.example\n+1 (415) 555-0199"
            .to_owned(),
    })?;
    assert!(app.ui_state().smart_fill_result.is_some());
    app.open_modal(ActiveModal::SmartFill);
    render_at_size(&ctx, &mut app, 1240.0, 780.0);
    render_at_size(&ctx, &mut app, 960.0, 620.0);
    app.open_modal(ActiveModal::None);

    // 3. Render every primary screen & key modal at both 1240x780 and 960x620.
    for &(w, h) in &[(1240.0, 780.0), (960.0, 620.0)] {
        for nav in [
            NavSection::Dashboard,
            NavSection::AllContacts,
            NavSection::SyncSources,
            NavSection::Backups,
            NavSection::Trash,
            NavSection::Activity,
        ] {
            app.set_nav(nav);
            render_at_size(&ctx, &mut app, w, h);
        }
        for modal in [
            ActiveModal::MergeAndFix,
            ActiveModal::BulkEdit,
            ActiveModal::AddAccount,
            ActiveModal::LinkedInImport,
            ActiveModal::DryRunPreview,
            ActiveModal::CommandPalette,
            ActiveModal::Help,
            ActiveModal::None,
        ] {
            app.open_modal(modal);
            render_at_size(&ctx, &mut app, w, h);
        }
    }

    // 4. Backup settings round-trip (default 30 -> 45).
    assert_eq!(app.ui_state().backup_retention_count, 30);
    app.dispatch(Command::UpdateBackupSettings {
        retention_count: 45,
        auto_backup_before_sync: false,
    })?;
    assert_eq!(app.ui_state().backup_retention_count, 45);
    assert!(!app.ui_state().auto_backup_before_sync);

    // 5. Merge duplicate cluster with field override reduces contacts and clears cluster.
    let cluster = app.ui_state().duplicates[0].clone();
    app.dispatch(Command::MergeContacts {
        contact_ids: cluster.contacts.clone(),
        primary_id: Some(cluster.contacts[0]),
        overrides: Some(contactscraft_core::MergeFieldOverrides {
            company: Some("Analytical Engines Ltd".to_owned()),
            ..contactscraft_core::MergeFieldOverrides::default()
        }),
    })?;
    assert!(app.ui_state().duplicates.is_empty());
    assert!(
        app.ui_state()
            .contacts
            .iter()
            .any(|c| c.company.as_deref() == Some("Analytical Engines Ltd"))
    );

    // 6. Bulk edit updates company and group membership.
    let cid = app.ui_state().contacts[0].id;
    let gid = app.ui_state().groups[0].id;
    app.dispatch(Command::BulkUpdateContacts {
        contact_ids: vec![cid],
        company: Some("Updated Co".to_owned()),
        title: None,
        profile: Some(contactscraft_core::ContactProfile::Work),
        pinned: Some(true),
        add_group_ids: vec![gid],
        remove_group_ids: Vec::new(),
        clear_notes: false,
    })?;
    let updated = app
        .ui_state()
        .contacts
        .iter()
        .find(|c| c.id == cid)
        .ok_or("updated contact missing")?;
    assert_eq!(updated.company.as_deref(), Some("Updated Co"));
    assert!(updated.groups.contains(&gid));

    // 7. Trash restore brings Grace Hopper back into active contacts.
    let trashed_id = Uuid::parse_str(&app.ui_state().trash[0].contact_id)?;
    app.dispatch(Command::RestoreTrash {
        contact_id: trashed_id,
    })?;
    assert!(app.ui_state().trash.is_empty());
    assert!(app.ui_state().contacts.iter().any(|c| c.id == trashed_id));
    Ok(())
}

#[test]
fn inspector_width_remains_fixed_across_pointer_moves() -> Result<(), Box<dyn std::error::Error>> {
    let mut app = seeded_app()?;
    let target = app.ui_state().contacts[0].clone();
    let catalog = contactscraft_ui::Catalog::english();
    let palette = contactscraft_ui::resolve_palette(Mode::Dark, RowDensity::Comfy);
    let mut avatars = contactscraft_ui::AvatarCache::default();
    app.ui_state_mut().nav = NavSection::AllContacts;
    app.ui_state_mut().inspector = Some(contactscraft_ui::ContactDraft::from_contact(&target));

    let ctx = Context::default();
    let mut widths = Vec::new();
    for frame in 0..10 {
        let pointer = pos2(900.0 + (frame as f32) * 15.0, 220.0 + (frame as f32) * 10.0);
        let input = RawInput {
            screen_rect: Some(Rect::from_min_size(pos2(0.0, 0.0), vec2(1240.0, 780.0))),
            events: vec![egui::Event::PointerMoved(pointer)],
            ..RawInput::default()
        };
        let mut reserved = 0.0;
        let mut out = ctx.run_ui(input, |ui| {
            let before = ui.available_width();
            contactscraft_ui::inspector::render_inspector(
                ui,
                app.ui_state_mut(),
                &mut avatars,
                &catalog,
                &palette,
            );
            let after = ui.available_width();
            reserved = before - after;
        });
        out.textures_delta.clear();
        widths.push(reserved);
    }
    let first = widths[0];
    assert!(
        first > 300.0 && first < 400.0,
        "unexpected inspector width {first}: {widths:?}"
    );
    for w in &widths[1..] {
        assert!(
            (*w - first).abs() < 1.0,
            "inspector width drifted from {first} to {w}: {widths:?}"
        );
    }
    Ok(())
}

#[test]
fn sources_column_filter_by_account_and_edit_credentials_prefills_m365_client_id()
-> Result<(), Box<dyn std::error::Error>> {
    use contactscraft_core::{
        AccountConfig, AccountProfile, ProviderKind, ProviderLink, SyncDirection,
    };
    use std::collections::BTreeMap;

    let mut app = seeded_app()?;
    app.dispatch(Command::AddAccount {
        account: AccountConfig {
            id: "google-a".to_owned(),
            name: "Google A".to_owned(),
            provider: ProviderKind::Google,
            enabled: true,
            sync_direction: SyncDirection::TwoWay,
            auto_sync_minutes: 15,
            account_profile: AccountProfile::All,
            scoped_groups: Vec::new(),
            account_email: Some("a@example.org".to_owned()),
            last_error: None,
        },
    })?;
    app.dispatch(Command::AddAccount {
        account: AccountConfig {
            id: "m365-b".to_owned(),
            name: "Microsoft 365".to_owned(),
            provider: ProviderKind::M365,
            enabled: true,
            sync_direction: SyncDirection::TwoWay,
            auto_sync_minutes: 15,
            account_profile: AccountProfile::All,
            scoped_groups: Vec::new(),
            account_email: None,
            last_error: None,
        },
    })?;

    let mut c_a = app.ui_state().contacts[0].clone();
    let mut links_a = BTreeMap::new();
    links_a.insert(
        "google-a".to_owned(),
        ProviderLink {
            provider: ProviderKind::Google,
            remote_id: "people/a".to_owned(),
            etag: None,
            last_synced_hash: None,
            last_synced_avatar_hash: None,
            last_pushed_photo_hash: None,
            last_pushed_at: None,
            raw_vcard: None,
            read_only: false,
            read_only_reason: None,
            metadata: BTreeMap::new(),
        },
    );
    c_a.links = links_a;
    app.dispatch(Command::UpdateContact {
        contact: Box::new(c_a.clone()),
    })?;

    app.ui_state_mut().column_filters.insert(
        ColumnId::Sources,
        ColumnFilterMode::EqualsAccount("google-a".to_owned()),
    );
    let matched_len = {
        let matched = filtered_contacts(app.ui_state());
        assert_eq!(matched.len(), 1);
        assert_eq!(matched[0].id, c_a.id);
        matched.len()
    };

    app.ui_state_mut()
        .column_filters
        .insert(ColumnId::Sources, ColumnFilterMode::SingleSourceOnly);
    let single = filtered_contacts(app.ui_state());
    assert!(single.len() >= matched_len);

    // Opening EditCredentials for M365 must prefill DEFAULT_MICROSOFT_CLIENT_ID.
    app.open_modal(ActiveModal::EditCredentials("m365-b".to_owned()));
    assert_eq!(
        app.ui_state().account_draft.oauth_client_id,
        contactscraft_ui::AccountDraft::DEFAULT_MICROSOFT_CLIENT_ID
    );
    Ok(())
}
