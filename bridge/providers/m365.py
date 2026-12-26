import asyncio
import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
import time
import uuid
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

import httpx
import msal
from PIL import Image, ImageOps

from bridge.avatars import (
    compute_avatar_hash,
    get_contact_avatar_metrics,
    get_image_dimensions,
    normalize_original_avatar_bytes,
    read_contact_original_avatar,
    save_contact_avatar_with_meta,
)
from bridge.logger import log_event
from bridge.models import (
    AccountConfig,
    AddressEntry,
    CanonicalContact,
    ContactGroup,
    DeletedContactTombstone,
    DeletedGroupTombstone,
    EmailEntry,
    PhoneEntry,
    ProviderLink,
)

GRAPH_API_BASE = "https://graph.microsoft.com/v1.0"
M365_OAUTH_SCOPES = ["Contacts.ReadWrite"]
BRIDGE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BRIDGE_DIR.parent
DEFAULT_M365_CACHE_PATH = BRIDGE_DIR / ".state" / "m365_token_cache.json"
PHOTOS_CACHE_DIR = BRIDGE_DIR / ".state" / "photos"
GRAPH_PHOTO_MAX_DIMENSION = 512
GRAPH_PHOTO_JPEG_QUALITY = 85

try:
    _RESAMPLE_LANCZOS = Image.Resampling.LANCZOS
except AttributeError:
    _RESAMPLE_LANCZOS = Image.LANCZOS  # type: ignore[attr-defined]


def _m365_cache_photo_bytes(cache_key: str, raw_bytes: bytes, direct_name: Optional[str] = None) -> Optional[str]:
    """Persist photo bytes under bridge/.state/photos/ atomically."""
    if not raw_bytes:
        return None
    try:
        PHOTOS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        if direct_name:
            safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", direct_name).strip("._")
            target = (
                PHOTOS_CACHE_DIR / f"{safe_name}.jpg"
                if safe_name
                else PHOTOS_CACHE_DIR / f"{hashlib.sha256(cache_key.encode('utf-8')).hexdigest()}.jpg"
            )
        else:
            target = PHOTOS_CACHE_DIR / f"{hashlib.sha256(cache_key.encode('utf-8')).hexdigest()}.jpg"
        tmp_path = target.with_suffix(".jpg.tmp")
        tmp_path.write_bytes(raw_bytes)
        os.replace(str(tmp_path), str(target))
        return str(target)
    except OSError:
        return None


def _m365_read_cached_photo_bytes(contact: CanonicalContact) -> Optional[bytes]:
    """Read local cached photo bytes from avatars store or bridge/.state/photos/."""
    raw = read_contact_original_avatar(contact.id)
    if raw:
        return raw
    for key in (contact.avatar_hash, str(contact.id)):
        if not key:
            continue
        for candidate in (
            PHOTOS_CACHE_DIR / f"{key}.jpg",
            PHOTOS_CACHE_DIR / f"{hashlib.sha256(str(key).encode('utf-8')).hexdigest()}.jpg",
        ):
            if candidate.is_file():
                try:
                    data = candidate.read_bytes()
                    if data:
                        return data
                except OSError:
                    continue
    return None


def prepare_graph_photo_jpeg(
    raw_bytes: bytes,
    max_dimension: int = GRAPH_PHOTO_MAX_DIMENSION,
    quality: int = GRAPH_PHOTO_JPEG_QUALITY,
) -> Optional[bytes]:
    """Convert and resize/compress photo bytes to <=512x512 RGB JPEG for Microsoft Graph `/photo/$value`."""
    if not raw_bytes:
        return None
    try:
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

        if rgb.width > max_dimension or rgb.height > max_dimension:
            rgb.thumbnail((max_dimension, max_dimension), _RESAMPLE_LANCZOS)

        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue()
    except Exception:
        return None
GRAPH_READONLY_FIELDS = frozenset(
    {
        "id",
        "changeKey",
        "createdDateTime",
        "lastModifiedDateTime",
        "parentFolderId",
    }
)
_GRAPH_PER_CONTACT_STATUS_CODES = frozenset({400, 404, 409, 413, 422})
_FULL_BIRTHDAY_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T\s].*)?$")


class GraphPerContactError(RuntimeError):
    """Per-contact Microsoft Graph error that should be logged without aborting the push batch."""

    per_contact = True


def format_graph_api_error(
    resp: httpx.Response,
    action: str = "Microsoft Graph push",
    contact_name: Optional[str] = None,
) -> str:
    """Extract Graph `error.code` and `error.message` (fallback `resp.text[:300]`)."""
    detail = ""
    try:
        body = resp.json()
        if isinstance(body, dict):
            err = body.get("error")
            if isinstance(err, dict):
                code = str(err.get("code") or "").strip()
                message = str(err.get("message") or "").strip()
                if code and message:
                    detail = f"{code}: {message}"
                elif message:
                    detail = message
                elif code:
                    detail = code
    except Exception:
        pass
    if not detail:
        detail = (resp.text or "").strip()[:300]
    subject = f" for '{contact_name}'" if contact_name else ""
    if detail:
        return f"{action} failed{subject} (HTTP {resp.status_code}): {detail}"
    return f"{action} failed{subject} (HTTP {resp.status_code})"


def _sanitize_graph_email_address(raw: Any) -> Optional[str]:
    addr = str(raw or "").strip()
    if not addr or any(ch.isspace() for ch in addr):
        return None
    if addr.count("@") != 1:
        return None
    local, domain = addr.split("@", 1)
    if not local or not domain or "." not in domain:
        return None
    if domain.startswith(".") or domain.endswith(".") or ".." in domain:
        return None
    labels = domain.split(".")
    if not all(labels) or len(labels[-1]) < 2:
        return None
    return addr


def _clean_phone_list(values: Any, max_items: int = 2) -> List[str]:
    if not isinstance(values, list):
        return []
    cleaned: List[str] = []
    seen: Set[str] = set()
    for item in values:
        phone = str(item or "").strip()
        if phone and phone not in seen:
            seen.add(phone)
            cleaned.append(phone)
            if len(cleaned) >= max_items:
                break
    return cleaned


