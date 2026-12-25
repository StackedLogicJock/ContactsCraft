import base64
import datetime
import hashlib
import io
import os
import re
import shutil
import tempfile
import uuid
from typing import Any, Dict, List, Optional, Tuple, Union

from PIL import Image, ImageOps

STATE_DIR = os.environ.get("CONTACTSCRAFT_STATE_DIR") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), ".state"
)
AVATARS_DIR = os.path.join(STATE_DIR, "avatars")
AVATARS_HISTORY_DIR = os.path.join(AVATARS_DIR, "history")
MAX_AVATAR_DIMENSION = 256
MAX_ORIGINAL_DIMENSION = 1024
JPEG_QUALITY = 85
ORIGINAL_JPEG_QUALITY = 92

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_DATA_URI_RE = re.compile(
    r"^data:image/[a-zA-Z0-9.+-]+;base64,(?P<b64>.+)$",
    re.IGNORECASE | re.DOTALL,
)

try:
    _RESAMPLE_LANCZOS = Image.Resampling.LANCZOS
except AttributeError:
    _RESAMPLE_LANCZOS = Image.LANCZOS  # type: ignore[attr-defined]


def _safe_contact_key(contact_id: Union[str, uuid.UUID]) -> str:
    key = str(contact_id or "").strip()
    if not key or not _SAFE_ID_RE.match(key) or key in (".", ".."):
        raise ValueError(f"Invalid contact_id for avatar storage: {contact_id!r}")
    return key


def avatar_file_path(contact_id: Union[str, uuid.UUID]) -> str:
    """Return the absolute path to bridge/.state/avatars/{contact_id}.jpg."""
    key = _safe_contact_key(contact_id)
    return os.path.join(AVATARS_DIR, f"{key}.jpg")


def avatar_original_path(contact_id: Union[str, uuid.UUID]) -> str:
    """Return the absolute path to bridge/.state/avatars/{contact_id}_orig.jpg."""
    key = _safe_contact_key(contact_id)
    return os.path.join(AVATARS_DIR, f"{key}_orig.jpg")


def build_avatar_url(
    contact_id: Union[str, uuid.UUID],
    avatar_hash: Optional[str] = None,
) -> str:
    """Return the bridge avatar endpoint path, with an optional cache-busting query."""
    key = _safe_contact_key(contact_id)
    if avatar_hash:
        return f"/avatars/{key}?v={avatar_hash[:12]}"
    return f"/avatars/{key}"


def compute_avatar_hash(jpeg_bytes: bytes) -> str:
    """Return a deterministic SHA-256 hex digest for JPEG avatar bytes."""
    return hashlib.sha256(jpeg_bytes).hexdigest()


def _prepare_rgb_image(raw_bytes: bytes) -> Image.Image:
    if not raw_bytes:
        raise ValueError("Avatar image payload is empty")
    with Image.open(io.BytesIO(raw_bytes)) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.split()[3])
            return background
        if img.mode != "RGB":
            return img.convert("RGB")
        return img.copy()


def get_image_dimensions(raw_bytes: Optional[bytes]) -> Tuple[int, int]:
    """Return (width, height) of an image payload after EXIF orientation, or (0, 0) on error."""
    if not raw_bytes:
        return 0, 0
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img = ImageOps.exif_transpose(img)
            w, h = img.size
            return int(w), int(h)
    except Exception:
        return 0, 0


def _encode_jpeg_with_max_dim(
    rgb: Image.Image,
    max_dimension: int,
    quality: int,
) -> Tuple[bytes, int, int]:
    resized = rgb.copy()
    resized.thumbnail((max_dimension, max_dimension), _RESAMPLE_LANCZOS)
    w, h = resized.size
    out = io.BytesIO()
    resized.save(out, format="JPEG", quality=quality, optimize=True)
    return out.getvalue(), int(w), int(h)


def normalize_avatar_bytes(
    raw_bytes: bytes,
    max_dimension: int = MAX_AVATAR_DIMENSION,
    quality: int = JPEG_QUALITY,
) -> bytes:
    """Decode any supported image format and normalize to a max 256x256 JPEG thumbnail."""
    rgb = _prepare_rgb_image(raw_bytes)
    jpeg_bytes, _, _ = _encode_jpeg_with_max_dim(rgb, max_dimension, quality)
    return jpeg_bytes


