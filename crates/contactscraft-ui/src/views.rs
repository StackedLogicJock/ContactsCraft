//! Secondary workspace views: Sync Sources, Backups, 90-Day Trash, and Activity Log.

use contactscraft_core::{
    AccountProfile, BackupProvider, BackupReason, ProviderKind, SyncDirection,
};
use contactscraft_engine::Command;
use egui::{ComboBox, Margin, RichText, ScrollArea, Ui};
use uuid::Uuid;

use crate::i18n::Catalog;
use crate::icons::{paint_backup_provider_icon, paint_provider_icon, toggle_switch};
use crate::state::{ActiveModal, ConfirmAction, HostAction, UiState};
use crate::theme::{
    ThemePalette, card_frame, danger_button, pill_badge, primary_button, semibold_font,
    subtle_card_frame,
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
                    card_frame(palette).show(ui, |ui| {
                        ui.set_min_width(ui.available_width());
                        ui.horizontal(|ui| {
                            paint_provider_icon(ui, acc.provider, 26.0, palette);
                            ui.add_space(4.0);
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
                                if toggle_switch(ui, &mut updated.enabled, "Enabled", palette)
                                    .changed()
                                {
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

fn backup_provider_label(provider: BackupProvider) -> &'static str {
    match provider {
        BackupProvider::Unified => "All / Unified",
        BackupProvider::ICloud => "iCloud",
        BackupProvider::Google => "Google",
        BackupProvider::M365 => "Microsoft 365",
        BackupProvider::MacOs => "macOS",
    }
}

fn backup_reason_badge(
    reason: BackupReason,
    palette: &ThemePalette,
) -> (&'static str, egui::Color32, egui::Color32) {
    match reason {
        BackupReason::PreSync => ("Pre-Sync", palette.accent_text, palette.accent_soft),
        BackupReason::PreMerge => ("Pre-Merge", palette.warn, palette.warn_soft),
        BackupReason::PreImport => ("Pre-Import", palette.good, palette.good_soft),
        BackupReason::Manual => ("Manual", palette.text_muted, palette.control),
    }
}

fn format_bytes(bytes: u64) -> String {
    if bytes < 1024 {
        format!("{bytes} B")
    } else if bytes < 1024 * 1024 {
        format!("{:.1} KB", bytes as f64 / 1024.0)
    } else {
        format!("{:.2} MB", bytes as f64 / (1024.0 * 1024.0))
    }
}

/// Render `.vcf` Backups archive view matching V1's 4-card + tabbed snapshot table layout.
pub fn render_backups(
    ui: &mut Ui,
    state: &mut UiState,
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
                            "Automatic pre-sync, pre-merge, pre-import, and on-demand .vcf snapshots",
                        )
                        .small()
                        .color(palette.text_muted),
                    );
                });
            });
            ui.add_space(14.0);

            // 4 provider quick-backup cards matching V1.
            let card_providers = [
                (BackupProvider::Unified, "All / Unified"),
                (BackupProvider::ICloud, "iCloud Contacts"),
                (BackupProvider::Google, "Google Contacts"),
                (BackupProvider::M365, "Microsoft 365"),
            ];
            ui.columns(4, |cols| {
                for (idx, (provider, title)) in card_providers.iter().enumerate() {
                    let latest = state.backups.iter().find(|b| b.provider == *provider);
                    let live_count = match provider {
                        BackupProvider::Unified => state.contacts.len(),
                        p => {
                            let slug = backup_provider_slug(*p);
                            state
                                .contacts
                                .iter()
                                .filter(|c| {
                                    c.links.keys().any(|k| k.contains(slug))
                                        || c.source_accounts.keys().any(|k| k.contains(slug))
                                })
                                .count()
                        }
                    };
                    card_frame(palette).show(&mut cols[idx], |ui| {
                        ui.set_min_width(ui.available_width());
                        ui.horizontal(|ui| {
                            paint_backup_provider_icon(ui, *provider, 20.0, palette);
                            ui.add(
                                egui::Label::new(
                                    RichText::new(*title)
                                        .font(semibold_font(12.5))
                                        .color(palette.text),
                                )
                                .truncate(),
                            );
                        });
                        ui.add_space(6.0);
                        ui.label(
                            RichText::new(format!(
                                "{} contacts",
                                latest.map_or(live_count, |b| b.contact_count)
                            ))
                            .font(semibold_font(12.5))
                            .color(palette.text),
                        );
                        ui.label(
                            RichText::new(latest.map_or_else(
                                || "No snapshots yet".to_owned(),
                                |b| format!("Latest: {}", format_backup_timestamp(&b.created_at, true)),
                            ))
                            .small()
                            .color(palette.text_muted),
                        );
                        ui.add_space(8.0);
                        if ui
                            .add_sized(
                                [ui.available_width(), 28.0],
                                egui::Button::new(
                                    RichText::new("Backup Now")
                                        .font(semibold_font(12.0))
                                        .color(palette.on_accent),
                                )
                                .fill(palette.accent)
                                .stroke(egui::Stroke::new(1.0, palette.accent))
                                .corner_radius(egui::CornerRadius::same(7)),
                            )
                            .clicked()
                        {
                            out.commands.push(Command::CreateBackup {
                                provider: *provider,
                                reason: BackupReason::Manual,
                            });
                        }
                    });
                }
            });

            ui.add_space(14.0);

            // Filter tabs + snapshot table inside an elevated card.
            let tabs: &[(Option<BackupProvider>, &str)] = &[
                (None, "All"),
                (Some(BackupProvider::Unified), "Unified"),
                (Some(BackupProvider::ICloud), "iCloud"),
                (Some(BackupProvider::Google), "Google"),
                (Some(BackupProvider::M365), "Microsoft 365"),
                (Some(BackupProvider::MacOs), "macOS"),
            ];
            let filtered: Vec<_> = state
                .backups
                .iter()
                .filter(|b| {
                    state
                        .backup_filter_tab
                        .is_none_or(|tab| b.provider == tab)
                })
                .cloned()
                .collect();

            card_frame(palette).show(ui, |ui| {
                ui.set_min_width(ui.available_width());
                ui.horizontal_wrapped(|ui| {
                    for &(tab, label) in tabs {
                        let count = match tab {
                            None => state.backups.len(),
                            Some(p) => state.backups.iter().filter(|b| b.provider == p).count(),
                        };
                        let active = state.backup_filter_tab == tab;
                        let fill = if active {
                            palette.accent
                        } else {
                            palette.control
                        };
                        let fg = if active {
                            palette.on_accent
                        } else {
                            palette.text_muted
                        };
                        if ui
                            .add(
                                egui::Button::new(
                                    RichText::new(format!("{label} ({count})"))
                                        .font(semibold_font(11.5))
                                        .color(fg),
                                )
                                .fill(fill)
                                .stroke(egui::Stroke::NONE)
                                .corner_radius(egui::CornerRadius::same(6)),
                            )
                            .clicked()
                        {
                            state.backup_filter_tab = tab;
                        }
                    }
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        ui.label(
                            RichText::new(format!("{} snapshot(s)", filtered.len()))
                                .small()
                                .color(palette.text_muted),
                        );
                    });
                });
                ui.add_space(8.0);
                ui.separator();
                ui.add_space(6.0);

                ScrollArea::vertical().show(ui, |ui| {
                    if filtered.is_empty() {
                        ui.add_space(16.0);
                        ui.vertical_centered(|ui| {
                            ui.label(
                                RichText::new(
                                    "No snapshots for this filter yet. Click Backup Now above to capture one.",
                                )
                                .small()
                                .color(palette.text_muted),
                            );
                        });
                        ui.add_space(16.0);
                        return;
                    }
                    for b in &filtered {
                        let (reason_lbl, reason_fg, reason_bg) =
                            backup_reason_badge(b.reason, palette);
                        subtle_card_frame(palette).show(ui, |ui| {
                            ui.set_min_width(ui.available_width());
                            ui.horizontal(|ui| {
                                paint_backup_provider_icon(ui, b.provider, 20.0, palette);
                                ui.add_space(4.0);
                                ui.vertical(|ui| {
                                    ui.horizontal(|ui| {
                                        ui.label(
                                            RichText::new(format_backup_timestamp(
                                                &b.created_at,
                                                false,
                                            ))
                                            .font(semibold_font(12.5))
                                            .color(palette.text),
                                        );
                                        pill_badge(
                                            ui,
                                            backup_provider_label(b.provider),
                                            palette.text,
                                            palette.control,
                                            palette.border,
                                        );
                                        pill_badge(
                                            ui,
                                            reason_lbl,
                                            reason_fg,
                                            reason_bg,
                                            palette.border,
                                        );
                                    });
                                    ui.label(
                                        RichText::new(format!(
                                            "{} · {} contacts · {}",
                                            b.filename,
                                            b.contact_count,
                                            format_bytes(b.size_bytes),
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
                        ui.set_min_width(ui.available_width());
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

fn backup_provider_slug(provider: BackupProvider) -> &'static str {
    match provider {
        BackupProvider::Unified => "unified",
        BackupProvider::Google => "google",
        BackupProvider::ICloud => "icloud",
        BackupProvider::M365 => "m365",
        BackupProvider::MacOs => "macos",
    }
}

fn format_backup_timestamp(iso: &str, short: bool) -> String {
    if let Ok(dt) = chrono::DateTime::parse_from_rfc3339(iso) {
        if short {
            dt.format("%b %d, %H:%M").to_string()
        } else {
            dt.format("%Y-%m-%d %H:%M:%S UTC").to_string()
        }
    } else {
        iso.to_owned()
    }
}
