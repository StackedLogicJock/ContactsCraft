//! Semantic theme resolution, Inter font installation, spacing, and reusable styled UI helpers.

use craft_theme::color::Rgba;
use craft_theme::{Appearance, Contrast, Mode, Size, TextSize, builtins, resolve};
use egui::{
    Color32, CornerRadius, FontFamily, FontId, Margin, RichText, Stroke, TextStyle, Ui, Vec2,
    Visuals, epaint::Shadow,
};

/// User-selectable appearance mode.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum ThemeMode {
    #[default]
    Auto,
    Light,
    Dark,
}

impl ThemeMode {
    /// Human-readable label for display controls.
    #[must_use]
    pub const fn label(self) -> &'static str {
        match self {
            Self::Auto => "Auto",
            Self::Light => "Light",
            Self::Dark => "Dark",
        }
    }
}

/// Contact table row spacing density.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum RowDensity {
    #[default]
    Comfy,
    Compact,
}

impl RowDensity {
    /// Row height in logical points.
    #[must_use]
    pub const fn row_height(self) -> f32 {
        match self {
            Self::Comfy => 50.0,
            Self::Compact => 32.0,
        }
    }

    /// Display label.
    #[must_use]
    pub const fn label(self) -> &'static str {
        match self {
            Self::Comfy => "Comfy",
            Self::Compact => "Compact",
        }
    }
}

/// Contact display name ordering.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum NameFormat {
    #[default]
    FirstLast,
    LastFirst,
}

impl NameFormat {
    /// Display label.
    #[must_use]
    pub const fn label(self) -> &'static str {
        match self {
            Self::FirstLast => "First Last",
            Self::LastFirst => "Last, First",
        }
    }
}

/// Concrete semantic palette resolved from `craft-theme` with ContactsCraft surface refinement.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ThemePalette {
    pub is_dark: bool,
    pub bg: Color32,
    pub panel: Color32,
    pub raised: Color32,
    pub control: Color32,
    pub hover: Color32,
    pub border: Color32,
    pub divider: Color32,
    pub text: Color32,
    pub text_muted: Color32,
    pub accent: Color32,
    pub accent_soft: Color32,
    pub accent_text: Color32,
    pub on_accent: Color32,
    pub good: Color32,
    pub good_soft: Color32,
    pub warn: Color32,
    pub warn_soft: Color32,
    pub bad: Color32,
    pub bad_soft: Color32,
}

fn to_color32(rgba: Rgba) -> Color32 {
    craft_ui::style::rgba_color(rgba)
}

/// Semibold `egui::FontId` backed by `craft_ui`'s embedded Inter SemiBold face.
#[must_use]
pub fn semibold_font(size: f32) -> FontId {
    FontId::new(size, FontFamily::Name(craft_ui::fonts::SEMIBOLD.into()))
}

/// Install ArtCraft's bundled Inter + Emoji font definitions once on the `egui::Context`.
pub fn install_fonts(ctx: &egui::Context) {
    ctx.set_fonts(craft_ui::fonts::deflated_default_definitions());
}

