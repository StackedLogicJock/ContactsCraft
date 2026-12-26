//! Sleek card-grouped right-hand contact Inspector drawer dispatching edits through `Command`.

use contactscraft_core::{CanonicalContact, ContactProfile};
use contactscraft_engine::Command;
use egui::{ComboBox, Margin, Panel, RichText, ScrollArea, Stroke, TextEdit, Ui};
use uuid::Uuid;

use crate::avatar::{AvatarCache, paint_avatar};
use crate::i18n::Catalog;
use crate::icons::toggle_switch;
use crate::state::{ActiveModal, ContactDraft, UiState, format_contact_name};
use crate::theme::{
    NameFormat, ThemePalette, danger_button, pill_badge, primary_button, provider_badge_style,
    semibold_font, subtle_card_frame,
};

/// Actions emitted by the Inspector panel.
pub enum InspectorAction {
    Save(Command),
    Delete(Command),
    PickPhoto(Uuid),
    RemovePhoto(Uuid),
    CopyText { label: String, value: String },
    OpenSmartFill,
    Close,
}

fn contact_profile_label(profile: ContactProfile, catalog: &Catalog) -> &str {
    match profile {
        ContactProfile::Shared => catalog.tr("Shared"),
        ContactProfile::Work => catalog.tr("Work"),
        ContactProfile::Personal => catalog.tr("Personal"),
    }
}