def _validate_graph_birthday(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        if 1601 <= value.year <= 9999:
            return value.strftime("%Y-%m-%dT00:00:00Z")
        return None
    if isinstance(value, datetime.date):
        if 1601 <= value.year <= 9999:
            return value.strftime("%Y-%m-%dT00:00:00Z")
        return None
    raw = str(value).strip()
    if not raw or raw.startswith("--"):
        return None
    match = _FULL_BIRTHDAY_RE.match(raw)
    if not match:
        return None
    year_s, month_s, day_s = match.groups()
    year_i, month_i, day_i = int(year_s), int(month_s), int(day_s)
    if year_i < 1601:
        return None
    try:
        datetime.date(year_i, month_i, day_i)
    except ValueError:
        return None
    return f"{year_s}-{month_s}-{day_s}T00:00:00Z"


def sanitize_graph_contact_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Strip read-only Graph metadata and sanitize emails, phone caps, and birthday."""
    sanitized: Dict[str, Any] = {
        k: v for k, v in payload.items() if k not in GRAPH_READONLY_FIELDS
    }

    if "emailAddresses" in sanitized:
        raw_emails = sanitized.get("emailAddresses")
        valid_emails: List[Dict[str, str]] = []
        seen_emails: Set[str] = set()
        fallback_name = str(sanitized.get("displayName") or "").strip()
        if isinstance(raw_emails, list):
            for entry in raw_emails:
                if isinstance(entry, dict):
                    addr = _sanitize_graph_email_address(entry.get("address"))
                    name = str(entry.get("name") or fallback_name).strip()
                else:
                    addr = _sanitize_graph_email_address(entry)
                    name = fallback_name
                if not addr:
                    continue
                key = addr.lower()
                if key in seen_emails:
                    continue
                seen_emails.add(key)
                valid_emails.append({"name": name or addr, "address": addr})
        sanitized["emailAddresses"] = valid_emails[:3]

    if "businessPhones" in sanitized:
        sanitized["businessPhones"] = _clean_phone_list(
            sanitized.get("businessPhones"), max_items=2
        )
    if "homePhones" in sanitized:
        sanitized["homePhones"] = _clean_phone_list(
            sanitized.get("homePhones"), max_items=2
        )

    if "mobilePhone" in sanitized:
        mobile_val = sanitized.get("mobilePhone")
        mobile_str = str(mobile_val or "").strip() if mobile_val is not None else ""
        if mobile_str:
            sanitized["mobilePhone"] = mobile_str
        else:
            sanitized.pop("mobilePhone", None)

    if "birthday" in sanitized:
        valid_bday = _validate_graph_birthday(sanitized.get("birthday"))
        if valid_bday:
            sanitized["birthday"] = valid_bday
        else:
            sanitized.pop("birthday", None)

    return sanitized


def _read_env_value(*keys: str) -> Optional[str]:
    for key in keys:
        direct = os.environ.get(key)
        if direct and direct.strip():
            return direct.strip()
    for env_file in (REPO_ROOT / ".env", BRIDGE_DIR / ".env"):
        if not env_file.is_file():
            continue
        try:
            lines = env_file.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for key in keys:
            for raw_line in lines:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() == key:
                    cleaned = v.strip().strip('"').strip("'")
                    if cleaned:
                        return cleaned
    return None


def _atomic_write_text(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f"{path.name}_", suffix=".tmp", dir=str(path.parent))
    try:
        try:
            os.chmod(tmp_name, mode)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_name, str(path))
        try:
            os.chmod(str(path), mode)
        except OSError:
            pass
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def start_browser_oauth(
    client_id: Optional[str] = None,
    tenant_id: Optional[str] = None,
    scopes: Optional[List[str]] = None,
    cache_path: Optional[str] = None,
    port: Optional[int] = None,
) -> Dict[str, Any]:
    """Run Microsoft 365 / Exchange interactive browser OAuth 2.0 loopback flow via MSAL.

    Uses `msal.PublicClientApplication.acquire_token_interactive` with scopes
    `["Contacts.ReadWrite"]` and persists a `SerializableTokenCache` in
    `bridge/.state/m365_token_cache.json`.
    """
    resolved_client_id = (client_id or "").strip() or _read_env_value(
        "M365_CLIENT_ID", "MICROSOFT_CLIENT_ID", "AZURE_CLIENT_ID"
    )
    resolved_tenant_id = (
        (tenant_id or "").strip()
        or _read_env_value("M365_TENANT_ID", "MICROSOFT_TENANT_ID", "AZURE_TENANT_ID")
        or "common"
    )
    if not resolved_client_id:
        raise ValueError(
            "Microsoft 365 OAuth Client ID is not configured. Set M365_CLIENT_ID in .env "
            "or enter your Azure App Registration Client ID in OAuth App Config."
        )

    effective_scopes = list(scopes or M365_OAUTH_SCOPES)
    resolved_cache_path = Path(cache_path) if cache_path else DEFAULT_M365_CACHE_PATH
    resolved_cache_path.parent.mkdir(parents=True, exist_ok=True)

    token_cache = msal.SerializableTokenCache()
    if resolved_cache_path.is_file():
        try:
            token_cache.deserialize(resolved_cache_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    authority = f"https://login.microsoftonline.com/{resolved_tenant_id}"
    app = msal.PublicClientApplication(
        client_id=resolved_client_id,
        authority=authority,
        token_cache=token_cache,
    )

    interactive_kwargs: Dict[str, Any] = {"scopes": effective_scopes, "timeout": 120}
    if port is not None:
        interactive_kwargs["port"] = port

    result = app.acquire_token_interactive(**interactive_kwargs)
    if not isinstance(result, dict) or "access_token" not in result:
        err = (
            (result or {}).get("error_description")
            or (result or {}).get("error")
            or "Microsoft interactive browser sign-in did not return an access token."
        )
        raise RuntimeError(str(err))

    if token_cache.has_state_changed or not resolved_cache_path.is_file():
        _atomic_write_text(resolved_cache_path, token_cache.serialize())

    refresh_token: Optional[str] = result.get("refresh_token")
    if not refresh_token:
        try:
            serialized_cache = json.loads(token_cache.serialize())
            rt_map = serialized_cache.get("RefreshToken") or {}
            if isinstance(rt_map, dict):
                for rt_entry in rt_map.values():
                    if isinstance(rt_entry, dict) and rt_entry.get("secret"):
                        if not resolved_client_id or rt_entry.get("client_id") == resolved_client_id:
                            refresh_token = str(rt_entry["secret"])
                            break
                if not refresh_token:
                    for rt_entry in rt_map.values():
                        if isinstance(rt_entry, dict) and rt_entry.get("secret"):
                            refresh_token = str(rt_entry["secret"])
                            break
        except Exception:
            pass

    expires_at: Optional[float] = None
    expiry_iso: Optional[str] = None
    expires_in = result.get("expires_in")
    if expires_in is not None:
        try:
            expires_at = time.time() + float(expires_in)
            expiry_iso = datetime.datetime.fromtimestamp(
                expires_at, tz=datetime.timezone.utc
            ).isoformat()
        except (TypeError, ValueError):
            pass

    raw_claims = result.get("id_token_claims")
    claims: Dict[str, Any] = raw_claims if isinstance(raw_claims, dict) else {}
    email = (
        claims.get("preferred_username")
        or claims.get("email")
        or claims.get("upn")
    )
    if not email:
        accounts = app.get_accounts()
        if accounts:
            email = accounts[0].get("username")

    return {
        "access_token": str(result["access_token"]),
        "refresh_token": refresh_token,
        "token_type": str(result.get("token_type") or "Bearer"),
        "expires_in": result.get("expires_in"),
        "expires_at": expires_at,
        "expiry": expiry_iso,
        "scopes": effective_scopes,
        "client_id": resolved_client_id,
        "tenant_id": resolved_tenant_id,
        "cache_path": str(resolved_cache_path),
        "email": str(email).strip() if email else None,
    }


def _dedupe_preserve_order(items: List[str]) -> List[str]:
    result: List[str] = []
    seen: Set[str] = set()
    for item in items:
        cleaned = (item or "").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def _stable_m365_group_uuid(category_name: str) -> uuid.UUID:
    return uuid.uuid5(
        uuid.NAMESPACE_DNS,
        f"m365-category:{category_name.strip().lower()}",
    )


def extract_graph_categories(raw_contact: Dict[str, Any]) -> List[str]:
    """Extract and normalize Microsoft Graph `categories: List[str]` from a contact payload."""
    raw_categories = raw_contact.get("categories")
    if not isinstance(raw_categories, list):
        return []
    return _dedupe_preserve_order([str(cat) for cat in raw_categories if cat is not None])


def canonical_groups_to_graph_categories(
    contact: CanonicalContact,
    groups: Optional[List[ContactGroup]] = None,
    excluded_names: Optional[Set[str]] = None,
) -> List[str]:
    """Map a contact's unified `groups` (provider='m365') to Microsoft Graph `categories: List[str]`."""
    excluded_lower = {
        name.strip().lower() for name in (excluded_names or set()) if name and name.strip()
    }
    contact_group_ids = set(contact.groups or [])
    names: List[str] = []
    for grp in groups or []:
        if grp.provider not in ("m365", "all", "local", "", None):
            continue
        if grp.id in contact_group_ids or contact.id in (grp.members or []):
            cleaned = (grp.name or "").strip()
            if cleaned and cleaned.lower() not in excluded_lower:
                names.append(cleaned)
    return _dedupe_preserve_order(names)


def canonical_tags_to_graph_categories(
    contact: CanonicalContact,
    excluded_tags: Optional[Set[str]] = None,
    groups: Optional[List[ContactGroup]] = None,
) -> List[str]:
    """Map contact groups (or legacy deprecated tags) to Microsoft Graph `categories: List[str]`."""
    if groups is not None:
        return canonical_groups_to_graph_categories(
            contact, groups=groups, excluded_names=excluded_tags
        )
    excluded_lower = {
        t.strip().lower() for t in (excluded_tags or set()) if t and t.strip()
    }
    filtered = [
        tag
        for tag in (contact.tags or [])
        if (tag or "").strip() and (tag or "").strip().lower() not in excluded_lower
    ]
    return _dedupe_preserve_order(filtered)


def apply_graph_categories_to_contact(
    contact: CanonicalContact,
    categories: List[str],
    existing_groups: Optional[List[ContactGroup]] = None,
    preserve_local_tags: Optional[Set[str]] = None,
) -> List[uuid.UUID]:
    """Map Microsoft Graph `categories: List[str]` into `CanonicalContact.groups` (provider='m365')."""
    del preserve_local_tags  # Legacy arg kept for call-site compatibility.
    normalized_categories = _dedupe_preserve_order(categories)
    m365_group_ids: Set[uuid.UUID] = set()
    existing_by_name: Dict[str, ContactGroup] = {}
    for grp in existing_groups or []:
        if grp.provider == "m365":
            m365_group_ids.add(grp.id)
            existing_by_name[grp.name.strip().lower()] = grp
            if grp.remote_id:
                existing_by_name.setdefault(grp.remote_id.strip().lower(), grp)

    non_m365_groups = [gid for gid in (contact.groups or []) if gid not in m365_group_ids]
    new_m365_ids: List[uuid.UUID] = []
    for cat in normalized_categories:
        existing_grp = existing_by_name.get(cat.strip().lower())
        grp_id = existing_grp.id if existing_grp is not None else _stable_m365_group_uuid(cat)
        if grp_id not in new_m365_ids and grp_id not in non_m365_groups:
            new_m365_ids.append(grp_id)

    contact.groups = non_m365_groups + new_m365_ids
    return contact.groups


def graph_contact_to_canonical(
    raw_contact: Dict[str, Any],
    existing: Optional[CanonicalContact] = None,
    existing_groups: Optional[List[ContactGroup]] = None,
    preserve_local_tags: Optional[Set[str]] = None,
) -> CanonicalContact:
    """Convert a Microsoft Graph contact JSON payload into a `CanonicalContact`, mapping `categories` to `groups`."""
    remote_id = str(raw_contact.get("id") or "").strip()
    etag = raw_contact.get("changeKey") or raw_contact.get("@odata.etag")
    first_name = str(raw_contact.get("givenName") or "").strip()
    last_name = str(raw_contact.get("surname") or "").strip()
    if not first_name and not last_name:
        display_name = str(raw_contact.get("displayName") or "").strip()
        parts = display_name.split(None, 1)
        first_name = parts[0] if parts else "Unknown"
        last_name = parts[1] if len(parts) > 1 else ""
    nick_name = (str(raw_contact.get("nickName") or "").strip()) or None
    notes = (str(raw_contact.get("personalNotes") or "").strip()) or None

    emails: List[EmailEntry] = []
    for item in raw_contact.get("emailAddresses") or []:
        if not isinstance(item, dict):
            continue
        addr = str(item.get("address") or "").strip()
        if not addr:
            continue
        try:
            emails.append(EmailEntry(label="Work", email=addr))
        except Exception:
            pass

    phones: List[PhoneEntry] = []
    mobile = str(raw_contact.get("mobilePhone") or "").strip()
    if mobile:
        phones.append(PhoneEntry(label="Mobile", number=mobile))
    for num in raw_contact.get("businessPhones") or []:
        cleaned = str(num or "").strip()
        if cleaned:
            phones.append(PhoneEntry(label="Work", number=cleaned))
    for num in raw_contact.get("homePhones") or []:
        cleaned = str(num or "").strip()
        if cleaned:
            phones.append(PhoneEntry(label="Home", number=cleaned))

    addresses: List[AddressEntry] = []
    for field_name, label in (("homeAddress", "Home"), ("businessAddress", "Work")):
        addr_obj = raw_contact.get(field_name)
        if isinstance(addr_obj, dict) and any(addr_obj.values()):
            addresses.append(
                AddressEntry(
                    label=label,
                    street=addr_obj.get("street") or None,
                    city=addr_obj.get("city") or None,
                    state=addr_obj.get("state") or None,
                    zip=addr_obj.get("postalCode") or None,
                    country=addr_obj.get("countryOrRegion") or None,
                )
            )

    categories = extract_graph_categories(raw_contact)

    if existing is not None:
        contact = existing.model_copy(deep=True)
        contact.first_name = first_name or contact.first_name
        contact.last_name = last_name
        contact.nick_name = nick_name
        contact.emails = emails
        contact.phones = phones
        contact.addresses = addresses
        contact.notes = notes
        contact.etag = str(etag) if etag else contact.etag
        apply_graph_categories_to_contact(
            contact,
            categories=categories,
            existing_groups=existing_groups,
            preserve_local_tags=preserve_local_tags,
        )
    else:
        contact = CanonicalContact(
            first_name=first_name or "Unknown",
            last_name=last_name,
            nick_name=nick_name,
            emails=emails,
            phones=phones,
            addresses=addresses,
            notes=notes,
            etag=str(etag) if etag else None,
        )
        apply_graph_categories_to_contact(
            contact,
            categories=categories,
            existing_groups=existing_groups,
        )

    if remote_id:
        contact.source_accounts["m365"] = remote_id
        contact.links["m365"] = ProviderLink(
            provider="m365",
            remote_id=remote_id,
            etag=str(etag) if etag else None,
        )
    return contact


def canonical_to_graph_payload(
    contact: CanonicalContact,
    groups: Optional[List[ContactGroup]] = None,
    excluded_tags: Optional[Set[str]] = None,
    include_categories: bool = True,
) -> Dict[str, Any]:
    """Serialize a `CanonicalContact` to a Microsoft Graph contact payload, mapping `groups` to `categories`."""
    given_name = (contact.first_name or "").strip()
    surname = (contact.last_name or "").strip()
    display_name = f"{given_name} {surname}".strip() or "Unnamed Contact"
    email_addresses: List[Dict[str, str]] = []
    seen_email_keys: Set[str] = set()
    for e in contact.emails:
        addr = _sanitize_graph_email_address(getattr(e, "email", e))
        if not addr:
            continue
        key = addr.lower()
        if key in seen_email_keys:
            continue
        seen_email_keys.add(key)
        email_addresses.append({"name": display_name, "address": addr})
    email_addresses = email_addresses[:3]

    mobile_phone: Optional[str] = None
    business_phones: List[str] = []
    home_phones: List[str] = []
    for p in contact.phones:
        lbl = (p.label or "").strip().lower()
        num = (p.number or "").strip()
        if not num:
            continue
        if lbl in ("mobile", "cell") and mobile_phone is None:
            mobile_phone = num
        elif lbl == "home":
            home_phones.append(num)
        else:
            business_phones.append(num)

    payload: Dict[str, Any] = {
        "givenName": given_name,
        "surname": surname,
        "displayName": display_name,
        "emailAddresses": email_addresses,
        "businessPhones": _clean_phone_list(business_phones, max_items=2),
        "homePhones": _clean_phone_list(home_phones, max_items=2),
    }
    if include_categories:
        payload["categories"] = canonical_groups_to_graph_categories(
            contact, groups=groups, excluded_names=excluded_tags
        )
    if contact.nick_name is not None:
        payload["nickName"] = contact.nick_name
    if mobile_phone:
        payload["mobilePhone"] = mobile_phone
    if contact.notes is not None:
        payload["personalNotes"] = contact.notes
    valid_bday = _validate_graph_birthday(getattr(contact, "birthday", None))
    if valid_bday:
        payload["birthday"] = valid_bday

    for addr in contact.addresses:
        lbl = (addr.label or "").strip().lower()
        addr_dict = {
            "street": (addr.street or "").strip(),
            "city": (addr.city or "").strip(),
            "state": (addr.state or "").strip(),
            "postalCode": (addr.zip or "").strip(),
            "countryOrRegion": (addr.country or "").strip(),
        }
        if not any(addr_dict.values()):
            continue
        if lbl == "work":
            payload["businessAddress"] = addr_dict
        elif "homeAddress" not in payload:
            payload["homeAddress"] = addr_dict

    return sanitize_graph_contact_payload(payload)


def build_contact_groups_from_m365_categories(
    contacts: List[CanonicalContact],
    existing_groups: Optional[List[ContactGroup]] = None,
    categories_by_contact: Optional[Dict[uuid.UUID, List[str]]] = None,
) -> List[ContactGroup]:
    """Derive unified `ContactGroup` objects (`provider="m365"`) from M365 contacts' Outlook categories."""
    existing_by_name: Dict[str, ContactGroup] = {}
    existing_by_id: Dict[uuid.UUID, ContactGroup] = {}
    for grp in existing_groups or []:
        if grp.provider == "m365":
            existing_by_name[grp.name.strip().lower()] = grp
            existing_by_id[grp.id] = grp

    members_by_category: Dict[str, List[uuid.UUID]] = {}
    canonical_case: Dict[str, str] = {}

    for contact in contacts:
        if "m365" not in contact.links and "m365" not in contact.source_accounts:
            continue
        category_names: List[str] = []
        if categories_by_contact is not None and contact.id in categories_by_contact:
            category_names = list(categories_by_contact[contact.id])
        else:
            for gid in contact.groups or []:
                grp = existing_by_id.get(gid)
                if grp is not None and grp.name.strip():
                    category_names.append(grp.name.strip())
        for cat_name in _dedupe_preserve_order(category_names):
            cleaned = (cat_name or "").strip()
            if not cleaned:
                continue
            key = cleaned.lower()
            canonical_case.setdefault(key, cleaned)
            members = members_by_category.setdefault(key, [])
            if contact.id not in members:
                members.append(contact.id)

    groups: List[ContactGroup] = []
    contact_by_id = {c.id: c for c in contacts}
    for key, member_ids in members_by_category.items():
        name = canonical_case[key]
        existing = existing_by_name.get(key)
        grp_id = existing.id if existing is not None else _stable_m365_group_uuid(name)
        for mid in member_ids:
            member = contact_by_id.get(mid)
            if member is not None and grp_id not in member.groups:
                member.groups.append(grp_id)
        merged_remote_ids = dict(existing.remote_ids or {}) if existing is not None else {}
        merged_remote_ids["m365"] = name
        groups.append(
            ContactGroup(
                id=grp_id,
                name=name,
                origin=existing.origin if existing is not None else "sync",
                provider="m365",
                remote_id=name,
                remote_ids=merged_remote_ids,
                members=member_ids,
            )
        )
    return groups


async def sync_m365_groups(
    access_token: str,
    groups: List[ContactGroup],
    contacts: List[CanonicalContact],
    deleted_groups: Optional[List[DeletedGroupTombstone]] = None,
) -> Dict[str, Any]:
    """Sync unified groups to Outlook `categories` and remove deleted/pruned names from contacts & masterCategories."""
    summary: Dict[str, Any] = {
        "created": 0,
        "updated": 0,
        "deleted": 0,
        "added_members": 0,
        "removed_members": 0,
        "cleared_tombstone_ids": [],
        "errors": [],
    }
    if not access_token:
        return summary

    deleted_names: Set[str] = set()
    relevant_tombstones: List[DeletedGroupTombstone] = []
    for tombstone in deleted_groups or []:
        t_prov = (tombstone.provider or "all").strip().lower()
        if t_prov not in ("all", "m365", "local", "") and "m365" not in (tombstone.remote_ids or {}):
            continue
        relevant_tombstones.append(tombstone)
        raw_name = str((tombstone.remote_ids or {}).get("m365") or tombstone.name or "").strip()
        if raw_name:
            deleted_names.add(raw_name.lower())
        if (tombstone.name or "").strip():
            deleted_names.add(tombstone.name.strip().lower())

    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
    }
    auth_only = {"Authorization": f"Bearer {access_token}"}

    async with httpx.AsyncClient(timeout=20.0) as client:
        # 1. Remove deleted/pruned group names from /me/outlook/masterCategories (best-effort if scope permits).
        if deleted_names:
            try:
                mc_resp = await client.get(
                    f"{GRAPH_API_BASE}/me/outlook/masterCategories",
                    headers=auth_only,
                )
                if mc_resp.status_code == 200:
                    mc_items = mc_resp.json().get("value") or []
                    for item in mc_items:
                        if not isinstance(item, dict):
                            continue
                        cat_id = str(item.get("id") or "").strip()
                        display = str(item.get("displayName") or "").strip()
                        if cat_id and display.lower() in deleted_names:
                            del_resp = await client.delete(
                                f"{GRAPH_API_BASE}/me/outlook/masterCategories/{cat_id}",
                                headers=auth_only,
                            )
                            if del_resp.status_code in (200, 204, 404):
                                summary["deleted"] += 1
                            else:
                                summary["errors"].append(
                                    format_graph_api_error(
                                        del_resp,
                                        action=f"Delete masterCategory '{display}'",
                                    )
                                )
            except Exception as exc:
                log_event(
                    "WARN",
                    "m365",
                    "group",
                    f"Skipping /me/outlook/masterCategories cleanup: {exc}",
                )

        # 2. Fetch current remote categories per contact so we only PATCH contacts that changed.
        remote_categories_by_id: Dict[str, List[str]] = {}
        fetched_remote_map = False
        try:
            next_url: Optional[str] = f"{GRAPH_API_BASE}/me/contacts?$select=id,categories&$top=500"
            while next_url:
                resp = await client.get(next_url, headers=auth_only)
                if resp.status_code != 200:
                    break
                fetched_remote_map = True
                data = resp.json()
                for item in data.get("value") or []:
                    if not isinstance(item, dict):
                        continue
                    rid = str(item.get("id") or "").strip()
                    if rid:
                        remote_categories_by_id[rid] = extract_graph_categories(item)
                next_url = data.get("@odata.nextLink")
        except Exception:
            fetched_remote_map = False

        # 3. Record m365 remote_ids on active unified groups.
        for grp in groups or []:
            if grp.provider in ("m365", "all", "local", "", None) and (grp.name or "").strip():
                if grp.remote_ids is None:
                    grp.remote_ids = {}
                grp.remote_ids["m365"] = grp.name.strip()
                if grp.provider == "m365" and not grp.remote_id:
                    grp.remote_id = grp.name.strip()

        # 4. PATCH each M365-linked contact whose categories differ from desired unified groups.
        all_patch_ok = True
        for contact in contacts or []:
            link = (contact.links or {}).get("m365")
            remote_id = (
                str(link.remote_id).strip()
                if link and link.remote_id
                else str((contact.source_accounts or {}).get("m365") or "").strip()
            )
            if not remote_id:
                continue
            desired = canonical_groups_to_graph_categories(
                contact,
                groups=groups,
                excluded_names=deleted_names,
            )
            if fetched_remote_map and remote_id in remote_categories_by_id:
                current = remote_categories_by_id[remote_id]
                current_lower = {c.lower() for c in current}
                desired_lower = {c.lower() for c in desired}
                if current_lower == desired_lower:
                    continue
                added = len(desired_lower - current_lower)
                removed = len(current_lower - desired_lower)
            else:
                if not desired and not deleted_names:
                    continue
                added = len(desired)
                removed = 0

            patch_resp = await client.patch(
                f"{GRAPH_API_BASE}/me/contacts/{remote_id}",
                headers=headers,
                json={"categories": desired},
            )
            if patch_resp.status_code in (409, 412):
                get_resp = await client.get(
                    f"{GRAPH_API_BASE}/me/contacts/{remote_id}",
                    headers=auth_only,
                )
                if get_resp.status_code == 200:
                    fresh_data = get_resp.json()
                    fresh_etag = fresh_data.get("@odata.etag") or fresh_data.get("changeKey")
                    retry_headers = dict(headers)
                    if fresh_etag:
                        retry_headers["If-Match"] = str(fresh_etag)
                        if link is not None:
                            link.etag = str(fresh_etag)
                    patch_resp = await client.patch(
                        f"{GRAPH_API_BASE}/me/contacts/{remote_id}",
                        headers=retry_headers,
                        json={"categories": desired},
                    )
                elif get_resp.status_code == 404:
                    patch_resp = get_resp
            if 200 <= patch_resp.status_code < 300:
                summary["updated"] += 1
                summary["added_members"] += added
                summary["removed_members"] += removed
            elif patch_resp.status_code != 404:
                all_patch_ok = False
                summary["errors"].append(
                    format_graph_api_error(
                        patch_resp,
                        action="Microsoft Graph category sync",
                        contact_name=f"{contact.first_name} {contact.last_name}".strip(),
                    )
                )

    if all_patch_ok:
        for tombstone in relevant_tombstones:
            summary["cleared_tombstone_ids"].append(tombstone.group_id)

    return summary


