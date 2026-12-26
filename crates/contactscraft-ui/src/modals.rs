//! Modal dialogs: Merge & Fix, Sync Dry-Run Preview, Smart Fill, Bulk Edit,
//! Command Palette, Create Group, Smart Filter Editor, and Add Sync Source.

use contactscraft_core::{
    AccountConfig, AccountProfile, ContactProfile, GroupProviderKind, MatchMode, ProviderKind,
    SmartFilter, SmartFilterField, SmartFilterOperator, SmartFilterRule, SyncDirection,
    contact_display_name,
};
use contactscraft_engine::{Command, ProviderCredentials};
use egui::{ComboBox, Context, RichText, ScrollArea, TextEdit, Ui, Window};
use uuid::Uuid;

use crate::i18n::Catalog;
use crate::state::{ActiveModal, ContactDraft, HostAction, MergeTab, NavSection, UiState};
use crate::theme::{ThemePalette, primary_button};

/// Actions emitted from active modals.
#[derive(Default)]
pub struct ModalOutput {
    pub commands: Vec<Command>,
    pub host_actions: Vec<HostAction>,
    pub close: bool,
    pub open_inspector: Option<ContactDraft>,
    pub navigate: Option<NavSection>,
    pub open_modal: Option<ActiveModal>,
}

/// Render whichever modal dialog is currently active.
pub fn render_modals(
    ctx: &Context,
    state: &mut UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
) -> ModalOutput {
    let mut out = ModalOutput::default();
    match state.active_modal.clone() {
        ActiveModal::None => {}
        ActiveModal::MergeAndFix => render_merge_modal(ctx, state, catalog, palette, &mut out),
        ActiveModal::DryRunPreview => render_dry_run_modal(ctx, state, catalog, palette, &mut out),
        ActiveModal::SmartFill => render_smart_fill_modal(ctx, state, catalog, &mut out),
        ActiveModal::BulkEdit => render_bulk_edit_modal(ctx, state, catalog, &mut out),
        ActiveModal::CreateGroup => render_create_group_modal(ctx, state, catalog, &mut out),
        ActiveModal::SmartFilterEditor => {
            render_smart_filter_modal(ctx, state, catalog, &mut out);
        }
        ActiveModal::CommandPalette => render_command_palette(ctx, state, catalog, &mut out),
        ActiveModal::AddAccount => render_add_account_modal(ctx, state, catalog, &mut out),
        ActiveModal::Help => render_help_modal(ctx, catalog, palette, &mut out),
    }
    out
}

fn render_merge_modal(
    ctx: &Context,
    state: &mut UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut ModalOutput,
) {
    Window::new(catalog.tr("Merge & Fix"))
        .collapsible(false)
        .default_width(640.0)
        .show(ctx, |ui| {
            ui.horizontal(|ui| {
                ui.selectable_value(
                    &mut state.merge_tab,
                    MergeTab::Duplicates,
                    format!("{} ({})", catalog.tr("Duplicates"), state.duplicates.len()),
                );
                ui.selectable_value(
                    &mut state.merge_tab,
                    MergeTab::Hygiene,
                    format!("{} ({})", catalog.tr("Hygiene Fixes"), state.hygiene.len()),
                );
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    if ui.button("Close").clicked() {
                        out.close = true;
                    }
                    if ui.button(catalog.tr("Merge All Exact Matches")).clicked() {
                        out.commands.push(Command::MergeAllExact);
                    }
                });
            });
            ui.separator();

            ScrollArea::vertical()
                .max_height(380.0)
                .show(ui, |ui| match state.merge_tab {
                    MergeTab::Duplicates => render_duplicates_tab(ui, state, palette, out),
                    MergeTab::Hygiene => render_hygiene_tab(ui, state, out),
                });
        });
}