/// Render the Inspector drawer when a contact draft is open.
pub fn render_inspector(
    ui: &mut Ui,
    state: &mut UiState,
    avatar_cache: &mut AvatarCache,
    catalog: &Catalog,
    palette: &ThemePalette,
) -> Option<InspectorAction> {
    let mut action = None;
    let ctx = ui.ctx().clone();
    let existing_contacts = &state.contacts;
    let groups = &state.groups;
    let name_format = state.name_format;
    let discard_confirm = &mut state.inspector_discard_confirm;
    let draft = state.inspector.as_mut()?;

    let frame = egui::Frame::NONE
        .fill(palette.raised)
        .stroke(Stroke::new(1.0, palette.divider))
        .inner_margin(Margin::same(14));

    Panel::right("cc_inspector")
        .frame(frame)
        .resizable(false)
        .exact_size(360.0)
        .show(ui, |ui| {
            let content_w = ui.available_width().max(260.0);
            let card_inner_w = (content_w - 26.0).max(200.0);
            ui.set_max_width(content_w);
            let base_contact = existing_contacts.iter().find(|c| c.id == draft.id);
            let is_dirty = draft.is_dirty(base_contact);
            render_drawer_header(
                ui,
                draft,
                base_contact,
                name_format,
                palette,
                discard_confirm,
                &mut action,
            );
            if *discard_confirm && is_dirty {
                ui.add_space(6.0);
                egui::Frame::NONE
                    .fill(palette.warn_soft)
                    .stroke(Stroke::new(1.0, palette.warn))
                    .corner_radius(egui::CornerRadius::same(7))
                    .inner_margin(Margin::symmetric(10, 6))
                    .show(ui, |ui| {
                        ui.set_width(card_inner_w);
                        ui.label(
                            RichText::new("Discard unsaved changes?")
                                .font(semibold_font(12.0))
                                .color(palette.warn),
                        );
                        ui.add_space(4.0);
                        ui.horizontal(|ui| {
                            if danger_button(ui, "Discard", palette).clicked() {
                                *discard_confirm = false;
                                action = Some(InspectorAction::Close);
                            }
                            if ui.button("Keep Editing").clicked() {
                                *discard_confirm = false;
                            }
                        });
                    });
            }
            ui.add_space(6.0);

            ScrollArea::vertical()
                .auto_shrink([false, false])
                .show(ui, |ui| {
                    ui.set_max_width(content_w);
                    if !draft.is_new {
                        let mut avatar_ctx = AvatarSectionCtx {
                            ctx: &ctx,
                            cache: avatar_cache,
                            base_contact,
                            contact_id: draft.id,
                            catalog,
                            palette,
                        };
                        subtle_card_frame(palette).show(ui, |ui| {
                            ui.set_width(card_inner_w);
                            render_avatar_section(ui, &mut avatar_ctx, &mut action);
                        });
                        ui.add_space(8.0);
                    }

                    subtle_card_frame(palette).show(ui, |ui| {
                        ui.set_width(card_inner_w);
                        render_identity_fields(ui, draft, catalog, palette);
                    });
                    ui.add_space(8.0);

                    subtle_card_frame(palette).show(ui, |ui| {
                        ui.set_width(card_inner_w);
                        render_list_fields(
                            ui,
                            catalog.tr("Emails"),
                            &mut draft.emails,
                            "Work",
                            "name@example.com",
                            palette,
                            &mut action,
                        );
                        ui.add_space(6.0);
                        render_list_fields(
                            ui,
                            catalog.tr("Phones"),
                            &mut draft.phones,
                            "Mobile",
                            "+1 555-0100",
                            palette,
                            &mut action,
                        );
                    });
                    ui.add_space(8.0);

                    subtle_card_frame(palette).show(ui, |ui| {
                        ui.set_width(card_inner_w);
                        render_address_fields(ui, draft, catalog, palette);
                    });

                    if !groups.is_empty() {
                        ui.add_space(8.0);
                        subtle_card_frame(palette).show(ui, |ui| {
                            ui.set_width(card_inner_w);
                            ui.label(
                                RichText::new("GROUPS & LISTS")
                                    .font(semibold_font(10.0))
                                    .color(palette.text_muted),
                            );
                            ui.add_space(4.0);
                            ui.horizontal_wrapped(|ui| {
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
                            });
                        });
                    }

                    ui.add_space(8.0);
                    subtle_card_frame(palette).show(ui, |ui| {
                        ui.set_width(card_inner_w);
                        ui.label(
                            RichText::new(catalog.tr("Notes").to_ascii_uppercase())
                                .font(semibold_font(10.0))
                                .color(palette.text_muted),
                        );
                        ui.add_space(4.0);
                        ui.add(
                            TextEdit::multiline(&mut draft.notes)
                                .desired_rows(4)
                                .desired_width(card_inner_w),
                        );
                    });

                    if !draft.source_badges.is_empty() {
                        ui.add_space(8.0);
                        ui.horizontal_wrapped(|ui| {
                            ui.label(RichText::new("Sources:").small().color(palette.text_muted));
                            for src in &draft.source_badges {
                                let (label, fg, bg) = provider_badge_style(src, palette);
                                pill_badge(ui, label, fg, bg, palette.border);
                            }
                        });
                    }
                });

            ui.add_space(8.0);
            let can_save = !draft.is_new || draft.has_minimum_identity();
            ui.horizontal(|ui| {
                ui.add_enabled_ui(can_save, |ui| {
                    let save_resp = primary_button(ui, catalog.tr("Save"), palette)
                        .on_disabled_hover_text("Enter a name, company, email, or phone to save");
                    if save_resp.clicked() {
                        let contact = draft.to_contact(base_contact);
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
                });
                if ui.button(catalog.tr("Smart Fill")).clicked() {
                    action = Some(InspectorAction::OpenSmartFill);
                }
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    if !draft.is_new
                        && danger_button(ui, catalog.tr("Move to Trash"), palette).clicked()
                    {
                        action = Some(InspectorAction::Delete(Command::DeleteContact {
                            id: draft.id,
                        }));
                    }
                });
            });
        });

    let _ = ActiveModal::None;
    action
}

