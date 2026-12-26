//! Sleek top header bar matching V1: unified search + ⌘K, Display popover, Exports, Dry-Run/Sync pill, and primary + New CTA.

use contactscraft_engine::ExportFormat;
use egui::{CornerRadius, Margin, Panel, RichText, Stroke, TextEdit, Ui, Vec2};

use crate::i18n::Catalog;
use crate::icons::{UiIcon, paint_search_icon, paint_ui_icon_in_rect};
use crate::state::{
    ALL_COLUMNS, ActiveModal, ColumnId, ContactDraft, HostAction, SortColumn, SortDir, UiState,
};
use crate::theme::{
    NameFormat, RowDensity, ThemeMode, ThemePalette, primary_button, semibold_font,
};

/// Output emitted by the top header bar each frame.
#[derive(Default)]
pub struct HeaderOutput {
    pub host_actions: Vec<HostAction>,
    pub open_modal: Option<ActiveModal>,
    pub open_inspector: Option<ContactDraft>,
}

/// Render the sleek top application header bar.
pub fn render_header_bar(
    ui: &mut Ui,
    state: &mut UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
) -> HeaderOutput {
    let mut out = HeaderOutput::default();
    let frame = egui::Frame::NONE
        .fill(palette.raised)
        .stroke(Stroke::new(1.0, palette.divider))
        .inner_margin(Margin::symmetric(16, 8));

    Panel::top("cc_header")
        .frame(frame)
        .resizable(false)
        .show(ui, |ui| {
            let avail_w = ui.available_width();
            let has_dups = !state.duplicates.is_empty();
            let has_pending = state.dry_run.total > 0 && !state.sync_running;
            let compact_threshold = match (has_dups, has_pending) {
                (true, true) => 1040.0,
                (true, false) | (false, true) => 920.0,
                (false, false) => 820.0,
            };
            let compact_header = avail_w < compact_threshold;
            let right_est = 370.0
                + if compact_header { 0.0 } else { 205.0 }
                + if has_dups { 104.0 } else { 0.0 }
                + if has_pending { 105.0 } else { 0.0 };
            ui.spacing_mut().item_spacing.x = 5.0;
            ui.spacing_mut().button_padding.x = 8.0;
            ui.horizontal(|ui| {
                render_search_cluster(ui, state, avail_w, right_est, catalog, palette, &mut out);
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    render_right_actions(ui, state, compact_header, catalog, palette, &mut out);
                });
            });
        });

    out
}

fn render_search_cluster(
    ui: &mut Ui,
    state: &mut UiState,
    avail_w: f32,
    right_est: f32,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut HeaderOutput,
) {
    let search_w = (avail_w - right_est - 96.0).clamp(110.0, 210.0);
    let search_frame = egui::Frame::NONE
        .fill(palette.panel)
        .stroke(Stroke::new(1.0, palette.border))
        .corner_radius(CornerRadius::same(8))
        .inner_margin(Margin::symmetric(10, 4));
    search_frame.show(ui, |ui| {
        ui.horizontal(|ui| {
            paint_search_icon(ui, 14.0, palette.text_muted);
            let resp = ui.add(
                TextEdit::singleline(&mut state.search_query)
                    .id(egui::Id::unique("cc_search_input"))
                    .hint_text(catalog.tr("Search contacts..."))
                    .frame(egui::Frame::NONE)
                    .desired_width(search_w),
            );
            if state.focus_search {
                resp.request_focus();
                state.focus_search = false;
            }
            if !state.search_query.is_empty()
                && ui.small_button("×").on_hover_text("Clear search").clicked()
            {
                state.search_query.clear();
            }
            let shortcut_hint = if cfg!(target_os = "macos") {
                "Cmd+K"
            } else {
                "Ctrl+K"
            };
            if ui
                .add(
                    egui::Button::new(
                        RichText::new(shortcut_hint)
                            .font(semibold_font(10.0))
                            .color(palette.text_muted),
                    )
                    .fill(palette.raised)
                    .stroke(Stroke::new(1.0, palette.border))
                    .corner_radius(CornerRadius::same(5))
                    .min_size(Vec2::new(42.0, 20.0)),
                )
                .on_hover_text("Command Palette (Cmd+K)")
                .clicked()
            {
                out.open_modal = Some(ActiveModal::CommandPalette);
            }
        });
    });
}