fn render_duplicates_tab(
    ui: &mut Ui,
    state: &mut UiState,
    palette: &ThemePalette,
    out: &mut ModalOutput,
) {
    if state.duplicates.is_empty() {
        ui.label("No duplicate clusters detected.");
        return;
    }
    for cluster in &state.duplicates {
        ui.group(|ui| {
            ui.horizontal(|ui| {
                ui.label(
                    RichText::new(format!(
                        "{} ({:.0}%)",
                        cluster.reason,
                        cluster.confidence * 100.0
                    ))
                    .strong()
                    .color(if cluster.confidence >= 1.0 {
                        palette.good
                    } else {
                        palette.warn
                    }),
                );
            });
            let selected_primary = state
                .primary_merge_selection
                .entry(cluster.cluster_id)
                .or_insert_with(|| cluster.contacts.first().copied().unwrap_or_else(Uuid::nil));
            for &cid in &cluster.contacts {
                if let Some(c) = state.contacts.iter().find(|x| x.id == cid) {
                    let email = c.emails.first().map(|e| e.email.as_str()).unwrap_or("");
                    ui.radio_value(
                        selected_primary,
                        cid,
                        format!("{} — {email}", contact_display_name(c)),
                    );
                }
            }
            ui.horizontal(|ui| {
                if ui.button("Merge").clicked() {
                    out.commands.push(Command::MergeContacts {
                        contact_ids: cluster.contacts.clone(),
                        primary_id: Some(*selected_primary),
                        overrides: None,
                    });
                }
                if cluster.contacts.len() >= 2 && ui.button("Ignore").clicked() {
                    out.commands.push(Command::IgnoreDuplicatePair {
                        a: cluster.contacts[0],
                        b: cluster.contacts[1],
                    });
                }
            });
        });
    }
}

fn render_hygiene_tab(ui: &mut Ui, state: &UiState, out: &mut ModalOutput) {
    if state.hygiene.is_empty() {
        ui.label("No hygiene issues found.");
        return;
    }
    for issue in &state.hygiene {
        ui.group(|ui| {
            ui.label(RichText::new(&issue.contact_name).strong());
            ui.label(&issue.summary);
            ui.label(RichText::new(&issue.details).small());
            if ui.button("Apply Fix").clicked() {
                out.commands.push(Command::ApplyHygieneFix {
                    contact_id: issue.contact_id,
                    issue_type: issue.issue_type,
                });
            }
        });
    }
}

fn render_dry_run_modal(
    ctx: &Context,
    state: &mut UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut ModalOutput,
) {
    Window::new(catalog.tr("Sync Dry-Run Preview"))
        .collapsible(false)
        .default_width(540.0)
        .show(ctx, |ui| {
            ui.label(format!(
                "Pending changes: {} ({} contacts, {} deleted contacts, {} deleted groups)",
                state.dry_run.total,
                state.dry_run.unsynced_contacts,
                state.dry_run.pending_deleted_contacts,
                state.dry_run.pending_deleted_groups
            ));
            ui.separator();

            ScrollArea::vertical().max_height(260.0).show(ui, |ui| {
                if state.dry_run.items.is_empty() {
                    ui.label(RichText::new("Everything is up to date.").color(palette.good));
                }
                for item in &state.dry_run.items {
                    ui.horizontal(|ui| {
                        ui.label(RichText::new(&item.name).strong());
                        ui.label(format!("→ {}", item.provider));
                        ui.label(RichText::new(item.reason.label()).color(palette.text_muted));
                    });
                }
            });

            ui.separator();
            ui.checkbox(
                &mut state.force_sync_checked,
                catalog.tr("Force sync (override mass-deletion guard)"),
            );
            ui.horizontal(|ui| {
                if primary_button(ui, catalog.tr("Run Sync Now"), palette).clicked() {
                    out.host_actions.push(HostAction::TriggerSync {
                        provider: None,
                        force: state.force_sync_checked,
                    });
                    out.close = true;
                }
                if ui.button("Close").clicked() {
                    out.close = true;
                }
            });
        });
}

