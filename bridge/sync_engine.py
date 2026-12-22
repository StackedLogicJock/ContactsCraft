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
from typing import Any, Dict, List, Optional, Tuple

import httpx
import msal
import phonenumbers

try:
    import vobject
except ImportError:
    vobject = None

from bridge.avatars import (
    compute_avatar_hash,
    embed_vcard_photo,
    extract_vcard_photo,
    normalize_avatar_bytes,
    read_contact_avatar,
    save_contact_avatar,
)
from bridge.dedupe import ContactDeduplicator, DEFAULT_BACKUP_DIR, _parse_vcard_block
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
    avatar_bytes = read_contact_avatar(contact.id)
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
                            normalized = normalize_avatar_bytes(photo_bytes)
                            rec.avatar_bytes = normalized
                            rec.avatar_hash = compute_avatar_hash(normalized)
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


class GoogleSyncAdapter(BaseSyncAdapter):
    provider: ProviderType = "google"

    async def _resolve_token(self, client: httpx.AsyncClient, credentials: Dict[str, Any]) -> str:
        token = credentials.get("access_token")
        if token:
            return str(token)
        if all(credentials.get(k) for k in ("client_id", "client_secret", "refresh_token")):
            resp = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": credentials["client_id"],
                    "client_secret": credentials["client_secret"],
                    "refresh_token": credentials["refresh_token"],
                    "grant_type": "refresh_token",
                },
            )
            if resp.status_code >= 300:
                raise RuntimeError(f"Google OAuth token refresh failed (HTTP {resp.status_code})")
            access_token = resp.json().get("access_token")
            if access_token:
                credentials["access_token"] = access_token
                return str(access_token)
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
        self, contact: CanonicalContact, etag: Optional[str] = None
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "names": [{"givenName": contact.first_name, "familyName": contact.last_name}],
            "emailAddresses": [
                {"type": e.label.lower(), "value": str(e.email)} for e in contact.emails
            ],
            "phoneNumbers": [
                {"type": p.label.lower(), "value": p.number} for p in contact.phones
            ],
            "addresses": [
                {
                    "type": a.label.lower(),
                    "streetAddress": a.street or "",
                    "city": a.city or "",
                    "region": a.state or "",
                    "postalCode": a.zip or "",
                    "country": a.country or "",
                }
                for a in contact.addresses
            ],
        }
        if contact.nick_name:
            body["nicknames"] = [{"value": contact.nick_name}]
        if contact.notes:
            body["biographies"] = [{"value": contact.notes, "contentType": "TEXT_PLAIN"}]
        if etag:
            body["etag"] = etag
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
                if resp.status_code == 410 and active_sync_token:
                    active_sync_token = None
                    page_token = None
                    records.clear()
                    deleted_ids.clear()
                    continue
                if resp.status_code >= 300:
                    raise RuntimeError(f"Google People API pull failed (HTTP {resp.status_code})")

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
                                photo_resp = await client.get(photo_url)
                                if photo_resp.status_code == 200 and photo_resp.content:
                                    normalized = normalize_avatar_bytes(photo_resp.content)
                                    rec.avatar_bytes = normalized
                                    rec.avatar_hash = compute_avatar_hash(normalized)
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
            body = self._contact_to_person_body(contact, etag=link.etag if link else None)

            if link and link.remote_id:
                resp = await client.patch(
                    f"https://people.googleapis.com/v1/{link.remote_id}:updateContact",
                    params={
                        "updatePersonFields": "names,nicknames,emailAddresses,phoneNumbers,addresses,biographies"
                    },
                    json=body,
                    headers=headers,
                )
                if resp.status_code in (409, 412):
                    return PushResult(remote_id=link.remote_id, etag=link.etag, conflict=True)
            else:
                resp = await client.post(
                    "https://people.googleapis.com/v1/people:createContact",
                    json=body,
                    headers=headers,
                )

            if resp.status_code >= 300:
                raise RuntimeError(f"Google People API push failed (HTTP {resp.status_code})")

            data = resp.json()
            resource_name = data.get("resourceName") or (link.remote_id if link else "")
            new_etag = data.get("etag")
            synced_avatar_hash = link.last_synced_avatar_hash if link else None

            if (
                resource_name
                and contact.avatar_hash
                and contact.avatar_hash != synced_avatar_hash
            ):
                jpeg_bytes = read_contact_avatar(contact.id)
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
            return resp.status_code in (200, 204, 404)


