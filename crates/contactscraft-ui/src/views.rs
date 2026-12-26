//! Secondary workspace views: Sync Sources, Backups, 90-Day Trash, and Activity Log.

use contactscraft_core::{
    AccountProfile, BackupProvider, BackupReason, ProviderKind, SyncDirection,
};
use contactscraft_engine::Command;
use egui::{ComboBox, Margin, RichText, ScrollArea, Ui};
use uuid::Uuid;

use crate::i18n::Catalog;
use crate::state::{ActiveModal, ConfirmAction, HostAction, UiState};
use crate::theme::{
    ThemePalette, card_frame, danger_button, pill_badge, primary_button, provider_badge_style,
    semibold_font,
};

/// Output emitted by secondary views.
#[derive(Default)]
pub struct ViewOutput {
    pub commands: Vec<Command>,
    pub host_actions: Vec<HostAction>,
    pub open_modal: Option<ActiveModal>,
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

/// Render Sync Sources account management view.
pub fn render_sync_sources(
    ui: &mut Ui,
    state: &UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
) -> ViewOutput {
    let mut out = ViewOutput::default();
    egui::Frame::NONE
        .fill(palette.panel)
        .inner_margin(Margin::same(20))
        .show(ui, |ui| {
            ui.horizontal(|ui| {
                ui.vertical(|ui| {
                    ui.label(
                        RichText::new(catalog.tr("Sync Sources"))
                            .font(semibold_font(20.0))
                            .color(palette.text),
                    );
                    ui.label(
                        RichText::new("Configure Google, Apple iCloud CardDAV, Microsoft 365, and Local macOS Contacts")
                            .small()
                            .color(palette.text_muted),
                    );
                });
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    if primary_button(ui, "+ Add Source", palette).clicked() {
                        out.open_modal = Some(ActiveModal::AddAccount);
                    }
                });
            });
            ui.add_space(14.0);

            if state.accounts.is_empty() {
                card_frame(palette).show(ui, |ui| {
                    ui.label(
                        RichText::new(
                            "No sync accounts connected yet. Add Google Contacts, Apple iCloud CardDAV, Microsoft 365, or Local macOS Contacts.",
                        )
                        .color(palette.text_muted),
                    );
                });
                return;
            }

            ScrollArea::vertical().show(ui, |ui| {
                for acc in &state.accounts {
                    let mut updated = acc.clone();
                    let mut changed = false;
                    let is_connected = acc.provider == ProviderKind::MacOs
                        || state.configured_credential_ids.contains(&acc.id);
                    let (badge_label, badge_fg, badge_bg) =
                        provider_badge_style(acc.provider.as_key(), palette);

                    card_frame(palette).show(ui, |ui| {
                        ui.horizontal(|ui| {
                            pill_badge(ui, badge_label, badge_fg, badge_bg, palette.border);
                            ui.label(RichText::new(&acc.name).font(semibold_font(14.0)));
                            if is_connected {
                                pill_badge(
                                    ui,
                                    catalog.tr("Connected"),
                                    palette.good,
                                    palette.good_soft,
                                    palette.border,
                                );
                            } else if state.oauth_in_progress.as_deref() == Some(acc.id.as_str()) {
                                pill_badge(
                                    ui,
                                    "Signing in...",
                                    palette.warn,
                                    palette.warn_soft,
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

                            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                                if danger_button(ui, "Remove", palette).clicked() {
                                    out.open_modal =
                                        Some(ActiveModal::Confirm(ConfirmAction::RemoveAccount {
                                            id: acc.id.clone(),
                                            name: acc.name.clone(),
                                        }));
                                }
                                if ui.button(catalog.tr("Sync Now")).clicked() {
                                    out.host_actions.push(HostAction::TriggerSync {
                                        provider: Some(acc.id.clone()),
                                        force: false,
                                    });
                                }
                                if acc.provider != ProviderKind::MacOs {
                                    let cred_label = if is_connected {
                                        "Credentials"
                                    } else {
                                        "Sign in"
                                    };
                                    let clicked = if is_connected {
                                        ui.button(cred_label).clicked()
                                    } else {
                                        primary_button(ui, cred_label, palette).clicked()
                                    };
                                    if clicked {
                                        out.open_modal =
                                            Some(ActiveModal::EditCredentials(acc.id.clone()));
                                    }
                                }
                                if ui.checkbox(&mut updated.enabled, "Enabled").changed() {
                                    changed = true;
                                }
                            });
                        });
                        ui.add_space(6.0);
                        ui.horizontal(|ui| {
                            ComboBox::from_id_salt(format!("dir_{}", acc.id))
                                .selected_text(sync_direction_label(updated.sync_direction, catalog))
                                .show_ui(ui, |ui| {
                                    changed |= ui
                                        .selectable_value(
                                            &mut updated.sync_direction,
                                            SyncDirection::TwoWay,
                                            catalog.tr("Two-Way Sync"),
                                        )
                                        .changed();
                                    changed |= ui
                                        .selectable_value(
                                            &mut updated.sync_direction,
                                            SyncDirection::PullOnly,
                                            catalog.tr("Download Only"),
                                        )
                                        .changed();
                                    changed |= ui
                                        .selectable_value(
                                            &mut updated.sync_direction,
                                            SyncDirection::PushOnly,
                                            catalog.tr("Upload Only"),
                                        )
                                        .changed();
                                });
                            ComboBox::from_id_salt(format!("prof_{}", acc.id))
                                .selected_text(format!(
                                    "Profile: {}",
                                    account_profile_label(updated.account_profile)
                                ))
                                .show_ui(ui, |ui| {
                                    changed |= ui
                                        .selectable_value(
                                            &mut updated.account_profile,
                                            AccountProfile::All,
                                            "All",
                                        )
                                        .changed();
                                    changed |= ui
                                        .selectable_value(
                                            &mut updated.account_profile,
                                            AccountProfile::Work,
                                            "Work",
                                        )
                                        .changed();
                                    changed |= ui
                                        .selectable_value(
                                            &mut updated.account_profile,
                                            AccountProfile::Personal,
                                            "Personal",
                                        )
                                        .changed();
                                });
                        });
                        if let Some(err) = &acc.last_error {
                            ui.add_space(4.0);
                            ui.label(RichText::new(err).small().color(palette.bad));
                        }
                    });
                    ui.add_space(8.0);
                    if changed {
                        out.commands
                            .push(Command::UpdateAccount { account: updated });
                    }
                }
            });
        });
    out
}