def _norm_m365_name(
    first: Optional[str],
    last: Optional[str],
    display: Optional[str] = None,
) -> str:
    combined = " ".join(part.strip() for part in (first or "", last or "") if part and part.strip())
    if not combined:
        combined = str(display or "").strip()
    return re.sub(r"\s+", " ", combined).strip().lower()


def _norm_m365_email(email: Optional[str]) -> str:
    return str(email or "").strip().lower()


def _norm_m365_phone(phone: Optional[str]) -> str:
    digits = re.sub(r"\D+", "", str(phone or ""))
    if len(digits) < 7:
        return ""
    return digits[-10:] if len(digits) > 10 else digits


def _extract_graph_contact_signals(raw: Dict[str, Any]) -> Tuple[str, Set[str], Set[str]]:
    name = _norm_m365_name(raw.get("givenName"), raw.get("surname"), raw.get("displayName"))
    emails: Set[str] = set()
    for entry in raw.get("emailAddresses") or []:
        if isinstance(entry, dict):
            ne = _norm_m365_email(entry.get("address"))
            if ne:
                emails.add(ne)
    phones: Set[str] = set()
    for p in (
        [raw.get("mobilePhone")]
        + list(raw.get("businessPhones") or [])
        + list(raw.get("homePhones") or [])
    ):
        np = _norm_m365_phone(p)
        if np:
            phones.add(np)
    return name, emails, phones


