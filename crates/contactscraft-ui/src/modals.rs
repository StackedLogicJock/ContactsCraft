//! Modal dialogs: Merge & Fix, Sync Dry-Run Preview, Smart Fill, Bulk Edit,
//! Command Palette, Create Group, Smart Filter Editor, and Add Sync Source.

use contactscraft_core::{
    AccountConfig, AccountProfile, ContactProfile, GroupProviderKind, MASS_DELETE_THRESHOLD,
    MatchMode, ProviderKind, SmartFilter, SmartFilterField, SmartFilterOperator, SmartFilterRule,
    SyncDirection, contact_display_name,
};
use contactscraft_engine::{Command, ProviderCredentials};
use egui::{Align2, ComboBox, Context, RichText, ScrollArea, TextEdit, Ui, Window};
use uuid::Uuid;

use crate::i18n::Catalog;
use crate::icons::paint_provider_icon;
use crate::state::{
    ActiveModal, BulkEditDraft, ConfirmAction, ContactDraft, HelpTab, HostAction, MergeTab,
    NavSection, UiState,
};
use crate::theme::{
    ThemePalette, card_frame, danger_button, pill_badge, primary_button, semibold_font,
    subtle_card_frame,
};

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
    if state.active_modal != ActiveModal::None {
        render_modal_scrim(ctx, palette);
    }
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
        ActiveModal::CommandPalette => {
            render_command_palette(ctx, state, catalog, palette, &mut out);
        }
        ActiveModal::AddAccount => render_add_account_modal(ctx, state, catalog, palette, &mut out),
        ActiveModal::EditCredentials(account_id) => {
            render_edit_credentials_modal(ctx, state, &account_id, catalog, palette, &mut out);
        }
        ActiveModal::Confirm(action) => {
            render_confirm_modal(ctx, state, &action, palette, &mut out);
        }
        ActiveModal::Help => render_help_modal(ctx, state, catalog, palette, &mut out),
    }
    out
}

fn render_modal_scrim(ctx: &Context, palette: &ThemePalette) {
    let screen = ctx.content_rect();
    let scrim_color = egui::Color32::from_black_alpha(if palette.is_dark { 115 } else { 55 });
    egui::Area::new(egui::Id::unique("cc_modal_scrim"))
        .order(egui::Order::Middle)
        .fixed_pos(screen.min)
        .show(ctx, |ui| {
            let (rect, _) = ui.allocate_exact_size(screen.size(), egui::Sense::click());
            ui.painter()
                .rect_filled(rect, egui::CornerRadius::ZERO, scrim_color);
        });
}

