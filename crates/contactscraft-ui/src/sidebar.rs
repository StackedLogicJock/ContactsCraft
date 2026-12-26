//! Left navigation sidebar panel.

use std::collections::{BTreeMap, BTreeSet};

use contactscraft_core::CanonicalContact;
use egui::{Panel, RichText, ScrollArea, Ui};
use uuid::Uuid;

use crate::i18n::Catalog;
use crate::state::{ActiveModal, NavSection, UiState};
use crate::theme::ThemePalette;

/// Actions triggered by sidebar navigation clicks.
pub enum SidebarAction {
    Navigate(NavSection),
    OpenModal(ActiveModal),
    DeleteGroup(Uuid),
    DeleteSmartFilter(String),
}

/// Count unique source keys on a contact (`links` union `source_accounts`).
#[must_use]
pub fn contact_source_keys(contact: &CanonicalContact) -> BTreeSet<String> {
    let mut keys: BTreeSet<String> = contact.links.keys().cloned().collect();
    for key in contact.source_accounts.keys() {
        keys.insert(key.clone());
    }
    keys
}

/// Compute per-source contact counts and single-source count across all contacts.
fn source_counts(state: &UiState) -> (BTreeMap<String, usize>, usize) {
    let mut counts: BTreeMap<String, usize> = BTreeMap::new();
    for acc in &state.accounts {
        counts.entry(acc.id.clone()).or_insert(0);
    }
    let mut single_source = 0usize;
    for c in &state.contacts {
        let keys = contact_source_keys(c);
        if keys.len() <= 1 {
            single_source += 1;
        }
        for key in keys {
            *counts.entry(key).or_insert(0) += 1;
        }
    }
    (counts, single_source)
}

/// Render the left sidebar and return any requested navigation/modal action.
pub fn render_sidebar(
    ui: &mut Ui,
    state: &UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
) -> Option<SidebarAction> {
    let mut action = None;
    let pinned_count = state.contacts.iter().filter(|c| c.pinned).count();
    let missing_phone = state
        .contacts
        .iter()
        .filter(|c| c.phones.is_empty())
        .count();
    let missing_email = state
        .contacts
        .iter()
        .filter(|c| c.emails.is_empty())
        .count();
    let no_company = state
        .contacts
        .iter()
        .filter(|c| c.company.as_deref().is_none_or(|s| s.trim().is_empty()))
        .count();
    let (sources, single_source_count) = source_counts(state);

    Panel::left("cc_sidebar")
        .default_size(220.0)
        .min_size(180.0)
        .show(ui, |ui| {
            ui.add_space(6.0);
            ui.heading(RichText::new(catalog.tr("ContactsCraft")).color(palette.text));
            ui.separator();

            ScrollArea::vertical().show(ui, |ui| {
                nav_item(
                    ui,
                    &state.nav,
                    NavSection::Dashboard,
                    catalog.tr("Dashboard"),
                    &mut action,
                );
                nav_item(
                    ui,
                    &state.nav,
                    NavSection::AllContacts,
                    &format!("{} ({})", catalog.tr("All Contacts"), state.contacts.len()),
                    &mut action,
                );
                nav_item(
                    ui,
                    &state.nav,
                    NavSection::Pinned,
                    &format!("{} ({pinned_count})", catalog.tr("Pinned")),
                    &mut action,
                );
                nav_item(
                    ui,
                    &state.nav,
                    NavSection::Duplicates,
                    &format!("{} ({})", catalog.tr("Duplicates"), state.duplicates.len()),
                    &mut action,
                );

                ui.add_space(8.0);
                ui.label(
                    RichText::new(catalog.tr("Hygiene"))
                        .small()
                        .color(palette.text_muted),
                );
                nav_item(
                    ui,
                    &state.nav,
                    NavSection::MissingPhone,
                    &format!("{} ({missing_phone})", catalog.tr("Missing Phone")),
                    &mut action,
                );
                nav_item(
                    ui,
                    &state.nav,
                    NavSection::MissingEmail,
                    &format!("{} ({missing_email})", catalog.tr("Missing Email")),
                    &mut action,
                );
                nav_item(
                    ui,
                    &state.nav,
                    NavSection::NoCompany,
                    &format!("{} ({no_company})", catalog.tr("No Company")),
                    &mut action,
                );

                if !sources.is_empty() || single_source_count > 0 {
                    ui.add_space(8.0);
                    ui.label(
                        RichText::new(catalog.tr("Sources"))
                            .small()
                            .color(palette.text_muted),
                    );
                    for (src, count) in &sources {
                        nav_item(
                            ui,
                            &state.nav,
                            NavSection::Source(src.clone()),
                            &format!("{src} ({count})"),
                            &mut action,
                        );
                    }
                    nav_item(
                        ui,
                        &state.nav,
                        NavSection::SingleSource,
                        &format!(
                            "{} ({single_source_count})",
                            catalog.tr("Single-Source Only")
                        ),
                        &mut action,
                    );
                }

                render_filters_section(ui, state, catalog, palette, &mut action);
                render_groups_section(ui, state, catalog, palette, &mut action);

                ui.add_space(8.0);
                ui.separator();
                nav_item(
                    ui,
                    &state.nav,
                    NavSection::SyncSources,
                    &format!("{} ({})", catalog.tr("Sync Sources"), state.accounts.len()),
                    &mut action,
                );
                nav_item(
                    ui,
                    &state.nav,
                    NavSection::Backups,
                    &format!("{} ({})", catalog.tr("Backups"), state.backups.len()),
                    &mut action,
                );
                nav_item(
                    ui,
                    &state.nav,
                    NavSection::Trash,
                    &format!("{} ({})", catalog.tr("90-Day Trash"), state.trash.len()),
                    &mut action,
                );
                nav_item(
                    ui,
                    &state.nav,
                    NavSection::Activity,
                    catalog.tr("Activity Log"),
                    &mut action,
                );
                ui.separator();
                if ui
                    .button(catalog.tr("Shortcuts (?)"))
                    .on_hover_text("Open keyboard shortcuts and safety guide")
                    .clicked()
                {
                    action = Some(SidebarAction::OpenModal(ActiveModal::Help));
                }
            });
        });

    action
}