fn render_smart_fill_modal(
    ctx: &Context,
    state: &mut UiState,
    catalog: &Catalog,
    out: &mut ModalOutput,
) {
    Window::new(catalog.tr("Smart Fill"))
        .collapsible(false)
        .default_width(480.0)
        .show(ctx, |ui| {
            ui.label("Paste an email signature or block of contact text:");
            ui.add(
                TextEdit::multiline(&mut state.smart_fill_input)
                    .desired_rows(6)
                    .desired_width(f32::INFINITY),
            );
            ui.horizontal(|ui| {
                if ui.button("Parse").clicked() {
                    out.commands.push(Command::ParseSignature {
                        text: state.smart_fill_input.clone(),
                    });
                }
                if ui.button("Close").clicked() {
                    out.close = true;
                }
            });

            if let Some(parsed) = &state.smart_fill_result {
                ui.separator();
                ui.label(format!(
                    "Name: {} {}",
                    parsed.first_name.as_deref().unwrap_or(""),
                    parsed.last_name.as_deref().unwrap_or("")
                ));
                ui.label(format!(
                    "Role: {} / {}",
                    parsed.title.as_deref().unwrap_or("-"),
                    parsed.company.as_deref().unwrap_or("-")
                ));
                if ui.button("Create Contact from Parsed").clicked() {
                    let mut draft = ContactDraft::new_empty();
                    draft.first_name = parsed.first_name.clone().unwrap_or_default();
                    draft.last_name = parsed.last_name.clone().unwrap_or_default();
                    draft.title = parsed.title.clone().unwrap_or_default();
                    draft.company = parsed.company.clone().unwrap_or_default();
                    draft.emails = parsed.emails.clone();
                    draft.phones = parsed.phones.clone();
                    out.open_inspector = Some(draft);
                    out.close = true;
                }
            }
        });
}

fn sync_direction_label(dir: SyncDirection, catalog: &Catalog) -> &str {
    match dir {
        SyncDirection::TwoWay => catalog.tr("Two-Way Sync"),
        SyncDirection::PullOnly => catalog.tr("Download Only"),
        SyncDirection::PushOnly => catalog.tr("Upload Only"),
    }
}

fn account_profile_label(profile: AccountProfile) -> &'static str {
    match profile {
        AccountProfile::All => "All",
        AccountProfile::Work => "Work",
        AccountProfile::Personal => "Personal",
    }
}

fn contact_profile_opt_label(profile: Option<ContactProfile>) -> &'static str {
    match profile {
        None => "Unchanged",
        Some(ContactProfile::Shared) => "Shared",
        Some(ContactProfile::Work) => "Work",
        Some(ContactProfile::Personal) => "Personal",
    }
}

fn smart_filter_field_label(field: SmartFilterField) -> &'static str {
    match field {
        SmartFilterField::Provider => "Source / Provider",
        SmartFilterField::Group => "Group",
        SmartFilterField::Phone => "Phone",
        SmartFilterField::Email => "Email",
        SmartFilterField::Company => "Company",
        SmartFilterField::City => "City",
        SmartFilterField::Region => "State / Province",
        SmartFilterField::Country => "Country",
        SmartFilterField::Address => "Address",
        SmartFilterField::Notes => "Notes",
        SmartFilterField::Name => "Name",
        SmartFilterField::Title => "Job Title",
        SmartFilterField::Birthday => "Birthday",
        SmartFilterField::Updated => "Last Updated",
        SmartFilterField::Pinned => "Pinned",
    }
}

fn smart_filter_op_label(op: SmartFilterOperator) -> &'static str {
    match op {
        SmartFilterOperator::Contains => "Contains",
        SmartFilterOperator::NotContains => "Does Not Contain",
        SmartFilterOperator::Is => "Is",
        SmartFilterOperator::IsNot => "Is Not",
        SmartFilterOperator::IsEmpty => "Is Empty",
        SmartFilterOperator::IsNotEmpty => "Is Present",
    }
}

const ALL_SMART_FIELDS: &[SmartFilterField] = &[
    SmartFilterField::Name,
    SmartFilterField::Company,
    SmartFilterField::Title,
    SmartFilterField::Email,
    SmartFilterField::Phone,
    SmartFilterField::Group,
    SmartFilterField::Provider,
    SmartFilterField::City,
    SmartFilterField::Region,
    SmartFilterField::Country,
    SmartFilterField::Address,
    SmartFilterField::Notes,
    SmartFilterField::Birthday,
    SmartFilterField::Updated,
    SmartFilterField::Pinned,
];

