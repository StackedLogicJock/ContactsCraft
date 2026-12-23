import asyncio
import base64
import datetime
import hashlib
import json
import os
import tempfile
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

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
    build_google_person_payload,
    fetch_google_person_etag,
    fetch_google_photo_bytes,
    format_google_api_error,
    normalize_google_resource_name,
)
from bridge.providers.m365 import (
    GraphPerContactError,
    canonical_to_graph_payload,
    format_graph_api_error,
    sanitize_graph_contact_payload,
)
from bridge.logger import log_event
from bridge.models import (
    AccountConfig,
    AddressEntry,
    CanonicalContact,
    EmailEntry,
    PhoneEntry,
    ProviderLink,
    ProviderType,
)

STATE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".state")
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
    emails: List[EmailEntry] = field(default_factory=list)
    phones: List[PhoneEntry] = field(default_factory=list)
    addresses: List[AddressEntry] = field(default_factory=list)
    notes: Optional[str] = None
    raw_vcard: Optional[str] = None
    avatar_bytes: Optional[bytes] = None
    avatar_hash: Optional[str] = None
    avatar_width: Optional[int] = None
    avatar_height: Optional[int] = None


@dataclass
class PullResult:
    records: List[RemoteContactRecord] = field(default_factory=list)
    deleted_remote_ids: List[str] = field(default_factory=list)
    next_sync_token: Optional[str] = None


@dataclass
class PushResult:
    remote_id: str
    etag: Optional[str] = None
    raw_vcard: Optional[str] = None
    conflict: bool = False
    synced_avatar_hash: Optional[str] = None
    skipped: bool = False
    skip_reason: Optional[str] = None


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


def compute_contact_hash(contact: CanonicalContact) -> str:
    """Compute a deterministic SHA-256 hash of logical contact content for echo suppression."""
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
    payload = {
        "first_name": (contact.first_name or "").strip(),
        "last_name": (contact.last_name or "").strip(),
        "nick_name": (contact.nick_name or "").strip(),
        "emails": emails,
        "phones": phones,
        "addresses": addresses,
        "notes": (contact.notes or "").strip(),
        "avatar_hash": (contact.avatar_hash or "").strip(),
    }
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def contact_to_vcard(contact: CanonicalContact, uid: Optional[str] = None) -> str:
    """Serialize a CanonicalContact into a vCard 3.0 payload with UUIDv4 UID."""
    card_uid = normalize_icloud_uid(uid or str(contact.id))
    fn = f"{contact.first_name} {contact.last_name}".strip() or "Unnamed Contact"
    lines = [
        "BEGIN:VCARD",
        "VERSION:3.0",
        f"UID:{card_uid}",
        f"N:{contact.last_name};{contact.first_name};;;",
        f"FN:{fn}",
    ]
    if contact.nick_name:
        lines.append(f"NICKNAME:{contact.nick_name}")
    for email in contact.emails:
        etype = (email.label or "OTHER").upper()
        lines.append(f"EMAIL;TYPE=INTERNET,{etype}:{email.email}")
    for phone in contact.phones:
        ptype = (phone.label or "CELL").upper()
        lines.append(f"TEL;TYPE={ptype}:{phone.number}")
    for addr in contact.addresses:
        atype = (addr.label or "HOME").upper()
        lines.append(
            f"ADR;TYPE={atype}:;;{addr.street or ''};{addr.city or ''};"
            f"{addr.state or ''};{addr.zip or ''};{addr.country or ''}"
        )
    if contact.notes:
        escaped_notes = contact.notes.replace("\n", "\\n")
        lines.append(f"NOTE:{escaped_notes}")
    lines.append("END:VCARD")
    vcard = "\r\n".join(lines) + "\r\n"
    avatar_bytes = read_contact_original_avatar(contact.id)
    if avatar_bytes:
        vcard = embed_vcard_photo(vcard, avatar_bytes)
    return vcard


