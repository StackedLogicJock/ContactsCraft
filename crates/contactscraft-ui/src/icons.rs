//! Pure-vector provider logos, crisp UI icons (zero missing-glyph tofu), and pill toggle switches.

use std::f32::consts::PI;

use contactscraft_core::{BackupProvider, ProviderKind};
use egui::{Color32, CornerRadius, Pos2, Rect, Sense, Shape, Stroke, Ui, Vec2, pos2, vec2};

use crate::theme::ThemePalette;

/// Resolve a `ProviderKind` from a source key string (`google-...`, `icloud-...`, `m365-...`, `macos-...`).
#[must_use]
pub fn provider_kind_from_key(key: &str) -> ProviderKind {
    let lower = key.to_ascii_lowercase();
    if lower.contains("google") {
        ProviderKind::Google
    } else if lower.contains("icloud") {
        ProviderKind::ICloud
    } else if lower.contains("m365") || lower.contains("microsoft") || lower.contains("outlook") {
        ProviderKind::M365
    } else if lower.contains("macos") {
        ProviderKind::MacOs
    } else {
        ProviderKind::Local
    }
}

/// Paint a crisp vector icon for a `BackupProvider`.
pub fn paint_backup_provider_icon(
    ui: &mut Ui,
    provider: BackupProvider,
    size: f32,
    palette: &ThemePalette,
) {
    let kind = match provider {
        BackupProvider::Google => ProviderKind::Google,
        BackupProvider::ICloud => ProviderKind::ICloud,
        BackupProvider::M365 => ProviderKind::M365,
        BackupProvider::MacOs => ProviderKind::MacOs,
        BackupProvider::Unified => ProviderKind::Local,
    };
    paint_provider_icon(ui, kind, size, palette);
}

/// Paint a crisp vector logo for Google, Apple iCloud, Microsoft 365, Local macOS, or Local Hub.
pub fn paint_provider_icon(ui: &mut Ui, kind: ProviderKind, size: f32, palette: &ThemePalette) {
    let (rect, _) = ui.allocate_exact_size(Vec2::splat(size), Sense::hover());
    paint_provider_icon_in_rect(ui, rect, kind, palette);
}

