//! Modern Dashboard overview with elevated coverage cards, progress bars, hygiene checklist, and connected sources.

use contactscraft_core::{BackupProvider, BackupReason, ProviderKind};
use contactscraft_engine::Command;
use egui::{Color32, CornerRadius, Margin, RichText, ScrollArea, Sense, Ui, Vec2};

use crate::i18n::Catalog;
use crate::icons::paint_provider_icon;
use crate::state::{ActiveModal, ContactDraft, HostAction, MergeTab, NavSection, UiState};
use crate::theme::{
    ThemePalette, card_frame, pill_badge, primary_button, semibold_font, subtle_card_frame,
};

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

fn progress_bar(ui: &mut Ui, pct: usize, fill: Color32, track: Color32) {
    let width = ui.available_width();
    let (rect, _) = ui.allocate_exact_size(Vec2::new(width, 5.0), Sense::hover());
    ui.painter().rect_filled(rect, CornerRadius::same(3), track);
    let fill_w = (width * (pct as f32 / 100.0)).clamp(0.0, width);
    if fill_w > 0.5 {
        let fill_rect = egui::Rect::from_min_size(rect.min, Vec2::new(fill_w, 5.0));
        ui.painter()
            .rect_filled(fill_rect, CornerRadius::same(3), fill);
    }
}

fn kpi_card(
    ui: &mut Ui,
    title: &str,
    value: &str,
    subtitle: &str,
    pct: Option<usize>,
    accent: Color32,
    palette: &ThemePalette,
) -> bool {
    let resp = card_frame(palette)
        .show(ui, |ui| {
            ui.set_min_width(ui.available_width());
            ui.set_min_height(88.0);
            ui.vertical(|ui| {
                ui.label(
                    RichText::new(title.to_ascii_uppercase())
                        .font(semibold_font(10.0))
                        .color(palette.text_muted),
                );
                ui.add_space(4.0);
                ui.label(RichText::new(value).font(semibold_font(24.0)).color(accent));
                ui.add_space(2.0);
                ui.add(
                    egui::Label::new(RichText::new(subtitle).small().color(palette.text_muted))
                        .truncate(),
                );
                if let Some(p) = pct {
                    ui.add_space(6.0);
                    progress_bar(ui, p, accent, palette.control);
                }
            });
        })
        .response;
    let click_resp = resp.interact(Sense::click());
    click_resp.widget_info(|| {
        egui::WidgetInfo::labeled(
            egui::Role::Button,
            true,
            format!("{title}: {value} — {subtitle}"),
        )
    });
    click_resp.clicked()
}

fn render_header_actions(
    ui: &mut Ui,
    state: &UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut DashboardOutput,
) {
    ui.horizontal(|ui| {
        ui.vertical(|ui| {
            ui.label(
                RichText::new(catalog.tr("Dashboard"))
                    .font(semibold_font(20.0))
                    .color(palette.text),
            );
            ui.label(
                RichText::new(
                    "Workspace health, field coverage, cleanup queue, and connected providers",
                )
                .small()
                .color(palette.text_muted),
            );
        });
        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
            if primary_button(ui, catalog.tr("+ New"), palette).clicked() {
                out.open_inspector = Some(ContactDraft::new_empty());
            }
            let sync_hint = if state.accounts.is_empty() {
                "Connect a sync source first"
            } else {
                "Sync connected sources"
            };
            if ui
                .button(catalog.tr("Sync Now"))
                .on_hover_text(sync_hint)
                .clicked()
            {
                if state.accounts.is_empty() {
                    out.open_modal = Some((ActiveModal::AddAccount, None));
                } else {
                    out.host_actions.push(HostAction::TriggerSync {
                        provider: None,
                        force: false,
                    });
                }
            }
            if ui.button(catalog.tr("Create Manual Backup")).clicked() {
                out.commands.push(Command::CreateBackup {
                    provider: BackupProvider::Unified,
                    reason: BackupReason::Manual,
                });
            }
            if ui.button(catalog.tr("Smart Fill")).clicked() {
                out.open_modal = Some((ActiveModal::SmartFill, None));
            }
        });
    });
}