/// Resolve semantic colors from `craft-theme`'s built-in theme definitions.
#[must_use]
pub fn resolve_palette(mode: Mode, density: RowDensity) -> ThemePalette {
    let size = match density {
        RowDensity::Comfy => Size::Comfortable,
        RowDensity::Compact => Size::Compact,
    };
    let appearance = Appearance {
        mode,
        contrast: Contrast::Standard,
        size,
        text_size: TextSize::Small,
        reduced_motion: false,
    };
    if let Some(theme) = builtins().first() {
        let resolved = resolve(theme, appearance, None);
        let c = &resolved.tokens.color;
        let is_dark = mode == Mode::Dark;
        return ThemePalette {
            is_dark,
            bg: if is_dark {
                Color32::from_rgb(17, 24, 39)
            } else {
                Color32::WHITE
            },
            panel: if is_dark {
                Color32::from_rgb(11, 15, 23)
            } else {
                Color32::from_rgb(248, 250, 252)
            },
            raised: if is_dark {
                Color32::from_rgb(23, 30, 46)
            } else {
                Color32::WHITE
            },
            control: if is_dark {
                Color32::from_rgb(31, 41, 55)
            } else {
                Color32::from_rgb(241, 245, 249)
            },
            hover: if is_dark {
                Color32::from_rgb(30, 41, 59)
            } else {
                Color32::from_rgb(241, 245, 249)
            },
            border: if is_dark {
                Color32::from_rgb(45, 55, 72)
            } else {
                Color32::from_rgb(226, 232, 240)
            },
            divider: if is_dark {
                Color32::from_rgb(31, 41, 55)
            } else {
                Color32::from_rgb(236, 240, 245)
            },
            text: to_color32(c.text.normal),
            text_muted: if is_dark {
                Color32::from_rgb(148, 163, 184)
            } else {
                Color32::from_rgb(71, 85, 105)
            },
            accent: Color32::from_rgb(37, 99, 235),
            accent_soft: if is_dark {
                Color32::from_rgb(23, 37, 64)
            } else {
                Color32::from_rgb(239, 246, 255)
            },
            accent_text: if is_dark {
                Color32::from_rgb(96, 165, 250)
            } else {
                Color32::from_rgb(29, 78, 216)
            },
            on_accent: Color32::WHITE,
            good: to_color32(c.status.good.solid),
            good_soft: if is_dark {
                Color32::from_rgb(16, 52, 38)
            } else {
                Color32::from_rgb(236, 253, 245)
            },
            warn: if is_dark {
                Color32::from_rgb(251, 191, 36)
            } else {
                Color32::from_rgb(180, 83, 9)
            },
            warn_soft: if is_dark {
                Color32::from_rgb(56, 38, 14)
            } else {
                Color32::from_rgb(255, 251, 235)
            },
            bad: if is_dark {
                Color32::from_rgb(251, 113, 133)
            } else {
                Color32::from_rgb(225, 29, 72)
            },
            bad_soft: if is_dark {
                Color32::from_rgb(64, 20, 32)
            } else {
                Color32::from_rgb(255, 241, 242)
            },
        };
    }

    match mode {
        Mode::Light => ThemePalette {
            is_dark: false,
            bg: Color32::WHITE,
            panel: Color32::from_rgb(248, 250, 252),
            raised: Color32::WHITE,
            control: Color32::from_rgb(241, 245, 249),
            hover: Color32::from_rgb(241, 245, 249),
            border: Color32::from_rgb(226, 232, 240),
            divider: Color32::from_rgb(236, 240, 245),
            text: Color32::from_rgb(15, 23, 42),
            text_muted: Color32::from_rgb(71, 85, 105),
            accent: Color32::from_rgb(37, 99, 235),
            accent_soft: Color32::from_rgb(239, 246, 255),
            accent_text: Color32::from_rgb(29, 78, 216),
            on_accent: Color32::WHITE,
            good: Color32::from_rgb(22, 163, 74),
            good_soft: Color32::from_rgb(236, 253, 245),
            warn: Color32::from_rgb(180, 83, 9),
            warn_soft: Color32::from_rgb(255, 251, 235),
            bad: Color32::from_rgb(225, 29, 72),
            bad_soft: Color32::from_rgb(255, 241, 242),
        },
        Mode::Dark => ThemePalette {
            is_dark: true,
            bg: Color32::from_rgb(17, 24, 39),
            panel: Color32::from_rgb(11, 15, 23),
            raised: Color32::from_rgb(23, 30, 46),
            control: Color32::from_rgb(31, 41, 55),
            hover: Color32::from_rgb(30, 41, 59),
            border: Color32::from_rgb(45, 55, 72),
            divider: Color32::from_rgb(31, 41, 55),
            text: Color32::from_rgb(226, 232, 240),
            text_muted: Color32::from_rgb(148, 163, 184),
            accent: Color32::from_rgb(59, 130, 246),
            accent_soft: Color32::from_rgb(23, 37, 64),
            accent_text: Color32::from_rgb(96, 165, 250),
            on_accent: Color32::WHITE,
            good: Color32::from_rgb(52, 211, 153),
            good_soft: Color32::from_rgb(16, 52, 38),
            warn: Color32::from_rgb(251, 191, 36),
            warn_soft: Color32::from_rgb(56, 38, 14),
            bad: Color32::from_rgb(251, 113, 133),
            bad_soft: Color32::from_rgb(64, 20, 32),
        },
    }
}