const ALL_SMART_OPS: &[SmartFilterOperator] = &[
    SmartFilterOperator::Contains,
    SmartFilterOperator::NotContains,
    SmartFilterOperator::Is,
    SmartFilterOperator::IsNot,
    SmartFilterOperator::IsEmpty,
    SmartFilterOperator::IsNotEmpty,
];

fn render_bulk_edit_modal(
    ctx: &Context,
    state: &mut UiState,
    catalog: &Catalog,
    out: &mut ModalOutput,
) {
    Window::new(format!(
        "{} ({} selected)",
        catalog.tr("Bulk Edit"),
        state.selected_ids.len()
    ))
    .collapsible(false)
    .show(ctx, |ui| {
        ui.checkbox(&mut state.bulk_draft.apply_company, "Set Company");
        if state.bulk_draft.apply_company {
            ui.text_edit_singleline(&mut state.bulk_draft.company);
        }
        ui.checkbox(&mut state.bulk_draft.apply_title, "Set Job Title");
        if state.bulk_draft.apply_title {
            ui.text_edit_singleline(&mut state.bulk_draft.title);
        }
        ComboBox::from_id_salt("bulk_profile")
            .selected_text(format!(
                "Profile: {}",
                contact_profile_opt_label(state.bulk_draft.profile)
            ))
            .show_ui(ui, |ui| {
                ui.selectable_value(&mut state.bulk_draft.profile, None, "Unchanged");
                ui.selectable_value(
                    &mut state.bulk_draft.profile,
                    Some(ContactProfile::Shared),
                    "Shared",
                );
                ui.selectable_value(
                    &mut state.bulk_draft.profile,
                    Some(ContactProfile::Work),
                    "Work",
                );
                ui.selectable_value(
                    &mut state.bulk_draft.profile,
                    Some(ContactProfile::Personal),
                    "Personal",
                );
            });
        ui.checkbox(&mut state.bulk_draft.clear_notes, "Clear Notes");

        ui.horizontal(|ui| {
            if ui.button("Apply").clicked() {
                let ids: Vec<Uuid> = state.selected_ids.iter().copied().collect();
                out.commands.push(Command::BulkUpdateContacts {
                    contact_ids: ids,
                    company: state
                        .bulk_draft
                        .apply_company
                        .then(|| state.bulk_draft.company.clone()),
                    title: state
                        .bulk_draft
                        .apply_title
                        .then(|| state.bulk_draft.title.clone()),
                    profile: state.bulk_draft.profile,
                    pinned: state.bulk_draft.pinned,
                    add_group_ids: state.bulk_draft.add_group_id.into_iter().collect(),
                    remove_group_ids: state.bulk_draft.remove_group_id.into_iter().collect(),
                    clear_notes: state.bulk_draft.clear_notes,
                });
                out.close = true;
            }
            if ui.button("Cancel").clicked() {
                out.close = true;
            }
        });
    });
}

fn render_create_group_modal(
    ctx: &Context,
    state: &mut UiState,
    catalog: &Catalog,
    out: &mut ModalOutput,
) {
    Window::new(catalog.tr("+ New Group"))
        .collapsible(false)
        .show(ctx, |ui| {
            ui.label("Group Name");
            ui.text_edit_singleline(&mut state.new_group_name);
            ui.horizontal(|ui| {
                if ui.button("Create").clicked() && !state.new_group_name.trim().is_empty() {
                    out.commands.push(Command::CreateGroup {
                        name: state.new_group_name.trim().to_owned(),
                        provider: GroupProviderKind::All,
                        member_ids: Vec::new(),
                    });
                    state.new_group_name.clear();
                    out.close = true;
                }
                if ui.button("Cancel").clicked() {
                    out.close = true;
                }
            });
        });
}

