//! Dashboard overview view with coverage KPIs, source summary, recent activity, and quick actions.

use contactscraft_core::{BackupProvider, BackupReason, ProviderKind, SyncDirection};
use contactscraft_engine::Command;
use egui::{Color32, RichText, ScrollArea, Sense, Ui, Vec2};

use crate::i18n::Catalog;
use crate::state::{ActiveModal, ContactDraft, HostAction, MergeTab, NavSection, UiState};
use crate::theme::ThemePalette;

/// Actions emitted by the Dashboard view.
#[derive(Default)]
pub struct DashboardOutput {
    pub navigate: Option<NavSection>,
    pub open_modal: Option<(ActiveModal, Option<MergeTab>)>,
    pub open_inspector: Option<ContactDraft>,
    pub host_actions: Vec<HostAction>,
    pub commands: Vec<Command>,
}

fn coverage_pct(with_field: usize, total: usize) -> usize {
    if total == 0 {
        return 0;
    }
    (with_field.saturating_mul(100) + total / 2) / total
}

fn kpi_card(
    ui: &mut Ui,
    title: &str,
    value: &str,
    subtitle: &str,
    accent: Color32,
    palette: &ThemePalette,
) -> bool {
    let mut clicked = false;
    let resp = egui::Frame::group(ui.style())
        .fill(palette.raised)
        .show(ui, |ui| {
            ui.set_min_size(Vec2::new(158.0, 74.0));
            ui.vertical(|ui| {
                ui.label(RichText::new(title).small().color(palette.text_muted));
                ui.label(RichText::new(value).heading().strong().color(accent));
                ui.label(RichText::new(subtitle).small().color(palette.text_muted));
            });
        })
        .response;
    if resp.interact(Sense::click()).clicked() {
        clicked = true;
    }
    clicked
}

fn render_quick_actions(ui: &mut Ui, catalog: &Catalog, out: &mut DashboardOutput) {
    ui.horizontal_wrapped(|ui| {
        if ui.button(catalog.tr("+ New")).clicked() {
            out.open_inspector = Some(ContactDraft::new_empty());
        }
        if ui.button(catalog.tr("Smart Fill")).clicked() {
            out.open_modal = Some((ActiveModal::SmartFill, None));
        }
        if ui.button(catalog.tr("Merge & Fix")).clicked() {
            out.open_modal = Some((ActiveModal::MergeAndFix, Some(MergeTab::Duplicates)));
        }
        if ui.button(catalog.tr("Sync Now")).clicked() {
            out.host_actions.push(HostAction::TriggerSync {
                provider: None,
                force: false,
            });
        }
        if ui.button(catalog.tr("Create Manual Backup")).clicked() {
            out.commands.push(Command::CreateBackup {
                provider: BackupProvider::Unified,
                reason: BackupReason::Manual,
            });
        }
    });
}

fn render_kpi_grid(
    ui: &mut Ui,
    state: &UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut DashboardOutput,
) {
    let total = state.contacts.len();
    let with_email = state
        .contacts
        .iter()
        .filter(|c| !c.emails.is_empty())
        .count();
    let with_phone = state
        .contacts
        .iter()
        .filter(|c| !c.phones.is_empty())
        .count();
    let with_company = state
        .contacts
        .iter()
        .filter(|c| c.company.as_deref().is_some_and(|s| !s.trim().is_empty()))
        .count();

    let missing_email = total.saturating_sub(with_email);
    let missing_phone = total.saturating_sub(with_phone);
    let missing_company = total.saturating_sub(with_company);

    ui.label(RichText::new(catalog.tr("Coverage")).strong());
    ui.horizontal_wrapped(|ui| {
        if kpi_card(
            ui,
            catalog.tr("All Contacts"),
            &total.to_string(),
            &format!(
                "{} pinned",
                state.contacts.iter().filter(|c| c.pinned).count()
            ),
            palette.accent_text,
            palette,
        ) {
            out.navigate = Some(NavSection::AllContacts);
        }
        if kpi_card(
            ui,
            catalog.tr("Emails"),
            &format!("{}%", coverage_pct(with_email, total)),
            &format!("{missing_email} missing"),
            if missing_email == 0 {
                palette.good
            } else {
                palette.warn
            },
            palette,
        ) {
            out.navigate = Some(NavSection::MissingEmail);
        }
        if kpi_card(
            ui,
            catalog.tr("Phones"),
            &format!("{}%", coverage_pct(with_phone, total)),
            &format!("{missing_phone} missing"),
            if missing_phone == 0 {
                palette.good
            } else {
                palette.warn
            },
            palette,
        ) {
            out.navigate = Some(NavSection::MissingPhone);
        }
        if kpi_card(
            ui,
            "Company",
            &format!("{}%", coverage_pct(with_company, total)),
            &format!("{missing_company} missing"),
            if missing_company == 0 {
                palette.good
            } else {
                palette.warn
            },
            palette,
        ) {
            out.navigate = Some(NavSection::NoCompany);
        }
        if kpi_card(
            ui,
            catalog.tr("Duplicates"),
            &state.duplicates.len().to_string(),
            "clusters detected",
            if state.duplicates.is_empty() {
                palette.good
            } else {
                palette.warn
            },
            palette,
        ) {
            out.open_modal = Some((ActiveModal::MergeAndFix, Some(MergeTab::Duplicates)));
        }
        if kpi_card(
            ui,
            catalog.tr("Hygiene Fixes"),
            &state.hygiene.len().to_string(),
            "actionable items",
            if state.hygiene.is_empty() {
                palette.good
            } else {
                palette.warn
            },
            palette,
        ) {
            out.open_modal = Some((ActiveModal::MergeAndFix, Some(MergeTab::Hygiene)));
        }
    });
}

