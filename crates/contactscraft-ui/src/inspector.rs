//! Right-hand contact Inspector panel dispatching edits through `Command`.

use contactscraft_core::ContactProfile;
use contactscraft_engine::Command;
use egui::{ComboBox, Panel, RichText, ScrollArea, TextEdit, Ui};

use crate::i18n::Catalog;
use crate::state::{ActiveModal, ContactDraft, UiState};
use crate::theme::ThemePalette;

/// Actions emitted by the Inspector panel.
pub enum InspectorAction {
    Save(Command),
    Delete(Command),
    OpenSmartFill,
    Close,
}

/// Render the Inspector drawer when a contact draft is open.
pub fn render_inspector(
    ui: &mut Ui,
    state: &mut UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
) -> Option<InspectorAction> {
    let mut action = None;
    let existing_contacts = &state.contacts;
    let groups = &state.groups;
    let draft = state.inspector.as_mut()?;

    Panel::right("cc_inspector")
        .default_size(300.0)
        .min_size(250.0)
        .show(ui, |ui| {
            ui.horizontal(|ui| {
                let heading = if draft.is_new {
                    "New Contact"
                } else {
                    "Contact Details"
                };
                ui.heading(heading);
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    if ui.button("×").on_hover_text("Close (Esc)").clicked() {
                        action = Some(InspectorAction::Close);
                    }
                });
            });
            ui.separator();

            ScrollArea::vertical().show(ui, |ui| {
                render_identity_fields(ui, draft);
                ui.add_space(6.0);
                render_list_fields(ui, "Emails", &mut draft.emails, "Work");
                ui.add_space(6.0);
                render_list_fields(ui, "Phones", &mut draft.phones, "Mobile");
                ui.add_space(6.0);
                render_address_fields(ui, draft);

                if !groups.is_empty() {
                    ui.add_space(6.0);
                    ui.label(RichText::new("Groups").strong());
                    for g in groups {
                        let mut member = draft.groups.contains(&g.id);
                        if ui.checkbox(&mut member, &g.name).changed() {
                            if member {
                                draft.groups.insert(g.id);
                            } else {
                                draft.groups.remove(&g.id);
                            }
                        }
                    }
                }

                ui.add_space(6.0);
                ui.label(RichText::new("Notes").strong());
                ui.add(
                    TextEdit::multiline(&mut draft.notes)
                        .desired_rows(4)
                        .desired_width(f32::INFINITY),
                );

                if !draft.source_badges.is_empty() {
                    ui.add_space(6.0);
                    ui.label(
                        RichText::new(format!("Sources: {}", draft.source_badges.join(", ")))
                            .small()
                            .color(palette.text_muted),
                    );
                }
            });

            ui.separator();
            ui.horizontal(|ui| {
                if ui.button(catalog.tr("Save")).clicked() {
                    let base = existing_contacts.iter().find(|c| c.id == draft.id);
                    let contact = draft.to_contact(base);
                    let cmd = if draft.is_new {
                        Command::CreateContact {
                            contact: Box::new(contact),
                        }
                    } else {
                        Command::UpdateContact {
                            contact: Box::new(contact),
                        }
                    };
                    action = Some(InspectorAction::Save(cmd));
                }
                if ui.button(catalog.tr("Smart Fill")).clicked() {
                    action = Some(InspectorAction::OpenSmartFill);
                }
                if !draft.is_new && ui.button(catalog.tr("Move to Trash")).clicked() {
                    action = Some(InspectorAction::Delete(Command::DeleteContact {
                        id: draft.id,
                    }));
                }
            });
        });

    let _ = ActiveModal::None;
    action
}

fn render_identity_fields(ui: &mut Ui, draft: &mut ContactDraft) {
    ui.label("First Name");
    ui.text_edit_singleline(&mut draft.first_name);
    ui.label("Last Name");
    ui.text_edit_singleline(&mut draft.last_name);
    ui.label("Nickname");
    ui.text_edit_singleline(&mut draft.nick_name);
    ui.label("Company");
    ui.text_edit_singleline(&mut draft.company);
    ui.label("Job Title");
    ui.text_edit_singleline(&mut draft.title);
    ui.label("Birthday");
    ui.text_edit_singleline(&mut draft.birthday);

    ui.horizontal(|ui| {
        ui.label("Profile");
        ComboBox::from_id_salt("inspector_profile")
            .selected_text(format!("{:?}", draft.profile))
            .show_ui(ui, |ui| {
                ui.selectable_value(&mut draft.profile, ContactProfile::Shared, "Shared");
                ui.selectable_value(&mut draft.profile, ContactProfile::Work, "Work");
                ui.selectable_value(&mut draft.profile, ContactProfile::Personal, "Personal");
            });
        ui.checkbox(&mut draft.pinned, "Pinned");
    });
}

fn render_list_fields(
    ui: &mut Ui,
    heading: &str,
    items: &mut Vec<(String, String)>,
    default_label: &str,
) {
    ui.horizontal(|ui| {
        ui.label(RichText::new(heading).strong());
        if ui.small_button("+").clicked() {
            items.push((default_label.to_owned(), String::new()));
        }
    });
    let mut remove_idx = None;
    for (idx, (label, val)) in items.iter_mut().enumerate() {
        ui.horizontal(|ui| {
            ui.add(TextEdit::singleline(label).desired_width(64.0));
            ui.add(TextEdit::singleline(val).desired_width(170.0));
            if ui.small_button("×").clicked() {
                remove_idx = Some(idx);
            }
        });
    }
    if let Some(idx) = remove_idx {
        items.remove(idx);
    }
}

fn render_address_fields(ui: &mut Ui, draft: &mut ContactDraft) {
    ui.label(RichText::new("Address").strong());
    ui.text_edit_singleline(&mut draft.street);
    ui.horizontal(|ui| {
        ui.add(
            TextEdit::singleline(&mut draft.city)
                .hint_text("City")
                .desired_width(110.0),
        );
        ui.add(
            TextEdit::singleline(&mut draft.state)
                .hint_text("State")
                .desired_width(60.0),
        );
        ui.add(
            TextEdit::singleline(&mut draft.zip)
                .hint_text("Postal")
                .desired_width(70.0),
        );
    });
    ui.add(TextEdit::singleline(&mut draft.country).hint_text("Country"));
}