fn render_smart_filter_modal(
    ctx: &Context,
    state: &mut UiState,
    catalog: &Catalog,
    out: &mut ModalOutput,
) {
    Window::new(catalog.tr("+ New Filter"))
        .collapsible(false)
        .default_width(520.0)
        .show(ctx, |ui| {
            ui.label("Filter Name");
            ui.text_edit_singleline(&mut state.smart_filter_draft.name);
            ui.horizontal(|ui| {
                ui.label("Match");
                ui.selectable_value(
                    &mut state.smart_filter_draft.match_mode,
                    MatchMode::All,
                    "All rules",
                );
                ui.selectable_value(
                    &mut state.smart_filter_draft.match_mode,
                    MatchMode::Any,
                    "Any rule",
                );
            });
            ui.separator();

            let mut remove_idx: Option<usize> = None;
            let rule_count = state.smart_filter_draft.rules.len();
            for (idx, rule) in state.smart_filter_draft.rules.iter_mut().enumerate() {
                ui.horizontal(|ui| {
                    ComboBox::from_id_salt(format!("sf_field_{idx}"))
                        .selected_text(smart_filter_field_label(rule.field))
                        .show_ui(ui, |ui| {
                            for &field in ALL_SMART_FIELDS {
                                ui.selectable_value(
                                    &mut rule.field,
                                    field,
                                    smart_filter_field_label(field),
                                );
                            }
                        });
                    ComboBox::from_id_salt(format!("sf_op_{idx}"))
                        .selected_text(smart_filter_op_label(rule.operator))
                        .show_ui(ui, |ui| {
                            for &op in ALL_SMART_OPS {
                                ui.selectable_value(
                                    &mut rule.operator,
                                    op,
                                    smart_filter_op_label(op),
                                );
                            }
                        });
                    if !matches!(
                        rule.operator,
                        SmartFilterOperator::IsEmpty | SmartFilterOperator::IsNotEmpty
                    ) {
                        ui.add(TextEdit::singleline(&mut rule.value).desired_width(130.0));
                    }
                    if rule_count > 1 && ui.small_button("×").clicked() {
                        remove_idx = Some(idx);
                    }
                });
            }
            if let Some(idx) = remove_idx {
                state.smart_filter_draft.rules.remove(idx);
            }
            if ui.button("+ Add Rule").clicked() {
                state.smart_filter_draft.rules.push(SmartFilterRule {
                    field: SmartFilterField::Company,
                    operator: SmartFilterOperator::Contains,
                    value: String::new(),
                });
            }

            ui.separator();
            ui.horizontal(|ui| {
                if ui.button(catalog.tr("Save")).clicked()
                    && !state.smart_filter_draft.name.trim().is_empty()
                {
                    out.commands.push(Command::SaveSmartFilter {
                        filter: SmartFilter {
                            id: Uuid::new_v4().to_string(),
                            name: state.smart_filter_draft.name.trim().to_owned(),
                            match_mode: state.smart_filter_draft.match_mode,
                            rules: state.smart_filter_draft.rules.clone(),
                        },
                    });
                    state.smart_filter_draft = crate::state::SmartFilterDraft::default();
                    out.close = true;
                }
                if ui.button("Cancel").clicked() {
                    out.close = true;
                }
            });
        });
}