fn render_merge_modal(
    ctx: &Context,
    state: &mut UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut ModalOutput,
) {
    Window::new(catalog.tr("Merge & Fix"))
        .anchor(Align2::CENTER_CENTER, [0.0, 0.0])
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
                    let phone = c.phones.first().map(|p| p.number.as_str()).unwrap_or("");
                    let company = c.company.as_deref().unwrap_or("");
                    let details = [email, phone, company]
                        .into_iter()
                        .filter(|s| !s.is_empty())
                        .collect::<Vec<_>>()
                        .join(" · ");
                    let label = if details.is_empty() {
                        contact_display_name(c)
                    } else {
                        format!("{} — {details}", contact_display_name(c))
                    };
                    ui.horizontal_wrapped(|ui| {
                        ui.radio_value(selected_primary, cid, label);
                        for src in c.links.keys().take(2) {
                            let (badge, fg, bg) = crate::theme::provider_badge_style(src, palette);
                            pill_badge(ui, badge, fg, bg, palette.border);
                        }
                    });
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
                    let first = cluster.contacts[0];
                    for &other in &cluster.contacts[1..] {
                        out.commands
                            .push(Command::IgnoreDuplicatePair { a: first, b: other });
                    }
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
        .anchor(Align2::CENTER_CENTER, [0.0, 0.0])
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
        .anchor(Align2::CENTER_CENTER, [0.0, 0.0])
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
    .anchor(Align2::CENTER_CENTER, [0.0, 0.0])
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
        ComboBox::from_id_salt("bulk_pin")
            .selected_text(match state.bulk_draft.pinned {
                None => "Pinned: Unchanged",
                Some(true) => "Pinned: Pin Selected",
                Some(false) => "Pinned: Unpin Selected",
            })
            .show_ui(ui, |ui| {
                ui.selectable_value(&mut state.bulk_draft.pinned, None, "Unchanged");
                ui.selectable_value(&mut state.bulk_draft.pinned, Some(true), "Pin Selected");
                ui.selectable_value(&mut state.bulk_draft.pinned, Some(false), "Unpin Selected");
            });
        if !state.groups.is_empty() {
            let add_label = state
                .bulk_draft
                .add_group_id
                .and_then(|gid| state.groups.iter().find(|g| g.id == gid))
                .map_or("None", |g| g.name.as_str());
            ComboBox::from_id_salt("bulk_add_group")
                .selected_text(format!("Add to Group: {add_label}"))
                .show_ui(ui, |ui| {
                    ui.selectable_value(&mut state.bulk_draft.add_group_id, None, "None");
                    for g in &state.groups {
                        ui.selectable_value(
                            &mut state.bulk_draft.add_group_id,
                            Some(g.id),
                            &g.name,
                        );
                    }
                });
            let rem_label = state
                .bulk_draft
                .remove_group_id
                .and_then(|gid| state.groups.iter().find(|g| g.id == gid))
                .map_or("None", |g| g.name.as_str());
            ComboBox::from_id_salt("bulk_remove_group")
                .selected_text(format!("Remove from Group: {rem_label}"))
                .show_ui(ui, |ui| {
                    ui.selectable_value(&mut state.bulk_draft.remove_group_id, None, "None");
                    for g in &state.groups {
                        ui.selectable_value(
                            &mut state.bulk_draft.remove_group_id,
                            Some(g.id),
                            &g.name,
                        );
                    }
                });
        }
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
                state.bulk_draft = BulkEditDraft::default();
                state.selected_ids.clear();
                out.close = true;
            }
            if ui.button("Cancel").clicked() {
                state.bulk_draft = BulkEditDraft::default();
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
        .anchor(Align2::CENTER_CENTER, [0.0, 0.0])
        .collapsible(false)
        .default_width(340.0)
        .show(ctx, |ui| {
            ui.label("Group Name");
            let te = ui.add(
                TextEdit::singleline(&mut state.new_group_name)
                    .hint_text("e.g., VIP Clients or Family")
                    .desired_width(f32::INFINITY),
            );
            let valid = !state.new_group_name.trim().is_empty();
            let submit_enter = te.lost_focus() && ctx.input(|i| i.key_pressed(egui::Key::Enter));
            ui.add_space(6.0);
            ui.horizontal(|ui| {
                let clicked = ui
                    .add_enabled(valid, egui::Button::new("Create"))
                    .on_disabled_hover_text("Enter a group name")
                    .clicked();
                if valid && (clicked || submit_enter) {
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
        .anchor(Align2::CENTER_CENTER, [0.0, 0.0])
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
            let can_save = !state.smart_filter_draft.name.trim().is_empty();
            ui.horizontal(|ui| {
                if ui
                    .add_enabled(can_save, egui::Button::new(catalog.tr("Save")))
                    .on_disabled_hover_text("Enter a filter name")
                    .clicked()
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

enum PaletteItem {
    Command(&'static str, &'static str),
    Contact(Uuid, String),
}

fn execute_palette_item(item: &PaletteItem, state: &UiState, out: &mut ModalOutput) {
    match item {
        PaletteItem::Command(id, _) => {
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
        PaletteItem::Contact(cid, _) => {
            if let Some(c) = state.contacts.iter().find(|x| x.id == *cid) {
                out.open_inspector = Some(ContactDraft::from_contact(c));
                out.close = true;
            }
        }
    }
}

fn render_command_palette(
    ctx: &Context,
    state: &mut UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut ModalOutput,
) {
    Window::new(catalog.tr("Command Palette"))
        .anchor(Align2::CENTER_CENTER, [0.0, 0.0])
        .collapsible(false)
        .default_width(440.0)
        .show(ctx, |ui| {
            let input = ui.add(
                TextEdit::singleline(&mut state.palette_query)
                    .id(egui::Id::unique("cc_palette_input"))
                    .hint_text("Type a command or contact name...")
                    .desired_width(f32::INFINITY),
            );
            if state.focus_palette {
                input.request_focus();
                state.focus_palette = false;
            }
            if input.changed() {
                state.palette_selected_idx = 0;
            }

            let q = state.palette_query.trim().to_ascii_lowercase();
            const COMMANDS: &[(&str, &str)] = &[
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
            let mut entries: Vec<PaletteItem> = COMMANDS
                .iter()
                .filter(|(_, label)| q.is_empty() || label.to_ascii_lowercase().contains(&q))
                .map(|&(id, label)| PaletteItem::Command(id, label))
                .collect();

            if !q.is_empty() {
                for c in state
                    .contacts
                    .iter()
                    .filter(|c| {
                        contact_display_name(c).to_ascii_lowercase().contains(&q)
                            || c.emails
                                .iter()
                                .any(|e| e.email.to_ascii_lowercase().contains(&q))
                    })
                    .take(5)
                {
                    let name = contact_display_name(c);
                    let email = c.emails.first().map(|e| e.email.as_str()).unwrap_or("");
                    let label = if email.is_empty() {
                        format!("Contact: {name}")
                    } else {
                        format!("Contact: {name} ({email})")
                    };
                    entries.push(PaletteItem::Contact(c.id, label));
                }
            }

            let (down, up, enter) = ctx.input(|i| {
                (
                    i.key_pressed(egui::Key::ArrowDown),
                    i.key_pressed(egui::Key::ArrowUp),
                    i.key_pressed(egui::Key::Enter),
                )
            });
            if !entries.is_empty() {
                if down {
                    state.palette_selected_idx = (state.palette_selected_idx + 1) % entries.len();
                } else if up {
                    state.palette_selected_idx = state
                        .palette_selected_idx
                        .checked_sub(1)
                        .unwrap_or(entries.len() - 1);
                } else {
                    state.palette_selected_idx = state.palette_selected_idx.min(entries.len() - 1);
                }
                if enter {
                    execute_palette_item(&entries[state.palette_selected_idx], state, out);
                    return;
                }
            }

            ui.add_space(6.0);
            if entries.is_empty() {
                ui.label(
                    RichText::new("No matching commands or contacts.")
                        .small()
                        .color(palette.text_muted),
                );
            } else {
                for (idx, item) in entries.iter().enumerate() {
                    let selected = idx == state.palette_selected_idx;
                    let label = match item {
                        PaletteItem::Command(_, l) => *l,
                        PaletteItem::Contact(_, l) => l.as_str(),
                    };
                    let fill = if selected {
                        palette.accent_soft
                    } else {
                        egui::Color32::TRANSPARENT
                    };
                    let fg = if selected {
                        palette.accent_text
                    } else {
                        palette.text
                    };
                    if ui
                        .add_sized(
                            [ui.available_width(), 28.0],
                            egui::Button::new(RichText::new(label).color(fg))
                                .fill(fill)
                                .stroke(egui::Stroke::NONE),
                        )
                        .clicked()
                    {
                        execute_palette_item(item, state, out);
                    }
                }
            }
            ui.separator();
            ui.horizontal(|ui| {
                ui.label(
                    RichText::new("↑/↓ to navigate · Enter to run · Esc to close")
                        .small()
                        .color(palette.text_muted),
                );
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    if ui.button("Close (Esc)").clicked() {
                        out.close = true;
                    }
                });
            });
        });
}

fn render_icloud_auth_fields(ui: &mut Ui, draft: &mut crate::state::AccountDraft) {
    ui.label("Apple ID");
    ui.text_edit_singleline(&mut draft.apple_id);
    ui.label("App-Specific Password");
    ui.add(TextEdit::singleline(&mut draft.app_password).password(true));
}

fn render_oauth_auth_fields(
    ui: &mut Ui,
    state: &mut UiState,
    is_m365: bool,
    palette: &ThemePalette,
    out: &mut ModalOutput,
) {
    ui.horizontal(|ui| {
        ui.label(
            RichText::new(if is_m365 {
                "Sign in with Microsoft Entra OAuth2 PKCE in your browser."
            } else {
                "Sign in with Google OAuth2 PKCE in your browser."
            })
            .small()
            .color(palette.text_muted),
        );
        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
            if ui.small_button("Setup Guide").clicked() {
                state.help_tab = HelpTab::ConnectingAccounts;
                out.open_modal = Some(ActiveModal::Help);
            }
        });
    });
    ui.add_space(4.0);
    let draft = &mut state.account_draft;
    if is_m365 {
        ui.label("Application (Client) ID");
        ui.add(
            TextEdit::singleline(&mut draft.oauth_client_id)
                .hint_text("xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx")
                .desired_width(f32::INFINITY),
        );
        ui.label("Tenant ID");
        ui.add(
            TextEdit::singleline(&mut draft.oauth_tenant_id)
                .hint_text("common")
                .desired_width(f32::INFINITY),
        );
    } else {
        ui.label("OAuth Client ID");
        ui.add(
            TextEdit::singleline(&mut draft.oauth_client_id)
                .hint_text("xxxx.apps.googleusercontent.com")
                .desired_width(f32::INFINITY),
        );
        ui.label("Client Secret (optional)");
        ui.add(
            TextEdit::singleline(&mut draft.oauth_client_secret)
                .password(true)
                .desired_width(f32::INFINITY),
        );
    }
    ui.add_space(4.0);
    ui.collapsing("Advanced: Manual Access Token", |ui| {
        ui.label(
            RichText::new("Only needed if you are pasting an existing bearer token manually.")
                .small()
                .color(palette.text_muted),
        );
        ui.add(
            TextEdit::singleline(&mut draft.manual_access_token)
                .password(true)
                .desired_width(f32::INFINITY),
        );
    });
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

fn render_provider_cards(
    ui: &mut Ui,
    state: &mut UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
) {
    ui.label(
        RichText::new("CHOOSE PROVIDER")
            .font(semibold_font(10.0))
            .color(palette.text_muted),
    );
    ui.add_space(4.0);
    let macos_connected = state
        .accounts
        .iter()
        .any(|a| a.provider == ProviderKind::MacOs);
    let choices = [
        (
            0usize,
            ProviderKind::Google,
            catalog.tr("Google Contacts"),
            "OAuth2 · Full two-way sync",
            "Recommended",
        ),
        (
            1usize,
            ProviderKind::M365,
            catalog.tr("Microsoft 365"),
            "OAuth2 · Outlook & Exchange",
            "Recommended",
        ),
        (
            0usize,
            ProviderKind::ICloud,
            catalog.tr("Apple iCloud CardDAV"),
            "Direct cloud · App-specific password",
            "iCloud",
        ),
        (
            1usize,
            ProviderKind::MacOs,
            catalog.tr("Local macOS Contacts"),
            "Native Mac address book fallback",
            if macos_connected {
                "Connected"
            } else {
                "1-Click"
            },
        ),
    ];
    ui.columns(2, |cols| {
        for (col_idx, kind, title, hint, tag) in choices {
            let selected = state.account_draft.provider == kind;
            let fill = if selected {
                palette.accent_soft
            } else {
                palette.panel
            };
            let stroke = if selected {
                egui::Stroke::new(1.5, palette.accent)
            } else {
                egui::Stroke::new(1.0, palette.border)
            };
            let resp = egui::Frame::NONE
                .fill(fill)
                .stroke(stroke)
                .corner_radius(egui::CornerRadius::same(10))
                .inner_margin(egui::Margin::same(11))
                .show(&mut cols[col_idx], |ui| {
                    ui.set_min_width(ui.available_width());
                    ui.horizontal(|ui| {
                        paint_provider_icon(ui, kind, 26.0, palette);
                        ui.add_space(4.0);
                        ui.vertical(|ui| {
                            ui.horizontal(|ui| {
                                ui.label(
                                    RichText::new(title)
                                        .font(semibold_font(12.5))
                                        .color(palette.text),
                                );
                                pill_badge(
                                    ui,
                                    tag,
                                    if selected {
                                        palette.accent_text
                                    } else {
                                        palette.text_muted
                                    },
                                    if selected {
                                        palette.raised
                                    } else {
                                        palette.control
                                    },
                                    palette.border,
                                );
                            });
                            ui.label(RichText::new(hint).small().color(palette.text_muted));
                        });
                    });
                })
                .response;
            let card_resp = resp.interact(egui::Sense::click());
            card_resp.widget_info(|| {
                egui::WidgetInfo::selected(egui::Role::Button, true, selected, title)
            });
            if card_resp.clicked() {
                state.account_draft.set_provider(kind);
            }
            cols[col_idx].add_space(6.0);
        }
    });
}

fn render_add_account_modal(
    ctx: &Context,
    state: &mut UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut ModalOutput,
) {
    Window::new("Add Sync Source")
        .anchor(Align2::CENTER_CENTER, [0.0, 0.0])
        .collapsible(false)
        .default_width(500.0)
        .show(ctx, |ui| {
            render_provider_cards(ui, state, catalog, palette);
            ui.add_space(6.0);
            subtle_card_frame(palette).show(ui, |ui| {
                ui.label(
                    RichText::new("Account Name")
                        .small()
                        .color(palette.text_muted),
                );
                ui.add(
                    TextEdit::singleline(&mut state.account_draft.name)
                        .hint_text("e.g., Personal Google or Work iCloud")
                        .desired_width(f32::INFINITY),
                );
                ui.add_space(4.0);
                ui.horizontal(|ui| {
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
                });

                ui.add_space(6.0);
                match state.account_draft.provider {
                    ProviderKind::ICloud => render_icloud_auth_fields(ui, &mut state.account_draft),
                    ProviderKind::Google => {
                        render_oauth_auth_fields(ui, state, false, palette, out);
                    }
                    ProviderKind::M365 => {
                        render_oauth_auth_fields(ui, state, true, palette, out);
                    }
                    ProviderKind::MacOs => {
                        ui.label(
                            RichText::new(
                                "Uses native macOS Contacts permissions and automatically skips \
                                 mirrored Google, Exchange, or iCloud containers when direct \
                                 cloud connectors are enabled.",
                            )
                            .small()
                            .color(palette.text_muted),
                        );
                    }
                    ProviderKind::Local => {}
                }
            });

            ui.add_space(10.0);
            render_add_account_footer(ui, state, catalog, palette, out);
        });
}

fn render_add_account_footer(
    ui: &mut Ui,
    state: &mut UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut ModalOutput,
) {
    let trimmed_name = state.account_draft.name.trim();
    let has_name = !trimmed_name.is_empty();
    let is_oauth = matches!(
        state.account_draft.provider,
        ProviderKind::Google | ProviderKind::M365
    );
    let is_icloud = state.account_draft.provider == ProviderKind::ICloud;
    let has_icloud_creds = !state.account_draft.apple_id.trim().is_empty()
        && !state.account_draft.app_password.trim().is_empty();
    let duplicate_singleton = matches!(
        state.account_draft.provider,
        ProviderKind::MacOs | ProviderKind::Local
    ) && state
        .accounts
        .iter()
        .any(|a| a.provider == state.account_draft.provider);
    let normalized_name = trimmed_name.to_ascii_lowercase();
    let duplicate_name = has_name
        && state.accounts.iter().any(|a| {
            a.provider == state.account_draft.provider
                && a.name.trim().to_ascii_lowercase() == normalized_name
        });
    let provider_at_cap = matches!(
        state.account_draft.provider,
        ProviderKind::Google | ProviderKind::ICloud | ProviderKind::M365
    ) && state
        .accounts
        .iter()
        .filter(|a| a.provider == state.account_draft.provider)
        .count()
        >= contactscraft_engine::MAX_ACCOUNTS_PER_PROVIDER;
    let blocked = duplicate_singleton || duplicate_name || provider_at_cap;
    let can_browser_oauth =
        !blocked && has_name && is_oauth && !state.account_draft.oauth_client_id.trim().is_empty();

    let (hint, is_warn) = if duplicate_singleton {
        (
            Some(
                "Local macOS Contacts is already connected. Edit or remove the existing source instead."
                    .to_owned(),
            ),
            true,
        )
    } else if duplicate_name {
        (
            Some(format!(
                "A source named \"{trimmed_name}\" already exists for this provider. Choose a unique name."
            )),
            true,
        )
    } else if provider_at_cap {
        (
            Some(format!(
                "Maximum of {} accounts reached for this provider.",
                contactscraft_engine::MAX_ACCOUNTS_PER_PROVIDER
            )),
            true,
        )
    } else if !has_name {
        (Some("Enter an Account Name to continue.".to_owned()), false)
    } else if is_oauth && state.account_draft.oauth_client_id.trim().is_empty() {
        (
            Some(
                "Enter an OAuth Client ID to sign in with your browser, or click Add Manually."
                    .to_owned(),
            ),
            false,
        )
    } else if is_icloud && !has_icloud_creds {
        (
            Some("Enter both your Apple ID and 16-character App-Specific Password.".to_owned()),
            false,
        )
    } else {
        (None, false)
    };
    if let Some(msg) = hint {
        ui.label(RichText::new(msg).small().color(if is_warn {
            palette.warn
        } else {
            palette.text_muted
        }));
        ui.add_space(4.0);
    }

    ui.horizontal(|ui| {
        if is_oauth {
            ui.add_enabled_ui(can_browser_oauth, |ui| {
                if primary_button(ui, catalog.tr("Add & Sign in with Browser"), palette).clicked() {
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
                    state.account_draft = crate::state::AccountDraft::default();
                    out.close = true;
                }
            });
        }

        let add_label = if is_oauth {
            "Add Manually"
        } else {
            "Add Source"
        };
        let can_add_direct = !blocked && has_name && (!is_icloud || has_icloud_creds);
        ui.add_enabled_ui(can_add_direct, |ui| {
            let clicked = if is_oauth {
                ui.button(add_label).clicked()
            } else {
                primary_button(ui, add_label, palette).clicked()
            };
            if clicked {
                let id = format!(
                    "{}-{}",
                    state.account_draft.provider.as_key(),
                    &Uuid::new_v4().to_string()[..8]
                );
                let account = make_account_config(id.clone(), &state.account_draft);
                out.commands.push(Command::AddAccount { account });
                push_manual_credentials(&id, &state.account_draft, out);
                state.account_draft = crate::state::AccountDraft::default();
                out.close = true;
            }
        });

        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
            if ui.button("Cancel").clicked() {
                state.account_draft.clear_secrets();
                out.close = true;
            }
        });
    });
}

fn render_edit_credentials_modal(
    ctx: &Context,
    state: &mut UiState,
    account_id: &str,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut ModalOutput,
) {
    let Some(account) = state.accounts.iter().find(|a| a.id == account_id).cloned() else {
        out.close = true;
        return;
    };
    let is_oauth = matches!(account.provider, ProviderKind::Google | ProviderKind::M365);
    Window::new(format!("Sign in — {}", account.name))
        .anchor(Align2::CENTER_CENTER, [0.0, 0.0])
        .collapsible(false)
        .default_width(460.0)
        .show(ctx, |ui| {
            subtle_card_frame(palette).show(ui, |ui| match account.provider {
                ProviderKind::ICloud => render_icloud_auth_fields(ui, &mut state.account_draft),
                ProviderKind::Google => render_oauth_auth_fields(ui, state, false, palette, out),
                ProviderKind::M365 => render_oauth_auth_fields(ui, state, true, palette, out),
                _ => {
                    ui.label("No manual credentials required for this source.");
                }
            });
            ui.add_space(10.0);
            ui.horizontal(|ui| {
                if is_oauth {
                    let can_browser = !state.account_draft.oauth_client_id.trim().is_empty();
                    ui.add_enabled_ui(can_browser, |ui| {
                        if primary_button(ui, catalog.tr("Sign in with Browser"), palette).clicked()
                        {
                            let client_secret = (account.provider == ProviderKind::Google)
                                .then(|| state.account_draft.oauth_client_secret.trim())
                                .filter(|s| !s.is_empty())
                                .map(str::to_owned);
                            let tenant_id = (account.provider == ProviderKind::M365)
                                .then(|| state.account_draft.oauth_tenant_id.trim())
                                .filter(|s| !s.is_empty())
                                .map(str::to_owned);
                            out.host_actions.push(HostAction::StartBrowserOAuth {
                                account_id: account.id.clone(),
                                provider: account.provider,
                                client_id: state.account_draft.oauth_client_id.trim().to_owned(),
                                client_secret,
                                tenant_id,
                            });
                            state.account_draft.clear_secrets();
                            out.close = true;
                        }
                    });
                    let has_manual = !state.account_draft.manual_access_token.trim().is_empty();
                    ui.add_enabled_ui(has_manual, |ui| {
                        if ui.button("Save Manual Token").clicked() {
                            push_manual_credentials(&account.id, &state.account_draft, out);
                            state.account_draft.clear_secrets();
                            out.close = true;
                        }
                    });
                } else if account.provider == ProviderKind::ICloud {
                    let can_save = !state.account_draft.apple_id.trim().is_empty()
                        && !state.account_draft.app_password.trim().is_empty();
                    ui.add_enabled_ui(can_save, |ui| {
                        if primary_button(ui, "Save Credentials", palette).clicked() {
                            push_manual_credentials(&account.id, &state.account_draft, out);
                            state.account_draft.clear_secrets();
                            out.close = true;
                        }
                    });
                }
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    if ui.button("Cancel").clicked() {
                        state.account_draft.clear_secrets();
                        out.close = true;
                    }
                });
            });
        });
}

fn render_confirm_modal(
    ctx: &Context,
    state: &mut UiState,
    action: &ConfirmAction,
    palette: &ThemePalette,
    out: &mut ModalOutput,
) {
    let (title, summary, cta_label, is_danger, needs_mass_guard) = match action {
        ConfirmAction::EmptyTrash { count } => (
            "Empty 90-Day Trash?",
            format!("Permanently delete all {count} trashed contact(s)? This cannot be undone."),
            "Empty Trash Permanently".to_owned(),
            true,
            false,
        ),
        ConfirmAction::PurgeContact { name, .. } => (
            "Delete Contact Permanently?",
            format!("Permanently remove \"{name}\" from Trash? This cannot be undone."),
            "Delete Permanently".to_owned(),
            true,
            false,
        ),
        ConfirmAction::RemoveAccount { name, .. } => (
            "Remove Sync Source?",
            format!(
                "Disconnect \"{name}\"? Your local contacts in ContactsCraft will remain intact, \
                 but future syncs with this source will stop."
            ),
            "Remove Source".to_owned(),
            true,
            false,
        ),
        ConfirmAction::DeleteGroup { name, .. } => (
            "Delete Group?",
            format!("Delete group \"{name}\"? Contacts in this group will not be deleted."),
            "Delete Group".to_owned(),
            true,
            false,
        ),
        ConfirmAction::DeleteSmartFilter { name, .. } => (
            "Delete Smart Filter?",
            format!("Remove saved Smart Filter \"{name}\"?"),
            "Delete Filter".to_owned(),
            true,
            false,
        ),
        ConfirmAction::RestoreBackup {
            filename,
            push_to_cloud,
            ..
        } => (
            if *push_to_cloud {
                "Restore Backup & Push to Cloud?"
            } else {
                "Restore Backup Locally?"
            },
            if *push_to_cloud {
                format!(
                    "Restore snapshot \"{filename}\" and mark restored contacts to push outward \
                     on the next cloud sync?"
                )
            } else {
                format!("Restore snapshot \"{filename}\" into your local hub only?")
            },
            if *push_to_cloud {
                "Restore & Push to Cloud".to_owned()
            } else {
                "Restore Locally".to_owned()
            },
            *push_to_cloud,
            false,
        ),
        ConfirmAction::BulkDelete { ids } => {
            let over_guard = ids.len() > MASS_DELETE_THRESHOLD;
            (
                if over_guard {
                    "Mass-Deletion Guard Triggered"
                } else {
                    "Move Selected Contacts to Trash?"
                },
                if over_guard {
                    format!(
                        "You selected {} contacts, which exceeds the safety threshold of {}. \
                         A pre-delete .vcf backup will be created and contacts remain recoverable \
                         in 90-Day Trash.",
                        ids.len(),
                        MASS_DELETE_THRESHOLD
                    )
                } else {
                    format!(
                        "Move {} selected contact(s) to 90-Day Trash? A pre-delete .vcf backup \
                         will be created automatically.",
                        ids.len()
                    )
                },
                format!("Move {} to Trash", ids.len()),
                true,
                over_guard,
            )
        }
        ConfirmAction::MergeSelected { ids } => (
            "Merge Selected Contacts?",
            format!(
                "Merge {} selected contacts into one record? A pre-merge .vcf snapshot will be \
                 created automatically.",
                ids.len()
            ),
            format!("Merge {} Contacts", ids.len()),
            false,
            false,
        ),
    };

    Window::new(title)
        .anchor(Align2::CENTER_CENTER, [0.0, 0.0])
        .collapsible(false)
        .default_width(420.0)
        .show(ctx, |ui| {
            ui.label(RichText::new(summary).color(palette.text));
            if needs_mass_guard {
                ui.add_space(8.0);
                ui.checkbox(
                    &mut state.confirm_override_checked,
                    "I understand — override mass-deletion guard (> 25 contacts)",
                );
            }
            ui.add_space(12.0);
            ui.horizontal(|ui| {
                let can_confirm = !needs_mass_guard || state.confirm_override_checked;
                ui.add_enabled_ui(can_confirm, |ui| {
                    let clicked = if is_danger {
                        danger_button(ui, &cta_label, palette).clicked()
                    } else {
                        primary_button(ui, &cta_label, palette).clicked()
                    };
                    if clicked {
                        execute_confirm_action(state, action, out);
                        state.confirm_override_checked = false;
                        out.close = true;
                    }
                });
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    if ui.button("Cancel").clicked() {
                        state.confirm_override_checked = false;
                        out.close = true;
                    }
                });
            });
        });
}

fn execute_confirm_action(state: &mut UiState, action: &ConfirmAction, out: &mut ModalOutput) {
    match action {
        ConfirmAction::EmptyTrash { .. } => {
            out.commands.push(Command::PurgeTrash { contact_id: None });
        }
        ConfirmAction::PurgeContact { id, .. } => {
            out.commands.push(Command::PurgeTrash {
                contact_id: Some(*id),
            });
        }
        ConfirmAction::RemoveAccount { id, .. } => {
            out.commands.push(Command::RemoveAccount { id: id.clone() });
        }
        ConfirmAction::DeleteGroup { id, .. } => {
            if state.nav == NavSection::Group(*id) {
                state.nav = NavSection::AllContacts;
            }
            out.commands.push(Command::DeleteGroup { id: *id });
        }
        ConfirmAction::DeleteSmartFilter { id, .. } => {
            if state.nav == NavSection::SmartFilter(id.clone()) {
                state.nav = NavSection::AllContacts;
                state.filter_match_ids = None;
            }
            out.commands
                .push(Command::DeleteSmartFilter { id: id.clone() });
        }
        ConfirmAction::RestoreBackup {
            provider,
            filename,
            push_to_cloud,
        } => {
            out.commands.push(Command::RestoreBackup {
                provider: *provider,
                filename: filename.clone(),
                push_to_cloud: *push_to_cloud,
            });
        }
        ConfirmAction::BulkDelete { ids } => {
            let force = ids.len() > MASS_DELETE_THRESHOLD;
            out.commands.push(Command::BulkDeleteContacts {
                contact_ids: ids.clone(),
                force,
            });
            state.selected_ids.clear();
        }
        ConfirmAction::MergeSelected { ids } => {
            out.commands.push(Command::MergeContacts {
                contact_ids: ids.clone(),
                primary_id: None,
                overrides: None,
            });
            state.selected_ids.clear();
        }
    }
}

fn render_help_modal(
    ctx: &Context,
    state: &mut UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut ModalOutput,
) {
    Window::new(catalog.tr("Help & Documentation"))
        .anchor(Align2::CENTER_CENTER, [0.0, 0.0])
        .collapsible(false)
        .default_width(680.0)
        .default_height(520.0)
        .show(ctx, |ui| {
            ui.label(
                RichText::new("Sync modes, local hub architecture, cloud setup checklists, safety & shortcuts")
                    .small()
                    .color(palette.text_muted),
            );
            ui.add_space(6.0);

            ui.horizontal_wrapped(|ui| {
                let tabs = [
                    (HelpTab::HowSyncWorks, catalog.tr("How Sync Works")),
                    (HelpTab::ConnectingAccounts, catalog.tr("Connecting Accounts")),
                    (
                        HelpTab::SafetyAndShortcuts,
                        catalog.tr("Backups, Safety & Shortcuts"),
                    ),
                    (HelpTab::About, catalog.tr("About")),
                ];
                for (tab, label) in tabs {
                    let selected = state.help_tab == tab;
                    let fill = if selected {
                        palette.accent_soft
                    } else {
                        palette.panel
                    };
                    let fg = if selected {
                        palette.accent_text
                    } else {
                        palette.text_muted
                    };
                    let stroke = if selected {
                        egui::Stroke::new(1.0, palette.accent)
                    } else {
                        egui::Stroke::new(1.0, palette.border)
                    };
                    if ui
                        .add(
                            egui::Button::new(RichText::new(label).font(semibold_font(12.0)).color(fg))
                                .fill(fill)
                                .stroke(stroke)
                                .corner_radius(egui::CornerRadius::same(7)),
                        )
                        .clicked()
                    {
                        state.help_tab = tab;
                    }
                }
            });
            ui.separator();

            ScrollArea::vertical()
                .max_height(390.0)
                .show(ui, |ui| match state.help_tab {
                    HelpTab::HowSyncWorks => render_help_sync_tab(ui, palette),
                    HelpTab::ConnectingAccounts => render_help_cloud_tab(ui, catalog, palette, out),
                    HelpTab::SafetyAndShortcuts => render_help_safety_tab(ui, palette),
                    HelpTab::About => render_help_about_tab(ui, ctx, state, catalog, palette),
                });

            ui.separator();
            ui.horizontal(|ui| {
                ui.label(
                    RichText::new(format!("ContactsCraft v{}", env!("CARGO_PKG_VERSION")))
                        .small()
                        .color(palette.text_muted),
                );
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    if ui.button("Close").clicked() {
                        out.close = true;
                    }
                });
            });
        });
}

