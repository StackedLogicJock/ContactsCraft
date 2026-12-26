//! Toolbar, A–Z jump bar, columns picker, and virtualized sortable/resizable contact table.

use std::collections::HashMap;

use contactscraft_core::CanonicalContact;
use contactscraft_engine::{Command, ExportFormat};
use egui::{ComboBox, CursorIcon, RichText, ScrollArea, Sense, TextEdit, Ui, Vec2};
use uuid::Uuid;

use crate::i18n::Catalog;
use crate::state::{
    ALL_COLUMNS, ActiveModal, ColumnId, ContactDraft, HostAction, NavSection, SortColumn, SortDir,
    UiState, format_contact_name,
};
use crate::theme::{NameFormat, RowDensity, ThemeMode, ThemePalette};

/// Output emitted by the contact table / toolbar each frame.
#[derive(Default)]
pub struct TableOutput {
    pub commands: Vec<Command>,
    pub host_actions: Vec<HostAction>,
    pub open_modal: Option<ActiveModal>,
    pub open_inspector: Option<ContactDraft>,
}

/// Filter and sort contacts according to active navigation, search, A–Z jump bar, and sort order.
#[must_use]
pub fn filtered_contacts(state: &UiState) -> Vec<&CanonicalContact> {
    let query = state.search_query.trim().to_ascii_lowercase();
    let mut rows: Vec<&CanonicalContact> = state
        .contacts
        .iter()
        .filter(|c| match &state.nav {
            NavSection::Pinned => c.pinned,
            NavSection::Group(gid) => c.groups.contains(gid),
            NavSection::SmartFilter(_) => state
                .filter_match_ids
                .as_ref()
                .is_none_or(|set| set.contains(&c.id)),
            _ => true,
        })
        .filter(|c| {
            if query.is_empty() {
                return true;
            }
            let hay = format!(
                "{} {} {} {} {}",
                c.first_name,
                c.last_name,
                c.company.as_deref().unwrap_or(""),
                c.title.as_deref().unwrap_or(""),
                c.emails
                    .iter()
                    .map(|e| e.email.as_str())
                    .collect::<Vec<_>>()
                    .join(" ")
            )
            .to_ascii_lowercase();
            hay.contains(&query)
        })
        .filter(|c| {
            let Some(letter) = state.letter_filter else {
                return true;
            };
            let display = format_contact_name(c, state.name_format);
            let first = display
                .chars()
                .next()
                .map(|ch| ch.to_ascii_uppercase())
                .unwrap_or('#');
            if letter == '#' {
                !first.is_ascii_alphabetic()
            } else {
                first == letter
            }
        })
        .collect();

    rows.sort_by(|a, b| {
        let ord = match state.sort_column {
            SortColumn::Name => format_contact_name(a, state.name_format)
                .to_ascii_lowercase()
                .cmp(&format_contact_name(b, state.name_format).to_ascii_lowercase()),
            SortColumn::Company => a
                .company
                .as_deref()
                .unwrap_or("")
                .to_ascii_lowercase()
                .cmp(&b.company.as_deref().unwrap_or("").to_ascii_lowercase()),
            SortColumn::Updated => a.updated_at.cmp(&b.updated_at),
        };
        match state.sort_dir {
            SortDir::Asc => ord,
            SortDir::Desc => ord.reverse(),
        }
    });
    rows
}