fn render_right_actions(
    ui: &mut Ui,
    state: &mut UiState,
    compact_header: bool,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut HeaderOutput,
) {
    let (help_rect, help_resp) = ui.allocate_exact_size(Vec2::splat(28.0), egui::Sense::click());
    let help_fill = if help_resp.hovered() {
        palette.hover
    } else {
        palette.control
    };
    ui.painter().rect(
        help_rect,
        CornerRadius::same(7),
        help_fill,
        Stroke::new(1.0, palette.border),
        egui::StrokeKind::Inside,
    );
    paint_ui_icon_in_rect(
        ui,
        help_rect.shrink(6.0),
        UiIcon::HelpCircle,
        if help_resp.hovered() {
            palette.text
        } else {
            palette.text_muted
        },
    );
    help_resp.widget_info(|| {
        egui::WidgetInfo::labeled(egui::Role::Button, true, catalog.tr("Keyboard Shortcuts"))
    });
    if help_resp
        .on_hover_text(catalog.tr("Keyboard Shortcuts"))
        .clicked()
    {
        out.open_modal = Some(ActiveModal::Help);
    }

    if primary_button(ui, catalog.tr("+ New"), palette)
        .on_hover_text("New Contact (N)")
        .clicked()
    {
        out.open_inspector = Some(ContactDraft::new_empty());
    }

    render_sync_buttons(ui, state, compact_header, catalog, palette, out);
    render_display_menu(ui, state, catalog, palette);
    render_data_menus(ui, state, compact_header, catalog, palette, out);

    if !state.duplicates.is_empty() {
        let label = if state.duplicates.len() == 1 {
            "1 Duplicate".to_owned()
        } else {
            format!("{} Duplicates", state.duplicates.len())
        };
        if ui
            .add(
                egui::Button::new(
                    RichText::new(label)
                        .font(semibold_font(12.0))
                        .color(palette.bad),
                )
                .fill(palette.bad_soft)
                .stroke(Stroke::new(1.0, palette.bad))
                .corner_radius(CornerRadius::same(7))
                .min_size(Vec2::new(0.0, 28.0)),
            )
            .on_hover_text("Review duplicate clusters")
            .clicked()
        {
            out.open_modal = Some(ActiveModal::MergeAndFix);
        }
    }
}

fn render_sync_buttons(
    ui: &mut Ui,
    state: &UiState,
    compact_header: bool,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut HeaderOutput,
) {
    let pending = state.dry_run.total;
    if pending > 0 && !state.sync_running {
        let label = format!("↻ {} ({pending})", catalog.tr("Sync Now"));
        if ui
            .add(
                egui::Button::new(
                    RichText::new(label)
                        .font(semibold_font(12.0))
                        .color(palette.warn),
                )
                .fill(palette.warn_soft)
                .stroke(Stroke::new(1.0, palette.warn))
                .corner_radius(CornerRadius::same(7))
                .min_size(Vec2::new(0.0, 28.0)),
            )
            .on_hover_text("Run sync now (S)")
            .clicked()
        {
            out.host_actions.push(HostAction::TriggerSync {
                provider: None,
                force: false,
            });
        }
        render_pending_changes_popover(
            ui,
            state,
            catalog,
            palette,
            &mut out.host_actions,
            &mut out.open_modal,
        );
    } else {
        let label = if state.sync_running {
            "Syncing..."
        } else {
            catalog.tr("Sync Now")
        };
        let sync_hint = if state.accounts.is_empty() {
            "Connect a sync source first"
        } else {
            "Sync connected sources (S)"
        };
        if ui
            .add_enabled(!state.sync_running, egui::Button::new(label))
            .on_hover_text(sync_hint)
            .clicked()
        {
            if state.accounts.is_empty() {
                out.open_modal = Some(ActiveModal::AddAccount);
            } else {
                out.host_actions.push(HostAction::TriggerSync {
                    provider: None,
                    force: false,
                });
            }
        }
        if !compact_header
            && ui
                .button(catalog.tr("Dry-Run"))
                .on_hover_text("Inspect pending outbound changes")
                .clicked()
        {
            out.open_modal = Some(ActiveModal::DryRunPreview);
        }
    }
}

