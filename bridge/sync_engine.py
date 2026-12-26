import asyncio
import base64
import datetime
import hashlib
import json
import os
import tempfile
import threading
import time
import urllib.parse
import uuid
import weakref
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

import httpx
import msal
import phonenumbers

try:
    from google.auth.transport.requests import Request as GoogleAuthRequest
    from google.oauth2.credentials import Credentials as GoogleOAuthCredentials
except ImportError:  # pragma: no cover - optional dependency
    GoogleAuthRequest = None
    GoogleOAuthCredentials = None

try:
    import vobject
except ImportError:
    vobject = None

from bridge.avatars import (
    compute_avatar_hash,
    embed_vcard_photo,
    extract_vcard_photo,
    get_contact_avatar_metrics,
    get_image_dimensions,
    normalize_original_avatar_bytes,
    read_contact_original_avatar,
    save_contact_avatar_with_meta,
)
from bridge.audit_helpers import compute_contact_field_changes, contact_display_name
from bridge.dedupe import ContactDeduplicator, DEFAULT_BACKUP_DIR, _parse_vcard_block
from bridge.providers.google import (
    GOOGLE_429_BACKOFF_SCHEDULE,
    GOOGLE_BATCH_CREATE_CHUNK_SIZE,
    GOOGLE_BATCH_GET_CHUNK_SIZE,
    GOOGLE_BATCH_UPDATE_CHUNK_SIZE,
    GOOGLE_PERSON_FIELDS,
    GooglePeopleClient,
    _apply_refreshed_google_etag_and_metadata,
    _contact_google_resource,
    _google_name_cluster_keys,
    _google_request,
    _normalize_google_email,
    _normalize_google_phone_last10,
    _parse_retry_after,
    _sanitize_google_person_metadata,
    consolidate_google_duplicate_connections,
    build_google_connection_index,
    build_google_person_payload,
    cache_google_link_etag,
    cache_photo_bytes,
    extract_google_contact_source_etag,
    extract_google_emails,
    extract_google_organization,
    extract_google_person_etag,
    extract_google_person_name,
    extract_person_group_resource_names,
    fetch_all_google_connections,
    fetch_google_person_etag,
    fetch_google_person_etag_and_metadata,
    fetch_google_person_etags_batch,
    fetch_google_photo_bytes,
    format_google_api_error,
    get_google_connection_metadata,
    get_google_link_etag,
    get_google_link_metadata,
    get_google_link_photo_hash,
    index_canonical_into_google_index,
    index_google_person_into_connection_index,
    is_stale_etag_response,
    is_valid_google_person_resource,
    match_google_connection,
    normalize_google_resource_name,
    relink_contacts_to_consolidated_google_winners,
    set_google_link_photo_hash,
)
from bridge.providers.m365 import (
    GraphPerContactError,
    _m365_read_cached_photo_bytes,
    _extract_canonical_signals,
    _extract_graph_contact_signals,
    canonical_to_graph_payload,
    consolidate_m365_duplicate_contacts,
    fetch_all_graph_contacts,
    find_matching_graph_contact_ids,
    format_graph_api_error,
    prepare_graph_photo_jpeg,
    sanitize_graph_contact_payload,
    sync_m365_groups,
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
    ProviderType,
)

STATE_DIR = os.environ.get("CONTACTSCRAFT_STATE_DIR") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), ".state"
)
HUB_STATE_PATH = os.path.join(STATE_DIR, "hub_state.json")
MASS_DELETE_THRESHOLD = 25


class MassDeletionBlockedError(Exception):
    """Raised when a sync cycle would delete more contacts than allowed without force=True."""

    def __init__(self, planned_deletions: int, threshold: int = MASS_DELETE_THRESHOLD):
        self.planned_deletions = planned_deletions
        self.threshold = threshold
        super().__init__(
            f"Mass-deletion safety guard blocked sync: {planned_deletions} contacts "
            f"would be deleted (limit {threshold}). Pass force=true to proceed."
        )


class ETagConflictError(Exception):
    """Raised when a remote provider rejects an update due to an ETag mismatch."""

    def __init__(self, provider: str, remote_id: str, detail: str = "ETag mismatch"):
        self.provider = provider
        self.remote_id = remote_id
        self.detail = detail
        super().__init__(f"{provider} conflict for {remote_id}: {detail}")


@dataclass
class RemoteContactRecord:
    provider: ProviderType
    remote_id: str
    etag: Optional[str] = None
    deleted: bool = False
    first_name: str = ""
    last_name: str = ""
    nick_name: Optional[str] = None
    company: Optional[str] = None
    title: Optional[str] = None
    emails: List[EmailEntry] = field(default_factory=list)
    phones: List[PhoneEntry] = field(default_factory=list)
    addresses: List[AddressEntry] = field(default_factory=list)
    notes: Optional[str] = None
    raw_vcard: Optional[str] = None
    avatar_bytes: Optional[bytes] = None
    avatar_hash: Optional[str] = None
    avatar_width: Optional[int] = None
    avatar_height: Optional[int] = None
    updated_at: Optional[float] = None
    metadata: Optional[Dict[str, Any]] = None


@dataclass
class PullResult:
    records: List[RemoteContactRecord] = field(default_factory=list)
    deleted_remote_ids: List[str] = field(default_factory=list)
    next_sync_token: Optional[str] = None
    groups: List[Dict[str, Any]] = field(default_factory=list)
    consolidated_google_winners: List[Tuple[Dict[str, Any], Set[str]]] = field(default_factory=list)


@dataclass
class PushResult:
    remote_id: str
    etag: Optional[str] = None
    raw_vcard: Optional[str] = None
    conflict: bool = False
    synced_avatar_hash: Optional[str] = None
    skipped: bool = False
    skip_reason: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None


def normalize_phone_e164(number: str, country_code: Optional[str] = None) -> str:
    """Normalize a phone number to E.164 format when possible."""
    raw = (number or "").strip()
    if not raw:
        return ""
    try:
        parsed = phonenumbers.parse(raw, country_code or "US")
        if phonenumbers.is_valid_number(parsed):
            return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
    except Exception:
        pass
    digits = "".join(ch for ch in raw if ch.isdigit() or ch == "+")
    return digits or raw


def normalize_email(email: str) -> str:
    """Normalize an email address to trimmed lowercase."""
    return str(email or "").strip().lower()


def normalize_icloud_uid(raw_uid: Optional[str]) -> str:
    """Normalize an iCloud CardDAV UID into a canonical RFC 4122 UUIDv4 string."""
    candidate = (raw_uid or "").strip()
    if not candidate:
        return str(uuid.uuid4())
    try:
        parsed = uuid.UUID(candidate)
        if parsed.version == 4:
            return str(parsed)
    except ValueError:
        pass
    digest = bytearray(hashlib.sha256(candidate.encode("utf-8")).digest()[:16])
    digest[6] = (digest[6] & 0x0F) | 0x40  # version 4
    digest[8] = (digest[8] & 0x3F) | 0x80  # RFC 4122 variant
    return str(uuid.UUID(bytes=bytes(digest)))


_SYNTHETIC_ACCOUNT_NOTE_VALUES = {
    "icloud",
    "google",
    "gmail",
    "m365",
    "microsoft 365",
    "office 365",
    "exchange",
    "outlook",
    "local",
    "on my mac",
    "card",
    "macos",
}


def _is_synthetic_account_note_line(line: str) -> bool:
    stripped = line.strip()
    low = stripped.lower()
    if not low.startswith("account:"):
        return False
    val = stripped.split(":", 1)[1].strip().lower()
    if not val or val in _SYNTHETIC_ACCOUNT_NOTE_VALUES:
        return True
    return "@" in val and " " not in val


def _is_company_or_title_note_line(line: str) -> bool:
    low = line.strip().lower()
    return low.startswith("company:") or low.startswith("title:")


def normalize_contact_notes(
    notes: Optional[str],
    company: Optional[str] = None,
    title: Optional[str] = None,
) -> Optional[str]:
    """Strip legacy synthetic Account:/Company:/Title: metadata lines from contact notes."""
    if not notes:
        return None
    clean_company = str(company or "").strip().lower()
    clean_title = str(title or "").strip().lower()
    raw_lines = str(notes).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    kept: List[str] = []
    for raw_line in raw_lines:
        stripped = raw_line.strip()
        if _is_synthetic_account_note_line(stripped):
            continue
        low = stripped.lower()
        if clean_company and low.startswith("company:"):
            if stripped.split(":", 1)[1].strip().lower() == clean_company:
                continue
        if clean_title and low.startswith("title:"):
            if stripped.split(":", 1)[1].strip().lower() == clean_title:
                continue
        kept.append(raw_line)
    while kept and (not kept[0].strip() or _is_company_or_title_note_line(kept[0])):
        kept.pop(0)
    while kept and (not kept[-1].strip() or _is_company_or_title_note_line(kept[-1])):
        kept.pop()
    cleaned = "\n".join(kept).strip()
    return cleaned or None