/// Render the top toolbar, A–Z jump bar, and sortable/resizable contact table.
pub fn render_contacts_view(
    ui: &mut Ui,
    state: &mut UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
) -> TableOutput {
    let mut out = TableOutput::default();
    render_toolbar(ui, state, catalog, palette, &mut out);
    ui.add_space(4.0);
    render_az_bar(ui, state);
    ui.separator();

    render_header_row(ui, state, palette);
    ui.separator();

    let rows: Vec<CanonicalContact> = filtered_contacts(state).into_iter().cloned().collect();
    let group_names: HashMap<Uuid, String> = state
        .groups
        .iter()
        .map(|g| (g.id, g.name.clone()))
        .collect();

    let row_height = state.density.row_height();
    let total_rows = rows.len();
    if total_rows == 0 {
        ui.add_space(24.0);
        ui.centered_and_justified(|ui| {
            ui.label(
                RichText::new("No contacts match the current filter.").color(palette.text_muted),
            );
        });
        return out;
    }

    ScrollArea::vertical()
        .auto_shrink([false, false])
        .show_rows(ui, row_height, total_rows, |ui, range| {
            for idx in range {
                let contact = &rows[idx];
                render_data_row(ui, state, contact, &group_names, palette, &mut out);
            }
        });

    out
}

fn render_toolbar(
    ui: &mut Ui,
    state: &mut UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut TableOutput,
) {
    ui.horizontal_wrapped(|ui| {
        let search_resp = ui.add(
            TextEdit::singleline(&mut state.search_query)
                .id(egui::Id::unique("cc_search_input"))
                .hint_text(catalog.tr("Search contacts..."))
                .desired_width(190.0),
        );
        if state.focus_search {
            search_resp.request_focus();
            state.focus_search = false;
        }

        if ui.button(catalog.tr("+ New")).clicked() {
            out.open_inspector = Some(ContactDraft::new_empty());
        }
        if ui.button(catalog.tr("Smart Fill")).clicked() {
            out.open_modal = Some(ActiveModal::SmartFill);
        }
        let bulk_enabled = !state.selected_ids.is_empty();
        if ui
            .add_enabled(bulk_enabled, egui::Button::new(catalog.tr("Bulk Edit")))
            .clicked()
        {
            out.open_modal = Some(ActiveModal::BulkEdit);
        }
        if ui.button(catalog.tr("Merge & Fix")).clicked() {
            out.open_modal = Some(ActiveModal::MergeAndFix);
        }

        if ui.button(catalog.tr("Import")).clicked() {
            out.host_actions.push(HostAction::PickImportFile);
        }
        ui.menu_button(catalog.tr("Export"), |ui| {
            if ui.button("Export vCard (.vcf)").clicked() {
                out.host_actions
                    .push(HostAction::PickExportFile(ExportFormat::Vcf));
                ui.close();
            }
            if ui.button("Export CSV (.csv)").clicked() {
                out.host_actions
                    .push(HostAction::PickExportFile(ExportFormat::Csv));
                ui.close();
            }
        });

        ui.separator();

        if ui
            .button(catalog.tr(state.density.label()))
            .on_hover_text("Toggle row spacing")
            .clicked()
        {
            state.density = match state.density {
                RowDensity::Comfy => RowDensity::Compact,
                RowDensity::Compact => RowDensity::Comfy,
            };
        }
        if ui
            .button(catalog.tr(state.name_format.label()))
            .on_hover_text("Toggle name format")
            .clicked()
        {
            state.name_format = match state.name_format {
                NameFormat::FirstLast => NameFormat::LastFirst,
                NameFormat::LastFirst => NameFormat::FirstLast,
            };
        }

        ComboBox::from_id_salt("toolbar_theme")
            .width(68.0)
            .selected_text(catalog.tr(state.theme_mode.label()))
            .show_ui(ui, |ui| {
                ui.selectable_value(&mut state.theme_mode, ThemeMode::Auto, catalog.tr("Auto"));
                ui.selectable_value(&mut state.theme_mode, ThemeMode::Light, catalog.tr("Light"));
                ui.selectable_value(&mut state.theme_mode, ThemeMode::Dark, catalog.tr("Dark"));
            });

        ui.menu_button(catalog.tr("Columns"), |ui| {
            for &col in ALL_COLUMNS {
                if col == ColumnId::Name {
                    let mut locked = true;
                    ui.add_enabled(false, egui::Checkbox::new(&mut locked, col.label()));
                    continue;
                }
                let mut visible = state.visible_columns.contains(&col);
                if ui.checkbox(&mut visible, col.label()).changed() {
                    if visible {
                        state.visible_columns.push(col);
                        state
                            .visible_columns
                            .sort_by_key(|c| ALL_COLUMNS.iter().position(|x| x == c));
                    } else {
                        state.visible_columns.retain(|c| *c != col);
                    }
                }
            }
        });

        let pending_label = format!("{} ({})", catalog.tr("Dry-Run"), state.dry_run.total);
        if ui
            .button(
                RichText::new(pending_label).color(if state.dry_run.total > 0 {
                    palette.warn
                } else {
                    palette.text
                }),
            )
            .clicked()
        {
            out.open_modal = Some(ActiveModal::DryRunPreview);
        }
        if ui.button(catalog.tr("Sync Now")).clicked() {
            out.host_actions.push(HostAction::TriggerSync {
                provider: None,
                force: false,
            });
        }
    });
}