fn render_kpi_row(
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
    let email_pct = coverage_pct(with_email, total);
    let phone_pct = coverage_pct(with_phone, total);
    let company_pct = coverage_pct(with_company, total);

    ui.columns(4, |cols| {
        if kpi_card(
            &mut cols[0],
            catalog.tr("All Contacts"),
            &total.to_string(),
            &format!(
                "{} pinned · {} groups",
                state.contacts.iter().filter(|c| c.pinned).count(),
                state.groups.len()
            ),
            None,
            palette.accent_text,
            palette,
        ) {
            out.navigate = Some(NavSection::AllContacts);
        }
        if kpi_card(
            &mut cols[1],
            catalog.tr("Emails"),
            &format!("{email_pct}%"),
            &format!("{missing_email} missing email"),
            Some(email_pct),
            if missing_email == 0 {
                palette.good
            } else {
                palette.accent
            },
            palette,
        ) {
            out.navigate = Some(NavSection::MissingEmail);
        }
        if kpi_card(
            &mut cols[2],
            catalog.tr("Phones"),
            &format!("{phone_pct}%"),
            &format!("{missing_phone} missing phone"),
            Some(phone_pct),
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
            &mut cols[3],
            "Company",
            &format!("{company_pct}%"),
            &format!("{missing_company} missing company"),
            Some(company_pct),
            if missing_company == 0 {
                palette.good
            } else {
                palette.text
            },
            palette,
        ) {
            out.navigate = Some(NavSection::NoCompany);
        }
    });
}

fn hygiene_row(
    ui: &mut Ui,
    label: &str,
    desc: &str,
    count: usize,
    alert_color: Color32,
    alert_bg: Color32,
    palette: &ThemePalette,
) -> bool {
    let mut clicked = false;
    subtle_card_frame(palette).show(ui, |ui| {
        let resp = ui
            .horizontal(|ui| {
                ui.vertical(|ui| {
                    ui.label(
                        RichText::new(label)
                            .font(semibold_font(12.5))
                            .color(palette.text),
                    );
                    ui.label(RichText::new(desc).small().color(palette.text_muted));
                });
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    if count > 0 {
                        pill_badge(
                            ui,
                            &count.to_string(),
                            alert_color,
                            alert_bg,
                            palette.border,
                        );
                    } else {
                        pill_badge(ui, "0", palette.good, palette.good_soft, palette.border);
                    }
                });
            })
            .response;
        let click_resp = resp.interact(Sense::click());
        click_resp.widget_info(|| {
            egui::WidgetInfo::labeled(egui::Role::Button, true, format!("{label} ({count})"))
        });
        if click_resp.clicked() {
            clicked = true;
        }
    });
    clicked
}

fn render_hygiene_card(
    ui: &mut Ui,
    state: &UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut DashboardOutput,
) {
    let missing_email = state
        .contacts
        .iter()
        .filter(|c| c.emails.is_empty())
        .count();
    let missing_phone = state
        .contacts
        .iter()
        .filter(|c| c.phones.is_empty())
        .count();
    let no_company = state
        .contacts
        .iter()
        .filter(|c| c.company.as_deref().is_none_or(|s| s.trim().is_empty()))
        .count();

    card_frame(palette).show(ui, |ui| {
        ui.set_min_width(ui.available_width());
        ui.horizontal(|ui| {
            ui.label(
                RichText::new("Cleanup & Hygiene Queue")
                    .font(semibold_font(14.0))
                    .color(palette.text),
            );
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                if ui.small_button(catalog.tr("Merge & Fix")).clicked() {
                    out.open_modal = Some((ActiveModal::MergeAndFix, Some(MergeTab::Duplicates)));
                }
            });
        });
        ui.add_space(8.0);
        if hygiene_row(
            ui,
            "Potential Duplicates",
            "Clusters ready for merge review",
            state.duplicates.len(),
            palette.bad,
            palette.bad_soft,
            palette,
        ) {
            out.open_modal = Some((ActiveModal::MergeAndFix, Some(MergeTab::Duplicates)));
        }
        ui.add_space(6.0);
        if hygiene_row(
            ui,
            catalog.tr("Hygiene Fixes"),
            "Duplicate fields, unformatted phones, or empty stubs",
            state.hygiene.len(),
            palette.accent_text,
            palette.accent_soft,
            palette,
        ) {
            out.open_modal = Some((ActiveModal::MergeAndFix, Some(MergeTab::Hygiene)));
        }
        ui.add_space(6.0);
        if hygiene_row(
            ui,
            catalog.tr("Missing Email"),
            "Contacts with no email address saved",
            missing_email,
            palette.warn,
            palette.warn_soft,
            palette,
        ) {
            out.navigate = Some(NavSection::MissingEmail);
        }
        ui.add_space(6.0);
        if hygiene_row(
            ui,
            catalog.tr("Missing Phone"),
            "Contacts with no phone number saved",
            missing_phone,
            palette.warn,
            palette.warn_soft,
            palette,
        ) {
            out.navigate = Some(NavSection::MissingPhone);
        }
        ui.add_space(6.0);
        if hygiene_row(
            ui,
            catalog.tr("No Company"),
            "Contacts without organization info",
            no_company,
            palette.text_muted,
            palette.control,
            palette,
        ) {
            out.navigate = Some(NavSection::NoCompany);
        }
    });
}