fn render_drawer_header(
    ui: &mut Ui,
    draft: &mut ContactDraft,
    base_contact: Option<&CanonicalContact>,
    name_format: NameFormat,
    palette: &ThemePalette,
    discard_confirm: &mut bool,
    action: &mut Option<InspectorAction>,
) {
    ui.horizontal(|ui| {
        let title = if draft.is_new {
            "New Contact".to_owned()
        } else if let Some(c) = base_contact {
            format_contact_name(c, name_format)
        } else {
            "Contact Details".to_owned()
        };
        let is_dirty = draft.is_dirty(base_contact);
        ui.vertical(|ui| {
            ui.horizontal(|ui| {
                ui.label(
                    RichText::new(title)
                        .font(semibold_font(16.0))
                        .color(palette.text),
                );
                if is_dirty {
                    pill_badge(
                        ui,
                        "Unsaved",
                        palette.warn,
                        palette.warn_soft,
                        palette.border,
                    );
                }
            });
            let sub = [draft.title.trim(), draft.company.trim()]
                .into_iter()
                .filter(|s| !s.is_empty())
                .collect::<Vec<_>>()
                .join(" · ");
            if !sub.is_empty() {
                ui.label(RichText::new(sub).small().color(palette.text_muted));
            }
        });
        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
            if ui.button("×").on_hover_text("Close (Esc)").clicked() {
                if is_dirty {
                    *discard_confirm = true;
                } else {
                    *action = Some(InspectorAction::Close);
                }
            }
        });
    });
}

struct AvatarSectionCtx<'a> {
    ctx: &'a egui::Context,
    cache: &'a mut AvatarCache,
    base_contact: Option<&'a CanonicalContact>,
    contact_id: Uuid,
    catalog: &'a Catalog,
    palette: &'a ThemePalette,
}

fn render_avatar_section(
    ui: &mut Ui,
    section: &mut AvatarSectionCtx<'_>,
    action: &mut Option<InspectorAction>,
) {
    let fallback;
    let contact = match section.base_contact {
        Some(c) => c,
        None => {
            fallback = CanonicalContact {
                id: section.contact_id,
                ..CanonicalContact::default()
            };
            &fallback
        }
    };
    ui.horizontal(|ui| {
        paint_avatar(
            ui,
            section.ctx,
            section.cache,
            contact,
            48.0,
            section.palette,
        );
        ui.vertical(|ui| {
            ui.horizontal(|ui| {
                if ui
                    .button(section.catalog.tr("Upload Photo"))
                    .on_hover_text("Choose a PNG or JPEG image for this contact")
                    .clicked()
                {
                    *action = Some(InspectorAction::PickPhoto(section.contact_id));
                }
                if contact.avatar_bytes.is_some()
                    && ui
                        .small_button(section.catalog.tr("Remove Photo"))
                        .on_hover_text("Remove contact photo")
                        .clicked()
                {
                    *action = Some(InspectorAction::RemovePhoto(section.contact_id));
                }
            });
            ui.label(
                RichText::new("PNG or JPEG photo (synced cleanly)")
                    .small()
                    .color(section.palette.text_muted),
            );
        });
    });
}

fn render_identity_fields(
    ui: &mut Ui,
    draft: &mut ContactDraft,
    catalog: &Catalog,
    palette: &ThemePalette,
) {
    ui.label(
        RichText::new("IDENTITY")
            .font(semibold_font(10.0))
            .color(palette.text_muted),
    );
    ui.add_space(4.0);
    ui.columns(2, |cols| {
        cols[0].label(
            RichText::new("First Name")
                .small()
                .color(palette.text_muted),
        );
        cols[0].add(TextEdit::singleline(&mut draft.first_name).desired_width(f32::INFINITY));
        cols[1].label(RichText::new("Last Name").small().color(palette.text_muted));
        cols[1].add(TextEdit::singleline(&mut draft.last_name).desired_width(f32::INFINITY));
    });
    ui.add_space(4.0);
    ui.label(RichText::new("Company").small().color(palette.text_muted));
    ui.add(TextEdit::singleline(&mut draft.company).desired_width(f32::INFINITY));
    ui.label(RichText::new("Job Title").small().color(palette.text_muted));
    ui.add(TextEdit::singleline(&mut draft.title).desired_width(f32::INFINITY));
    ui.columns(2, |cols| {
        cols[0].label(RichText::new("Nickname").small().color(palette.text_muted));
        cols[0].add(TextEdit::singleline(&mut draft.nick_name).desired_width(f32::INFINITY));
        cols[1].label(RichText::new("Birthday").small().color(palette.text_muted));
        cols[1].add(
            TextEdit::singleline(&mut draft.birthday)
                .hint_text("YYYY-MM-DD")
                .desired_width(f32::INFINITY),
        );
    });
    ui.add_space(6.0);
    ui.horizontal(|ui| {
        ui.label(
            RichText::new(catalog.tr("Profile"))
                .small()
                .color(palette.text_muted),
        );
        ComboBox::from_id_salt("inspector_profile")
            .selected_text(contact_profile_label(draft.profile, catalog))
            .show_ui(ui, |ui| {
                ui.selectable_value(
                    &mut draft.profile,
                    ContactProfile::Shared,
                    catalog.tr("Shared"),
                );
                ui.selectable_value(&mut draft.profile, ContactProfile::Work, catalog.tr("Work"));
                ui.selectable_value(
                    &mut draft.profile,
                    ContactProfile::Personal,
                    catalog.tr("Personal"),
                );
            });
        toggle_switch(ui, &mut draft.pinned, catalog.tr("Pinned"), palette);
    });
}