/// Paint a provider icon inside an existing square `rect`.
pub fn paint_provider_icon_in_rect(
    ui: &Ui,
    rect: Rect,
    kind: ProviderKind,
    palette: &ThemePalette,
) {
    let p = ui.painter();
    let s = rect.width().min(rect.height());
    let c = rect.center();

    match kind {
        ProviderKind::Google => {
            // 4-color circular G emblem.
            let r = s * 0.38;
            let sw = (s * 0.19).max(1.8);
            paint_arc(
                p,
                c,
                r,
                -0.75 * PI,
                -0.20 * PI,
                sw,
                Color32::from_rgb(234, 67, 53),
            ); // Red
            paint_arc(
                p,
                c,
                r,
                0.72 * PI,
                1.28 * PI,
                sw,
                Color32::from_rgb(251, 188, 5),
            ); // Yellow
            paint_arc(
                p,
                c,
                r,
                0.22 * PI,
                0.78 * PI,
                sw,
                Color32::from_rgb(52, 168, 83),
            ); // Green
            paint_arc(
                p,
                c,
                r,
                -0.05 * PI,
                0.28 * PI,
                sw,
                Color32::from_rgb(66, 133, 244),
            ); // Blue
            p.line_segment(
                [pos2(c.x, c.y), pos2(c.x + r + sw * 0.25, c.y)],
                Stroke::new(sw, Color32::from_rgb(66, 133, 244)),
            );
        }
        ProviderKind::ICloud => {
            // Sky-blue cloud silhouette.
            let fill = if palette.is_dark {
                Color32::from_rgb(56, 189, 248)
            } else {
                Color32::from_rgb(14, 165, 233)
            };
            let base = Rect::from_min_max(
                pos2(rect.left() + s * 0.14, rect.top() + s * 0.50),
                pos2(rect.right() - s * 0.14, rect.bottom() - s * 0.18),
            );
            p.rect_filled(base, CornerRadius::same((s * 0.16) as u8), fill);
            p.circle_filled(
                pos2(rect.left() + s * 0.30, rect.top() + s * 0.56),
                s * 0.20,
                fill,
            );
            p.circle_filled(
                pos2(rect.left() + s * 0.52, rect.top() + s * 0.44),
                s * 0.25,
                fill,
            );
            p.circle_filled(
                pos2(rect.left() + s * 0.73, rect.top() + s * 0.58),
                s * 0.18,
                fill,
            );
        }
        ProviderKind::M365 => {
            // 4-quadrant Microsoft grid logo.
            let pad = s * 0.12;
            let gap = (s * 0.08).max(1.2);
            let tile = (s - pad * 2.0 - gap) * 0.5;
            let x0 = rect.left() + pad;
            let y0 = rect.top() + pad;
            let x1 = x0 + tile + gap;
            let y1 = y0 + tile + gap;
            let cr = CornerRadius::same(1);
            p.rect_filled(
                Rect::from_min_size(pos2(x0, y0), vec2(tile, tile)),
                cr,
                Color32::from_rgb(242, 80, 34),
            );
            p.rect_filled(
                Rect::from_min_size(pos2(x1, y0), vec2(tile, tile)),
                cr,
                Color32::from_rgb(127, 186, 0),
            );
            p.rect_filled(
                Rect::from_min_size(pos2(x0, y1), vec2(tile, tile)),
                cr,
                Color32::from_rgb(0, 164, 239),
            );
            p.rect_filled(
                Rect::from_min_size(pos2(x1, y1), vec2(tile, tile)),
                cr,
                Color32::from_rgb(255, 185, 0),
            );
        }
        ProviderKind::MacOs => {
            // Sleek macOS Contacts card emblem (rounded dark/silver badge with person silhouette).
            let bg = if palette.is_dark {
                Color32::from_rgb(51, 65, 85)
            } else {
                Color32::from_rgb(71, 85, 105)
            };
            let fg = Color32::from_rgb(241, 245, 249);
            let card = rect.shrink(s * 0.08);
            p.rect_filled(card, CornerRadius::same((s * 0.22) as u8), bg);
            // Spine strip on left edge.
            let spine = Rect::from_min_max(card.min, pos2(card.left() + s * 0.16, card.bottom()));
            p.rect_filled(
                spine,
                CornerRadius {
                    nw: (s * 0.22) as u8,
                    sw: (s * 0.22) as u8,
                    ne: 0,
                    se: 0,
                },
                Color32::from_rgb(148, 163, 184),
            );
            // Person head & shoulders.
            let cx = card.center().x + s * 0.06;
            p.circle_filled(pos2(cx, card.top() + card.height() * 0.36), s * 0.13, fg);
            let body = Rect::from_center_size(
                pos2(cx, card.top() + card.height() * 0.72),
                vec2(s * 0.38, s * 0.22),
            );
            p.rect_filled(body, CornerRadius::same((s * 0.11) as u8), fg);
        }
        ProviderKind::Local => {
            // Layered unified hub stack icon.
            let fg = palette.accent_text;
            let sw = (s * 0.10).max(1.3);
            let top_y = rect.top() + s * 0.30;
            let mid_y = rect.center().y + s * 0.04;
            let bot_y = rect.bottom() - s * 0.20;
            let left = rect.left() + s * 0.16;
            let right = rect.right() - s * 0.16;
            p.line_segment([pos2(left, top_y), pos2(right, top_y)], Stroke::new(sw, fg));
            p.line_segment([pos2(left, mid_y), pos2(right, mid_y)], Stroke::new(sw, fg));
            p.line_segment([pos2(left, bot_y), pos2(right, bot_y)], Stroke::new(sw, fg));
        }
    }
}

fn paint_arc(
    painter: &egui::Painter,
    center: Pos2,
    radius: f32,
    start_rad: f32,
    end_rad: f32,
    stroke_w: f32,
    color: Color32,
) {
    let steps = 10usize;
    let mut pts = Vec::with_capacity(steps + 1);
    for i in 0..=steps {
        let t = i as f32 / steps as f32;
        let a = start_rad + (end_rad - start_rad) * t;
        pts.push(pos2(
            center.x + a.cos() * radius,
            center.y + a.sin() * radius,
        ));
    }
    painter.add(Shape::line(pts, Stroke::new(stroke_w, color)));
}

