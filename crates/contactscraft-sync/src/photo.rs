//! Photo normalization and compression for Apple iCloud CardDAV and Microsoft 365 Graph API.

use std::io::Cursor;

use image::codecs::jpeg::JpegEncoder;
use image::imageops::FilterType;
use image::{DynamicImage, GenericImageView, Rgba, RgbaImage};
use sha2::{Digest, Sha256};

use crate::types::SyncError;

/// Maximum embedded JPEG size accepted by Apple iCloud CardDAV.
pub const ICLOUD_MAX_PHOTO_BYTES: usize = 135_000;

/// Maximum width/height for Microsoft 365 `/photo/$value` uploads.
pub const M365_MAX_PHOTO_DIMENSION: u32 = 512;

/// Default JPEG quality for Microsoft 365 uploads.
pub const M365_JPEG_QUALITY: u8 = 85;

/// Compute deterministic SHA-256 hex digest for photo bytes.
#[must_use]
pub fn compute_photo_sha256(bytes: &[u8]) -> String {
    hex::encode(Sha256::digest(bytes))
}

fn composite_onto_white_rgb(img: &DynamicImage) -> image::RgbImage {
    let (w, h) = img.dimensions();
    let rgba: RgbaImage = img.to_rgba8();
    let mut rgb = image::RgbImage::new(w, h);
    for (x, y, px) in rgba.enumerate_pixels() {
        let Rgba([r, g, b, a]) = *px;
        let alpha = u16::from(a);
        let inv = 255u16.saturating_sub(alpha);
        let out_r = ((u16::from(r) * alpha + 255u16 * inv) / 255) as u8;
        let out_g = ((u16::from(g) * alpha + 255u16 * inv) / 255) as u8;
        let out_b = ((u16::from(b) * alpha + 255u16 * inv) / 255) as u8;
        rgb.put_pixel(x, y, image::Rgb([out_r, out_g, out_b]));
    }
    rgb
}

fn encode_rgb_jpeg(rgb: &image::RgbImage, quality: u8) -> Result<Vec<u8>, SyncError> {
    let mut buf = Vec::new();
    let mut cursor = Cursor::new(&mut buf);
    let mut encoder = JpegEncoder::new_with_quality(&mut cursor, quality);
    encoder
        .encode(
            rgb.as_raw(),
            rgb.width(),
            rgb.height(),
            image::ExtendedColorType::Rgb8,
        )
        .map_err(|e| SyncError::Io(format!("jpeg encode failed: {e}")))?;
    Ok(buf)
}

fn resize_to_fit(img: &DynamicImage, max_dim: u32) -> DynamicImage {
    let (w, h) = img.dimensions();
    if w <= max_dim && h <= max_dim {
        return img.clone();
    }
    img.resize(max_dim, max_dim, FilterType::Triangle)
}

/// Resize and compress photo bytes to a JPEG strictly `<= 135 KB` for Apple iCloud CardDAV.
pub fn prepare_icloud_photo_jpeg(raw: &[u8]) -> Result<Vec<u8>, SyncError> {
    if raw.is_empty() {
        return Err(SyncError::Io("photo payload is empty".to_owned()));
    }
    let decoded = image::load_from_memory(raw)
        .map_err(|e| SyncError::Io(format!("photo decode failed: {e}")))?;

    for max_dim in [512u32, 384, 256, 192, 128] {
        let resized = resize_to_fit(&decoded, max_dim);
        let rgb = composite_onto_white_rgb(&resized);
        for quality in [85u8, 75, 65, 50, 35] {
            let jpeg = encode_rgb_jpeg(&rgb, quality)?;
            if jpeg.len() <= ICLOUD_MAX_PHOTO_BYTES {
                return Ok(jpeg);
            }
        }
    }

    let tiny = resize_to_fit(&decoded, 96);
    encode_rgb_jpeg(&composite_onto_white_rgb(&tiny), 30)
}

/// Resize and compress photo bytes to `<= 512x512` RGB JPEG (Q85) for Microsoft 365 Graph API.
pub fn prepare_m365_photo_jpeg(raw: &[u8]) -> Result<Vec<u8>, SyncError> {
    if raw.is_empty() {
        return Err(SyncError::Io("photo payload is empty".to_owned()));
    }
    let decoded = image::load_from_memory(raw)
        .map_err(|e| SyncError::Io(format!("photo decode failed: {e}")))?;
    let fitted = resize_to_fit(&decoded, M365_MAX_PHOTO_DIMENSION);
    let rgb = composite_onto_white_rgb(&fitted);
    encode_rgb_jpeg(&rgb, M365_JPEG_QUALITY)
}