def normalize_original_avatar_bytes(raw_bytes: bytes) -> Tuple[bytes, int, int]:
    """Decode any image and normalize to a high-res JPEG (up to 1024x1024), returning (bytes, w, h)."""
    rgb = _prepare_rgb_image(raw_bytes)
    return _encode_jpeg_with_max_dim(rgb, MAX_ORIGINAL_DIMENSION, ORIGINAL_JPEG_QUALITY)


def _atomic_write_bytes(target_path: str, data: bytes) -> None:
    parent = os.path.dirname(target_path)
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix="avatar_", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp_path, target_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def archive_existing_avatar(
    contact_id: Union[str, uuid.UUID],
    new_hash: Optional[str] = None,
) -> Optional[str]:
    """Copy an existing non-identical avatar to bridge/.state/avatars/history/{contact_id}_{ts}.jpg."""
    key = _safe_contact_key(contact_id)
    orig_path = avatar_original_path(key)
    thumb_path = avatar_file_path(key)
    source_path = orig_path if os.path.isfile(orig_path) else (thumb_path if os.path.isfile(thumb_path) else None)
    if not source_path:
        return None
    try:
        with open(source_path, "rb") as f:
            existing_bytes = f.read()
    except OSError:
        return None
    if not existing_bytes:
        return None
    if new_hash and compute_avatar_hash(existing_bytes) == new_hash:
        return None

    os.makedirs(AVATARS_HISTORY_DIR, exist_ok=True)
    ts = datetime.datetime.now(tz=datetime.timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    dest_path = os.path.join(AVATARS_HISTORY_DIR, f"{key}_{ts}.jpg")
    suffix = 1
    while os.path.exists(dest_path):
        dest_path = os.path.join(AVATARS_HISTORY_DIR, f"{key}_{ts}_{suffix}.jpg")
        suffix += 1
    try:
        shutil.copy2(source_path, dest_path)
        return dest_path
    except OSError:
        return None


def save_contact_avatar_with_meta(
    contact_id: Union[str, uuid.UUID],
    raw_bytes: bytes,
) -> Dict[str, Any]:
    """Archive any existing non-identical photo and atomically save both original (<=1024) and 256px thumb."""
    rgb = _prepare_rgb_image(raw_bytes)
    orig_bytes, orig_w, orig_h = _encode_jpeg_with_max_dim(
        rgb, MAX_ORIGINAL_DIMENSION, ORIGINAL_JPEG_QUALITY
    )
    thumb_bytes, _, _ = _encode_jpeg_with_max_dim(
        rgb, MAX_AVATAR_DIMENSION, JPEG_QUALITY
    )
    avatar_hash = compute_avatar_hash(orig_bytes)
    archived_path = archive_existing_avatar(contact_id, new_hash=avatar_hash)

    os.makedirs(AVATARS_DIR, exist_ok=True)
    _atomic_write_bytes(avatar_original_path(contact_id), orig_bytes)
    _atomic_write_bytes(avatar_file_path(contact_id), thumb_bytes)

    return {
        "avatar_url": build_avatar_url(contact_id, avatar_hash),
        "avatar_hash": avatar_hash,
        "width": orig_w,
        "height": orig_h,
        "orig_bytes": orig_bytes,
        "thumb_bytes": thumb_bytes,
        "archived_path": archived_path,
    }


def save_contact_avatar(
    contact_id: Union[str, uuid.UUID],
    raw_bytes: bytes,
) -> Tuple[str, str, bytes]:
    """Save original + thumbnail JPEG under bridge/.state/avatars/ with history archiving."""
    saved = save_contact_avatar_with_meta(contact_id, raw_bytes)
    return saved["avatar_url"], saved["avatar_hash"], saved["thumb_bytes"]


def read_contact_avatar(
    contact_id: Union[str, uuid.UUID],
    prefer_original: bool = False,
) -> Optional[bytes]:
    """Read cached JPEG bytes for a contact (thumbnail by default, or original when prefer_original=True)."""
    try:
        paths = (
            (avatar_original_path(contact_id), avatar_file_path(contact_id))
            if prefer_original
            else (avatar_file_path(contact_id), avatar_original_path(contact_id))
        )
    except ValueError:
        return None
    for path in paths:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "rb") as f:
                data = f.read()
            if data:
                return data
        except OSError:
            continue
    return None


def read_contact_original_avatar(contact_id: Union[str, uuid.UUID]) -> Optional[bytes]:
    """Read full-resolution original JPEG bytes for provider replication (falling back to thumbnail)."""
    return read_contact_avatar(contact_id, prefer_original=True)


