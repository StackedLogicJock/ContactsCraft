//! Sleek branded left navigation sidebar with section kickers and right-aligned count pills.

use std::collections::{BTreeMap, BTreeSet};

use contactscraft_core::CanonicalContact;
use egui::{
    Align2, Color32, CornerRadius, FontId, Margin, Panel, RichText, ScrollArea, Sense, Stroke, Ui,
    Vec2,
};

use crate::i18n::Catalog;
use crate::icons::{UiIcon, paint_app_logo, paint_provider_icon_in_rect, paint_ui_icon_in_rect};
use crate::state::{ActiveModal, ConfirmAction, NavSection, UiState};
use crate::theme::{ThemePalette, semibold_font};

/// Actions triggered by sidebar navigation clicks.
pub enum SidebarAction {
    Navigate(NavSection),
    OpenModal(ActiveModal),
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

/// Compute per-account contact counts (configured accounts only) and single-source count across all contacts.
fn source_counts(state: &UiState) -> (BTreeMap<String, usize>, usize) {
    let mut counts: BTreeMap<String, usize> = BTreeMap::new();
    for acc in &state.accounts {
        counts.insert(acc.id.clone(), 0);
    }
    let mut single_source = 0usize;
    for c in &state.contacts {
        let keys = contact_source_keys(c);
        if keys.len() <= 1 {
            single_source += 1;
        }
        for acc in &state.accounts {
            let provider_key = acc.provider.as_key();
            let matches_provider_key = state
                .accounts
                .iter()
                .filter(|other| other.provider == acc.provider)
                .count()
                == 1
                && keys.contains(provider_key);
            if keys.contains(&acc.id) || matches_provider_key {
                *counts.entry(acc.id.clone()).or_insert(0) += 1;
            }
        }
    }
    (counts, single_source)
}

fn render_brand_header(ui: &mut Ui, catalog: &Catalog, palette: &ThemePalette) {
    ui.horizontal(|ui| {
        paint_app_logo(ui, 26.0);
        ui.vertical(|ui| {
            ui.label(
                RichText::new(catalog.tr("ContactsCraft"))
                    .font(semibold_font(14.0))
                    .color(palette.text),
            );
        });
    });
    ui.add_space(6.0);
    let div_rect = ui.allocate_space(Vec2::new(ui.available_width(), 1.0)).1;
    ui.painter()
        .rect_filled(div_rect, CornerRadius::ZERO, palette.divider);
    ui.add_space(8.0);
}

fn section_kicker(ui: &mut Ui, title: &str, palette: &ThemePalette) {
    ui.label(
        RichText::new(title.to_ascii_uppercase())
            .font(semibold_font(10.0))
            .color(palette.text_muted),
    );
    ui.add_space(2.0);
}

fn collapsible_section_header(
    ui: &mut Ui,
    title: &str,
    collapsed: &mut bool,
    add_tooltip: Option<&str>,
    palette: &ThemePalette,
) -> bool {
    let mut add_clicked = false;
    let mut toggle_clicked = false;
    ui.horizontal(|ui| {
        ui.spacing_mut().item_spacing.x = 4.0;
        let chevron = if *collapsed {
            UiIcon::ChevronRight
        } else {
            UiIcon::ChevronDown
        };
        let reserve = if add_tooltip.is_some() { 24.0 } else { 0.0 };
        let (hdr_rect, hdr_resp) = ui.allocate_exact_size(
            Vec2::new((ui.available_width() - reserve).max(60.0), 18.0),
            Sense::click(),
        );
        let icon_rect = egui::Rect::from_center_size(
            egui::pos2(hdr_rect.left() + 6.0, hdr_rect.center().y),
            Vec2::splat(11.0),
        );
        paint_ui_icon_in_rect(ui, icon_rect, chevron, palette.text_muted);
        ui.painter().text(
            egui::pos2(icon_rect.right() + 4.0, hdr_rect.center().y),
            Align2::LEFT_CENTER,
            title.to_ascii_uppercase(),
            semibold_font(10.0),
            if hdr_resp.hovered() {
                palette.text
            } else {
                palette.text_muted
            },
        );
        hdr_resp.widget_info(|| {
            egui::WidgetInfo::selected(egui::Role::Button, true, !*collapsed, title)
        });
        let hover = if *collapsed {
            format!("Expand {title}")
        } else {
            format!("Collapse {title}")
        };
        if hdr_resp.on_hover_text(hover).clicked() {
            toggle_clicked = true;
        }
        if let Some(tooltip) = add_tooltip {
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                if ui
                    .add(
                        egui::Button::new(RichText::new("+").color(palette.text_muted))
                            .frame(false)
                            .min_size(Vec2::new(18.0, 18.0)),
                    )
                    .on_hover_text(tooltip)
                    .clicked()
                {
                    add_clicked = true;
                }
            });
        }
    });
    ui.add_space(2.0);
    if toggle_clicked {
        *collapsed = !*collapsed;
    }
    add_clicked
}

