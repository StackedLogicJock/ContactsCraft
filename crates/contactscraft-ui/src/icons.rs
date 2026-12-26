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
            // V1 warm-brown macOS Contacts book with cream page, person silhouette, and colored index tabs.
            let cover = Rect::from_min_max(
                pos2(rect.left() + s * 0.12, rect.top() + s * 0.10),
                pos2(rect.left() + s * 0.77, rect.bottom() - s * 0.10),
            );
            p.rect_filled(
                cover,
                CornerRadius::same((s * 0.11).max(2.0) as u8),
                Color32::from_rgb(139, 111, 78),
            );
            let page = cover.shrink(s * 0.06);
            p.rect_filled(
                page,
                CornerRadius::same((s * 0.07).max(1.0) as u8),
                Color32::from_rgb(248, 245, 240),
            );
            let person = Color32::from_rgb(100, 116, 139);
            let cx = page.center().x;
            p.circle_filled(
                pos2(cx, page.top() + page.height() * 0.34),
                s * 0.10,
                person,
            );
            let shoulders = Rect::from_center_size(
                pos2(cx, page.top() + page.height() * 0.67),
                vec2(s * 0.30, s * 0.16),
            );
            p.rect_filled(
                shoulders,
                CornerRadius::same((s * 0.08).max(1.0) as u8),
                person,
            );
            // Right-edge colored index tabs (blue, green, amber).
            let tab_x = cover.right();
            let tab_w = (s * 0.11).max(1.8);
            let tab_h = (s * 0.15).max(2.2);
            let tab_cr = CornerRadius {
                nw: 0,
                sw: 0,
                ne: (s * 0.04).max(1.0) as u8,
                se: (s * 0.04).max(1.0) as u8,
            };
            let tabs = [
                (0.19, Color32::from_rgb(59, 130, 246)),
                (0.38, Color32::from_rgb(34, 197, 94)),
                (0.57, Color32::from_rgb(245, 158, 11)),
            ];
            for (y_frac, color) in tabs {
                p.rect_filled(
                    Rect::from_min_size(pos2(tab_x, rect.top() + s * y_frac), vec2(tab_w, tab_h)),
                    tab_cr,
                    color,
                );
            }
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

/// Crisp V1-parity monochrome vector icons for sidebar navigation, header actions, and modals.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum UiIcon {
    Dashboard,
    Users,
    Pin,
    GitMerge,
    PhoneOff,
    MailWarning,
    Building,
    Unlink,
    Bookmark,
    Folder,
    Cloud,
    Archive,
    Trash,
    Activity,
    HelpCircle,
    Sparkles,
    RefreshCw,
    Sliders,
    Settings,
    Download,
    Upload,
    ChevronRight,
    ChevronDown,
}

/// Paint the V1 ContactsCraft app emblem (indigo rounded square, white address book with lavender tabs, and sky-blue sync badge).
pub fn paint_app_logo(ui: &mut Ui, size: f32) {
    let (rect, _) = ui.allocate_exact_size(Vec2::splat(size), Sense::hover());
    paint_app_logo_in_rect(ui, rect);
}