/// Render `.vcf` Backups archive view.
pub fn render_backups(
    ui: &mut Ui,
    state: &UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
) -> ViewOutput {
    let mut out = ViewOutput::default();
    egui::Frame::NONE
        .fill(palette.panel)
        .inner_margin(Margin::same(20))
        .show(ui, |ui| {
            ui.horizontal(|ui| {
                ui.vertical(|ui| {
                    ui.label(
                        RichText::new(catalog.tr("Backups"))
                            .font(semibold_font(20.0))
                            .color(palette.text),
                    );
                    ui.label(
                        RichText::new(
                            "Automatic pre-sync, pre-merge, pre-import, and manual .vcf snapshots",
                        )
                        .small()
                        .color(palette.text_muted),
                    );
                });
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    if primary_button(ui, catalog.tr("Create Manual Backup"), palette).clicked() {
                        out.commands.push(Command::CreateBackup {
                            provider: BackupProvider::Unified,
                            reason: BackupReason::Manual,
                        });
                    }
                });
            });
            ui.add_space(14.0);

            ScrollArea::vertical().show(ui, |ui| {
                if state.backups.is_empty() {
                    card_frame(palette).show(ui, |ui| {
                        ui.label(
                            RichText::new("No backup snapshots yet.").color(palette.text_muted),
                        );
                    });
                }
                for b in &state.backups {
                    card_frame(palette).show(ui, |ui| {
                        ui.horizontal(|ui| {
                            ui.vertical(|ui| {
                                ui.label(RichText::new(&b.filename).font(semibold_font(13.0)));
                                ui.label(
                                    RichText::new(format!(
                                        "{} contacts · {} KB",
                                        b.contact_count,
                                        (b.size_bytes + 512) / 1024
                                    ))
                                    .small()
                                    .color(palette.text_muted),
                                );
                            });
                            ui.with_layout(
                                egui::Layout::right_to_left(egui::Align::Center),
                                |ui| {
                                    if ui.button(catalog.tr("Push to Cloud")).clicked() {
                                        out.open_modal = Some(ActiveModal::Confirm(
                                            ConfirmAction::RestoreBackup {
                                                provider: b.provider,
                                                filename: b.filename.clone(),
                                                push_to_cloud: true,
                                            },
                                        ));
                                    }
                                    if ui.button(catalog.tr("Local Only")).clicked() {
                                        out.open_modal = Some(ActiveModal::Confirm(
                                            ConfirmAction::RestoreBackup {
                                                provider: b.provider,
                                                filename: b.filename.clone(),
                                                push_to_cloud: false,
                                            },
                                        ));
                                    }
                                },
                            );
                        });
                    });
                    ui.add_space(6.0);
                }
            });
        });
    out
}

