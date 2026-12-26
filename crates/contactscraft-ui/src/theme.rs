//! Semantic theme resolution powered by `craft-theme` and `craft-ui`.

use craft_theme::color::Rgba;
use craft_theme::{Appearance, Contrast, Mode, Size, TextSize, builtins, resolve};
use egui::{Color32, CornerRadius, Stroke, Visuals};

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
            Self::Comfy => 44.0,
            Self::Compact => 26.0,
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

/// Concrete semantic palette resolved from `craft-theme`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ThemePalette {
    pub bg: Color32,
    pub panel: Color32,
    pub raised: Color32,
    pub control: Color32,
    pub border: Color32,
    pub divider: Color32,
    pub text: Color32,
    pub text_muted: Color32,
    pub accent: Color32,
    pub accent_soft: Color32,
    pub accent_text: Color32,
    pub on_accent: Color32,
    pub good: Color32,
    pub warn: Color32,
    pub bad: Color32,
}

fn to_color32(rgba: Rgba) -> Color32 {
    craft_ui::style::rgba_color(rgba)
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
        return ThemePalette {
            bg: to_color32(c.surface.background),
            panel: to_color32(c.surface.panel),
            raised: to_color32(c.surface.raised),
            control: to_color32(c.surface.control),
            border: to_color32(c.line.border),
            divider: to_color32(c.line.divider),
            text: to_color32(c.text.normal),
            text_muted: to_color32(c.text.muted),
            accent: to_color32(c.accent.fill),
            accent_soft: to_color32(c.accent.soft),
            accent_text: to_color32(c.accent.text),
            on_accent: to_color32(c.text.on_accent_fill),
            good: to_color32(c.status.good.solid),
            warn: to_color32(c.status.warn.solid),
            bad: to_color32(c.status.bad.solid),
        };
    }

    // Fallback palette only if builtins() were ever empty.
    match mode {
        Mode::Light => ThemePalette {
            bg: Color32::from_rgb(248, 249, 251),
            panel: Color32::from_rgb(241, 243, 247),
            raised: Color32::WHITE,
            control: Color32::from_rgb(233, 236, 242),
            border: Color32::from_rgb(210, 215, 224),
            divider: Color32::from_rgb(224, 228, 235),
            text: Color32::from_rgb(24, 28, 36),
            text_muted: Color32::from_rgb(92, 100, 114),
            accent: Color32::from_rgb(59, 91, 219),
            accent_soft: Color32::from_rgb(226, 233, 253),
            accent_text: Color32::from_rgb(47, 74, 184),
            on_accent: Color32::WHITE,
            good: Color32::from_rgb(47, 158, 104),
            warn: Color32::from_rgb(224, 159, 36),
            bad: Color32::from_rgb(214, 69, 69),
        },
        Mode::Dark => ThemePalette {
            bg: Color32::from_rgb(22, 24, 29),
            panel: Color32::from_rgb(28, 31, 38),
            raised: Color32::from_rgb(35, 39, 48),
            control: Color32::from_rgb(44, 49, 60),
            border: Color32::from_rgb(62, 68, 82),
            divider: Color32::from_rgb(46, 51, 62),
            text: Color32::from_rgb(235, 238, 244),
            text_muted: Color32::from_rgb(152, 160, 176),
            accent: Color32::from_rgb(92, 124, 250),
            accent_soft: Color32::from_rgb(36, 48, 88),
            accent_text: Color32::from_rgb(145, 167, 255),
            on_accent: Color32::WHITE,
            good: Color32::from_rgb(64, 192, 128),
            warn: Color32::from_rgb(245, 185, 66),
            bad: Color32::from_rgb(240, 101, 101),
        },
    }
}

/// Apply the resolved `craft-theme` palette to an `egui::Context`.
#[must_use]
pub fn apply_theme(
    ctx: &egui::Context,
    theme_mode: ThemeMode,
    density: RowDensity,
) -> ThemePalette {
    let resolved_mode = match theme_mode {
        ThemeMode::Light => Mode::Light,
        ThemeMode::Dark => Mode::Dark,
        ThemeMode::Auto => {
            if ctx.global_style().visuals.dark_mode {
                Mode::Dark
            } else {
                Mode::Light
            }
        }
    };
    let palette = resolve_palette(resolved_mode, density);
    let mut visuals = match resolved_mode {
        Mode::Light => Visuals::light(),
        Mode::Dark => Visuals::dark(),
    };
    visuals.window_fill = palette.raised;
    visuals.panel_fill = palette.bg;
    visuals.extreme_bg_color = palette.panel;
    visuals.faint_bg_color = palette.control;
    visuals.selection.bg_fill = palette.accent_soft;
    visuals.selection.stroke = Stroke::new(1.0, palette.accent);
    visuals.widgets.noninteractive.bg_fill = palette.panel;
    visuals.widgets.noninteractive.bg_stroke = Stroke::new(1.0, palette.divider);
    visuals.widgets.noninteractive.fg_stroke = Stroke::new(1.0, palette.text);
    visuals.widgets.inactive.bg_fill = palette.control;
    visuals.widgets.inactive.bg_stroke = Stroke::new(1.0, palette.border);
    visuals.widgets.inactive.fg_stroke = Stroke::new(1.0, palette.text);
    visuals.widgets.inactive.corner_radius = CornerRadius::same(6);
    visuals.widgets.hovered.bg_fill = palette.accent_soft;
    visuals.widgets.hovered.bg_stroke = Stroke::new(1.0, palette.accent);
    visuals.widgets.hovered.fg_stroke = Stroke::new(1.0, palette.text);
    visuals.widgets.active.bg_fill = palette.accent;
    visuals.widgets.active.fg_stroke = Stroke::new(1.0, palette.on_accent);
    ctx.set_visuals(visuals);
    palette
}