fn help_section_card(ui: &mut Ui, title: &str, body: &str, palette: &ThemePalette) {
    subtle_card_frame(palette).show(ui, |ui| {
        ui.set_min_width(ui.available_width());
        ui.label(
            RichText::new(title)
                .font(semibold_font(12.5))
                .color(palette.text),
        );
        ui.add_space(2.0);
        ui.label(RichText::new(body).small().color(palette.text_muted));
    });
    ui.add_space(6.0);
}

fn render_help_sync_tab(ui: &mut Ui, palette: &ThemePalette) {
    help_section_card(
        ui,
        "Local-First SQLite Hub Architecture",
        "Your contacts live locally in a WAL-mode SQLite database on this device. Cloud accounts \
         connect through this hub using 3-way baseline content hashes so offline edits stay safe \
         and no provider can silently overwrite unrelated local fields.",
        palette,
    );

    ui.columns(3, |cols| {
        subtle_card_frame(palette).show(&mut cols[0], |ui| {
            ui.set_min_width(ui.available_width());
            ui.label(
                RichText::new("Two-Way Sync")
                    .font(semibold_font(12.0))
                    .color(palette.text),
            );
            ui.label(
                RichText::new(
                    "Mirrors edits between this hub and the provider with conflict checks.",
                )
                .small()
                .color(palette.text_muted),
            );
        });
        subtle_card_frame(palette).show(&mut cols[1], |ui| {
            ui.set_min_width(ui.available_width());
            ui.label(
                RichText::new("Download Only")
                    .font(semibold_font(12.0))
                    .color(palette.text),
            );
            ui.label(
                RichText::new(
                    "Imports from the provider without changing or deleting remote cards.",
                )
                .small()
                .color(palette.text_muted),
            );
        });
        subtle_card_frame(palette).show(&mut cols[2], |ui| {
            ui.set_min_width(ui.available_width());
            ui.label(
                RichText::new("Upload Only")
                    .font(semibold_font(12.0))
                    .color(palette.text),
            );
            ui.label(
                RichText::new("Pushes clean hub edits outward without pulling changes back.")
                    .small()
                    .color(palette.text_muted),
            );
        });
    });
    ui.add_space(6.0);

    help_section_card(
        ui,
        "Smart Duplicate & Loop Protection",
        "ContactsCraft tracks each remote record's ETag and normalized content hash after every \
         sync. Unchanged records are never overwritten, and photo hashes prevent re-upload loops.",
        palette,
    );

    card_frame(palette).show(ui, |ui| {
        ui.set_min_width(ui.available_width());
        ui.horizontal(|ui| {
            ui.label(
                RichText::new("Direct Cloud Connectors vs. Local macOS Contacts")
                    .font(semibold_font(12.5))
                    .color(palette.text),
            );
            pill_badge(
                ui,
                "macOS",
                palette.accent_text,
                palette.accent_soft,
                palette.border,
            );
        });
        ui.add_space(6.0);
        egui::Grid::new("cc_help_compare_grid")
            .num_columns(3)
            .spacing([14.0, 6.0])
            .striped(true)
            .show(ui, |ui| {
                ui.label(
                    RichText::new("Capability")
                        .font(semibold_font(11.0))
                        .color(palette.text_muted),
                );
                ui.label(
                    RichText::new("Direct Cloud (Recommended)")
                        .font(semibold_font(11.0))
                        .color(palette.text_muted),
                );
                ui.label(
                    RichText::new("Local macOS Contacts")
                        .font(semibold_font(11.0))
                        .color(palette.text_muted),
                );
                ui.end_row();
                let rows = [
                    (
                        "Best Used For",
                        "Full two-way sync across Google, M365, and iCloud CardDAV.",
                        "Zero-setup iCloud / On My Mac cards or IT-restricted accounts.",
                    ),
                    (
                        "Google & Exchange",
                        "Full two-way sync, ETags, and delta tokens.",
                        "Read-only fallback; skipped when direct cloud sync is enabled.",
                    ),
                    (
                        "Groups & Labels",
                        "Native Google Labels, M365 Categories, iCloud groups.",
                        "Native iCloud & On My Mac groups only.",
                    ),
                    (
                        "Photos & Limits",
                        "High-res sync (iCloud <= 135 KB, M365 <= 512×512 JPEG).",
                        "Native Contacts.framework thumbnail & image limits.",
                    ),
                ];
                for (cap, cloud, mac) in rows {
                    ui.label(RichText::new(cap).font(semibold_font(11.5)));
                    ui.label(RichText::new(cloud).small().color(palette.text_muted));
                    ui.label(RichText::new(mac).small().color(palette.text_muted));
                    ui.end_row();
                }
            });
    });
}