def _parse_remote_timestamp(raw: Any) -> Optional[float]:
    """Parse an ISO-8601, vCard REV, or numeric timestamp into UTC epoch seconds."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if val > 0 else None
    if isinstance(raw, datetime.datetime):
        dt = raw if raw.tzinfo is not None else raw.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    text = str(raw).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    except ValueError:
        pass
    for fmt in ("%Y%m%dT%H%M%S%z", "%Y%m%dT%H%M%S", "%Y%m%d"):
        try:
            dt = datetime.datetime.strptime(str(raw).strip(), fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return dt.timestamp()
        except ValueError:
            continue
    return None


def _provider_sync_priority(provider: str) -> int:
    """Return deterministic conflict priority when remote timestamps are absent/equal."""
    return {
        "local": 5,
        "icloud": 4,
        "macos": 3,
        "google": 2,
        "m365": 1,
    }.get(str(provider or "").strip().lower(), 0)


def _normalized_contact_payload(
    contact: CanonicalContact, *, include_avatar: bool = True
) -> Dict[str, Any]:
    emails = sorted(
        (
            (e.label or "").strip().lower(),
            normalize_email(str(e.email)),
        )
        for e in contact.emails
    )
    phones = sorted(
        (
            (p.label or "").strip().lower(),
            normalize_phone_e164(p.number, p.country_code),
        )
        for p in contact.phones
    )
    addresses = sorted(
        (
            (a.label or "").strip().lower(),
            (a.street or "").strip(),
            (a.city or "").strip(),
            (a.state or "").strip(),
            (a.zip or "").strip(),
            (a.country or "").strip(),
            (a.formatted or "").strip(),
        )
        for a in contact.addresses
    )
    normalized_notes = normalize_contact_notes(
        contact.notes,
        company=getattr(contact, "company", None),
        title=getattr(contact, "title", None),
    )
    payload: Dict[str, Any] = {
        "first_name": (contact.first_name or "").strip(),
        "last_name": (contact.last_name or "").strip(),
        "nick_name": (contact.nick_name or "").strip(),
        "company": (getattr(contact, "company", None) or "").strip(),
        "title": (getattr(contact, "title", None) or "").strip(),
        "emails": emails,
        "phones": phones,
        "addresses": addresses,
        "notes": normalized_notes or "",
    }
    if include_avatar:
        payload["avatar_hash"] = (contact.avatar_hash or "").strip()
    return payload


def compute_contact_hash(contact: CanonicalContact) -> str:
    """Deterministic hash of canonical contact fields (excluding provider metadata)."""
    payload = _normalized_contact_payload(contact, include_avatar=True)
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def compute_contact_content_hash(contact: CanonicalContact) -> str:
    """Deterministic hash of normalized contact fields excluding avatar_hash."""
    payload = _normalized_contact_payload(contact, include_avatar=False)
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _vcard_escape_text(value: Optional[str], multiline: bool = False) -> str:
    """Escape vCard 3.0 special characters and prevent raw CR/LF from breaking card lines."""
    s = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    s = s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    if multiline:
        return s.replace("\n", "\\n")
    return " ".join(part.strip() for part in s.split("\n") if part.strip())


def _shrink_photo_for_icloud(avatar_bytes: bytes, max_bytes: int = 135_000) -> bytes:
    """Downscale/re-encode oversized avatars so iCloud CardDAV photo size limits are respected."""
    if not avatar_bytes or len(avatar_bytes) <= max_bytes:
        return avatar_bytes
    try:
        from PIL import Image
        import io

        with Image.open(io.BytesIO(avatar_bytes)) as img:
            rgb = img.convert("RGB")
            for max_dim in (512, 384, 256):
                resized = rgb.copy()
                resized.thumbnail((max_dim, max_dim))
                for quality in (82, 70, 58):
                    buf = io.BytesIO()
                    resized.save(buf, format="JPEG", quality=quality, optimize=True)
                    data = buf.getvalue()
                    if len(data) <= max_bytes:
                        return data
            return data  # smallest attempted JPEG
    except Exception:
        return avatar_bytes


def contact_to_vcard(contact: CanonicalContact, uid: Optional[str] = None) -> str:
    """Serialize a CanonicalContact into a vCard 3.0 payload with UUIDv4 UID."""
    card_uid = normalize_icloud_uid(uid or str(contact.id))
    fn_raw = f"{contact.first_name} {contact.last_name}".strip() or "Unnamed Contact"
    lines = [
        "BEGIN:VCARD",
        "VERSION:3.0",
        f"UID:{card_uid}",
        f"N:{_vcard_escape_text(contact.last_name)};{_vcard_escape_text(contact.first_name)};;;",
        f"FN:{_vcard_escape_text(fn_raw)}",
    ]
    if contact.nick_name:
        lines.append(f"NICKNAME:{_vcard_escape_text(contact.nick_name)}")
    if getattr(contact, "company", None):
        lines.append(f"ORG:{_vcard_escape_text(contact.company)}")
    if getattr(contact, "title", None):
        lines.append(f"TITLE:{_vcard_escape_text(contact.title)}")
    for email in contact.emails:
        etype = (email.label or "OTHER").upper()
        lines.append(f"EMAIL;TYPE=INTERNET,{etype}:{_vcard_escape_text(str(email.email))}")
    for phone in contact.phones:
        ptype = (phone.label or "CELL").upper()
        lines.append(f"TEL;TYPE={ptype}:{_vcard_escape_text(phone.number)}")
    for addr in contact.addresses:
        atype = (addr.label or "HOME").upper()
        lines.append(
            f"ADR;TYPE={atype}:;;{_vcard_escape_text(addr.street)};{_vcard_escape_text(addr.city)};"
            f"{_vcard_escape_text(addr.state)};{_vcard_escape_text(addr.zip)};{_vcard_escape_text(addr.country)}"
        )
    cleaned_notes = normalize_contact_notes(
        contact.notes,
        company=getattr(contact, "company", None),
        title=getattr(contact, "title", None),
    )
    if cleaned_notes:
        lines.append(f"NOTE:{_vcard_escape_text(cleaned_notes, multiline=True)}")
    lines.append("END:VCARD")
    vcard = "\r\n".join(lines) + "\r\n"
    avatar_bytes = read_contact_original_avatar(contact.id)
    if avatar_bytes:
        vcard = embed_vcard_photo(vcard, _shrink_photo_for_icloud(avatar_bytes))
    return vcard


_UNKNOWN_GROUP_PLACEHOLDER_NAMES: Set[str] = {
    "unknown videochat",
    "unknown speed",
    "unknown dog walker",
    "unknown partners",
}
_UNKNOWN_GROUP_PLACEHOLDER_SUFFIXES: Set[str] = {
    "videochat",
    "speed",
    "dog walker",
    "partners",
}


def _is_group_vcard_text(vcard_text: str) -> bool:
    """Return True if raw vCard text represents a CardDAV group (KIND:group / X-ADDRESSBOOKSERVER-KIND:group)."""
    for raw_line in (vcard_text or "").splitlines():
        line = raw_line.strip()
        if ":" not in line:
            continue
        prop, val = line.split(":", 1)
        prop_name = prop.split(";", 1)[0].strip().upper()
        if prop_name in ("KIND", "X-ADDRESSBOOKSERVER-KIND") and val.strip().lower() == "group":
            return True
    return False


def parse_vcard_to_record(
    vcard_text: str,
    remote_id: str,
    provider: ProviderType = "icloud",
    etag: Optional[str] = None,
) -> Optional[RemoteContactRecord]:
    """Parse raw vCard text into a RemoteContactRecord."""
    if not vcard_text or not vcard_text.strip():
        return None
    if _is_group_vcard_text(vcard_text):
        return None

    first_name = ""
    last_name = ""
    nick_name: Optional[str] = None
    emails: List[EmailEntry] = []
    phones: List[PhoneEntry] = []
    addresses: List[AddressEntry] = []
    notes: Optional[str] = None

    parsed_ok = False
    if vobject is not None:
        try:
            card = vobject.readOne(vcard_text)
            if hasattr(card, "n") and card.n.value:
                first_name = (card.n.value.given or "").strip()
                last_name = (card.n.value.family or "").strip()
            if (not first_name and not last_name) and hasattr(card, "fn") and card.fn.value:
                parts = str(card.fn.value).strip().split(None, 1)
                first_name = parts[0] if parts else ""
                last_name = parts[1] if len(parts) > 1 else ""
            if hasattr(card, "nickname") and card.nickname.value:
                nick_name = str(card.nickname.value).strip() or None
            if hasattr(card, "note") and card.note.value:
                notes = str(card.note.value).strip() or None
            for item in getattr(card, "email_list", []):
                val = str(item.value).strip()
                if not val:
                    continue
                params = [p.upper() for p in item.params.get("TYPE", [])]
                label = "Work" if "WORK" in params else "Home" if "HOME" in params else "Other"
                try:
                    emails.append(EmailEntry(label=label, email=val))
                except Exception:
                    pass
            for item in getattr(card, "tel_list", []):
                val = str(item.value).strip()
                if not val:
                    continue
                params = [p.upper() for p in item.params.get("TYPE", [])]
                label = "Work" if "WORK" in params else "Home" if "HOME" in params else "Mobile"
                phones.append(PhoneEntry(label=label, number=val))
            for item in getattr(card, "adr_list", []):
                val = item.value
                params = [p.upper() for p in item.params.get("TYPE", [])]
                label = "Work" if "WORK" in params else "Home"
                addresses.append(
                    AddressEntry(
                        label=label,
                        street=getattr(val, "street", None) or None,
                        city=getattr(val, "city", None) or None,
                        state=getattr(val, "region", None) or None,
                        zip=getattr(val, "code", None) or None,
                        country=getattr(val, "country", None) or None,
                    )
                )
            parsed_ok = True
        except Exception:
            parsed_ok = False

    rev_ts: Optional[float] = None
    for raw_line in vcard_text.replace("\r\n", "\n").split("\n"):
        if raw_line.upper().startswith("REV:") or raw_line.upper().startswith("REV;"):
            rev_val = raw_line.split(":", 1)[1].strip() if ":" in raw_line else ""
            rev_ts = _parse_remote_timestamp(rev_val)
            if rev_ts is not None:
                break

    if not parsed_ok:
        fallback = _parse_vcard_block(vcard_text)
        if fallback is None:
            return None
        first_name = fallback.first_name
        last_name = fallback.last_name
        emails = fallback.emails
        phones = fallback.phones
        notes = fallback.notes

    if not first_name and not last_name and not emails and not phones:
        return None
    if not emails and not phones:
        if not first_name:
            return None
        if first_name.strip().lower() == "unknown" and (
            not last_name or last_name.strip().lower() in _UNKNOWN_GROUP_PLACEHOLDER_SUFFIXES
        ):
            return None

    resolved_first = first_name
    resolved_last = last_name
    if not resolved_first:
        if emails:
            resolved_first = str(emails[0].email).split("@")[0]
        elif resolved_last:
            resolved_first = resolved_last
            resolved_last = ""
        elif phones:
            resolved_first = phones[0].number
        else:
            return None

    return RemoteContactRecord(
        provider=provider,
        remote_id=remote_id,
        etag=etag,
        first_name=resolved_first,
        last_name=resolved_last,
        nick_name=nick_name,
        emails=emails,
        phones=phones,
        addresses=addresses,
        notes=notes,
        raw_vcard=vcard_text.strip(),
        updated_at=rev_ts,
    )


class BaseSyncAdapter:
    """Protocol interface for cloud contact provider sync adapters."""

    provider: ProviderType

    async def pull(
        self, credentials: Dict[str, Any], sync_token: Optional[str] = None
    ) -> PullResult:
        raise NotImplementedError

    async def push(
        self,
        credentials: Dict[str, Any],
        contact: CanonicalContact,
        link: Optional[ProviderLink] = None,
    ) -> PushResult:
        raise NotImplementedError

    async def delete(self, credentials: Dict[str, Any], link: ProviderLink) -> bool:
        raise NotImplementedError


class ICloudSyncAdapter(BaseSyncAdapter):
    provider: ProviderType = "icloud"

    def _auth_and_base(self, credentials: Dict[str, Any]) -> Tuple[Tuple[str, str], str]:
        user = credentials.get("apple_id") or credentials.get("username")
        pwd = credentials.get("app_password") or credentials.get("password")
        server_url = (credentials.get("server_url") or "https://contacts.icloud.com").rstrip("/")
        if not user or not pwd:
            raise ValueError("iCloud requires apple_id and app_password credentials")
        return (user, pwd), server_url

    async def _discover_addressbook_url(
        self, client: httpx.AsyncClient, server_url: str, credentials: Dict[str, Any]
    ) -> str:
        explicit = credentials.get("addressbook_url")
        if explicit:
            return str(explicit).rstrip("/")

        ns = {"d": "DAV:", "card": "urn:ietf:params:xml:ns:carddav"}
        propfind_principal = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<d:propfind xmlns:d="DAV:">'
            "<d:prop><d:current-user-principal/></d:prop>"
            "</d:propfind>"
        )
        resp = await client.request(
            "PROPFIND",
            f"{server_url}/",
            headers={"Depth": "0", "Content-Type": "application/xml; charset=utf-8"},
            content=propfind_principal,
        )
        if resp.status_code not in (200, 207):
            raise RuntimeError(f"iCloud CardDAV discovery failed (HTTP {resp.status_code})")

        root = ET.fromstring(resp.text)
        principal_el = root.find(".//d:current-user-principal/d:href", ns)
        if principal_el is None or not principal_el.text:
            return f"{server_url}/"
        principal_url = urllib.parse.urljoin(f"{server_url}/", principal_el.text.strip())

        propfind_home = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<d:propfind xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">'
            "<d:prop><card:addressbook-home-set/></d:prop>"
            "</d:propfind>"
        )
        home_resp = await client.request(
            "PROPFIND",
            principal_url,
            headers={"Depth": "0", "Content-Type": "application/xml; charset=utf-8"},
            content=propfind_home,
        )
        if home_resp.status_code not in (200, 207):
            return principal_url.rstrip("/")

        home_root = ET.fromstring(home_resp.text)
        home_el = home_root.find(".//card:addressbook-home-set/d:href", ns)
        if home_el is None or not home_el.text:
            return principal_url.rstrip("/")
        home_url = urllib.parse.urljoin(principal_url, home_el.text.strip())

        list_books = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<d:propfind xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">'
            "<d:prop><d:resourcetype/></d:prop>"
            "</d:propfind>"
        )
        books_resp = await client.request(
            "PROPFIND",
            home_url,
            headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
            content=list_books,
        )
        if books_resp.status_code in (200, 207):
            books_root = ET.fromstring(books_resp.text)
            for response_el in books_root.findall(".//d:response", ns):
                if response_el.find(".//card:addressbook", ns) is not None:
                    href_el = response_el.find("d:href", ns)
                    if href_el is not None and href_el.text:
                        return urllib.parse.urljoin(home_url, href_el.text.strip()).rstrip("/")
        return home_url.rstrip("/")

    async def pull(
        self, credentials: Dict[str, Any], sync_token: Optional[str] = None
    ) -> PullResult:
        auth, server_url = self._auth_and_base(credentials)
        ns = {"d": "DAV:", "card": "urn:ietf:params:xml:ns:carddav"}

        async with httpx.AsyncClient(auth=auth, timeout=15.0, follow_redirects=True) as client:
            book_url = await self._discover_addressbook_url(client, server_url, credentials)
            credentials["_resolved_addressbook_url"] = book_url

            if sync_token:
                report_body = (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<d:sync-collection xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">'
                    f"<d:sync-token>{sync_token}</d:sync-token>"
                    "<d:sync-level>1</d:sync-level>"
                    "<d:prop><d:getetag/><card:address-data/></d:prop>"
                    "</d:sync-collection>"
                )
                depth = "0"
            else:
                report_body = (
                    '<?xml version="1.0" encoding="utf-8"?>'
                    '<card:addressbook-query xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">'
                    "<d:prop><d:getetag/><card:address-data/><d:sync-token/></d:prop>"
                    "</card:addressbook-query>"
                )
                depth = "1"

            resp = await client.request(
                "REPORT",
                f"{book_url}/",
                headers={"Depth": depth, "Content-Type": "application/xml; charset=utf-8"},
                content=report_body,
            )
            if resp.status_code not in (200, 207):
                raise RuntimeError(f"iCloud CardDAV REPORT failed (HTTP {resp.status_code})")

            root = ET.fromstring(resp.text)
            token_el = root.find(".//d:sync-token", ns)
            next_token = token_el.text.strip() if (token_el is not None and token_el.text) else sync_token

            records: List[RemoteContactRecord] = []
            deleted_ids: List[str] = []

            for response_el in root.findall(".//d:response", ns):
                href_el = response_el.find("d:href", ns)
                if href_el is None or not href_el.text:
                    continue
                href = urllib.parse.urljoin(f"{book_url}/", href_el.text.strip())
                status_el = response_el.find("d:status", ns)
                if status_el is not None and status_el.text and "404" in status_el.text:
                    deleted_ids.append(href)
                    continue

                etag_el = response_el.find(".//d:getetag", ns)
                etag = etag_el.text.strip() if (etag_el is not None and etag_el.text) else None
                data_el = response_el.find(".//card:address-data", ns)
                vcard_text = data_el.text if (data_el is not None and data_el.text) else None
                if not vcard_text:
                    continue

                rec = parse_vcard_to_record(vcard_text, remote_id=href, provider="icloud", etag=etag)
                if rec is not None:
                    photo_bytes, photo_uri = extract_vcard_photo(vcard_text)
                    if photo_bytes is None and photo_uri:
                        try:
                            resolved_photo_url = urllib.parse.urljoin(href, photo_uri)
                            photo_resp = await client.get(resolved_photo_url)
                            if photo_resp.status_code == 200 and photo_resp.content:
                                photo_bytes = photo_resp.content
                        except Exception:
                            photo_bytes = None
                    if photo_bytes:
                        try:
                            orig_bytes, w, h = normalize_original_avatar_bytes(photo_bytes)
                            rec.avatar_bytes = orig_bytes
                            rec.avatar_hash = compute_avatar_hash(orig_bytes)
                            rec.avatar_width = w
                            rec.avatar_height = h
                        except Exception:
                            pass
                    records.append(rec)

            return PullResult(
                records=records,
                deleted_remote_ids=deleted_ids,
                next_sync_token=next_token,
            )

    async def push(
        self,
        credentials: Dict[str, Any],
        contact: CanonicalContact,
        link: Optional[ProviderLink] = None,
    ) -> PushResult:
        auth, server_url = self._auth_and_base(credentials)
        async with httpx.AsyncClient(auth=auth, timeout=15.0, follow_redirects=True) as client:
            book_url = credentials.get("_resolved_addressbook_url") or await self._discover_addressbook_url(
                client, server_url, credentials
            )
            credentials["_resolved_addressbook_url"] = book_url

            if link and link.remote_id:
                target_url = (
                    link.remote_id
                    if link.remote_id.startswith("http")
                    else f"{book_url}/{normalize_icloud_uid(link.remote_id)}.vcf"
                )
                uid_seed = os.path.splitext(os.path.basename(urllib.parse.urlparse(target_url).path))[0]
                card_uid = normalize_icloud_uid(uid_seed)
            else:
                card_uid = normalize_icloud_uid(str(contact.id))
                target_url = f"{book_url}/{card_uid}.vcf"

            vcard_payload = contact_to_vcard(contact, uid=card_uid)
            headers: Dict[str, str] = {"Content-Type": "text/vcard; charset=utf-8"}
            if link and link.etag:
                headers["If-Match"] = link.etag
            elif not link:
                headers["If-None-Match"] = "*"

            resp = await client.put(target_url, content=vcard_payload.encode("utf-8"), headers=headers)
            if resp.status_code == 404 and link is not None:
                # Stale remote_id URL on iCloud: recreate at canonical UID URL without If-Match
                card_uid = normalize_icloud_uid(str(contact.id))
                target_url = f"{book_url}/{card_uid}.vcf"
                vcard_payload = contact_to_vcard(contact, uid=card_uid)
                create_headers = {
                    "Content-Type": "text/vcard; charset=utf-8",
                    "If-None-Match": "*",
                }
                resp = await client.put(
                    target_url, content=vcard_payload.encode("utf-8"), headers=create_headers
                )
            if resp.status_code == 412 and link is not None:
                # Refresh current ETag once and retry PUT so stale CardDAV ETags don't loop
                get_resp = await client.get(target_url)
                if get_resp.status_code == 200:
                    fresh_etag = get_resp.headers.get("etag")
                    if fresh_etag:
                        retry_headers = {
                            "Content-Type": "text/vcard; charset=utf-8",
                            "If-Match": fresh_etag,
                        }
                        resp = await client.put(
                            target_url, content=vcard_payload.encode("utf-8"), headers=retry_headers
                        )
            if resp.status_code == 412:
                return PushResult(
                    remote_id=target_url,
                    etag=link.etag if link else None,
                    raw_vcard=vcard_payload,
                    conflict=True,
                )
            if resp.status_code == 403:
                detail = (resp.text or "").strip()[:200]
                log_event(
                    "WARN",
                    "icloud",
                    "push",
                    f"iCloud CardDAV PUT returned HTTP 403 for {target_url}: {detail or 'Forbidden'}",
                    details={"url": target_url, "status": 403, "body": detail},
                    category="sync",
                )
                return PushResult(
                    remote_id=target_url,
                    etag=link.etag if link else None,
                    raw_vcard=vcard_payload,
                    skipped=True,
                    skip_reason="icloud_http_403",
                )
            if resp.status_code not in (200, 201, 204):
                raise RuntimeError(f"iCloud CardDAV PUT failed (HTTP {resp.status_code})")

            new_etag = resp.headers.get("etag") or (link.etag if link else None)
            return PushResult(
                remote_id=target_url,
                etag=new_etag,
                raw_vcard=vcard_payload,
                conflict=False,
                synced_avatar_hash=contact.avatar_hash,
            )

    async def delete(self, credentials: Dict[str, Any], link: ProviderLink) -> bool:
        auth, server_url = self._auth_and_base(credentials)
        headers: Dict[str, str] = {}
        if link.etag:
            headers["If-Match"] = link.etag
        async with httpx.AsyncClient(auth=auth, timeout=15.0, follow_redirects=True) as client:
            raw_id = str(link.remote_id or "").strip()
            if raw_id.startswith("http://") or raw_id.startswith("https://"):
                target_url = raw_id
            else:
                book_url = credentials.get("_resolved_addressbook_url") or await self._discover_addressbook_url(
                    client, server_url, credentials
                )
                credentials["_resolved_addressbook_url"] = book_url
                target_url = f"{book_url}/{normalize_icloud_uid(raw_id)}.vcf"
            resp = await client.delete(target_url, headers=headers)
            return resp.status_code in (200, 202, 204, 404)


def _is_token_expired(credentials: Dict[str, Any], leeway_seconds: int = 120) -> bool:
    """Return True if an OAuth access_token is missing, expired, or nearing expiry."""
    if not credentials.get("access_token"):
        return True
    expires_at = credentials.get("expires_at")
    if expires_at is not None:
        try:
            return time.time() >= float(expires_at) - leeway_seconds
        except (TypeError, ValueError):
            pass
    expiry = credentials.get("expiry")
    if isinstance(expiry, str) and expiry.strip():
        raw = expiry.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.datetime.fromisoformat(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return time.time() >= dt.timestamp() - leeway_seconds
        except ValueError:
            pass
    if credentials.get("refresh_token"):
        return True
    return False


def _token_snapshot(credentials: Dict[str, Any]) -> Tuple[Any, ...]:
    return (
        credentials.get("access_token"),
        credentials.get("refresh_token"),
        credentials.get("expiry"),
        credentials.get("expires_at"),
    )


def _sync_rotated_token_fields(target: Dict[str, Any], source: Dict[str, Any]) -> bool:
    """Copy updated OAuth token fields from source into target; return True if anything changed."""
    before = _token_snapshot(target)
    for key in (
        "access_token",
        "refresh_token",
        "expiry",
        "expires_at",
        "token_uri",
        "client_id",
        "client_secret",
        "tenant_id",
        "_resolved_addressbook_url",
    ):
        if key in source and source[key] is not None:
            target[key] = source[key]
    return _token_snapshot(target) != before


def _normalize_sync_mode(raw_mode: Optional[str]) -> str:
    """Normalize sync_direction / sync_mode into 'two_way', 'pull', or 'push'."""
    low = str(raw_mode or "two_way").strip().lower()
    if low in ("pull", "pull_only"):
        return "pull"
    if low in ("push", "push_only"):
        return "push"
    return "two_way"


class GoogleSyncAdapter(BaseSyncAdapter):
    provider: ProviderType = "google"

    def __init__(self) -> None:
        self._photo_rate_limited: bool = False
        self._last_photo_upload_ts: float = 0.0
        self._etag_cache: Dict[str, str] = {}
        self._metadata_cache: Dict[str, Dict[str, Any]] = {}

    def reset_photo_upload_cycle(self) -> None:
        """Reset per-sync-cycle photo upload throttle and HTTP 429 guard."""
        self._photo_rate_limited = False
        self._last_photo_upload_ts = 0.0

    async def _resolve_token(
        self,
        client: httpx.AsyncClient,
        credentials: Dict[str, Any],
        force_refresh: bool = False,
    ) -> str:
        token = credentials.get("access_token")
        needs_refresh = force_refresh or _is_token_expired(credentials)
        if token and not needs_refresh:
            return str(token)

        refresh_token = credentials.get("refresh_token")
        if refresh_token:
            token_uri = str(credentials.get("token_uri") or "https://oauth2.googleapis.com/token")
            client_id = (
                credentials.get("client_id")
                or os.environ.get("GOOGLE_OAUTH_CLIENT_ID")
                or os.environ.get("GOOGLE_CLIENT_ID")
                or None
            )
            client_secret = (
                credentials.get("client_secret")
                or os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET")
                or os.environ.get("GOOGLE_CLIENT_SECRET")
                or None
            )
            scopes = credentials.get("scopes") or ["https://www.googleapis.com/auth/contacts"]

            if GoogleOAuthCredentials is not None and GoogleAuthRequest is not None and client_id:
                g_creds = GoogleOAuthCredentials(
                    token=str(token) if token else None,
                    refresh_token=str(refresh_token),
                    token_uri=token_uri,
                    client_id=str(client_id),
                    client_secret=str(client_secret) if client_secret else None,
                    scopes=list(scopes) if isinstance(scopes, list) else None,
                )
                try:
                    await asyncio.to_thread(g_creds.refresh, GoogleAuthRequest())
                except Exception as exc:
                    raise RuntimeError(f"Google OAuth token refresh failed: {exc}") from exc
                if g_creds.token:
                    credentials["access_token"] = str(g_creds.token)
                    if g_creds.refresh_token:
                        credentials["refresh_token"] = str(g_creds.refresh_token)
                    credentials["token_uri"] = g_creds.token_uri or token_uri
                    credentials["client_id"] = str(client_id)
                    if client_secret:
                        credentials["client_secret"] = str(client_secret)
                    exp_dt = getattr(g_creds, "expiry", None)
                    if exp_dt is not None:
                        exp_utc = (
                            exp_dt.replace(tzinfo=datetime.timezone.utc)
                            if exp_dt.tzinfo is None
                            else exp_dt.astimezone(datetime.timezone.utc)
                        )
                        credentials["expiry"] = exp_utc.isoformat()
                        credentials["expires_at"] = exp_utc.timestamp()
                    token_path = credentials.get("token_path")
                    if isinstance(token_path, str) and token_path.strip():
                        try:
                            tdir = os.path.dirname(os.path.abspath(token_path))
                            os.makedirs(tdir, exist_ok=True)
                            fd, tmp_tok = tempfile.mkstemp(prefix="gtok_", suffix=".tmp", dir=tdir)
                            try:
                                os.chmod(tmp_tok, 0o600)
                                with os.fdopen(fd, "w", encoding="utf-8") as tf:
                                    tf.write(g_creds.to_json())
                                os.replace(tmp_tok, token_path)
                                os.chmod(token_path, 0o600)
                            finally:
                                if os.path.exists(tmp_tok):
                                    os.unlink(tmp_tok)
                        except OSError:
                            pass
                    return str(g_creds.token)

            if client_id:
                form: Dict[str, str] = {
                    "client_id": str(client_id),
                    "refresh_token": str(refresh_token),
                    "grant_type": "refresh_token",
                }
                if client_secret:
                    form["client_secret"] = str(client_secret)
                resp = await client.post(token_uri, data=form)
                if resp.status_code >= 300:
                    raise RuntimeError(f"Google OAuth token refresh failed (HTTP {resp.status_code})")
                tok = resp.json()
                access_token = tok.get("access_token")
                if access_token:
                    credentials["access_token"] = str(access_token)
                    if tok.get("refresh_token"):
                        credentials["refresh_token"] = str(tok["refresh_token"])
                    credentials["token_uri"] = token_uri
                    credentials["client_id"] = str(client_id)
                    if client_secret:
                        credentials["client_secret"] = str(client_secret)
                    if tok.get("expires_in") is not None:
                        try:
                            expires_at = time.time() + float(tok["expires_in"])
                            credentials["expires_at"] = expires_at
                            credentials["expiry"] = datetime.datetime.fromtimestamp(
                                expires_at, tz=datetime.timezone.utc
                            ).isoformat()
                        except (TypeError, ValueError):
                            pass
                    return str(access_token)

        if token and not force_refresh:
            return str(token)
        raise ValueError(
            "Google requires access_token or (client_id, client_secret, refresh_token)"
        )

    def _person_to_record(self, person: Dict[str, Any]) -> Optional[RemoteContactRecord]:
        resource_name = normalize_google_resource_name(person.get("resourceName"))
        if not is_valid_google_person_resource(resource_name):
            return None
        metadata = person.get("metadata", {})
        if metadata.get("deleted"):
            return RemoteContactRecord(
                provider="google",
                remote_id=resource_name,
                etag=extract_google_person_etag(person) or None,
                deleted=True,
            )

        first_name, last_name = extract_google_person_name(person)

        nicknames = person.get("nicknames") or []
        nick_name = nicknames[0].get("value") if nicknames else None

        company, title = extract_google_organization(person)

        emails: List[EmailEntry] = []
        for label, val in extract_google_emails(person):
            try:
                emails.append(EmailEntry(label=label, email=val))
            except Exception:
                pass

        phones: List[PhoneEntry] = []
        for item in person.get("phoneNumbers") or []:
            val = (item.get("value") or "").strip()
            if not val:
                continue
            label = (item.get("type") or "Mobile").capitalize()
            phones.append(PhoneEntry(label=label, number=val))

        addresses: List[AddressEntry] = []
        for item in person.get("addresses") or []:
            addresses.append(
                AddressEntry(
                    label=(item.get("type") or "Home").capitalize(),
                    street=item.get("streetAddress"),
                    city=item.get("city"),
                    state=item.get("region"),
                    zip=item.get("postalCode"),
                    country=item.get("country"),
                    formatted=item.get("formattedValue"),
                )
            )

        bios = person.get("biographies") or []
        notes = bios[0].get("value") if bios else None

        if not first_name and not last_name and not emails and not phones and not company:
            return None

        clean_meta = _sanitize_google_person_metadata(person.get("metadata"))
        rec_meta: Optional[Dict[str, Any]] = None
        remote_updated_at: Optional[float] = None
        if clean_meta is not None:
            rec_meta = {
                "person_metadata": clean_meta,
                "sources": clean_meta["sources"],
            }
            person_etag = extract_google_person_etag(person) or person.get("etag")
            if person_etag:
                rec_meta["etag"] = person_etag
            for src in clean_meta.get("sources") or []:
                ts = _parse_remote_timestamp(src.get("updateTime") if isinstance(src, dict) else None)
                if ts is not None and (remote_updated_at is None or ts > remote_updated_at):
                    remote_updated_at = ts
        return RemoteContactRecord(
            provider="google",
            remote_id=resource_name,
            etag=extract_google_person_etag(person) or person.get("etag"),
            first_name=first_name or "Unknown",
            last_name=last_name,
            nick_name=nick_name,
            company=company,
            title=title,
            emails=emails,
            phones=phones,
            addresses=addresses,
            notes=notes,
            updated_at=remote_updated_at,
            metadata=rec_meta,
        )

    def _contact_to_person_body(
        self,
        contact: CanonicalContact,
        etag: Optional[str] = None,
        for_create: bool = False,
    ) -> Dict[str, Any]:
        body, _ = build_google_person_payload(contact, etag=etag, for_create=for_create)
        return body

    async def pull(
        self, credentials: Dict[str, Any], sync_token: Optional[str] = None
    ) -> PullResult:
        async with httpx.AsyncClient(timeout=15.0) as client:
            token = await self._resolve_token(client, credentials)
            headers = {"Authorization": f"Bearer {token}"}
            records: List[RemoteContactRecord] = []
            deleted_ids: List[str] = []
            person_memberships: Dict[str, List[str]] = {}
            next_sync_token = sync_token
            page_token: Optional[str] = None
            active_sync_token = sync_token
            raw_connections: List[Dict[str, Any]] = []
            total_items: Optional[int] = None

            while True:
                params: Dict[str, Any] = {
                    "personFields": GOOGLE_PERSON_FIELDS,
                    "pageSize": 200,
                    "requestSyncToken": "true",
                }
                if active_sync_token:
                    params["syncToken"] = active_sync_token
                if page_token:
                    params["pageToken"] = page_token

                resp = await _google_request(
                    client,
                    "GET",
                    "https://people.googleapis.com/v1/people/me/connections",
                    pace=False,
                    context="Google People API pull",
                    params=params,
                    headers=headers,
                )
                if resp.status_code == 401 and credentials.get("refresh_token"):
                    token = await self._resolve_token(client, credentials, force_refresh=True)
                    headers = {"Authorization": f"Bearer {token}"}
                    resp = await _google_request(
                        client,
                        "GET",
                        "https://people.googleapis.com/v1/people/me/connections",
                        pace=False,
                        context="Google People API pull (token refresh)",
                        params=params,
                        headers=headers,
                    )
                if resp.status_code == 410 and active_sync_token:
                    active_sync_token = None
                    page_token = None
                    total_items = None
                    raw_connections.clear()
                    records.clear()
                    deleted_ids.clear()
                    person_memberships.clear()
                    continue
                if resp.status_code >= 300:
                    err_msg = format_google_api_error(resp, "Google People API pull")
                    log_event(
                        "ERROR",
                        "google",
                        "pull",
                        err_msg,
                        details={
                            "status_code": resp.status_code,
                            "response_body": (resp.text or "")[:1000],
                        },
                    )
                    raise RuntimeError(err_msg)

                data = resp.json()
                raw_total = data.get("totalItems")
                if raw_total is None:
                    raw_total = data.get("totalPeople")
                if raw_total is not None:
                    try:
                        total_items = int(raw_total)
                    except (TypeError, ValueError):
                        pass
                raw_connections.extend(data.get("connections") or [])

                if data.get("nextSyncToken"):
                    next_sync_token = data["nextSyncToken"]
                page_token = data.get("nextPageToken")
                if not page_token:
                    break

            sync_mode = _normalize_sync_mode(
                credentials.get("sync_mode") or credentials.get("sync_direction")
            )
            existing_contacts = credentials.get("_contacts") or []
            local_linked_resources: Set[str] = set()
            for c in existing_contacts:
                res = normalize_google_resource_name(_contact_google_resource(c))
                if is_valid_google_person_resource(res):
                    local_linked_resources.add(res)

            full_or_manual = bool(
                credentials.get("force")
                or credentials.get("full_sync")
                or credentials.get("manual_sync")
            )
            need_full_dedupe = (
                sync_mode == "two_way"
                and bool(active_sync_token)
                and (
                    full_or_manual
                    or (total_items is not None and total_items > len(local_linked_resources))
                )
            )

            winner_clusters: List[Tuple[Dict[str, Any], Set[str]]] = []
            full_consolidated_connections: List[Dict[str, Any]] = []
            deleted_dup_ids: List[str] = []
            res_name_map: Dict[str, str] = {}

            def _person_label(person: Dict[str, Any], fallback: str) -> str:
                names = person.get("names") or []
                if names and isinstance(names[0], dict):
                    dn = str(names[0].get("displayName") or "").strip()
                    if dn:
                        return dn
                    combined = " ".join(
                        p
                        for p in (
                            str(names[0].get("givenName") or "").strip(),
                            str(names[0].get("familyName") or "").strip(),
                        )
                        if p
                    )
                    if combined:
                        return combined
                emails = person.get("emailAddresses") or []
                if emails and isinstance(emails[0], dict) and emails[0].get("value"):
                    return str(emails[0]["value"]).strip()
                return fallback

            for person in raw_connections:
                if isinstance(person, dict):
                    r = normalize_google_resource_name(person.get("resourceName"))
                    if r:
                        res_name_map[r] = _person_label(person, r)
            total_remote_connections = len(raw_connections)
            if need_full_dedupe:
                full_connections = await fetch_all_google_connections(client, headers)
                if full_connections:
                    total_remote_connections = len(full_connections)
                    for person in full_connections:
                        if isinstance(person, dict):
                            r = normalize_google_resource_name(person.get("resourceName"))
                            if r:
                                res_name_map[r] = _person_label(person, r)
                    consolidated_full, deleted_dup_ids = await consolidate_google_duplicate_connections(
                        client,
                        headers,
                        full_connections,
                        existing_contacts=existing_contacts,
                        sync_mode=sync_mode,
                        winner_clusters_out=winner_clusters,
                    )
                    deleted_dup_ids = list(deleted_dup_ids or [])
                    full_consolidated_connections = consolidated_full
                    deleted_dup_set = {
                        normalize_google_resource_name(r) for r in (deleted_dup_ids or [])
                    }
                    for _, raw_losers in winner_clusters:
                        for lr in raw_losers or set():
                            nlr = normalize_google_resource_name(lr)
                            if nlr:
                                deleted_dup_set.add(nlr)
                    consolidated_by_res: Dict[str, Dict[str, Any]] = {}
                    for person in consolidated_full:
                        if isinstance(person, dict):
                            r = normalize_google_resource_name(person.get("resourceName"))
                            if is_valid_google_person_resource(r):
                                consolidated_by_res[r] = person
                    winner_res_set = {
                        normalize_google_resource_name(wp.get("resourceName"))
                        for wp, _ in winner_clusters
                        if isinstance(wp, dict)
                    }
                    merged_records_conns: List[Dict[str, Any]] = []
                    seen_in_merged: Set[str] = set()
                    for person in raw_connections:
                        if not isinstance(person, dict):
                            continue
                        r = normalize_google_resource_name(person.get("resourceName"))
                        meta = person.get("metadata")
                        if isinstance(meta, dict) and meta.get("deleted"):
                            if r not in consolidated_by_res:
                                merged_records_conns.append(person)
                            continue
                        if not is_valid_google_person_resource(r) or r in deleted_dup_set:
                            continue
                        chosen = consolidated_by_res.get(r, person)
                        merged_records_conns.append(chosen)
                        seen_in_merged.add(r)
                    for r, person in consolidated_by_res.items():
                        if r in seen_in_merged:
                            continue
                        if r in winner_res_set or r not in local_linked_resources:
                            merged_records_conns.append(person)
                            seen_in_merged.add(r)
                    raw_connections = merged_records_conns
                elif raw_connections:
                    raw_connections, del_ids = await consolidate_google_duplicate_connections(
                        client,
                        headers,
                        raw_connections,
                        existing_contacts=existing_contacts,
                        sync_mode=sync_mode,
                        winner_clusters_out=winner_clusters,
                    )
                    deleted_dup_ids = list(del_ids or [])
            elif raw_connections:
                raw_connections, del_ids = await consolidate_google_duplicate_connections(
                    client,
                    headers,
                    raw_connections,
                    existing_contacts=existing_contacts,
                    sync_mode=sync_mode,
                    winner_clusters_out=winner_clusters,
                )
                deleted_dup_ids = list(del_ids or [])

            if full_consolidated_connections:
                for person in full_consolidated_connections:
                    if not isinstance(person, dict):
                        continue
                    r = normalize_google_resource_name(person.get("resourceName"))
                    if not is_valid_google_person_resource(r):
                        continue
                    group_refs = extract_person_group_resource_names(person)
                    if group_refs:
                        person_memberships[r] = group_refs

            existing_by_res: Dict[str, CanonicalContact] = {}
            for c in existing_contacts:
                lnk = (c.links or {}).get("google")
                if lnk and lnk.remote_id:
                    existing_by_res[normalize_google_resource_name(lnk.remote_id)] = c

            photo_tasks: List[Tuple[RemoteContactRecord, str, bool]] = []
            for person in raw_connections:
                raw_res = normalize_google_resource_name(person.get("resourceName"))
                raw_etag = str(extract_google_person_etag(person) or person.get("etag") or "").strip()
                prev_cached_etag = self._etag_cache.get(raw_res, "") if raw_res else ""
                clean_meta = _sanitize_google_person_metadata(person.get("metadata"))
                if raw_res and raw_etag:
                    self._etag_cache[raw_res] = raw_etag
                if raw_res and clean_meta is not None:
                    self._metadata_cache[raw_res] = clean_meta
                rec = self._person_to_record(person)
                if rec is None:
                    continue
                if rec.deleted:
                    deleted_ids.append(rec.remote_id)
                else:
                    group_refs = extract_person_group_resource_names(person)
                    if group_refs:
                        person_memberships[rec.remote_id] = group_refs
                    photo_url = GooglePeopleClient.extract_photo_url(person)
                    if photo_url:
                        ex_c = existing_by_res.get(rec.remote_id)
                        ex_etag = str(((ex_c.links or {}).get("google").etag or "") if ex_c and (ex_c.links or {}).get("google") else prev_cached_etag).strip()
                        etag_changed = bool(raw_etag and ex_etag and raw_etag != ex_etag)
                        photo_tasks.append((rec, photo_url, etag_changed))
                    records.append(rec)

            if photo_tasks:
                sem = asyncio.Semaphore(8)

                async def _dl_google_photo(rec_obj: RemoteContactRecord, p_url: str, force_dl: bool) -> None:
                    async with sem:
                        try:
                            raw_photo = await fetch_google_photo_bytes(
                                p_url,
                                client=client,
                                auth_headers=headers,
                                cache_key=rec_obj.remote_id,
                                force_refresh=force_dl,
                            )
                            if raw_photo:
                                orig_bytes, w, h = normalize_original_avatar_bytes(raw_photo)
                                rec_obj.avatar_bytes = orig_bytes
                                rec_obj.avatar_hash = compute_avatar_hash(orig_bytes)
                                rec_obj.avatar_width = w
                                rec_obj.avatar_height = h
                                cache_photo_bytes(
                                    rec_obj.avatar_hash,
                                    orig_bytes,
                                    direct_name=rec_obj.avatar_hash,
                                )
                        except Exception:
                            pass

                await asyncio.gather(*(_dl_google_photo(r, u, f) for r, u, f in photo_tasks))

            pulled_groups: List[Dict[str, Any]] = []
            try:
                gclient = GooglePeopleClient(access_token=token)
                pulled_groups = await gclient.pull_user_contact_groups(
                    person_memberships=person_memberships
                )
            except Exception as exc:
                log_event(
                    "WARN",
                    "google",
                    "group",
                    f"Pulling Google contactGroups failed: {exc}",
                    category="sync",
                )

            did_full_fetch = (not bool(active_sync_token)) or bool(need_full_dedupe)
            dup_clusters_count = len(winner_clusters)
            deleted_dup_count = len(deleted_dup_ids)
            deleted_dup_names = [res_name_map.get(r, r) for r in deleted_dup_ids[:10]]
            pull_summary_msg = (
                f"Google pull: full_fetch={did_full_fetch}, "
                f"total_remote_connections={total_remote_connections}, "
                f"duplicate_clusters_found={dup_clusters_count}, "
                f"deleted_remote_duplicates={deleted_dup_count}"
            )
            if deleted_dup_count > 0:
                pull_summary_msg += f", deleted_names={deleted_dup_names}"
            log_event(
                "INFO",
                "google",
                "pull",
                pull_summary_msg,
                details={
                    "full_fetch": did_full_fetch,
                    "total_remote_connections": total_remote_connections,
                    "duplicate_clusters_found": dup_clusters_count,
                    "deleted_remote_duplicates": deleted_dup_count,
                    "deleted_duplicate_names": deleted_dup_names,
                },
                category="sync",
            )

            return PullResult(
                records=records,
                deleted_remote_ids=deleted_ids,
                next_sync_token=next_sync_token,
                groups=pulled_groups,
                consolidated_google_winners=winner_clusters,
            )

    async def _maybe_upload_photo(
        self,
        client: httpx.AsyncClient,
        headers: Dict[str, str],
        resource_name: str,
        contact: CanonicalContact,
        link: Optional[ProviderLink],
        current_etag: Optional[str],
    ) -> Tuple[Optional[str], Optional[str]]:
        """Upload contact photo only when cached photo SHA-256 differs from last_pushed_photo_hash."""
        synced_avatar_hash = get_google_link_photo_hash(link)
        new_etag = current_etag
        if not resource_name:
            return synced_avatar_hash, new_etag

        jpeg_bytes = read_contact_original_avatar(contact.id)
        if not jpeg_bytes:
            return synced_avatar_hash, new_etag

        photo_sha256 = hashlib.sha256(jpeg_bytes).hexdigest()
        local_avatar_hash = str(contact.avatar_hash or "").strip() or photo_sha256
        if (contact.avatar_source or "").strip().lower() == "google":
            if link is not None:
                set_google_link_photo_hash(link, local_avatar_hash)
            return local_avatar_hash, new_etag
        if synced_avatar_hash and synced_avatar_hash in {photo_sha256, local_avatar_hash}:
            if link is not None and link.last_synced_avatar_hash != local_avatar_hash:
                set_google_link_photo_hash(link, local_avatar_hash)
            return local_avatar_hash, new_etag
        if self._photo_rate_limited:
            return synced_avatar_hash, new_etag

        try:
            photo_resp = await _google_request(
                client,
                "PATCH",
                f"https://people.googleapis.com/v1/{resource_name}:updateContactPhoto",
                pace=True,
                context="Google People updateContactPhoto",
                json={
                    "photoBytes": base64.b64encode(jpeg_bytes).decode("ascii"),
                    "personFields": "metadata,photos",
                },
                headers=headers,
            )
            self._last_photo_upload_ts = time.monotonic()
            if photo_resp.status_code == 200:
                synced_avatar_hash = local_avatar_hash
                if link is not None:
                    set_google_link_photo_hash(link, synced_avatar_hash)
                photo_data = photo_resp.json()
                person_obj = photo_data.get("person") or {}
                photo_etag = extract_google_person_etag(person_obj) or extract_google_person_etag(photo_data)
                photo_meta = _sanitize_google_person_metadata(
                    person_obj.get("metadata") if isinstance(person_obj, dict) else None
                )
                if photo_meta is not None:
                    self._metadata_cache[resource_name] = photo_meta
                if photo_etag or photo_meta is not None:
                    if photo_etag:
                        new_etag = photo_etag
                        self._etag_cache[resource_name] = new_etag
                    cache_google_link_etag(contact, resource_name, new_etag, person_metadata=photo_meta)
                    if link is not None:
                        if new_etag:
                            link.etag = new_etag
                        if link.metadata is None:
                            link.metadata = {}
                        if new_etag:
                            link.metadata["etag"] = new_etag
                        if photo_meta is not None:
                            link.metadata["person_metadata"] = photo_meta
                            link.metadata["sources"] = photo_meta["sources"]
            elif photo_resp.status_code == 429:
                self._photo_rate_limited = True
                log_event(
                    "WARN",
                    "google",
                    "push",
                    "Google People API updateContactPhoto remained HTTP 429 after backoff retries; pausing further photo uploads for this sync cycle.",
                    details={
                        "contact_id": str(contact.id),
                        "resource_name": resource_name,
                        "status_code": 429,
                    },
                )
            elif photo_resp.status_code >= 400:
                photo_err = format_google_api_error(
                    photo_resp, "Google People API updateContactPhoto"
                )
                log_event(
                    "WARN",
                    "google",
                    "push",
                    photo_err,
                    details={
                        "contact_id": str(contact.id),
                        "resource_name": resource_name,
                        "status_code": photo_resp.status_code,
                        "response_body": (photo_resp.text or "")[:500],
                    },
                )
        except Exception:
            pass

        return synced_avatar_hash, new_etag

    async def _resolve_existing_google_links(
        self,
        client: httpx.AsyncClient,
        headers: Dict[str, str],
        items: List[Tuple[CanonicalContact, Optional[ProviderLink]]],
    ) -> Tuple[List[Tuple[CanonicalContact, Optional[ProviderLink]]], Dict[str, Dict[str, Any]]]:
        """Fetch live connections.list index and reconcile stored/unlinked contacts before update vs. create."""
        resolved_items: List[Tuple[CanonicalContact, Optional[ProviderLink]]] = list(items)
        if not resolved_items:
            return resolved_items, build_google_connection_index([])

        connections = await fetch_all_google_connections(client, headers)
        conn_index = build_google_connection_index(connections)
        by_resource = conn_index.get("by_resource") or {}
        for res_name, (_, res_etag) in by_resource.items():
            if res_etag:
                self._etag_cache[res_name] = res_etag
            res_meta = get_google_connection_metadata(conn_index, res_name)
            if res_meta is not None:
                self._metadata_cache[res_name] = res_meta

        def _sync_link_obj(
            contact: CanonicalContact,
            link: Optional[ProviderLink],
            res_name: str,
            res_etag: Optional[str],
            res_meta: Optional[Dict[str, Any]],
        ) -> Optional[ProviderLink]:
            updated_link = cache_google_link_etag(
                contact, res_name, res_etag, person_metadata=res_meta
            )
            if link is not None:
                link.remote_id = res_name
                if link.metadata is None:
                    link.metadata = {}
                if res_etag:
                    link.etag = res_etag
                    link.metadata["etag"] = res_etag
                if res_meta is not None:
                    link.metadata["person_metadata"] = res_meta
                    link.metadata["sources"] = res_meta["sources"]
                    src_etag = extract_google_contact_source_etag(res_meta)
                    if src_etag:
                        link.metadata["contact_source_etag"] = src_etag
                return link
            return updated_link

        claimed_live_resources: Set[str] = {
            normalize_google_resource_name(
                (lk.remote_id if lk else None) or c.source_accounts.get("google")
            )
            for c, lk in resolved_items
            if normalize_google_resource_name(
                (lk.remote_id if lk else None) or c.source_accounts.get("google")
            )
            in by_resource
        }

        for idx, (contact, link) in enumerate(resolved_items):
            raw_rid = (link.remote_id if link else None) or contact.source_accounts.get("google")
            norm_rid = normalize_google_resource_name(raw_rid)
            if is_valid_google_person_resource(norm_rid):
                if norm_rid in by_resource:
                    live_res, live_etag = by_resource[norm_rid]
                    live_meta = get_google_connection_metadata(conn_index, live_res)
                    effective_etag = live_etag or get_google_link_etag(link) or None
                    claimed_live_resources.add(live_res)
                    resolved_items[idx] = (
                        contact,
                        _sync_link_obj(contact, link, live_res, effective_etag, live_meta),
                    )
                    continue

                # Stored remote_id is missing from live Google connections (e.g., deleted during consolidation).
                matched = match_google_connection(
                    contact, conn_index, claimed_resources=claimed_live_resources
                )
                if matched:
                    matched_res, matched_etag, match_reason = matched
                    claimed_live_resources.add(matched_res)
                    matched_meta = get_google_connection_metadata(conn_index, matched_res)
                    if matched_etag:
                        self._etag_cache[matched_res] = matched_etag
                    if matched_meta is not None:
                        self._metadata_cache[matched_res] = matched_meta
                    resolved_items[idx] = (
                        contact,
                        _sync_link_obj(contact, link, matched_res, matched_etag, matched_meta),
                    )
                    log_event(
                        "INFO",
                        "google",
                        "push",
                        (
                            f"Stored Google remote_id {norm_rid} is missing from live connections; "
                            f"re-linked to surviving {matched_res} by {match_reason} and updating instead of creating duplicate."
                        ),
                        details={
                            "contact_id": str(contact.id),
                            "stale_resource_name": norm_rid,
                            "resource_name": matched_res,
                            "match_reason": match_reason,
                        },
                    )
                else:
                    if isinstance(contact.links, dict):
                        contact.links.pop("google", None)
                    if isinstance(contact.source_accounts, dict):
                        contact.source_accounts.pop("google", None)
                    resolved_items[idx] = (contact, None)
                    log_event(
                        "INFO",
                        "google",
                        "push",
                        (
                            f"Stored Google remote_id {norm_rid} is missing from live connections and no live match exists; "
                            f"clearing stale link so contact can be created cleanly."
                        ),
                        details={
                            "contact_id": str(contact.id),
                            "stale_resource_name": norm_rid,
                        },
                    )
                continue

            matched = match_google_connection(
                contact, conn_index, claimed_resources=claimed_live_resources
            )
            if not matched:
                continue
            matched_res, matched_etag, match_reason = matched
            claimed_live_resources.add(matched_res)
            matched_meta = get_google_connection_metadata(conn_index, matched_res)
            if matched_etag:
                self._etag_cache[matched_res] = matched_etag
            if matched_meta is not None:
                self._metadata_cache[matched_res] = matched_meta
            resolved_items[idx] = (
                contact,
                _sync_link_obj(contact, link, matched_res, matched_etag, matched_meta),
            )
            log_event(
                "INFO",
                "google",
                "push",
                (
                    f"Matched existing Google contact {matched_res} by {match_reason}; "
                    f"linking source_link and updating via batchUpdateContacts instead of creating duplicate."
                ),
                details={
                    "contact_id": str(contact.id),
                    "resource_name": matched_res,
                    "match_reason": match_reason,
                },
            )

        # Index already-linked contacts in this batch so unlinked siblings link instead of creating duplicates.
        for contact, link in resolved_items:
            raw_rid = (link.remote_id if link else None) or contact.source_accounts.get("google")
            linked_res = normalize_google_resource_name(raw_rid)
            if is_valid_google_person_resource(linked_res):
                claimed_live_resources.add(linked_res)
                linked_etag = get_google_link_etag(link) or self._etag_cache.get(linked_res)
                index_canonical_into_google_index(conn_index, contact, linked_res, linked_etag)

        for idx, (contact, link) in enumerate(resolved_items):
            raw_rid = (link.remote_id if link else None) or contact.source_accounts.get("google")
            linked_res = normalize_google_resource_name(raw_rid)
            if is_valid_google_person_resource(linked_res):
                continue
            matched = match_google_connection(
                contact, conn_index, claimed_resources=claimed_live_resources
            )
            if not matched:
                continue
            matched_res, matched_etag, match_reason = matched
            claimed_live_resources.add(matched_res)
            matched_meta = get_google_connection_metadata(conn_index, matched_res) or self._metadata_cache.get(matched_res)
            resolved_items[idx] = (
                contact,
                _sync_link_obj(contact, link, matched_res, matched_etag, matched_meta),
            )
            index_canonical_into_google_index(conn_index, contact, matched_res, matched_etag)
            log_event(
                "INFO",
                "google",
                "push",
                (
                    f"Matched queued Google contact {matched_res} by {match_reason}; "
                    f"linking source_link instead of creating duplicate."
                ),
                details={
                    "contact_id": str(contact.id),
                    "resource_name": matched_res,
                    "match_reason": match_reason,
                },
            )
        return resolved_items, conn_index

    def _build_push_result_metadata(
        self,
        new_etag: Optional[str],
        person_meta: Optional[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        clean_meta = _sanitize_google_person_metadata(person_meta)
        if clean_meta is None and not new_etag:
            return None
        result_meta: Dict[str, Any] = {}
        if new_etag:
            result_meta["etag"] = new_etag
        if clean_meta is not None:
            result_meta["person_metadata"] = clean_meta
            result_meta["sources"] = clean_meta["sources"]
            src_etag = extract_google_contact_source_etag(clean_meta)
            if src_etag:
                result_meta["contact_source_etag"] = src_etag
        return result_meta

    async def _batch_create_contacts(
        self,
        credentials: Dict[str, Any],
        active_client: httpx.AsyncClient,
        headers: Dict[str, str],
        create_items: List[Tuple[CanonicalContact, Optional[ProviderLink]]],
        conn_index: Dict[str, Dict[str, Any]],
        results: Dict[str, PushResult],
        created_cids: Optional[Set[str]] = None,
    ) -> Dict[str, str]:
        """Create unlinked contacts in chunks of 200 via `people:batchCreateContacts` with 429 dedupe guard."""
        if not create_items:
            return headers

        to_update_instead: List[Tuple[CanonicalContact, Optional[ProviderLink]]] = []

        async def _record_linked_match(
            contact: CanonicalContact,
            link: Optional[ProviderLink],
            matched_res: str,
            matched_etag: Optional[str],
            matched_meta: Optional[Dict[str, Any]],
        ) -> None:
            if matched_etag:
                self._etag_cache[matched_res] = matched_etag
            if matched_meta is not None:
                self._metadata_cache[matched_res] = matched_meta
            cache_google_link_etag(
                contact, matched_res, matched_etag, person_metadata=matched_meta
            )
            synced_avatar_hash, final_etag = await self._maybe_upload_photo(
                active_client,
                headers,
                matched_res,
                contact,
                link,
                matched_etag,
            )
            final_meta = self._metadata_cache.get(matched_res) or matched_meta
            if final_etag:
                self._etag_cache[matched_res] = final_etag
            cache_google_link_etag(
                contact, matched_res, final_etag, person_metadata=final_meta
            )
            results[str(contact.id)] = PushResult(
                remote_id=matched_res,
                etag=final_etag,
                conflict=False,
                synced_avatar_hash=synced_avatar_hash,
                metadata=self._build_push_result_metadata(final_etag, final_meta),
            )

        async def _reconcile_429_via_connections_list(
            chunk_pairs: List[Tuple[CanonicalContact, Optional[ProviderLink]]],
            wait_secs: float,
        ) -> List[Tuple[CanonicalContact, Optional[ProviderLink]]]:
            log_event(
                "WARN",
                "google",
                "rate_limit",
                (
                    f"Google People batchCreateContacts hit HTTP 429 for {len(chunk_pairs)} contact(s); "
                    f"backing off {wait_secs:.1f}s and checking connections.list before any retry."
                ),
                details={"chunk_size": len(chunk_pairs), "sleep_seconds": round(wait_secs, 2)},
            )
            await asyncio.sleep(wait_secs)
            live_connections = await fetch_all_google_connections(active_client, headers)
            fresh_index = build_google_connection_index(live_connections)
            for key_name in ("by_resource", "by_metadata", "by_endpoints", "by_email", "by_phone", "by_name"):
                conn_index.setdefault(key_name, {}).update(fresh_index.get(key_name) or {})
            for nk, cands in (fresh_index.get("by_name_candidates") or {}).items():
                dst = conn_index.setdefault("by_name_candidates", {}).setdefault(nk, [])
                existing_res = {r for r, _ in dst}
                for entry in cands:
                    if entry[0] not in existing_res:
                        dst.append(entry)
                        existing_res.add(entry[0])
            for r_name, (_, r_etag) in (fresh_index.get("by_resource") or {}).items():
                if r_etag:
                    self._etag_cache[r_name] = r_etag
                r_meta = get_google_connection_metadata(fresh_index, r_name)
                if r_meta is not None:
                    self._metadata_cache[r_name] = r_meta

            still_missing: List[Tuple[CanonicalContact, Optional[ProviderLink]]] = []
            for c, lnk in chunk_pairs:
                matched = match_google_connection(c, conn_index)
                if matched:
                    m_res, m_etag, _ = matched
                    m_meta = get_google_connection_metadata(conn_index, m_res)
                    await _record_linked_match(c, lnk, m_res, m_etag, m_meta)
                else:
                    still_missing.append((c, lnk))
            return still_missing

        async def _send_create_chunk(
            chunk_entries: List[Tuple[CanonicalContact, Optional[ProviderLink], Dict[str, Any]]],
            allow_429_retry: bool = True,
        ) -> None:
            nonlocal headers
            if not chunk_entries:
                return
            payload = {
                "contacts": [{"contactPerson": body} for _, _, body in chunk_entries],
                "readMask": "metadata,names,emailAddresses,phoneNumbers",
            }
            resp = await _google_request(
                active_client,
                "POST",
                "https://people.googleapis.com/v1/people:batchCreateContacts",
                pace=True,
                retry_on_429=False,
                context="Google People batchCreateContacts",
                json=payload,
                headers=headers,
            )
            if resp.status_code == 401 and credentials.get("refresh_token"):
                token = await self._resolve_token(active_client, credentials, force_refresh=True)
                headers = {"Authorization": f"Bearer {token}"}
                resp = await _google_request(
                    active_client,
                    "POST",
                    "https://people.googleapis.com/v1/people:batchCreateContacts",
                    pace=True,
                    retry_on_429=False,
                    context="Google People batchCreateContacts (token refresh)",
                    json=payload,
                    headers=headers,
                )

            if resp.status_code == 429:
                wait_secs = _parse_retry_after(resp) or GOOGLE_429_BACKOFF_SCHEDULE[0]
                remaining = await _reconcile_429_via_connections_list(
                    [(c, lnk) for c, lnk, _ in chunk_entries], wait_secs
                )
                if remaining and allow_429_retry:
                    retry_entries: List[Tuple[CanonicalContact, Optional[ProviderLink], Dict[str, Any]]] = []
                    for c, lnk in remaining:
                        b, _ = build_google_person_payload(c, etag=None, for_create=True)
                        if b:
                            retry_entries.append((c, lnk, b))
                    if retry_entries:
                        await _send_create_chunk(retry_entries, allow_429_retry=False)
                elif remaining:
                    for c, _ in remaining:
                        results[str(c.id)] = PushResult(
                            remote_id="",
                            etag=None,
                            conflict=True,
                        )
                return

            if resp.status_code >= 300:
                err_msg = format_google_api_error(resp, "Google People batchCreateContacts")
                log_event(
                    "ERROR",
                    "google",
                    "push",
                    err_msg,
                    details={
                        "status_code": resp.status_code,
                        "chunk_size": len(chunk_entries),
                        "response_body": (resp.text or "")[:1000],
                    },
                )
                raise RuntimeError(err_msg)

            data = resp.json() or {}
            created_people = data.get("createdPeople") or []
            item_429_pairs: List[Tuple[CanonicalContact, Optional[ProviderLink]]] = []

            for idx, (contact, link, _) in enumerate(chunk_entries):
                item_res = created_people[idx] if idx < len(created_people) else None
                if not isinstance(item_res, dict):
                    results[str(contact.id)] = PushResult(remote_id="", etag=None, conflict=True)
                    continue
                http_code = int(item_res.get("httpStatusCode") or 200)
                status_obj = item_res.get("status")
                status_code = int(status_obj.get("code") or 0) if isinstance(status_obj, dict) else 0
                status_msg = str(status_obj.get("message") or "") if isinstance(status_obj, dict) else ""
                person_data = item_res.get("person")
                if 200 <= http_code < 300 and status_code == 0 and isinstance(person_data, dict):
                    returned_res = normalize_google_resource_name(person_data.get("resourceName")) or ""
                    new_etag = extract_google_person_etag(person_data) or None
                    returned_meta = _sanitize_google_person_metadata(person_data.get("metadata"))
                    if returned_res:
                        if new_etag:
                            self._etag_cache[returned_res] = new_etag
                        if returned_meta is not None:
                            self._metadata_cache[returned_res] = returned_meta
                        cache_google_link_etag(
                            contact, returned_res, new_etag, person_metadata=returned_meta
                        )
                        if link is not None:
                            link.remote_id = returned_res
                            if link.metadata is None:
                                link.metadata = {}
                            if new_etag:
                                link.etag = new_etag
                                link.metadata["etag"] = new_etag
                            if returned_meta is not None:
                                link.metadata["person_metadata"] = returned_meta
                                link.metadata["sources"] = returned_meta["sources"]
                                src_etag = extract_google_contact_source_etag(returned_meta)
                                if src_etag:
                                    link.metadata["contact_source_etag"] = src_etag
                        index_google_person_into_connection_index(conn_index, person_data)
                    synced_avatar_hash, new_etag = await self._maybe_upload_photo(
                        active_client,
                        headers,
                        returned_res,
                        contact,
                        link,
                        new_etag,
                    )
                    final_meta = self._metadata_cache.get(returned_res) or returned_meta
                    if returned_res and (new_etag or final_meta is not None):
                        if new_etag:
                            self._etag_cache[returned_res] = new_etag
                        cache_google_link_etag(
                            contact, returned_res, new_etag, person_metadata=final_meta
                        )
                    if created_cids is not None:
                        created_cids.add(str(contact.id))
                    results[str(contact.id)] = PushResult(
                        remote_id=returned_res,
                        etag=new_etag,
                        conflict=False,
                        synced_avatar_hash=synced_avatar_hash,
                        metadata=self._build_push_result_metadata(new_etag, final_meta),
                    )
                elif http_code == 429 or status_code == 8:
                    item_429_pairs.append((contact, link))
                else:
                    log_event(
                        "ERROR",
                        "google",
                        "push",
                        f"Google People batchCreateContacts item error: {status_msg or http_code}",
                        details={"contact_id": str(contact.id), "http_code": http_code},
                    )
                    results[str(contact.id)] = PushResult(remote_id="", etag=None, conflict=True)

            if item_429_pairs:
                remaining = await _reconcile_429_via_connections_list(
                    item_429_pairs, GOOGLE_429_BACKOFF_SCHEDULE[0]
                )
                if remaining and allow_429_retry:
                    retry_entries = []
                    for c, lnk in remaining:
                        b, _ = build_google_person_payload(c, etag=None, for_create=True)
                        if b:
                            retry_entries.append((c, lnk, b))
                    if retry_entries:
                        await _send_create_chunk(retry_entries, allow_429_retry=False)
                elif remaining:
                    for c, _ in remaining:
                        results[str(c.id)] = PushResult(remote_id="", etag=None, conflict=True)

        chunk_entries: List[Tuple[CanonicalContact, Optional[ProviderLink], Dict[str, Any]]] = []
        queued_email_owner: Dict[str, CanonicalContact] = {}
        queued_phone_owner: Dict[str, CanonicalContact] = {}
        queued_name_owner: Dict[str, CanonicalContact] = {}
        deferred_to_owner: List[
            Tuple[CanonicalContact, Optional[ProviderLink], Optional[CanonicalContact]]
        ] = []

        for contact, link in create_items:
            matched = match_google_connection(contact, conn_index)
            if matched:
                m_res, m_etag, _ = matched
                m_meta = get_google_connection_metadata(conn_index, m_res)
                updated_link = cache_google_link_etag(
                    contact, m_res, m_etag, person_metadata=m_meta
                )
                deferred_to_owner.append((contact, link or updated_link, None))
                continue

            c_emails = {
                _normalize_google_email(getattr(e, "email", None))
                for e in (contact.emails or [])
            }
            c_emails.discard("")
            c_phones = {
                _normalize_google_phone_last10(getattr(p, "number", None))
                for p in (contact.phones or [])
            }
            c_phones.discard("")
            c_names = set(_google_name_cluster_keys(contact.first_name, contact.last_name))

            owner_contact: Optional[CanonicalContact] = None
            for k in c_emails:
                if k in queued_email_owner:
                    owner_contact = queued_email_owner[k]
                    break
            if owner_contact is None:
                for k in c_phones:
                    if k in queued_phone_owner:
                        owner_contact = queued_phone_owner[k]
                        break
            if owner_contact is None:
                for k in c_names:
                    if k in queued_name_owner:
                        owner_contact = queued_name_owner[k]
                        break

            if owner_contact is not None:
                deferred_to_owner.append((contact, link, owner_contact))
                continue

            body, _ = build_google_person_payload(contact, etag=None, for_create=True)
            if not body:
                results[str(contact.id)] = PushResult(
                    remote_id="",
                    etag=None,
                    skipped=True,
                    skip_reason="no_writable_fields",
                )
                continue

            for k in c_emails:
                queued_email_owner.setdefault(k, contact)
            for k in c_phones:
                queued_phone_owner.setdefault(k, contact)
            for k in c_names:
                queued_name_owner.setdefault(k, contact)
            chunk_entries.append((contact, link, body))

            if len(chunk_entries) >= GOOGLE_BATCH_CREATE_CHUNK_SIZE:
                await _send_create_chunk(chunk_entries, allow_429_retry=True)
                chunk_entries = []

        if chunk_entries:
            await _send_create_chunk(chunk_entries, allow_429_retry=True)

        if deferred_to_owner:
            ready_to_update: List[Tuple[CanonicalContact, Optional[ProviderLink]]] = []
            failed_deferred: List[CanonicalContact] = []
            for c, lnk, owner_c in deferred_to_owner:
                cur_res = normalize_google_resource_name(
                    (lnk.remote_id if lnk else None) or c.source_accounts.get("google")
                )
                if is_valid_google_person_resource(cur_res):
                    ready_to_update.append((c, lnk))
                    continue
                matched = match_google_connection(c, conn_index)
                if matched:
                    m_res, m_etag, _ = matched
                    m_meta = get_google_connection_metadata(conn_index, m_res)
                    updated_lnk = cache_google_link_etag(
                        c, m_res, m_etag, person_metadata=m_meta
                    )
                    ready_to_update.append((c, lnk or updated_lnk))
                    continue
                if owner_c is not None:
                    owner_push_res = results.get(str(owner_c.id))
                    owner_link = owner_c.links.get("google") if isinstance(owner_c.links, dict) else None
                    owner_res = normalize_google_resource_name(
                        (owner_push_res.remote_id if owner_push_res else None)
                        or (owner_link.remote_id if owner_link else None)
                        or (owner_c.source_accounts.get("google") if isinstance(owner_c.source_accounts, dict) else None)
                    )
                    if is_valid_google_person_resource(owner_res):
                        owner_etag = (
                            (owner_push_res.etag if owner_push_res else None)
                            or self._etag_cache.get(owner_res)
                        )
                        owner_meta = (
                            self._metadata_cache.get(owner_res)
                            or get_google_connection_metadata(conn_index, owner_res)
                        )
                        updated_lnk = cache_google_link_etag(
                            c, owner_res, owner_etag, person_metadata=owner_meta
                        )
                        ready_to_update.append((c, lnk or updated_lnk))
                        continue
                failed_deferred.append(c)

            if ready_to_update:
                upd_res = await self.push_batch(
                    credentials,
                    ready_to_update,
                    client=active_client,
                    _skip_existing_check=True,
                    _prefetched_conn_index=conn_index,
                )
                results.update(upd_res)
            for c in failed_deferred:
                if str(c.id) not in results:
                    results[str(c.id)] = PushResult(
                        remote_id="",
                        etag=None,
                        conflict=True,
                    )

        return headers

    async def push(
        self,
        credentials: Dict[str, Any],
        contact: CanonicalContact,
        link: Optional[ProviderLink] = None,
        client: Optional[httpx.AsyncClient] = None,
        _skip_existing_check: bool = False,
    ) -> PushResult:
        async def _run(active_client: httpx.AsyncClient) -> PushResult:
            nonlocal link
            token = await self._resolve_token(active_client, credentials)
            headers = {"Authorization": f"Bearer {token}"}
            conn_index = build_google_connection_index([])

            norm_remote_id = normalize_google_resource_name(link.remote_id if link else None)
            if not _skip_existing_check or not is_valid_google_person_resource(norm_remote_id):
                resolved, conn_index = await self._resolve_existing_google_links(
                    active_client, headers, [(contact, link)]
                )
                _, link = resolved[0]
                norm_remote_id = normalize_google_resource_name(
                    (link.remote_id if link else None) or contact.source_accounts.get("google")
                )
                if not is_valid_google_person_resource(norm_remote_id):
                    batch_res: Dict[str, PushResult] = {}
                    await self._batch_create_contacts(
                        credentials,
                        active_client,
                        headers,
                        [(contact, link)],
                        conn_index,
                        batch_res,
                    )
                    if str(contact.id) in batch_res:
                        return batch_res[str(contact.id)]

            resolved_etag = str(
                get_google_link_etag(link)
                or (self._etag_cache.get(norm_remote_id) if norm_remote_id else "")
                or ""
            ).strip()
            resolved_meta = (
                self._metadata_cache.get(norm_remote_id)
                or get_google_link_metadata(link)
                if norm_remote_id
                else None
            )

            if norm_remote_id:
                if not resolved_etag:
                    latest, latest_meta = await fetch_google_person_etag_and_metadata(
                        active_client, norm_remote_id, headers
                    )
                    if latest:
                        resolved_etag = latest
                        self._etag_cache[norm_remote_id] = latest
                    if latest_meta is not None:
                        resolved_meta = latest_meta
                        self._metadata_cache[norm_remote_id] = latest_meta
                body, update_fields = build_google_person_payload(
                    contact, etag=resolved_etag, for_create=False
                )
                body = _apply_refreshed_google_etag_and_metadata(
                    body, resolved_etag or None, resolved_meta
                )
                if not update_fields:
                    return PushResult(
                        remote_id=norm_remote_id,
                        etag=resolved_etag or None,
                        skipped=True,
                        skip_reason="no_writable_fields",
                    )

                resp = await _google_request(
                    active_client,
                    "PATCH",
                    f"https://people.googleapis.com/v1/{norm_remote_id}:updateContact",
                    pace=True,
                    context="Google People updateContact",
                    params={"updatePersonFields": ",".join(update_fields)},
                    json=body,
                    headers=headers,
                )
                if resp.status_code == 401 and credentials.get("refresh_token"):
                    token = await self._resolve_token(active_client, credentials, force_refresh=True)
                    headers = {"Authorization": f"Bearer {token}"}
                    resp = await _google_request(
                        active_client,
                        "PATCH",
                        f"https://people.googleapis.com/v1/{norm_remote_id}:updateContact",
                        pace=True,
                        context="Google People updateContact (token refresh)",
                        params={"updatePersonFields": ",".join(update_fields)},
                        json=body,
                        headers=headers,
                    )

                if is_stale_etag_response(resp):
                    fresh_etag, fresh_meta = await fetch_google_person_etag_and_metadata(
                        active_client, norm_remote_id, headers
                    )
                    if fresh_etag or fresh_meta is not None:
                        if fresh_etag:
                            resolved_etag = fresh_etag
                            self._etag_cache[norm_remote_id] = fresh_etag
                        if fresh_meta is not None:
                            resolved_meta = fresh_meta
                            self._metadata_cache[norm_remote_id] = fresh_meta
                        cache_google_link_etag(
                            contact, norm_remote_id, resolved_etag or None, person_metadata=fresh_meta
                        )
                        body, update_fields = build_google_person_payload(
                            contact, etag=resolved_etag, for_create=False
                        )
                        body = _apply_refreshed_google_etag_and_metadata(
                            body, resolved_etag or None, fresh_meta
                        )
                        resp = await _google_request(
                            active_client,
                            "PATCH",
                            f"https://people.googleapis.com/v1/{norm_remote_id}:updateContact",
                            pace=True,
                            context="Google People updateContact (stale etag retry)",
                            params={"updatePersonFields": ",".join(update_fields)},
                            json=body,
                            headers=headers,
                        )

                if resp.status_code in (409, 412):
                    return PushResult(
                        remote_id=norm_remote_id,
                        etag=resolved_etag or (link.etag if link else None),
                        conflict=True,
                    )
            else:
                batch_res = {}
                await self._batch_create_contacts(
                    credentials,
                    active_client,
                    headers,
                    [(contact, link)],
                    conn_index,
                    batch_res,
                )
                return batch_res.get(str(contact.id)) or PushResult(
                    remote_id="", etag=None, conflict=True
                )

            if resp.status_code >= 300:
                err_msg = format_google_api_error(resp, "Google People API push")
                log_event(
                    "ERROR",
                    "google",
                    "push",
                    err_msg,
                    details={
                        "contact_id": str(contact.id),
                        "resource_name": norm_remote_id or None,
                        "status_code": resp.status_code,
                        "response_body": (resp.text or "")[:1000],
                    },
                )
                raise RuntimeError(err_msg)

            data = resp.json()
            resource_name = normalize_google_resource_name(
                data.get("resourceName") or norm_remote_id
            )
            new_etag = extract_google_person_etag(data) or resolved_etag or None
            returned_meta = _sanitize_google_person_metadata(data.get("metadata")) or resolved_meta
            if resource_name and (new_etag or returned_meta is not None):
                if new_etag:
                    self._etag_cache[resource_name] = new_etag
                if returned_meta is not None:
                    self._metadata_cache[resource_name] = returned_meta
                cache_google_link_etag(
                    contact, resource_name, new_etag, person_metadata=returned_meta
                )
                if link is not None:
                    if new_etag:
                        link.etag = new_etag
                    if link.metadata is None:
                        link.metadata = {}
                    if new_etag:
                        link.metadata["etag"] = new_etag
                    if returned_meta is not None:
                        link.metadata["person_metadata"] = returned_meta
                        link.metadata["sources"] = returned_meta["sources"]
                        src_etag = extract_google_contact_source_etag(returned_meta)
                        if src_etag:
                            link.metadata["contact_source_etag"] = src_etag

            synced_avatar_hash, new_etag = await self._maybe_upload_photo(
                active_client,
                headers,
                resource_name,
                contact,
                link,
                new_etag,
            )
            final_meta = self._metadata_cache.get(resource_name) or returned_meta
            if resource_name and (new_etag or final_meta is not None):
                if new_etag:
                    self._etag_cache[resource_name] = new_etag
                cache_google_link_etag(
                    contact, resource_name, new_etag, person_metadata=final_meta
                )

            return PushResult(
                remote_id=resource_name,
                etag=new_etag,
                conflict=False,
                synced_avatar_hash=synced_avatar_hash,
                metadata=self._build_push_result_metadata(new_etag, final_meta),
            )

        if client is not None:
            return await _run(client)
        async with httpx.AsyncClient(timeout=20.0) as local_client:
            return await _run(local_client)

    async def push_batch(
        self,
        credentials: Dict[str, Any],
        items: List[Tuple[CanonicalContact, Optional[ProviderLink]]],
        client: Optional[httpx.AsyncClient] = None,
        _skip_existing_check: bool = False,
        _prefetched_conn_index: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, PushResult]:
        """Batch-update and batch-create Google contacts in chunks of up to 200.

        Fetches live `connections.list` before classifying into update vs. create,
        re-links contacts whose stored `remote_id` is missing from live connections,
        filters `metadata.sources` to only `CONTACT` entries, refreshes stale ETags
        via `people:batchGet`, and creates new contacts via `people:batchCreateContacts`.
        """
        results: Dict[str, PushResult] = {}
        if not items:
            return results

        initial_res_by_cid: Dict[str, str] = {
            str(c.id): normalize_google_resource_name(lnk.remote_id if lnk else None)
            for c, lnk in items
        }
        created_cids: Set[str] = set()

        async def _run(active_client: httpx.AsyncClient) -> Dict[str, PushResult]:
            token = await self._resolve_token(active_client, credentials)
            headers = {"Authorization": f"Bearer {token}"}

            if _skip_existing_check:
                resolved_items = list(items)
                conn_index = (
                    _prefetched_conn_index
                    if _prefetched_conn_index is not None
                    else build_google_connection_index([])
                )
            else:
                resolved_items, conn_index = await self._resolve_existing_google_links(
                    active_client, headers, items
                )

            # Pre-fetch missing ETags in chunks of 50 via https://people.googleapis.com/v1/people:batchGet so existing contacts stay batched.
            missing_etag_contacts: Dict[str, CanonicalContact] = {}
            missing_etag_links: Dict[str, Optional[ProviderLink]] = {}
            for contact, link in resolved_items:
                norm_remote_id = normalize_google_resource_name(link.remote_id if link else None)
                if not norm_remote_id:
                    continue
                cached_etag = str(
                    get_google_link_etag(link)
                    or self._etag_cache.get(norm_remote_id)
                    or ""
                ).strip()
                if not cached_etag:
                    missing_etag_contacts[norm_remote_id] = contact
                    missing_etag_links[norm_remote_id] = link

            if missing_etag_contacts:
                prefetch_meta_cache: Dict[str, Dict[str, Any]] = {}
                prefetched = await fetch_google_person_etags_batch(
                    active_client,
                    list(missing_etag_contacts.keys()),
                    headers,
                    contacts_by_res=missing_etag_contacts,
                    etag_cache=self._etag_cache,
                    metadata_cache=prefetch_meta_cache,
                )
                self._metadata_cache.update(prefetch_meta_cache)
                for res_id, fresh_etag in prefetched.items():
                    lnk = missing_etag_links.get(res_id)
                    if lnk is not None:
                        lnk.etag = fresh_etag
                        if lnk.metadata is None:
                            lnk.metadata = {}
                        lnk.metadata["etag"] = fresh_etag
                        if res_id in prefetch_meta_cache:
                            lnk.metadata["person_metadata"] = prefetch_meta_cache[res_id]
                            lnk.metadata["sources"] = prefetch_meta_cache[res_id]["sources"]
                            src_etag = extract_google_contact_source_etag(prefetch_meta_cache[res_id])
                            if src_etag:
                                lnk.metadata["contact_source_etag"] = src_etag

            mask_buckets: Dict[
                str,
                List[Tuple[CanonicalContact, Optional[ProviderLink], str, str, Dict[str, Any]]],
            ] = {}
            seen_update_resources: Set[str] = set()
            primary_cid_by_res: Dict[str, str] = {}
            dup_items_by_res: Dict[str, List[Tuple[CanonicalContact, Optional[ProviderLink]]]] = {}
            fallback_items: List[Tuple[CanonicalContact, Optional[ProviderLink]]] = []
            create_items: List[Tuple[CanonicalContact, Optional[ProviderLink]]] = []

            for contact, link in resolved_items:
                norm_remote_id = normalize_google_resource_name(link.remote_id if link else None)
                if not norm_remote_id:
                    create_items.append((contact, link))
                    continue
                cached_etag = str(
                    get_google_link_etag(link)
                    or self._etag_cache.get(norm_remote_id)
                    or ""
                ).strip()
                body, update_fields = build_google_person_payload(
                    contact, etag=cached_etag, for_create=False
                )
                if not update_fields:
                    results[str(contact.id)] = PushResult(
                        remote_id=norm_remote_id,
                        etag=cached_etag or None,
                        skipped=True,
                        skip_reason="no_writable_fields",
                    )
                    continue
                if norm_remote_id in seen_update_resources:
                    cached_meta = self._metadata_cache.get(norm_remote_id) or get_google_link_metadata(link)
                    cache_google_link_etag(
                        contact, norm_remote_id, cached_etag or None, person_metadata=cached_meta
                    )
                    dup_items_by_res.setdefault(norm_remote_id, []).append((contact, link))
                    continue
                seen_update_resources.add(norm_remote_id)
                primary_cid_by_res[norm_remote_id] = str(contact.id)
                if not cached_etag:
                    fallback_items.append((contact, link))
                    continue

                update_mask = ",".join(update_fields)
                cached_meta = self._metadata_cache.get(norm_remote_id) or get_google_link_metadata(link)
                person_payload = dict(body)
                person_payload["resourceName"] = norm_remote_id
                person_payload = _apply_refreshed_google_etag_and_metadata(
                    person_payload, cached_etag, cached_meta
                )
                mask_buckets.setdefault(update_mask, []).append(
                    (contact, link, norm_remote_id, cached_etag, person_payload)
                )

            saw_batch_429 = False

            async def _execute_batch_chunk(
                update_mask: str,
                chunk: List[Tuple[CanonicalContact, Optional[ProviderLink], str, str, Dict[str, Any]]],
                allow_stale_retry: bool = True,
            ) -> None:
                nonlocal headers, saw_batch_429
                if not chunk:
                    return
                contacts_map: Dict[str, Dict[str, Any]] = {}
                entry_by_res: Dict[str, Tuple[CanonicalContact, Optional[ProviderLink], str, Dict[str, Any]]] = {}
                contacts_by_res: Dict[str, CanonicalContact] = {}
                links_by_res: Dict[str, Optional[ProviderLink]] = {}
                for contact, link, norm_remote_id, cached_etag, person_payload in chunk:
                    contacts_map[norm_remote_id] = person_payload
                    entry_by_res[norm_remote_id] = (contact, link, cached_etag, person_payload)
                    contacts_by_res[norm_remote_id] = contact
                    links_by_res[norm_remote_id] = link

                batch_body = {
                    "contacts": contacts_map,
                    "updateMask": update_mask,
                    "readMask": "metadata",
                }
                try:
                    resp = await _google_request(
                        active_client,
                        "POST",
                        "https://people.googleapis.com/v1/people:batchUpdateContacts",
                        pace=True,
                        context="Google People batchUpdateContacts",
                        json=batch_body,
                        headers=headers,
                    )
                    if resp.status_code == 401 and credentials.get("refresh_token"):
                        token = await self._resolve_token(active_client, credentials, force_refresh=True)
                        headers = {"Authorization": f"Bearer {token}"}
                        resp = await _google_request(
                            active_client,
                            "POST",
                            "https://people.googleapis.com/v1/people:batchUpdateContacts",
                            pace=True,
                            context="Google People batchUpdateContacts (token refresh)",
                            json=batch_body,
                            headers=headers,
                        )
                except Exception as exc:
                    log_event(
                        "WARN",
                        "google",
                        "push",
                        f"Google batchUpdateContacts failed; falling back to individual updateContact: {exc}",
                    )
                    for contact, link, _, _, _ in chunk:
                        fallback_items.append((contact, link))
                    return

                if resp.status_code != 200:
                    if resp.status_code == 429:
                        saw_batch_429 = True
                    if is_stale_etag_response(resp):
                        if allow_stale_retry:
                            log_event(
                                "WARN",
                                "google",
                                "push",
                                (
                                    f"{format_google_api_error(resp, 'Google People batchUpdateContacts')}; "
                                    f"refreshing ETags via https://people.googleapis.com/v1/people:batchGet (chunks of {GOOGLE_BATCH_GET_CHUNK_SIZE}) "
                                    f"and retrying batchUpdateContacts once for {len(chunk)} contact(s)."
                                ),
                                details={"status_code": resp.status_code, "chunk_size": len(chunk)},
                            )
                            retry_meta_cache: Dict[str, Dict[str, Any]] = {}
                            fresh_etags = await fetch_google_person_etags_batch(
                                active_client,
                                list(entry_by_res.keys()),
                                headers,
                                contacts_by_res=contacts_by_res,
                                etag_cache=self._etag_cache,
                                metadata_cache=retry_meta_cache,
                            )
                            self._metadata_cache.update(retry_meta_cache)
                            retry_chunk: List[
                                Tuple[CanonicalContact, Optional[ProviderLink], str, str, Dict[str, Any]]
                            ] = []
                            for contact, link, norm_remote_id, cached_etag, person_payload in chunk:
                                fresh_etag = fresh_etags.get(norm_remote_id)
                                fresh_meta = retry_meta_cache.get(norm_remote_id)
                                if fresh_etag:
                                    if link is not None:
                                        link.etag = fresh_etag
                                        if link.metadata is None:
                                            link.metadata = {}
                                        link.metadata["etag"] = fresh_etag
                                        if fresh_meta is not None:
                                            link.metadata["person_metadata"] = fresh_meta
                                            link.metadata["sources"] = fresh_meta["sources"]
                                            src_etag = extract_google_contact_source_etag(fresh_meta)
                                            if src_etag:
                                                link.metadata["contact_source_etag"] = src_etag
                                    refreshed_payload = _apply_refreshed_google_etag_and_metadata(
                                        person_payload, fresh_etag, fresh_meta
                                    )
                                    retry_chunk.append(
                                        (contact, link, norm_remote_id, fresh_etag, refreshed_payload)
                                    )
                                else:
                                    results[str(contact.id)] = PushResult(
                                        remote_id=norm_remote_id,
                                        etag=cached_etag or (link.etag if link else None),
                                        conflict=True,
                                    )
                            if retry_chunk:
                                await _execute_batch_chunk(
                                    update_mask, retry_chunk, allow_stale_retry=False
                                )
                            return
                        log_event(
                            "ERROR",
                            "google",
                            "push",
                            f"{format_google_api_error(resp, 'Google People batchUpdateContacts (stale etag retry)')}; "
                            f"marking {len(chunk)} contact(s) as conflict without individual GET+PATCH fallback.",
                            details={"status_code": resp.status_code, "chunk_size": len(chunk)},
                        )
                        for contact, link, norm_remote_id, cached_etag, _ in chunk:
                            results[str(contact.id)] = PushResult(
                                remote_id=norm_remote_id,
                                etag=cached_etag or (link.etag if link else None),
                                conflict=True,
                            )
                        return

                    if resp.status_code == 429:
                        log_event(
                            "WARN",
                            "google",
                            "push",
                            (
                                f"{format_google_api_error(resp, 'Google People batchUpdateContacts')}; "
                                f"skipping individual fallback for {len(chunk)} contact(s) due to rate limit."
                            ),
                            details={"status_code": resp.status_code, "chunk_size": len(chunk)},
                        )
                        for contact, link, norm_remote_id, cached_etag, _ in chunk:
                            results[str(contact.id)] = PushResult(
                                remote_id=norm_remote_id,
                                etag=cached_etag or (link.etag if link else None),
                                conflict=True,
                            )
                        return

                    log_event(
                        "WARN",
                        "google",
                        "push",
                        (
                            f"{format_google_api_error(resp, 'Google People batchUpdateContacts')}; "
                            f"falling back to individual updateContact for {len(chunk)} contact(s)."
                        ),
                        details={"status_code": resp.status_code, "chunk_size": len(chunk)},
                    )
                    for contact, link, _, _, _ in chunk:
                        fallback_items.append((contact, link))
                    return

                payload = resp.json() or {}
                update_result = payload.get("updateResult") or {}
                stale_retry_items: List[
                    Tuple[CanonicalContact, Optional[ProviderLink], str, str, Dict[str, Any]]
                ] = []

                for norm_remote_id, (contact, link, cached_etag, person_payload) in entry_by_res.items():
                    item_res = update_result.get(norm_remote_id)
                    if not isinstance(item_res, dict):
                        fallback_items.append((contact, link))
                        continue
                    http_code = int(item_res.get("httpStatusCode") or 200)
                    status_obj = item_res.get("status")
                    status_code = int(status_obj.get("code") or 0) if isinstance(status_obj, dict) else 0
                    status_msg = str(status_obj.get("message") or "") if isinstance(status_obj, dict) else ""
                    raw_person = item_res.get("person")
                    person_data: Dict[str, Any] = raw_person if isinstance(raw_person, dict) else {}
                    if 200 <= http_code < 300 and status_code == 0:
                        returned_res = normalize_google_resource_name(
                            person_data.get("resourceName") or norm_remote_id
                        )
                        new_etag = extract_google_person_etag(person_data) or cached_etag or None
                        returned_meta = _sanitize_google_person_metadata(person_data.get("metadata"))
                        if returned_res and (new_etag or returned_meta is not None):
                            if new_etag:
                                self._etag_cache[returned_res] = new_etag
                            if returned_meta is not None:
                                self._metadata_cache[returned_res] = returned_meta
                            cache_google_link_etag(
                                contact, returned_res, new_etag, person_metadata=returned_meta
                            )
                            if link is not None:
                                if new_etag:
                                    link.etag = new_etag
                                if link.metadata is None:
                                    link.metadata = {}
                                if new_etag:
                                    link.metadata["etag"] = new_etag
                                if returned_meta is not None:
                                    link.metadata["person_metadata"] = returned_meta
                                    link.metadata["sources"] = returned_meta["sources"]
                                    src_etag = extract_google_contact_source_etag(returned_meta)
                                    if src_etag:
                                        link.metadata["contact_source_etag"] = src_etag
                        synced_avatar_hash, new_etag = await self._maybe_upload_photo(
                            active_client,
                            headers,
                            returned_res,
                            contact,
                            link,
                            new_etag,
                        )
                        final_meta = self._metadata_cache.get(returned_res) or returned_meta
                        if returned_res and (new_etag or final_meta is not None):
                            if new_etag:
                                self._etag_cache[returned_res] = new_etag
                            cache_google_link_etag(
                                contact, returned_res, new_etag, person_metadata=final_meta
                            )
                        results[str(contact.id)] = PushResult(
                            remote_id=returned_res,
                            etag=new_etag,
                            conflict=False,
                            synced_avatar_hash=synced_avatar_hash,
                            metadata=self._build_push_result_metadata(new_etag, final_meta),
                        )
                    else:
                        if http_code == 429 or status_code == 8:
                            saw_batch_429 = True
                        is_item_stale = (
                            http_code in (400, 409, 412)
                            or status_code == 9
                            or any(
                                tok in status_msg.lower()
                                for tok in ("etag", "precondition", "failed_precondition", "out of date")
                            )
                        )
                        if is_item_stale:
                            if allow_stale_retry:
                                stale_retry_items.append(
                                    (contact, link, norm_remote_id, cached_etag, person_payload)
                                )
                            else:
                                results[str(contact.id)] = PushResult(
                                    remote_id=norm_remote_id,
                                    etag=cached_etag or (link.etag if link else None),
                                    conflict=True,
                                )
                        elif http_code == 429 or status_code == 8:
                            results[str(contact.id)] = PushResult(
                                remote_id=norm_remote_id,
                                etag=cached_etag or (link.etag if link else None),
                                conflict=True,
                            )
                        else:
                            fallback_items.append((contact, link))

                if stale_retry_items and allow_stale_retry:
                    stale_contacts_by_res = {res: c for c, _, res, _, _ in stale_retry_items}
                    retry_meta_cache: Dict[str, Dict[str, Any]] = {}
                    fresh_etags = await fetch_google_person_etags_batch(
                        active_client,
                        list(stale_contacts_by_res.keys()),
                        headers,
                        contacts_by_res=stale_contacts_by_res,
                        etag_cache=self._etag_cache,
                        metadata_cache=retry_meta_cache,
                    )
                    self._metadata_cache.update(retry_meta_cache)
                    retry_chunk: List[
                        Tuple[CanonicalContact, Optional[ProviderLink], str, str, Dict[str, Any]]
                    ] = []
                    for contact, link, norm_remote_id, cached_etag, person_payload in stale_retry_items:
                        fresh_etag = fresh_etags.get(norm_remote_id)
                        fresh_meta = retry_meta_cache.get(norm_remote_id)
                        if fresh_etag:
                            if link is not None:
                                link.etag = fresh_etag
                                if link.metadata is None:
                                    link.metadata = {}
                                link.metadata["etag"] = fresh_etag
                                if fresh_meta is not None:
                                    link.metadata["person_metadata"] = fresh_meta
                                    link.metadata["sources"] = fresh_meta["sources"]
                                    src_etag = extract_google_contact_source_etag(fresh_meta)
                                    if src_etag:
                                        link.metadata["contact_source_etag"] = src_etag
                            refreshed_payload = _apply_refreshed_google_etag_and_metadata(
                                person_payload, fresh_etag, fresh_meta
                            )
                            retry_chunk.append(
                                (contact, link, norm_remote_id, fresh_etag, refreshed_payload)
                            )
                        else:
                            results[str(contact.id)] = PushResult(
                                remote_id=norm_remote_id,
                                etag=cached_etag or (link.etag if link else None),
                                conflict=True,
                            )
                    if retry_chunk:
                        await _execute_batch_chunk(
                            update_mask, retry_chunk, allow_stale_retry=False
                        )

            for update_mask, bucket in mask_buckets.items():
                for start in range(0, len(bucket), GOOGLE_BATCH_UPDATE_CHUNK_SIZE):
                    chunk = bucket[start : start + GOOGLE_BATCH_UPDATE_CHUNK_SIZE]
                    await _execute_batch_chunk(update_mask, chunk, allow_stale_retry=True)

            if saw_batch_429 and (fallback_items or create_items):
                await asyncio.sleep(GOOGLE_429_BACKOFF_SCHEDULE[0])

            for contact, link in fallback_items:
                results[str(contact.id)] = await self.push(
                    credentials,
                    contact,
                    link,
                    client=active_client,
                    _skip_existing_check=True,
                )

            if create_items:
                headers = await self._batch_create_contacts(
                    credentials,
                    active_client,
                    headers,
                    create_items,
                    conn_index,
                    results,
                    created_cids=created_cids,
                )

            for norm_remote_id, dup_list in dup_items_by_res.items():
                primary_cid = primary_cid_by_res.get(norm_remote_id)
                primary_res = results.get(primary_cid) if primary_cid else None
                for dup_c, dup_link in dup_list:
                    if str(dup_c.id) in results:
                        continue
                    if (
                        primary_res is not None
                        and not primary_res.conflict
                        and not primary_res.skipped
                        and primary_res.remote_id
                    ):
                        final_res = normalize_google_resource_name(primary_res.remote_id) or norm_remote_id
                        final_etag = primary_res.etag or self._etag_cache.get(final_res)
                        final_meta = self._metadata_cache.get(final_res) or get_google_link_metadata(dup_link)
                        updated_link = cache_google_link_etag(
                            dup_c, final_res, final_etag, person_metadata=final_meta
                        )
                        if dup_link is not None:
                            dup_link.remote_id = final_res
                            if final_etag:
                                dup_link.etag = final_etag
                            if dup_link.metadata is None:
                                dup_link.metadata = {}
                            if final_etag:
                                dup_link.metadata["etag"] = final_etag
                            if final_meta is not None:
                                dup_link.metadata["person_metadata"] = final_meta
                                dup_link.metadata["sources"] = final_meta["sources"]
                        results[str(dup_c.id)] = PushResult(
                            remote_id=final_res,
                            etag=final_etag,
                            conflict=False,
                            synced_avatar_hash=primary_res.synced_avatar_hash,
                            metadata=self._build_push_result_metadata(final_etag, final_meta),
                        )
                    elif primary_res is not None:
                        results[str(dup_c.id)] = PushResult(
                            remote_id=primary_res.remote_id or norm_remote_id,
                            etag=primary_res.etag,
                            conflict=primary_res.conflict,
                            skipped=primary_res.skipped,
                            skip_reason=primary_res.skip_reason,
                            synced_avatar_hash=primary_res.synced_avatar_hash,
                            metadata=dict(primary_res.metadata) if isinstance(primary_res.metadata, dict) else None,
                        )
                    else:
                        results[str(dup_c.id)] = PushResult(
                            remote_id=norm_remote_id,
                            etag=self._etag_cache.get(norm_remote_id),
                            conflict=False,
                        )

            if not _skip_existing_check:
                created_names: List[str] = []
                created_count = 0
                updated_count = 0
                relinked_count = 0
                skipped_count = 0
                for contact, _ in items:
                    cid = str(contact.id)
                    res_obj = results.get(cid)
                    if res_obj is None:
                        continue
                    if res_obj.skipped:
                        skipped_count += 1
                        continue
                    if res_obj.conflict:
                        continue
                    if cid in created_cids:
                        created_count += 1
                        if len(created_names) < 10:
                            created_names.append(contact_display_name(contact))
                        continue
                    init_res = initial_res_by_cid.get(cid, "")
                    final_res = normalize_google_resource_name(res_obj.remote_id)
                    if final_res and final_res != init_res:
                        relinked_count += 1
                    else:
                        updated_count += 1
                push_msg = (
                    f"Google push: created={created_count} "
                    f"(names={created_names[:10]}), "
                    f"updated={updated_count}, "
                    f"relinked={relinked_count}, "
                    f"skipped={skipped_count}"
                )
                log_event(
                    "INFO",
                    "google",
                    "push",
                    push_msg,
                    details={
                        "created": created_count,
                        "created_names": created_names[:10],
                        "updated": updated_count,
                        "relinked": relinked_count,
                        "skipped": skipped_count,
                    },
                    category="sync",
                )

            return results

        async def _run_wrapped(active_client: httpx.AsyncClient) -> Dict[str, PushResult]:
            try:
                return await _run(active_client)
            except Exception as exc:
                setattr(exc, "partial_results", dict(results))
                raise

        if client is not None:
            return await _run_wrapped(client)
        async with httpx.AsyncClient(timeout=30.0) as local_client:
            return await _run_wrapped(local_client)

    async def delete(self, credentials: Dict[str, Any], link: ProviderLink) -> bool:
        norm_res = normalize_google_resource_name(link.remote_id)
        if not norm_res:
            return True
        async with httpx.AsyncClient(timeout=15.0) as client:
            token = await self._resolve_token(client, credentials)
            resp = await _google_request(
                client,
                "DELETE",
                f"https://people.googleapis.com/v1/{norm_res}:deleteContact",
                pace=True,
                context="Google People deleteContact",
                headers={"Authorization": f"Bearer {token}"},
            )
            if resp.status_code == 401 and credentials.get("refresh_token"):
                token = await self._resolve_token(client, credentials, force_refresh=True)
                resp = await _google_request(
                    client,
                    "DELETE",
                    f"https://people.googleapis.com/v1/{norm_res}:deleteContact",
                    pace=True,
                    context="Google People deleteContact (token refresh)",
                    headers={"Authorization": f"Bearer {token}"},
                )
            if resp.status_code in (200, 204, 404):
                return True
            log_event(
                "ERROR",
                "google",
                "delete",
                format_google_api_error(resp, "Google People API delete"),
                details={"remote_id": norm_res, "status_code": resp.status_code},
            )
            return False

    async def sync_groups(
        self,
        credentials: Dict[str, Any],
        groups: List[ContactGroup],
        contacts: List[CanonicalContact],
        deleted_groups: Optional[List[DeletedGroupTombstone]] = None,
    ) -> Dict[str, Any]:
        async with httpx.AsyncClient(timeout=20.0) as client:
            token = await self._resolve_token(client, credentials)
        gclient = GooglePeopleClient(access_token=token)
        return await gclient.sync_groups(
            groups=groups,
            contacts=contacts,
            deleted_groups=deleted_groups,
        )


class M365SyncAdapter(BaseSyncAdapter):
    provider: ProviderType = "m365"

    async def _resolve_token(
        self, credentials: Dict[str, Any], force_refresh: bool = False
    ) -> str:
        token = credentials.get("access_token")
        needs_refresh = force_refresh or _is_token_expired(credentials)
        if token and not needs_refresh:
            return str(token)

        refresh_token = credentials.get("refresh_token")
        if refresh_token:
            tenant_id = (
                str(
                    credentials.get("tenant_id")
                    or os.environ.get("M365_TENANT_ID")
                    or os.environ.get("AZURE_TENANT_ID")
                    or "common"
                ).strip()
                or "common"
            )
            client_id = str(
                credentials.get("client_id")
                or os.environ.get("M365_OAUTH_CLIENT_ID")
                or os.environ.get("M365_CLIENT_ID")
                or os.environ.get("AZURE_CLIENT_ID")
                or ""
            ).strip()
            if client_id:
                raw_scopes = credentials.get("scopes")
                if isinstance(raw_scopes, list) and raw_scopes:
                    scope_items = [str(s).strip() for s in raw_scopes if str(s).strip()]
                    if "offline_access" not in scope_items:
                        scope_items.insert(0, "offline_access")
                    scope_str = " ".join(scope_items)
                else:
                    scope_str = "offline_access Contacts.ReadWrite"

                token_url = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"
                form: Dict[str, str] = {
                    "client_id": client_id,
                    "grant_type": "refresh_token",
                    "refresh_token": str(refresh_token),
                    "scope": scope_str,
                }
                if credentials.get("client_secret"):
                    form["client_secret"] = str(credentials["client_secret"])
                async with httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.post(token_url, data=form)
                if resp.status_code >= 300:
                    raise RuntimeError(
                        f"Microsoft 365 OAuth token refresh failed (HTTP {resp.status_code})"
                    )
                tok = resp.json()
                access_token = tok.get("access_token")
                if access_token:
                    credentials["access_token"] = str(access_token)
                    if tok.get("refresh_token"):
                        credentials["refresh_token"] = str(tok["refresh_token"])
                    credentials["tenant_id"] = tenant_id
                    credentials["client_id"] = client_id
                    if tok.get("expires_in") is not None:
                        try:
                            expires_at = time.time() + float(tok["expires_in"])
                            credentials["expires_at"] = expires_at
                            credentials["expiry"] = datetime.datetime.fromtimestamp(
                                expires_at, tz=datetime.timezone.utc
                            ).isoformat()
                        except (TypeError, ValueError):
                            pass
                    return str(access_token)

        cache_path = credentials.get("cache_path")
        if (
            isinstance(cache_path, str)
            and cache_path.strip()
            and os.path.isfile(cache_path)
            and credentials.get("client_id")
        ):
            tenant_id = str(credentials.get("tenant_id") or "common").strip() or "common"
            token_cache = msal.SerializableTokenCache()
            try:
                with open(cache_path, "r", encoding="utf-8") as cf:
                    token_cache.deserialize(cf.read())
                authority = f"https://login.microsoftonline.com/{tenant_id}"
                pca = msal.PublicClientApplication(
                    client_id=str(credentials["client_id"]),
                    authority=authority,
                    token_cache=token_cache,
                )
                accounts = pca.get_accounts()
                if accounts:
                    scopes = credentials.get("scopes") or ["Contacts.ReadWrite"]
                    msal_scopes = [
                        str(s)
                        for s in (scopes if isinstance(scopes, list) else ["Contacts.ReadWrite"])
                        if str(s).lower() not in {"offline_access", "openid", "profile"}
                    ] or ["Contacts.ReadWrite"]
                    silent_res = await asyncio.to_thread(
                        pca.acquire_token_silent,
                        msal_scopes,
                        account=accounts[0],
                        force_refresh=force_refresh,
                    )
                    if isinstance(silent_res, dict) and silent_res.get("access_token"):
                        credentials["access_token"] = str(silent_res["access_token"])
                        if silent_res.get("expires_in") is not None:
                            try:
                                expires_at = time.time() + float(silent_res["expires_in"])
                                credentials["expires_at"] = expires_at
                                credentials["expiry"] = datetime.datetime.fromtimestamp(
                                    expires_at, tz=datetime.timezone.utc
                                ).isoformat()
                            except (TypeError, ValueError):
                                pass
                        if token_cache.has_state_changed:
                            cdir = os.path.dirname(os.path.abspath(cache_path))
                            os.makedirs(cdir, exist_ok=True)
                            fd, tmp_cf = tempfile.mkstemp(prefix="m365cache_", suffix=".tmp", dir=cdir)
                            try:
                                os.chmod(tmp_cf, 0o600)
                                with os.fdopen(fd, "w", encoding="utf-8") as cf:
                                    cf.write(token_cache.serialize())
                                os.replace(tmp_cf, cache_path)
                                os.chmod(cache_path, 0o600)
                            finally:
                                if os.path.exists(tmp_cf):
                                    os.unlink(tmp_cf)
                        try:
                            rt_map = json.loads(token_cache.serialize()).get("RefreshToken") or {}
                            for rt_entry in rt_map.values():
                                if isinstance(rt_entry, dict) and rt_entry.get("secret"):
                                    credentials["refresh_token"] = str(rt_entry["secret"])
                                    break
                        except Exception:
                            pass
                        return str(silent_res["access_token"])
            except Exception:
                pass

        if all(credentials.get(k) for k in ("client_id", "tenant_id", "client_secret")):
            authority = f"https://login.microsoftonline.com/{credentials['tenant_id']}"
            app = msal.ConfidentialClientApplication(
                credentials["client_id"],
                authority=authority,
                client_credential=credentials["client_secret"],
            )
            result = await asyncio.to_thread(
                app.acquire_token_for_client,
                scopes=["https://graph.microsoft.com/.default"],
            )
            if isinstance(result, dict) and "access_token" in result:
                credentials["access_token"] = result["access_token"]
                if result.get("expires_in") is not None:
                    try:
                        expires_at = time.time() + float(result["expires_in"])
                        credentials["expires_at"] = expires_at
                        credentials["expiry"] = datetime.datetime.fromtimestamp(
                            expires_at, tz=datetime.timezone.utc
                        ).isoformat()
                    except (TypeError, ValueError):
                        pass
                return str(result["access_token"])
            err_desc = (
                result.get("error_description", "unknown error")
                if isinstance(result, dict)
                else "empty token response"
            )
            raise RuntimeError(f"Microsoft Graph token acquisition failed: {err_desc}")
        if token and not force_refresh:
            return str(token)
        raise ValueError(
            "Microsoft 365 requires access_token, refresh_token, or (client_id, tenant_id, client_secret)"
        )

    def _graph_item_to_record(self, item: Dict[str, Any]) -> Optional[RemoteContactRecord]:
        remote_id = item.get("id")
        if not remote_id:
            return None
        if "@removed" in item:
            return RemoteContactRecord(
                provider="m365",
                remote_id=remote_id,
                etag=item.get("@odata.etag"),
                deleted=True,
            )

        first_name = (item.get("givenName") or "").strip()
        last_name = (item.get("surname") or "").strip()
        if not first_name and not last_name and item.get("displayName"):
            parts = str(item["displayName"]).split(None, 1)
            first_name = parts[0] if parts else ""
            last_name = parts[1] if len(parts) > 1 else ""

        emails: List[EmailEntry] = []
        for entry in item.get("emailAddresses") or []:
            addr = (entry.get("address") or "").strip()
            if not addr:
                continue
            try:
                emails.append(EmailEntry(label="Work", email=addr))
            except Exception:
                pass

        phones: List[PhoneEntry] = []
        if item.get("mobilePhone"):
            phones.append(PhoneEntry(label="Mobile", number=str(item["mobilePhone"])))
        for p in item.get("businessPhones") or []:
            if p:
                phones.append(PhoneEntry(label="Work", number=str(p)))
        for p in item.get("homePhones") or []:
            if p:
                phones.append(PhoneEntry(label="Home", number=str(p)))

        addresses: List[AddressEntry] = []
        for field_name, label in (("businessAddress", "Work"), ("homeAddress", "Home")):
            adr = item.get(field_name)
            if isinstance(adr, dict) and any(adr.values()):
                addresses.append(
                    AddressEntry(
                        label=label,
                        street=adr.get("street"),
                        city=adr.get("city"),
                        state=adr.get("state"),
                        zip=adr.get("postalCode"),
                        country=adr.get("countryOrRegion"),
                    )
                )

        company = str(item.get("companyName") or "").strip() or None
        title = str(item.get("jobTitle") or "").strip() or None

        if not first_name and not last_name and not emails and not phones and not company:
            return None

        remote_updated_at = _parse_remote_timestamp(
            item.get("lastModifiedDateTime") or item.get("createdDateTime")
        )
        return RemoteContactRecord(
            provider="m365",
            remote_id=remote_id,
            etag=item.get("@odata.etag"),
            first_name=first_name or "Unknown",
            last_name=last_name,
            nick_name=item.get("nickName"),
            company=company,
            title=title,
            emails=emails,
            phones=phones,
            addresses=addresses,
            notes=item.get("personalNotes"),
            updated_at=remote_updated_at,
        )

    def _contact_to_graph_body(
        self,
        contact: CanonicalContact,
        groups: Optional[List[ContactGroup]] = None,
        excluded_names: Optional[Set[str]] = None,
    ) -> Dict[str, Any]:
        if groups is not None:
            return canonical_to_graph_payload(
                contact,
                groups=groups,
                excluded_tags=excluded_names,
                include_categories=True,
            )
        return canonical_to_graph_payload(contact, include_categories=False)

    async def pull(
        self, credentials: Dict[str, Any], sync_token: Optional[str] = None
    ) -> PullResult:
        token = await self._resolve_token(credentials)
        headers = {"Authorization": f"Bearer {token}"}
        sync_mode = _normalize_sync_mode(
            credentials.get("sync_mode") or credentials.get("sync_direction")
        )
        existing_contacts: List[CanonicalContact] = list(credentials.get("_contacts") or [])
        force_pull = bool(credentials.get("force") or credentials.get("manual_sync"))
        use_full_paginated = (
            force_pull
            or not (sync_token and sync_token.startswith("https://"))
        )
        records: List[RemoteContactRecord] = []
        deleted_ids: List[str] = []
        next_sync_token = sync_token

        async def _refresh_for_m365() -> str:
            nonlocal token
            if (
                credentials.get("refresh_token")
                or credentials.get("cache_path")
                or credentials.get("client_secret")
            ):
                token = await self._resolve_token(credentials, force_refresh=True)
            return token

        async with httpx.AsyncClient(timeout=15.0) as client:
            if use_full_paginated:
                raw_items = await fetch_all_graph_contacts(
                    access_token=token,
                    client=client,
                    refresh_token_fn=_refresh_for_m365,
                )
                raw_items, consolidated_dup_ids = await consolidate_m365_duplicate_contacts(
                    raw_contacts=raw_items,
                    access_token=token,
                    client=client,
                    existing_contacts=existing_contacts,
                    sync_mode=sync_mode,
                    refresh_token_fn=_refresh_for_m365,
                )
                active_remote_ids: Set[str] = {
                    str(item.get("id") or "").strip()
                    for item in raw_items
                    if isinstance(item, dict) and str(item.get("id") or "").strip()
                }
                consolidated_set = set(consolidated_dup_ids)
                for c in existing_contacts:
                    lnk = (c.links or {}).get("m365")
                    if lnk and not lnk.read_only and lnk.remote_id:
                        rid = str(lnk.remote_id).strip()
                        if rid and rid not in active_remote_ids and rid not in consolidated_set:
                            deleted_ids.append(rid)
            else:
                raw_items = []
                next_url: Optional[str] = sync_token
                while next_url:
                    resp = await client.get(next_url, headers=headers)
                    if resp.status_code == 401 and (
                        credentials.get("refresh_token")
                        or credentials.get("cache_path")
                        or credentials.get("client_secret")
                    ):
                        token = await self._resolve_token(credentials, force_refresh=True)
                        headers = {"Authorization": f"Bearer {token}"}
                        resp = await client.get(next_url, headers=headers)
                    if resp.status_code >= 300:
                        raise RuntimeError(
                            format_graph_api_error(resp, action="Microsoft Graph delta pull")
                        )
                    data = resp.json()
                    raw_items.extend(data.get("value", []))
                    if data.get("@odata.deltaLink"):
                        next_sync_token = data["@odata.deltaLink"]
                    next_url = data.get("@odata.nextLink")

            headers = {"Authorization": f"Bearer {token}"}
            existing_m365_by_rid: Dict[str, CanonicalContact] = {}
            for c in existing_contacts:
                lnk = (c.links or {}).get("m365")
                if lnk and lnk.remote_id:
                    existing_m365_by_rid[str(lnk.remote_id).strip()] = c

            photo_recs: List[RemoteContactRecord] = []
            for item in raw_items:
                rec = self._graph_item_to_record(item)
                if rec is None:
                    continue
                if rec.deleted:
                    deleted_ids.append(rec.remote_id)
                else:
                    ex_c = existing_m365_by_rid.get(rec.remote_id)
                    ex_lnk = (ex_c.links or {}).get("m365") if ex_c else None
                    etag_unchanged = bool(
                        ex_lnk
                        and ex_lnk.etag
                        and rec.etag
                        and str(ex_lnk.etag).strip() == str(rec.etag).strip()
                        and ex_c
                        and ex_c.avatar_hash
                    )
                    if not etag_unchanged:
                        photo_recs.append(rec)
                    records.append(rec)

            if photo_recs:
                sem = asyncio.Semaphore(8)

                async def _dl_m365_photo(rec_obj: RemoteContactRecord) -> None:
                    async with sem:
                        try:
                            photo_resp = await client.get(
                                f"https://graph.microsoft.com/v1.0/me/contacts/{rec_obj.remote_id}/photo/$value",
                                headers=headers,
                            )
                            if photo_resp.status_code == 200 and photo_resp.content:
                                orig_bytes, w, h = normalize_original_avatar_bytes(photo_resp.content)
                                rec_obj.avatar_bytes = orig_bytes
                                rec_obj.avatar_hash = compute_avatar_hash(orig_bytes)
                                rec_obj.avatar_width = w
                                rec_obj.avatar_height = h
                                cache_photo_bytes(
                                    rec_obj.remote_id,
                                    orig_bytes,
                                )
                                cache_photo_bytes(
                                    rec_obj.avatar_hash,
                                    orig_bytes,
                                    direct_name=rec_obj.avatar_hash,
                                )
                        except Exception:
                            pass

                await asyncio.gather(*(_dl_m365_photo(r) for r in photo_recs))

        return PullResult(
            records=records,
            deleted_remote_ids=deleted_ids,
            next_sync_token=next_sync_token,
        )

    async def push(
        self,
        credentials: Dict[str, Any],
        contact: CanonicalContact,
        link: Optional[ProviderLink] = None,
    ) -> PushResult:
        token = await self._resolve_token(credentials)
        headers: Dict[str, str] = {"Authorization": f"Bearer {token}"}
        raw_groups = credentials.get("_groups") if isinstance(credentials, dict) else None
        raw_excluded = credentials.get("_excluded_category_names") if isinstance(credentials, dict) else None
        body = sanitize_graph_contact_payload(
            self._contact_to_graph_body(
                contact,
                groups=raw_groups,
                excluded_names=raw_excluded,
            )
        )
        display_name = contact_display_name(contact)

        async with httpx.AsyncClient(timeout=15.0) as client:
            if not (link and link.remote_id) and isinstance(credentials, dict):
                cached_remote = credentials.get("_m365_remote_contacts")
                if cached_remote is None and _normalize_sync_mode(
                    credentials.get("sync_mode") or credentials.get("sync_direction")
                ) == "push":
                    try:
                        cached_remote = await fetch_all_graph_contacts(token, client=client)
                        credentials["_m365_remote_contacts"] = cached_remote
                    except Exception:
                        cached_remote = None
                if isinstance(cached_remote, list):
                    cname, cemails, cphones = _extract_canonical_signals(contact)
                    for raw in cached_remote:
                        if not isinstance(raw, dict):
                            continue
                        rid = str(raw.get("id") or "").strip()
                        if not rid:
                            continue
                        gname, gemails, gphones = _extract_graph_contact_signals(raw)
                        email_hit = bool(cemails and (cemails & gemails))
                        phone_hit = bool(cphones and (cphones & gphones))
                        name_hit = bool(
                            cname
                            and gname
                            and cname == gname
                            and not (cemails and gemails and not email_hit)
                            and not (cphones and gphones and not phone_hit)
                        )
                        if email_hit or (phone_hit and (not cname or not gname or cname == gname)) or name_hit:
                            link = ProviderLink(
                                provider="m365",
                                remote_id=rid,
                                etag=raw.get("@odata.etag"),
                            )
                            break
            if link and link.remote_id:
                patch_headers = dict(headers)
                if link.etag:
                    patch_headers["If-Match"] = link.etag
                resp = await client.patch(
                    f"https://graph.microsoft.com/v1.0/me/contacts/{link.remote_id}",
                    json=body,
                    headers=patch_headers,
                )
                if resp.status_code == 401 and (
                    credentials.get("refresh_token")
                    or credentials.get("cache_path")
                    or credentials.get("client_secret")
                ):
                    token = await self._resolve_token(credentials, force_refresh=True)
                    headers["Authorization"] = f"Bearer {token}"
                    patch_headers["Authorization"] = f"Bearer {token}"
                    resp = await client.patch(
                        f"https://graph.microsoft.com/v1.0/me/contacts/{link.remote_id}",
                        json=body,
                        headers=patch_headers,
                    )
                if resp.status_code in (409, 412):
                    get_resp = await client.get(
                        f"https://graph.microsoft.com/v1.0/me/contacts/{link.remote_id}",
                        headers=headers,
                    )
                    if get_resp.status_code == 404:
                        resp = get_resp
                    elif get_resp.status_code == 200:
                        fresh_data = get_resp.json()
                        fresh_etag = fresh_data.get("@odata.etag") or fresh_data.get("changeKey")
                        retry_headers = dict(headers)
                        if fresh_etag:
                            retry_headers["If-Match"] = str(fresh_etag)
                            link.etag = str(fresh_etag)
                        resp = await client.patch(
                            f"https://graph.microsoft.com/v1.0/me/contacts/{link.remote_id}",
                            json=body,
                            headers=retry_headers,
                        )
                    if resp.status_code == 412:
                        return PushResult(remote_id=link.remote_id, etag=link.etag, conflict=True)
                if resp.status_code == 404:
                    log_event(
                        "WARN",
                        "m365",
                        "push",
                        f"Microsoft Graph contact '{display_name}' ({link.remote_id}) returned 404; recreating via POST",
                        details={"contact_id": str(contact.id), "stale_remote_id": link.remote_id},
                        category="sync",
                        affected_contacts=[{"id": str(contact.id), "name": display_name}],
                    )
                    resp = await client.post(
                        "https://graph.microsoft.com/v1.0/me/contacts",
                        json=body,
                        headers=headers,
                    )
            else:
                resp = await client.post(
                    "https://graph.microsoft.com/v1.0/me/contacts",
                    json=body,
                    headers=headers,
                )
                if resp.status_code == 401 and (
                    credentials.get("refresh_token")
                    or credentials.get("cache_path")
                    or credentials.get("client_secret")
                ):
                    token = await self._resolve_token(credentials, force_refresh=True)
                    headers["Authorization"] = f"Bearer {token}"
                    resp = await client.post(
                        "https://graph.microsoft.com/v1.0/me/contacts",
                        json=body,
                        headers=headers,
                    )

            if resp.status_code >= 400:
                err_msg = format_graph_api_error(
                    resp,
                    action="Microsoft Graph push",
                    contact_name=display_name,
                )
                is_per_contact = resp.status_code in (400, 404, 409, 413, 422)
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
            if resp.status_code >= 300:
                raise RuntimeError(
                    format_graph_api_error(
                        resp,
                        action="Microsoft Graph push",
                        contact_name=display_name,
                    )
                )
            data = resp.json()
            remote_id = data.get("id") or (link.remote_id if link else "")
            synced_avatar_hash = (
                (link.last_synced_avatar_hash or link.last_pushed_photo_hash)
                if link
                else None
            )

            if remote_id:
                raw_photo = _m365_read_cached_photo_bytes(contact)
                effective_photo_hash = (
                    contact.avatar_hash
                    or (compute_avatar_hash(raw_photo) if raw_photo else None)
                )
                already_pushed_photo = bool(
                    link is not None
                    and effective_photo_hash
                    and (
                        link.last_synced_avatar_hash == effective_photo_hash
                        or link.last_pushed_photo_hash == effective_photo_hash
                    )
                )
                if raw_photo and effective_photo_hash and not already_pushed_photo:
                    upload_jpeg = prepare_graph_photo_jpeg(raw_photo) or raw_photo
                    try:
                        photo_url = f"https://graph.microsoft.com/v1.0/me/contacts/{remote_id}/photo/$value"
                        photo_headers = {
                            "Authorization": f"Bearer {token}",
                            "Content-Type": "image/jpeg",
                        }
                        photo_resp = await client.put(
                            photo_url,
                            content=upload_jpeg,
                            headers=photo_headers,
                        )
                        if photo_resp.status_code == 401 and (
                            credentials.get("refresh_token")
                            or credentials.get("cache_path")
                            or credentials.get("client_secret")
                        ):
                            token = await self._resolve_token(credentials, force_refresh=True)
                            photo_headers["Authorization"] = f"Bearer {token}"
                            photo_resp = await client.put(
                                photo_url,
                                content=upload_jpeg,
                                headers=photo_headers,
                            )
                        if 200 <= photo_resp.status_code < 300:
                            synced_avatar_hash = effective_photo_hash
                            try:
                                etag_resp = await client.get(
                                    f"https://graph.microsoft.com/v1.0/me/contacts/{remote_id}",
                                    params={"$select": "id"},
                                    headers=headers,
                                )
                                if etag_resp.status_code == 200:
                                    refreshed_etag = etag_resp.json().get("@odata.etag")
                                    if refreshed_etag:
                                        data["@odata.etag"] = refreshed_etag
                            except Exception:
                                pass
                        else:
                            log_event(
                                "WARN",
                                "m365",
                                "push",
                                f"Microsoft Graph photo upload returned HTTP {photo_resp.status_code} for '{display_name}'",
                                details={
                                    "contact_id": str(contact.id),
                                    "remote_id": remote_id,
                                    "status_code": photo_resp.status_code,
                                },
                                category="sync",
                            )
                    except Exception as photo_exc:
                        log_event(
                            "WARN",
                            "m365",
                            "push",
                            f"Microsoft Graph photo upload failed for '{display_name}': {photo_exc}",
                            details={"contact_id": str(contact.id), "remote_id": remote_id},
                            category="sync",
                        )

            return PushResult(
                remote_id=remote_id,
                etag=data.get("@odata.etag"),
                conflict=False,
                synced_avatar_hash=synced_avatar_hash,
            )

    async def delete(self, credentials: Dict[str, Any], link: ProviderLink) -> bool:
        tombstone = credentials.get("_tombstone") if isinstance(credentials, dict) else None
        target_ids: List[str] = []
        seen: Set[str] = set()
        clean_rid = str(link.remote_id or "").strip()
        if clean_rid:
            seen.add(clean_rid)
            target_ids.append(clean_rid)

        token = await self._resolve_token(credentials)
        headers: Dict[str, str] = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(timeout=15.0) as client:
            if isinstance(tombstone, DeletedContactTombstone):
                graph_contacts = credentials.get("_m365_remote_contacts")
                if graph_contacts is None:
                    graph_contacts = await fetch_all_graph_contacts(token, client=client)
                    credentials["_m365_remote_contacts"] = graph_contacts
                for matched_id in find_matching_graph_contact_ids(tombstone, graph_contacts):
                    if matched_id not in seen:
                        seen.add(matched_id)
                        target_ids.append(matched_id)
            if not target_ids:
                if isinstance(credentials, dict):
                    credentials["_last_deleted_count"] = 0
                return True

            all_ok = True
            deleted_now: Set[str] = set()
            for target_id in target_ids:
                url = f"https://graph.microsoft.com/v1.0/me/contacts/{target_id}"
                resp = await client.delete(url, headers=headers)
                if resp.status_code == 401 and (
                    credentials.get("refresh_token")
                    or credentials.get("cache_path")
                    or credentials.get("client_secret")
                ):
                    token = await self._resolve_token(credentials, force_refresh=True)
                    headers["Authorization"] = f"Bearer {token}"
                    resp = await client.delete(url, headers=headers)
                if resp.status_code in (200, 204, 404):
                    if resp.status_code in (200, 204):
                        deleted_now.add(target_id)
                    continue
                all_ok = False
                log_event(
                    "ERROR",
                    "m365",
                    "delete",
                    format_graph_api_error(resp, action="Microsoft Graph delete"),
                    details={"remote_id": target_id, "status_code": resp.status_code},
                )
            if deleted_now and isinstance(credentials, dict):
                cached_remote = credentials.get("_m365_remote_contacts")
                if isinstance(cached_remote, list):
                    credentials["_m365_remote_contacts"] = [
                        r for r in cached_remote if str(r.get("id") or "").strip() not in deleted_now
                    ]
            if isinstance(credentials, dict):
                credentials["_last_deleted_count"] = len(deleted_now)
            return all_ok

    async def sync_groups(
        self,
        credentials: Dict[str, Any],
        groups: List[ContactGroup],
        contacts: List[CanonicalContact],
        deleted_groups: Optional[List[DeletedGroupTombstone]] = None,
    ) -> Dict[str, Any]:
        token = await self._resolve_token(credentials)
        return await sync_m365_groups(
            access_token=token,
            groups=groups,
            contacts=contacts,
            deleted_groups=deleted_groups,
        )


class HubSyncEngine:
    """Hub-and-spoke multi-account contact sync orchestrator with echo suppression."""

    def __init__(
        self,
        state_path: str = HUB_STATE_PATH,
        backup_dir: str = DEFAULT_BACKUP_DIR,
        deduplicator: Optional[ContactDeduplicator] = None,
        adapters: Optional[Dict[str, BaseSyncAdapter]] = None,
        seed_contacts: Optional[List[CanonicalContact]] = None,
    ):
        self.state_path = state_path
        self.deduplicator = deduplicator or ContactDeduplicator(backup_dir=backup_dir)
        if adapters is not None:
            self.adapters: Dict[str, BaseSyncAdapter] = adapters
        else:
            from bridge.providers.macos_contacts import MacOSContactsProvider

            self.adapters = {
                "macos": MacOSContactsProvider(),
                "icloud": ICloudSyncAdapter(),
                "google": GoogleSyncAdapter(),
                "m365": M365SyncAdapter(),
            }
        self.contacts: List[CanonicalContact] = []
        self.deleted_contacts: List[DeletedContactTombstone] = []
        self.groups: List[ContactGroup] = []
        self.deleted_groups: List[DeletedGroupTombstone] = []
        self.accounts: Dict[str, AccountConfig] = {}
        self.sync_tokens: Dict[str, str] = {}
        self.last_synced: Optional[str] = None
        # Runtime credentials map (persisted separately via bridge/.state/credentials.json, never in hub_state.json).
        self._credentials: Dict[str, Dict[str, Any]] = {}
        self._on_credentials_changed: Optional[Callable[[], None]] = None
        self._extra_state_provider: Optional[Callable[[], Dict[str, Any]]] = None
        self._state_lock = threading.RLock()
        self._sync_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()

        if not self.load_state() and seed_contacts:
            self.contacts = list(seed_contacts)

    def _get_sync_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._sync_locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._sync_locks[loop] = lock
        return lock

    def set_extra_state_provider(self, provider: Optional[Callable[[], Dict[str, Any]]]) -> None:
        self._extra_state_provider = provider

    def load_state(self) -> bool:
        """Load canonical contacts, groups, deletion tombstones, provider links, account configs, and sync tokens from disk."""
        if not os.path.isfile(self.state_path):
            return False
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            self.contacts = [
                CanonicalContact.model_validate(item) for item in raw.get("contacts", [])
            ]
            self.deleted_contacts = [
                DeletedContactTombstone.model_validate(item)
                for item in raw.get("deleted_contacts", [])
            ]
            loaded_groups: List[ContactGroup] = []
            for g_item in raw.get("groups", []):
                if not isinstance(g_item, dict):
                    continue
                g_copy = dict(g_item)
                if not g_copy.get("origin"):
                    prov = str(g_copy.get("provider") or "").strip().lower()
                    g_copy["origin"] = "sync" if prov in {"macos", "icloud", "google", "m365"} else "local"
                try:
                    loaded_groups.append(ContactGroup.model_validate(g_copy))
                except Exception:
                    continue
            self.groups = loaded_groups
            loaded_deleted_groups: List[DeletedGroupTombstone] = []
            for dg_item in raw.get("deleted_groups", []):
                try:
                    loaded_deleted_groups.append(DeletedGroupTombstone.model_validate(dg_item))
                except Exception:
                    continue
            self.deleted_groups = loaded_deleted_groups
            self.accounts = {}
            for acc_data in raw.get("accounts", []):
                acc_data = dict(acc_data)
                acc_data["credentials"] = {}
                account = AccountConfig.model_validate(acc_data)
                self.accounts[account.id] = account
            self.sync_tokens = {
                str(k): str(v)
                for k, v in (raw.get("sync_tokens") or {}).items()
                if v is not None
            }
            raw_last_synced = raw.get("last_synced")
            self.last_synced = str(raw_last_synced) if raw_last_synced else None
            self._purge_unknown_group_placeholder_contacts()
            return True
        except Exception:
            return False

    def _purge_unknown_group_placeholder_contacts(self) -> int:
        """Remove nameless/group placeholder contacts such as 'Unknown videochat', 'Unknown Speed', etc."""
        known_group_names: Set[str] = set(_UNKNOWN_GROUP_PLACEHOLDER_SUFFIXES)
        for g in self.groups:
            gname = (g.name or "").strip().lower()
            if gname:
                known_group_names.add(gname)
        for dg in self.deleted_groups:
            dgname = (dg.name or "").strip().lower()
            if dgname:
                known_group_names.add(dgname)

        kept: List[CanonicalContact] = []
        purged_ids: Set[uuid.UUID] = set()
        for contact in self.contacts:
            first = (contact.first_name or "").strip().lower()
            last = (contact.last_name or "").strip().lower()
            full = f"{first} {last}".strip()
            is_explicit_placeholder = full in _UNKNOWN_GROUP_PLACEHOLDER_NAMES
            is_unknown_group_stub = (
                first == "unknown"
                and not contact.emails
                and not contact.phones
                and (not last or last in known_group_names)
            )
            if is_explicit_placeholder or is_unknown_group_stub:
                purged_ids.add(contact.id)
                continue
            kept.append(contact)

        if purged_ids:
            self.contacts = kept
            for grp in self.groups:
                if grp.members:
                    grp.members = [mid for mid in grp.members if mid not in purged_ids]
            log_event(
                "INFO",
                "system",
                "sync",
                f"Purged {len(purged_ids)} placeholder contact(s) matching group names.",
                details={"purged_count": len(purged_ids)},
                category="sync",
            )
        return len(purged_ids)

    def save_state(self) -> str:
        """Persist hub state to bridge/.state/hub_state.json, strictly excluding credentials."""
        with self._state_lock:
            os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
            extra_fields: Dict[str, Any] = {}
            if self._extra_state_provider is not None:
                try:
                    provided = self._extra_state_provider()
                    if isinstance(provided, dict):
                        extra_fields = provided
                except Exception:
                    extra_fields = {}
            if "smart_filters" in extra_fields:
                existing_smart_filters = extra_fields["smart_filters"]
            else:
                existing_smart_filters = []
                if os.path.isfile(self.state_path):
                    try:
                        with open(self.state_path, "r", encoding="utf-8") as existing_f:
                            existing_raw = json.load(existing_f)
                        if isinstance(existing_raw, dict) and isinstance(existing_raw.get("smart_filters"), list):
                            existing_smart_filters = existing_raw["smart_filters"]
                    except Exception:
                        pass
            serialized_accounts: List[Dict[str, Any]] = []
            for account in self.accounts.values():
                dump = account.model_dump(mode="json")
                dump["credentials"] = {}  # Credentials remain in-memory only.
                serialized_accounts.append(dump)

            payload = {
                "version": 1,
                "updated_at": datetime.datetime.now(tz=datetime.timezone.utc).isoformat(),
                "last_synced": self.last_synced,
                "contacts": [c.model_dump(mode="json") for c in self.contacts],
                "deleted_contacts": [t.model_dump(mode="json") for t in self.deleted_contacts],
                "groups": [g.model_dump(mode="json") for g in self.groups],
                "deleted_groups": [t.model_dump(mode="json") for t in self.deleted_groups],
                "smart_filters": existing_smart_filters,
                "accounts": serialized_accounts,
                "sync_tokens": dict(self.sync_tokens),
            }

            state_dir = os.path.dirname(self.state_path)
            fd, tmp_path = tempfile.mkstemp(prefix="hub_state_", suffix=".tmp", dir=state_dir)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(payload, f, indent=2)
                os.replace(tmp_path, self.state_path)
            finally:
                if os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
            return self.state_path

    def set_credentials_change_callback(self, callback: Optional[Callable[[], None]]) -> None:
        self._on_credentials_changed = callback

    def _notify_credentials_changed(self) -> None:
        if self._on_credentials_changed is not None:
            self._on_credentials_changed()

    def set_credentials(
        self, provider_id: str, credentials: Dict[str, Any], persist: bool = True
    ) -> None:
        cleaned = dict(credentials or {})
        if cleaned:
            self._credentials[provider_id] = cleaned
        else:
            self._credentials.pop(provider_id, None)
        if persist:
            self._notify_credentials_changed()

    def remove_credentials(self, provider_id: str, persist: bool = True) -> None:
        if provider_id in self._credentials:
            self._credentials.pop(provider_id, None)
        if persist:
            self._notify_credentials_changed()

    async def ensure_fresh_credentials(
        self, provider_id: str, force_refresh: bool = False
    ) -> Dict[str, Any]:
        """Auto-refresh expired OAuth access tokens for google/m365 and persist rotated tokens."""
        creds = self._credentials.get(provider_id)
        if not creds:
            return {}
        if provider_id not in {"google", "m365"}:
            return dict(creds)
        adapter = self.adapters.get(provider_id)
        if adapter is None:
            return dict(creds)
        before = _token_snapshot(creds)
        if provider_id == "google" and hasattr(adapter, "_resolve_token"):
            async with httpx.AsyncClient(timeout=15.0) as client:
                await adapter._resolve_token(client, creds, force_refresh=force_refresh)  # type: ignore[attr-defined]
        elif provider_id == "m365" and hasattr(adapter, "_resolve_token"):
            await adapter._resolve_token(creds, force_refresh=force_refresh)  # type: ignore[attr-defined]
        if _token_snapshot(creds) != before:
            self._credentials[provider_id] = creds
            self._notify_credentials_changed()
        return dict(creds)

    def upsert_account(self, account: AccountConfig, credentials: Optional[Dict[str, Any]] = None) -> AccountConfig:
        """Register or update an account config (credentials excluded from hub_state.json)."""
        creds = dict(credentials if credentials is not None else account.credentials)
        if creds:
            self._credentials[account.id] = creds
        sanitized = account.model_copy(update={"credentials": {}})
        self.accounts[account.id] = sanitized
        self.save_state()
        if creds:
            self._notify_credentials_changed()
        return sanitized

    def get_credentials(self, provider_id: str) -> Dict[str, Any]:
        return dict(self._credentials.get(provider_id, {}))

    def list_accounts(self) -> List[AccountConfig]:
        return list(self.accounts.values())

    @staticmethod
    def _normalize_name_for_match(
        first: Optional[str], last: Optional[str]
    ) -> Tuple[str, str, str]:
        placeholders = {"", "unknown", "unnamed", "unnamed contact"}
        f = " ".join(str(first or "").strip().lower().split())
        l = " ".join(str(last or "").strip().lower().split())
        if f in placeholders:
            f = ""
        if l in placeholders:
            l = ""
        full = f"{f} {l}".strip()
        if full in placeholders:
            return "", "", ""
        return f, l, full

    @classmethod
    def _are_full_names_compatible(
        cls,
        first_a: Optional[str],
        last_a: Optional[str],
        first_b: Optional[str],
        last_b: Optional[str],
    ) -> bool:
        """Return True if two full names represent the same person (prevents cross-person phone merges)."""
        _, _, full_a = cls._normalize_name_for_match(first_a, last_a)
        _, _, full_b = cls._normalize_name_for_match(first_b, last_b)
        if not full_a or not full_b:
            return True
        if full_a == full_b:
            return True
        tokens_a = full_a.split()
        tokens_b = full_b.split()
        if set(tokens_a) == set(tokens_b):
            return True
        if len(tokens_a) == 1 and tokens_a[0] == tokens_b[0]:
            return True
        if len(tokens_b) == 1 and tokens_b[0] == tokens_a[0]:
            return True
        if len(tokens_a) >= 2 and len(tokens_b) >= 2 and tokens_a[-1] == tokens_b[-1]:
            first_tok_a = tokens_a[0].rstrip(".")
            first_tok_b = tokens_b[0].rstrip(".")
            if first_tok_a == first_tok_b:
                return True
            if len(first_tok_a) == 1 and first_tok_b.startswith(first_tok_a):
                return True
            if len(first_tok_b) == 1 and first_tok_a.startswith(first_tok_b):
                return True
        return False

    def _build_contact_lookup_index(self) -> Dict[str, Any]:
        by_remote: Dict[Tuple[str, str], CanonicalContact] = {}
        by_email: Dict[str, List[CanonicalContact]] = {}
        by_phone: Dict[str, List[CanonicalContact]] = {}
        for contact in self.contacts:
            self._index_contact(contact, by_remote, by_email, by_phone)
        return {"by_remote": by_remote, "by_email": by_email, "by_phone": by_phone}

    @staticmethod
    def _index_contact(
        contact: CanonicalContact,
        by_remote: Dict[Tuple[str, str], CanonicalContact],
        by_email: Dict[str, List[CanonicalContact]],
        by_phone: Dict[str, List[CanonicalContact]],
    ) -> None:
        for lkey, lnk in (contact.links or {}).items():
            lk = str(lkey or "").strip().lower()
            rid = str(getattr(lnk, "remote_id", "") or "").strip()
            if lk and rid:
                by_remote.setdefault((lk, rid), contact)
        for skey, srid in (contact.source_accounts or {}).items():
            lk = str(skey or "").strip().lower()
            rid = str(srid or "").strip()
            if lk and rid:
                by_remote.setdefault((lk, rid), contact)
        for e in contact.emails or []:
            raw_em = str(getattr(e, "email", "") or "").strip()
            if raw_em:
                em = normalize_email(raw_em)
                if em:
                    by_email.setdefault(em, []).append(contact)
        for p in contact.phones or []:
            ph = normalize_phone_e164(p.number, p.country_code)
            if ph:
                by_phone.setdefault(ph, []).append(contact)

    def _find_matching_contact(
        self,
        rec: RemoteContactRecord,
        link_key: Optional[str] = None,
        lookup_index: Optional[Dict[str, Any]] = None,
    ) -> Optional[CanonicalContact]:
        """Match an inbound remote record by remote_id, normalized email, or E.164 phone + compatible name."""
        lkey = str(link_key or rec.provider or "").strip().lower()
        if lookup_index is not None:
            by_remote: Dict[Tuple[str, str], CanonicalContact] = lookup_index["by_remote"]
            by_email: Dict[str, List[CanonicalContact]] = lookup_index["by_email"]
            by_phone: Dict[str, List[CanonicalContact]] = lookup_index["by_phone"]
            alive_ids = {c.id for c in self.contacts}

            hit = by_remote.get((lkey, rec.remote_id))
            if hit is not None and hit.id in alive_ids:
                return hit

            for e in rec.emails or []:
                raw_em = str(getattr(e, "email", "") or "").strip()
                if not raw_em:
                    continue
                em = normalize_email(raw_em)
                for c in by_email.get(em, ()):
                    if c.id in alive_ids:
                        return c

            for p in rec.phones or []:
                ph = normalize_phone_e164(p.number, p.country_code)
                if not ph:
                    continue
                for c in by_phone.get(ph, ()):
                    if c.id in alive_ids and self._are_full_names_compatible(
                        rec.first_name, rec.last_name, c.first_name, c.last_name
                    ):
                        return c
            return None

        # 1. Exact ProviderLink or source_accounts remote_id match
        for contact in self.contacts:
            link = contact.links.get(lkey)
            if link and link.remote_id == rec.remote_id:
                return contact
            if contact.source_accounts.get(lkey) == rec.remote_id:
                return contact

        # 2. Exact normalized lowercase email match
        rec_emails = {normalize_email(str(e.email)) for e in rec.emails if str(e.email).strip()}
        if rec_emails:
            for contact in self.contacts:
                hub_emails = {
                    normalize_email(str(e.email)) for e in contact.emails if str(e.email).strip()
                }
                if rec_emails.intersection(hub_emails):
                    return contact

        # 3. Exact E.164 phone match ONLY when full names are compatible
        rec_phones = {
            normalize_phone_e164(p.number, p.country_code)
            for p in rec.phones
            if normalize_phone_e164(p.number, p.country_code)
        }
        if rec_phones:
            for contact in self.contacts:
                if not self._are_full_names_compatible(
                    rec.first_name, rec.last_name, contact.first_name, contact.last_name
                ):
                    continue
                hub_phones = {
                    normalize_phone_e164(p.number, p.country_code)
                    for p in contact.phones
                    if normalize_phone_e164(p.number, p.country_code)
                }
                if rec_phones.intersection(hub_phones):
                    return contact

        return None

    def _record_to_canonical(self, rec: RemoteContactRecord) -> CanonicalContact:
        company = str(getattr(rec, "company", None) or "").strip() or None
        title = str(getattr(rec, "title", None) or "").strip() or None
        return CanonicalContact(
            first_name=rec.first_name or "Unknown",
            last_name=rec.last_name or "",
            nick_name=rec.nick_name,
            company=company,
            title=title,
            emails=list(rec.emails),
            phones=list(rec.phones),
            addresses=list(rec.addresses),
            notes=normalize_contact_notes(
                rec.notes,
                company=company,
                title=title,
            ),
            raw_vcard=rec.raw_vcard,
            etag=rec.etag,
            last_modified=time.time(),
            avatar_hash=rec.avatar_hash,
            avatar_width=rec.avatar_width,
            avatar_height=rec.avatar_height,
        )

    def _reconcile_contact_avatar(
        self,
        target: CanonicalContact,
        rec: RemoteContactRecord,
        provider_key: ProviderType,
    ) -> Tuple[bool, Optional[str]]:
        """Apply non-clobber & resolution-wins photo reconciliation.

        Returns (provider_has_winning_avatar, provider_avatar_hash):
        - Never overwrites an existing local photo with None/empty data.
        - Never overwrites a manual user upload (avatar_source == "manual").
        - When both have different non-empty photos, keeps the higher pixel-area
          (width * height) image and returns False for the losing provider so Phase 3
          replicates the winning photo back to it.
        """
        local_w, local_h, local_size = get_contact_avatar_metrics(target.id)
        if local_w == 0 and target.avatar_width and target.avatar_height:
            local_w, local_h = int(target.avatar_width), int(target.avatar_height)
        local_area = local_w * local_h
        has_local = bool(target.avatar_hash or local_area > 0 or local_size > 0)
        if has_local and not target.avatar_hash:
            existing_orig = read_contact_original_avatar(target.id)
            if existing_orig:
                target.avatar_hash = compute_avatar_hash(existing_orig)

        if not rec.avatar_bytes:
            # Rule 1: Never overwrite a present photo with None; mark incoming provider dirty.
            if has_local:
                return False, None
            return True, None

        inc_w = int(rec.avatar_width or 0)
        inc_h = int(rec.avatar_height or 0)
        if inc_w == 0 or inc_h == 0:
            inc_w, inc_h = get_image_dimensions(rec.avatar_bytes)
        inc_area = inc_w * inc_h
        inc_size = len(rec.avatar_bytes)
        inc_hash = rec.avatar_hash or compute_avatar_hash(rec.avatar_bytes)

        if not has_local:
            try:
                saved = save_contact_avatar_with_meta(target.id, rec.avatar_bytes)
                target.avatar_url = saved["avatar_url"]
                target.avatar_hash = saved["avatar_hash"]
                target.avatar_width = saved["width"]
                target.avatar_height = saved["height"]
                target.avatar_source = provider_key
                if saved.get("avatar_hash"):
                    cache_photo_bytes(
                        saved["avatar_hash"],
                        rec.avatar_bytes,
                        direct_name=saved["avatar_hash"],
                    )
                return True, saved["avatar_hash"]
            except Exception:
                return False, None

        if target.avatar_hash and inc_hash == target.avatar_hash:
            if not target.avatar_width and inc_w:
                target.avatar_width = inc_w
            if not target.avatar_height and inc_h:
                target.avatar_height = inc_h
            cache_photo_bytes(target.avatar_hash, rec.avatar_bytes, direct_name=target.avatar_hash)
            return True, target.avatar_hash

        if (
            provider_key == "google"
            and target.avatar_hash
            and (target.avatar_source or "").strip().lower() != "google"
            and inc_w > 0
            and inc_h > 0
            and inc_w == local_w
            and inc_h == local_h
        ):
            return True, target.avatar_hash

        # Different non-empty photos: respect manual override first.
        if target.avatar_source == "manual":
            return False, inc_hash

        existing_link = target.links.get(provider_key)
        prev_remote_av = (
            str((existing_link.metadata or {}).get("last_synced_remote_avatar_hash") or "").strip()
            if existing_link and isinstance(existing_link.metadata, dict)
            else ""
        )
        if (
            provider_key in ("google", "m365")
            and target.avatar_hash
            and existing_link is not None
            and existing_link.last_pushed_photo_hash == target.avatar_hash
            and inc_area <= local_area
            and (
                not prev_remote_av
                or prev_remote_av == target.avatar_hash
                or inc_hash == prev_remote_av
            )
        ):
            return True, target.avatar_hash

        # Resolution-wins conflict rule (or remote image changed on same provider).
        remote_changed_same_source = bool(
            existing_link
            and existing_link.last_synced_avatar_hash
            and target.avatar_source == provider_key
            and inc_hash != existing_link.last_synced_avatar_hash
            and (not prev_remote_av or inc_hash != prev_remote_av)
        )
        incoming_wins = (
            remote_changed_same_source
            or (inc_area > local_area)
            or (inc_area == local_area == 0 and inc_size > local_size)
        )
        if incoming_wins:
            try:
                saved = save_contact_avatar_with_meta(target.id, rec.avatar_bytes)
                target.avatar_url = saved["avatar_url"]
                target.avatar_hash = saved["avatar_hash"]
                target.avatar_width = saved["width"]
                target.avatar_height = saved["height"]
                target.avatar_source = provider_key
                if saved.get("avatar_hash"):
                    cache_photo_bytes(
                        saved["avatar_hash"],
                        rec.avatar_bytes,
                        direct_name=saved["avatar_hash"],
                    )
                return True, saved["avatar_hash"]
            except Exception:
                return False, inc_hash

        # Local photo wins; mark incoming provider dirty so Phase 3 pushes the better photo.
        return False, inc_hash

    def _merge_remote_into_hub(
        self,
        target: CanonicalContact,
        rec: RemoteContactRecord,
        protect_identity_fields: bool = False,
        protect_collections: bool = False,
    ) -> CanonicalContact:
        """Merge inbound provider fields into an existing canonical hub contact non-destructively."""
        before_content_hash = compute_contact_content_hash(target)
        if not protect_identity_fields:
            if rec.first_name and rec.first_name != "Unknown":
                target.first_name = rec.first_name
            if rec.last_name:
                target.last_name = rec.last_name
            if rec.nick_name:
                target.nick_name = rec.nick_name
        elif (not target.first_name or target.first_name == "Unknown") and rec.first_name and rec.first_name != "Unknown":
            target.first_name = rec.first_name

        target_has_rich_cloud = any(
            p in (target.links or {}) or p in (target.source_accounts or {})
            for p in ("google", "m365")
        )
        rec_is_rich_cloud = rec.provider in ("google", "m365")

        rec_company = str(getattr(rec, "company", None) or "").strip() or None
        target_company = str(getattr(target, "company", None) or "").strip() or None
        if rec_company:
            if not target_company or (not protect_identity_fields and (rec_is_rich_cloud or not target_has_rich_cloud)):
                target.company = rec_company
        elif target_company:
            target.company = target_company

        rec_title = str(getattr(rec, "title", None) or "").strip() or None
        target_title = str(getattr(target, "title", None) or "").strip() or None
        if rec_title:
            if not target_title or (not protect_identity_fields and (rec_is_rich_cloud or not target_has_rich_cloud)):
                target.title = rec_title
        elif target_title:
            target.title = target_title

        norm_target_notes = normalize_contact_notes(
            target.notes,
            company=getattr(target, "company", None),
            title=getattr(target, "title", None),
        )
        norm_rec_notes = normalize_contact_notes(
            rec.notes,
            company=rec_company,
            title=rec_title,
        )
        target.notes = norm_target_notes
        if norm_rec_notes and norm_rec_notes != norm_target_notes:
            if not protect_identity_fields or not norm_target_notes:
                target.notes = norm_rec_notes

        # Non-destructive email merge: never let an empty inbound email list clear existing emails,
        # and do not resurrect deleted emails/phones/addresses when local edits are newer than remote.
        if not protect_collections:
            if rec.emails:
                existing_emails = {normalize_email(str(e.email)) for e in target.emails}
                for e in rec.emails:
                    norm = normalize_email(str(e.email))
                    if norm and norm not in existing_emails:
                        target.emails.append(e)
                        existing_emails.add(norm)

            existing_phones = {normalize_phone_e164(p.number, p.country_code) for p in target.phones}
            for p in rec.phones:
                norm = normalize_phone_e164(p.number, p.country_code)
                if norm and norm not in existing_phones:
                    target.phones.append(p)
                    existing_phones.add(norm)

            existing_addrs = {
                (
                    (a.street or "").strip().lower(),
                    (a.city or "").strip().lower(),
                    (a.zip or "").strip().lower(),
                )
                for a in target.addresses
            }
            for a in rec.addresses:
                key = (
                    (a.street or "").strip().lower(),
                    (a.city or "").strip().lower(),
                    (a.zip or "").strip().lower(),
                )
                if any(key) and key not in existing_addrs:
                    target.addresses.append(a)
                    existing_addrs.add(key)

        if rec.raw_vcard:
            target.raw_vcard = rec.raw_vcard
        if rec.etag:
            target.etag = rec.etag
        if compute_contact_content_hash(target) != before_content_hash:
            target.last_modified = time.time()
        return target

    def _should_skip_macos_push(
        self,
        acc: AccountConfig,
        creds: Dict[str, Any],
        contact: CanonicalContact,
        existing_link: Optional[ProviderLink],
    ) -> bool:
        """Skip automatic iCloud -> macOS pushes only when a direct iCloud account is also enabled."""
        if acc.type != "macos":
            return False
        has_macos_rid = bool(
            (existing_link is not None and str(existing_link.remote_id or "").strip())
            or str(contact.source_accounts.get("macos") or "").strip()
        )
        if has_macos_rid:
            return False
        has_direct_icloud = any(
            a.enabled and str(a.type or "").strip().lower() == "icloud"
            for a in self.accounts.values()
        )
        if not has_direct_icloud:
            return False
        is_icloud_origin = bool(
            (contact.links.get("icloud") and str(contact.links["icloud"].remote_id or "").strip())
            or str(contact.source_accounts.get("icloud") or "").strip()
        )
        if not is_icloud_origin:
            return False
        allow_icloud_push = bool(
            getattr(acc, "push_icloud_contacts", False)
            or creds.get("push_icloud_contacts")
            or creds.get("sync_icloud_to_macos")
        )
        return not allow_icloud_push

    def enabled_provider_types(self) -> List[str]:
        """Return sorted unique provider types for enabled accounts."""
        return sorted(
            {
                str(a.type or "").strip().lower()
                for a in self.accounts.values()
                if a.enabled and str(a.type or "").strip()
            }
        )

    def active_push_accounts(self) -> List[AccountConfig]:
        """Return enabled accounts configured for outbound pushes (two_way, push_only, or push)."""
        return [
            acc
            for acc in self.accounts.values()
            if acc.enabled and acc.sync_direction in ("two_way", "push_only", "push")
        ]

    @staticmethod
    def _is_link_read_only(link: Optional[ProviderLink]) -> bool:
        """Return True if a provider link is marked read-only (e.g., CNErrorDomain Code=206)."""
        if link is None:
            return False
        if bool(getattr(link, "read_only", False)):
            return True
        reason = str(getattr(link, "read_only_reason", "") or "").strip().lower()
        return bool(reason and ("read_only" in reason or "code=206" in reason or "cnerrordomain" in reason))

    @staticmethod
    def _is_unlinked_create_queued(
        contact: CanonicalContact,
        provider_key: str,
        link_key: Optional[str] = None,
    ) -> bool:
        """Return True if an unlinked contact is a brand-new local card or queued for this provider."""
        if not contact.links:
            return True
        pkey = str(provider_key or "").strip().lower()
        lkey = str(link_key or pkey).strip().lower()
        create_set = {
            str(p).strip().lower()
            for p in (contact.create_in_providers or [])
            if str(p).strip()
        }
        return (lkey in create_set) or (pkey in create_set) or ("*" in create_set)

    def _contact_matches_account_scope(
        self,
        account: AccountConfig,
        contact: CanonicalContact,
        group_name_by_id: Optional[Dict[str, str]] = None,
    ) -> bool:
        """Return True if account profile (all/work/personal) and scoped_groups allow this contact."""
        acc_prof = str(getattr(account, "account_profile", "all") or "all").strip().lower()
        c_prof = str(getattr(contact, "profile", "shared") or "shared").strip().lower()
        if acc_prof == "work" and c_prof == "personal":
            return False
        if acc_prof == "personal" and c_prof == "work":
            return False

        raw_scope = [str(g).strip().lower() for g in (account.scoped_groups or []) if str(g).strip()]
        if not raw_scope:
            return True
        scope_set = set(raw_scope)
        name_map = group_name_by_id or {
            str(g.id).strip().lower(): str(g.name).strip().lower()
            for g in (getattr(self, "groups", None) or [])
            if getattr(g, "id", None) and getattr(g, "name", None)
        }
        for grp in (contact.groups or []):
            g_low = str(grp or "").strip().lower()
            if not g_low:
                continue
            if g_low in scope_set:
                return True
            mapped_name = name_map.get(g_low)
            if mapped_name and mapped_name in scope_set:
                return True
        for tag in (contact.tags or []):
            t_low = str(tag or "").strip().lower()
            if t_low and t_low in scope_set:
                return True
        return False

    def is_contact_unsynced(
        self,
        contact: CanonicalContact,
        push_accounts: Optional[List[AccountConfig]] = None,
    ) -> bool:
        """Return True if contact has local edits since last push or misses active push provider links."""
        accounts = push_accounts if push_accounts is not None else self.active_push_accounts()
        if not accounts:
            return False

        current_hash: Optional[str] = None
        contact_updated = contact.updated_at

        for acc in accounts:
            provider_key = str(acc.type or "").strip().lower()
            link_key = str(acc.id or acc.type or "").strip().lower()
            if not provider_key or not link_key:
                continue
            creds = self._credentials.get(acc.id, {})
            existing_link = contact.links.get(link_key)
            if self._should_skip_macos_push(acc, creds, contact, existing_link):
                continue
            if self._is_link_read_only(existing_link):
                continue
            if existing_link is None or not str(existing_link.remote_id or "").strip():
                if not self._contact_matches_account_scope(acc, contact):
                    continue
                if self._is_unlinked_create_queued(contact, provider_key, link_key=link_key):
                    return True
                continue
            link_pushed = (
                existing_link.last_pushed_at
                if existing_link.last_pushed_at is not None
                else contact.last_pushed_at
            )
            if contact_updated is not None and (
                link_pushed is None or contact_updated > link_pushed
            ):
                return True
            if current_hash is None:
                current_hash = compute_contact_hash(contact)
            avatar_in_sync = (not contact.avatar_hash) or (
                existing_link.last_synced_avatar_hash == contact.avatar_hash
                or existing_link.last_pushed_photo_hash == contact.avatar_hash
            )
            if existing_link.last_synced_hash != current_hash or not avatar_in_sync:
                return True
        return False

    def compute_pending_changes(self) -> Dict[str, Any]:
        """Compute total pending outbound mutations (unsynced contacts + pending tombstones)."""
        push_accounts = self.active_push_accounts()
        push_providers = sorted(
            {
                str(acc.type or "").strip().lower()
                for acc in push_accounts
                if str(acc.type or "").strip()
            }
        )
        push_provider_set = set(push_providers)
        push_account_keys = push_provider_set | {
            str(acc.id or acc.type or "").strip().lower()
            for acc in push_accounts
            if str(acc.id or acc.type or "").strip()
        }

        unsynced_contacts = (
            sum(1 for c in self.contacts if self.is_contact_unsynced(c, push_accounts=push_accounts))
            if push_accounts
            else 0
        )
        pending_deleted_contacts = (
            sum(
                1
                for t in self.deleted_contacts
                if any(
                    str(p or "").strip().lower() in push_account_keys
                    and not self._is_link_read_only((t.links or {}).get(str(p or "").strip().lower()))
                    for p in (t.provider_ids or {}).keys()
                )
            )
            if push_account_keys
            else 0
        )
        pending_deleted_groups = (
            sum(
                1
                for t in self.deleted_groups
                if any(
                    str(p or "").strip().lower() in push_provider_set
                    for p in (t.remote_ids or {}).keys()
                )
            )
            if push_provider_set
            else 0
        )
        return {
            "pending_changes": unsynced_contacts + pending_deleted_contacts + pending_deleted_groups,
            "unsynced_contacts": unsynced_contacts,
            "pending_deleted_contacts": pending_deleted_contacts,
            "pending_deleted_groups": pending_deleted_groups,
            "active_push_providers": push_providers,
            "last_synced": self.last_synced,
        }

    def compute_pending_details(self) -> Dict[str, Any]:
        """Return detailed pending outbound mutations for contacts and tombstones."""
        summary = self.compute_pending_changes()
        push_accounts = self.active_push_accounts()
        push_provider_set = {
            str(acc.type or "").strip().lower()
            for acc in push_accounts
            if str(acc.type or "").strip()
        }
        items: List[Dict[str, Any]] = []

        if push_accounts:
            for contact in self.contacts:
                current_hash: Optional[str] = None
                contact_updated = contact.updated_at
                display_name = contact_display_name(contact)
                for acc in push_accounts:
                    provider_key = str(acc.type or "").strip().lower()
                    link_key = str(acc.id or acc.type or "").strip().lower()
                    if not provider_key or not link_key:
                        continue
                    creds = self._credentials.get(acc.id, {})
                    existing_link = contact.links.get(link_key)
                    if self._should_skip_macos_push(acc, creds, contact, existing_link):
                        continue
                    if self._is_link_read_only(existing_link):
                        continue
                    if not self._contact_matches_account_scope(acc, contact):
                        continue
                    reason: Optional[str] = None
                    if existing_link is None or not str(existing_link.remote_id or "").strip():
                        if self._is_unlinked_create_queued(contact, provider_key, link_key=link_key):
                            reason = "New local contact"
                    else:
                        link_pushed = (
                            existing_link.last_pushed_at
                            if existing_link.last_pushed_at is not None
                            else contact.last_pushed_at
                        )
                        updated_after = contact_updated is not None and (
                            link_pushed is None or contact_updated > link_pushed
                        )
                        if current_hash is None:
                            current_hash = compute_contact_hash(contact)
                        hash_mismatch = existing_link.last_synced_hash != current_hash
                        avatar_dirty = bool(contact.avatar_hash) and (
                            existing_link.last_synced_avatar_hash != contact.avatar_hash
                        )
                        if avatar_dirty and not hash_mismatch and not updated_after:
                            reason = "Photo updated"
                        elif avatar_dirty and (hash_mismatch or updated_after):
                            reason = "Edited locally & photo updated"
                        elif updated_after or hash_mismatch:
                            reason = "Edited locally"
                    if reason:
                        items.append(
                            {
                                "contact_id": str(contact.id),
                                "name": display_name,
                                "provider": link_key,
                                "reason": reason,
                            }
                        )

        push_account_keys = push_provider_set | {
            str(acc.id or acc.type or "").strip().lower()
            for acc in push_accounts
            if str(acc.id or acc.type or "").strip()
        }
        if push_account_keys:
            for t in self.deleted_contacts:
                for p in (t.provider_ids or {}).keys():
                    pk = str(p or "").strip().lower()
                    if pk in push_account_keys and not self._is_link_read_only((t.links or {}).get(pk)):
                        items.append(
                            {
                                "contact_id": t.contact_id,
                                "name": t.display_name or t.contact_id[:8],
                                "provider": pk,
                                "reason": "Pending delete",
                            }
                        )
            for dg in self.deleted_groups:
                for p in (dg.remote_ids or {}).keys():
                    pk = str(p or "").strip().lower()
                    if pk in push_provider_set:
                        items.append(
                            {
                                "contact_id": dg.group_id,
                                "name": f"Group: {dg.name}",
                                "provider": pk,
                                "reason": "Pending delete",
                            }
                        )

        return {
            "total": int(summary["pending_changes"]),
            "items": items,
        }

    def _diagnose_pending_changes(
        self,
        account_reports: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Explain why contacts or tombstones remain in pending_changes after sync."""
        push_accounts = self.active_push_accounts()
        push_provider_set = {
            str(acc.type or "").strip().lower()
            for acc in push_accounts
            if str(acc.type or "").strip()
        }
        reason_counts: Dict[str, int] = {}
        contact_samples: List[Dict[str, Any]] = []
        deleted_contact_samples: List[Dict[str, Any]] = []
        deleted_group_samples: List[Dict[str, Any]] = []

        for contact in self.contacts:
            reasons: List[str] = []
            current_hash: Optional[str] = None
            contact_updated = contact.updated_at
            for acc in push_accounts:
                provider_key = str(acc.type or "").strip().lower()
                link_key = str(acc.id or acc.type or "").strip().lower()
                if not provider_key or not link_key:
                    continue
                creds = self._credentials.get(acc.id, {})
                existing_link = contact.links.get(link_key)
                if self._should_skip_macos_push(acc, creds, contact, existing_link):
                    continue
                if self._is_link_read_only(existing_link):
                    continue
                if not self._contact_matches_account_scope(acc, contact):
                    continue
                provider_err = (
                    (account_reports or {}).get(acc.id, {}).get("error")
                    if isinstance(account_reports, dict)
                    else None
                )
                err_suffix = f" ({provider_err})" if provider_err else ""
                if existing_link is None or not str(existing_link.remote_id or "").strip():
                    key = f"{provider_key}:missing_remote_link"
                    reasons.append(f"{key}{err_suffix}")
                    reason_counts[key] = reason_counts.get(key, 0) + 1
                    continue
                link_pushed = (
                    existing_link.last_pushed_at
                    if existing_link.last_pushed_at is not None
                    else contact.last_pushed_at
                )
                if contact_updated is not None and (
                    link_pushed is None or contact_updated > link_pushed
                ):
                    key = f"{provider_key}:updated_after_last_push"
                    reasons.append(f"{key}{err_suffix}")
                    reason_counts[key] = reason_counts.get(key, 0) + 1
                if current_hash is None:
                    current_hash = compute_contact_hash(contact)
                if existing_link.last_synced_hash != current_hash:
                    key = f"{provider_key}:content_hash_mismatch"
                    reasons.append(f"{key}{err_suffix}")
                    reason_counts[key] = reason_counts.get(key, 0) + 1
                if contact.avatar_hash and (
                    existing_link.last_synced_avatar_hash != contact.avatar_hash
                    and existing_link.last_pushed_photo_hash != contact.avatar_hash
                ):
                    key = f"{provider_key}:avatar_hash_mismatch"
                    reasons.append(f"{key}{err_suffix}")
                    reason_counts[key] = reason_counts.get(key, 0) + 1
            if reasons and len(contact_samples) < 20:
                contact_samples.append(
                    {
                        "id": str(contact.id),
                        "name": contact_display_name(contact),
                        "reasons": reasons,
                    }
                )

        for t in self.deleted_contacts:
            remaining = [
                str(p or "").strip().lower()
                for p in (t.provider_ids or {}).keys()
                if str(p or "").strip().lower() in push_provider_set
                and not self._is_link_read_only((t.links or {}).get(str(p or "").strip().lower()))
            ]
            if remaining:
                for p in remaining:
                    key = f"{p}:pending_contact_delete"
                    reason_counts[key] = reason_counts.get(key, 0) + 1
                if len(deleted_contact_samples) < 20:
                    deleted_contact_samples.append(
                        {
                            "contact_id": t.contact_id,
                            "name": t.display_name or t.contact_id[:8],
                            "providers": remaining,
                        }
                    )

        for dg in self.deleted_groups:
            remaining = [
                str(p or "").strip().lower()
                for p in (dg.remote_ids or {}).keys()
                if str(p or "").strip().lower() in push_provider_set
            ]
            if remaining:
                for p in remaining:
                    key = f"{p}:pending_group_delete"
                    reason_counts[key] = reason_counts.get(key, 0) + 1
                if len(deleted_group_samples) < 20:
                    deleted_group_samples.append(
                        {
                            "group_id": dg.group_id,
                            "name": dg.name,
                            "providers": remaining,
                            "remote_ids": {p: dg.remote_ids.get(p) for p in remaining},
                        }
                    )

        parts = [f"{k}={v}" for k, v in sorted(reason_counts.items())]
        return {
            "reason_counts": reason_counts,
            "summary_text": ", ".join(parts) if parts else "no specific provider reason identified",
            "unsynced_contact_samples": contact_samples,
            "pending_deleted_contact_samples": deleted_contact_samples,
            "pending_deleted_group_samples": deleted_group_samples,
        }

    def mark_contact_dirty(
        self,
        contact: CanonicalContact,
        providers: Optional[List[str]] = None,
        queue_create: bool = False,
    ) -> None:
        """Mark a contact dirty for specific providers (or its linked/enabled providers)."""
        targets: List[str] = []
        if providers is not None:
            targets = [str(p).strip().lower() for p in providers if str(p).strip()]
        else:
            linked = sorted(
                {
                    str(k).strip().lower()
                    for k in (set(contact.links.keys()) | set(contact.source_accounts.keys()))
                    if str(k).strip() and str(k).strip().lower() != "local"
                }
            )
            if linked and not queue_create:
                targets = linked
            else:
                enabled = self.enabled_provider_types()
                targets = enabled if enabled else ["*"]

        dirty = [str(p).strip().lower() for p in (contact.dirty_providers or []) if str(p).strip()]
        for t in targets:
            if t not in dirty:
                dirty.append(t)
        contact.dirty_providers = dirty

        if queue_create:
            creates = [
                str(p).strip().lower()
                for p in (contact.create_in_providers or [])
                if str(p).strip()
            ]
            for t in targets:
                if t not in creates:
                    creates.append(t)
            contact.create_in_providers = creates

    def _clear_dirty_provider(
        self,
        contact: CanonicalContact,
        provider_key: str,
        active_push_providers: Optional[List[str]] = None,
    ) -> None:
        pkey = str(provider_key or "").strip().lower()
        others = [
            p
            for p in self.enabled_provider_types()
            if p != pkey and p != "local"
        ]

        def _remove_one(items: List[str]) -> List[str]:
            norm = [str(x).strip().lower() for x in (items or []) if str(x).strip()]
            had_star = "*" in norm
            out = [x for x in norm if x not in (pkey, "*")]
            if had_star:
                for o in others:
                    if o not in out and o not in contact.links:
                        out.append(o)
            return out

        contact.dirty_providers = _remove_one(contact.dirty_providers)
        contact.create_in_providers = _remove_one(contact.create_in_providers)

    def _evaluate_push_eligibility(
        self,
        provider_key: str,
        contact: CanonicalContact,
        existing_link: Optional[ProviderLink],
        current_hash: str,
        active_push_providers: List[str],
    ) -> Tuple[bool, bool]:
        """Return (should_push, allow_create) using per-provider dirty tracking and echo suppression."""
        pkey = str(provider_key or "").strip().lower()
        dirty_set = {str(p).strip().lower() for p in (contact.dirty_providers or []) if str(p).strip()}
        create_set = {
            str(p).strip().lower() for p in (contact.create_in_providers or []) if str(p).strip()
        }
        is_dirty = (pkey in dirty_set) or ("*" in dirty_set)
        is_queued_create = (pkey in create_set) or ("*" in create_set)

        if not is_dirty and not is_queued_create:
            return False, False

        avatar_in_sync = (not contact.avatar_hash) or (
            existing_link is not None
            and existing_link.last_synced_avatar_hash == contact.avatar_hash
        )
        if existing_link and existing_link.last_synced_hash == current_hash and avatar_in_sync:
            self._clear_dirty_provider(contact, pkey, active_push_providers)
            return False, False

        if existing_link is None:
            # Never auto-create unlinked contacts unless explicitly queued to be created.
            return is_queued_create, is_queued_create

        return True, is_queued_create

    @staticmethod
    def _normalize_remote_id(provider_key: str, remote_id: Optional[str]) -> str:
        cleaned = str(remote_id or "").strip()
        if not cleaned:
            return ""
        if str(provider_key or "").strip().lower() == "google":
            return normalize_google_resource_name(cleaned)
        return cleaned

    def queue_contact_deletion(
        self, contact: CanonicalContact
    ) -> Optional[DeletedContactTombstone]:
        """Record a deletion tombstone preserving all linked (provider, remote_id) pairs."""
        provider_ids: Dict[str, str] = {}
        links: Dict[str, ProviderLink] = {}
        valid_providers = {"macos", "icloud", "google", "m365"}

        for p_key, link in (contact.links or {}).items():
            pkey = str(p_key or "").strip().lower()
            if not pkey or pkey == "local":
                continue
            rid = self._normalize_remote_id(pkey, link.remote_id)
            if not rid:
                continue
            provider_ids[pkey] = rid
            links[pkey] = link.model_copy(update={"remote_id": rid})

        for p_key, raw_rid in (contact.source_accounts or {}).items():
            pkey = str(p_key or "").strip().lower()
            if not pkey or pkey == "local" or pkey in provider_ids:
                continue
            rid = self._normalize_remote_id(pkey, raw_rid)
            if not rid:
                continue
            provider_ids[pkey] = rid
            if pkey in valid_providers:
                links[pkey] = ProviderLink(
                    provider=pkey,  # type: ignore[arg-type]
                    remote_id=rid,
                )

        emails = [str(e.email).strip().lower() for e in (contact.emails or []) if getattr(e, "email", None)]
        phones = [str(p.number).strip() for p in (contact.phones or []) if getattr(p, "number", None)]
        first_name = (contact.first_name or "").strip() or None
        last_name = (contact.last_name or "").strip() or None
        has_m365 = any(a.enabled and str(a.type).lower() == "m365" for a in self.accounts.values())

        if not provider_ids and not (emails or phones or first_name or last_name or contact.company):
            return None

        now_iso = datetime.datetime.now(tz=datetime.timezone.utc).isoformat()
        cid_str = str(contact.id)
        display_name = contact_display_name(contact)

        for existing in self.deleted_contacts:
            if existing.contact_id == cid_str:
                for pkey, rid in provider_ids.items():
                    if pkey not in existing.deleted_provider_ids:
                        existing.provider_ids[pkey] = rid
                        if pkey in links:
                            existing.links[pkey] = links[pkey]
                if emails and not existing.emails:
                    existing.emails = emails
                if phones and not existing.phones:
                    existing.phones = phones
                if first_name and not existing.first_name:
                    existing.first_name = first_name
                if last_name and not existing.last_name:
                    existing.last_name = last_name
                existing.deleted_at = now_iso
                if display_name and not existing.display_name:
                    existing.display_name = display_name
                return existing

        tombstone = DeletedContactTombstone(
            contact_id=cid_str,
            display_name=display_name,
            first_name=first_name,
            last_name=last_name,
            company=contact.company,
            emails=emails,
            phones=phones,
            provider_ids=provider_ids,
            links=links,
            deleted_provider_ids={},
            deleted_at=now_iso,
            snapshot=contact.model_dump(mode="json"),
        )
        self.deleted_contacts.append(tombstone)
        return tombstone

    TRASH_RETENTION_DAYS = 90

    @staticmethod
    def _parse_tombstone_age_days(deleted_at: str) -> int:
        try:
            dt = datetime.datetime.fromisoformat(str(deleted_at).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            delta = datetime.datetime.now(tz=datetime.timezone.utc) - dt
            return max(0, int(delta.total_seconds() // 86400))
        except Exception:
            return 0

    def prune_expired_trash(self) -> int:
        """Remove expired (>90 days) tombstones that have no pending remote deletions."""
        kept: List[DeletedContactTombstone] = []
        pruned = 0
        for t in self.deleted_contacts:
            age = self._parse_tombstone_age_days(t.deleted_at)
            if age > self.TRASH_RETENTION_DAYS and not t.provider_ids:
                pruned += 1
            else:
                kept.append(t)
        if pruned > 0:
            self.deleted_contacts = kept
        return pruned

    def list_trash(self) -> List[Dict[str, Any]]:
        """Return recoverable trashed contacts within the 90-day retention window, newest first."""
        self.prune_expired_trash()
        items: List[Dict[str, Any]] = []
        for t in self.deleted_contacts:
            age = self._parse_tombstone_age_days(t.deleted_at)
            if age > self.TRASH_RETENTION_DAYS:
                continue
            items.append({
                "contact_id": t.contact_id,
                "display_name": t.display_name or f"{t.first_name or ''} {t.last_name or ''}".strip() or "Unnamed Contact",
                "first_name": t.first_name or "",
                "last_name": t.last_name or "",
                "company": t.company,
                "emails": list(t.emails or []),
                "phones": list(t.phones or []),
                "deleted_at": t.deleted_at,
                "days_remaining": max(0, self.TRASH_RETENTION_DAYS - age),
            })
        items.sort(key=lambda x: str(x.get("deleted_at") or ""), reverse=True)
        return items

    def restore_from_trash(self, contact_id: str) -> Optional[CanonicalContact]:
        """Restore a deleted contact from 90-day Trash back into the hub and queue outbound re-sync."""
        target_id = str(contact_id or "").strip()
        idx = next((i for i, t in enumerate(self.deleted_contacts) if t.contact_id == target_id), None)
        if idx is None:
            return None
        tombstone = self.deleted_contacts.pop(idx)

        if isinstance(tombstone.snapshot, dict):
            restored = CanonicalContact.model_validate(tombstone.snapshot)
        else:
            restored = CanonicalContact(
                id=uuid.UUID(tombstone.contact_id) if len(tombstone.contact_id) == 36 else uuid.uuid4(),
                first_name=tombstone.first_name or "Unknown",
                last_name=tombstone.last_name or "",
                company=tombstone.company,
                emails=[EmailEntry(label="Other", email=e) for e in (tombstone.emails or [])],
                phones=[PhoneEntry(label="Mobile", number=p) for p in (tombstone.phones or [])],
            )

        # Clear links that were already deleted remotely so Sync re-creates them cleanly.
        for pkey in (tombstone.deleted_provider_ids or {}).keys():
            restored.links.pop(pkey, None)
            restored.source_accounts.pop(pkey, None)

        now_ts = datetime.datetime.now(tz=datetime.timezone.utc).timestamp()
        restored.updated_at = now_ts
        restored.last_modified = now_ts
        push_targets = [
            str(acc.type or "").strip().lower()
            for acc in self.active_push_accounts()
            if self._contact_matches_account_scope(acc, restored)
        ]
        if push_targets:
            self.mark_contact_dirty(restored, providers=push_targets, queue_create=True)

        self.contacts.insert(0, restored)
        return restored

    def purge_trash(self, contact_id: Optional[str] = None) -> int:
        """Permanently delete one or all items from local Trash."""
        if contact_id is None:
            count = len(self.deleted_contacts)
            self.deleted_contacts = []
            return count
        target_id = str(contact_id).strip()
        before = len(self.deleted_contacts)
        self.deleted_contacts = [t for t in self.deleted_contacts if t.contact_id != target_id]
        return before - len(self.deleted_contacts)

    def queue_duplicate_remote_deletions(
        self,
        merged: CanonicalContact,
        dropped_members: Iterable[CanonicalContact],
    ) -> int:
        """Queue remote deletion tombstones for secondary remote_ids dropped during a merge."""
        queued = 0
        for other in dropped_members:
            if str(other.id) == str(merged.id):
                continue
            dup_links: Dict[str, ProviderLink] = {}
            dup_sources: Dict[str, str] = {}

            for prov, link in (other.links or {}).items():
                pkey = str(prov or "").strip().lower()
                rid = self._normalize_remote_id(pkey, link.remote_id)
                if not pkey or not rid:
                    continue
                kept_link = merged.links.get(prov) or merged.links.get(pkey)
                kept_rid = self._normalize_remote_id(pkey, kept_link.remote_id if kept_link else merged.source_accounts.get(prov))
                if kept_rid and rid != kept_rid:
                    dup_links[pkey] = link.model_copy(deep=True)
                    dup_sources[pkey] = link.remote_id

            for prov, raw_rid in (other.source_accounts or {}).items():
                pkey = str(prov or "").strip().lower()
                rid = self._normalize_remote_id(pkey, raw_rid)
                if not pkey or not rid or pkey in dup_sources:
                    continue
                kept_link = merged.links.get(prov) or merged.links.get(pkey)
                kept_rid = self._normalize_remote_id(pkey, kept_link.remote_id if kept_link else merged.source_accounts.get(prov))
                if kept_rid and rid != kept_rid:
                    dup_sources[pkey] = raw_rid

            if dup_links or dup_sources:
                stub = other.model_copy(deep=True)
                stub.links = dup_links
                stub.source_accounts = dup_sources
                if self.queue_contact_deletion(stub) is not None:
                    queued += 1
        return queued

    def delete_contacts(self, contact_ids: Iterable[Any]) -> int:
        """Delete local contacts and queue deletion tombstones for all linked remote records."""
        target_ids: Set[str] = {str(cid) for cid in contact_ids if cid is not None}
        if not target_ids:
            return 0
        remaining: List[CanonicalContact] = []
        deleted_count = 0
        for contact in self.contacts:
            if str(contact.id) in target_ids:
                self.queue_contact_deletion(contact)
                deleted_count += 1
            else:
                remaining.append(contact)
        self.contacts = remaining
        if deleted_count > 0:
            deleted_uuid_strs = {str(cid) for cid in target_ids}
            for grp in self.groups:
                if grp.members:
                    grp.members = [mid for mid in grp.members if str(mid) not in deleted_uuid_strs]
        return deleted_count

    def is_remote_id_tombstoned(self, provider_key: str, remote_id: Optional[str]) -> bool:
        """Return True if (provider_key, remote_id) has been locally deleted and must not resurrect."""
        pkey = str(provider_key or "").strip().lower()
        rid = self._normalize_remote_id(pkey, remote_id)
        if not pkey or not rid:
            return False
        for tombstone in self.deleted_contacts:
            pending_rid = self._normalize_remote_id(pkey, tombstone.provider_ids.get(pkey))
            if pending_rid and pending_rid == rid:
                return True
            done_rid = self._normalize_remote_id(pkey, tombstone.deleted_provider_ids.get(pkey))
            if done_rid and done_rid == rid:
                return True
        return False

    @staticmethod
    def _clear_tombstone_provider(
        tombstone: DeletedContactTombstone, provider_key: str
    ) -> Optional[str]:
        pkey = str(provider_key or "").strip().lower()
        rid = tombstone.provider_ids.pop(pkey, None)
        tombstone.links.pop(pkey, None)
        if rid:
            tombstone.deleted_provider_ids[pkey] = rid
        return rid

    def _mark_remote_deleted_in_tombstones(
        self, provider_key: str, remote_id: Optional[str]
    ) -> bool:
        pkey = str(provider_key or "").strip().lower()
        rid = self._normalize_remote_id(pkey, remote_id)
        if not pkey or not rid:
            return False
        cleared = False
        for tombstone in self.deleted_contacts:
            pending_rid = self._normalize_remote_id(pkey, tombstone.provider_ids.get(pkey))
            if pending_rid and pending_rid == rid:
                self._clear_tombstone_provider(tombstone, pkey)
                cleared = True
        return cleared

    def _prune_completed_tombstones(self, retention_days: int = 90) -> None:
        """Drop fully-cleared tombstones older than retention_days while keeping pending ones."""
        cutoff = datetime.datetime.now(tz=datetime.timezone.utc) - datetime.timedelta(
            days=retention_days
        )
        kept: List[DeletedContactTombstone] = []
        for tombstone in self.deleted_contacts:
            if tombstone.provider_ids:
                kept.append(tombstone)
                continue
            try:
                ts = datetime.datetime.fromisoformat(tombstone.deleted_at.replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=datetime.timezone.utc)
                if ts >= cutoff:
                    kept.append(tombstone)
            except Exception:
                kept.append(tombstone)
        self.deleted_contacts = kept

    def queue_group_deletion(self, group: ContactGroup) -> DeletedGroupTombstone:
        """Record a DeletedGroupTombstone so remote providers delete the group on sync."""
        remote_ids: Dict[str, str] = {}
        for k, v in (group.remote_ids or {}).items():
            clean_k = str(k or "").strip().lower()
            clean_v = str(v or "").strip()
            if clean_k and clean_v:
                remote_ids[clean_k] = clean_v
        if group.remote_id and group.provider in ("macos", "icloud", "google", "m365"):
            remote_ids.setdefault(group.provider, str(group.remote_id).strip())
        # Ensure Outlook categories also track the deleted group name for cleanup.
        clean_name = (group.name or "").strip()
        if clean_name and group.provider in ("all", "m365", "local"):
            remote_ids.setdefault("m365", clean_name)

        gid_str = str(group.id)
        existing = next((t for t in self.deleted_groups if t.group_id == gid_str), None)
        now_iso = datetime.datetime.now(tz=datetime.timezone.utc).isoformat()
        if existing is not None:
            for k, v in remote_ids.items():
                if k not in existing.deleted_provider_ids:
                    existing.remote_ids[k] = v
            existing.name = clean_name or existing.name
            existing.deleted_at = now_iso
            return existing

        tombstone = DeletedGroupTombstone(
            group_id=gid_str,
            name=clean_name or "Untitled Group",
            origin=group.origin,
            provider=group.provider,
            remote_ids=remote_ids,
            deleted_provider_ids={},
            deleted_at=now_iso,
        )
        self.deleted_groups.append(tombstone)
        return tombstone

    def _clear_group_tombstone_provider(
        self, tombstone: DeletedGroupTombstone, provider: str
    ) -> None:
        pkey = str(provider or "").strip().lower()
        if not pkey:
            return
        cleared_val = tombstone.remote_ids.pop(pkey, None)
        tombstone.deleted_provider_ids[pkey] = cleared_val or tombstone.name

    def _prune_completed_group_tombstones(self, retention_days: int = 30) -> None:
        """Drop fully-cleared group tombstones older than retention_days while keeping pending ones."""
        cutoff = datetime.datetime.now(tz=datetime.timezone.utc) - datetime.timedelta(
            days=retention_days
        )
        kept: List[DeletedGroupTombstone] = []
        for tombstone in self.deleted_groups:
            if tombstone.remote_ids:
                kept.append(tombstone)
                continue
            try:
                ts = datetime.datetime.fromisoformat(tombstone.deleted_at.replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=datetime.timezone.utc)
                if ts >= cutoff:
                    kept.append(tombstone)
            except Exception:
                kept.append(tombstone)
        self.deleted_groups = kept

    def is_group_tombstoned(self, provider: str, identifier_or_name: str) -> bool:
        """Check whether a provider group ID or name has been deleted locally."""
        pkey = str(provider or "").strip().lower()
        needle = str(identifier_or_name or "").strip().lower()
        if not needle:
            return False
        for tombstone in self.deleted_groups:
            rid = str(
                tombstone.remote_ids.get(pkey)
                or tombstone.deleted_provider_ids.get(pkey)
                or ""
            ).strip().lower()
            if rid and rid == needle:
                return True
            if (tombstone.name or "").strip().lower() == needle:
                if tombstone.provider in ("all", "local", pkey):
                    return True
        return False

    def prune_unused_local_groups(self) -> List[ContactGroup]:
        """Remove 0-member local groups (origin=='local') and queue tombstones so they do not linger in the cloud."""
        valid_contact_ids = {c.id for c in self.contacts}
        members_by_group: Dict[uuid.UUID, Set[uuid.UUID]] = {g.id: set() for g in self.groups}
        for c in self.contacts:
            for gid in c.groups or []:
                if gid in members_by_group:
                    members_by_group[gid].add(c.id)
        for g in self.groups:
            for mid in g.members or []:
                if mid in valid_contact_ids:
                    members_by_group[g.id].add(mid)

        kept: List[ContactGroup] = []
        pruned: List[ContactGroup] = []
        for g in self.groups:
            active_members = sorted(members_by_group.get(g.id, set()), key=str)
            g.members = active_members
            if len(active_members) == 0 and g.origin == "local":
                pruned.append(g)
                self.queue_group_deletion(g)
            else:
                kept.append(g)

        if pruned:
            self.groups[:] = kept
            log_event(
                "INFO",
                "local",
                "group",
                f"Pruned {len(pruned)} unused empty local group(s): {', '.join(g.name for g in pruned[:10])}",
                details={"pruned_groups": [g.name for g in pruned]},
                category="sync",
            )
        return pruned

    def _merge_pulled_groups(
        self,
        provider: str,
        pulled_groups: List[Dict[str, Any]],
    ) -> int:
        """Merge pulled provider groups (including empty writable macOS/iCloud groups) into `self.groups`."""
        if not pulled_groups:
            return 0

        contact_by_remote: Dict[str, CanonicalContact] = {}
        for contact in self.contacts:
            link = contact.links.get(provider)
            rid = (link.remote_id if link else None) or contact.source_accounts.get(provider)
            clean_rid = str(rid or "").strip()
            if clean_rid:
                contact_by_remote[clean_rid] = contact
                if provider == "google":
                    norm_g = normalize_google_resource_name(clean_rid)
                    if norm_g:
                        contact_by_remote[norm_g] = contact
                        if norm_g.startswith("people/"):
                            contact_by_remote[norm_g[len("people/"):]] = contact

        by_remote_id: Dict[str, ContactGroup] = {}
        by_name: Dict[str, ContactGroup] = {}
        for grp in self.groups:
            existing_rid = str((grp.remote_ids or {}).get(provider) or "").strip()
            if not existing_rid and grp.provider == provider and grp.remote_id:
                existing_rid = str(grp.remote_id).strip()
            if existing_rid:
                by_remote_id[existing_rid] = grp
            name_key = (grp.name or "").strip().lower()
            if name_key and name_key not in by_name:
                by_name[name_key] = grp

        merged_count = 0
        for item in pulled_groups:
            if not isinstance(item, dict):
                continue
            remote_id = str(item.get("remote_id") or "").strip()
            name = str(item.get("name") or "").strip()
            if not remote_id or not name:
                continue
            if self.is_group_tombstoned(provider, remote_id) or self.is_group_tombstoned(provider, name):
                continue

            member_uuids: List[uuid.UUID] = []
            seen_mids: Set[uuid.UUID] = set()
            for raw_mrid in item.get("member_remote_ids") or []:
                mrid = str(raw_mrid or "").strip()
                matched_c = contact_by_remote.get(mrid)
                if matched_c is not None and matched_c.id not in seen_mids:
                    seen_mids.add(matched_c.id)
                    member_uuids.append(matched_c.id)

            target = by_remote_id.get(remote_id) or by_name.get(name.lower())
            if target is None:
                target = ContactGroup(
                    id=uuid.uuid5(uuid.NAMESPACE_DNS, f"{provider}-group:{remote_id}"),
                    name=name,
                    origin="sync",
                    provider=provider,
                    remote_id=remote_id,
                    remote_ids={provider: remote_id},
                    members=list(member_uuids),
                )
                self.groups.append(target)
                by_remote_id[remote_id] = target
                by_name[name.lower()] = target
            else:
                target.origin = "sync"
                if target.remote_ids is None:
                    target.remote_ids = {}
                target.remote_ids[provider] = remote_id
                if target.provider == provider or not target.remote_id:
                    target.remote_id = remote_id
                existing_members = set(target.members or [])
                for mid in member_uuids:
                    if mid not in existing_members:
                        target.members.append(mid)
                        existing_members.add(mid)
                by_remote_id[remote_id] = target

            contact_by_id = {c.id: c for c in self.contacts}
            for mid in member_uuids:
                c_match = contact_by_id.get(mid)
                if c_match is not None and target.id not in (c_match.groups or []):
                    c_match.groups.append(target.id)

            merged_count += 1

        return merged_count

    def _count_deletable_contacts(
        self, pull_results: Dict[str, PullResult], explicit_planned_deletions: int
    ) -> int:
        deletable_ids = set()
        for provider_id, result in pull_results.items():
            for remote_id in result.deleted_remote_ids:
                for contact in self.contacts:
                    link = contact.links.get(provider_id)
                    matches = (link and link.remote_id == remote_id) or (
                        contact.source_accounts.get(provider_id) == remote_id
                    )
                    if matches and not contact.pinned:
                        other_links = [k for k in contact.links.keys() if k != provider_id]
                        if not other_links:
                            deletable_ids.add(contact.id)
        return max(len(deletable_ids), explicit_planned_deletions)

    async def sync(
        self,
        force: bool = False,
        planned_deletions: int = 0,
        provider_filter: Optional[str] = None,
        manual: bool = False,
        pull_only_reconcile: bool = False,
    ) -> Dict[str, Any]:
        """Run a full hub-and-spoke sync cycle across all enabled accounts."""
        async with self._get_sync_lock():
            return await self._sync_impl(
                force=force,
                planned_deletions=planned_deletions,
                provider_filter=provider_filter,
                manual=manual,
                pull_only_reconcile=pull_only_reconcile,
            )

    async def _sync_impl(
        self,
        force: bool = False,
        planned_deletions: int = 0,
        provider_filter: Optional[str] = None,
        manual: bool = False,
        pull_only_reconcile: bool = False,
    ) -> Dict[str, Any]:
        active_accounts = [
            acc
            for acc in self.accounts.values()
            if acc.enabled and (provider_filter is None or acc.id == provider_filter)
        ]

        log_event(
            "INFO",
            provider_filter or "system",
            "sync_start",
            f"Starting sync for {provider_filter or 'all accounts'} ({len(active_accounts)} active)",
            details={"active_accounts": [a.id for a in active_accounts], "force": force},
        )

        # Phase 1: Pull deltas for two_way and pull_only accounts (skip push_only)
        pull_results: Dict[str, PullResult] = {}
        account_reports: Dict[str, Dict[str, Any]] = {}

        # Purge any legacy 'Unknown <GroupName>' placeholder contacts before syncing.
        self._purge_unknown_group_placeholder_contacts()

        # Reset per-cycle Google photo upload rate-limit state.
        google_adapter = self.adapters.get("google")
        reset_photo_fn: Any = getattr(google_adapter, "reset_photo_upload_cycle", None)
        if callable(reset_photo_fn):
            reset_photo_fn()

        # Pre-pull: Process pending deleted_groups tombstones BEFORE pull merges remote groups,
        # so deleted groups (e.g. 'videochat') are deleted from macOS/Google/M365 first and never re-imported.
        pre_group_deleted: Dict[str, int] = {}
        if self.deleted_groups:
            pre_tombstone_cleared: Dict[str, Set[str]] = {}
            for acc in active_accounts:
                if _normalize_sync_mode(acc.sync_direction) == "pull":
                    continue
                adapter = self.adapters.get(acc.type) or self.adapters.get(acc.id)
                pre_sync_groups_fn: Optional[Callable[..., Any]] = getattr(adapter, "sync_groups", None)
                if adapter is None or pre_sync_groups_fn is None:
                    continue
                creds = self._credentials.get(acc.id, {})
                if not creds and acc.type != "macos":
                    continue
                if acc.type in {"google", "m365"}:
                    try:
                        creds = await self.ensure_fresh_credentials(acc.id)
                    except Exception:
                        continue
                pre_creds: Dict[str, Any] = dict(creds) if isinstance(creds, dict) else {}
                if acc.type == "macos":
                    enabled_direct = sorted(
                        {
                            a.type.lower()
                            for a in self.accounts.values()
                            if a.enabled and a.type.lower() in {"icloud", "google", "m365"}
                        }
                    )
                    if enabled_direct:
                        pre_creds["skip_providers"] = enabled_direct
                try:
                    if acc.type == "macos":
                        pre_summary = await pre_sync_groups_fn(
                            groups=[],
                            contacts=[],
                            deleted_groups=list(self.deleted_groups),
                            credentials=pre_creds,
                        )
                    elif acc.type == "m365":
                        pre_summary = await pre_sync_groups_fn(
                            credentials=pre_creds,
                            groups=list(self.groups),
                            contacts=list(self.contacts),
                            deleted_groups=list(self.deleted_groups),
                        )
                    else:
                        pre_summary = await pre_sync_groups_fn(
                            credentials=pre_creds,
                            groups=[],
                            contacts=[],
                            deleted_groups=list(self.deleted_groups),
                        )
                    if isinstance(pre_summary, dict):
                        pre_del_count = int(pre_summary.get("deleted", 0))
                        if pre_del_count > 0:
                            pre_group_deleted[acc.id] = pre_group_deleted.get(acc.id, 0) + pre_del_count
                        for cleared_gid in pre_summary.get("cleared_tombstone_ids") or []:
                            pre_tombstone_cleared.setdefault(str(cleared_gid), set()).add(acc.type)
                        pre_errs = pre_summary.get("errors") or []
                        if pre_errs:
                            log_event(
                                "WARN",
                                acc.type,
                                "group",
                                f"Pre-pull group deletion had {len(pre_errs)} error(s) for {acc.id}: {pre_errs[0]}",
                                details={"deleted": pre_del_count, "errors": pre_errs[:10]},
                                category="sync",
                            )
                except Exception as exc:
                    log_event(
                        "WARN",
                        acc.type,
                        "group",
                        f"Pre-pull group deletion sync warning for {acc.id}: {exc}",
                        category="sync",
                    )
            if pre_tombstone_cleared:
                for dg in self.deleted_groups:
                    for cleared_prov in pre_tombstone_cleared.get(dg.group_id, set()):
                        self._clear_group_tombstone_provider(dg, cleared_prov)

        for acc in active_accounts:
            account_reports[acc.id] = {
                "sync_direction": acc.sync_direction,
                "pulled": 0,
                "pushed": 0,
                "conflicts": 0,
                "deleted": 0,
                "error": None,
            }
            if _normalize_sync_mode(acc.sync_direction) == "push":
                continue

            adapter = self.adapters.get(acc.type) or self.adapters.get(acc.id)
            if adapter is None:
                msg = f"No sync adapter registered for provider '{acc.type}'"
                acc.last_error = msg
                account_reports[acc.id]["error"] = msg
                log_event("ERROR", acc.type, "pull", msg)
                continue

            creds = self._credentials.get(acc.id, {})
            if not creds and acc.type != "macos":
                msg = f"Credentials not loaded in memory for '{acc.id}'; reconnect account before syncing"
                acc.last_error = msg
                account_reports[acc.id]["error"] = msg
                log_event("WARN", acc.type, "pull", msg)
                continue

            if acc.type in {"google", "m365"}:
                try:
                    creds = await self.ensure_fresh_credentials(acc.id)
                except Exception as exc:
                    msg = str(exc)
                    acc.last_error = msg
                    account_reports[acc.id]["error"] = msg
                    log_event("ERROR", acc.type, "pull", f"Token refresh failed for {acc.id}: {msg}")
                    continue

            pull_creds: Dict[str, Any] = dict(creds) if isinstance(creds, dict) else {}
            pull_creds["sync_direction"] = acc.sync_direction
            pull_creds["sync_mode"] = _normalize_sync_mode(acc.sync_direction)
            pull_creds["force"] = bool(force)
            pull_creds["manual_sync"] = bool(manual)
            pull_creds["_contacts"] = list(self.contacts)
            pull_creds["_groups"] = list(self.groups)
            if acc.type == "macos":
                enabled_direct = {
                    a.type.lower()
                    for a in self.accounts.values()
                    if a.enabled and a.type.lower() in {"icloud", "google", "m365"}
                }
                existing_skip = {
                    str(p).strip().lower()
                    for p in (pull_creds.get("skip_providers") or [])
                    if str(p).strip()
                }
                combined_skip = sorted(existing_skip | enabled_direct)
                if combined_skip:
                    pull_creds["skip_providers"] = combined_skip

            try:
                pull_results[acc.id] = await adapter.pull(pull_creds, self.sync_tokens.get(acc.id))
                if acc.id in self._credentials and _sync_rotated_token_fields(
                    self._credentials[acc.id], pull_creds
                ):
                    self._notify_credentials_changed()
            except Exception as exc:
                msg = str(exc)
                acc.last_error = msg
                account_reports[acc.id]["error"] = msg
                log_event("ERROR", acc.type, "pull", f"Pull failed for {acc.id}: {msg}")

        # Guard against mass deletion before mutating hub state
        total_planned_deletions = self._count_deletable_contacts(pull_results, planned_deletions)
        if total_planned_deletions > MASS_DELETE_THRESHOLD and not force:
            log_event(
                "WARN",
                provider_filter or "system",
                "conflict",
                f"Mass-deletion guard blocked sync ({total_planned_deletions} > {MASS_DELETE_THRESHOLD})",
            )
            raise MassDeletionBlockedError(total_planned_deletions, MASS_DELETE_THRESHOLD)

        # Always write a timestamped .vcf snapshot before applying sync mutations
        backup_path = self.deduplicator.export_vcf_snapshot(self.contacts)

        total_pulled = 0
        total_pushed = 0
        total_conflicts = 0
        total_deleted = 0
        all_sync_contacts: List[Dict[str, str]] = []
        all_sync_changes: List[Dict[str, Any]] = []

        # Phase 2: Apply inbound pulls into the canonical hub (two_way & pull_only)
        pass_name_winners: Dict[str, Tuple[int, Optional[float], str]] = {}
        phase2_lookup_index = self._build_contact_lookup_index()
        for acc in active_accounts:
            if _normalize_sync_mode(acc.sync_direction) == "push" or acc.id not in pull_results:
                continue

            result = pull_results[acc.id]
            provider_key: ProviderType = acc.type  # type: ignore[assignment]
            link_key = str(acc.id or acc.type or "").strip().lower()
            report = account_reports[acc.id]
            pulled_contacts: List[Dict[str, str]] = []
            pull_field_changes: List[Dict[str, Any]] = []

            # Process remote tombstones
            for remote_id in result.deleted_remote_ids:
                self._mark_remote_deleted_in_tombstones(link_key, remote_id)
                remaining: List[CanonicalContact] = []
                for contact in self.contacts:
                    link = contact.links.get(link_key)
                    matches = (link and link.remote_id == remote_id) or (
                        contact.source_accounts.get(link_key) == remote_id
                    )
                    if not matches:
                        remaining.append(contact)
                        continue
                    contact.links.pop(link_key, None)
                    contact.source_accounts.pop(link_key, None)
                    if contact.pinned or contact.links:
                        remaining.append(contact)
                    else:
                        report["deleted"] += 1
                        total_deleted += 1
                self.contacts = remaining

            # Process active inbound records with echo suppression
            if provider_key == "google" and getattr(result, "consolidated_google_winners", None):
                relink_contacts_to_consolidated_google_winners(
                    self.contacts, result.consolidated_google_winners
                )

            for rec in result.records:
                if rec.deleted:
                    continue
                if self.is_remote_id_tombstoned(link_key, rec.remote_id) or (
                    link_key != provider_key and self.is_remote_id_tombstoned(provider_key, rec.remote_id)
                ):
                    continue
                candidate = self._record_to_canonical(rec)
                remote_hash = compute_contact_hash(candidate)
                remote_content_hash = compute_contact_content_hash(candidate)
                matched = self._find_matching_contact(
                    rec, link_key=link_key, lookup_index=phase2_lookup_index
                )

                if matched is not None:
                    existing_link = matched.links.get(link_key)
                    existing_meta = (
                        existing_link.metadata
                        if (existing_link and isinstance(existing_link.metadata, dict))
                        else {}
                    )
                    existing_etag = str(existing_link.etag or "").strip() if existing_link else ""
                    rec_etag = str(rec.etag or "").strip()
                    etag_matches = bool(
                        existing_link
                        and existing_etag
                        and rec_etag
                        and existing_etag == rec_etag
                        and existing_link.last_synced_hash
                    )
                    prev_remote_hash = str(existing_meta.get("last_synced_remote_hash") or "").strip()
                    prev_remote_av = str(existing_meta.get("last_synced_remote_avatar_hash") or "").strip()
                    rec_av = str(rec.avatar_hash or "").strip()
                    remote_avatar_unchanged = (
                        (not rec_av)
                        or (bool(prev_remote_av) and rec_av == prev_remote_av)
                        or (existing_link is not None and rec_av == existing_link.last_synced_avatar_hash)
                        or (rec_av == (matched.avatar_hash or ""))
                    )
                    remote_hash_matches = bool(
                        existing_link and existing_link.last_synced_hash == remote_hash
                    )
                    remote_content_matches = bool(
                        existing_link
                        and prev_remote_hash
                        and prev_remote_hash == remote_content_hash
                        and remote_avatar_unchanged
                    )
                    hub_content_matches = bool(
                        existing_link
                        and not prev_remote_hash
                        and compute_contact_content_hash(matched) == remote_content_hash
                        and remote_avatar_unchanged
                    )
                    cid_key = str(matched.id)
                    incoming_prio = _provider_sync_priority(provider_key)

                    if existing_link and (
                        etag_matches
                        or remote_hash_matches
                        or remote_content_matches
                        or hub_content_matches
                    ):
                        # 3-way baseline gate: remote etag or normalized content_hash unchanged; skip merge.
                        if existing_link.metadata is None:
                            existing_link.metadata = {}
                        if rec.etag:
                            existing_link.etag = rec.etag
                            existing_link.metadata["etag"] = rec.etag
                        existing_link.metadata["last_synced_remote_hash"] = remote_content_hash
                        if rec.avatar_hash:
                            existing_link.metadata["last_synced_remote_avatar_hash"] = rec.avatar_hash
                        if rec.raw_vcard:
                            existing_link.raw_vcard = rec.raw_vcard
                        if (
                            matched.avatar_hash
                            and not rec.avatar_bytes
                            and not etag_matches
                            and existing_link.last_pushed_photo_hash != matched.avatar_hash
                        ):
                            existing_link.last_synced_avatar_hash = None
                        elif (
                            provider_key == "google"
                            and matched.avatar_hash
                            and rec.avatar_bytes
                            and (matched.avatar_source or "").strip().lower() != "google"
                            and existing_link.last_synced_avatar_hash != matched.avatar_hash
                        ):
                            lw, lh, _ = get_contact_avatar_metrics(matched.id)
                            lw = lw or int(matched.avatar_width or 0)
                            lh = lh or int(matched.avatar_height or 0)
                            iw = int(rec.avatar_width or 0)
                            ih = int(rec.avatar_height or 0)
                            if (iw == 0 or ih == 0) and rec.avatar_bytes:
                                iw, ih = get_image_dimensions(rec.avatar_bytes)
                            if iw > 0 and ih > 0 and iw == lw and ih == lh:
                                set_google_link_photo_hash(existing_link, matched.avatar_hash)
                        if (
                            (matched.first_name or "").strip(),
                            (matched.last_name or "").strip(),
                        ) == (
                            (candidate.first_name or "").strip(),
                            (candidate.last_name or "").strip(),
                        ):
                            cur_win = pass_name_winners.get(cid_key)
                            if cur_win is None:
                                pass_name_winners[cid_key] = (incoming_prio, rec.updated_at, provider_key)
                            elif rec.updated_at is not None and (
                                cur_win[1] is None or rec.updated_at > cur_win[1]
                            ):
                                pass_name_winners[cid_key] = (incoming_prio, rec.updated_at, provider_key)
                            elif (
                                rec.updated_at is None
                                and cur_win[1] is None
                                and incoming_prio > cur_win[0]
                            ):
                                pass_name_winners[cid_key] = (incoming_prio, rec.updated_at, provider_key)
                        continue

                    link_pushed = (
                        existing_link.last_pushed_at
                        if (existing_link and existing_link.last_pushed_at is not None)
                        else matched.last_pushed_at
                    )
                    has_unpushed_local_edit = bool(
                        matched.updated_at is not None
                        and (link_pushed is None or matched.updated_at > link_pushed)
                    )
                    local_newer_than_remote = bool(
                        matched.updated_at is not None
                        and (
                            (rec.updated_at is not None and matched.updated_at > rec.updated_at)
                            or (rec.updated_at is None and has_unpushed_local_edit)
                        )
                    )
                    protect_name = local_newer_than_remote
                    pass_win = pass_name_winners.get(cid_key)
                    if not protect_name and pass_win is not None:
                        win_prio, win_ts, win_prov = pass_win
                        if win_prov != provider_key:
                            if rec.updated_at is not None and win_ts is not None:
                                if rec.updated_at <= win_ts:
                                    protect_name = True
                            elif incoming_prio <= win_prio:
                                protect_name = True

                    before_snapshot = matched.model_copy(deep=True)
                    before_hub_hash = compute_contact_hash(matched)
                    before_av_hash = matched.avatar_hash
                    was_already_synced = bool(
                        existing_link is not None
                        and existing_link.last_synced_hash == before_hub_hash
                        and (
                            not before_av_hash
                            or existing_link.last_synced_avatar_hash == before_av_hash
                            or existing_link.last_pushed_photo_hash == before_av_hash
                        )
                    )
                    self._merge_remote_into_hub(
                        matched,
                        rec,
                        protect_identity_fields=protect_name,
                        protect_collections=bool(
                            local_newer_than_remote
                            and has_unpushed_local_edit
                            and existing_link is not None
                        ),
                    )
                    provider_has_winning_avatar, provider_avatar_hash = self._reconcile_contact_avatar(
                        matched, rec, provider_key
                    )
                    if not protect_name and (
                        (before_snapshot.first_name or "").strip(),
                        (before_snapshot.last_name or "").strip(),
                    ) != (
                        (matched.first_name or "").strip(),
                        (matched.last_name or "").strip(),
                    ):
                        pass_name_winners[cid_key] = (incoming_prio, rec.updated_at, provider_key)
                    if len(pull_field_changes) < 50:
                        pull_field_changes.extend(compute_contact_field_changes(before_snapshot, matched))
                    hub_hash = compute_contact_hash(matched)
                    hub_content_hash = compute_contact_content_hash(matched)
                    content_in_sync = hub_content_hash == remote_content_hash
                    preserve_clean_content = bool(
                        was_already_synced
                        and hub_hash == before_hub_hash
                        and provider_has_winning_avatar
                    )
                    pull_ts = datetime.datetime.now(tz=datetime.timezone.utc).timestamp()
                    resolved_avatar_hash = (
                        matched.avatar_hash if provider_has_winning_avatar else provider_avatar_hash
                    )
                    prev_meta: Dict[str, Any] = (
                        dict(existing_link.metadata)
                        if (existing_link and isinstance(existing_link.metadata, dict))
                        else {}
                    )
                    if isinstance(rec.metadata, dict):
                        prev_meta.update(rec.metadata)
                    if rec.etag:
                        prev_meta["etag"] = rec.etag
                    prev_meta["last_synced_remote_hash"] = remote_content_hash
                    if rec.avatar_hash:
                        prev_meta["last_synced_remote_avatar_hash"] = rec.avatar_hash
                    prev_pushed_photo = (
                        resolved_avatar_hash
                        or (existing_link.last_pushed_photo_hash if existing_link else None)
                    )
                    keep_clean_hub_sync = bool(
                        was_already_synced
                        and hub_hash == before_hub_hash
                        and matched.avatar_hash == before_av_hash
                    )
                    kept_avatar_hash = (
                        matched.avatar_hash
                        if (keep_clean_hub_sync and matched.avatar_hash)
                        else resolved_avatar_hash
                    )
                    kept_pushed_photo = prev_pushed_photo or kept_avatar_hash
                    if kept_pushed_photo:
                        prev_meta["last_pushed_photo_hash"] = kept_pushed_photo
                    matched.links[link_key] = ProviderLink(
                        provider=provider_key,
                        remote_id=rec.remote_id,
                        etag=rec.etag,
                        last_synced_hash=(
                            hub_hash
                            if (
                                keep_clean_hub_sync
                                or (provider_has_winning_avatar and (content_in_sync or preserve_clean_content))
                            )
                            else remote_hash
                        ),
                        last_synced_avatar_hash=kept_avatar_hash,
                        last_pushed_photo_hash=kept_pushed_photo,
                        last_pushed_at=(
                            existing_link.last_pushed_at
                            if (protect_name and existing_link)
                            else pull_ts
                        ),
                        raw_vcard=rec.raw_vcard,
                        read_only=bool(getattr(existing_link, "read_only", False)) if existing_link else False,
                        read_only_reason=(
                            getattr(existing_link, "read_only_reason", None)
                            if existing_link
                            else None
                        ),
                        metadata=prev_meta,
                    )
                    matched.source_accounts[link_key] = rec.remote_id
                    self._index_contact(
                        matched,
                        phase2_lookup_index["by_remote"],
                        phase2_lookup_index["by_email"],
                        phase2_lookup_index["by_phone"],
                    )
                    if (
                        existing_link is None
                        or hub_hash != before_hub_hash
                        or matched.avatar_hash != before_av_hash
                    ):
                        pulled_contacts.append({"id": str(matched.id), "name": contact_display_name(matched)})
                        report["pulled"] += 1
                        total_pulled += 1
                else:
                    if rec.avatar_bytes:
                        try:
                            saved = save_contact_avatar_with_meta(candidate.id, rec.avatar_bytes)
                            candidate.avatar_url = saved["avatar_url"]
                            candidate.avatar_hash = saved["avatar_hash"]
                            candidate.avatar_width = saved["width"]
                            candidate.avatar_height = saved["height"]
                            candidate.avatar_source = provider_key
                            if saved.get("avatar_hash"):
                                cache_photo_bytes(
                                    saved["avatar_hash"],
                                    rec.avatar_bytes,
                                    direct_name=saved["avatar_hash"],
                                )
                        except Exception:
                            pass
                    hub_hash = compute_contact_hash(candidate)
                    hub_content_hash = compute_contact_content_hash(candidate)
                    pull_ts = datetime.datetime.now(tz=datetime.timezone.utc).timestamp()
                    new_meta: Dict[str, Any] = (
                        dict(rec.metadata) if isinstance(rec.metadata, dict) else {}
                    )
                    if rec.etag:
                        new_meta["etag"] = rec.etag
                    new_meta["last_synced_remote_hash"] = hub_content_hash
                    if rec.avatar_hash:
                        new_meta["last_synced_remote_avatar_hash"] = rec.avatar_hash
                    if candidate.avatar_hash:
                        new_meta["last_pushed_photo_hash"] = candidate.avatar_hash
                    candidate.links[link_key] = ProviderLink(
                        provider=provider_key,
                        remote_id=rec.remote_id,
                        etag=rec.etag,
                        last_synced_hash=hub_hash,
                        last_synced_avatar_hash=candidate.avatar_hash,
                        last_pushed_photo_hash=candidate.avatar_hash,
                        last_pushed_at=pull_ts,
                        raw_vcard=rec.raw_vcard,
                        metadata=new_meta,
                    )
                    acc_prof = str(getattr(acc, "account_profile", "all") or "all").strip().lower()
                    if acc_prof in ("work", "personal"):
                        candidate.profile = acc_prof  # type: ignore[assignment]
                    candidate.last_pushed_at = pull_ts
                    candidate.source_accounts[link_key] = rec.remote_id
                    pass_name_winners[str(candidate.id)] = (
                        _provider_sync_priority(provider_key),
                        rec.updated_at,
                        provider_key,
                    )
                    other_push_targets = [
                        str(a.id or a.type or "").strip().lower()
                        for a in self.active_push_accounts()
                        if str(a.id or a.type or "").strip().lower() != link_key
                        and self._contact_matches_account_scope(a, candidate)
                    ]
                    if other_push_targets:
                        candidate.create_in_providers = other_push_targets
                    self.contacts.append(candidate)
                    self._index_contact(
                        candidate,
                        phase2_lookup_index["by_remote"],
                        phase2_lookup_index["by_email"],
                        phase2_lookup_index["by_phone"],
                    )
                    pulled_contacts.append({"id": str(candidate.id), "name": contact_display_name(candidate)})
                    report["pulled"] += 1
                    total_pulled += 1

            if result.groups:
                pulled_group_count = self._merge_pulled_groups(provider_key, result.groups)
                if pulled_group_count > 0:
                    log_event(
                        "INFO",
                        acc.type,
                        "group",
                        f"Merged {pulled_group_count} pulled group(s) from {acc.id}",
                        details={"groups_pulled": pulled_group_count},
                        category="sync",
                    )

            if result.next_sync_token:
                self.sync_tokens[acc.id] = result.next_sync_token

            all_sync_contacts.extend(pulled_contacts[:50])
            all_sync_changes.extend(pull_field_changes[:50])
            log_event(
                "INFO",
                acc.type,
                "pull",
                f"Pulled {report['pulled']} update(s) and {report['deleted']} deletion(s) from {acc.id}",
                details={"pulled": report["pulled"], "deleted": report["deleted"]},
                category="sync",
                affected_contacts=pulled_contacts[:50],
                field_changes=pull_field_changes[:50],
            )

        # Phase 3: Push local hub changes outbound (two_way & push_only; never pull_only)
        has_push_accounts = (
            not pull_only_reconcile
            and any(_normalize_sync_mode(acc.sync_direction) != "pull" for acc in active_accounts)
        )
        pruned_local_groups: List[ContactGroup] = []
        if has_push_accounts:
            pruned_local_groups = self.prune_unused_local_groups()

        deleted_group_names: Set[str] = set()
        for dg in self.deleted_groups:
            m365_name = str((dg.remote_ids or {}).get("m365") or dg.name or "").strip()
            if m365_name:
                deleted_group_names.add(m365_name.lower())
            if (dg.name or "").strip():
                deleted_group_names.add(dg.name.strip().lower())

        for acc in active_accounts:
            if pull_only_reconcile or _normalize_sync_mode(acc.sync_direction) == "pull":
                continue

            report = account_reports[acc.id]
            if report["error"]:
                continue

            adapter = self.adapters.get(acc.type) or self.adapters.get(acc.id)
            if adapter is None:
                msg = f"No sync adapter registered for provider '{acc.type}'"
                acc.last_error = msg
                report["error"] = msg
                log_event("ERROR", acc.type, "push", msg)
                continue

            creds = self._credentials.get(acc.id, {})
            if not creds and acc.type != "macos":
                msg = f"Credentials not loaded in memory for '{acc.id}'; reconnect account before syncing"
                acc.last_error = msg
                report["error"] = msg
                log_event("WARN", acc.type, "push", msg)
                continue

            if acc.type in {"google", "m365"}:
                try:
                    await self.ensure_fresh_credentials(acc.id)
                    creds = self._credentials.get(acc.id, {})
                except Exception as exc:
                    msg = str(exc)
                    acc.last_error = msg
                    report["error"] = msg
                    log_event("ERROR", acc.type, "push", f"Token refresh failed for {acc.id}: {msg}")
                    continue
            push_token_before = _token_snapshot(creds) if isinstance(creds, dict) else ()

            provider_key = acc.type  # type: ignore[assignment]
            delete_creds: Dict[str, Any] = dict(creds) if isinstance(creds, dict) else {}
            delete_creds["sync_direction"] = acc.sync_direction
            delete_creds["sync_mode"] = _normalize_sync_mode(acc.sync_direction)
            if acc.type == "macos":
                enabled_direct = sorted(
                    {
                        a.type.lower()
                        for a in self.accounts.values()
                        if a.enabled and a.type.lower() in {"icloud", "google", "m365"}
                    }
                )
                if enabled_direct:
                    delete_creds["skip_providers"] = enabled_direct

            # Propagate pending local deletion tombstones for this provider (two_way & push_only)
            link_key = str(acc.id or acc.type or "").strip().lower()
            deleted_contacts_log: List[Dict[str, str]] = []
            failed_deletes: List[str] = []
            for tombstone in list(self.deleted_contacts):
                matched_tkey = link_key if link_key in (tombstone.provider_ids or {}) else provider_key
                pending_rid = tombstone.provider_ids.get(matched_tkey)
                if not pending_rid:
                    if provider_key != "m365":
                        continue
                    if "m365" in (tombstone.deleted_provider_ids or {}) or link_key in (
                        tombstone.deleted_provider_ids or {}
                    ):
                        continue
                    if not (
                        tombstone.emails
                        or tombstone.phones
                        or tombstone.display_name
                        or tombstone.first_name
                        or tombstone.last_name
                    ):
                        continue
                if provider_key == "m365":
                    delete_creds["_tombstone"] = tombstone
                tombstone_link = (
                    tombstone.links.get(matched_tkey)
                    or tombstone.links.get(provider_key)
                    or ProviderLink(
                        provider=provider_key,
                        remote_id=pending_rid or "",
                    )
                )
                try:
                    delete_ok = await adapter.delete(delete_creds, tombstone_link)
                except Exception as exc:
                    msg = str(exc)
                    failed_deletes.append(msg)
                    log_event(
                        "WARN",
                        acc.type,
                        "delete",
                        f"Failed deleting remote contact {pending_rid} on {acc.id}: {msg}",
                        details={"contact_id": tombstone.contact_id, "remote_id": pending_rid},
                    )
                    continue

                if delete_ok:
                    deleted_n = int(delete_creds.pop("_last_deleted_count", 0)) if provider_key == "m365" else 1
                    self._clear_tombstone_provider(tombstone, matched_tkey)
                    if link_key != provider_key and provider_key in (tombstone.provider_ids or {}):
                        self._clear_tombstone_provider(tombstone, provider_key)
                    if provider_key == "m365" and not pending_rid:
                        tombstone.deleted_provider_ids.setdefault(link_key, "__checked__")
                    if pending_rid or deleted_n > 0:
                        inc = deleted_n if (provider_key == "m365" and deleted_n > 0) else 1
                        report["deleted"] += inc
                        total_deleted += inc
                        deleted_contacts_log.append(
                            {
                                "id": tombstone.contact_id,
                                "name": tombstone.display_name or tombstone.contact_id[:8],
                            }
                        )
                else:
                    failed_deletes.append(f"Delete returned False for {pending_rid}")

            if (
                acc.id in self._credentials
                and isinstance(delete_creds, dict)
                and _sync_rotated_token_fields(self._credentials[acc.id], delete_creds)
            ):
                creds = self._credentials[acc.id]
                self._notify_credentials_changed()

            if deleted_contacts_log:
                all_sync_contacts.extend(deleted_contacts_log[:50])
                log_event(
                    "INFO",
                    acc.type,
                    "delete",
                    f"Deleted {len(deleted_contacts_log)} contact(s) from {acc.id}",
                    details={"deleted": len(deleted_contacts_log)},
                    category="sync",
                    affected_contacts=deleted_contacts_log[:50],
                )
            if failed_deletes:
                del_err = (
                    f"{len(failed_deletes)} contact deletion(s) failed on {acc.id} "
                    f"(last: {failed_deletes[-1]})"
                )
                acc.last_error = del_err
                report["error"] = del_err

            skipped_icloud_to_macos = 0
            failed_pushes: List[str] = []
            pushed_contacts: List[Dict[str, str]] = []
            push_creds = creds
            macos_primary_ids: Optional[Set[str]] = None
            if acc.type == "m365":
                push_creds = dict(creds) if isinstance(creds, dict) else {}
                push_creds["sync_direction"] = acc.sync_direction
                push_creds["sync_mode"] = _normalize_sync_mode(acc.sync_direction)
                push_creds["_groups"] = list(self.groups)
                push_creds["_excluded_category_names"] = set(deleted_group_names)
                if "_m365_remote_contacts" in delete_creds:
                    push_creds["_m365_remote_contacts"] = delete_creds["_m365_remote_contacts"]
            elif acc.type in ("google", "icloud"):
                push_creds = dict(creds) if isinstance(creds, dict) else {}
                push_creds["sync_direction"] = acc.sync_direction
                push_creds["sync_mode"] = _normalize_sync_mode(acc.sync_direction)
            elif acc.type == "macos":
                push_creds = dict(delete_creds)
                push_creds["_allow_create"] = acc.sync_direction in ("two_way", "push_only", "push")
                describe_container_fn: Any = getattr(
                    adapter, "describe_primary_writable_container", None
                )
                if callable(describe_container_fn):
                    try:
                        cinfo = await asyncio.to_thread(describe_container_fn, push_creds)
                        if isinstance(cinfo, dict):
                            log_event(
                                "INFO",
                                "macos",
                                "push",
                                (
                                    f"Resolved writable macOS container: "
                                    f"name='{cinfo.get('name')}', "
                                    f"identifier='{cinfo.get('identifier')}', "
                                    f"type='{cinfo.get('type')}'"
                                ),
                                details=cinfo,
                                category="sync",
                            )
                    except Exception as exc:
                        log_event(
                            "WARN",
                            "macos",
                            "push",
                            f"Failed resolving primary writable macOS container: {exc}",
                            category="sync",
                        )
                get_primary_ids_fn: Any = getattr(adapter, "get_primary_writable_contact_ids", None)
                if callable(get_primary_ids_fn):
                    try:
                        raw_primary_ids = await asyncio.to_thread(get_primary_ids_fn, push_creds)
                        if isinstance(raw_primary_ids, set):
                            macos_primary_ids = {str(x) for x in raw_primary_ids if str(x).strip()}
                    except Exception:
                        macos_primary_ids = None

            active_push_providers = [
                str(a.type or "").strip().lower()
                for a in active_accounts
                if a.sync_direction in ("two_way", "push_only", "push") and str(a.type or "").strip()
            ]
            push_pass_started_ts = datetime.datetime.now(tz=datetime.timezone.utc).timestamp()
            _permanent_ro_reasons = {
                "skipped_read_only",
                "read_only_record",
                "read_only_container",
                "icloud_http_403",
            }
            _ro_skip_reasons = {
                "skipped_read_only",
                "read_only_record",
                "read_only_container",
                "mirrored_or_faulting_container",
                "no_writable_fields",
                "icloud_http_403",
            }

            pending_push_items: List[Tuple[CanonicalContact, str, Optional[ProviderLink]]] = []
            push_sample_reasons: List[Tuple[str, str]] = []

            for contact in self.contacts:
                current_hash = compute_contact_hash(contact)
                link_key = str(acc.id or acc.type or "").strip().lower()
                existing_link = contact.links.get(link_key)
                if (
                    existing_link is not None
                    and getattr(existing_link, "read_only", False)
                    and str(getattr(existing_link, "read_only_reason", "") or "") in _permanent_ro_reasons
                ):
                    ro_ts = datetime.datetime.now(tz=datetime.timezone.utc).timestamp()
                    existing_link.last_pushed_at = max(ro_ts, contact.updated_at or ro_ts)
                    existing_link.last_synced_hash = current_hash
                    if contact.avatar_hash:
                        existing_link.last_synced_avatar_hash = contact.avatar_hash
                    self._clear_dirty_provider(contact, provider_key, active_push_providers)
                    continue
                if existing_link is not None and not str(existing_link.remote_id or "").strip():
                    existing_link = None

                # Prevent duplicate iCloud <-> macOS ping-ponging unless explicitly linked/configured.
                if self._should_skip_macos_push(acc, creds, contact, existing_link):
                    skipped_icloud_to_macos += 1
                    continue

                fallback_src_rid = str(
                    contact.source_accounts.get(link_key)
                    or contact.source_accounts.get(provider_key)
                    or ""
                ).strip()
                if existing_link is None and fallback_src_rid:
                    existing_link = ProviderLink(
                        provider=provider_key,
                        remote_id=fallback_src_rid,
                    )

                # Selective Sync & Work/Personal Isolation: enforce account scope on both creates and updates.
                if not self._contact_matches_account_scope(acc, contact):
                    continue

                # Echo suppression: skip outbound push only if content hash AND winning avatar are already synced
                # and (for macOS) the stored remote_id belongs to the primary writable iCloud/Local container.
                avatar_in_sync = (not contact.avatar_hash) or (
                    existing_link is not None
                    and (
                        existing_link.last_synced_avatar_hash == contact.avatar_hash
                        or existing_link.last_pushed_photo_hash == contact.avatar_hash
                    )
                )
                has_valid_remote_id = bool(
                    existing_link is not None and str(existing_link.remote_id or "").strip()
                )
                macos_outside_primary = (
                    acc.type == "macos"
                    and (
                        not has_valid_remote_id
                        or (
                            macos_primary_ids is not None
                            and existing_link is not None
                            and existing_link.remote_id not in macos_primary_ids
                        )
                    )
                )
                if (
                    existing_link
                    and has_valid_remote_id
                    and existing_link.last_synced_hash == current_hash
                    and avatar_in_sync
                    and not macos_outside_primary
                ):
                    sync_ts = datetime.datetime.now(tz=datetime.timezone.utc).timestamp()
                    if existing_link.last_pushed_at is None or (
                        contact.updated_at is not None and contact.updated_at > existing_link.last_pushed_at
                    ):
                        existing_link.last_pushed_at = max(sync_ts, contact.updated_at or sync_ts)
                    if contact.last_pushed_at is None or (
                        contact.updated_at is not None and contact.updated_at > contact.last_pushed_at
                    ):
                        contact.last_pushed_at = max(sync_ts, contact.updated_at or sync_ts)
                    if contact.avatar_hash and existing_link.last_synced_avatar_hash != contact.avatar_hash:
                        existing_link.last_synced_avatar_hash = contact.avatar_hash
                    if existing_link.metadata is None:
                        existing_link.metadata = {}
                    if not existing_link.metadata.get("last_synced_remote_hash"):
                        existing_link.metadata["last_synced_remote_hash"] = compute_contact_content_hash(
                            contact
                        )
                    continue

                if len(push_sample_reasons) < 3:
                    if existing_link is None or not has_valid_remote_id:
                        dirty_reason = "missing_remote_link"
                    elif macos_outside_primary:
                        dirty_reason = "outside_primary_container"
                    elif existing_link.last_synced_hash != current_hash:
                        dirty_reason = "content_hash_mismatch"
                    elif not avatar_in_sync:
                        dirty_reason = "avatar_hash_mismatch"
                    else:
                        link_pushed = (
                            existing_link.last_pushed_at
                            if existing_link.last_pushed_at is not None
                            else contact.last_pushed_at
                        )
                        if contact.updated_at is not None and (
                            link_pushed is None or contact.updated_at > link_pushed
                        ):
                            dirty_reason = "updated_after_last_push"
                        else:
                            dirty_reason = "dirty"
                    push_sample_reasons.append((contact_display_name(contact), dirty_reason))

                pending_push_items.append((contact, current_hash, existing_link))

            if push_sample_reasons:
                log_event(
                    "INFO",
                    acc.type,
                    "push",
                    f"{provider_key} push sample: {push_sample_reasons!r} (queued={len(pending_push_items)})",
                    details={
                        "queued": len(pending_push_items),
                        "samples": [{"name": n, "reason": r} for n, r in push_sample_reasons],
                    },
                    category="sync",
                )

            batch_push_results: Optional[Dict[str, PushResult]] = None
            push_batch_fn: Any = getattr(adapter, "push_batch", None)
            if pending_push_items and push_batch_fn is not None:
                try:
                    batch_push_results = await push_batch_fn(
                        push_creds,
                        [(c, lnk) for c, _, lnk in pending_push_items],
                    )
                except Exception as exc:
                    msg = str(exc)
                    acc.last_error = msg
                    report["error"] = msg
                    log_event("ERROR", acc.type, "push", f"Batch push failed for {acc.id}: {msg}")
                    partial = getattr(exc, "partial_results", None)
                    if isinstance(partial, dict) and partial:
                        batch_push_results = partial
                        pending_push_items = [
                            item for item in pending_push_items if str(item[0].id) in partial
                        ]
                    else:
                        pending_push_items = []

            for contact, current_hash, existing_link in pending_push_items:
                try:
                    if batch_push_results is not None and str(contact.id) in batch_push_results:
                        push_result = batch_push_results[str(contact.id)]
                    else:
                        push_result = await adapter.push(push_creds, contact, existing_link)
                except Exception as exc:
                    msg = str(exc)
                    if getattr(exc, "per_contact", False):
                        failed_pushes.append(msg)
                        continue
                    acc.last_error = msg
                    report["error"] = msg
                    log_event("ERROR", acc.type, "push", f"Push failed for {acc.id}: {msg}")
                    break

                if push_result.conflict:
                    report["conflicts"] += 1
                    total_conflicts += 1
                    log_event(
                        "WARN",
                        acc.type,
                        "conflict",
                        f"ETag conflict pushing contact {str(contact.id)[:8]} to {acc.id}",
                        details={"contact_id": str(contact.id), "remote_id": push_result.remote_id},
                        category="sync",
                        affected_contacts=[{"id": str(contact.id), "name": contact_display_name(contact)}],
                    )
                    continue

                if push_result.skipped or not push_result.remote_id:
                    skip_reason = str(getattr(push_result, "skip_reason", "") or "").strip()
                    if push_result.skipped and (
                        skip_reason in _ro_skip_reasons or "read_only" in skip_reason.lower()
                    ):
                        skip_ts = datetime.datetime.now(tz=datetime.timezone.utc).timestamp()
                        settled_ts = max(skip_ts, contact.updated_at or skip_ts)
                        preserved_rid = str(
                            push_result.remote_id
                            or (existing_link.remote_id if existing_link else "")
                            or ""
                        ).strip()
                        ro_meta: Dict[str, Any] = (
                            dict(existing_link.metadata)
                            if (existing_link and isinstance(existing_link.metadata, dict))
                            else {}
                        )
                        ro_etag = push_result.etag or (existing_link.etag if existing_link else None)
                        if ro_etag:
                            ro_meta["etag"] = ro_etag
                        ro_av = contact.avatar_hash or (existing_link.last_synced_avatar_hash if existing_link else None)
                        if ro_av:
                            ro_meta["last_pushed_photo_hash"] = ro_av
                        ro_meta["last_synced_remote_hash"] = compute_contact_content_hash(contact)
                        contact.links[link_key] = ProviderLink(
                            provider=provider_key,
                            remote_id=preserved_rid,
                            etag=ro_etag,
                            last_synced_hash=current_hash,
                            last_synced_avatar_hash=ro_av,
                            last_pushed_photo_hash=ro_av,
                            last_pushed_at=settled_ts,
                            raw_vcard=(
                                push_result.raw_vcard
                                or (existing_link.raw_vcard if existing_link else None)
                            ),
                            read_only=True,
                            read_only_reason=skip_reason or "read_only",
                            metadata=ro_meta,
                        )
                        if contact.last_pushed_at is None or contact.last_pushed_at < settled_ts:
                            contact.last_pushed_at = settled_ts
                        self._clear_dirty_provider(contact, provider_key, active_push_providers)
                    continue

                pushed_hash = compute_contact_hash(contact)
                pushed_content_hash = compute_contact_content_hash(contact)
                synced_av_hash = (
                    contact.avatar_hash
                    or push_result.synced_avatar_hash
                    or (
                        (existing_link.last_pushed_photo_hash or existing_link.last_synced_avatar_hash)
                        if existing_link
                        else None
                    )
                )
                now_push_ts = datetime.datetime.now(tz=datetime.timezone.utc).timestamp()
                push_ts = max(now_push_ts, contact.updated_at or now_push_ts)
                latest_link = contact.links.get(link_key) or existing_link
                link_meta: Dict[str, Any] = (
                    dict(latest_link.metadata)
                    if (latest_link and isinstance(latest_link.metadata, dict))
                    else {}
                )
                if isinstance(push_result.metadata, dict):
                    link_meta.update(push_result.metadata)
                if push_result.etag:
                    link_meta["etag"] = push_result.etag
                link_meta["last_synced_remote_hash"] = pushed_content_hash
                if synced_av_hash:
                    link_meta["last_pushed_photo_hash"] = synced_av_hash
                    link_meta["last_synced_remote_avatar_hash"] = synced_av_hash
                contact.links[link_key] = ProviderLink(
                    provider=provider_key,
                    remote_id=push_result.remote_id,
                    etag=push_result.etag or (latest_link.etag if latest_link else None),
                    last_synced_hash=pushed_hash,
                    last_synced_avatar_hash=synced_av_hash,
                    last_pushed_photo_hash=synced_av_hash,
                    last_pushed_at=push_ts,
                    raw_vcard=(
                        push_result.raw_vcard
                        or (latest_link.raw_vcard if latest_link else None)
                    ),
                    read_only=False,
                    read_only_reason=None,
                    metadata=link_meta,
                )
                contact.last_pushed_at = max(push_ts, contact.last_pushed_at or push_ts)
                contact.source_accounts[link_key] = push_result.remote_id
                self._clear_dirty_provider(contact, link_key, active_push_providers)
                if link_key != provider_key:
                    self._clear_dirty_provider(contact, provider_key, active_push_providers)
                if acc.type == "macos":
                    if macos_primary_ids is not None:
                        macos_primary_ids.add(push_result.remote_id)
                    existing_icloud_link = contact.links.get("icloud")
                    if existing_icloud_link is None or not str(existing_icloud_link.remote_id or "").strip():
                        icloud_meta: Dict[str, Any] = {"last_synced_remote_hash": pushed_content_hash}
                        if push_result.etag:
                            icloud_meta["etag"] = push_result.etag
                        if synced_av_hash:
                            icloud_meta["last_pushed_photo_hash"] = synced_av_hash
                            icloud_meta["last_synced_remote_avatar_hash"] = synced_av_hash
                        contact.links["icloud"] = ProviderLink(
                            provider="icloud",
                            remote_id=push_result.remote_id,
                            etag=push_result.etag,
                            last_synced_hash=pushed_hash,
                            last_synced_avatar_hash=synced_av_hash,
                            last_pushed_photo_hash=synced_av_hash,
                            last_pushed_at=push_ts,
                            raw_vcard=push_result.raw_vcard,
                            read_only=False,
                            read_only_reason=None,
                            metadata=icloud_meta,
                        )
                    if not str(contact.source_accounts.get("icloud") or "").strip():
                        contact.source_accounts["icloud"] = push_result.remote_id
                    self._clear_dirty_provider(contact, "icloud", active_push_providers)
                pushed_contacts.append({"id": str(contact.id), "name": contact_display_name(contact)})
                report["pushed"] += 1
                total_pushed += 1

            if (
                acc.id in self._credentials
                and isinstance(push_creds, dict)
                and push_creds is not creds
                and _sync_rotated_token_fields(self._credentials[acc.id], push_creds)
            ):
                creds = self._credentials[acc.id]
                self._notify_credentials_changed()

            # Push unified groups, memberships, and queued group deletions for this provider.
            sync_groups_fn: Any = getattr(adapter, "sync_groups", None)
            if (self.groups or self.deleted_groups) and callable(sync_groups_fn):
                try:
                    if acc.type == "macos":
                        group_summary = await sync_groups_fn(
                            self.groups,
                            self.contacts,
                            deleted_groups=list(self.deleted_groups),
                            credentials=delete_creds,
                        )
                    else:
                        group_summary = await sync_groups_fn(
                            creds,
                            self.groups,
                            self.contacts,
                            deleted_groups=list(self.deleted_groups),
                        )
                    if isinstance(group_summary, dict):
                        total_g_deleted = pre_group_deleted.get(acc.id, 0) + int(
                            group_summary.get("deleted", 0)
                        )
                        report["groups"] = {
                            "created": int(group_summary.get("created", 0)),
                            "updated": int(group_summary.get("updated", 0)),
                            "deleted": total_g_deleted,
                            "added_members": int(group_summary.get("added_members", 0)),
                            "removed_members": int(group_summary.get("removed_members", 0)),
                        }
                        cleared_ids = set(group_summary.get("cleared_tombstone_ids") or [])
                        if cleared_ids:
                            for dg in self.deleted_groups:
                                if dg.group_id in cleared_ids:
                                    self._clear_group_tombstone_provider(dg, provider_key)
                        g_created = report["groups"]["created"]
                        g_updated = report["groups"]["updated"]
                        g_deleted = report["groups"]["deleted"]
                        g_errors = group_summary.get("errors") or []
                        if g_created or g_updated or g_deleted or g_errors:
                            log_event(
                                "WARN" if g_errors else "INFO",
                                acc.type,
                                "group",
                                f"Synced groups to {acc.id}: {g_created} created, {g_updated} updated, {g_deleted} deleted",
                                details={
                                    "groups": report["groups"],
                                    "errors": g_errors[:10],
                                },
                                category="sync",
                            )
                except Exception as exc:
                    log_event(
                        "WARN",
                        acc.type,
                        "group",
                        f"Group sync failed for {acc.id}: {exc}",
                        category="sync",
                    )

            if skipped_icloud_to_macos > 0:
                log_event(
                    "INFO",
                    acc.type,
                    "push",
                    f"Skipped pushing {skipped_icloud_to_macos} iCloud-linked contact(s) to {acc.id} to avoid iCloud/macOS duplication",
                    details={"skipped": skipped_icloud_to_macos},
                )

            if failed_pushes:
                summary_err = f"{len(failed_pushes)} contact(s) failed to push to {acc.id} (last: {failed_pushes[-1]})"
                acc.last_error = summary_err
                report["error"] = summary_err
                report["failed"] = len(failed_pushes)
                log_event(
                    "WARN",
                    acc.type,
                    "push",
                    summary_err,
                    details={"failed": len(failed_pushes), "pushed": report["pushed"]},
                )

            if (
                acc.id in self._credentials
                and isinstance(creds, dict)
                and _token_snapshot(creds) != push_token_before
            ):
                self._notify_credentials_changed()

            if report["error"] is None and report["conflicts"] == 0:
                pass_done_ts = datetime.datetime.now(tz=datetime.timezone.utc).timestamp()
                for contact in self.contacts:
                    if contact.updated_at is not None and contact.updated_at > push_pass_started_ts:
                        continue
                    link = contact.links.get(link_key)
                    if link is None:
                        continue
                    if getattr(link, "read_only", False):
                        settled = max(pass_done_ts, contact.updated_at or pass_done_ts)
                        if link.last_pushed_at is None or link.last_pushed_at < settled:
                            link.last_pushed_at = settled
                        if contact.last_pushed_at is None or contact.last_pushed_at < settled:
                            contact.last_pushed_at = settled
                        continue
                    if not str(link.remote_id or "").strip():
                        continue
                    c_hash = compute_contact_hash(contact)
                    av_ok = (not contact.avatar_hash) or (
                        link.last_synced_avatar_hash == contact.avatar_hash
                        or link.last_pushed_photo_hash == contact.avatar_hash
                    )
                    if link.last_synced_hash == c_hash and av_ok:
                        if contact.avatar_hash and link.last_synced_avatar_hash != contact.avatar_hash:
                            link.last_synced_avatar_hash = contact.avatar_hash
                        settled = max(pass_done_ts, contact.updated_at or pass_done_ts)
                        if link.last_pushed_at is None or (
                            contact.updated_at is not None and contact.updated_at > link.last_pushed_at
                        ):
                            link.last_pushed_at = settled
                        if contact.last_pushed_at is None or (
                            contact.updated_at is not None and contact.updated_at > contact.last_pushed_at
                        ):
                            contact.last_pushed_at = settled

            if report["pushed"] > 0 or report["deleted"] > 0:
                self.save_state()

            if report["pushed"] > 0:
                all_sync_contacts.extend(pushed_contacts[:50])
                log_event(
                    "INFO",
                    acc.type,
                    "push",
                    f"Pushed {report['pushed']} contact(s) to {acc.id}",
                    details={"pushed": report["pushed"], "conflicts": report["conflicts"]},
                    category="sync",
                    affected_contacts=pushed_contacts[:50],
                )

        # Update persisted per-account stats & error state
        for acc in active_accounts:
            rep = account_reports[acc.id]
            acc.stats = {
                "pulled": rep["pulled"],
                "pushed": rep["pushed"],
                "conflicts": rep["conflicts"],
                "deleted": rep["deleted"],
            }
            if rep["error"] is None:
                acc.last_error = None

        self._prune_completed_tombstones(retention_days=self.TRASH_RETENTION_DAYS)
        self._prune_completed_group_tombstones()
        self.last_synced = datetime.datetime.now(tz=datetime.timezone.utc).isoformat()
        self.save_state()
        pending_summary = self.compute_pending_changes()
        if pending_summary["pending_changes"] > 0:
            pending_diag = self._diagnose_pending_changes(account_reports=account_reports)
            log_event(
                "WARN",
                provider_filter or "local",
                "pending_changes",
                (
                    f"{pending_summary['pending_changes']} pending change(s) remain after sync "
                    f"(contacts={pending_summary['unsynced_contacts']}, "
                    f"deleted_contacts={pending_summary['pending_deleted_contacts']}, "
                    f"deleted_groups={pending_summary['pending_deleted_groups']}): "
                    f"{pending_diag['summary_text']}"
                ),
                details=pending_diag,
                category="sync",
            )

        error_count = sum(1 for rep in account_reports.values() if rep.get("error"))
        complete_level = "WARN" if (error_count > 0 or total_conflicts > 0) else "INFO"
        log_event(
            complete_level,
            provider_filter or "local",
            "sync_complete",
            f"Sync completed for {provider_filter or 'all accounts'}: {total_pulled} pulled, {total_pushed} pushed, {total_conflicts} conflict(s), {total_deleted} deleted",
            details={
                "pulled": total_pulled,
                "pushed": total_pushed,
                "conflicts": total_conflicts,
                "deleted": total_deleted,
                "groups_pruned": len(pruned_local_groups),
                "errors": error_count,
            },
            category="sync",
            affected_contacts=all_sync_contacts[:50],
            field_changes=all_sync_changes[:50],
        )

        return {
            "status": "completed",
            "backup_path": backup_path,
            "active_accounts": len(active_accounts),
            "force": force,
            "last_synced": self.last_synced,
            "pending_changes": pending_summary["pending_changes"],
            "totals": {
                "pulled": total_pulled,
                "pushed": total_pushed,
                "conflicts": total_conflicts,
                "deleted": total_deleted,
                "groups_pruned": len(pruned_local_groups),
            },
            "accounts": account_reports,
        }