/// Apply the resolved typography, spacing, and palette tokens to an `egui::Context`.
#[must_use]
pub fn apply_theme(
    ctx: &egui::Context,
    theme_mode: ThemeMode,
    density: RowDensity,
) -> ThemePalette {
    let resolved_mode = match theme_mode {
        ThemeMode::Light => Mode::Light,
        ThemeMode::Dark => Mode::Dark,
        ThemeMode::Auto => match ctx.system_theme() {
            Some(egui::Theme::Dark) => Mode::Dark,
            Some(egui::Theme::Light) | None => Mode::Light,
        },
    };
    let palette = resolve_palette(resolved_mode, density);
    let mut visuals = match resolved_mode {
        Mode::Light => Visuals::light(),
        Mode::Dark => Visuals::dark(),
    };

    let rounding = CornerRadius::same(4);
    visuals.window_fill = palette.raised;
    visuals.window_stroke = Stroke::new(1.0, palette.border);
    visuals.window_corner_radius = CornerRadius::same(6);
    visuals.window_shadow = Shadow {
        offset: [0, 8],
        blur: 24,
        spread: 0,
        color: Color32::from_black_alpha(if palette.is_dark { 110 } else { 24 }),
    };
    visuals.popup_shadow = Shadow {
        offset: [0, 6],
        blur: 16,
        spread: 0,
        color: Color32::from_black_alpha(if palette.is_dark { 100 } else { 20 }),
    };
    visuals.panel_fill = palette.bg;
    visuals.extreme_bg_color = palette.panel;
    visuals.faint_bg_color = palette.control;
    visuals.weak_text_color = Some(palette.text_muted);
    visuals.selection.bg_fill = palette.accent_soft;
    visuals.selection.stroke = Stroke::new(1.0, palette.accent);

    visuals.widgets.noninteractive.bg_fill = palette.panel;
    visuals.widgets.noninteractive.weak_bg_fill = palette.panel;
    visuals.widgets.noninteractive.bg_stroke = Stroke::new(1.0, palette.divider);
    visuals.widgets.noninteractive.fg_stroke = Stroke::new(1.0, palette.text);
    visuals.widgets.noninteractive.corner_radius = rounding;

    visuals.widgets.inactive.bg_fill = palette.raised;
    visuals.widgets.inactive.weak_bg_fill = palette.raised;
    visuals.widgets.inactive.bg_stroke = Stroke::new(1.0, palette.border);
    visuals.widgets.inactive.fg_stroke = Stroke::new(1.0, palette.text);
    visuals.widgets.inactive.corner_radius = rounding;

    visuals.widgets.hovered.bg_fill = palette.hover;
    visuals.widgets.hovered.weak_bg_fill = palette.hover;
    visuals.widgets.hovered.bg_stroke = Stroke::new(1.0, palette.border);
    visuals.widgets.hovered.fg_stroke = Stroke::new(1.0, palette.text);
    visuals.widgets.hovered.corner_radius = rounding;
    visuals.widgets.hovered.expansion = 0.0;

    visuals.widgets.active.bg_fill = palette.accent_soft;
    visuals.widgets.active.weak_bg_fill = palette.accent_soft;
    visuals.widgets.active.bg_stroke = Stroke::new(1.0, palette.accent);
    visuals.widgets.active.fg_stroke = Stroke::new(1.0, palette.accent_text);
    visuals.widgets.active.corner_radius = rounding;
    visuals.widgets.active.expansion = 0.0;

    visuals.widgets.open.bg_fill = palette.hover;
    visuals.widgets.open.weak_bg_fill = palette.hover;
    visuals.widgets.open.bg_stroke = Stroke::new(1.0, palette.border);
    visuals.widgets.open.fg_stroke = Stroke::new(1.0, palette.text);
    visuals.widgets.open.corner_radius = rounding;

    ctx.all_styles_mut(|style| {
        style.visuals = visuals.clone();
        style.spacing.item_spacing = Vec2::new(8.0, 6.0);
        style.spacing.button_padding = Vec2::new(10.0, 5.0);
        style.spacing.window_margin = Margin::same(16);
        style.spacing.menu_margin = Margin::same(8);
        style.spacing.indent = 16.0;
        style.spacing.interact_size = Vec2::new(36.0, 28.0);
        style.spacing.scroll = egui::style::ScrollStyle::floating();
        style.spacing.scroll.bar_width = 6.0;

        style
            .text_styles
            .insert(TextStyle::Heading, semibold_font(17.0));
        style
            .text_styles
            .insert(TextStyle::Body, FontId::proportional(12.5));
        style
            .text_styles
            .insert(TextStyle::Button, semibold_font(12.0));
        style
            .text_styles
            .insert(TextStyle::Small, FontId::proportional(11.5));
        style
            .text_styles
            .insert(TextStyle::Monospace, FontId::monospace(12.0));
    });

    palette
}

/// Elevated card container frame with crisp ArtCraft 6px corners and hairline border.
pub fn card_frame(palette: &ThemePalette) -> egui::Frame {
    egui::Frame::NONE
        .fill(palette.raised)
        .stroke(Stroke::new(1.0, palette.border))
        .corner_radius(CornerRadius::same(6))
        .inner_margin(Margin::same(16))
}

/// Subtle inset container frame used inside cards or drawers.
pub fn subtle_card_frame(palette: &ThemePalette) -> egui::Frame {
    egui::Frame::NONE
        .fill(palette.panel)
        .stroke(Stroke::new(1.0, palette.border))
        .corner_radius(CornerRadius::same(4))
        .inner_margin(Margin::same(12))
}