def _extract_canonical_signals(contact: CanonicalContact) -> Tuple[str, Set[str], Set[str]]:
    name = _norm_m365_name(contact.first_name, contact.last_name)
    emails = {_norm_m365_email(getattr(e, "email", None)) for e in (contact.emails or [])}
    emails.discard("")
    phones = {_norm_m365_phone(getattr(p, "number", None)) for p in (contact.phones or [])}
    phones.discard("")
    return name, emails, phones


def _graph_field_score(raw: Dict[str, Any]) -> int:
    score = 0
    for key in (
        "givenName",
        "surname",
        "displayName",
        "nickName",
        "companyName",
        "jobTitle",
        "personalNotes",
        "mobilePhone",
    ):
        if str(raw.get(key) or "").strip():
            score += 1
    score += sum(
        1
        for e in (raw.get("emailAddresses") or [])
        if isinstance(e, dict) and str(e.get("address") or "").strip()
    )
    score += sum(1 for p in (raw.get("businessPhones") or []) if str(p or "").strip())
    score += sum(1 for p in (raw.get("homePhones") or []) if str(p or "").strip())
    score += sum(1 for c in (raw.get("categories") or []) if str(c or "").strip())
    for addr_key in ("businessAddress", "homeAddress"):
        adr = raw.get(addr_key)
        if isinstance(adr, dict) and any(str(v or "").strip() for v in adr.values()):
            score += 1
    return score