fn render_az_bar(ui: &mut Ui, state: &mut UiState) {
    ui.horizontal_wrapped(|ui| {
        if ui
            .selectable_label(state.letter_filter.is_none(), "All")
            .clicked()
        {
            state.letter_filter = None;
        }
        for ch in 'A'..='Z' {
            if ui
                .selectable_label(state.letter_filter == Some(ch), ch.to_string())
                .clicked()
            {
                state.letter_filter = Some(ch);
            }
        }
        if ui
            .selectable_label(state.letter_filter == Some('#'), "#")
            .clicked()
        {
            state.letter_filter = Some('#');
        }
    });
}

fn render_header_row(ui: &mut Ui, state: &mut UiState, palette: &ThemePalette) {
    let visible = state.visible_columns.clone();
    ui.horizontal(|ui| {
        ui.add_space(28.0);
        for col in visible {
            let width = state
                .column_widths
                .get(&col)
                .copied()
                .unwrap_or_else(|| col.default_width());
            let sort_target = match col {
                ColumnId::Name => Some(SortColumn::Name),
                ColumnId::Company => Some(SortColumn::Company),
                ColumnId::Updated => Some(SortColumn::Updated),
                _ => None,
            };
            let arrow = match (sort_target, state.sort_column, state.sort_dir) {
                (Some(t), active, SortDir::Asc) if t == active => " ▲",
                (Some(t), active, SortDir::Desc) if t == active => " ▼",
                _ => "",
            };
            let text = RichText::new(format!("{}{arrow}", col.label()))
                .strong()
                .color(palette.text_muted);
            let resp = ui.add_sized([width, 22.0], egui::Button::new(text).frame(false));
            if resp.clicked()
                && let Some(target) = sort_target
            {
                if state.sort_column == target {
                    state.sort_dir = match state.sort_dir {
                        SortDir::Asc => SortDir::Desc,
                        SortDir::Desc => SortDir::Asc,
                    };
                } else {
                    state.sort_column = target;
                    state.sort_dir = SortDir::Asc;
                }
            }

            // Draggable column-resize handle.
            let (handle_rect, handle_resp) =
                ui.allocate_exact_size(Vec2::new(6.0, 22.0), Sense::drag());
            if handle_resp.hovered() || handle_resp.dragged() {
                ui.ctx().set_cursor_icon(CursorIcon::ResizeHorizontal);
            }
            if handle_resp.dragged() {
                let next = (width + handle_resp.drag_delta().x).clamp(70.0, 460.0);
                state.column_widths.insert(col, next);
            }
            ui.painter().vline(
                handle_rect.center().x,
                handle_rect.y_range(),
                egui::Stroke::new(1.0, palette.divider),
            );
        }
    });
}