/// Interactive V1-style `• N pending ▾` popover showing pending creates/updates/deletes before sync.
pub fn render_pending_changes_popover(
    ui: &mut Ui,
    state: &UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
    host_actions: &mut Vec<HostAction>,
    open_modal: &mut Option<ActiveModal>,
) {
    let pending = state.dry_run.total;
    if pending == 0 {
        return;
    }
    let btn_text = RichText::new(format!("• {pending} pending"))
        .font(semibold_font(11.5))
        .color(palette.warn);
    ui.menu_button(btn_text, |ui| {
        ui.set_min_width(340.0);
        ui.horizontal(|ui| {
            ui.label(
                RichText::new("Pending Changes")
                    .font(semibold_font(13.0))
                    .color(palette.text),
            );
            crate::theme::pill_badge(
                ui,
                &pending.to_string(),
                palette.warn,
                palette.warn_soft,
                palette.border,
            );
        });
        ui.add_space(4.0);

        // Summary breakdown (+Create / ~Update / -Delete)
        let creates = state
            .dry_run
            .items
            .iter()
            .filter(|i| i.reason.label().to_ascii_lowercase().contains("new"))
            .count();
        let deletes = state
            .dry_run
            .items
            .iter()
            .filter(|i| i.reason.label().to_ascii_lowercase().contains("delet"))
            .count();
        let updates = state.dry_run.items.len().saturating_sub(creates + deletes);
        ui.horizontal_wrapped(|ui| {
            if creates > 0 {
                crate::theme::pill_badge(
                    ui,
                    &format!("+{creates} Create"),
                    palette.good,
                    palette.good_soft,
                    palette.border,
                );
            }
            if updates > 0 {
                crate::theme::pill_badge(
                    ui,
                    &format!("~{updates} Update"),
                    palette.accent_text,
                    palette.accent_soft,
                    palette.border,
                );
            }
            if deletes > 0 {
                crate::theme::pill_badge(
                    ui,
                    &format!("-{deletes} Delete"),
                    palette.bad,
                    palette.bad_soft,
                    palette.border,
                );
            }
        });
        ui.add_space(4.0);
        ui.separator();

        egui::ScrollArea::vertical()
            .max_height(240.0)
            .show(ui, |ui| {
                if state.dry_run.items.is_empty() {
                    ui.label(
                        RichText::new("No pending changes waiting to push.")
                            .small()
                            .color(palette.text_muted),
                    );
                } else {
                    for item in state.dry_run.items.iter().take(40) {
                        ui.horizontal(|ui| {
                            let (badge, fg, bg) =
                                crate::theme::provider_badge_style(&item.provider, palette);
                            crate::theme::pill_badge(ui, badge, fg, bg, palette.border);
                            ui.add(
                                egui::Label::new(
                                    RichText::new(&item.name)
                                        .font(semibold_font(12.0))
                                        .color(palette.text),
                                )
                                .truncate(),
                            );
                            ui.with_layout(
                                egui::Layout::right_to_left(egui::Align::Center),
                                |ui| {
                                    ui.label(
                                        RichText::new(item.reason.label())
                                            .small()
                                            .color(palette.text_muted),
                                    );
                                },
                            );
                        });
                    }
                    if state.dry_run.items.len() > 40 {
                        ui.label(
                            RichText::new(format!(
                                "...and {} more (open Full Dry-Run to view all)",
                                state.dry_run.items.len() - 40
                            ))
                            .small()
                            .color(palette.text_muted),
                        );
                    }
                }
            });

        ui.separator();
        ui.horizontal(|ui| {
            if primary_button(ui, catalog.tr("Sync Now"), palette).clicked() {
                host_actions.push(HostAction::TriggerSync {
                    provider: None,
                    force: false,
                });
                ui.close();
            }
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                if ui.button("Full Dry-Run...").clicked() {
                    *open_modal = Some(ActiveModal::DryRunPreview);
                    ui.close();
                }
            });
        });
    });
}