fn render_filters_section(
    ui: &mut Ui,
    state: &UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    action: &mut Option<SidebarAction>,
) {
    ui.add_space(8.0);
    ui.horizontal(|ui| {
        ui.label(
            RichText::new(catalog.tr("Smart Filters"))
                .small()
                .color(palette.text_muted),
        );
        if ui
            .small_button("+")
            .on_hover_text(catalog.tr("+ New Filter"))
            .clicked()
        {
            *action = Some(SidebarAction::OpenModal(ActiveModal::SmartFilterEditor));
        }
    });
    for filter in &state.smart_filters {
        ui.horizontal(|ui| {
            nav_item(
                ui,
                &state.nav,
                NavSection::SmartFilter(filter.id.clone()),
                &filter.name,
                action,
            );
            if ui
                .small_button("×")
                .on_hover_text(format!("Delete filter {}", filter.name))
                .clicked()
            {
                *action = Some(SidebarAction::DeleteSmartFilter(filter.id.clone()));
            }
        });
    }
}

fn render_groups_section(
    ui: &mut Ui,
    state: &UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    action: &mut Option<SidebarAction>,
) {
    ui.add_space(8.0);
    ui.horizontal(|ui| {
        ui.label(
            RichText::new(catalog.tr("Groups & Lists"))
                .small()
                .color(palette.text_muted),
        );
        if ui
            .small_button("+")
            .on_hover_text(catalog.tr("+ New Group"))
            .clicked()
        {
            *action = Some(SidebarAction::OpenModal(ActiveModal::CreateGroup));
        }
    });
    for group in &state.groups {
        ui.horizontal(|ui| {
            nav_item(
                ui,
                &state.nav,
                NavSection::Group(group.id),
                &format!("{} ({})", group.name, group.members.len()),
                action,
            );
            if ui
                .small_button("×")
                .on_hover_text(format!("Delete group {}", group.name))
                .clicked()
            {
                *action = Some(SidebarAction::DeleteGroup(group.id));
            }
        });
    }
}

fn nav_item(
    ui: &mut Ui,
    active: &NavSection,
    target: NavSection,
    label: &str,
    action: &mut Option<SidebarAction>,
) {
    let selected = active == &target;
    if ui.selectable_label(selected, label).clicked() {
        *action = Some(SidebarAction::Navigate(target));
    }
}