/// Paint the V1 ContactsCraft app emblem inside an existing square `rect`.
pub fn paint_app_logo_in_rect(ui: &Ui, rect: Rect) {
    let p = ui.painter();
    let s = rect.width().min(rect.height());
    let pt = |x: f32, y: f32| pos2(rect.left() + s * x, rect.top() + s * y);

    // Rounded indigo-blue background approximating the V1 gradient (#3B82F6 -> #4F46E5 -> #1E3A8A).
    let bg_rect = rect.shrink(s * 0.03);
    let bg_cr = CornerRadius::same((s * 0.22).max(4.0) as u8);
    p.rect_filled(bg_rect, bg_cr, Color32::from_rgb(79, 70, 229));
    // Subtle top-left blue highlight band for depth.
    let highlight =
        Rect::from_min_max(bg_rect.min, pos2(bg_rect.right(), bg_rect.top() + s * 0.42));
    p.rect_filled(
        highlight,
        CornerRadius {
            nw: (s * 0.22).max(4.0) as u8,
            ne: (s * 0.22).max(4.0) as u8,
            sw: 0,
            se: 0,
        },
        Color32::from_rgba_unmultiplied(59, 130, 246, 120),
    );

    // White address book card.
    let book = Rect::from_min_max(pt(0.258, 0.195), pt(0.680, 0.758));
    p.rect_filled(
        book,
        CornerRadius::same((s * 0.075).max(1.5) as u8),
        Color32::WHITE,
    );

    // Three right-edge lavender index tabs.
    let tab_cr = CornerRadius::same((s * 0.025).max(1.0) as u8);
    p.rect_filled(
        Rect::from_min_max(pt(0.680, 0.266), pt(0.742, 0.367)),
        tab_cr,
        Color32::from_rgb(224, 231, 255),
    );
    p.rect_filled(
        Rect::from_min_max(pt(0.680, 0.398), pt(0.742, 0.500)),
        tab_cr,
        Color32::from_rgb(199, 210, 254),
    );
    p.rect_filled(
        Rect::from_min_max(pt(0.680, 0.531), pt(0.742, 0.633)),
        tab_cr,
        Color32::from_rgb(199, 210, 254),
    );

    // Dark-indigo person head & shoulders.
    let person = Color32::from_rgb(49, 46, 129);
    p.circle_filled(pt(0.469, 0.383), s * 0.082, person);
    let body = Rect::from_min_max(pt(0.328, 0.500), pt(0.609, 0.625));
    p.rect_filled(
        body,
        CornerRadius {
            nw: (s * 0.11).max(2.0) as u8,
            ne: (s * 0.11).max(2.0) as u8,
            sw: (s * 0.02).max(1.0) as u8,
            se: (s * 0.02).max(1.0) as u8,
        },
        person,
    );

    // Sky-blue circular sync badge in the bottom-right corner.
    let bc = pt(0.695, 0.695);
    let br = s * 0.155;
    p.circle_filled(bc, br, Color32::from_rgb(14, 165, 233));
    p.circle_stroke(
        bc,
        br,
        Stroke::new((s * 0.032).max(1.0), Color32::from_rgb(30, 58, 138)),
    );
    let arrow_sw = (s * 0.036).max(1.0);
    let ar = br * 0.50;
    paint_arc(p, bc, ar, -0.85 * PI, -0.15 * PI, arrow_sw, Color32::WHITE);
    paint_arc(p, bc, ar, 0.15 * PI, 0.85 * PI, arrow_sw, Color32::WHITE);
}

/// Paint a smooth animated circular sync spinner and request continuous repaint while visible.
pub fn paint_spinner(ui: &mut Ui, size: f32, color: Color32) {
    let (rect, _) = ui.allocate_exact_size(Vec2::splat(size), Sense::hover());
    paint_spinner_in_rect(ui, rect, color);
}

/// Paint a smooth animated circular sync spinner inside an existing square `rect`.
pub fn paint_spinner_in_rect(ui: &Ui, rect: Rect, color: Color32) {
    let t = ui.ctx().input(|i| i.time) as f32;
    let angle = t * 5.2;
    let radius = (rect.width().min(rect.height()) * 0.36).max(2.5);
    let sw = (rect.width().min(rect.height()) * 0.14).clamp(1.3, 2.2);
    // Faint background track.
    ui.painter().circle_stroke(
        rect.center(),
        radius,
        Stroke::new(
            sw,
            Color32::from_rgba_unmultiplied(color.r(), color.g(), color.b(), 55),
        ),
    );
    paint_arc(
        ui.painter(),
        rect.center(),
        radius,
        angle,
        angle + 1.45 * PI,
        sw,
        color,
    );
    ui.ctx().request_repaint();
}

/// Allocate a square `size × size` box and paint a crisp `UiIcon`.
pub fn paint_ui_icon(ui: &mut Ui, icon: UiIcon, size: f32, color: Color32) {
    let (rect, _) = ui.allocate_exact_size(Vec2::splat(size), Sense::hover());
    paint_ui_icon_in_rect(ui, rect, icon, color);
}

/// Paint a crisp monochrome `UiIcon` inside an existing square `rect`.
pub fn paint_ui_icon_in_rect(ui: &Ui, rect: Rect, icon: UiIcon, color: Color32) {
    let p = ui.painter();
    let s = rect.width().min(rect.height());
    let stroke = Stroke::new((s * 0.095).clamp(1.15, 1.8), color);
    if !paint_nav_ui_icon(p, rect, s, stroke, icon, color) {
        paint_action_ui_icon(p, rect, s, stroke, icon, color);
    }
}