fn render_list_fields(
    ui: &mut Ui,
    heading: &str,
    items: &mut Vec<(String, String)>,
    default_label: &str,
    placeholder: &str,
    palette: &ThemePalette,
    action: &mut Option<InspectorAction>,
) {
    ui.horizontal(|ui| {
        ui.label(
            RichText::new(heading.to_ascii_uppercase())
                .font(semibold_font(10.0))
                .color(palette.text_muted),
        );
        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
            if ui
                .small_button("+ Add")
                .on_hover_text(format!("Add {default_label} entry"))
                .clicked()
            {
                items.push((default_label.to_owned(), String::new()));
            }
        });
    });
    let mut remove_idx = None;
    for (idx, (label, val)) in items.iter_mut().enumerate() {
        ui.horizontal(|ui| {
            ui.spacing_mut().item_spacing.x = 4.0;
            let has_val = !val.trim().is_empty();
            let label_w = 64.0;
            let actions_w = if has_val { 76.0 } else { 28.0 };
            let val_w = (ui.available_width() - label_w - actions_w - 12.0).max(72.0);
            ui.add(TextEdit::singleline(label).desired_width(label_w));
            ui.add(
                TextEdit::singleline(val)
                    .hint_text(placeholder)
                    .desired_width(val_w),
            );
            if has_val
                && ui
                    .small_button("Copy")
                    .on_hover_text(format!("Copy {heading}"))
                    .clicked()
            {
                *action = Some(InspectorAction::CopyText {
                    label: heading.to_owned(),
                    value: val.trim().to_owned(),
                });
            }
            if ui
                .small_button("×")
                .on_hover_text(format!("Remove {heading} row"))
                .clicked()
            {
                remove_idx = Some(idx);
            }
        });
    }
    if let Some(idx) = remove_idx {
        items.remove(idx);
    }
}

fn render_address_fields(
    ui: &mut Ui,
    draft: &mut ContactDraft,
    catalog: &Catalog,
    palette: &ThemePalette,
) {
    ui.label(
        RichText::new(catalog.tr("Address").to_ascii_uppercase())
            .font(semibold_font(10.0))
            .color(palette.text_muted),
    );
    ui.add_space(4.0);
    ui.add(
        TextEdit::singleline(&mut draft.street)
            .hint_text("Street")
            .desired_width(f32::INFINITY),
    );
    ui.columns(3, |cols| {
        cols[0].add(
            TextEdit::singleline(&mut draft.city)
                .hint_text("City")
                .desired_width(f32::INFINITY),
        );
        cols[1].add(
            TextEdit::singleline(&mut draft.state)
                .hint_text("State")
                .desired_width(f32::INFINITY),
        );
        cols[2].add(
            TextEdit::singleline(&mut draft.zip)
                .hint_text("Postal")
                .desired_width(f32::INFINITY),
        );
    });
    ui.add(
        TextEdit::singleline(&mut draft.country)
            .hint_text("Country")
            .desired_width(f32::INFINITY),
    );
}