fn render_help_cloud_tab(
    ui: &mut Ui,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut ModalOutput,
) {
    help_section_card(
        ui,
        "1. Apple iCloud CardDAV",
        "Sign in at account.apple.com with Two-Factor Authentication enabled, create an \
         App-Specific Password under Sign-In and Security, then enter your Apple ID and that \
         16-character password in Sync Sources → Add Source.",
        palette,
    );
    help_section_card(
        ui,
        "2. Google Contacts",
        "Select Google Contacts, enter your OAuth Client ID (and optional Client Secret for \
         desktop clients), then click Add & Sign in with Browser. Up to 5 Google accounts are supported.",
        palette,
    );
    help_section_card(
        ui,
        "3. Microsoft 365 / Outlook.com",
        "Select Microsoft 365, enter your Entra Application (Client) ID and Tenant ID (default: \
         common), then click Add & Sign in with Browser.",
        palette,
    );
    help_section_card(
        ui,
        "4. Local macOS Contacts",
        "Select Local macOS Contacts and allow Contacts access in System Settings → Privacy & \
         Security → Contacts. Mirrored Google, Exchange, and iCloud containers are automatically \
         skipped whenever direct cloud connectors are enabled.",
        palette,
    );
    if primary_button(ui, catalog.tr("Open Sync Sources"), palette).clicked() {
        out.navigate = Some(NavSection::SyncSources);
        out.close = true;
    }
}

