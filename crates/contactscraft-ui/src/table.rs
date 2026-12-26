//! Toolbar, A–Z jump bar, per-column filter popovers, active filters bar, selection bar,
//! inline cell editing, quick pin toggle, avatars, and virtualized sortable/resizable contact table.

use std::collections::HashMap;

use contactscraft_core::{
    AddressEntry, CanonicalContact, EmailEntry, MatchMode, PhoneEntry, SmartFilterField,
    SmartFilterOperator, SmartFilterRule,
};
use contactscraft_engine::{Command, ExportFormat};
use egui::{ComboBox, CursorIcon, RichText, ScrollArea, Sense, TextEdit, Ui, Vec2};
use uuid::Uuid;

use crate::avatar::{AvatarCache, paint_avatar};
use crate::i18n::Catalog;
use crate::sidebar::contact_source_keys;
use crate::state::{
    ALL_COLUMNS, ActiveModal, ColumnFilterMode, ColumnId, ContactDraft, HostAction,
    InlineEditState, NavSection, SortColumn, SortDir, UiState, format_contact_name,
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

fn matches_nav(c: &CanonicalContact, state: &UiState) -> bool {
    match &state.nav {
        NavSection::Pinned => c.pinned,
        NavSection::MissingPhone => c.phones.is_empty(),
        NavSection::MissingEmail => c.emails.is_empty(),
        NavSection::NoCompany => c.company.as_deref().is_none_or(|s| s.trim().is_empty()),
        NavSection::Source(src) => c.links.contains_key(src) || c.source_accounts.contains_key(src),
        NavSection::SingleSource => contact_source_keys(c).len() <= 1,
        NavSection::Group(gid) => c.groups.contains(gid),
        NavSection::SmartFilter(_) => state
            .filter_match_ids
            .as_ref()
            .is_none_or(|set| set.contains(&c.id)),
        _ => true,
    }
}

fn matches_search(c: &CanonicalContact, query: &str) -> bool {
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
    hay.contains(query)
}

fn matches_letter(c: &CanonicalContact, letter: Option<char>, name_format: NameFormat) -> bool {
    let Some(letter) = letter else {
        return true;
    };
    let display = format_contact_name(c, name_format);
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
}

fn matches_column_filters(
    c: &CanonicalContact,
    state: &UiState,
    group_names: &HashMap<Uuid, String>,
) -> bool {
    for (&col, mode) in &state.column_filters {
        let val = cell_text(c, col, state.name_format, group_names);
        let ok = match mode {
            ColumnFilterMode::Present => !val.trim().is_empty(),
            ColumnFilterMode::Missing => val.trim().is_empty(),
            ColumnFilterMode::Contains(needle) => {
                let n = needle.trim().to_ascii_lowercase();
                n.is_empty() || val.to_ascii_lowercase().contains(&n)
            }
        };
        if !ok {
            return false;
        }
    }
    true
}

/// Filter and sort contacts according to active navigation, search, A–Z bar, column filters, and sort order.
#[must_use]
pub fn filtered_contacts(state: &UiState) -> Vec<&CanonicalContact> {
    let query = state.search_query.trim().to_ascii_lowercase();
    let group_names: HashMap<Uuid, String> = if state.column_filters.contains_key(&ColumnId::Groups)
    {
        state
            .groups
            .iter()
            .map(|g| (g.id, g.name.clone()))
            .collect()
    } else {
        HashMap::new()
    };

    let mut rows: Vec<&CanonicalContact> = state
        .contacts
        .iter()
        .filter(|c| matches_nav(c, state))
        .filter(|c| matches_search(c, &query))
        .filter(|c| matches_letter(c, state.letter_filter, state.name_format))
        .filter(|c| matches_column_filters(c, state, &group_names))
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

/// Context passed into contact table rendering to keep function signatures concise.
pub struct TableCtx<'a> {
    pub avatar_cache: &'a mut AvatarCache,
    pub catalog: &'a Catalog,
    pub palette: &'a ThemePalette,
}

/// Render the top toolbar, A–Z jump bar, active filters, selection bar, and contact table.
pub fn render_contacts_view(
    ui: &mut Ui,
    state: &mut UiState,
    table_ctx: &mut TableCtx<'_>,
) -> TableOutput {
    let mut out = TableOutput::default();
    render_toolbar(ui, state, table_ctx.catalog, table_ctx.palette, &mut out);
    ui.add_space(4.0);
    render_az_bar(ui, state);

    if has_active_filters(state) {
        ui.add_space(2.0);
        render_active_filters_bar(ui, state, table_ctx.catalog, table_ctx.palette, &mut out);
    }
    if !state.selected_ids.is_empty() {
        ui.add_space(2.0);
        render_selection_bar(ui, state, table_ctx.catalog, table_ctx.palette, &mut out);
    }

    ui.separator();
    render_header_row(ui, state, table_ctx.palette);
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
                RichText::new("No contacts match the current filter.")
                    .color(table_ctx.palette.text_muted),
            );
        });
        return out;
    }

    let ctx = ui.ctx().clone();
    ScrollArea::vertical()
        .auto_shrink([false, false])
        .show_rows(ui, row_height, total_rows, |ui, range| {
            for idx in range {
                let contact = &rows[idx];
                render_data_row(ui, &ctx, state, contact, &group_names, table_ctx, &mut out);
            }
        });

    out
}