fn paint_nav_ui_icon(
    p: &egui::Painter,
    rect: Rect,
    s: f32,
    stroke: Stroke,
    icon: UiIcon,
    color: Color32,
) -> bool {
    let pt = |x: f32, y: f32| pos2(rect.left() + s * x, rect.top() + s * y);
    match icon {
        UiIcon::Dashboard => {
            let r = CornerRadius::same(1);
            let boxes = [
                (0.14, 0.14, 0.31, 0.31),
                (0.55, 0.14, 0.31, 0.31),
                (0.14, 0.55, 0.31, 0.31),
                (0.55, 0.55, 0.31, 0.31),
            ];
            for (x, y, w, h) in boxes {
                p.rect_stroke(
                    Rect::from_min_size(pt(x, y), vec2(s * w, s * h)),
                    r,
                    stroke,
                    egui::StrokeKind::Inside,
                );
            }
        }
        UiIcon::Users => {
            p.circle_stroke(pt(0.40, 0.33), s * 0.14, stroke);
            paint_arc(
                p,
                pt(0.40, 0.84),
                s * 0.25,
                -0.92 * PI,
                -0.08 * PI,
                stroke.width,
                color,
            );
            p.circle_stroke(pt(0.70, 0.37), s * 0.10, stroke);
            paint_arc(
                p,
                pt(0.70, 0.82),
                s * 0.19,
                -0.78 * PI,
                -0.15 * PI,
                stroke.width,
                color,
            );
        }
        UiIcon::Pin => {
            p.line_segment([pt(0.50, 0.86), pt(0.50, 0.58)], stroke);
            p.line_segment([pt(0.24, 0.58), pt(0.76, 0.58)], stroke);
            p.add(Shape::line(
                vec![
                    pt(0.32, 0.58),
                    pt(0.37, 0.22),
                    pt(0.63, 0.22),
                    pt(0.68, 0.58),
                ],
                stroke,
            ));
            p.line_segment([pt(0.30, 0.22), pt(0.70, 0.22)], stroke);
        }
        UiIcon::GitMerge => {
            p.circle_stroke(pt(0.30, 0.26), s * 0.10, stroke);
            p.circle_stroke(pt(0.30, 0.76), s * 0.10, stroke);
            p.circle_stroke(pt(0.72, 0.62), s * 0.10, stroke);
            p.line_segment([pt(0.30, 0.36), pt(0.30, 0.66)], stroke);
            p.add(Shape::line(
                vec![pt(0.30, 0.36), pt(0.42, 0.54), pt(0.62, 0.60)],
                stroke,
            ));
        }
        UiIcon::PhoneOff => {
            p.add(Shape::line(
                vec![
                    pt(0.28, 0.24),
                    pt(0.24, 0.42),
                    pt(0.36, 0.62),
                    pt(0.58, 0.76),
                    pt(0.76, 0.72),
                ],
                stroke,
            ));
            p.line_segment([pt(0.18, 0.18), pt(0.82, 0.82)], stroke);
        }
        UiIcon::MailWarning => {
            p.rect_stroke(
                Rect::from_min_max(pt(0.14, 0.24), pt(0.86, 0.76)),
                CornerRadius::same(2),
                stroke,
                egui::StrokeKind::Inside,
            );
            p.add(Shape::line(
                vec![pt(0.16, 0.28), pt(0.50, 0.54), pt(0.84, 0.28)],
                stroke,
            ));
            p.circle_filled(pt(0.82, 0.24), s * 0.09, color);
        }
        UiIcon::Building => {
            p.rect_stroke(
                Rect::from_min_max(pt(0.22, 0.16), pt(0.78, 0.86)),
                CornerRadius::same(1),
                stroke,
                egui::StrokeKind::Inside,
            );
            p.line_segment([pt(0.14, 0.86), pt(0.86, 0.86)], stroke);
            for y in [0.32, 0.50, 0.68] {
                p.line_segment([pt(0.36, y), pt(0.44, y)], stroke);
                p.line_segment([pt(0.56, y), pt(0.64, y)], stroke);
            }
        }
        UiIcon::Unlink => {
            p.add(Shape::line(
                vec![pt(0.40, 0.34), pt(0.26, 0.48), pt(0.40, 0.62)],
                stroke,
            ));
            p.add(Shape::line(
                vec![pt(0.60, 0.34), pt(0.74, 0.48), pt(0.60, 0.62)],
                stroke,
            ));
            p.line_segment([pt(0.50, 0.20), pt(0.50, 0.32)], stroke);
            p.line_segment([pt(0.50, 0.68), pt(0.50, 0.80)], stroke);
        }
        UiIcon::Bookmark => {
            p.add(Shape::closed_line(
                vec![
                    pt(0.26, 0.18),
                    pt(0.74, 0.18),
                    pt(0.74, 0.84),
                    pt(0.50, 0.66),
                    pt(0.26, 0.84),
                ],
                stroke,
            ));
        }
        UiIcon::Folder => {
            p.add(Shape::closed_line(
                vec![
                    pt(0.14, 0.26),
                    pt(0.42, 0.26),
                    pt(0.50, 0.36),
                    pt(0.86, 0.36),
                    pt(0.86, 0.78),
                    pt(0.14, 0.78),
                ],
                stroke,
            ));
        }
        _ => return false,
    }
    true
}