struct NavRowSpec<'a> {
    active: &'a NavSection,
    target: NavSection,
    icon: UiIcon,
    label: &'a str,
    count: Option<usize>,
    alert: bool,
}

fn nav_row(
    ui: &mut Ui,
    spec: NavRowSpec<'_>,
    palette: &ThemePalette,
    action: &mut Option<SidebarAction>,
) {
    let selected = spec.active == &spec.target;
    let width = ui.available_width();
    let (rect, resp) = ui.allocate_exact_size(Vec2::new(width, 28.0), Sense::click());

    let bg = if selected {
        palette.raised
    } else if resp.hovered() {
        palette.hover
    } else {
        Color32::TRANSPARENT
    };
    let stroke = if selected {
        Stroke::new(1.0, palette.border)
    } else {
        Stroke::NONE
    };
    ui.painter().rect(
        rect,
        CornerRadius::same(7),
        bg,
        stroke,
        egui::StrokeKind::Inside,
    );

    let icon_color = if spec.alert && spec.count.unwrap_or(0) > 0 {
        palette.bad
    } else if selected {
        palette.accent_text
    } else if resp.hovered() {
        palette.text
    } else {
        palette.text_muted
    };
    let icon_rect = egui::Rect::from_center_size(
        egui::pos2(rect.left() + 16.0, rect.center().y),
        Vec2::splat(14.0),
    );
    paint_ui_icon_in_rect(ui, icon_rect, spec.icon, icon_color);

    let text_color = if selected || resp.hovered() {
        palette.text
    } else {
        palette.text_muted
    };
    let font = if selected {
        semibold_font(12.5)
    } else {
        FontId::proportional(12.5)
    };
    ui.painter().text(
        egui::pos2(icon_rect.right() + 7.0, rect.center().y),
        Align2::LEFT_CENTER,
        spec.label,
        font,
        text_color,
    );

    if let Some(n) = spec.count {
        let count_text = n.to_string();
        let (pill_bg, pill_fg) = if spec.alert && n > 0 {
            (palette.bad_soft, palette.bad)
        } else if selected {
            (palette.control, palette.text)
        } else {
            (Color32::TRANSPARENT, palette.text_muted)
        };
        let pill_w = (count_text.len() as f32 * 6.5 + 10.0).max(20.0);
        let pill_rect = egui::Rect::from_center_size(
            egui::pos2(rect.right() - 8.0 - pill_w * 0.5, rect.center().y),
            Vec2::new(pill_w, 17.0),
        );
        if pill_bg != Color32::TRANSPARENT {
            ui.painter()
                .rect_filled(pill_rect, CornerRadius::same(5), pill_bg);
        }
        ui.painter().text(
            pill_rect.center(),
            Align2::CENTER_CENTER,
            count_text,
            semibold_font(10.0),
            pill_fg,
        );
    }

    let a11y_label = match spec.count {
        Some(n) => format!("{} ({n})", spec.label),
        None => spec.label.to_owned(),
    };
    resp.widget_info(|| {
        egui::WidgetInfo::selected(egui::Role::Button, true, selected, &a11y_label)
    });

    if resp.clicked() {
        *action = Some(SidebarAction::Navigate(spec.target));
    }
}

