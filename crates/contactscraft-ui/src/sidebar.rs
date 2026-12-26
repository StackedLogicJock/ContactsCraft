//! Left navigation sidebar panel.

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

/// Render the left sidebar and return any requested navigation/modal action.
pub fn render_sidebar(
    ui: &mut Ui,
    state: &UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
) -> Option<SidebarAction> {
    let mut action = None;
    let pinned_count = state.contacts.iter().filter(|c| c.pinned).count();

    Panel::left("cc_sidebar")
        .default_size(215.0)
        .min_size(175.0)
        .show(ui, |ui| {
            ui.add_space(6.0);
            ui.heading(RichText::new(catalog.tr("ContactsCraft")).color(palette.text));
            ui.separator();

            ScrollArea::vertical().show(ui, |ui| {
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
                        action = Some(SidebarAction::OpenModal(ActiveModal::SmartFilterEditor));
                    }
                });
                for filter in &state.smart_filters {
                    ui.horizontal(|ui| {
                        nav_item(
                            ui,
                            &state.nav,
                            NavSection::SmartFilter(filter.id.clone()),
                            &filter.name,
                            &mut action,
                        );
                        if ui
                            .small_button("×")
                            .on_hover_text(format!("Delete filter {}", filter.name))
                            .clicked()
                        {
                            action = Some(SidebarAction::DeleteSmartFilter(filter.id.clone()));
                        }
                    });
                }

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
                        action = Some(SidebarAction::OpenModal(ActiveModal::CreateGroup));
                    }
                });
                for group in &state.groups {
                    ui.horizontal(|ui| {
                        nav_item(
                            ui,
                            &state.nav,
                            NavSection::Group(group.id),
                            &format!("{} ({})", group.name, group.members.len()),
                            &mut action,
                        );
                        if ui
                            .small_button("×")
                            .on_hover_text(format!("Delete group {}", group.name))
                            .clicked()
                        {
                            action = Some(SidebarAction::DeleteGroup(group.id));
                        }
                    });
                }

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
            });
        });

    action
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