async def fetch_all_graph_contacts(
    access_token: str,
    client: Optional[httpx.AsyncClient] = None,
    refresh_token_fn: Optional[Callable[[], Awaitable[str]]] = None,
) -> List[Dict[str, Any]]:
    """Paginate `GET /v1.0/me/contacts` across all `@odata.nextLink` pages."""
    token = access_token
    headers = {"Authorization": f"Bearer {token}"}
    next_url: Optional[str] = f"{GRAPH_API_BASE}/me/contacts?$top=500"
    items: List[Dict[str, Any]] = []

    async def _run(active_client: httpx.AsyncClient) -> List[Dict[str, Any]]:
        nonlocal token, headers, next_url
        while next_url:
            resp = await active_client.get(next_url, headers=headers)
            if resp.status_code == 401 and refresh_token_fn is not None:
                token = await refresh_token_fn()
                headers = {"Authorization": f"Bearer {token}"}
                resp = await active_client.get(next_url, headers=headers)
            if resp.status_code >= 300:
                raise RuntimeError(
                    format_graph_api_error(resp, action="Microsoft Graph contacts list")
                )
            payload = resp.json() or {}
            for item in payload.get("value") or []:
                if isinstance(item, dict):
                    items.append(item)
            next_url = payload.get("@odata.nextLink")
        return items

    if client is not None:
        return await _run(client)
    async with httpx.AsyncClient(timeout=20.0) as local_client:
        return await _run(local_client)