/// Render the left sidebar and return any requested navigation/modal action.
pub fn render_sidebar(
    ui: &mut Ui,
    state: &mut UiState,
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

    let frame = egui::Frame::NONE
        .fill(palette.panel)
        .stroke(Stroke::new(1.0, palette.divider))
        .inner_margin(Margin::symmetric(10, 10));

    Panel::left("cc_sidebar")
        .frame(frame)
        .default_size(226.0)
        .min_size(190.0)
        .show(ui, |ui| {
            render_brand_header(ui, catalog, palette);

            ScrollArea::vertical().show(ui, |ui| {
                section_kicker(ui, "Workspace", palette);
                nav_row(
                    ui,
                    NavRowSpec {
                        active: &state.nav,
                        target: NavSection::Dashboard,
                        icon: UiIcon::Dashboard,
                        label: catalog.tr("Dashboard"),
                        count: None,
                        alert: false,
                    },
                    palette,
                    &mut action,
                );
                nav_row(
                    ui,
                    NavRowSpec {
                        active: &state.nav,
                        target: NavSection::AllContacts,
                        icon: UiIcon::Users,
                        label: catalog.tr("All Contacts"),
                        count: Some(state.contacts.len()),
                        alert: false,
                    },
                    palette,
                    &mut action,
                );
                nav_row(
                    ui,
                    NavRowSpec {
                        active: &state.nav,
                        target: NavSection::SyncSources,
                        icon: UiIcon::Cloud,
                        label: catalog.tr("Sync Sources"),
                        count: Some(state.accounts.len()),
                        alert: false,
                    },
                    palette,
                    &mut action,
                );
                nav_row(
                    ui,
                    NavRowSpec {
                        active: &state.nav,
                        target: NavSection::Activity,
                        icon: UiIcon::Activity,
                        label: catalog.tr("Activity Log"),
                        count: None,
                        alert: false,
                    },
                    palette,
                    &mut action,
                );
                nav_row(
                    ui,
                    NavRowSpec {
                        active: &state.nav,
                        target: NavSection::Backups,
                        icon: UiIcon::Archive,
                        label: catalog.tr("Backups"),
                        count: Some(state.backups.len()),
                        alert: false,
                    },
                    palette,
                    &mut action,
                );
                nav_row(
                    ui,
                    NavRowSpec {
                        active: &state.nav,
                        target: NavSection::Trash,
                        icon: UiIcon::Trash,
                        label: "Trash (90d)",
                        count: Some(state.trash.len()),
                        alert: false,
                    },
                    palette,
                    &mut action,
                );

                ui.add_space(8.0);
                let div_rect = ui.allocate_space(Vec2::new(ui.available_width(), 1.0)).1;
                ui.painter()
                    .rect_filled(div_rect, CornerRadius::ZERO, palette.divider);
                ui.add_space(8.0);

                if collapsible_section_header(
                    ui,
                    "Smart Views",
                    &mut state.smart_views_collapsed,
                    Some(catalog.tr("+ New Filter")),
                    palette,
                ) {
                    action = Some(SidebarAction::OpenModal(ActiveModal::SmartFilterEditor));
                }
                if !state.smart_views_collapsed {
                    nav_row(
                        ui,
                        NavRowSpec {
                            active: &state.nav,
                            target: NavSection::Pinned,
                            icon: UiIcon::Pin,
                            label: catalog.tr("Pinned"),
                            count: Some(pinned_count),
                            alert: false,
                        },
                        palette,
                        &mut action,
                    );
                    nav_row(
                        ui,
                        NavRowSpec {
                            active: &state.nav,
                            target: NavSection::Duplicates,
                            icon: UiIcon::GitMerge,
                            label: catalog.tr("Duplicates"),
                            count: Some(state.duplicates.len()),
                            alert: true,
                        },
                        palette,
                        &mut action,
                    );
                    nav_row(
                        ui,
                        NavRowSpec {
                            active: &state.nav,
                            target: NavSection::MissingPhone,
                            icon: UiIcon::PhoneOff,
                            label: catalog.tr("Missing Phone"),
                            count: Some(missing_phone),
                            alert: false,
                        },
                        palette,
                        &mut action,
                    );
                    nav_row(
                        ui,
                        NavRowSpec {
                            active: &state.nav,
                            target: NavSection::MissingEmail,
                            icon: UiIcon::MailWarning,
                            label: catalog.tr("Missing Email"),
                            count: Some(missing_email),
                            alert: false,
                        },
                        palette,
                        &mut action,
                    );
                    nav_row(
                        ui,
                        NavRowSpec {
                            active: &state.nav,
                            target: NavSection::NoCompany,
                            icon: UiIcon::Building,
                            label: catalog.tr("No Company"),
                            count: Some(no_company),
                            alert: false,
                        },
                        palette,
                        &mut action,
                    );
                    render_custom_filters(ui, state, palette, &mut action);
                }

                render_sources_section(
                    ui,
                    state,
                    &sources,
                    single_source_count,
                    catalog,
                    palette,
                    &mut action,
                );
                render_groups_section(ui, state, catalog, palette, &mut action);
            });
        });

    action
}