fn has_active_filters(state: &UiState) -> bool {
    !state.column_filters.is_empty()
        || !state.search_query.trim().is_empty()
        || state.letter_filter.is_some()
}

fn column_to_smart_field(col: ColumnId) -> SmartFilterField {
    match col {
        ColumnId::Name => SmartFilterField::Name,
        ColumnId::Company => SmartFilterField::Company,
        ColumnId::Email => SmartFilterField::Email,
        ColumnId::Phone => SmartFilterField::Phone,
        ColumnId::Groups => SmartFilterField::Group,
        ColumnId::City => SmartFilterField::City,
        ColumnId::Region => SmartFilterField::Region,
        ColumnId::Country => SmartFilterField::Country,
        ColumnId::Address => SmartFilterField::Address,
        ColumnId::Title => SmartFilterField::Title,
        ColumnId::Birthday => SmartFilterField::Birthday,
        ColumnId::Notes => SmartFilterField::Notes,
        ColumnId::Updated => SmartFilterField::Updated,
        ColumnId::Sources => SmartFilterField::Provider,
    }
}

fn render_active_filters_bar(
    ui: &mut Ui,
    state: &mut UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut TableOutput,
) {
    ui.horizontal_wrapped(|ui| {
        ui.label(RichText::new("Filters:").small().color(palette.text_muted));
        if !state.search_query.trim().is_empty() {
            let label = format!("Search: {} ×", state.search_query.trim());
            if ui.small_button(label).clicked() {
                state.search_query.clear();
            }
        }
        if let Some(letter) = state.letter_filter
            && ui.small_button(format!("Letter: {letter} ×")).clicked()
        {
            state.letter_filter = None;
        }
        let mut remove_col = None;
        for (&col, mode) in &state.column_filters {
            let desc = match mode {
                ColumnFilterMode::Present => "Present".to_owned(),
                ColumnFilterMode::Missing => "Missing".to_owned(),
                ColumnFilterMode::Contains(s) => format!("~\"{s}\""),
            };
            if ui
                .small_button(format!("{}: {desc} ×", col.label()))
                .clicked()
            {
                remove_col = Some(col);
            }
        }
        if let Some(col) = remove_col {
            state.column_filters.remove(&col);
        }
        if ui.small_button(catalog.tr("Clear All")).clicked() {
            state.search_query.clear();
            state.letter_filter = None;
            state.column_filters.clear();
        }
        if !state.column_filters.is_empty()
            && ui
                .small_button(catalog.tr("Save as Smart Filter"))
                .clicked()
        {
            let rules = state
                .column_filters
                .iter()
                .map(|(&col, mode)| {
                    let (operator, value) = match mode {
                        ColumnFilterMode::Present => {
                            (SmartFilterOperator::IsNotEmpty, String::new())
                        }
                        ColumnFilterMode::Missing => (SmartFilterOperator::IsEmpty, String::new()),
                        ColumnFilterMode::Contains(s) => (SmartFilterOperator::Contains, s.clone()),
                    };
                    SmartFilterRule {
                        field: column_to_smart_field(col),
                        operator,
                        value,
                    }
                })
                .collect();
            state.smart_filter_draft = crate::state::SmartFilterDraft {
                name: String::new(),
                match_mode: MatchMode::All,
                rules,
            };
            out.open_modal = Some(ActiveModal::SmartFilterEditor);
        }
    });
}