/// Render 90-Day Trash recovery view.
pub fn render_trash(
    ui: &mut Ui,
    state: &UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
) -> ViewOutput {
    let mut out = ViewOutput::default();
    egui::Frame::NONE
        .fill(palette.panel)
        .inner_margin(Margin::same(20))
        .show(ui, |ui| {
            ui.horizontal(|ui| {
                ui.vertical(|ui| {
                    ui.label(
                        RichText::new(catalog.tr("90-Day Trash"))
                            .font(semibold_font(20.0))
                            .color(palette.text),
                    );
                    ui.label(
                        RichText::new("Deleted contacts remain recoverable for 90 days before permanent purge")
                            .small()
                            .color(palette.text_muted),
                    );
                });
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    if !state.trash.is_empty()
                        && danger_button(ui, catalog.tr("Empty Trash"), palette).clicked()
                    {
                        out.open_modal = Some(ActiveModal::Confirm(ConfirmAction::EmptyTrash {
                            count: state.trash.len(),
                        }));
                    }
                });
            });
            ui.add_space(14.0);

            ScrollArea::vertical().show(ui, |ui| {
                if state.trash.is_empty() {
                    card_frame(palette).show(ui, |ui| {
                        ui.label(RichText::new("Trash is empty.").color(palette.text_muted));
                    });
                }
                for item in &state.trash {
                    card_frame(palette).show(ui, |ui| {
                        ui.horizontal(|ui| {
                            ui.label(RichText::new(&item.display_name).font(semibold_font(13.0)));
                            pill_badge(
                                ui,
                                &format!("{} days left", item.days_remaining),
                                palette.warn,
                                palette.warn_soft,
                                palette.border,
                            );
                            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                                if let Ok(id) = Uuid::parse_str(&item.contact_id) {
                                    if danger_button(ui, catalog.tr("Delete Permanently"), palette)
                                        .clicked()
                                    {
                                        out.open_modal = Some(ActiveModal::Confirm(
                                            ConfirmAction::PurgeContact {
                                                id,
                                                name: item.display_name.clone(),
                                            },
                                        ));
                                    }
                                    if ui.button(catalog.tr("Restore")).clicked() {
                                        out.commands.push(Command::RestoreTrash { contact_id: id });
                                    }
                                }
                            });
                        });
                    });
                    ui.add_space(6.0);
                }
            });
        });
    out
}

fn format_opt_value(val: Option<&str>) -> &str {
    match val.map(str::trim) {
        Some(s) if !s.is_empty() => s,
        _ => "(empty)",
    }
}

/// Render redacted Activity Log view.
pub fn render_activity(
    ui: &mut Ui,
    state: &UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
) -> ViewOutput {
    egui::Frame::NONE
        .fill(palette.panel)
        .inner_margin(Margin::same(20))
        .show(ui, |ui| {
            ui.label(
                RichText::new(catalog.tr("Activity Log"))
                    .font(semibold_font(20.0))
                    .color(palette.text),
            );
            ui.label(
                RichText::new(
                    "Redacted field-level audit trail across local edits and provider syncs",
                )
                .small()
                .color(palette.text_muted),
            );
            ui.add_space(14.0);

            ScrollArea::vertical().show(ui, |ui| {
                if state.activity.is_empty() {
                    card_frame(palette).show(ui, |ui| {
                        ui.label(
                            RichText::new("No activity recorded yet.").color(palette.text_muted),
                        );
                    });
                }
                for evt in &state.activity {
                    card_frame(palette).show(ui, |ui| {
                        ui.horizontal(|ui| {
                            ui.label(
                                RichText::new(
                                    evt.timestamp.format("%Y-%m-%d %H:%M:%S UTC").to_string(),
                                )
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
                            ui.label(RichText::new(&evt.detail).font(semibold_font(12.5)));
                        });
                        for change in &evt.field_changes {
                            ui.label(
                                RichText::new(format!(
                                    "  {} · {}: {} → {}",
                                    change.contact_name,
                                    change.field,
                                    format_opt_value(change.old_value.as_deref()),
                                    format_opt_value(change.new_value.as_deref()),
                                ))
                                .small()
                                .color(palette.text_muted),
                            );
                        }
                    });
                    ui.add_space(6.0);
                }
            });
        });
    ViewOutput::default()
}