fn render_sources_section(
    ui: &mut Ui,
    state: &mut UiState,
    sources: &BTreeMap<String, usize>,
    single_source_count: usize,
    catalog: &Catalog,
    palette: &ThemePalette,
    action: &mut Option<SidebarAction>,
) {
    ui.add_space(10.0);
    if collapsible_section_header(
        ui,
        catalog.tr("Sources"),
        &mut state.sources_collapsed,
        Some("Add Sync Source"),
        palette,
    ) {
        *action = Some(SidebarAction::OpenModal(ActiveModal::AddAccount));
    }
    if state.sources_collapsed {
        return;
    }
    for acc in &state.accounts {
        let src = &acc.id;
        let count = sources.get(src).copied().unwrap_or(0);
        let is_generic = matches!(
            acc.name.trim(),
            "Google Contacts" | "Microsoft 365" | "Apple iCloud"
        );
        let display_name = match acc.account_email.as_deref().map(str::trim) {
            Some(email) if !email.is_empty() && is_generic => email,
            _ => acc.name.as_str(),
        };
        let hover_text = match acc.account_email.as_deref().map(str::trim) {
            Some(email) if !email.is_empty() && !email.eq_ignore_ascii_case(acc.name.trim()) => {
                format!("{} ({email})", acc.name)
            }
            _ => acc.name.clone(),
        };
        let kind = acc.provider;
        let selected = state.nav == NavSection::Source(src.clone());

        let width = ui.available_width();
        let (rect, resp) = ui.allocate_exact_size(Vec2::new(width, 28.0), Sense::click());
        let bg = if selected {
            palette.raised
        } else if resp.hovered() {
            palette.hover
        } else {
            Color32::TRANSPARENT
        };
        let stroke = if selected {
            Stroke::new(1.0, palette.border)
        } else {
            Stroke::NONE
        };
        ui.painter().rect(
            rect,
            CornerRadius::same(7),
            bg,
            stroke,
            egui::StrokeKind::Inside,
        );

        let icon_rect = egui::Rect::from_center_size(
            egui::pos2(rect.left() + 16.0, rect.center().y),
            Vec2::splat(14.0),
        );
        paint_provider_icon_in_rect(ui, icon_rect, kind, palette);

        let count_text = count.to_string();
        let pill_w = (count_text.len() as f32 * 6.5 + 10.0).max(20.0);
        let pill_rect = egui::Rect::from_center_size(
            egui::pos2(rect.right() - 8.0 - pill_w * 0.5, rect.center().y),
            Vec2::new(pill_w, 17.0),
        );
        if selected {
            ui.painter()
                .rect_filled(pill_rect, CornerRadius::same(5), palette.control);
        }
        ui.painter().text(
            pill_rect.center(),
            Align2::CENTER_CENTER,
            &count_text,
            semibold_font(10.0),
            if selected {
                palette.text
            } else {
                palette.text_muted
            },
        );

        let text_rect = egui::Rect::from_min_max(
            egui::pos2(icon_rect.right() + 7.0, rect.top()),
            egui::pos2(
                (pill_rect.left() - 6.0).max(icon_rect.right() + 20.0),
                rect.bottom(),
            ),
        );
        let mut text_ui = ui.new_child(
            egui::UiBuilder::new()
                .max_rect(text_rect)
                .layout(egui::Layout::left_to_right(egui::Align::Center)),
        );
        text_ui.shrink_clip_rect(text_rect);
        let text_color = if selected || resp.hovered() {
            palette.text
        } else {
            palette.text_muted
        };
        text_ui.add(
            egui::Label::new(
                RichText::new(display_name)
                    .font(if selected {
                        semibold_font(12.5)
                    } else {
                        FontId::proportional(12.5)
                    })
                    .color(text_color),
            )
            .truncate()
            .selectable(false),
        );

        resp.widget_info(|| {
            egui::WidgetInfo::selected(
                egui::Role::Button,
                true,
                selected,
                format!("{display_name} ({count})"),
            )
        });
        if resp.on_hover_text(hover_text).clicked() {
            *action = Some(SidebarAction::Navigate(NavSection::Source(src.clone())));
        }
    }
    if !sources.is_empty() || single_source_count > 0 {
        nav_row(
            ui,
            NavRowSpec {
                active: &state.nav,
                target: NavSection::SingleSource,
                icon: UiIcon::Unlink,
                label: catalog.tr("Single-Source Only"),
                count: Some(single_source_count),
                alert: false,
            },
            palette,
            action,
        );
    }
}