class M365SyncAdapter(BaseSyncAdapter):
    provider: ProviderType = "m365"

    async def _resolve_token(self, credentials: Dict[str, Any]) -> str:
        token = credentials.get("access_token")
        if token:
            return str(token)
        if all(credentials.get(k) for k in ("client_id", "tenant_id", "client_secret")):
            authority = f"https://login.microsoftonline.com/{credentials['tenant_id']}"
            app = msal.ConfidentialClientApplication(
                credentials["client_id"],
                authority=authority,
                client_credential=credentials["client_secret"],
            )
            result = app.acquire_token_for_client(scopes=["https://graph.microsoft.com/.default"])
            if isinstance(result, dict) and "access_token" in result:
                credentials["access_token"] = result["access_token"]
                return str(result["access_token"])
            err_desc = (
                result.get("error_description", "unknown error")
                if isinstance(result, dict)
                else "empty token response"
            )
            raise RuntimeError(f"Microsoft Graph token acquisition failed: {err_desc}")
        raise ValueError(
            "Microsoft 365 requires access_token or (client_id, tenant_id, client_secret)"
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
        mobile = next(
            (p.number for p in contact.phones if p.label.lower() in ("mobile", "cell")),
            None,
        )
        business_phones = [p.number for p in contact.phones if p.label.lower() == "work"]
        home_phones = [p.number for p in contact.phones if p.label.lower() == "home"]
        if not mobile and not business_phones and not home_phones and contact.phones:
            mobile = contact.phones[0].number

        body: Dict[str, Any] = {
            "givenName": contact.first_name,
            "surname": contact.last_name,
            "displayName": f"{contact.first_name} {contact.last_name}".strip(),
            "emailAddresses": [
                {"name": f"{contact.first_name} {contact.last_name}".strip(), "address": str(e.email)}
                for e in contact.emails
            ],
            "businessPhones": business_phones,
            "homePhones": home_phones,
        }
        if mobile:
            body["mobilePhone"] = mobile
        if contact.nick_name:
            body["nickName"] = contact.nick_name
        if contact.notes:
            body["personalNotes"] = contact.notes
        return body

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
                if resp.status_code >= 300:
                    raise RuntimeError(f"Microsoft Graph delta pull failed (HTTP {resp.status_code})")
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
                                normalized = normalize_avatar_bytes(photo_resp.content)
                                rec.avatar_bytes = normalized
                                rec.avatar_hash = compute_avatar_hash(normalized)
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
        body = self._contact_to_graph_body(contact)

        async with httpx.AsyncClient(timeout=15.0) as client:
            if link and link.remote_id:
                if link.etag:
                    headers["If-Match"] = link.etag
                resp = await client.patch(
                    f"https://graph.microsoft.com/v1.0/me/contacts/{link.remote_id}",
                    json=body,
                    headers=headers,
                )
                if resp.status_code == 412:
                    return PushResult(remote_id=link.remote_id, etag=link.etag, conflict=True)
            else:
                resp = await client.post(
                    "https://graph.microsoft.com/v1.0/me/contacts",
                    json=body,
                    headers=headers,
                )

            if resp.status_code >= 300:
                raise RuntimeError(f"Microsoft Graph push failed (HTTP {resp.status_code})")
            data = resp.json()
            remote_id = data.get("id") or (link.remote_id if link else "")
            synced_avatar_hash = link.last_synced_avatar_hash if link else None

            if (
                remote_id
                and contact.avatar_hash
                and contact.avatar_hash != synced_avatar_hash
            ):
                jpeg_bytes = read_contact_avatar(contact.id)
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
        # In-memory-only credentials store (never written to hub_state.json).
        self._credentials: Dict[str, Dict[str, Any]] = {}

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

    def upsert_account(self, account: AccountConfig, credentials: Optional[Dict[str, Any]] = None) -> AccountConfig:
        """Register or update an account config, keeping credentials in memory only."""
        creds = dict(credentials if credentials is not None else account.credentials)
        if creds:
            self._credentials[account.id] = creds
        sanitized = account.model_copy(update={"credentials": {}})
        self.accounts[account.id] = sanitized
        self.save_state()
        return sanitized

    def get_credentials(self, provider_id: str) -> Dict[str, Any]:
        return dict(self._credentials.get(provider_id, {}))

    def list_accounts(self) -> List[AccountConfig]:
        return list(self.accounts.values())

    def _find_matching_contact(self, rec: RemoteContactRecord) -> Optional[CanonicalContact]:
        """Match an inbound remote record by remote_id, E.164 phone, or lowercase email."""
        # 1. Exact ProviderLink or source_accounts remote_id match
        for contact in self.contacts:
            link = contact.links.get(rec.provider)
            if link and link.remote_id == rec.remote_id:
                return contact
            if contact.source_accounts.get(rec.provider) == rec.remote_id:
                return contact

        # 2. Exact E.164 phone match
        rec_phones = {
            normalize_phone_e164(p.number, p.country_code)
            for p in rec.phones
            if normalize_phone_e164(p.number, p.country_code)
        }
        if rec_phones:
            for contact in self.contacts:
                hub_phones = {
                    normalize_phone_e164(p.number, p.country_code)
                    for p in contact.phones
                    if normalize_phone_e164(p.number, p.country_code)
                }
                if rec_phones.intersection(hub_phones):
                    return contact

        # 3. Exact lowercase email match
        rec_emails = {normalize_email(str(e.email)) for e in rec.emails if str(e.email).strip()}
        if rec_emails:
            for contact in self.contacts:
                hub_emails = {
                    normalize_email(str(e.email)) for e in contact.emails if str(e.email).strip()
                }
                if rec_emails.intersection(hub_emails):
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
        )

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

            try:
                pull_results[acc.id] = await adapter.pull(creds, self.sync_tokens.get(acc.id))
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

        # Phase 2: Apply inbound pulls into the canonical hub (two_way & pull_only)
        for acc in active_accounts:
            if acc.sync_direction == "push_only" or acc.id not in pull_results:
                continue

            result = pull_results[acc.id]
            provider_key: ProviderType = acc.type  # type: ignore[assignment]
            report = account_reports[acc.id]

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
                        continue

                    self._merge_remote_into_hub(matched, rec)
                    if rec.avatar_bytes:
                        try:
                            av_url, av_hash, _ = save_contact_avatar(matched.id, rec.avatar_bytes)
                            matched.avatar_url = av_url
                            matched.avatar_hash = av_hash
                        except Exception:
                            pass
                    hub_hash = compute_contact_hash(matched)
                    matched.links[provider_key] = ProviderLink(
                        provider=provider_key,
                        remote_id=rec.remote_id,
                        etag=rec.etag,
                        last_synced_hash=hub_hash,
                        last_synced_avatar_hash=matched.avatar_hash,
                        raw_vcard=rec.raw_vcard,
                    )
                    matched.source_accounts[provider_key] = rec.remote_id
                    report["pulled"] += 1
                    total_pulled += 1
                else:
                    if rec.avatar_bytes:
                        try:
                            av_url, av_hash, _ = save_contact_avatar(candidate.id, rec.avatar_bytes)
                            candidate.avatar_url = av_url
                            candidate.avatar_hash = av_hash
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
                    report["pulled"] += 1
                    total_pulled += 1

            if result.next_sync_token:
                self.sync_tokens[acc.id] = result.next_sync_token

            log_event(
                "INFO",
                acc.type,
                "pull",
                f"Pulled {report['pulled']} update(s) and {report['deleted']} deletion(s) from {acc.id}",
                details={"pulled": report["pulled"], "deleted": report["deleted"]},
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

            provider_key = acc.type  # type: ignore[assignment]
            for contact in self.contacts:
                current_hash = compute_contact_hash(contact)
                existing_link = contact.links.get(provider_key)

                # Echo suppression: skip outbound push if provider already has this exact content hash.
                if existing_link and existing_link.last_synced_hash == current_hash:
                    continue

                try:
                    push_result = await adapter.push(creds, contact, existing_link)
                except Exception as exc:
                    msg = str(exc)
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
                    )
                    continue

                contact.links[provider_key] = ProviderLink(
                    provider=provider_key,
                    remote_id=push_result.remote_id,
                    etag=push_result.etag,
                    last_synced_hash=current_hash,
                    raw_vcard=push_result.raw_vcard,
                )
                contact.source_accounts[provider_key] = push_result.remote_id
                report["pushed"] += 1
                total_pushed += 1

            if report["pushed"] > 0:
                log_event(
                    "INFO",
                    acc.type,
                    "push",
                    f"Pushed {report['pushed']} contact(s) to {acc.id}",
                    details={"pushed": report["pushed"], "conflicts": report["conflicts"]},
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
            provider_filter or "system",
            "sync_complete",
            f"Sync completed for {provider_filter or 'all accounts'}: {total_pulled} pulled, {total_pushed} pushed, {total_conflicts} conflict(s), {total_deleted} deleted",
            details={
                "pulled": total_pulled,
                "pushed": total_pushed,
                "conflicts": total_conflicts,
                "deleted": total_deleted,
                "errors": error_count,
            },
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