fn render_selection_bar(
    ui: &mut Ui,
    state: &mut UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut TableOutput,
) {
    let count = state.selected_ids.len();
    ui.horizontal_wrapped(|ui| {
        ui.label(
            RichText::new(format!("{count} selected"))
                .strong()
                .color(palette.accent_text),
        );
        if ui.button(catalog.tr("Bulk Edit")).clicked() {
            out.open_modal = Some(ActiveModal::BulkEdit);
        }
        if ui
            .add_enabled(count >= 2, egui::Button::new(catalog.tr("Merge Selected")))
            .clicked()
        {
            let ids: Vec<Uuid> = state.selected_ids.iter().copied().collect();
            out.commands.push(Command::MergeContacts {
                contact_ids: ids,
                primary_id: None,
                overrides: None,
            });
            state.selected_ids.clear();
        }
        if ui.button(catalog.tr("Delete Selected")).clicked() {
            let ids: Vec<Uuid> = state.selected_ids.iter().copied().collect();
            out.commands.push(Command::BulkDeleteContacts {
                contact_ids: ids,
                force: false,
            });
            state.selected_ids.clear();
        }
        if ui.small_button(catalog.tr("Clear Selection")).clicked() {
            state.selected_ids.clear();
        }
    });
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
            let filter_active = state.column_filters.contains_key(&col);
            let title_width = (width - 24.0).max(46.0);

            ui.allocate_ui(Vec2::new(width, 22.0), |ui| {
                ui.horizontal(|ui| {
                    let text = RichText::new(format!("{}{arrow}", col.label()))
                        .strong()
                        .color(palette.text_muted);
                    let resp =
                        ui.add_sized([title_width, 20.0], egui::Button::new(text).frame(false));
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

                    let filter_glyph = if filter_active { "▼" } else { "▽" };
                    let filter_color = if filter_active {
                        palette.accent_text
                    } else {
                        palette.text_muted
                    };
                    ui.menu_button(
                        RichText::new(filter_glyph).small().color(filter_color),
                        |ui| {
                            render_column_filter_menu(ui, state, col);
                        },
                    )
                    .response
                    .on_hover_text(format!("Filter {}", col.label()));
                });
            });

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

fn render_column_filter_menu(ui: &mut Ui, state: &mut UiState, col: ColumnId) {
    if ui.button("Any (clear)").clicked() {
        state.column_filters.remove(&col);
        ui.close();
    }
    if ui.button("Is Present").clicked() {
        state.column_filters.insert(col, ColumnFilterMode::Present);
        ui.close();
    }
    if ui.button("Is Missing").clicked() {
        state.column_filters.insert(col, ColumnFilterMode::Missing);
        ui.close();
    }
    ui.separator();
    ui.label("Contains:");
    let mut contains = match state.column_filters.get(&col) {
        Some(ColumnFilterMode::Contains(s)) => s.clone(),
        _ => String::new(),
    };
    if ui
        .add(TextEdit::singleline(&mut contains).desired_width(140.0))
        .changed()
    {
        if contains.trim().is_empty() {
            state.column_filters.remove(&col);
        } else {
            state
                .column_filters
                .insert(col, ColumnFilterMode::Contains(contains));
        }
    }
}

fn is_inline_editable(col: ColumnId) -> bool {
    matches!(
        col,
        ColumnId::Name
            | ColumnId::Company
            | ColumnId::Title
            | ColumnId::Email
            | ColumnId::Phone
            | ColumnId::City
    )
}

fn apply_inline_edit(
    contact: &CanonicalContact,
    col: ColumnId,
    value: &str,
    name_format: NameFormat,
) -> CanonicalContact {
    let mut next = contact.clone();
    let trimmed = value.trim();
    match col {
        ColumnId::Name => match name_format {
            NameFormat::LastFirst if trimmed.contains(',') => {
                let (last, first) = trimmed.split_once(',').unwrap_or((trimmed, ""));
                next.last_name = last.trim().to_owned();
                next.first_name = first.trim().to_owned();
            }
            _ => {
                let mut parts = trimmed.split_whitespace();
                next.first_name = parts.next().unwrap_or("").to_owned();
                next.last_name = parts.collect::<Vec<_>>().join(" ");
            }
        },
        ColumnId::Company => {
            next.company = (!trimmed.is_empty()).then(|| trimmed.to_owned());
        }
        ColumnId::Title => {
            next.title = (!trimmed.is_empty()).then(|| trimmed.to_owned());
        }
        ColumnId::Email => {
            if trimmed.is_empty() {
                if !next.emails.is_empty() {
                    next.emails.remove(0);
                }
            } else if let Some(first) = next.emails.first_mut() {
                first.email = trimmed.to_owned();
            } else {
                next.emails.push(EmailEntry {
                    label: "Work".to_owned(),
                    email: trimmed.to_owned(),
                });
            }
        }
        ColumnId::Phone => {
            if trimmed.is_empty() {
                if !next.phones.is_empty() {
                    next.phones.remove(0);
                }
            } else if let Some(first) = next.phones.first_mut() {
                first.number = trimmed.to_owned();
            } else {
                next.phones.push(PhoneEntry {
                    label: "Mobile".to_owned(),
                    number: trimmed.to_owned(),
                    country_code: None,
                });
            }
        }
        ColumnId::City => {
            if let Some(first) = next.addresses.first_mut() {
                first.city = (!trimmed.is_empty()).then(|| trimmed.to_owned());
            } else if !trimmed.is_empty() {
                next.addresses.push(AddressEntry {
                    label: "Work".to_owned(),
                    street: None,
                    city: Some(trimmed.to_owned()),
                    state: None,
                    zip: None,
                    country: None,
                    formatted: Some(trimmed.to_owned()),
                });
            }
        }
        _ => {}
    }
    next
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
    ctx: &egui::Context,
    state: &mut UiState,
    contact: &CanonicalContact,
    group_names: &HashMap<Uuid, String>,
    table_ctx: &mut TableCtx<'_>,
    out: &mut TableOutput,
) {
    let row_h = state.density.row_height();
    let palette = table_ctx.palette;
    let is_focused = state.focused_contact_id == Some(contact.id);
    let mut checked = state.selected_ids.contains(&contact.id);
    let visible_cols = state.visible_columns.clone();
    let display_name = format_contact_name(contact, state.name_format);

    let frame = if is_focused {
        egui::Frame::NONE.fill(palette.raised)
    } else {
        egui::Frame::NONE
    };
    frame.show(ui, |ui| {
        ui.horizontal(|ui| {
            let cb_resp = ui
                .checkbox(&mut checked, "")
                .on_hover_text(format!("Select {display_name}"));
            if cb_resp.changed() {
                if checked {
                    state.selected_ids.insert(contact.id);
                } else {
                    state.selected_ids.remove(&contact.id);
                }
            }

            for col in visible_cols {
                let width = state
                    .column_widths
                    .get(&col)
                    .copied()
                    .unwrap_or_else(|| col.default_width());
                let val = cell_text(contact, col, state.name_format, group_names);
                let cell = CellSpec {
                    ctx,
                    contact,
                    col,
                    val: &val,
                    width,
                    row_h,
                };
                render_cell(ui, state, &cell, table_ctx, out);
            }
        });
    });
    ui.separator();
}

struct CellSpec<'a> {
    ctx: &'a egui::Context,
    contact: &'a CanonicalContact,
    col: ColumnId,
    val: &'a str,
    width: f32,
    row_h: f32,
}