fn deletable_nav_row(
    ui: &mut Ui,
    selected: bool,
    icon: UiIcon,
    label: &str,
    count: Option<usize>,
    delete_tooltip: &str,
    palette: &ThemePalette,
) -> (bool, bool) {
    let width = ui.available_width();
    let (rect, resp) = ui.allocate_exact_size(Vec2::new(width, 28.0), Sense::click());
    let hovered = ui.rect_contains_pointer(rect);
    let bg = if selected {
        palette.raised
    } else if hovered {
        palette.hover
    } else {
        Color32::TRANSPARENT
    };
    let stroke = if selected {
        Stroke::new(1.0, palette.border)
    } else {
        Stroke::NONE
    };
    ui.painter().rect(
        rect,
        CornerRadius::same(7),
        bg,
        stroke,
        egui::StrokeKind::Inside,
    );

    let mut right_edge = rect.right() - 8.0;
    let mut deleted = false;
    if hovered || selected {
        let del_rect = egui::Rect::from_center_size(
            egui::pos2(right_edge - 8.0, rect.center().y),
            Vec2::splat(16.0),
        );
        let del_id = ui.scope_id().with(("cc_nav_del", label));
        let del_resp = ui
            .interact(del_rect, del_id, Sense::click())
            .on_hover_text(delete_tooltip);
        ui.painter().text(
            del_rect.center(),
            Align2::CENTER_CENTER,
            "×",
            semibold_font(12.0),
            if del_resp.hovered() {
                palette.bad
            } else {
                palette.text_muted
            },
        );
        if del_resp.clicked() {
            deleted = true;
        }
        right_edge = del_rect.left() - 4.0;
    }

    if let Some(n) = count {
        let count_text = n.to_string();
        let pill_w = (count_text.len() as f32 * 6.5 + 10.0).max(20.0);
        let pill_rect = egui::Rect::from_center_size(
            egui::pos2(right_edge - pill_w * 0.5, rect.center().y),
            Vec2::new(pill_w, 17.0),
        );
        if selected {
            ui.painter()
                .rect_filled(pill_rect, CornerRadius::same(5), palette.control);
        }
        ui.painter().text(
            pill_rect.center(),
            Align2::CENTER_CENTER,
            &count_text,
            semibold_font(10.0),
            if selected {
                palette.text
            } else {
                palette.text_muted
            },
        );
        right_edge = pill_rect.left() - 6.0;
    }

    let icon_color = if selected {
        palette.accent_text
    } else if hovered {
        palette.text
    } else {
        palette.text_muted
    };
    let icon_rect = egui::Rect::from_center_size(
        egui::pos2(rect.left() + 16.0, rect.center().y),
        Vec2::splat(14.0),
    );
    paint_ui_icon_in_rect(ui, icon_rect, icon, icon_color);

    let text_rect = egui::Rect::from_min_max(
        egui::pos2(icon_rect.right() + 7.0, rect.top()),
        egui::pos2(right_edge.max(icon_rect.right() + 24.0), rect.bottom()),
    );
    let mut text_ui = ui.new_child(
        egui::UiBuilder::new()
            .max_rect(text_rect)
            .layout(egui::Layout::left_to_right(egui::Align::Center)),
    );
    text_ui.shrink_clip_rect(text_rect);
    let text_color = if selected || hovered {
        palette.text
    } else {
        palette.text_muted
    };
    text_ui.add(
        egui::Label::new(
            RichText::new(label)
                .font(if selected {
                    semibold_font(12.5)
                } else {
                    FontId::proportional(12.5)
                })
                .color(text_color),
        )
        .truncate()
        .selectable(false),
    );

    let a11y = match count {
        Some(n) => format!("{label} ({n})"),
        None => label.to_owned(),
    };
    resp.widget_info(|| egui::WidgetInfo::selected(egui::Role::Button, true, selected, &a11y));

    (resp.clicked() && !deleted, deleted)
}