fn render_sources_and_activity(
    ui: &mut Ui,
    state: &UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut DashboardOutput,
) {
    card_frame(palette).show(ui, |ui| {
        ui.set_min_width(ui.available_width());
        ui.horizontal(|ui| {
            ui.label(
                RichText::new(catalog.tr("Connected Sources"))
                    .font(semibold_font(14.0))
                    .color(palette.text),
            );
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                if ui.small_button(catalog.tr("Add Sync Source")).clicked() {
                    out.open_modal = Some((ActiveModal::AddAccount, None));
                }
                if ui.small_button(catalog.tr("View All")).clicked() {
                    out.navigate = Some(NavSection::SyncSources);
                }
            });
        });
        ui.add_space(8.0);
        if state.accounts.is_empty() {
            ui.label(
                RichText::new("No sync accounts configured yet.")
                    .small()
                    .color(palette.text_muted),
            );
        } else {
            for acc in &state.accounts {
                let connected = acc.provider == ProviderKind::MacOs
                    || state.configured_credential_ids.contains(&acc.id);
                subtle_card_frame(palette).show(ui, |ui| {
                    ui.set_min_width(ui.available_width());
                    ui.horizontal(|ui| {
                        paint_provider_icon(ui, acc.provider, 18.0, palette);
                        ui.add(
                            egui::Label::new(RichText::new(&acc.name).font(semibold_font(12.5)))
                                .truncate(),
                        );
                        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                            if connected {
                                pill_badge(
                                    ui,
                                    catalog.tr("Connected"),
                                    palette.good,
                                    palette.good_soft,
                                    palette.border,
                                );
                            } else {
                                pill_badge(
                                    ui,
                                    catalog.tr("Not connected"),
                                    palette.warn,
                                    palette.warn_soft,
                                    palette.border,
                                );
                            }
                        });
                    });
                });
                ui.add_space(4.0);
            }
        }
    });

    ui.add_space(12.0);
    card_frame(palette).show(ui, |ui| {
        ui.set_min_width(ui.available_width());
        ui.horizontal(|ui| {
            ui.label(
                RichText::new(catalog.tr("Recent Activity"))
                    .font(semibold_font(14.0))
                    .color(palette.text),
            );
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                if ui.small_button(catalog.tr("View All")).clicked() {
                    out.navigate = Some(NavSection::Activity);
                }
            });
        });
        ui.add_space(8.0);
        if state.activity.is_empty() {
            ui.label(
                RichText::new("No recent activity recorded.")
                    .small()
                    .color(palette.text_muted),
            );
        } else {
            for evt in state.activity.iter().take(6) {
                ui.horizontal(|ui| {
                    ui.label(
                        RichText::new(evt.timestamp.format("%m-%d %H:%M").to_string())
                            .small()
                            .color(palette.text_muted),
                    );
                    pill_badge(
                        ui,
                        &evt.category,
                        palette.accent_text,
                        palette.accent_soft,
                        palette.border,
                    );
                    ui.add(egui::Label::new(RichText::new(&evt.detail).small()).truncate());
                });
            }
        }
    });
}

/// Render the Dashboard overview screen.
pub fn render_dashboard(
    ui: &mut Ui,
    state: &UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
) -> DashboardOutput {
    let mut out = DashboardOutput::default();
    egui::Frame::NONE
        .fill(palette.panel)
        .inner_margin(Margin::same(20))
        .show(ui, |ui| {
            render_header_actions(ui, state, catalog, palette, &mut out);
            ui.add_space(14.0);

            ScrollArea::vertical()
                .auto_shrink([false, false])
                .show(ui, |ui| {
                    render_kpi_row(ui, state, catalog, palette, &mut out);
                    ui.add_space(14.0);
                    ui.columns(2, |cols| {
                        render_hygiene_card(&mut cols[0], state, catalog, palette, &mut out);
                        render_sources_and_activity(
                            &mut cols[1],
                            state,
                            catalog,
                            palette,
                            &mut out,
                        );
                    });
                });
        });
    out
}