fn render_help_safety_tab(ui: &mut Ui, palette: &ThemePalette) {
    ui.columns(2, |cols| {
        subtle_card_frame(palette).show(&mut cols[0], |ui| {
            ui.set_min_width(ui.available_width());
            ui.label(RichText::new("90-Day Trash Retention").font(semibold_font(12.0)).color(palette.text));
            ui.label(
                RichText::new("Deleted contacts remain recoverable for 90 days before purge.")
                    .small()
                    .color(palette.text_muted),
            );
        });
        subtle_card_frame(palette).show(&mut cols[1], |ui| {
            ui.set_min_width(ui.available_width());
            ui.label(RichText::new("Mass-Deletion Guard (> 25)").font(semibold_font(12.0)).color(palette.text));
            ui.label(
                RichText::new("Bulk deletes and sync deletions exceeding 25 contacts are blocked unless forced.")
                    .small()
                    .color(palette.text_muted),
            );
        });
    });
    ui.add_space(6.0);
    ui.columns(2, |cols| {
        subtle_card_frame(palette).show(&mut cols[0], |ui| {
            ui.set_min_width(ui.available_width());
            ui.label(
                RichText::new("Pre-Action .vcf Snapshots")
                    .font(semibold_font(12.0))
                    .color(palette.text),
            );
            ui.label(
                RichText::new(
                    "Automatic snapshots are created before sync, merge, bulk delete, and import.",
                )
                .small()
                .color(palette.text_muted),
            );
        });
        subtle_card_frame(palette).show(&mut cols[1], |ui| {
            ui.set_min_width(ui.available_width());
            ui.label(
                RichText::new("Profile Isolation")
                    .font(semibold_font(12.0))
                    .color(palette.text),
            );
            ui.label(
                RichText::new(
                    "Tag contacts as Shared, Work, or Personal to isolate accounts cleanly.",
                )
                .small()
                .color(palette.text_muted),
            );
        });
    });
    ui.add_space(10.0);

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
        ("?", "Toggle Help & Documentation"),
        ("Esc", "Cancel inline edit, close modal, or close Inspector"),
    ];
    card_frame(palette).show(ui, |ui| {
        ui.set_min_width(ui.available_width());
        ui.label(
            RichText::new("Keyboard Shortcuts")
                .font(semibold_font(13.0))
                .color(palette.text),
        );
        ui.add_space(6.0);
        egui::Grid::new("cc_shortcuts_grid")
            .num_columns(2)
            .spacing([20.0, 6.0])
            .show(ui, |ui| {
                for &(key, desc) in SHORTCUTS {
                    pill_badge(
                        ui,
                        key,
                        palette.accent_text,
                        palette.accent_soft,
                        palette.border,
                    );
                    ui.label(RichText::new(desc).small().color(palette.text));
                    ui.end_row();
                }
            });
    });
}

