//! Sleek contact table with dynamic flexing columns, exact header/row alignment,
//! per-column filter popovers, inline editing, provider/group pills, and right A–Z rail.

use std::collections::{BTreeMap, HashMap};

use contactscraft_core::{
    AddressEntry, CanonicalContact, EmailEntry, MatchMode, PhoneEntry, ProviderKind,
    SmartFilterField, SmartFilterOperator, SmartFilterRule,
};
use contactscraft_engine::Command;
use egui::{
    Color32, CornerRadius, CursorIcon, Margin, Panel, RichText, ScrollArea, Sense, Stroke,
    TextEdit, Ui, Vec2,
};
use uuid::Uuid;

use crate::avatar::{AvatarCache, paint_avatar};
use crate::i18n::Catalog;
use crate::icons::{
    paint_app_logo, paint_filter_chevron, paint_provider_icon, paint_provider_icon_in_rect,
    paint_star_button, provider_kind_from_key,
};
use crate::sidebar::contact_source_keys;
use crate::state::{
    ActiveModal, ColumnFilterMode, ColumnId, ConfirmAction, ContactDraft, HelpTab, HostAction,
    InlineEditState, NavSection, SortColumn, SortDir, UiState, format_contact_name,
};
use crate::theme::{
    NameFormat, RowDensity, ThemePalette, card_frame, pill_badge, primary_button,
    provider_badge_style, semibold_font,
};

/// Fixed width reserved for the leading row-selection checkbox column.
pub const CHECKBOX_COL_W: f32 = 40.0;
/// Fixed width reserved on the right of the table header for the sticky `+` column picker.
pub const COL_PICKER_W: f32 = 30.0;
const HEADER_HEIGHT: f32 = 32.0;
const CELL_PAD_X: f32 = 10.0;

/// Output emitted by the contact table view each frame.
#[derive(Default)]
pub struct TableOutput {
    pub commands: Vec<Command>,
    pub host_actions: Vec<HostAction>,
    pub open_modal: Option<ActiveModal>,
    pub open_add_account: Option<ProviderKind>,
    pub open_help_tab: Option<HelpTab>,
    pub open_inspector: Option<ContactDraft>,
    pub close_inspector: bool,
}

