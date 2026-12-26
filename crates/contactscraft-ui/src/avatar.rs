//! Cached contact avatar decoding and circular initials badge rendering.

use std::collections::HashMap;

use contactscraft_core::{CanonicalContact, contact_display_name};
use egui::{
    Align2, Color32, ColorImage, Context, CornerRadius, Rect, Sense, Stroke, TextureHandle,
    TextureOptions, Ui, Vec2, pos2,
};
use image::imageops::FilterType;

use crate::theme::ThemePalette;

/// Per-frame texture cache keyed by `contact.avatar_hash` (or contact ID fallback).
#[derive(Default)]
pub struct AvatarCache {
    textures: HashMap<String, Option<TextureHandle>>,
}

impl std::fmt::Debug for AvatarCache {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("AvatarCache")
            .field("cached_entries", &self.textures.len())
            .finish()
    }
}

impl AvatarCache {
    /// Return a cached GPU texture for `contact`'s photo bytes, decoding once on demand.
    pub fn texture_for(
        &mut self,
        ctx: &Context,
        contact: &CanonicalContact,
    ) -> Option<&TextureHandle> {
        let bytes = contact.avatar_bytes.as_deref()?;
        if bytes.is_empty() {
            return None;
        }
        let key = contact
            .avatar_hash
            .clone()
            .unwrap_or_else(|| contact.id.to_string());
        if !self.textures.contains_key(&key) {
            let handle = decode_avatar_texture(ctx, &key, bytes);
            self.textures.insert(key.clone(), handle);
        }
        self.textures.get(&key).and_then(Option::as_ref)
    }

    /// Drop any cached textures (useful in tests or after memory pressure).
    pub fn clear(&mut self) {
        self.textures.clear();
    }
}

fn decode_avatar_texture(ctx: &Context, key: &str, bytes: &[u8]) -> Option<TextureHandle> {
    let img = image::load_from_memory(bytes).ok()?;
    let mut thumb = img.resize_to_fill(96, 96, FilterType::Triangle).to_rgba8();
    let (w, h) = thumb.dimensions();
    let cx = (w as f32 - 1.0) * 0.5;
    let cy = (h as f32 - 1.0) * 0.5;
    let r = (w.min(h) as f32) * 0.5;
    for (x, y, px) in thumb.enumerate_pixels_mut() {
        let dx = x as f32 - cx;
        let dy = y as f32 - cy;
        let dist = (dx * dx + dy * dy).sqrt();
        if dist > r {
            px[3] = 0;
        } else if dist > r - 1.2 {
            let cov = ((r - dist) / 1.2).clamp(0.0, 1.0);
            px[3] = (f32::from(px[3]) * cov) as u8;
        }
    }
    let size = [w as usize, h as usize];
    let color_image = ColorImage::from_rgba_unmultiplied(size, thumb.as_raw());
    Some(ctx.load_texture(format!("avatar_{key}"), color_image, TextureOptions::LINEAR))
}

/// Extract up to two uppercase initials for a contact's fallback avatar badge.
#[must_use]
pub fn contact_initials(contact: &CanonicalContact) -> String {
    let first = contact
        .first_name
        .trim()
        .chars()
        .next()
        .map(|c| c.to_ascii_uppercase());
    let last = contact
        .last_name
        .trim()
        .chars()
        .next()
        .map(|c| c.to_ascii_uppercase());
    match (first, last) {
        (Some(f), Some(l)) => format!("{f}{l}"),
        (Some(f), None) => f.to_string(),
        (None, Some(l)) => l.to_string(),
        (None, None) => {
            let display = contact_display_name(contact);
            let mut chars = display.chars().filter(|c| c.is_alphanumeric());
            let mut out = String::new();
            if let Some(a) = chars.next() {
                out.push(a.to_ascii_uppercase());
            }
            if let Some(b) = chars.next() {
                out.push(b.to_ascii_uppercase());
            }
            if out.is_empty() { "?".to_owned() } else { out }
        }
    }
}

/// Paint a deterministic circular badge color paired with readable light text.
fn badge_color(contact: &CanonicalContact, palette: &ThemePalette) -> Color32 {
    const HUES: &[(u8, u8, u8)] = &[
        (68, 110, 173),
        (78, 134, 114),
        (134, 96, 158),
        (170, 108, 72),
        (74, 128, 148),
        (158, 86, 106),
    ];
    let bytes = contact.id.as_bytes();
    let idx = usize::from(bytes[0]) % HUES.len();
    let (r, g, b) = HUES.get(idx).copied().unwrap_or((68, 110, 173));
    let _ = palette;
    Color32::from_rgb(r, g, b)
}

/// Paint a circular contact avatar (decoded thumbnail or initials badge) at `size` points.
pub fn paint_avatar(
    ui: &mut Ui,
    ctx: &Context,
    cache: &mut AvatarCache,
    contact: &CanonicalContact,
    size: f32,
    palette: &ThemePalette,
) {
    let (rect, _resp) = ui.allocate_exact_size(Vec2::splat(size), Sense::hover());
    let radius = CornerRadius::from(size * 0.5);

    if let Some(tex) = cache.texture_for(ctx, contact) {
        let uv = Rect::from_min_max(pos2(0.0, 0.0), pos2(1.0, 1.0));
        ui.painter().image(tex.id(), rect, uv, Color32::WHITE);
        ui.painter().rect_stroke(
            rect,
            radius,
            Stroke::new(1.0, palette.divider),
            egui::StrokeKind::Inside,
        );
        return;
    }

    let bg = badge_color(contact, palette);
    ui.painter().rect_filled(rect, radius, bg);
    let initials = contact_initials(contact);
    let font_size = (size * 0.42).clamp(9.0, 20.0);
    ui.painter().text(
        rect.center(),
        Align2::CENTER_CENTER,
        initials,
        egui::FontId::proportional(font_size),
        Color32::WHITE,
    );
}
