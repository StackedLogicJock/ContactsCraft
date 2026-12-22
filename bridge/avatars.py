import base64
import hashlib
import io
import os
import re
import tempfile
import uuid
from typing import Optional, Tuple, Union

from PIL import Image, ImageOps

STATE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".state")
AVATARS_DIR = os.path.join(STATE_DIR, "avatars")
MAX_AVATAR_DIMENSION = 256
JPEG_QUALITY = 85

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
    """Return a deterministic SHA-256 hex digest for normalized JPEG avatar bytes."""
    return hashlib.sha256(jpeg_bytes).hexdigest()


def normalize_avatar_bytes(raw_bytes: bytes) -> bytes:
    """Decode any supported image format and normalize to a max 256x256 JPEG thumbnail."""
    if not raw_bytes:
        raise ValueError("Avatar image payload is empty")

    with Image.open(io.BytesIO(raw_bytes)) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.split()[3])
            rgb = background
        elif img.mode != "RGB":
            rgb = img.convert("RGB")
        else:
            rgb = img.copy()

        rgb.thumbnail((MAX_AVATAR_DIMENSION, MAX_AVATAR_DIMENSION), _RESAMPLE_LANCZOS)
        out = io.BytesIO()
        rgb.save(out, format="JPEG", quality=JPEG_QUALITY, optimize=True)
        return out.getvalue()


def save_contact_avatar(
    contact_id: Union[str, uuid.UUID],
    raw_bytes: bytes,
) -> Tuple[str, str, bytes]:
    """Normalize and atomically cache a contact's avatar JPEG under bridge/.state/avatars/."""
    jpeg_bytes = normalize_avatar_bytes(raw_bytes)
    avatar_hash = compute_avatar_hash(jpeg_bytes)
    target_path = avatar_file_path(contact_id)
    os.makedirs(AVATARS_DIR, exist_ok=True)

    fd, tmp_path = tempfile.mkstemp(prefix="avatar_", suffix=".tmp", dir=AVATARS_DIR)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(jpeg_bytes)
        os.replace(tmp_path, target_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    return build_avatar_url(contact_id, avatar_hash), avatar_hash, jpeg_bytes


def read_contact_avatar(contact_id: Union[str, uuid.UUID]) -> Optional[bytes]:
    """Read cached JPEG bytes for a contact, or return None if no avatar is cached."""
    try:
        path = avatar_file_path(contact_id)
    except ValueError:
        return None
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as f:
            data = f.read()
        return data if data else None
    except OSError:
        return None


def copy_contact_avatar(
    source_id: Union[str, uuid.UUID],
    target_id: Union[str, uuid.UUID],
) -> Optional[Tuple[str, str]]:
    """Copy a cached avatar JPEG from source_id to target_id, returning (avatar_url, avatar_hash)."""
    raw = read_contact_avatar(source_id)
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
    """
    Extract the first PHOTO property from a vCard string.

    Returns (raw_image_bytes, remote_uri):
    - Inline base64 or data:image/...;base64,... -> (bytes, None)
    - Remote HTTP(S) URI (PHOTO;VALUE=URI:... or PHOTO:https://...) -> (None, url)
    - None found -> (None, None)
    """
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
    raw_lines = normalized.split("\n")

    filtered: list = []
    skipping_photo = False
    for line in raw_lines:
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

    output_lines: list = []
    inserted = False
    for line in filtered:
        if not inserted and line.strip().upper() == "END:VCARD":
            output_lines.append(photo_line)
            inserted = True
        output_lines.append(line)

    if not inserted:
        output_lines.append(photo_line)

    return line_sep.join(output_lines)