/// Compute rendered pixel widths for active columns matching V1's dynamic flexing behavior.
///
/// - Custom-resized columns retain their saved width clamped to `[min_width, max_width]`.
/// - When `available_width` exceeds the sum of preferred widths, surplus space is distributed
///   proportionally across unresized columns (`Sources` weight `0.35`, others `1.0`).
/// - When narrower than the minimum widths, each column holds at least its minimum so the
///   table scrolls horizontally cleanly.
#[must_use]
pub fn compute_rendered_column_widths(
    columns: &[ColumnId],
    custom_widths: &BTreeMap<ColumnId, f32>,
    available_width: f32,
) -> (BTreeMap<ColumnId, f32>, f32) {
    let mut min_by_col: BTreeMap<ColumnId, f32> = BTreeMap::new();
    let mut pref_by_col: BTreeMap<ColumnId, f32> = BTreeMap::new();
    let mut total_min = 0.0_f32;
    let mut total_pref = 0.0_f32;

    for &col in columns {
        let (min_w, pref_w) = match custom_widths.get(&col).copied() {
            Some(custom) if custom.is_finite() => {
                let clamped = custom.clamp(col.min_width(), col.max_width()).round();
                (clamped, clamped)
            }
            _ => (col.min_width(), col.default_width()),
        };
        min_by_col.insert(col, min_w);
        pref_by_col.insert(col, pref_w);
        total_min += min_w;
        total_pref += pref_w;
    }

    let avail = if available_width > 0.0 {
        (available_width.floor() - CHECKBOX_COL_W - COL_PICKER_W).max(0.0)
    } else {
        total_pref
    };

    let mut out = BTreeMap::new();
    if avail <= total_min {
        for &col in columns {
            out.insert(
                col,
                min_by_col.get(&col).copied().unwrap_or(col.min_width()),
            );
        }
        return (out, CHECKBOX_COL_W + total_min + COL_PICKER_W);
    }

    if avail < total_pref {
        let extra = avail - total_min;
        let flex_span = (total_pref - total_min).max(1.0);
        let mut assigned = 0.0_f32;
        for (idx, &col) in columns.iter().enumerate() {
            let min_w = min_by_col.get(&col).copied().unwrap_or(col.min_width());
            let pref_w = pref_by_col
                .get(&col)
                .copied()
                .unwrap_or(col.default_width());
            let w = if idx + 1 == columns.len() {
                (avail - assigned).max(min_w)
            } else {
                let share = (((pref_w - min_w) / flex_span) * extra).round();
                let v = min_w + share;
                assigned += v;
                v
            };
            out.insert(col, w);
        }
        return (out, CHECKBOX_COL_W + avail + COL_PICKER_W);
    }

    let surplus = avail - total_pref;
    let has_flex = columns.iter().any(|c| !custom_widths.contains_key(c));
    let weight_for = |c: ColumnId| if c == ColumnId::Sources { 0.35 } else { 1.0 };
    let is_weighted = |c: ColumnId| !has_flex || !custom_widths.contains_key(&c);
    let mut remaining_surplus = surplus;
    let mut remaining_weight: f32 = columns
        .iter()
        .copied()
        .filter(|&c| is_weighted(c))
        .map(weight_for)
        .sum();
    if remaining_weight <= 0.0 {
        remaining_weight = 1.0;
    }

    let mut assigned = 0.0_f32;
    for &col in columns {
        let pref_w = pref_by_col
            .get(&col)
            .copied()
            .unwrap_or(col.default_width());
        let mut add = 0.0_f32;
        if is_weighted(col) && remaining_weight > 0.0 {
            let w = weight_for(col);
            add = ((remaining_surplus * w) / remaining_weight).round();
            remaining_surplus -= add;
            remaining_weight -= w;
        }
        let val = pref_w + add;
        out.insert(col, val);
        assigned += val;
    }

    (out, CHECKBOX_COL_W + assigned + COL_PICKER_W)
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

fn matches_search(
    c: &CanonicalContact,
    query: &str,
    query_digits: &str,
    group_names: &HashMap<Uuid, String>,
) -> bool {
    if query.is_empty() {
        return true;
    }
    let contains_ci = |s: &str| s.to_ascii_lowercase().contains(query);
    if contains_ci(&c.first_name)
        || contains_ci(&c.last_name)
        || c.nick_name.as_deref().is_some_and(contains_ci)
        || c.company.as_deref().is_some_and(contains_ci)
        || c.title.as_deref().is_some_and(contains_ci)
        || c.notes.as_deref().is_some_and(contains_ci)
        || c.emails.iter().any(|e| contains_ci(&e.email))
        || c.phones.iter().any(|p| {
            contains_ci(&p.number)
                || (query_digits.len() >= 3 && {
                    let digits: String = p.number.chars().filter(char::is_ascii_digit).collect();
                    digits.contains(query_digits)
                })
        })
        || c.addresses.iter().any(|a| {
            a.street.as_deref().is_some_and(contains_ci)
                || a.city.as_deref().is_some_and(contains_ci)
                || a.state.as_deref().is_some_and(contains_ci)
                || a.zip.as_deref().is_some_and(contains_ci)
                || a.country.as_deref().is_some_and(contains_ci)
                || a.formatted.as_deref().is_some_and(contains_ci)
        })
        || c.groups
            .iter()
            .filter_map(|gid| group_names.get(gid))
            .any(|name| contains_ci(name))
    {
        return true;
    }
    let full = format!("{} {}", c.first_name, c.last_name);
    contains_ci(&full)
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

fn account_display_name(acc: &contactscraft_core::AccountConfig) -> &str {
    let is_generic = matches!(
        acc.name.trim(),
        "Google Contacts" | "Microsoft 365" | "Apple iCloud"
    );
    match acc.account_email.as_deref().map(str::trim) {
        Some(email) if !email.is_empty() && is_generic => email,
        _ => acc.name.as_str(),
    }
}

fn contact_matches_account_id(c: &CanonicalContact, state: &UiState, acc_id: &str) -> bool {
    let keys = contact_source_keys(c);
    if keys.contains(acc_id) {
        return true;
    }
    if let Some(acc) = state.accounts.iter().find(|a| a.id == acc_id) {
        let single_of_kind = state
            .accounts
            .iter()
            .filter(|other| other.provider == acc.provider)
            .count()
            == 1;
        if single_of_kind && keys.contains(acc.provider.as_key()) {
            return true;
        }
    }
    false
}

fn matches_column_filters(
    c: &CanonicalContact,
    state: &UiState,
    group_names: &HashMap<Uuid, String>,
) -> bool {
    for (&col, mode) in &state.column_filters {
        let ok = match mode {
            ColumnFilterMode::Present => !cell_text(c, col, state.name_format, group_names)
                .trim()
                .is_empty(),
            ColumnFilterMode::Missing => cell_text(c, col, state.name_format, group_names)
                .trim()
                .is_empty(),
            ColumnFilterMode::Contains(needle) => {
                let n = needle.trim().to_ascii_lowercase();
                let val = cell_text(c, col, state.name_format, group_names);
                n.is_empty() || val.to_ascii_lowercase().contains(&n)
            }
            ColumnFilterMode::EqualsAccount(acc_id) => contact_matches_account_id(c, state, acc_id),
            ColumnFilterMode::SingleSourceOnly => contact_source_keys(c).len() <= 1,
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
    let query_digits: String = query.chars().filter(char::is_ascii_digit).collect();
    let group_names: HashMap<Uuid, String> =
        if !query.is_empty() || state.column_filters.contains_key(&ColumnId::Groups) {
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
        .filter(|c| matches_search(c, &query, &query_digits, &group_names))
        .filter(|c| matches_letter(c, state.letter_filter, state.name_format))
        .filter(|c| matches_column_filters(c, state, &group_names))
        .collect();

    rows.sort_by(|a, b| {
        b.pinned.cmp(&a.pinned).then_with(|| {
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
                SortColumn::Email => a
                    .emails
                    .first()
                    .map_or("", |e| e.email.as_str())
                    .to_ascii_lowercase()
                    .cmp(
                        &b.emails
                            .first()
                            .map_or("", |e| e.email.as_str())
                            .to_ascii_lowercase(),
                    ),
                SortColumn::Phone => a
                    .phones
                    .first()
                    .map_or("", |p| p.number.as_str())
                    .to_ascii_lowercase()
                    .cmp(
                        &b.phones
                            .first()
                            .map_or("", |p| p.number.as_str())
                            .to_ascii_lowercase(),
                    ),
                SortColumn::City => a
                    .addresses
                    .first()
                    .and_then(|addr| addr.city.as_deref())
                    .unwrap_or("")
                    .to_ascii_lowercase()
                    .cmp(
                        &b.addresses
                            .first()
                            .and_then(|addr| addr.city.as_deref())
                            .unwrap_or("")
                            .to_ascii_lowercase(),
                    ),
                SortColumn::Updated => a.updated_at.cmp(&b.updated_at),
            };
            match state.sort_dir {
                SortDir::Asc => ord,
                SortDir::Desc => ord.reverse(),
            }
        })
    });
    rows
}

/// Context passed into contact table rendering to keep function signatures concise.
pub struct TableCtx<'a> {
    pub avatar_cache: &'a mut AvatarCache,
    pub catalog: &'a Catalog,
    pub palette: &'a ThemePalette,
}

/// Render the sleek contact table with flexing aligned columns and right A–Z rail.
pub fn render_contacts_view(
    ui: &mut Ui,
    state: &mut UiState,
    table_ctx: &mut TableCtx<'_>,
) -> TableOutput {
    let mut out = TableOutput::default();
    let palette = *table_ctx.palette;

    if has_active_filters(state) {
        render_active_filters_bar(ui, state, table_ctx.catalog, &palette, &mut out);
    }
    if !state.selected_ids.is_empty() {
        render_selection_bar(ui, state, table_ctx.catalog, &palette, &mut out);
    }

    if state.contacts.is_empty() && !has_active_filters(state) {
        render_welcome_onboarding(ui, &palette, &mut out);
        return out;
    }

    render_az_rail(ui, state, &palette);

    let rows: Vec<CanonicalContact> = filtered_contacts(state).into_iter().cloned().collect();
    let group_names: HashMap<Uuid, String> = state
        .groups
        .iter()
        .map(|g| (g.id, g.name.clone()))
        .collect();
    let available_width = ui.available_width();
    let (rendered_widths, table_width) = compute_rendered_column_widths(
        &state.visible_columns,
        &state.column_widths,
        available_width,
    );

    ScrollArea::horizontal()
        .auto_shrink([false, false])
        .show(ui, |ui| {
            ui.set_min_width(table_width);
            render_header_row(ui, state, &rows, &rendered_widths, table_width, &palette);

            let row_height = state.density.row_height();
            let total_rows = rows.len();
            if total_rows == 0 {
                ui.add_space(48.0);
                ui.vertical_centered(|ui| {
                    ui.label(
                        RichText::new("No contacts match this view")
                            .font(semibold_font(15.0))
                            .color(palette.text),
                    );
                    ui.add_space(4.0);
                    ui.label(
                        RichText::new("Try clearing your search or column filters.")
                            .small()
                            .color(palette.text_muted),
                    );
                    ui.add_space(10.0);
                    if ui.button("Clear Filters").clicked() {
                        state.search_query.clear();
                        state.letter_filter = None;
                        state.column_filters.clear();
                    }
                });
                return;
            }

            let ctx = ui.ctx().clone();
            let layout_spec = RowLayout {
                widths: &rendered_widths,
                table_width,
                row_height,
                group_names: &group_names,
            };
            let mut vscroll = ScrollArea::vertical().auto_shrink([false, false]);
            if state.scroll_to_focused
                && let Some(fid) = state.focused_contact_id
                && let Some(pos) = rows.iter().position(|c| c.id == fid)
            {
                let target_y = (pos as f32 * row_height - row_height * 2.0).max(0.0);
                vscroll = vscroll.vertical_scroll_offset(target_y);
                state.scroll_to_focused = false;
            }
            vscroll.show_rows(ui, row_height, total_rows, |ui, range| {
                ui.spacing_mut().item_spacing.y = 0.0;
                for idx in range {
                    let contact = &rows[idx];
                    render_data_row(ui, &ctx, state, contact, &layout_spec, table_ctx, &mut out);
                }
            });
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
    let bar = egui::Frame::NONE
        .fill(palette.panel)
        .stroke(Stroke::new(1.0, palette.divider))
        .inner_margin(Margin::symmetric(14, 6));
    bar.show(ui, |ui| {
        ui.horizontal_wrapped(|ui| {
            ui.label(
                RichText::new("ACTIVE FILTERS")
                    .font(semibold_font(10.0))
                    .color(palette.text_muted),
            );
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
                    ColumnFilterMode::EqualsAccount(id) => state
                        .accounts
                        .iter()
                        .find(|a| &a.id == id)
                        .map_or_else(|| id.clone(), |a| account_display_name(a).to_owned()),
                    ColumnFilterMode::SingleSourceOnly => "Single-Source Only".to_owned(),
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
            let can_save_smart = state.column_filters.values().any(|m| {
                matches!(
                    m,
                    ColumnFilterMode::Present
                        | ColumnFilterMode::Missing
                        | ColumnFilterMode::Contains(_)
                )
            });
            if can_save_smart
                && ui
                    .small_button(catalog.tr("Save as Smart Filter"))
                    .clicked()
            {
                let rules = state
                    .column_filters
                    .iter()
                    .filter_map(|(&col, mode)| {
                        let (operator, value) = match mode {
                            ColumnFilterMode::Present => {
                                (SmartFilterOperator::IsNotEmpty, String::new())
                            }
                            ColumnFilterMode::Missing => {
                                (SmartFilterOperator::IsEmpty, String::new())
                            }
                            ColumnFilterMode::Contains(s) => {
                                (SmartFilterOperator::Contains, s.clone())
                            }
                            ColumnFilterMode::EqualsAccount(_)
                            | ColumnFilterMode::SingleSourceOnly => return None,
                        };
                        Some(SmartFilterRule {
                            field: column_to_smart_field(col),
                            operator,
                            value,
                        })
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
    let bar = egui::Frame::NONE
        .fill(palette.accent_soft)
        .stroke(Stroke::new(1.0, palette.border))
        .inner_margin(Margin::symmetric(14, 6));
    bar.show(ui, |ui| {
        ui.horizontal_wrapped(|ui| {
            ui.label(
                RichText::new(format!("{count} selected"))
                    .font(semibold_font(12.5))
                    .color(palette.accent_text),
            );
            if ui.button(catalog.tr("Bulk Edit")).clicked() {
                out.open_modal = Some(ActiveModal::BulkEdit);
            }
            if count >= 2 && primary_button(ui, catalog.tr("Merge Selected"), palette).clicked() {
                let ids: Vec<Uuid> = state.selected_ids.iter().copied().collect();
                out.open_modal = Some(ActiveModal::Confirm(ConfirmAction::MergeSelected { ids }));
            }
            if ui.button(catalog.tr("Delete Selected")).clicked() {
                let ids: Vec<Uuid> = state.selected_ids.iter().copied().collect();
                out.open_modal = Some(ActiveModal::Confirm(ConfirmAction::BulkDelete { ids }));
            }
            if ui.small_button(catalog.tr("Clear Selection")).clicked() {
                state.selected_ids.clear();
            }
        });
    });
}

fn render_az_rail(ui: &mut Ui, state: &mut UiState, palette: &ThemePalette) {
    let frame = egui::Frame::NONE
        .fill(palette.panel)
        .stroke(Stroke::new(1.0, palette.divider))
        .inner_margin(Margin::symmetric(2, 4));
    Panel::right("cc_az_rail")
        .frame(frame)
        .resizable(false)
        .exact_size(24.0)
        .show(ui, |ui| {
            ui.spacing_mut().item_spacing = Vec2::ZERO;
            ui.spacing_mut().button_padding = Vec2::ZERO;
            let item_h = ((ui.available_height() - 4.0) / 28.0).clamp(11.0, 22.0);
            ui.spacing_mut().interact_size = Vec2::new(18.0, item_h);
            let font_size = (item_h * 0.56).clamp(8.5, 10.5);
            ui.vertical_centered(|ui| {
                let all_active = state.letter_filter.is_none();
                let all_color = if all_active {
                    palette.accent_text
                } else {
                    palette.text_muted
                };
                if ui
                    .add_sized(
                        [18.0, item_h],
                        egui::Button::new(
                            RichText::new("•")
                                .font(semibold_font(font_size + 1.0))
                                .color(all_color),
                        )
                        .frame(false),
                    )
                    .on_hover_text("Show all letters")
                    .clicked()
                {
                    state.letter_filter = None;
                }
                for ch in ('A'..='Z').chain(std::iter::once('#')) {
                    let active = state.letter_filter == Some(ch);
                    let fg = if active {
                        palette.on_accent
                    } else {
                        palette.text_muted
                    };
                    let fill = if active {
                        palette.accent
                    } else {
                        Color32::TRANSPARENT
                    };
                    let resp = ui.add_sized(
                        [18.0, item_h],
                        egui::Button::new(RichText::new(ch.to_string()).size(font_size).color(fg))
                            .fill(fill)
                            .stroke(Stroke::NONE)
                            .corner_radius(CornerRadius::same(4)),
                    );
                    resp.widget_info(|| {
                        egui::WidgetInfo::selected(
                            egui::Role::Button,
                            true,
                            active,
                            format!("Filter by letter {ch}"),
                        )
                    });
                    if resp.clicked() {
                        state.letter_filter = if active { None } else { Some(ch) };
                    }
                }
            });
        });
}

fn render_header_row(
    ui: &mut Ui,
    state: &mut UiState,
    rows: &[CanonicalContact],
    rendered_widths: &BTreeMap<ColumnId, f32>,
    table_width: f32,
    palette: &ThemePalette,
) {
    let visible = state.visible_columns.clone();
    let (row_rect, _) =
        ui.allocate_exact_size(Vec2::new(table_width, HEADER_HEIGHT), Sense::hover());
    ui.painter()
        .rect_filled(row_rect, CornerRadius::ZERO, palette.panel);

    let mut select_all =
        !rows.is_empty() && rows.iter().all(|c| state.selected_ids.contains(&c.id));
    let mut x = row_rect.left();

    // Leading checkbox slot matching data rows to the pixel.
    let cb_rect = egui::Rect::from_min_size(
        egui::pos2(x, row_rect.top()),
        Vec2::new(CHECKBOX_COL_W, HEADER_HEIGHT),
    );
    let mut cb_ui = ui.new_child(egui::UiBuilder::new().max_rect(cb_rect));
    cb_ui.centered_and_justified(|ui| {
        if ui
            .checkbox(&mut select_all, "")
            .on_hover_text("Select all visible contacts")
            .changed()
        {
            if select_all {
                for c in rows {
                    state.selected_ids.insert(c.id);
                }
            } else {
                for c in rows {
                    state.selected_ids.remove(&c.id);
                }
            }
        }
    });
    x += CHECKBOX_COL_W;

    for col in visible {
        let col_w = rendered_widths
            .get(&col)
            .copied()
            .unwrap_or_else(|| col.default_width());
        let cell_rect = egui::Rect::from_min_size(
            egui::pos2(x, row_rect.top()),
            Vec2::new(col_w, HEADER_HEIGHT),
        );
        render_header_cell(ui, state, col, cell_rect, palette);
        x += col_w;
    }

    // Sticky right-pinned '+' column picker button on the table header bar (matches V1).
    let visible_right = row_rect.right().min(ui.clip_rect().right());
    let picker_rect = egui::Rect::from_min_size(
        egui::pos2((visible_right - 30.0).max(row_rect.left()), row_rect.top()),
        Vec2::new(30.0, HEADER_HEIGHT),
    );
    ui.painter()
        .rect_filled(picker_rect, CornerRadius::ZERO, palette.panel);
    ui.painter().vline(
        picker_rect.left(),
        picker_rect.y_range(),
        Stroke::new(1.0, palette.border),
    );
    let mut picker_ui = ui.new_child(egui::UiBuilder::new().max_rect(picker_rect));
    picker_ui.shrink_clip_rect(picker_rect);
    picker_ui.centered_and_justified(|ui| {
        ui.menu_button(
            RichText::new("+")
                .font(semibold_font(13.0))
                .color(palette.text_muted),
            |ui| {
                ui.set_min_width(190.0);
                ui.horizontal(|ui| {
                    ui.label(
                        RichText::new("COLUMNS")
                            .font(semibold_font(10.0))
                            .color(palette.text_muted),
                    );
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        if ui.small_button("Reset").clicked() {
                            state.visible_columns = crate::state::DEFAULT_VISIBLE_COLUMNS.to_vec();
                            state.column_widths.clear();
                        }
                    });
                });
                ui.separator();
                for &col in crate::state::ALL_COLUMNS {
                    if col == ColumnId::Name {
                        continue;
                    }
                    let mut checked = state.visible_columns.contains(&col);
                    if ui.checkbox(&mut checked, col.label()).changed() {
                        if checked {
                            state.visible_columns.push(col);
                        } else {
                            state.visible_columns.retain(|c| *c != col);
                        }
                    }
                }
            },
        )
        .response
        .on_hover_text("Choose visible columns");
    });

    ui.painter().hline(
        row_rect.x_range(),
        row_rect.bottom(),
        Stroke::new(1.0, palette.border),
    );
}

fn render_header_cell(
    ui: &mut Ui,
    state: &mut UiState,
    col: ColumnId,
    cell_rect: egui::Rect,
    palette: &ThemePalette,
) {
    let sort_target = match col {
        ColumnId::Name => Some(SortColumn::Name),
        ColumnId::Company => Some(SortColumn::Company),
        ColumnId::Email => Some(SortColumn::Email),
        ColumnId::Phone => Some(SortColumn::Phone),
        ColumnId::City => Some(SortColumn::City),
        ColumnId::Updated => Some(SortColumn::Updated),
        _ => None,
    };
    let arrow = match (sort_target, state.sort_column, state.sort_dir) {
        (Some(t), active, SortDir::Asc) if t == active => " ↑",
        (Some(t), active, SortDir::Desc) if t == active => " ↓",
        _ => "",
    };
    let filter_active = state.column_filters.contains_key(&col);
    let inner_rect = cell_rect.shrink2(Vec2::new(CELL_PAD_X, 0.0));

    let mut cell_ui = ui.new_child(
        egui::UiBuilder::new()
            .max_rect(inner_rect)
            .layout(egui::Layout::left_to_right(egui::Align::Center)),
    );
    cell_ui.shrink_clip_rect(inner_rect);
    cell_ui.spacing_mut().item_spacing.x = 4.0;

    let title_max_w = (inner_rect.width() - 26.0).max(24.0);
    let label_text = RichText::new(format!("{}{arrow}", col.label().to_ascii_uppercase()))
        .font(semibold_font(10.0))
        .color(if sort_target == Some(state.sort_column) {
            palette.text
        } else {
            palette.text_muted
        });
    let title_resp = cell_ui
        .allocate_ui(Vec2::new(title_max_w, 22.0), |ui| {
            let r = ui.add(egui::Label::new(label_text).truncate().selectable(false));
            r.interact(Sense::click())
        })
        .inner;
    if title_resp.clicked()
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

    cell_ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
        let color = if filter_active {
            palette.accent_text
        } else {
            palette.text_muted
        };
        let btn_resp = ui
            .menu_button(RichText::new("  ").size(11.0), |ui| {
                render_column_filter_menu(ui, state, col, palette);
            })
            .response;
        paint_filter_chevron(ui, btn_resp.rect, filter_active, color);
        btn_resp.on_hover_text(format!("Filter {}", col.label()));
    });

    // Overlaid 6px resize handle on the right edge (does not alter column slot width).
    let handle_rect = egui::Rect::from_min_max(
        egui::pos2(cell_rect.right() - 4.0, cell_rect.top()),
        egui::pos2(cell_rect.right() + 2.0, cell_rect.bottom()),
    );
    let handle_id = ui.scope_id().with(("cc_col_resize", col));
    let handle_resp = ui.interact(handle_rect, handle_id, Sense::click_and_drag());
    let stroke_color = if handle_resp.hovered() || handle_resp.dragged() {
        ui.ctx().set_cursor_icon(CursorIcon::ResizeHorizontal);
        palette.accent
    } else {
        palette.divider
    };
    let stroke_w = if handle_resp.hovered() || handle_resp.dragged() {
        2.0
    } else {
        1.0
    };
    ui.painter().vline(
        cell_rect.right(),
        cell_rect.y_range().shrink(4.0),
        Stroke::new(stroke_w, stroke_color),
    );
    if handle_resp.double_clicked() {
        state.column_widths.remove(&col);
    } else if handle_resp.dragged() {
        let next = (cell_rect.width() + handle_resp.drag_delta().x)
            .clamp(col.min_width(), col.max_width());
        state.column_widths.insert(col, next);
    }
}

fn render_welcome_onboarding(ui: &mut Ui, palette: &ThemePalette, out: &mut TableOutput) {
    ScrollArea::vertical().show(ui, |ui| {
        ui.add_space(36.0);
        let max_w = ui.available_width().clamp(320.0, 680.0);
        let pad_x = ((ui.available_width() - max_w) * 0.5).max(16.0);
        ui.horizontal(|ui| {
            ui.add_space(pad_x);
            ui.vertical(|ui| {
                ui.set_width(max_w);
                ui.vertical_centered(|ui| {
                    paint_app_logo(ui, 44.0);
                    ui.add_space(10.0);
                    ui.label(
                        RichText::new("Welcome to ContactsCraft")
                            .font(semibold_font(22.0))
                            .color(palette.text),
                    );
                    ui.add_space(4.0);
                    ui.label(
                        RichText::new(
                            "Local-first contact hub with encrypted credentials, 3-way sync, deduplication, and .vcf backups.",
                        )
                        .color(palette.text_muted),
                    );
                });
                ui.add_space(22.0);
                ui.label(
                    RichText::new("CONNECT A SYNC SOURCE")
                        .font(semibold_font(10.0))
                        .color(palette.text_muted),
                );
                ui.add_space(6.0);

                let providers = [
                    (
                        ProviderKind::Google,
                        "Google Contacts",
                        "Browser OAuth2 · Labels, ETags & photos",
                        "Connect Google",
                    ),
                    (
                        ProviderKind::M365,
                        "Microsoft 365",
                        "1-click browser sign-in · Outlook & Exchange",
                        "Connect Microsoft",
                    ),
                    (
                        ProviderKind::ICloud,
                        "Apple iCloud CardDAV",
                        "App-specific password · Direct two-way sync",
                        "Connect iCloud",
                    ),
                    (
                        ProviderKind::MacOs,
                        "Local macOS Contacts",
                        "Zero-setup native Contacts.framework bridge",
                        "Connect macOS",
                    ),
                ];

                for row in providers.chunks(2) {
                    ui.columns(2, |cols| {
                        for (idx, (kind, title, desc, cta)) in row.iter().enumerate() {
                            card_frame(palette).show(&mut cols[idx], |ui| {
                                ui.set_min_width(ui.available_width());
                                ui.horizontal(|ui| {
                                    paint_provider_icon(ui, *kind, 26.0, palette);
                                    ui.vertical(|ui| {
                                        ui.label(
                                            RichText::new(*title)
                                                .font(semibold_font(13.5))
                                                .color(palette.text),
                                        );
                                        ui.add(
                                            egui::Label::new(
                                                RichText::new(*desc)
                                                    .small()
                                                    .color(palette.text_muted),
                                            )
                                            .wrap(),
                                        );
                                    });
                                });
                                ui.add_space(10.0);
                                if primary_button(ui, cta, palette).clicked() {
                                    out.open_add_account = Some(*kind);
                                }
                            });
                        }
                    });
                    ui.add_space(8.0);
                }

                ui.add_space(10.0);
                ui.separator();
                ui.add_space(8.0);
                ui.horizontal_wrapped(|ui| {
                    ui.label(
                        RichText::new("OR START WITH")
                            .font(semibold_font(10.0))
                            .color(palette.text_muted),
                    );
                    if ui.button("Import .vcf / .csv...").clicked() {
                        out.host_actions.push(HostAction::PickImportFile);
                    }
                    if ui.button("Import LinkedIn...").clicked() {
                        out.open_modal = Some(ActiveModal::LinkedInImport);
                    }
                    if ui.button("+ Create Contact").clicked() {
                        out.open_inspector = Some(ContactDraft::new_empty());
                    }
                    if ui
                        .add(
                            egui::Button::new(
                                RichText::new("Setup Guide →")
                                    .small()
                                    .color(palette.accent_text),
                            )
                            .frame(false),
                        )
                        .clicked()
                    {
                        out.open_help_tab = Some(HelpTab::ConnectingAccounts);
                    }
                });
            });
        });
    });
}

fn render_column_filter_menu(
    ui: &mut Ui,
    state: &mut UiState,
    col: ColumnId,
    palette: &ThemePalette,
) {
    if ui.button("Any (clear)").clicked() {
        state.column_filters.remove(&col);
        ui.close();
    }
    if col == ColumnId::Sources {
        if !state.accounts.is_empty() {
            ui.separator();
            ui.label(
                RichText::new("ACCOUNTS")
                    .font(semibold_font(10.0))
                    .color(palette.text_muted),
            );
            let accounts: Vec<_> = state.accounts.clone();
            for acc in &accounts {
                let selected = state.column_filters.get(&col)
                    == Some(&ColumnFilterMode::EqualsAccount(acc.id.clone()));
                let display = account_display_name(acc);
                let (rect, resp) = ui.allocate_exact_size(Vec2::new(220.0, 24.0), Sense::click());
                if selected {
                    ui.painter()
                        .rect_filled(rect, CornerRadius::same(4), palette.accent_soft);
                } else if resp.hovered() {
                    ui.painter()
                        .rect_filled(rect, CornerRadius::same(4), palette.hover);
                }
                let icon_rect = egui::Rect::from_center_size(
                    egui::pos2(rect.left() + 14.0, rect.center().y),
                    Vec2::splat(14.0),
                );
                paint_provider_icon_in_rect(ui, icon_rect, acc.provider, palette);
                let label_rect = egui::Rect::from_min_max(
                    egui::pos2(icon_rect.right() + 7.0, rect.top()),
                    egui::pos2(rect.right() - 18.0, rect.bottom()),
                );
                let mut text_ui = ui.new_child(
                    egui::UiBuilder::new()
                        .max_rect(label_rect)
                        .layout(egui::Layout::left_to_right(egui::Align::Center)),
                );
                text_ui.shrink_clip_rect(label_rect);
                text_ui.add(
                    egui::Label::new(
                        RichText::new(display)
                            .font(if selected {
                                semibold_font(12.0)
                            } else {
                                egui::FontId::proportional(12.0)
                            })
                            .color(if selected {
                                palette.accent_text
                            } else {
                                palette.text
                            }),
                    )
                    .truncate()
                    .selectable(false),
                );
                if selected {
                    ui.painter().text(
                        egui::pos2(rect.right() - 8.0, rect.center().y),
                        egui::Align2::RIGHT_CENTER,
                        "✓",
                        semibold_font(11.0),
                        palette.accent_text,
                    );
                }
                if resp.clicked() {
                    state
                        .column_filters
                        .insert(col, ColumnFilterMode::EqualsAccount(acc.id.clone()));
                    ui.close();
                }
            }
        }
        ui.separator();
        let single_active =
            state.column_filters.get(&col) == Some(&ColumnFilterMode::SingleSourceOnly);
        if ui
            .selectable_label(single_active, "Single-Source Only")
            .clicked()
        {
            state
                .column_filters
                .insert(col, ColumnFilterMode::SingleSourceOnly);
            ui.close();
        }
        ui.separator();
        if ui.button("Is Present").clicked() {
            state.column_filters.insert(col, ColumnFilterMode::Present);
            ui.close();
        }
        if ui.button("Is Missing").clicked() {
            state.column_filters.insert(col, ColumnFilterMode::Missing);
            ui.close();
        }
        return;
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
            let keys: Vec<String> = contact_source_keys(contact).into_iter().collect();
            keys.join(", ")
        }
    }
}

struct RowLayout<'a> {
    widths: &'a BTreeMap<ColumnId, f32>,
    table_width: f32,
    row_height: f32,
    group_names: &'a HashMap<Uuid, String>,
}

fn render_data_row(
    ui: &mut Ui,
    ctx: &egui::Context,
    state: &mut UiState,
    contact: &CanonicalContact,
    layout: &RowLayout<'_>,
    table_ctx: &mut TableCtx<'_>,
    out: &mut TableOutput,
) {
    let palette = table_ctx.palette;
    let is_selected_inspector = state
        .inspector
        .as_ref()
        .is_some_and(|d| !d.is_new && d.id == contact.id);
    let is_focused = state.focused_contact_id == Some(contact.id) || is_selected_inspector;
    let mut checked = state.selected_ids.contains(&contact.id);
    let visible_cols = state.visible_columns.clone();
    let display_name = format_contact_name(contact, state.name_format);

    let (row_rect, row_resp) = ui.allocate_exact_size(
        Vec2::new(layout.table_width, layout.row_height),
        Sense::hover(),
    );
    row_resp.widget_info(|| {
        egui::WidgetInfo::selected(egui::Role::Row, true, is_focused, &display_name)
    });
    if state.focused_contact_id == Some(contact.id) && state.scroll_to_focused {
        row_resp.request_focus();
    }
    let row_hovered = ui.rect_contains_pointer(row_rect);

    let row_bg = if is_focused {
        palette.accent_soft
    } else if checked || row_hovered {
        palette.panel
    } else {
        palette.bg
    };
    ui.painter()
        .rect_filled(row_rect, CornerRadius::ZERO, row_bg);
    if is_focused {
        let bar = egui::Rect::from_min_max(
            row_rect.min,
            egui::pos2(row_rect.min.x + 2.5, row_rect.max.y),
        );
        ui.painter()
            .rect_filled(bar, CornerRadius::ZERO, palette.accent);
    }

    let mut x = row_rect.left();
    let cb_rect = egui::Rect::from_min_size(
        egui::pos2(x, row_rect.top()),
        Vec2::new(CHECKBOX_COL_W, layout.row_height),
    );
    let mut cb_ui = ui.new_child(egui::UiBuilder::new().max_rect(cb_rect));
    cb_ui.centered_and_justified(|ui| {
        if ui
            .checkbox(&mut checked, "")
            .on_hover_text(format!("Select {display_name}"))
            .changed()
        {
            if checked {
                state.selected_ids.insert(contact.id);
            } else {
                state.selected_ids.remove(&contact.id);
            }
        }
    });
    x += CHECKBOX_COL_W;

    for col in visible_cols {
        let col_w = layout
            .widths
            .get(&col)
            .copied()
            .unwrap_or_else(|| col.default_width());
        let val = cell_text(contact, col, state.name_format, layout.group_names);
        let cell_rect = egui::Rect::from_min_size(
            egui::pos2(x, row_rect.top()),
            Vec2::new(col_w, layout.row_height),
        );
        let cell = CellSpec {
            ctx,
            contact,
            col,
            val: &val,
            rect: cell_rect,
            row_hovered,
            group_names: layout.group_names,
        };
        render_cell(ui, state, &cell, table_ctx, out);
        x += col_w;
    }

    ui.painter().hline(
        row_rect.x_range(),
        row_rect.bottom(),
        Stroke::new(1.0, palette.divider),
    );
}

struct CellSpec<'a> {
    ctx: &'a egui::Context,
    contact: &'a CanonicalContact,
    col: ColumnId,
    val: &'a str,
    rect: egui::Rect,
    row_hovered: bool,
    group_names: &'a HashMap<Uuid, String>,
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
    let palette = table_ctx.palette;
    let inner_rect = cell.rect.shrink2(Vec2::new(CELL_PAD_X, 2.0));

    let editing_this = state
        .inline_edit
        .as_ref()
        .is_some_and(|e| e.contact_id == contact.id && e.column == col);

    if editing_this {
        let mut edit_ui = ui.new_child(
            egui::UiBuilder::new()
                .max_rect(inner_rect)
                .layout(egui::Layout::left_to_right(egui::Align::Center)),
        );
        if let Some(ref mut edit) = state.inline_edit {
            let te = edit_ui.add(
                TextEdit::singleline(&mut edit.value)
                    .id(egui::Id::unique("cc_inline_edit"))
                    .desired_width(inner_rect.width()),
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

    let reserve_star_w = if col == ColumnId::Name && (contact.pinned || cell.row_hovered) {
        30.0
    } else {
        0.0
    };
    let interact_rect = egui::Rect::from_min_max(
        cell.rect.min,
        egui::pos2(
            (cell.rect.max.x - reserve_star_w).max(cell.rect.min.x),
            cell.rect.max.y,
        ),
    );
    let interact_id = ui.scope_id().with(("cc_cell", contact.id, col));
    let interact = ui.interact(interact_rect, interact_id, Sense::click());

    let mut cell_ui = ui.new_child(
        egui::UiBuilder::new()
            .max_rect(inner_rect)
            .layout(egui::Layout::left_to_right(egui::Align::Center)),
    );
    cell_ui.shrink_clip_rect(inner_rect);
    let mut star_clicked = false;
    match col {
        ColumnId::Name => {
            star_clicked = render_name_cell(
                &mut cell_ui,
                state,
                cell,
                inner_rect.width(),
                table_ctx,
                out,
            );
        }
        ColumnId::Sources => render_sources_cell(&mut cell_ui, state, contact, palette),
        ColumnId::Groups => render_groups_cell(&mut cell_ui, contact, cell.group_names, palette),
        _ => {
            let is_empty = val.is_empty();
            let color = if is_empty || matches!(col, ColumnId::Updated) {
                palette.text_muted
            } else {
                palette.text
            };
            let display = if is_empty { "—" } else { val };
            cell_ui
                .add(egui::Label::new(RichText::new(display).size(12.5).color(color)).truncate());
        }
    }

    if !star_clicked {
        if interact.double_clicked() && is_inline_editable(col) {
            state.inline_edit = Some(InlineEditState {
                contact_id: contact.id,
                column: col,
                value: val.to_owned(),
                focus_requested: true,
            });
            out.close_inspector = true;
        } else if interact.clicked() {
            state.focused_contact_id = Some(contact.id);
            out.open_inspector = Some(ContactDraft::from_contact(contact));
        }
    }
}

fn render_name_cell(
    ui: &mut Ui,
    state: &UiState,
    cell: &CellSpec<'_>,
    inner_width: f32,
    table_ctx: &mut TableCtx<'_>,
    out: &mut TableOutput,
) -> bool {
    let mut star_clicked = false;
    let contact = cell.contact;
    let palette = table_ctx.palette;
    let avatar_size = if state.density == RowDensity::Comfy {
        28.0
    } else {
        22.0
    };
    let show_star = contact.pinned || cell.row_hovered;
    let text_width = (inner_width - avatar_size - if show_star { 32.0 } else { 10.0 }).max(48.0);

    paint_avatar(
        ui,
        cell.ctx,
        table_ctx.avatar_cache,
        contact,
        avatar_size,
        palette,
    );
    let subtitle = if state.density == RowDensity::Comfy {
        [
            contact.title.as_deref().unwrap_or(""),
            contact.company.as_deref().unwrap_or(""),
        ]
        .into_iter()
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" · ")
    } else {
        String::new()
    };
    ui.allocate_ui(Vec2::new(text_width, cell.rect.height() - 4.0), |ui| {
        if subtitle.is_empty() {
            ui.with_layout(egui::Layout::left_to_right(egui::Align::Center), |ui| {
                ui.add(
                    egui::Label::new(
                        RichText::new(cell.val)
                            .font(semibold_font(12.5))
                            .color(palette.text),
                    )
                    .truncate(),
                );
            });
        } else {
            ui.vertical(|ui| {
                ui.add_space(4.0);
                ui.spacing_mut().item_spacing.y = 1.0;
                ui.add(
                    egui::Label::new(
                        RichText::new(cell.val)
                            .font(semibold_font(12.5))
                            .color(palette.text),
                    )
                    .truncate(),
                );
                ui.add(
                    egui::Label::new(
                        RichText::new(&subtitle)
                            .size(11.0)
                            .color(palette.text_muted),
                    )
                    .truncate(),
                );
            });
        }
    });
    if show_star {
        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
            let star_color = if contact.pinned {
                palette.warn
            } else {
                palette.text_muted
            };
            if paint_star_button(ui, 16.0, contact.pinned, star_color)
                .on_hover_text("Toggle pin")
                .clicked()
            {
                let mut toggled = contact.clone();
                toggled.pinned = !toggled.pinned;
                out.commands.push(Command::UpdateContact {
                    contact: Box::new(toggled),
                });
                star_clicked = true;
            }
        });
    }
    star_clicked
}

fn render_sources_cell(
    ui: &mut Ui,
    state: &UiState,
    contact: &CanonicalContact,
    palette: &ThemePalette,
) {
    let keys = contact_source_keys(contact);
    if keys.is_empty() {
        ui.label(RichText::new("Local").small().color(palette.text_muted));
        return;
    }
    ui.spacing_mut().item_spacing.x = 4.0;
    for key in keys.into_iter().take(3) {
        let kind = provider_kind_from_key(&key);
        let (base_label, fg, bg) = provider_badge_style(&key, palette);
        let matched_acc = state.accounts.iter().find(|a| a.id == key).or_else(|| {
            let matching: Vec<_> = state
                .accounts
                .iter()
                .filter(|a| a.provider.as_key() == key)
                .collect();
            (matching.len() == 1).then(|| matching[0])
        });
        let tooltip = matched_acc.map_or_else(
            || base_label.to_owned(),
            |acc| {
                let disp = account_display_name(acc);
                if disp.eq_ignore_ascii_case(&acc.name) {
                    acc.name.clone()
                } else {
                    format!("{} ({disp})", acc.name)
                }
            },
        );
        let multi_of_kind = state.accounts.iter().filter(|a| a.provider == kind).count() > 1;
        let badge_label = match (multi_of_kind, matched_acc) {
            (true, Some(acc)) => {
                let short = account_display_name(acc);
                let hint: String = short
                    .split('@')
                    .next()
                    .unwrap_or(short)
                    .chars()
                    .take(6)
                    .collect();
                if hint.is_empty() {
                    base_label.to_owned()
                } else {
                    format!("{base_label}·{hint}")
                }
            }
            _ => base_label.to_owned(),
        };
        let resp = egui::Frame::NONE
            .fill(bg)
            .stroke(Stroke::new(1.0, palette.border))
            .corner_radius(CornerRadius::same(4))
            .inner_margin(Margin::symmetric(5, 2))
            .show(ui, |ui| {
                ui.horizontal(|ui| {
                    ui.spacing_mut().item_spacing.x = 4.0;
                    paint_provider_icon(ui, kind, 12.0, palette);
                    ui.label(
                        RichText::new(badge_label)
                            .font(semibold_font(10.5))
                            .color(fg),
                    );
                });
            })
            .response;
        resp.on_hover_text(tooltip);
    }
}

fn render_groups_cell(
    ui: &mut Ui,
    contact: &CanonicalContact,
    group_names: &HashMap<Uuid, String>,
    palette: &ThemePalette,
) {
    if contact.groups.is_empty() {
        ui.label(RichText::new("—").small().color(palette.text_muted));
        return;
    }
    ui.spacing_mut().item_spacing.x = 4.0;
    for gid in contact.groups.iter().take(2) {
        if let Some(name) = group_names.get(gid) {
            pill_badge(ui, name, palette.text, palette.control, palette.border);
        }
    }
}