def parse_vcard_to_record(
    vcard_text: str,
    remote_id: str,
    provider: ProviderType = "icloud",
    etag: Optional[str] = None,
) -> Optional[RemoteContactRecord]:
    """Parse raw vCard text into a RemoteContactRecord."""
    if not vcard_text or not vcard_text.strip():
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

    return RemoteContactRecord(
        provider=provider,
        remote_id=remote_id,
        etag=etag,
        first_name=first_name or "Unknown",
        last_name=last_name,
        nick_name=nick_name,
        emails=emails,
        phones=phones,
        addresses=addresses,
        notes=notes,
        raw_vcard=vcard_text.strip(),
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
            if resp.status_code == 412:
                return PushResult(
                    remote_id=target_url,
                    etag=link.etag if link else None,
                    raw_vcard=vcard_payload,
                    conflict=True,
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
        auth, _ = self._auth_and_base(credentials)
        headers: Dict[str, str] = {}
        if link.etag:
            headers["If-Match"] = link.etag
        async with httpx.AsyncClient(auth=auth, timeout=15.0, follow_redirects=True) as client:
            resp = await client.delete(link.remote_id, headers=headers)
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


class GoogleSyncAdapter(BaseSyncAdapter):
    provider: ProviderType = "google"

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
                            os.makedirs(os.path.dirname(token_path), exist_ok=True)
                            with open(token_path, "w", encoding="utf-8") as tf:
                                tf.write(g_creds.to_json())
                            os.chmod(token_path, 0o600)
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
        resource_name = person.get("resourceName")
        if not resource_name:
            return None
        metadata = person.get("metadata", {})
        if metadata.get("deleted"):
            return RemoteContactRecord(
                provider="google",
                remote_id=resource_name,
                etag=person.get("etag"),
                deleted=True,
            )

        names = person.get("names") or []
        first_name = names[0].get("givenName", "") if names else ""
        last_name = names[0].get("familyName", "") if names else ""
        if not first_name and not last_name and names:
            parts = str(names[0].get("displayName", "")).split(None, 1)
            first_name = parts[0] if parts else ""
            last_name = parts[1] if len(parts) > 1 else ""

        nicknames = person.get("nicknames") or []
        nick_name = nicknames[0].get("value") if nicknames else None

        emails: List[EmailEntry] = []
        for item in person.get("emailAddresses") or []:
            val = (item.get("value") or "").strip()
            if not val:
                continue
            label = (item.get("type") or "Other").capitalize()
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

        if not first_name and not last_name and not emails and not phones:
            return None

        return RemoteContactRecord(
            provider="google",
            remote_id=resource_name,
            etag=person.get("etag"),
            first_name=first_name or "Unknown",
            last_name=last_name,
            nick_name=nick_name,
            emails=emails,
            phones=phones,
            addresses=addresses,
            notes=notes,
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
            next_sync_token = sync_token
            page_token: Optional[str] = None
            active_sync_token = sync_token

            while True:
                params: Dict[str, Any] = {
                    "personFields": "names,nicknames,emailAddresses,phoneNumbers,addresses,biographies,metadata,photos",
                    "pageSize": 200,
                    "requestSyncToken": "true",
                }
                if active_sync_token:
                    params["syncToken"] = active_sync_token
                if page_token:
                    params["pageToken"] = page_token

                resp = await client.get(
                    "https://people.googleapis.com/v1/people/me/connections",
                    params=params,
                    headers=headers,
                )
                if resp.status_code == 401 and credentials.get("refresh_token"):
                    token = await self._resolve_token(client, credentials, force_refresh=True)
                    headers = {"Authorization": f"Bearer {token}"}
                    resp = await client.get(
                        "https://people.googleapis.com/v1/people/me/connections",
                        params=params,
                        headers=headers,
                    )
                if resp.status_code == 410 and active_sync_token:
                    active_sync_token = None
                    page_token = None
                    records.clear()
                    deleted_ids.clear()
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
                for person in data.get("connections", []):
                    rec = self._person_to_record(person)
                    if rec is None:
                        continue
                    if rec.deleted:
                        deleted_ids.append(rec.remote_id)
                    else:
                        photo_url: Optional[str] = None
                        for photo in person.get("photos") or []:
                            if not isinstance(photo, dict) or photo.get("default"):
                                continue
                            candidate_url = str(photo.get("url") or "").strip()
                            if not candidate_url:
                                continue
                            if (photo.get("metadata") or {}).get("primary"):
                                photo_url = candidate_url
                                break
                            if photo_url is None:
                                photo_url = candidate_url
                        if photo_url:
                            try:
                                raw_photo = await fetch_google_photo_bytes(photo_url, client=client)
                                if raw_photo:
                                    orig_bytes, w, h = normalize_original_avatar_bytes(raw_photo)
                                    rec.avatar_bytes = orig_bytes
                                    rec.avatar_hash = compute_avatar_hash(orig_bytes)
                                    rec.avatar_width = w
                                    rec.avatar_height = h
                            except Exception:
                                pass
                        records.append(rec)

                if data.get("nextSyncToken"):
                    next_sync_token = data["nextSyncToken"]
                page_token = data.get("nextPageToken")
                if not page_token:
                    break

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
        async with httpx.AsyncClient(timeout=15.0) as client:
            token = await self._resolve_token(client, credentials)
            headers = {"Authorization": f"Bearer {token}"}

            norm_remote_id = normalize_google_resource_name(link.remote_id if link else None)
            resolved_etag = str((link.etag if link else None) or "").strip()

            if norm_remote_id:
                if not resolved_etag:
                    latest = await fetch_google_person_etag(client, norm_remote_id, headers)
                    if latest:
                        resolved_etag = latest
                body, update_fields = build_google_person_payload(
                    contact, etag=resolved_etag, for_create=False
                )
                if not update_fields:
                    return PushResult(
                        remote_id=norm_remote_id,
                        etag=resolved_etag or None,
                        skipped=True,
                        skip_reason="no_writable_fields",
                    )

                resp = await client.patch(
                    f"https://people.googleapis.com/v1/{norm_remote_id}:updateContact",
                    params={"updatePersonFields": ",".join(update_fields)},
                    json=body,
                    headers=headers,
                )
                if resp.status_code == 401 and credentials.get("refresh_token"):
                    token = await self._resolve_token(client, credentials, force_refresh=True)
                    headers = {"Authorization": f"Bearer {token}"}
                    resp = await client.patch(
                        f"https://people.googleapis.com/v1/{norm_remote_id}:updateContact",
                        params={"updatePersonFields": ",".join(update_fields)},
                        json=body,
                        headers=headers,
                    )

                if resp.status_code in (400, 409, 412):
                    fresh_etag = await fetch_google_person_etag(client, norm_remote_id, headers)
                    if fresh_etag and fresh_etag != resolved_etag:
                        resolved_etag = fresh_etag
                        body, update_fields = build_google_person_payload(
                            contact, etag=resolved_etag, for_create=False
                        )
                        resp = await client.patch(
                            f"https://people.googleapis.com/v1/{norm_remote_id}:updateContact",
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
                body, _ = build_google_person_payload(contact, etag=None, for_create=True)
                resp = await client.post(
                    "https://people.googleapis.com/v1/people:createContact",
                    json=body,
                    headers=headers,
                )
                if resp.status_code == 401 and credentials.get("refresh_token"):
                    token = await self._resolve_token(client, credentials, force_refresh=True)
                    headers = {"Authorization": f"Bearer {token}"}
                    resp = await client.post(
                        "https://people.googleapis.com/v1/people:createContact",
                        json=body,
                        headers=headers,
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
            new_etag = data.get("etag") or resolved_etag or None
            synced_avatar_hash = link.last_synced_avatar_hash if link else None

            if (
                resource_name
                and contact.avatar_hash
                and contact.avatar_hash != synced_avatar_hash
            ):
                jpeg_bytes = read_contact_original_avatar(contact.id)
                if jpeg_bytes:
                    try:
                        photo_resp = await client.patch(
                            f"https://people.googleapis.com/v1/{resource_name}:updateContactPhoto",
                            json={
                                "photoBytes": base64.b64encode(jpeg_bytes).decode("ascii"),
                                "personFields": "photos",
                            },
                            headers=headers,
                        )
                        if photo_resp.status_code == 200:
                            synced_avatar_hash = contact.avatar_hash
                            photo_data = photo_resp.json()
                            person_obj = photo_data.get("person") or {}
                            if person_obj.get("etag"):
                                new_etag = person_obj["etag"]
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

            return PushResult(
                remote_id=resource_name,
                etag=new_etag,
                conflict=False,
                synced_avatar_hash=synced_avatar_hash,
            )

    async def delete(self, credentials: Dict[str, Any], link: ProviderLink) -> bool:
        async with httpx.AsyncClient(timeout=15.0) as client:
            token = await self._resolve_token(client, credentials)
            resp = await client.delete(
                f"https://people.googleapis.com/v1/{link.remote_id}:deleteContact",
                headers={"Authorization": f"Bearer {token}"},
            )
            if resp.status_code == 401 and credentials.get("refresh_token"):
                token = await self._resolve_token(client, credentials, force_refresh=True)
                resp = await client.delete(
                    f"https://people.googleapis.com/v1/{link.remote_id}:deleteContact",
                    headers={"Authorization": f"Bearer {token}"},
                )
            return resp.status_code in (200, 204, 404)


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
                            with open(cache_path, "w", encoding="utf-8") as cf:
                                cf.write(token_cache.serialize())
                            try:
                                os.chmod(cache_path, 0o600)
                            except OSError:
                                pass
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

        if not first_name and not last_name and not emails and not phones:
            return None

        return RemoteContactRecord(
            provider="m365",
            remote_id=remote_id,
            etag=item.get("@odata.etag"),
            first_name=first_name or "Unknown",
            last_name=last_name,
            nick_name=item.get("nickName"),
            emails=emails,
            phones=phones,
            addresses=addresses,
            notes=item.get("personalNotes"),
        )

    def _contact_to_graph_body(self, contact: CanonicalContact) -> Dict[str, Any]:
        return canonical_to_graph_payload(contact, include_categories=False)

    async def pull(
        self, credentials: Dict[str, Any], sync_token: Optional[str] = None
    ) -> PullResult:
        token = await self._resolve_token(credentials)
        headers = {"Authorization": f"Bearer {token}"}
        next_url: Optional[str] = (
            sync_token
            if (sync_token and sync_token.startswith("https://"))
            else "https://graph.microsoft.com/v1.0/me/contacts/delta"
        )
        records: List[RemoteContactRecord] = []
        deleted_ids: List[str] = []
        next_sync_token = sync_token

        async with httpx.AsyncClient(timeout=15.0) as client:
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
                for item in data.get("value", []):
                    rec = self._graph_item_to_record(item)
                    if rec is None:
                        continue
                    if rec.deleted:
                        deleted_ids.append(rec.remote_id)
                    else:
                        try:
                            photo_resp = await client.get(
                                f"https://graph.microsoft.com/v1.0/me/contacts/{rec.remote_id}/photo/$value",
                                headers=headers,
                            )
                            if photo_resp.status_code == 200 and photo_resp.content:
                                orig_bytes, w, h = normalize_original_avatar_bytes(photo_resp.content)
                                rec.avatar_bytes = orig_bytes
                                rec.avatar_hash = compute_avatar_hash(orig_bytes)
                                rec.avatar_width = w
                                rec.avatar_height = h
                        except Exception:
                            pass
                        records.append(rec)

                if data.get("@odata.deltaLink"):
                    next_sync_token = data["@odata.deltaLink"]
                next_url = data.get("@odata.nextLink")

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
        body = sanitize_graph_contact_payload(self._contact_to_graph_body(contact))
        display_name = contact_display_name(contact)

        async with httpx.AsyncClient(timeout=15.0) as client:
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
            synced_avatar_hash = link.last_synced_avatar_hash if link else None

            if (
                remote_id
                and contact.avatar_hash
                and contact.avatar_hash != synced_avatar_hash
            ):
                jpeg_bytes = read_contact_original_avatar(contact.id)
                if jpeg_bytes:
                    try:
                        photo_resp = await client.put(
                            f"https://graph.microsoft.com/v1.0/me/contacts/{remote_id}/photo/$value",
                            content=jpeg_bytes,
                            headers={
                                "Authorization": f"Bearer {token}",
                                "Content-Type": "image/jpeg",
                            },
                        )
                        if photo_resp.status_code in (200, 204):
                            synced_avatar_hash = contact.avatar_hash
                    except Exception:
                        pass

            return PushResult(
                remote_id=remote_id,
                etag=data.get("@odata.etag"),
                conflict=False,
                synced_avatar_hash=synced_avatar_hash,
            )

    async def delete(self, credentials: Dict[str, Any], link: ProviderLink) -> bool:
        token = await self._resolve_token(credentials)
        headers: Dict[str, str] = {"Authorization": f"Bearer {token}"}
        if link.etag:
            headers["If-Match"] = link.etag
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.delete(
                f"https://graph.microsoft.com/v1.0/me/contacts/{link.remote_id}",
                headers=headers,
            )
            if resp.status_code == 401 and (
                credentials.get("refresh_token")
                or credentials.get("cache_path")
                or credentials.get("client_secret")
            ):
                token = await self._resolve_token(credentials, force_refresh=True)
                headers["Authorization"] = f"Bearer {token}"
                resp = await client.delete(
                    f"https://graph.microsoft.com/v1.0/me/contacts/{link.remote_id}",
                    headers=headers,
                )
            return resp.status_code in (200, 204, 404)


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
        self.accounts: Dict[str, AccountConfig] = {}
        self.sync_tokens: Dict[str, str] = {}
        # Runtime credentials map (persisted separately via bridge/.state/credentials.json, never in hub_state.json).
        self._credentials: Dict[str, Dict[str, Any]] = {}
        self._on_credentials_changed: Optional[Callable[[], None]] = None

        if not self.load_state() and seed_contacts:
            self.contacts = list(seed_contacts)

    def load_state(self) -> bool:
        """Load canonical contacts, provider links, account configs, and sync tokens from disk."""
        if not os.path.isfile(self.state_path):
            return False
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            self.contacts = [
                CanonicalContact.model_validate(item) for item in raw.get("contacts", [])
            ]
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
            return True
        except Exception:
            return False

    def save_state(self) -> str:
        """Persist hub state to bridge/.state/hub_state.json, strictly excluding credentials."""
        os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
        serialized_accounts: List[Dict[str, Any]] = []
        for account in self.accounts.values():
            dump = account.model_dump(mode="json")
            dump["credentials"] = {}  # Credentials remain in-memory only.
            serialized_accounts.append(dump)

        payload = {
            "version": 1,
            "updated_at": datetime.datetime.now(tz=datetime.timezone.utc).isoformat(),
            "contacts": [c.model_dump(mode="json") for c in self.contacts],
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

    def _find_matching_contact(self, rec: RemoteContactRecord) -> Optional[CanonicalContact]:
        """Match an inbound remote record by remote_id, normalized email, or E.164 phone + compatible name."""
        # 1. Exact ProviderLink or source_accounts remote_id match
        for contact in self.contacts:
            link = contact.links.get(rec.provider)
            if link and link.remote_id == rec.remote_id:
                return contact
            if contact.source_accounts.get(rec.provider) == rec.remote_id:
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
        return CanonicalContact(
            first_name=rec.first_name or "Unknown",
            last_name=rec.last_name or "",
            nick_name=rec.nick_name,
            emails=list(rec.emails),
            phones=list(rec.phones),
            addresses=list(rec.addresses),
            notes=rec.notes,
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
                return True, saved["avatar_hash"]
            except Exception:
                return False, None

        if target.avatar_hash and inc_hash == target.avatar_hash:
            if not target.avatar_width and inc_w:
                target.avatar_width = inc_w
            if not target.avatar_height and inc_h:
                target.avatar_height = inc_h
            return True, target.avatar_hash

        # Different non-empty photos: respect manual override first.
        if target.avatar_source == "manual":
            return False, inc_hash

        # Resolution-wins conflict rule: keep the higher pixel-area image.
        incoming_wins = (inc_area > local_area) or (
            inc_area == local_area == 0 and inc_size > local_size
        )
        if incoming_wins:
            try:
                saved = save_contact_avatar_with_meta(target.id, rec.avatar_bytes)
                target.avatar_url = saved["avatar_url"]
                target.avatar_hash = saved["avatar_hash"]
                target.avatar_width = saved["width"]
                target.avatar_height = saved["height"]
                target.avatar_source = provider_key
                return True, saved["avatar_hash"]
            except Exception:
                return False, inc_hash

        # Local photo wins; mark incoming provider dirty so Phase 3 pushes the better photo.
        return False, inc_hash

    def _merge_remote_into_hub(
        self, target: CanonicalContact, rec: RemoteContactRecord
    ) -> CanonicalContact:
        """Merge inbound provider fields into an existing canonical hub contact."""
        if rec.first_name and rec.first_name != "Unknown":
            target.first_name = rec.first_name
        if rec.last_name:
            target.last_name = rec.last_name
        if rec.nick_name:
            target.nick_name = rec.nick_name
        if rec.notes:
            target.notes = rec.notes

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
        target.last_modified = time.time()
        return target

    def _should_skip_macos_push(
        self,
        acc: AccountConfig,
        creds: Dict[str, Any],
        contact: CanonicalContact,
        existing_link: Optional[ProviderLink],
    ) -> bool:
        """Skip automatic iCloud -> macOS pushes unless explicitly linked or configured."""
        if acc.type != "macos":
            return False
        if existing_link is not None or bool(contact.source_accounts.get("macos")):
            return False
        is_icloud_origin = ("icloud" in contact.links) or ("icloud" in contact.source_accounts)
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
            for p in (active_push_providers or self.enabled_provider_types())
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
    ) -> Dict[str, Any]:
        """Run a full hub-and-spoke sync cycle across all enabled accounts."""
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

        for acc in active_accounts:
            account_reports[acc.id] = {
                "sync_direction": acc.sync_direction,
                "pulled": 0,
                "pushed": 0,
                "conflicts": 0,
                "deleted": 0,
                "error": None,
            }
            if acc.sync_direction == "push_only":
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
            if acc.type == "macos":
                enabled_direct = sorted(
                    {
                        a.type.lower()
                        for a in self.accounts.values()
                        if a.enabled and a.type.lower() in {"icloud", "google", "m365"}
                    }
                )
                if enabled_direct:
                    pull_creds["skip_providers"] = enabled_direct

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
        for acc in active_accounts:
            if acc.sync_direction == "push_only" or acc.id not in pull_results:
                continue

            result = pull_results[acc.id]
            provider_key: ProviderType = acc.type  # type: ignore[assignment]
            report = account_reports[acc.id]
            pulled_contacts: List[Dict[str, str]] = []
            pull_field_changes: List[Dict[str, Any]] = []

            # Process remote tombstones
            for remote_id in result.deleted_remote_ids:
                remaining: List[CanonicalContact] = []
                for contact in self.contacts:
                    link = contact.links.get(provider_key)
                    matches = (link and link.remote_id == remote_id) or (
                        contact.source_accounts.get(provider_key) == remote_id
                    )
                    if not matches:
                        remaining.append(contact)
                        continue
                    contact.links.pop(provider_key, None)
                    contact.source_accounts.pop(provider_key, None)
                    if contact.pinned or contact.links:
                        remaining.append(contact)
                    else:
                        report["deleted"] += 1
                        total_deleted += 1
                self.contacts = remaining

            # Process active inbound records with echo suppression
            for rec in result.records:
                if rec.deleted:
                    continue
                candidate = self._record_to_canonical(rec)
                remote_hash = compute_contact_hash(candidate)
                matched = self._find_matching_contact(rec)

                if matched is not None:
                    existing_link = matched.links.get(provider_key)
                    if existing_link and existing_link.last_synced_hash == remote_hash:
                        # Echo suppression: inbound matches last synced hash; refresh metadata only.
                        if rec.etag:
                            existing_link.etag = rec.etag
                        if rec.raw_vcard:
                            existing_link.raw_vcard = rec.raw_vcard
                        if matched.avatar_hash and not rec.avatar_bytes:
                            existing_link.last_synced_avatar_hash = None
                        continue

                    before_snapshot = matched.model_copy(deep=True)
                    self._merge_remote_into_hub(matched, rec)
                    provider_has_winning_avatar, provider_avatar_hash = self._reconcile_contact_avatar(
                        matched, rec, provider_key
                    )
                    if len(pull_field_changes) < 50:
                        pull_field_changes.extend(compute_contact_field_changes(before_snapshot, matched))
                    hub_hash = compute_contact_hash(matched)
                    matched.links[provider_key] = ProviderLink(
                        provider=provider_key,
                        remote_id=rec.remote_id,
                        etag=rec.etag,
                        last_synced_hash=hub_hash if provider_has_winning_avatar else remote_hash,
                        last_synced_avatar_hash=(
                            matched.avatar_hash if provider_has_winning_avatar else provider_avatar_hash
                        ),
                        raw_vcard=rec.raw_vcard,
                    )
                    matched.source_accounts[provider_key] = rec.remote_id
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
                        except Exception:
                            pass
                    hub_hash = compute_contact_hash(candidate)
                    candidate.links[provider_key] = ProviderLink(
                        provider=provider_key,
                        remote_id=rec.remote_id,
                        etag=rec.etag,
                        last_synced_hash=hub_hash,
                        last_synced_avatar_hash=candidate.avatar_hash,
                        raw_vcard=rec.raw_vcard,
                    )
                    candidate.source_accounts[provider_key] = rec.remote_id
                    self.contacts.append(candidate)
                    pulled_contacts.append({"id": str(candidate.id), "name": contact_display_name(candidate)})
                    report["pulled"] += 1
                    total_pulled += 1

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
        for acc in active_accounts:
            if acc.sync_direction == "pull_only":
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
            skipped_icloud_to_macos = 0
            failed_pushes: List[str] = []
            pushed_contacts: List[Dict[str, str]] = []
            for contact in self.contacts:
                current_hash = compute_contact_hash(contact)
                existing_link = contact.links.get(provider_key)

                # Prevent duplicate iCloud <-> macOS ping-ponging unless explicitly linked/configured.
                if self._should_skip_macos_push(acc, creds, contact, existing_link):
                    skipped_icloud_to_macos += 1
                    continue

                if existing_link is None and contact.source_accounts.get(provider_key):
                    existing_link = ProviderLink(
                        provider=provider_key,
                        remote_id=contact.source_accounts[provider_key],
                    )

                # Echo suppression: skip outbound push only if content hash AND winning avatar are already synced.
                avatar_in_sync = (not contact.avatar_hash) or (
                    existing_link is not None
                    and existing_link.last_synced_avatar_hash == contact.avatar_hash
                )
                if existing_link and existing_link.last_synced_hash == current_hash and avatar_in_sync:
                    continue

                try:
                    push_result = await adapter.push(creds, contact, existing_link)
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

                synced_av_hash = (
                    push_result.synced_avatar_hash
                    if push_result.synced_avatar_hash is not None
                    else (existing_link.last_synced_avatar_hash if existing_link else None)
                )
                contact.links[provider_key] = ProviderLink(
                    provider=provider_key,
                    remote_id=push_result.remote_id,
                    etag=push_result.etag,
                    last_synced_hash=current_hash,
                    last_synced_avatar_hash=synced_av_hash,
                    raw_vcard=push_result.raw_vcard,
                )
                contact.source_accounts[provider_key] = push_result.remote_id
                pushed_contacts.append({"id": str(contact.id), "name": contact_display_name(contact)})
                report["pushed"] += 1
                total_pushed += 1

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
            }
            if rep["error"] is None:
                acc.last_error = None

        self.save_state()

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
            "totals": {
                "pulled": total_pulled,
                "pushed": total_pushed,
                "conflicts": total_conflicts,
                "deleted": total_deleted,
            },
            "accounts": account_reports,
        }