fn render_command_palette(
    ctx: &Context,
    state: &mut UiState,
    catalog: &Catalog,
    out: &mut ModalOutput,
) {
    Window::new(catalog.tr("Command Palette"))
        .collapsible(false)
        .default_width(400.0)
        .show(ctx, |ui| {
            let input = ui.add(
                TextEdit::singleline(&mut state.palette_query)
                    .id(egui::Id::unique("cc_palette_input"))
                    .hint_text("Type a command...")
                    .desired_width(f32::INFINITY),
            );
            if state.focus_palette {
                input.request_focus();
                state.focus_palette = false;
            }
            let q = state.palette_query.trim().to_ascii_lowercase();
            let items: &[(&str, &str)] = &[
                ("dashboard", "Open Dashboard"),
                ("new", "New Contact"),
                ("sync", "Sync Now"),
                ("dry_run", "Open Sync Dry-Run Preview"),
                ("merge", "Open Merge & Fix"),
                ("smart_fill", "Open Smart Fill"),
                ("trash", "Open 90-Day Trash"),
                ("backups", "Open Backups"),
                ("sources", "Open Sync Sources"),
                ("help", "Keyboard Shortcuts"),
            ];
            for (id, label) in items {
                if !q.is_empty() && !label.to_ascii_lowercase().contains(&q) {
                    continue;
                }
                if ui.button(*label).clicked() {
                    match *id {
                        "dashboard" => out.navigate = Some(NavSection::Dashboard),
                        "new" => out.open_inspector = Some(ContactDraft::new_empty()),
                        "sync" => out.host_actions.push(HostAction::TriggerSync {
                            provider: None,
                            force: false,
                        }),
                        "dry_run" => out.open_modal = Some(ActiveModal::DryRunPreview),
                        "merge" => out.open_modal = Some(ActiveModal::MergeAndFix),
                        "smart_fill" => out.open_modal = Some(ActiveModal::SmartFill),
                        "trash" => out.navigate = Some(NavSection::Trash),
                        "backups" => out.navigate = Some(NavSection::Backups),
                        "sources" => out.navigate = Some(NavSection::SyncSources),
                        "help" => out.open_modal = Some(ActiveModal::Help),
                        _ => {}
                    }
                    if !matches!(*id, "dry_run" | "merge" | "smart_fill" | "help") {
                        out.close = true;
                    }
                }
            }
            if ui.button("Close (Esc)").clicked() {
                out.close = true;
            }
        });
}

fn provider_label(provider: ProviderKind, catalog: &Catalog) -> &str {
    match provider {
        ProviderKind::Google => catalog.tr("Google Contacts"),
        ProviderKind::ICloud => catalog.tr("Apple iCloud CardDAV"),
        ProviderKind::M365 => catalog.tr("Microsoft 365"),
        ProviderKind::MacOs => catalog.tr("Local macOS Contacts"),
        ProviderKind::Local => "Local",
    }
}

fn render_icloud_auth_fields(ui: &mut Ui, draft: &mut crate::state::AccountDraft) {
    ui.label("Apple ID");
    ui.text_edit_singleline(&mut draft.apple_id);
    ui.label("App-Specific Password");
    ui.add(TextEdit::singleline(&mut draft.app_password).password(true));
}

fn render_oauth_auth_fields(ui: &mut Ui, draft: &mut crate::state::AccountDraft, is_m365: bool) {
    if is_m365 {
        ui.label("Application (Client) ID");
        ui.text_edit_singleline(&mut draft.oauth_client_id);
        ui.label("Tenant ID");
        ui.text_edit_singleline(&mut draft.oauth_tenant_id);
    } else {
        ui.label("OAuth Client ID");
        ui.text_edit_singleline(&mut draft.oauth_client_id);
        ui.label("Client Secret (optional)");
        ui.add(TextEdit::singleline(&mut draft.oauth_client_secret).password(true));
    }
    ui.label("Manual Access Token (optional)");
    ui.add(TextEdit::singleline(&mut draft.manual_access_token).password(true));
}

fn make_account_config(id: String, draft: &crate::state::AccountDraft) -> AccountConfig {
    AccountConfig {
        id,
        name: draft.name.trim().to_owned(),
        provider: draft.provider,
        enabled: true,
        sync_direction: draft.sync_direction,
        auto_sync_minutes: draft.auto_sync_minutes,
        account_profile: draft.account_profile,
        scoped_groups: Vec::new(),
        last_error: None,
    }
}