def get_contact_avatar_metrics(contact_id: Union[str, uuid.UUID]) -> Tuple[int, int, int]:
    """Return (width, height, byte_size) of a contact's best cached avatar, or (0, 0, 0) if absent."""
    data = read_contact_original_avatar(contact_id)
    if not data:
        return 0, 0, 0
    w, h = get_image_dimensions(data)
    return w, h, len(data)


def copy_contact_avatar(
    source_id: Union[str, uuid.UUID],
    target_id: Union[str, uuid.UUID],
) -> Optional[Tuple[str, str]]:
    """Copy a contact's highest-resolution cached avatar to target_id, returning (avatar_url, avatar_hash)."""
    raw = read_contact_original_avatar(source_id)
    if not raw:
        return None
    if str(source_id) == str(target_id):
        h = compute_avatar_hash(raw)
        return build_avatar_url(target_id, h), h
    url, h, _ = save_contact_avatar(target_id, raw)
    return url, h


def _unfold_vcard_lines(vcard_text: str) -> str:
    normalized = (vcard_text or "").replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"\n[ \t]", "", normalized)


def _decode_base64_payload(payload: str) -> Optional[bytes]:
    cleaned = re.sub(r"\s+", "", (payload or "").strip())
    if not cleaned:
        return None
    pad = (-len(cleaned)) % 4
    if pad:
        cleaned += "=" * pad
    try:
        return base64.b64decode(cleaned)
    except Exception:
        return None


def extract_vcard_photo(vcard_text: str) -> Tuple[Optional[bytes], Optional[str]]:
    """Extract the first PHOTO property from a vCard string as (raw_bytes, remote_uri)."""
    if not vcard_text:
        return None, None
    unfolded = _unfold_vcard_lines(vcard_text)
    for line in unfolded.splitlines():
        if ":" not in line:
            continue
        prop_part, value_part = line.split(":", 1)
        prop_name = prop_part.split(";", 1)[0].strip().upper()
        if "." in prop_name:
            prop_name = prop_name.rsplit(".", 1)[-1]
        if prop_name != "PHOTO":
            continue
        value = value_part.strip()
        if not value:
            continue
        params_upper = prop_part.upper()
        data_match = _DATA_URI_RE.match(value)
        if data_match:
            decoded = _decode_base64_payload(data_match.group("b64"))
            if decoded:
                return decoded, None
            continue
        lower_val = value.lower()
        if lower_val.startswith("http://") or lower_val.startswith("https://") or "VALUE=URI" in params_upper or "VALUE=URL" in params_upper:
            if lower_val.startswith("http://") or lower_val.startswith("https://"):
                return None, value
            continue
        decoded = _decode_base64_payload(value)
        if decoded:
            return decoded, None
    return None, None


def _fold_vcard_line(line: str, max_len: int = 75, line_sep: str = "\r\n") -> str:
    if len(line) <= max_len:
        return line
    chunks = [line[:max_len]]
    pos = max_len
    step = max_len - 1
    while pos < len(line):
        chunks.append(" " + line[pos : pos + step])
        pos += step
    return line_sep.join(chunks)


def embed_vcard_photo(vcard_text: str, jpeg_bytes: bytes) -> str:
    """Replace or insert PHOTO;ENCODING=b;TYPE=JPEG:<base64> inside a vCard block."""
    if not vcard_text or not jpeg_bytes:
        return vcard_text
    line_sep = "\r\n" if "\r\n" in vcard_text else "\n"
    normalized = vcard_text.replace("\r\n", "\n").replace("\r", "\n")
    filtered: List[str] = []
    skipping_photo = False
    for line in normalized.split("\n"):
        if skipping_photo:
            if line.startswith(" ") or line.startswith("\t"):
                continue
            skipping_photo = False
        prop_prefix = line.split(":", 1)[0] if ":" in line else ""
        prop_name = prop_prefix.split(";", 1)[0].strip().upper()
        if "." in prop_name:
            prop_name = prop_name.rsplit(".", 1)[-1]
        if prop_name == "PHOTO":
            skipping_photo = True
            continue
        filtered.append(line)

    b64 = base64.b64encode(jpeg_bytes).decode("ascii")
    photo_line = _fold_vcard_line(f"PHOTO;ENCODING=b;TYPE=JPEG:{b64}", line_sep=line_sep)
    output_lines: List[str] = []
    inserted = False
    for line in filtered:
        if not inserted and line.strip().upper() == "END:VCARD":
            output_lines.append(photo_line)
            inserted = True
        output_lines.append(line)
    if not inserted:
        output_lines.append(photo_line)
    return line_sep.join(output_lines)