fn cell_text(
    contact: &CanonicalContact,
    col: ColumnId,
    name_format: NameFormat,
    group_names: &HashMap<Uuid, String>,
) -> String {
    match col {
        ColumnId::Name => format_contact_name(contact, name_format),
        ColumnId::Company => contact.company.clone().unwrap_or_default(),
        ColumnId::Email => contact
            .emails
            .first()
            .map(|e| e.email.clone())
            .unwrap_or_default(),
        ColumnId::Phone => contact
            .phones
            .first()
            .map(|p| p.number.clone())
            .unwrap_or_default(),
        ColumnId::Groups => contact
            .groups
            .iter()
            .filter_map(|id| group_names.get(id).map(String::as_str))
            .collect::<Vec<_>>()
            .join(", "),
        ColumnId::City => contact
            .addresses
            .first()
            .and_then(|a| a.city.clone())
            .unwrap_or_default(),
        ColumnId::Region => contact
            .addresses
            .first()
            .and_then(|a| a.state.clone())
            .unwrap_or_default(),
        ColumnId::Country => contact
            .addresses
            .first()
            .and_then(|a| a.country.clone())
            .unwrap_or_default(),
        ColumnId::Address => contact
            .addresses
            .first()
            .and_then(|a| a.formatted.clone())
            .unwrap_or_default(),
        ColumnId::Title => contact.title.clone().unwrap_or_default(),
        ColumnId::Birthday => contact.birthday.clone().unwrap_or_default(),
        ColumnId::Notes => contact
            .notes
            .as_deref()
            .unwrap_or("")
            .lines()
            .next()
            .unwrap_or("")
            .to_owned(),
        ColumnId::Updated => contact
            .updated_at
            .map(|dt| dt.format("%Y-%m-%d").to_string())
            .unwrap_or_default(),
        ColumnId::Sources => {
            let mut src: Vec<&str> = contact.links.keys().map(String::as_str).collect();
            for s in contact.source_accounts.keys() {
                if !src.contains(&s.as_str()) {
                    src.push(s.as_str());
                }
            }
            src.join(", ")
        }
    }
}

fn render_data_row(
    ui: &mut Ui,
    state: &mut UiState,
    contact: &CanonicalContact,
    group_names: &HashMap<Uuid, String>,
    palette: &ThemePalette,
    out: &mut TableOutput,
) {
    let row_h = state.density.row_height();
    let is_selected = state.selected_ids.contains(&contact.id);
    let mut checked = is_selected;

    ui.horizontal(|ui| {
        if ui.checkbox(&mut checked, "").changed() {
            if checked {
                state.selected_ids.insert(contact.id);
            } else {
                state.selected_ids.remove(&contact.id);
            }
        }

        for &col in &state.visible_columns {
            let width = state
                .column_widths
                .get(&col)
                .copied()
                .unwrap_or_else(|| col.default_width());
            let val = cell_text(contact, col, state.name_format, group_names);
            let resp = ui
                .allocate_ui(Vec2::new(width + 6.0, row_h), |ui| {
                    ui.vertical(|ui| {
                        let pin = if col == ColumnId::Name && contact.pinned {
                            "★ "
                        } else {
                            ""
                        };
                        ui.label(RichText::new(format!("{pin}{val}")).color(palette.text));
                        if col == ColumnId::Name && state.density == RowDensity::Comfy {
                            let subtitle = [
                                contact.title.as_deref().unwrap_or(""),
                                contact.company.as_deref().unwrap_or(""),
                            ]
                            .into_iter()
                            .filter(|s| !s.is_empty())
                            .collect::<Vec<_>>()
                            .join(" · ");
                            if !subtitle.is_empty() {
                                ui.label(RichText::new(subtitle).small().color(palette.text_muted));
                            }
                        }
                    });
                })
                .response;
            if resp.interact(Sense::click()).clicked() {
                out.open_inspector = Some(ContactDraft::from_contact(contact));
            }
        }
    });
    ui.separator();
}