/// Paint a crisp vector magnifying-glass search icon (replaces missing `⌕` glyph).
pub fn paint_search_icon(ui: &mut Ui, size: f32, color: Color32) {
    let (rect, _) = ui.allocate_exact_size(Vec2::splat(size), Sense::hover());
    let p = ui.painter();
    let r = size * 0.28;
    let c = pos2(rect.left() + size * 0.42, rect.top() + size * 0.42);
    p.circle_stroke(c, r, Stroke::new(1.5, color));
    let handle_start = pos2(c.x + r * 0.72, c.y + r * 0.72);
    let handle_end = pos2(rect.right() - size * 0.12, rect.bottom() - size * 0.12);
    p.line_segment([handle_start, handle_end], Stroke::new(1.6, color));
}

/// Paint a crisp 5-point star icon button (replaces missing `★`/`☆` glyph).
pub fn paint_star_button(ui: &mut Ui, size: f32, filled: bool, color: Color32) -> egui::Response {
    let (rect, resp) = ui.allocate_exact_size(Vec2::splat(size), Sense::click());
    let c = rect.center();
    let outer = size * 0.42;
    let inner = outer * 0.44;
    let mut pts = Vec::with_capacity(10);
    for i in 0..10 {
        let angle = -PI * 0.5 + (i as f32) * (PI / 5.0);
        let r = if i % 2 == 0 { outer } else { inner };
        pts.push(pos2(c.x + angle.cos() * r, c.y + angle.sin() * r));
    }
    if filled {
        ui.painter()
            .add(Shape::convex_polygon(pts, color, Stroke::NONE));
    } else {
        ui.painter()
            .add(Shape::closed_line(pts, Stroke::new(1.2, color)));
    }
    resp
}

/// Paint a crisp downward chevron (or filled accent dot when filter is active).
pub fn paint_filter_chevron(ui: &Ui, rect: Rect, active: bool, color: Color32) {
    let p = ui.painter();
    let c = rect.center();
    if active {
        p.circle_filled(c, 3.5, color);
    } else {
        let w = 3.5;
        let h = 2.2;
        p.add(Shape::line(
            vec![
                pos2(c.x - w, c.y - h * 0.5),
                pos2(c.x, c.y + h),
                pos2(c.x + w, c.y - h * 0.5),
            ],
            Stroke::new(1.3, color),
        ));
    }
}

/// Sleek iOS/macOS pill toggle switch widget with accessible role and smooth visual contrast.
pub fn toggle_switch(
    ui: &mut Ui,
    on: &mut bool,
    label: &str,
    palette: &ThemePalette,
) -> egui::Response {
    let mut changed = false;
    let resp = ui
        .horizontal(|ui| {
            ui.spacing_mut().item_spacing.x = 7.0;
            let desired = vec2(34.0, 19.0);
            let (rect, mut sw_resp) = ui.allocate_exact_size(desired, Sense::click());
            if sw_resp.clicked() {
                *on = !*on;
                sw_resp.mark_changed();
                changed = true;
            }
            sw_resp
                .widget_info(|| egui::WidgetInfo::selected(egui::Role::CheckBox, true, *on, label));

            let radius = rect.height() * 0.5;
            let track_fill = if *on {
                palette.accent
            } else if sw_resp.hovered() {
                palette.hover
            } else {
                palette.control
            };
            let track_stroke = if *on {
                Stroke::new(1.0, palette.accent)
            } else {
                Stroke::new(1.0, palette.border)
            };
            ui.painter().rect(
                rect,
                CornerRadius::from(radius),
                track_fill,
                track_stroke,
                egui::StrokeKind::Inside,
            );

            let thumb_r = radius - 2.5;
            let thumb_x = if *on {
                rect.right() - radius
            } else {
                rect.left() + radius
            };
            ui.painter()
                .circle_filled(pos2(thumb_x, rect.center().y), thumb_r, Color32::WHITE);

            if !label.is_empty() {
                let lbl_resp = ui.add(
                    egui::Label::new(egui::RichText::new(label).size(12.0).color(palette.text))
                        .sense(Sense::click()),
                );
                if lbl_resp.clicked() {
                    *on = !*on;
                    changed = true;
                }
            }
            sw_resp
        })
        .inner;

    let mut out = resp;
    if changed {
        out.mark_changed();
    }
    out
}