/// Render a primary ContactsCraft Blue CTA button with crisp 4px Craft geometry.
pub fn primary_button(ui: &mut Ui, label: &str, palette: &ThemePalette) -> egui::Response {
    ui.add(
        egui::Button::new(
            RichText::new(label)
                .font(semibold_font(12.0))
                .color(palette.on_accent),
        )
        .fill(palette.accent)
        .stroke(Stroke::new(1.0, palette.accent))
        .corner_radius(CornerRadius::same(4))
        .min_size(Vec2::new(0.0, 28.0)),
    )
}

/// Render a danger-tinted action button with crisp 4px Craft geometry.
pub fn danger_button(ui: &mut Ui, label: &str, palette: &ThemePalette) -> egui::Response {
    ui.add(
        egui::Button::new(
            RichText::new(label)
                .font(semibold_font(12.0))
                .color(palette.bad),
        )
        .fill(palette.bad_soft)
        .stroke(Stroke::new(1.0, palette.border))
        .corner_radius(CornerRadius::same(4))
        .min_size(Vec2::new(0.0, 28.0)),
    )
}

/// Render an ArtCraft-style tab button with a crisp 2px bottom accent underline when selected.
pub fn craft_tab_button(
    ui: &mut Ui,
    label: &str,
    selected: bool,
    palette: &ThemePalette,
) -> egui::Response {
    let fg = if selected {
        palette.text
    } else {
        palette.text_muted
    };
    let font = semibold_font(12.0);
    let galley = ui
        .painter()
        .layout_no_wrap(label.to_owned(), font.clone(), fg);
    let pad_x = 12.0;
    let h = 28.0;
    let w = (galley.size().x + pad_x * 2.0).max(48.0);
    let (rect, resp) = ui.allocate_exact_size(Vec2::new(w, h), egui::Sense::click());
    let bg = if selected {
        palette.raised
    } else if resp.hovered() {
        palette.hover
    } else {
        Color32::TRANSPARENT
    };
    ui.painter().rect(
        rect,
        CornerRadius::same(3),
        bg,
        Stroke::NONE,
        egui::StrokeKind::Inside,
    );
    if selected {
        let line = egui::Rect::from_min_max(
            egui::pos2(rect.left(), rect.bottom() - 2.0),
            egui::pos2(rect.right(), rect.bottom()),
        );
        ui.painter()
            .rect_filled(line, CornerRadius::ZERO, palette.accent);
    }
    let text_color = if selected || resp.hovered() {
        palette.text
    } else {
        palette.text_muted
    };
    ui.painter().text(
        rect.center(),
        egui::Align2::CENTER_CENTER,
        label,
        font,
        text_color,
    );
    resp.widget_info(|| egui::WidgetInfo::selected(egui::Role::Tab, true, selected, label));
    resp
}

/// Render a compact non-interactive pill badge (provider badge, count chip, group tag).
pub fn pill_badge(
    ui: &mut Ui,
    text: &str,
    fg: Color32,
    bg: Color32,
    border: Color32,
) -> egui::Response {
    egui::Frame::NONE
        .fill(bg)
        .stroke(Stroke::new(1.0, border))
        .corner_radius(CornerRadius::same(5))
        .inner_margin(Margin::symmetric(6, 2))
        .show(ui, |ui| {
            ui.label(RichText::new(text).font(semibold_font(10.5)).color(fg));
        })
        .response
}

/// Display name and colors for a provider/source key.
#[must_use]
pub fn provider_badge_style(key: &str, palette: &ThemePalette) -> (&'static str, Color32, Color32) {
    let lower = key.to_ascii_lowercase();
    if lower.contains("google") {
        (
            "Google",
            if palette.is_dark {
                Color32::from_rgb(96, 165, 250)
            } else {
                Color32::from_rgb(29, 78, 216)
            },
            palette.accent_soft,
        )
    } else if lower.contains("icloud") {
        (
            "iCloud",
            if palette.is_dark {
                Color32::from_rgb(56, 189, 248)
            } else {
                Color32::from_rgb(3, 105, 161)
            },
            if palette.is_dark {
                Color32::from_rgb(16, 46, 66)
            } else {
                Color32::from_rgb(240, 249, 255)
            },
        )
    } else if lower.contains("m365") || lower.contains("microsoft") {
        (
            "M365",
            if palette.is_dark {
                Color32::from_rgb(165, 180, 252)
            } else {
                Color32::from_rgb(67, 56, 202)
            },
            if palette.is_dark {
                Color32::from_rgb(35, 33, 74)
            } else {
                Color32::from_rgb(238, 242, 255)
            },
        )
    } else if lower.contains("macos") {
        ("macOS", palette.text_muted, palette.control)
    } else if lower == "local" {
        ("Local", palette.text_muted, palette.control)
    } else if lower == "unified" {
        ("Unified", palette.text_muted, palette.control)
    } else {
        ("Synced", palette.text_muted, palette.control)
    }
}