fn push_manual_credentials(
    account_id: &str,
    draft: &crate::state::AccountDraft,
    out: &mut ModalOutput,
) {
    match draft.provider {
        ProviderKind::ICloud => {
            if !draft.apple_id.trim().is_empty() && !draft.app_password.trim().is_empty() {
                out.commands.push(Command::SaveAccountCredentials {
                    account_id: account_id.to_owned(),
                    credentials: ProviderCredentials::AppPassword {
                        apple_id: draft.apple_id.trim().to_owned(),
                        app_password: draft.app_password.trim().to_owned(),
                    },
                });
            }
        }
        ProviderKind::Google | ProviderKind::M365 => {
            if !draft.manual_access_token.trim().is_empty() {
                let tenant_id = (draft.provider == ProviderKind::M365)
                    .then(|| draft.oauth_tenant_id.trim())
                    .filter(|s| !s.is_empty())
                    .map(str::to_owned);
                let client_secret = (draft.provider == ProviderKind::Google)
                    .then(|| draft.oauth_client_secret.trim())
                    .filter(|s| !s.is_empty())
                    .map(str::to_owned);
                out.commands.push(Command::SaveAccountCredentials {
                    account_id: account_id.to_owned(),
                    credentials: ProviderCredentials::OAuth2 {
                        client_id: draft.oauth_client_id.trim().to_owned(),
                        client_secret,
                        tenant_id,
                        access_token: draft.manual_access_token.trim().to_owned(),
                        refresh_token: None,
                        expires_at: None,
                        email: None,
                    },
                });
            }
        }
        ProviderKind::MacOs => {
            out.commands.push(Command::SaveAccountCredentials {
                account_id: account_id.to_owned(),
                credentials: ProviderCredentials::LocalOs,
            });
        }
        ProviderKind::Local => {}
    }
}

fn render_add_account_modal(
    ctx: &Context,
    state: &mut UiState,
    catalog: &Catalog,
    out: &mut ModalOutput,
) {
    Window::new("Add Sync Source")
        .collapsible(false)
        .default_width(420.0)
        .show(ctx, |ui| {
            ComboBox::from_id_salt("add_acc_provider")
                .selected_text(provider_label(state.account_draft.provider, catalog))
                .show_ui(ui, |ui| {
                    ui.selectable_value(
                        &mut state.account_draft.provider,
                        ProviderKind::Google,
                        catalog.tr("Google Contacts"),
                    );
                    ui.selectable_value(
                        &mut state.account_draft.provider,
                        ProviderKind::ICloud,
                        catalog.tr("Apple iCloud CardDAV"),
                    );
                    ui.selectable_value(
                        &mut state.account_draft.provider,
                        ProviderKind::M365,
                        catalog.tr("Microsoft 365"),
                    );
                    ui.selectable_value(
                        &mut state.account_draft.provider,
                        ProviderKind::MacOs,
                        catalog.tr("Local macOS Contacts"),
                    );
                });
            ui.label("Account Name");
            ui.text_edit_singleline(&mut state.account_draft.name);
            ComboBox::from_id_salt("add_acc_dir")
                .selected_text(format!(
                    "Direction: {}",
                    sync_direction_label(state.account_draft.sync_direction, catalog)
                ))
                .show_ui(ui, |ui| {
                    ui.selectable_value(
                        &mut state.account_draft.sync_direction,
                        SyncDirection::TwoWay,
                        catalog.tr("Two-Way Sync"),
                    );
                    ui.selectable_value(
                        &mut state.account_draft.sync_direction,
                        SyncDirection::PullOnly,
                        catalog.tr("Download Only"),
                    );
                    ui.selectable_value(
                        &mut state.account_draft.sync_direction,
                        SyncDirection::PushOnly,
                        catalog.tr("Upload Only"),
                    );
                });
            ComboBox::from_id_salt("add_acc_prof")
                .selected_text(format!(
                    "Profile: {}",
                    account_profile_label(state.account_draft.account_profile)
                ))
                .show_ui(ui, |ui| {
                    ui.selectable_value(
                        &mut state.account_draft.account_profile,
                        AccountProfile::All,
                        "All",
                    );
                    ui.selectable_value(
                        &mut state.account_draft.account_profile,
                        AccountProfile::Work,
                        "Work",
                    );
                    ui.selectable_value(
                        &mut state.account_draft.account_profile,
                        AccountProfile::Personal,
                        "Personal",
                    );
                });

            ui.separator();
            match state.account_draft.provider {
                ProviderKind::ICloud => render_icloud_auth_fields(ui, &mut state.account_draft),
                ProviderKind::Google => {
                    render_oauth_auth_fields(ui, &mut state.account_draft, false);
                }
                ProviderKind::M365 => {
                    render_oauth_auth_fields(ui, &mut state.account_draft, true);
                }
                ProviderKind::MacOs => {
                    ui.label(
                        "Uses native macOS Contacts permissions and automatically skips \
                         mirrored Google, Exchange, or iCloud containers when direct connectors \
                         are enabled.",
                    );
                }
                ProviderKind::Local => {}
            }

            ui.separator();
            let has_name = !state.account_draft.name.trim().is_empty();
            let is_oauth = matches!(
                state.account_draft.provider,
                ProviderKind::Google | ProviderKind::M365
            );
            let can_browser_oauth =
                has_name && is_oauth && !state.account_draft.oauth_client_id.trim().is_empty();

            ui.horizontal(|ui| {
                if is_oauth
                    && ui
                        .add_enabled(
                            can_browser_oauth,
                            egui::Button::new(catalog.tr("Add & Sign in with Browser")),
                        )
                        .clicked()
                {
                    let id = format!(
                        "{}-{}",
                        state.account_draft.provider.as_key(),
                        &Uuid::new_v4().to_string()[..8]
                    );
                    let account = make_account_config(id.clone(), &state.account_draft);
                    let client_secret = (state.account_draft.provider == ProviderKind::Google)
                        .then(|| state.account_draft.oauth_client_secret.trim())
                        .filter(|s| !s.is_empty())
                        .map(str::to_owned);
                    let tenant_id = (state.account_draft.provider == ProviderKind::M365)
                        .then(|| state.account_draft.oauth_tenant_id.trim())
                        .filter(|s| !s.is_empty())
                        .map(str::to_owned);
                    out.commands.push(Command::AddAccount { account });
                    out.host_actions.push(HostAction::StartBrowserOAuth {
                        account_id: id,
                        provider: state.account_draft.provider,
                        client_id: state.account_draft.oauth_client_id.trim().to_owned(),
                        client_secret,
                        tenant_id,
                    });
                    state.account_draft.name.clear();
                    state.account_draft.clear_secrets();
                    out.close = true;
                }

                let add_label = if is_oauth { "Add Account" } else { "Add" };
                if ui
                    .add_enabled(has_name, egui::Button::new(add_label))
                    .clicked()
                {
                    let id = format!(
                        "{}-{}",
                        state.account_draft.provider.as_key(),
                        &Uuid::new_v4().to_string()[..8]
                    );
                    let account = make_account_config(id.clone(), &state.account_draft);
                    out.commands.push(Command::AddAccount { account });
                    push_manual_credentials(&id, &state.account_draft, out);
                    state.account_draft.name.clear();
                    state.account_draft.clear_secrets();
                    out.close = true;
                }

                if ui.button("Cancel").clicked() {
                    state.account_draft.clear_secrets();
                    out.close = true;
                }
            });
        });
}