fn render_data_menus(
    ui: &mut Ui,
    state: &UiState,
    compact_header: bool,
    catalog: &Catalog,
    palette: &ThemePalette,
    out: &mut HeaderOutput,
) {
    ui.menu_button(catalog.tr("Export"), |ui| {
        ui.label(
            RichText::new(format!("EXPORT ALL {} CONTACTS", state.contacts.len()))
                .font(semibold_font(10.0))
                .color(palette.text_muted),
        );
        if ui.button("CSV spreadsheet (.csv)").clicked() {
            out.host_actions
                .push(HostAction::PickExportFile(ExportFormat::Csv));
            ui.close();
        }
        if ui.button("vCard archive (.vcf)").clicked() {
            out.host_actions
                .push(HostAction::PickExportFile(ExportFormat::Vcf));
            ui.close();
        }
        if compact_header {
            ui.separator();
            if ui.button("Import CSV / vCard...").clicked() {
                out.host_actions.push(HostAction::PickImportFile);
                ui.close();
            }
            if ui.button("Import LinkedIn CSV...").clicked() {
                out.open_modal = Some(ActiveModal::LinkedInImport);
                ui.close();
            }
            if ui.button(catalog.tr("Smart Fill")).clicked() {
                out.open_modal = Some(ActiveModal::SmartFill);
                ui.close();
            }
            if ui.button(catalog.tr("Dry-Run")).clicked() {
                out.open_modal = Some(ActiveModal::DryRunPreview);
                ui.close();
            }
        }
    });

    if !compact_header {
        ui.menu_button(catalog.tr("Import"), |ui| {
            ui.label(
                RichText::new("IMPORT CONTACTS")
                    .font(semibold_font(10.0))
                    .color(palette.text_muted),
            );
            if ui.button("CSV or vCard (.csv, .vcf)...").clicked() {
                out.host_actions.push(HostAction::PickImportFile);
                ui.close();
            }
            if ui
                .button("LinkedIn Connections (Connections.csv)...")
                .clicked()
            {
                out.open_modal = Some(ActiveModal::LinkedInImport);
                ui.close();
            }
        });
    }

    if !compact_header
        && ui
            .button(catalog.tr("Smart Fill"))
            .on_hover_text("Parse contact from email signature")
            .clicked()
    {
        out.open_modal = Some(ActiveModal::SmartFill);
    }
}

fn render_display_menu(
    ui: &mut Ui,
    state: &mut UiState,
    catalog: &Catalog,
    palette: &ThemePalette,
) {
    ui.menu_button("Display", |ui| {
        ui.set_min_width(220.0);
        ui.label(
            RichText::new("APPEARANCE")
                .font(semibold_font(10.0))
                .color(palette.text_muted),
        );
        ui.horizontal(|ui| {
            ui.selectable_value(&mut state.theme_mode, ThemeMode::Light, catalog.tr("Light"));
            ui.selectable_value(&mut state.theme_mode, ThemeMode::Dark, catalog.tr("Dark"));
            ui.selectable_value(&mut state.theme_mode, ThemeMode::Auto, catalog.tr("Auto"));
        });

        ui.add_space(6.0);
        ui.label(
            RichText::new("ROW DENSITY")
                .font(semibold_font(10.0))
                .color(palette.text_muted),
        );
        ui.horizontal(|ui| {
            ui.selectable_value(&mut state.density, RowDensity::Comfy, catalog.tr("Comfy"));
            ui.selectable_value(
                &mut state.density,
                RowDensity::Compact,
                catalog.tr("Compact"),
            );
        });

        ui.add_space(6.0);
        ui.label(
            RichText::new("NAME FORMAT & SORT")
                .font(semibold_font(10.0))
                .color(palette.text_muted),
        );
        ui.horizontal(|ui| {
            ui.selectable_value(
                &mut state.name_format,
                NameFormat::FirstLast,
                catalog.tr("First Last"),
            );
            ui.selectable_value(
                &mut state.name_format,
                NameFormat::LastFirst,
                catalog.tr("Last, First"),
            );
        });
        ui.horizontal(|ui| {
            ui.selectable_value(&mut state.sort_column, SortColumn::Name, "Name");
            ui.selectable_value(&mut state.sort_column, SortColumn::Company, "Company");
            ui.selectable_value(&mut state.sort_column, SortColumn::Updated, "Updated");
            if ui
                .small_button(if state.sort_dir == SortDir::Asc {
                    "↑"
                } else {
                    "↓"
                })
                .clicked()
            {
                state.sort_dir = match state.sort_dir {
                    SortDir::Asc => SortDir::Desc,
                    SortDir::Desc => SortDir::Asc,
                };
            }
        });

        ui.separator();
        ui.label(
            RichText::new("VISIBLE COLUMNS")
                .font(semibold_font(10.0))
                .color(palette.text_muted),
        );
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
}