async def consolidate_m365_duplicate_contacts(
    raw_contacts: List[Dict[str, Any]],
    access_token: str,
    client: httpx.AsyncClient,
    existing_contacts: Optional[List[CanonicalContact]] = None,
    existing_by_remote_id: Optional[Dict[str, CanonicalContact]] = None,
    sync_mode: str = "two_way",
    refresh_token_fn: Optional[Callable[[], Awaitable[str]]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """In two_way mode, keep one primary Graph contact per canonical/identity match and DELETE duplicates."""
    norm_mode = str(sync_mode or "two_way").strip().lower()
    if norm_mode != "two_way" or len(raw_contacts) < 2:
        return raw_contacts, []

    canonical_pool: Dict[str, CanonicalContact] = {}
    for c in existing_contacts or []:
        canonical_pool[str(c.id)] = c
    for c in (existing_by_remote_id or {}).values():
        canonical_pool.setdefault(str(c.id), c)

    by_remote_id: Dict[str, CanonicalContact] = dict(existing_by_remote_id or {})
    linked_ids_by_cid: Dict[str, Set[str]] = {}
    by_email: Dict[str, Set[str]] = {}
    by_phone: Dict[str, Set[str]] = {}
    by_name: Dict[str, Set[str]] = {}
    canonical_signals: Dict[str, Tuple[str, Set[str], Set[str]]] = {}

    for cid, c in canonical_pool.items():
        lnk = (c.links or {}).get("m365")
        rid = str((lnk.remote_id if lnk else "") or (c.source_accounts or {}).get("m365") or "").strip()
        if rid:
            by_remote_id.setdefault(rid, c)
            linked_ids_by_cid.setdefault(cid, set()).add(rid)
        cname, cemails, cphones = _extract_canonical_signals(c)
        canonical_signals[cid] = (cname, cemails, cphones)
        for em in cemails:
            by_email.setdefault(em, set()).add(cid)
        for ph in cphones:
            by_phone.setdefault(ph, set()).add(cid)
        if cname:
            by_name.setdefault(cname, set()).add(cid)

    n = len(raw_contacts)
    parent = list(range(n))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    cid_first_idx: Dict[str, int] = {}
    name_email_first: Dict[Tuple[str, str], int] = {}
    name_phone_first: Dict[Tuple[str, str], int] = {}
    resolved_cids: List[Optional[str]] = [None] * n

    for idx, raw in enumerate(raw_contacts):
        rid = str(raw.get("id") or "").strip()
        if not rid:
            continue
        gname, gemails, gphones = _extract_graph_contact_signals(raw)
        matched_cid: Optional[str] = None
        if rid in by_remote_id:
            matched_cid = str(by_remote_id[rid].id)
        if matched_cid is None:
            for em in gemails:
                cids = by_email.get(em)
                if cids and len(cids) == 1:
                    matched_cid = next(iter(cids))
                    break
        if matched_cid is None:
            for ph in gphones:
                cids = by_phone.get(ph)
                if cids and len(cids) == 1:
                    cand_cid = next(iter(cids))
                    cname, _, _ = canonical_signals.get(cand_cid, ("", set(), set()))
                    if not gname or not cname or gname == cname:
                        matched_cid = cand_cid
                        break
        if matched_cid is None and gname:
            cids = by_name.get(gname)
            if cids and len(cids) == 1:
                cand_cid = next(iter(cids))
                _, cemails, cphones = canonical_signals.get(cand_cid, ("", set(), set()))
                email_conflict = bool(gemails and cemails and not (gemails & cemails))
                phone_conflict = bool(gphones and cphones and not (gphones & cphones))
                if not email_conflict and not phone_conflict:
                    matched_cid = cand_cid

        resolved_cids[idx] = matched_cid
        if matched_cid is not None:
            if matched_cid in cid_first_idx:
                _union(cid_first_idx[matched_cid], idx)
            else:
                cid_first_idx[matched_cid] = idx
        if gname:
            for em in gemails:
                key = (gname, em)
                if key in name_email_first:
                    _union(name_email_first[key], idx)
                else:
                    name_email_first[key] = idx
            for ph in gphones:
                key = (gname, ph)
                if key in name_phone_first:
                    _union(name_phone_first[key], idx)
                else:
                    name_phone_first[key] = idx

    groups_map: Dict[int, List[int]] = {}
    for idx in range(n):
        if str(raw_contacts[idx].get("id") or "").strip():
            groups_map.setdefault(_find(idx), []).append(idx)

    token = access_token
    auth_headers = {"Authorization": f"Bearer {token}"}
    deleted_ids: List[str] = []
    deleted_set: Set[str] = set()

    for indices in groups_map.values():
        if len(indices) < 2:
            continue
        preferred_rids: Set[str] = set()
        for i in indices:
            cid = resolved_cids[i]
            if cid:
                preferred_rids.update(linked_ids_by_cid.get(cid, set()))
        for rid_k in by_remote_id:
            if any(str(raw_contacts[i].get("id") or "").strip() == rid_k for i in indices):
                preferred_rids.add(rid_k)

        scored: List[Tuple[Tuple[int, int, int, int], int]] = []
        for i in indices:
            raw = raw_contacts[i]
            rid = str(raw.get("id") or "").strip()
            is_linked = 1 if rid in preferred_rids else 0
            has_photo = 0
            try:
                p_resp = await client.get(
                    f"{GRAPH_API_BASE}/me/contacts/{rid}/photo/$value",
                    headers=auth_headers,
                )
                if p_resp.status_code == 401 and refresh_token_fn is not None:
                    token = await refresh_token_fn()
                    auth_headers = {"Authorization": f"Bearer {token}"}
                    p_resp = await client.get(
                        f"{GRAPH_API_BASE}/me/contacts/{rid}/photo/$value",
                        headers=auth_headers,
                    )
                if p_resp.status_code == 200 and p_resp.content:
                    has_photo = 1
            except Exception:
                has_photo = 0
            scored.append(((is_linked, has_photo, _graph_field_score(raw), -i), i))

        scored.sort(reverse=True)
        keeper_idx = scored[0][1]
        keeper_rid = str(raw_contacts[keeper_idx].get("id") or "").strip()
        for _, dup_idx in scored[1:]:
            dup_raw = raw_contacts[dup_idx]
            dup_rid = str(dup_raw.get("id") or "").strip()
            if not dup_rid or dup_rid == keeper_rid or dup_rid in deleted_set:
                continue
            del_url = f"{GRAPH_API_BASE}/me/contacts/{dup_rid}"
            del_resp = await client.delete(del_url, headers=auth_headers)
            if del_resp.status_code == 401 and refresh_token_fn is not None:
                token = await refresh_token_fn()
                auth_headers = {"Authorization": f"Bearer {token}"}
                del_resp = await client.delete(del_url, headers=auth_headers)
            if del_resp.status_code in (200, 204, 404):
                deleted_set.add(dup_rid)
                deleted_ids.append(dup_rid)
            else:
                log_event(
                    "WARN",
                    "m365",
                    "dedupe",
                    format_graph_api_error(del_resp, action="Microsoft Graph duplicate delete"),
                    details={"duplicate_remote_id": dup_rid, "keeper_remote_id": keeper_rid},
                )

    if deleted_ids:
        log_event(
            "INFO",
            "m365",
            "dedupe",
            f"Consolidated {len(deleted_ids)} duplicate Microsoft 365 contact(s)",
            details={"deleted_count": len(deleted_ids), "deleted_remote_ids": deleted_ids[:50]},
            category="sync",
        )

    filtered = [
        raw
        for raw in raw_contacts
        if str(raw.get("id") or "").strip() not in deleted_set
    ]
    return filtered, deleted_ids


def find_matching_graph_contact_ids(
    tombstone: DeletedContactTombstone,
    graph_contacts: List[Dict[str, Any]],
) -> List[str]:
    """Return all Microsoft Graph contact IDs matching a DeletedContactTombstone."""
    matched_ids: List[str] = []
    seen: Set[str] = set()
    m365_link = (tombstone.links or {}).get("m365")
    stored_rid = str(
        (tombstone.provider_ids or {}).get("m365")
        or (m365_link.remote_id if m365_link is not None else "")
        or ""
    ).strip()
    t_emails = {_norm_m365_email(e) for e in (tombstone.emails or [])}
    t_emails.discard("")
    t_phones = {_norm_m365_phone(p) for p in (tombstone.phones or [])}
    t_phones.discard("")
    t_name = _norm_m365_name(tombstone.first_name, tombstone.last_name, tombstone.display_name)

    for raw in graph_contacts or []:
        if not isinstance(raw, dict):
            continue
        rid = str(raw.get("id") or "").strip()
        if not rid or rid in seen:
            continue
        if stored_rid and rid == stored_rid:
            seen.add(rid)
            matched_ids.append(rid)
            continue
        gname, gemails, gphones = _extract_graph_contact_signals(raw)
        email_hit = bool(t_emails and (t_emails & gemails))
        phone_hit = bool(t_phones and (t_phones & gphones))
        name_hit = False
        if t_name and gname and t_name == gname:
            email_conflict = bool(t_emails and gemails and not email_hit)
            phone_conflict = bool(t_phones and gphones and not phone_hit)
            if not email_conflict and not phone_conflict:
                name_hit = True
        if email_hit or phone_hit or name_hit:
            seen.add(rid)
            matched_ids.append(rid)
    return matched_ids


class M365GraphClient:
    def __init__(
        self,
        client_id: str,
        tenant_id: str = "common",
        client_secret: Optional[str] = None,
        account_config: Optional[AccountConfig] = None,
        cache_path: Optional[str] = None,
    ):
        self.client_id = client_id
        self.tenant_id = tenant_id or "common"
        self.client_secret = client_secret
        self.account_config = account_config
        self.cache_path = Path(cache_path) if cache_path else DEFAULT_M365_CACHE_PATH
        self.authority = f"https://login.microsoftonline.com/{self.tenant_id}"
        self.token_cache = msal.SerializableTokenCache()
        if self.cache_path.is_file():
            try:
                self.token_cache.deserialize(self.cache_path.read_text(encoding="utf-8"))
            except Exception:
                pass
        if client_secret:
            self.scopes = ["https://graph.microsoft.com/.default"]
            self.app = msal.ConfidentialClientApplication(
                client_id,
                authority=self.authority,
                client_credential=client_secret,
                token_cache=self.token_cache,
            )
        else:
            self.scopes = list(M365_OAUTH_SCOPES)
            self.app = msal.PublicClientApplication(
                client_id,
                authority=self.authority,
                token_cache=self.token_cache,
            )

    async def get_access_token(self) -> str:
        if isinstance(self.app, msal.ConfidentialClientApplication):
            result = await asyncio.to_thread(
                self.app.acquire_token_for_client, scopes=self.scopes
            )
        else:
            accounts = self.app.get_accounts()
            result = (
                await asyncio.to_thread(
                    self.app.acquire_token_silent, self.scopes, account=accounts[0]
                )
                if accounts
                else None
            ) or {}
        if isinstance(result, dict) and "access_token" in result:
            if self.token_cache.has_state_changed:
                _atomic_write_text(self.cache_path, self.token_cache.serialize())
            return str(result["access_token"])
        raise Exception(
            f"Could not acquire token: {(result or {}).get('error_description', 'Re-authenticate via browser OAuth')}"
        )

    async def get_contacts_delta(
        self, access_token: str, sync_token: Optional[str] = None
    ) -> Dict[str, Any]:
        """Fetch contacts incrementally using `/me/contacts/delta` (preserving `categories`)."""
        headers = {"Authorization": f"Bearer {access_token}"}
        if sync_token and sync_token.startswith("http"):
            next_url: Optional[str] = sync_token
        else:
            next_url = f"{GRAPH_API_BASE}/me/contacts/delta"
            if sync_token:
                headers["If-None-Match"] = sync_token

        items: List[Dict[str, Any]] = []
        next_delta_link: Optional[str] = sync_token

        async with httpx.AsyncClient(timeout=20.0) as client:
            while next_url:
                resp = await client.get(next_url, headers=headers)
                if resp.status_code == 304:
                    return {
                        "value": [],
                        "@odata.deltaLink": next_delta_link,
                        "not_modified": True,
                    }
                if resp.status_code != 200:
                    raise RuntimeError(
                        f"Microsoft Graph contacts delta failed (HTTP {resp.status_code})"
                    )
                payload = resp.json()
                items.extend(payload.get("value") or [])
                if payload.get("@odata.deltaLink"):
                    next_delta_link = payload["@odata.deltaLink"]
                next_url = payload.get("@odata.nextLink")
                headers.pop("If-None-Match", None)

        return {
            "value": items,
            "@odata.deltaLink": next_delta_link,
        }

    async def get_contact_photo(
        self,
        access_token: str,
        remote_id: str,
        client: Optional[httpx.AsyncClient] = None,
    ) -> Optional[bytes]:
        """Fetch `/me/contacts/{id}/photo/$value` from Microsoft Graph, ignoring 404 and caching under bridge/.state/photos/."""
        if not remote_id:
            return None
        headers = {"Authorization": f"Bearer {access_token}"}
        url = f"{GRAPH_API_BASE}/me/contacts/{remote_id}/photo/$value"
        try:
            if client is not None:
                resp = await client.get(url, headers=headers)
            else:
                async with httpx.AsyncClient(timeout=15.0) as local_client:
                    resp = await local_client.get(url, headers=headers)
            if resp.status_code == 404:
                return None
            if resp.status_code == 200 and resp.content:
                w, h = get_image_dimensions(resp.content)
                if w > 0 and h > 0:
                    orig_bytes, _, _ = normalize_original_avatar_bytes(resp.content)
                    photo_hash = compute_avatar_hash(orig_bytes)
                    _m365_cache_photo_bytes(remote_id, orig_bytes)
                    _m365_cache_photo_bytes(photo_hash, orig_bytes, direct_name=photo_hash)
                    return orig_bytes
        except Exception:
            return None
        return None

    async def update_contact_photo(
        self,
        access_token: str,
        remote_id: str,
        contact: CanonicalContact,
        photo_bytes: Optional[bytes] = None,
        force: bool = False,
        client: Optional[httpx.AsyncClient] = None,
    ) -> bool:
        """PUT <=512x512 JPEG bytes to `/me/contacts/{id}/photo/$value` when avatar_hash changes."""
        if not remote_id:
            return False
        link = contact.links.get("m365")
        if not force:
            if not contact.avatar_hash:
                return False
            if link and link.last_synced_avatar_hash == contact.avatar_hash:
                return False

        raw = photo_bytes if photo_bytes is not None else _m365_read_cached_photo_bytes(contact)
        if not raw:
            return False

        upload_jpeg = prepare_graph_photo_jpeg(raw) or raw
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "image/jpeg",
        }
        url = f"{GRAPH_API_BASE}/me/contacts/{remote_id}/photo/$value"
        if client is not None:
            resp = await client.put(url, headers=headers, content=upload_jpeg)
        else:
            async with httpx.AsyncClient(timeout=20.0) as local_client:
                resp = await local_client.put(url, headers=headers, content=upload_jpeg)
        if 200 <= resp.status_code < 300:
            if link is not None and contact.avatar_hash:
                link.last_synced_avatar_hash = contact.avatar_hash
            return True
        return False

    async def pull_contacts(
        self,
        access_token: str,
        sync_token: Optional[str] = None,
        existing_by_remote_id: Optional[Dict[str, CanonicalContact]] = None,
        existing_groups: Optional[List[ContactGroup]] = None,
        preserve_local_tags: Optional[Set[str]] = None,
        sync_mode: str = "two_way",
        existing_contacts: Optional[List[CanonicalContact]] = None,
    ) -> Dict[str, Any]:
        """Pull contacts via paginated `GET /v1.0/me/contacts` (with duplicate consolidation in two_way) or delta."""
        existing_map = existing_by_remote_id or {}
        norm_mode = str(sync_mode or "two_way").strip().lower()
        use_full_list = norm_mode == "two_way" or not sync_token

        contacts: List[CanonicalContact] = []
        deleted_ids: List[str] = []
        categories_by_contact: Dict[uuid.UUID, List[str]] = {}
        next_delta_link: Optional[str] = sync_token

        async with httpx.AsyncClient(timeout=15.0) as photo_client:
            if use_full_list:
                raw_items = await fetch_all_graph_contacts(
                    access_token=access_token,
                    client=photo_client,
                )
                raw_items, _ = await consolidate_m365_duplicate_contacts(
                    raw_contacts=raw_items,
                    access_token=access_token,
                    client=photo_client,
                    existing_contacts=existing_contacts,
                    existing_by_remote_id=existing_map,
                    sync_mode=norm_mode,
                )
            else:
                delta = await self.get_contacts_delta(access_token=access_token, sync_token=sync_token)
                raw_items = list(delta.get("value") or [])
                next_delta_link = delta.get("@odata.deltaLink") or next_delta_link
            for raw in raw_items:
                remote_id = str(raw.get("id") or "").strip()
                if "@removed" in raw:
                    if remote_id:
                        deleted_ids.append(remote_id)
                    continue
                contact = graph_contact_to_canonical(
                    raw,
                    existing=existing_map.get(remote_id),
                    existing_groups=existing_groups,
                    preserve_local_tags=preserve_local_tags,
                )
                categories_by_contact[contact.id] = extract_graph_categories(raw)
                if remote_id:
                    photo_bytes = await self.get_contact_photo(
                        access_token=access_token,
                        remote_id=remote_id,
                        client=photo_client,
                    )
                    if photo_bytes:
                        try:
                            if not (contact.avatar_source == "manual" and contact.avatar_hash):
                                inc_hash = compute_avatar_hash(photo_bytes)
                                inc_w, inc_h = get_image_dimensions(photo_bytes)
                                local_w, local_h, local_size = get_contact_avatar_metrics(contact.id)
                                local_w = local_w or (contact.avatar_width or 0)
                                local_h = local_h or (contact.avatar_height or 0)
                                has_local = bool(contact.avatar_hash or local_w * local_h > 0 or local_size > 0)
                                m365_link = contact.links.get("m365")
                                remote_changed = bool(
                                    m365_link
                                    and m365_link.last_synced_avatar_hash
                                    and inc_hash != m365_link.last_synced_avatar_hash
                                )
                                if (
                                    not has_local
                                    or remote_changed
                                    or (inc_w * inc_h) > (local_w * local_h)
                                ):
                                    saved = save_contact_avatar_with_meta(contact.id, photo_bytes)
                                    contact.avatar_url = saved["avatar_url"]
                                    contact.avatar_hash = saved["avatar_hash"]
                                    contact.avatar_width = saved["width"]
                                    contact.avatar_height = saved["height"]
                                    contact.avatar_source = "m365"
                                    if saved.get("avatar_hash"):
                                        _m365_cache_photo_bytes(
                                            saved["avatar_hash"],
                                            photo_bytes,
                                            direct_name=saved["avatar_hash"],
                                        )
                                    if "m365" in contact.links:
                                        contact.links["m365"].last_synced_avatar_hash = saved["avatar_hash"]
                        except Exception:
                            pass
                contacts.append(contact)

        groups = build_contact_groups_from_m365_categories(
            contacts=contacts,
            existing_groups=existing_groups,
            categories_by_contact=categories_by_contact,
        )
        return {
            "contacts": contacts,
            "deleted_ids": deleted_ids,
            "groups": groups,
            "next_sync_token": next_delta_link,
        }

    async def upsert_contact(
        self,
        access_token: str,
        contact: CanonicalContact,
        remote_id: Optional[str] = None,
        groups: Optional[List[ContactGroup]] = None,
        excluded_tags: Optional[Set[str]] = None,
    ) -> Dict[str, Any]:
        """Create or update a Microsoft Graph contact, syncing unified `groups` to `categories`."""
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }
        payload = canonical_to_graph_payload(
            contact, groups=groups, excluded_tags=excluded_tags
        )
        display_name = str(payload.get("displayName") or "Unnamed Contact")
        existing_link = contact.links.get("m365")
        prev_avatar_hash = existing_link.last_synced_avatar_hash if existing_link else None
        target_id = remote_id or (
            existing_link.remote_id if existing_link else None
        ) or contact.source_accounts.get("m365")

        async with httpx.AsyncClient(timeout=20.0) as client:
            if target_id:
                patch_headers = dict(headers)
                if existing_link is not None and existing_link.etag:
                    patch_headers["If-Match"] = str(existing_link.etag)
                resp = await client.patch(
                    f"{GRAPH_API_BASE}/me/contacts/{target_id}",
                    headers=patch_headers,
                    json=payload,
                )
                if resp.status_code in (409, 412):
                    get_resp = await client.get(
                        f"{GRAPH_API_BASE}/me/contacts/{target_id}",
                        headers={"Authorization": f"Bearer {access_token}"},
                    )
                    if get_resp.status_code == 404:
                        resp = get_resp
                    else:
                        retry_headers = dict(headers)
                        if get_resp.status_code == 200:
                            fresh_data = get_resp.json()
                            fresh_etag = fresh_data.get("@odata.etag") or fresh_data.get("changeKey")
                            if fresh_etag:
                                retry_headers["If-Match"] = str(fresh_etag)
                                if existing_link is not None:
                                    existing_link.etag = str(fresh_etag)
                        resp = await client.patch(
                            f"{GRAPH_API_BASE}/me/contacts/{target_id}",
                            headers=retry_headers,
                            json=payload,
                        )
                if resp.status_code == 404:
                    log_event(
                        "WARN",
                        "m365",
                        "push",
                        f"Microsoft Graph contact '{display_name}' ({target_id}) returned 404; recreating via POST",
                        details={"contact_id": str(contact.id), "stale_remote_id": target_id},
                        category="sync",
                        affected_contacts=[{"id": str(contact.id), "name": display_name}],
                    )
                    target_id = None
                    resp = await client.post(
                        f"{GRAPH_API_BASE}/me/contacts",
                        headers=headers,
                        json=payload,
                    )
            else:
                resp = await client.post(
                    f"{GRAPH_API_BASE}/me/contacts",
                    headers=headers,
                    json=payload,
                )
            if resp.status_code >= 400:
                err_msg = format_graph_api_error(
                    resp,
                    action="Microsoft Graph push",
                    contact_name=display_name,
                )
                is_per_contact = resp.status_code in _GRAPH_PER_CONTACT_STATUS_CODES
                log_event(
                    "WARN" if is_per_contact else "ERROR",
                    "m365",
                    "push",
                    err_msg,
                    details={
                        "contact_id": str(contact.id),
                        "contact_name": display_name,
                        "status_code": resp.status_code,
                        "response_body": (resp.text or "")[:300],
                    },
                    category="sync",
                    affected_contacts=[{"id": str(contact.id), "name": display_name}],
                )
                if is_per_contact:
                    raise GraphPerContactError(err_msg)
                raise RuntimeError(err_msg)
            if not (200 <= resp.status_code < 300):
                raise RuntimeError(
                    format_graph_api_error(
                        resp,
                        action="Microsoft Graph push",
                        contact_name=display_name,
                    )
                )
            data = resp.json()
            new_id = str(data.get("id") or target_id or "").strip()
            new_etag = data.get("changeKey") or data.get("@odata.etag")
            if new_id:
                contact.source_accounts["m365"] = new_id
                contact.links["m365"] = ProviderLink(
                    provider="m365",
                    remote_id=new_id,
                    etag=str(new_etag) if new_etag else None,
                    last_synced_avatar_hash=prev_avatar_hash,
                )
                if contact.avatar_hash and contact.avatar_hash != prev_avatar_hash:
                    await self.update_contact_photo(
                        access_token=access_token,
                        remote_id=new_id,
                        contact=contact,
                        client=client,
                    )
            return data

    async def update_contact_categories(
        self,
        access_token: str,
        remote_id: str,
        categories: List[str],
    ) -> bool:
        """Directly PATCH `categories: List[str]` on an existing Microsoft Graph contact."""
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }
        normalized_categories = _dedupe_preserve_order(categories)
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.patch(
                f"{GRAPH_API_BASE}/me/contacts/{remote_id}",
                headers=headers,
                json={"categories": normalized_categories},
            )
            return 200 <= resp.status_code < 300

    async def sync_groups(
        self,
        groups: List[ContactGroup],
        contacts: List[CanonicalContact],
        deleted_groups: Optional[List[DeletedGroupTombstone]] = None,
        access_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Push unified group names to Outlook `categories` and purge deleted/pruned names."""
        token = access_token or await self.get_access_token()
        return await sync_m365_groups(
            access_token=token,
            groups=groups,
            contacts=contacts,
            deleted_groups=deleted_groups,
        )

    async def delete_contact(
        self,
        remote_id: str,
        access_token: Optional[str] = None,
        client: Optional[httpx.AsyncClient] = None,
        tombstone: Optional[DeletedContactTombstone] = None,
        graph_contacts: Optional[List[Dict[str, Any]]] = None,
    ) -> bool:
        """Delete a Microsoft 365 contact via Graph API, treating 404 as already deleted."""
        target_ids: List[str] = []
        seen: Set[str] = set()
        clean_rid = str(remote_id or "").strip()
        if clean_rid:
            seen.add(clean_rid)
            target_ids.append(clean_rid)
        if tombstone is not None:
            if graph_contacts is None:
                token_for_list = access_token or await self.get_access_token()
                graph_contacts = await fetch_all_graph_contacts(token_for_list, client=client)
            for matched_id in find_matching_graph_contact_ids(tombstone, graph_contacts):
                if matched_id not in seen:
                    seen.add(matched_id)
                    target_ids.append(matched_id)
        if not target_ids:
            return True
        token = access_token or await self.get_access_token()
        headers = {"Authorization": f"Bearer {token}"}
        all_ok = True
        for target_id in target_ids:
            url = f"{GRAPH_API_BASE}/me/contacts/{target_id}"
            if client is not None:
                resp = await client.delete(url, headers=headers)
            else:
                async with httpx.AsyncClient(timeout=15.0) as local_client:
                    resp = await local_client.delete(url, headers=headers)
            if resp.status_code in (200, 204, 404):
                continue
            all_ok = False
            err_msg = format_graph_api_error(resp, action="Microsoft Graph delete")
            log_event(
                "ERROR",
                "m365",
                "delete",
                err_msg,
                details={
                    "remote_id": target_id,
                    "status_code": resp.status_code,
                    "response_body": (resp.text or "")[:500],
                },
            )
        return all_ok


async def fetch_m365_remote_count(access_token: str) -> Optional[int]:
    """Fetch total remote Microsoft 365 Contacts count without storing any contact records."""
    token = (access_token or "").strip()
    if not token:
        return None
    headers = {"Authorization": f"Bearer {token}", "ConsistencyLevel": "eventual"}
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            resp = await client.get(f"{GRAPH_API_BASE}/me/contacts/$count", headers=headers)
            if resp.status_code == 200:
                text = (resp.text or "").strip()
                if text.isdigit():
                    return int(text)
            fallback = await client.get(
                f"{GRAPH_API_BASE}/me/contacts",
                params={"$top": "1", "$count": "true", "$select": "id"},
                headers=headers,
            )
            if fallback.status_code == 200:
                count_val = fallback.json().get("@odata.count")
                if count_val is not None:
                    return int(count_val)
    except Exception:
        return None
    return None