fn render_help_modal(
    ctx: &Context,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut ModalOutput,
) {
    const SHORTCUTS: &[(&str, &str)] = &[
        ("Cmd/Ctrl + K", "Open Command Palette"),
        ("/", "Focus search box"),
        ("N", "Create new contact"),
        ("S", "Trigger sync"),
        ("J / ↓", "Move focus to next contact"),
        ("K / ↑", "Move focus to previous contact"),
        ("Enter", "Open focused contact in Inspector"),
        (
            "Double-Click",
            "Inline edit Name, Company, Title, Email, Phone, or City",
        ),
        ("?", "Toggle Keyboard Shortcuts"),
        ("Esc", "Cancel inline edit, close modal, or close Inspector"),
    ];
    Window::new(catalog.tr("Keyboard Shortcuts"))
        .collapsible(false)
        .default_width(460.0)
        .show(ctx, |ui| {
            egui::Grid::new("cc_shortcuts_grid")
                .num_columns(2)
                .spacing([18.0, 6.0])
                .show(ui, |ui| {
                    for &(key, desc) in SHORTCUTS {
                        ui.label(RichText::new(key).strong().color(palette.accent_text));
                        ui.label(desc);
                        ui.end_row();
                    }
                });
            ui.separator();
            ui.label(
                RichText::new(
                    "Safety: 90-day Trash retention · Mass-deletion guard (> 25) · Pre-action .vcf snapshots",
                )
                .small()
                .color(palette.text_muted),
            );
            ui.add_space(6.0);
            if ui.button("Close").clicked() {
                out.close = true;
            }
        });
}