fn render_cell(
    ui: &mut Ui,
    state: &mut UiState,
    cell: &CellSpec<'_>,
    table_ctx: &mut TableCtx<'_>,
    out: &mut TableOutput,
) {
    let ctx = cell.ctx;
    let contact = cell.contact;
    let col = cell.col;
    let val = cell.val;
    let width = cell.width;
    let row_h = cell.row_h;
    let palette = table_ctx.palette;
    let editing_this = state
        .inline_edit
        .as_ref()
        .is_some_and(|e| e.contact_id == contact.id && e.column == col);

    if editing_this {
        if let Some(ref mut edit) = state.inline_edit {
            let te = ui.add_sized(
                [width, 22.0],
                TextEdit::singleline(&mut edit.value).id(egui::Id::unique("cc_inline_edit")),
            );
            if edit.focus_requested {
                te.request_focus();
                edit.focus_requested = false;
            }
            let pressed_enter = ctx.input(|i| i.key_pressed(egui::Key::Enter));
            let pressed_escape = ctx.input(|i| i.key_pressed(egui::Key::Escape));
            if pressed_escape {
                state.inline_edit = None;
            } else if pressed_enter || te.lost_focus() {
                let updated = apply_inline_edit(contact, col, &edit.value, state.name_format);
                out.commands.push(Command::UpdateContact {
                    contact: Box::new(updated),
                });
                state.inline_edit = None;
            }
        }
        return;
    }

    let resp = ui
        .allocate_ui(Vec2::new(width + 6.0, row_h), |ui| {
            if col == ColumnId::Name {
                let avatar_size = if state.density == RowDensity::Comfy {
                    24.0
                } else {
                    20.0
                };
                ui.horizontal(|ui| {
                    paint_avatar(
                        ui,
                        ctx,
                        table_ctx.avatar_cache,
                        contact,
                        avatar_size,
                        palette,
                    );
                    let star = if contact.pinned { "★" } else { "☆" };
                    let star_color = if contact.pinned {
                        palette.warn
                    } else {
                        palette.text_muted
                    };
                    if ui
                        .add(egui::Button::new(RichText::new(star).color(star_color)).frame(false))
                        .on_hover_text("Toggle pin")
                        .clicked()
                    {
                        let mut toggled = contact.clone();
                        toggled.pinned = !toggled.pinned;
                        out.commands.push(Command::UpdateContact {
                            contact: Box::new(toggled),
                        });
                    }
                    ui.vertical(|ui| {
                        ui.label(RichText::new(val).color(palette.text));
                        if state.density == RowDensity::Comfy {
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
                });
            } else {
                ui.label(RichText::new(val).color(palette.text));
            }
        })
        .response;

    let interact = resp.interact(Sense::click());
    if interact.double_clicked() && is_inline_editable(col) {
        state.inline_edit = Some(InlineEditState {
            contact_id: contact.id,
            column: col,
            value: val.to_owned(),
            focus_requested: true,
        });
    } else if interact.clicked() {
        state.focused_contact_id = Some(contact.id);
        out.open_inspector = Some(ContactDraft::from_contact(contact));
    }
}