fn provider_name(provider: ProviderKind, catalog: &Catalog) -> &str {
    match provider {
        ProviderKind::Google => catalog.tr("Google Contacts"),
        ProviderKind::ICloud => catalog.tr("Apple iCloud CardDAV"),
        ProviderKind::M365 => catalog.tr("Microsoft 365"),
        ProviderKind::MacOs => catalog.tr("Local macOS Contacts"),
        ProviderKind::Local => "Local",
    }
}

fn direction_name(dir: SyncDirection, catalog: &Catalog) -> &str {
    match dir {
        SyncDirection::TwoWay => catalog.tr("Two-Way Sync"),
        SyncDirection::PullOnly => catalog.tr("Download Only"),
        SyncDirection::PushOnly => catalog.tr("Upload Only"),
    }
}

fn render_sources_overview(
    ui: &mut Ui,
    state: &UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut DashboardOutput,
) {
    ui.horizontal(|ui| {
        ui.label(RichText::new(catalog.tr("Connected Sources")).strong());
        if ui.small_button(catalog.tr("Add Sync Source")).clicked() {
            out.open_modal = Some((ActiveModal::AddAccount, None));
        }
        if ui.small_button(catalog.tr("View All")).clicked() {
            out.navigate = Some(NavSection::SyncSources);
        }
    });
    if state.accounts.is_empty() {
        ui.label(
            RichText::new("No sync accounts configured yet. Add Google, iCloud, Microsoft 365, or Local macOS Contacts.")
                .small()
                .color(palette.text_muted),
        );
        return;
    }
    ui.horizontal_wrapped(|ui| {
        for acc in &state.accounts {
            let connected = acc.provider == ProviderKind::MacOs
                || state.configured_credential_ids.contains(&acc.id);
            let status_color = if connected {
                palette.good
            } else {
                palette.warn
            };
            let status_label = if connected {
                catalog.tr("Connected")
            } else {
                catalog.tr("Not connected")
            };
            egui::Frame::group(ui.style())
                .fill(palette.raised)
                .show(ui, |ui| {
                    ui.set_min_width(180.0);
                    ui.label(RichText::new(&acc.name).strong());
                    ui.label(
                        RichText::new(format!(
                            "{} · {}",
                            provider_name(acc.provider, catalog),
                            direction_name(acc.sync_direction, catalog)
                        ))
                        .small()
                        .color(palette.text_muted),
                    );
                    ui.label(RichText::new(status_label).small().color(status_color));
                });
        }
    });
}

fn render_recent_activity(
    ui: &mut Ui,
    state: &UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut DashboardOutput,
) {
    ui.horizontal(|ui| {
        ui.label(RichText::new(catalog.tr("Recent Activity")).strong());
        if ui.small_button(catalog.tr("View All")).clicked() {
            out.navigate = Some(NavSection::Activity);
        }
    });
    if state.activity.is_empty() {
        ui.label(
            RichText::new("No recent activity recorded.")
                .small()
                .color(palette.text_muted),
        );
        return;
    }
    for evt in state.activity.iter().take(8) {
        ui.horizontal(|ui| {
            ui.label(
                RichText::new(evt.timestamp.format("%Y-%m-%d %H:%M").to_string())
                    .small()
                    .color(palette.text_muted),
            );
            ui.label(RichText::new(&evt.action).small().strong());
            ui.label(RichText::new(&evt.detail).small());
        });
    }
}

/// Render the Dashboard overview screen.
pub fn render_dashboard(
    ui: &mut Ui,
    state: &UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
) -> DashboardOutput {
    let mut out = DashboardOutput::default();
    ui.heading(catalog.tr("Dashboard"));
    ui.add_space(4.0);
    render_quick_actions(ui, catalog, &mut out);
    ui.separator();

    ScrollArea::vertical()
        .auto_shrink([false, false])
        .show(ui, |ui| {
            render_kpi_grid(ui, state, catalog, palette, &mut out);
            ui.add_space(12.0);
            render_sources_overview(ui, state, catalog, palette, &mut out);
            ui.add_space(12.0);
            render_recent_activity(ui, state, catalog, palette, &mut out);
        });
    out
}