fn paint_action_ui_icon(
    p: &egui::Painter,
    rect: Rect,
    s: f32,
    stroke: Stroke,
    icon: UiIcon,
    color: Color32,
) {
    let pt = |x: f32, y: f32| pos2(rect.left() + s * x, rect.top() + s * y);
    match icon {
        UiIcon::Cloud => {
            p.line_segment([pt(0.26, 0.74), pt(0.74, 0.74)], stroke);
            paint_arc(
                p,
                pt(0.28, 0.60),
                s * 0.14,
                0.5 * PI,
                1.45 * PI,
                stroke.width,
                color,
            );
            paint_arc(
                p,
                pt(0.52, 0.46),
                s * 0.20,
                1.05 * PI,
                1.98 * PI,
                stroke.width,
                color,
            );
            paint_arc(
                p,
                pt(0.73, 0.61),
                s * 0.13,
                -0.45 * PI,
                0.5 * PI,
                stroke.width,
                color,
            );
        }
        UiIcon::Archive => {
            p.rect_stroke(
                Rect::from_min_max(pt(0.14, 0.20), pt(0.86, 0.38)),
                CornerRadius::same(1),
                stroke,
                egui::StrokeKind::Inside,
            );
            p.rect_stroke(
                Rect::from_min_max(pt(0.20, 0.38), pt(0.80, 0.82)),
                CornerRadius::same(1),
                stroke,
                egui::StrokeKind::Inside,
            );
            p.line_segment([pt(0.40, 0.54), pt(0.60, 0.54)], stroke);
        }
        UiIcon::Trash => {
            p.line_segment([pt(0.18, 0.28), pt(0.82, 0.28)], stroke);
            p.line_segment([pt(0.38, 0.18), pt(0.62, 0.18)], stroke);
            p.add(Shape::line(
                vec![
                    pt(0.24, 0.28),
                    pt(0.28, 0.82),
                    pt(0.72, 0.82),
                    pt(0.76, 0.28),
                ],
                stroke,
            ));
            p.line_segment([pt(0.42, 0.44), pt(0.42, 0.68)], stroke);
            p.line_segment([pt(0.58, 0.44), pt(0.58, 0.68)], stroke);
        }
        UiIcon::Activity => {
            p.add(Shape::line(
                vec![
                    pt(0.12, 0.54),
                    pt(0.30, 0.54),
                    pt(0.42, 0.24),
                    pt(0.58, 0.78),
                    pt(0.70, 0.54),
                    pt(0.88, 0.54),
                ],
                stroke,
            ));
        }
        UiIcon::HelpCircle => {
            p.circle_stroke(rect.center(), s * 0.38, stroke);
            p.text(
                pos2(rect.center().x, rect.center().y + s * 0.02),
                egui::Align2::CENTER_CENTER,
                "?",
                egui::FontId::proportional(s * 0.58),
                color,
            );
        }
        UiIcon::Sparkles => {
            p.add(Shape::closed_line(
                vec![
                    pt(0.46, 0.16),
                    pt(0.54, 0.42),
                    pt(0.80, 0.50),
                    pt(0.54, 0.58),
                    pt(0.46, 0.84),
                    pt(0.38, 0.58),
                    pt(0.12, 0.50),
                    pt(0.38, 0.42),
                ],
                stroke,
            ));
            p.circle_filled(pt(0.78, 0.24), s * 0.06, color);
        }
        UiIcon::RefreshCw => {
            paint_arc(
                p,
                rect.center(),
                s * 0.32,
                -0.75 * PI,
                0.15 * PI,
                stroke.width,
                color,
            );
            paint_arc(
                p,
                rect.center(),
                s * 0.32,
                0.25 * PI,
                1.15 * PI,
                stroke.width,
                color,
            );
            p.add(Shape::line(
                vec![pt(0.70, 0.22), pt(0.82, 0.36), pt(0.66, 0.40)],
                stroke,
            ));
            p.add(Shape::line(
                vec![pt(0.30, 0.78), pt(0.18, 0.64), pt(0.34, 0.60)],
                stroke,
            ));
        }
        UiIcon::Sliders => {
            p.line_segment([pt(0.16, 0.32), pt(0.84, 0.32)], stroke);
            p.circle_filled(pt(0.38, 0.32), s * 0.10, color);
            p.line_segment([pt(0.16, 0.68), pt(0.84, 0.68)], stroke);
            p.circle_filled(pt(0.66, 0.68), s * 0.10, color);
        }
        UiIcon::Settings => {
            let c = rect.center();
            p.circle_stroke(c, s * 0.17, stroke);
            p.circle_stroke(c, s * 0.30, stroke);
            for i in 0..8 {
                let a = (i as f32) * (PI * 0.25);
                let inner = pos2(c.x + a.cos() * (s * 0.30), c.y + a.sin() * (s * 0.30));
                let outer = pos2(c.x + a.cos() * (s * 0.43), c.y + a.sin() * (s * 0.43));
                p.line_segment([inner, outer], Stroke::new(stroke.width * 1.15, color));
            }
        }
        UiIcon::Download => {
            p.line_segment([pt(0.50, 0.16), pt(0.50, 0.62)], stroke);
            p.add(Shape::line(
                vec![pt(0.30, 0.44), pt(0.50, 0.64), pt(0.70, 0.44)],
                stroke,
            ));
            p.add(Shape::line(
                vec![
                    pt(0.18, 0.66),
                    pt(0.18, 0.82),
                    pt(0.82, 0.82),
                    pt(0.82, 0.66),
                ],
                stroke,
            ));
        }
        UiIcon::Upload => {
            p.line_segment([pt(0.50, 0.64), pt(0.50, 0.18)], stroke);
            p.add(Shape::line(
                vec![pt(0.30, 0.36), pt(0.50, 0.16), pt(0.70, 0.36)],
                stroke,
            ));
            p.add(Shape::line(
                vec![
                    pt(0.18, 0.66),
                    pt(0.18, 0.82),
                    pt(0.82, 0.82),
                    pt(0.82, 0.66),
                ],
                stroke,
            ));
        }
        UiIcon::ChevronRight => {
            p.add(Shape::line(
                vec![pt(0.38, 0.24), pt(0.66, 0.50), pt(0.38, 0.76)],
                stroke,
            ));
        }
        UiIcon::ChevronDown => {
            p.add(Shape::line(
                vec![pt(0.24, 0.38), pt(0.50, 0.66), pt(0.76, 0.38)],
                stroke,
            ));
        }
        _ => {}
    }
}

/// Paint a crisp LinkedIn badge (`#0A66C2` rounded square with white `in` letters).
pub fn paint_linkedin_badge(ui: &mut Ui, size: f32) {
    let (rect, _) = ui.allocate_exact_size(Vec2::splat(size), Sense::hover());
    ui.painter().rect_filled(
        rect,
        CornerRadius::same((size * 0.22).max(3.0) as u8),
        Color32::from_rgb(10, 102, 194),
    );
    ui.painter().text(
        rect.center(),
        egui::Align2::CENTER_CENTER,
        "in",
        crate::theme::semibold_font((size * 0.56).max(9.0)),
        Color32::WHITE,
    );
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
                CornerRadius::same(3),
                track_fill,
                track_stroke,
                egui::StrokeKind::Inside,
            );

            let thumb_side = rect.height() - 4.0;
            let thumb_x = if *on {
                rect.right() - thumb_side - 2.0
            } else {
                rect.left() + 2.0
            };
            let thumb_rect = egui::Rect::from_min_size(
                pos2(thumb_x, rect.top() + 2.0),
                vec2(thumb_side, thumb_side),
            );
            ui.painter()
                .rect_filled(thumb_rect, CornerRadius::same(2), Color32::WHITE);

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