fn render_help_about_tab(
    ui: &mut Ui,
    ctx: &Context,
    state: &mut UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
) {
    ui.columns(2, |cols| {
        subtle_card_frame(palette).show(&mut cols[0], |ui| {
            ui.set_min_width(ui.available_width());
            ui.label(
                RichText::new("VERSION")
                    .font(semibold_font(10.0))
                    .color(palette.text_muted),
            );
            ui.label(
                RichText::new(format!("v{}", env!("CARGO_PKG_VERSION"))).font(semibold_font(14.0)),
            );
        });
        subtle_card_frame(palette).show(&mut cols[1], |ui| {
            ui.set_min_width(ui.available_width());
            ui.label(
                RichText::new("PLATFORM")
                    .font(semibold_font(10.0))
                    .color(palette.text_muted),
            );
            ui.label(RichText::new(std::env::consts::OS).font(semibold_font(14.0)));
        });
    });
    ui.add_space(6.0);
    ui.columns(2, |cols| {
        subtle_card_frame(palette).show(&mut cols[0], |ui| {
            ui.set_min_width(ui.available_width());
            ui.label(
                RichText::new("LICENSE")
                    .font(semibold_font(10.0))
                    .color(palette.text_muted),
            );
            ui.label(RichText::new("MIT OR Apache-2.0").font(semibold_font(14.0)));
        });
        subtle_card_frame(palette).show(&mut cols[1], |ui| {
            ui.set_min_width(ui.available_width());
            ui.label(
                RichText::new("PRIVACY")
                    .font(semibold_font(10.0))
                    .color(palette.text_muted),
            );
            ui.label(RichText::new("Local-only · No telemetry").font(semibold_font(14.0)));
        });
    });
    ui.add_space(8.0);
    help_section_card(
        ui,
        "Diagnostics Summary",
        &format!(
            "Storage: Local SQLite Hub · Connected Sources: {} · Contacts in Hub: {} · Backups: {}",
            state.accounts.len(),
            state.contacts.len(),
            state.backups.len()
        ),
        palette,
    );
    let label = if state.diagnostics_copied {
        "Copied Diagnostics!"
    } else {
        catalog.tr("Copy Diagnostics")
    };
    if ui.button(label).clicked() {
        let diag = format!(
            "ContactsCraft v{}\nPlatform: {}\nStorage Mode: Local SQLite Hub\nConnected Sources: {}\nContacts in Hub: {}",
            env!("CARGO_PKG_VERSION"),
            std::env::consts::OS,
            state.accounts.len(),
            state.contacts.len()
        );
        ctx.copy_text(diag);
        state.diagnostics_copied = true;
    }
}
