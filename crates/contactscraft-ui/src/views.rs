//! Secondary workspace views: Sync Sources, Backups, 90-Day Trash, and Activity Log.

use contactscraft_core::{
    AccountProfile, BackupProvider, BackupReason, ProviderKind, SyncDirection,
};
use contactscraft_engine::Command;
use egui::{ComboBox, RichText, ScrollArea, Ui};
use uuid::Uuid;

use crate::i18n::Catalog;
use crate::state::{ActiveModal, HostAction, UiState};
use crate::theme::ThemePalette;

/// Output emitted by secondary views.
#[derive(Default)]
pub struct ViewOutput {
    pub commands: Vec<Command>,
    pub host_actions: Vec<HostAction>,
    pub open_modal: Option<ActiveModal>,
}

fn account_provider_badge(provider: ProviderKind, catalog: &Catalog) -> &str {
    match provider {
        ProviderKind::Google => catalog.tr("Google Contacts"),
        ProviderKind::ICloud => catalog.tr("Apple iCloud CardDAV"),
        ProviderKind::M365 => catalog.tr("Microsoft 365"),
        ProviderKind::MacOs => catalog.tr("macOS (Local)"),
        ProviderKind::Local => "Local",
    }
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
    ui.horizontal(|ui| {
        ui.heading(catalog.tr("Sync Sources"));
        if ui.button("+ Add Source").clicked() {
            out.open_modal = Some(ActiveModal::AddAccount);
        }
    });
    ui.separator();

    if state.accounts.is_empty() {
        ui.label(
            RichText::new(
                "No sync accounts connected yet. Add Google, Apple iCloud CardDAV, \
                 Microsoft 365, or Local macOS Contacts.",
            )
            .color(palette.text_muted),
        );
        return out;
    }

    ScrollArea::vertical().show(ui, |ui| {
        for acc in &state.accounts {
            let mut updated = acc.clone();
            let mut changed = false;
            let is_connected = acc.provider == ProviderKind::MacOs
                || state.configured_credential_ids.contains(&acc.id);
            ui.group(|ui| {
                ui.horizontal(|ui| {
                    ui.label(RichText::new(&acc.name).strong());
                    ui.label(
                        RichText::new(format!(
                            "[{}]",
                            account_provider_badge(acc.provider, catalog)
                        ))
                        .small()
                        .color(palette.accent_text),
                    );
                    if is_connected {
                        ui.label(
                            RichText::new(catalog.tr("Connected"))
                                .small()
                                .color(palette.good),
                        );
                    } else if state.oauth_in_progress.as_deref() == Some(acc.id.as_str()) {
                        ui.label(RichText::new("Signing in...").small().color(palette.warn));
                    } else {
                        ui.label(
                            RichText::new(catalog.tr("Not connected"))
                                .small()
                                .color(palette.warn),
                        );
                    }
                    if ui.checkbox(&mut updated.enabled, "Enabled").changed() {
                        changed = true;
                    }
                    if ui.button(catalog.tr("Sync Now")).clicked() {
                        out.host_actions.push(HostAction::TriggerSync {
                            provider: Some(acc.id.clone()),
                            force: false,
                        });
                    }
                    if ui.button("Remove").clicked() {
                        out.commands
                            .push(Command::RemoveAccount { id: acc.id.clone() });
                    }
                });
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
                    ui.label(RichText::new(err).color(palette.bad));
                }
            });
            if changed {
                out.commands
                    .push(Command::UpdateAccount { account: updated });
            }
        }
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
    ui.horizontal(|ui| {
        ui.heading(catalog.tr("Backups"));
        if ui.button(catalog.tr("Create Manual Backup")).clicked() {
            out.commands.push(Command::CreateBackup {
                provider: BackupProvider::Unified,
                reason: BackupReason::Manual,
            });
        }
    });
    ui.separator();

    ScrollArea::vertical().show(ui, |ui| {
        if state.backups.is_empty() {
            ui.label(RichText::new("No backup snapshots yet.").color(palette.text_muted));
        }
        for b in &state.backups {
            ui.group(|ui| {
                ui.horizontal(|ui| {
                    ui.label(RichText::new(&b.filename).strong());
                    ui.label(format!(
                        "{} contacts · {} bytes",
                        b.contact_count, b.size_bytes
                    ));
                    if ui.button(catalog.tr("Local Only")).clicked() {
                        out.commands.push(Command::RestoreBackup {
                            provider: b.provider,
                            filename: b.filename.clone(),
                            push_to_cloud: false,
                        });
                    }
                    if ui.button(catalog.tr("Push to Cloud")).clicked() {
                        out.commands.push(Command::RestoreBackup {
                            provider: b.provider,
                            filename: b.filename.clone(),
                            push_to_cloud: true,
                        });
                    }
                });
            });
        }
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
    ui.horizontal(|ui| {
        ui.heading(catalog.tr("90-Day Trash"));
        if !state.trash.is_empty() && ui.button(catalog.tr("Empty Trash")).clicked() {
            out.commands.push(Command::PurgeTrash { contact_id: None });
        }
    });
    ui.separator();

    ScrollArea::vertical().show(ui, |ui| {
        if state.trash.is_empty() {
            ui.label(RichText::new("Trash is empty.").color(palette.text_muted));
        }
        for item in &state.trash {
            ui.group(|ui| {
                ui.horizontal(|ui| {
                    ui.label(RichText::new(&item.display_name).strong());
                    ui.label(
                        RichText::new(format!("{} days left", item.days_remaining))
                            .color(palette.warn),
                    );
                    if let Ok(id) = Uuid::parse_str(&item.contact_id) {
                        if ui.button(catalog.tr("Restore")).clicked() {
                            out.commands.push(Command::RestoreTrash { contact_id: id });
                        }
                        if ui.button(catalog.tr("Delete Permanently")).clicked() {
                            out.commands.push(Command::PurgeTrash {
                                contact_id: Some(id),
                            });
                        }
                    }
                });
            });
        }
    });
    out
}

/// Render redacted Activity Log view.
pub fn render_activity(
    ui: &mut Ui,
    state: &UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
) -> ViewOutput {
    ui.heading(catalog.tr("Activity Log"));
    ui.separator();
    ScrollArea::vertical().show(ui, |ui| {
        if state.activity.is_empty() {
            ui.label(RichText::new("No activity recorded yet.").color(palette.text_muted));
        }
        for evt in &state.activity {
            ui.group(|ui| {
                ui.horizontal(|ui| {
                    ui.label(
                        RichText::new(evt.timestamp.format("%Y-%m-%d %H:%M:%S UTC").to_string())
                            .small()
                            .color(palette.text_muted),
                    );
                    ui.label(RichText::new(format!("[{}]", evt.category)).strong());
                    ui.label(&evt.detail);
                });
                for change in &evt.field_changes {
                    ui.label(
                        RichText::new(format!(
                            "  {} · {}: {:?} → {:?}",
                            change.contact_name, change.field, change.old_value, change.new_value
                        ))
                        .small()
                        .color(palette.text_muted),
                    );
                }
            });
        }
    });
    ViewOutput::default()
}