fn render_custom_filters(
    ui: &mut Ui,
    state: &UiState,
    palette: &ThemePalette,
    action: &mut Option<SidebarAction>,
) {
    for filter in &state.smart_filters {
        let selected = state.nav == NavSection::SmartFilter(filter.id.clone());
        let (clicked, deleted) = deletable_nav_row(
            ui,
            selected,
            UiIcon::Bookmark,
            &filter.name,
            None,
            &format!("Delete filter {}", filter.name),
            palette,
        );
        if deleted {
            *action = Some(SidebarAction::OpenModal(ActiveModal::Confirm(
                ConfirmAction::DeleteSmartFilter {
                    id: filter.id.clone(),
                    name: filter.name.clone(),
                },
            )));
        } else if clicked {
            *action = Some(SidebarAction::Navigate(NavSection::SmartFilter(
                filter.id.clone(),
            )));
        }
    }
}

fn render_groups_section(
    ui: &mut Ui,
    state: &mut UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    action: &mut Option<SidebarAction>,
) {
    ui.add_space(10.0);
    if collapsible_section_header(
        ui,
        catalog.tr("Groups & Lists"),
        &mut state.groups_collapsed,
        Some(catalog.tr("+ New Group")),
        palette,
    ) {
        *action = Some(SidebarAction::OpenModal(ActiveModal::CreateGroup));
    }
    if state.groups_collapsed {
        return;
    }
    for group in &state.groups {
        let selected = state.nav == NavSection::Group(group.id);
        let (clicked, deleted) = deletable_nav_row(
            ui,
            selected,
            UiIcon::Folder,
            &group.name,
            Some(group.members.len()),
            &format!("Delete group {}", group.name),
            palette,
        );
        if deleted {
            *action = Some(SidebarAction::OpenModal(ActiveModal::Confirm(
                ConfirmAction::DeleteGroup {
                    id: group.id,
                    name: group.name.clone(),
                },
            )));
        } else if clicked {
            *action = Some(SidebarAction::Navigate(NavSection::Group(group.id)));
        }
    }
}
