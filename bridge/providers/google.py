import asyncio
import base64
import datetime
from email.utils import parsedate_to_datetime
import hashlib
import os
from pathlib import Path
import re
import tempfile
import time
import uuid
import weakref
from typing import Any, Dict, List, Optional, Set, Tuple

import httpx

from bridge.avatars import (
    get_contact_avatar_metrics,
    get_image_dimensions,
    read_contact_original_avatar,
    save_contact_avatar_with_meta,
)
from bridge.logger import log_event

try:
    from googleapiclient.discovery import build
    from google.auth.transport.requests import Request as GoogleAuthRequest
    from google.oauth2 import service_account
    from google.oauth2.credentials import Credentials as GoogleOAuthCredentials
except ImportError:  # pragma: no cover - optional dependency when using httpx directly
    build = None
    GoogleAuthRequest = None
    service_account = None
    GoogleOAuthCredentials = None

try:
    from google_auth_oauthlib.flow import InstalledAppFlow
except ImportError:  # pragma: no cover - optional dependency
    InstalledAppFlow = None

from bridge.models import (
    AccountConfig,
    AddressEntry,
    CanonicalContact,
    ContactGroup,
    DeletedGroupTombstone,
    EmailEntry,
    PhoneEntry,
    ProviderLink,
)

PEOPLE_API_BASE = "https://people.googleapis.com/v1"
GOOGLE_429_BACKOFF_SCHEDULE: Tuple[float, ...] = (5.0, 15.0, 35.0, 65.0)
GOOGLE_UNBATCHED_PACING_SECONDS: float = 0.75
GOOGLE_BATCH_UPDATE_CHUNK_SIZE: int = 200
GOOGLE_BATCH_CREATE_CHUNK_SIZE: int = 200
GOOGLE_BATCH_GET_CHUNK_SIZE: int = 50
GOOGLE_BATCH_DELETE_CHUNK_SIZE: int = 500
_LAST_UNBATCHED_CALL_TS: float = 0.0
_PACE_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()


def _get_pace_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _PACE_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _PACE_LOCKS[loop] = lock
    return lock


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
USER_CONTACT_GROUP_TYPE = "USER_CONTACT_GROUP"
SYSTEM_CONTACT_GROUP_TYPE = "SYSTEM_CONTACT_GROUP"
MY_CONTACTS_RESOURCE = "contactGroups/myContacts"
_SYSTEM_GROUP_RESOURCES = frozenset(
    {
        "contactGroups/myContacts",
        "contactGroups/starred",
        "contactGroups/all",
        "contactGroups/friends",
        "contactGroups/family",
        "contactGroups/coworkers",
        "contactGroups/blocked",
        "contactGroups/chatBuddies",
        "contactGroups/chatContacts",
    }
)
GOOGLE_OAUTH_SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/contacts",
    "https://www.googleapis.com/auth/userinfo.email",
]
GOOGLE_PERSON_FIELDS = (
    "names,nicknames,emailAddresses,phoneNumbers,organizations,"
    "addresses,biographies,birthdays,photos,memberships,metadata"
)
GOOGLE_WRITABLE_PERSON_FIELDS = (
    "names",
    "nicknames",
    "emailAddresses",
    "phoneNumbers",
    "organizations",
    "addresses",
    "biographies",
)
_GOOGLE_ALLOWED_TYPES = {"home", "work", "mobile", "other", "main", "homefax", "workfax", "otherfax", "pager"}
BRIDGE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BRIDGE_DIR.parent
DEFAULT_GOOGLE_CREDENTIALS_PATH = BRIDGE_DIR / "credentials.json"
DEFAULT_GOOGLE_TOKEN_PATH = BRIDGE_DIR / ".state" / "token.json"


def normalize_google_resource_name(resource_name: Optional[str]) -> str:
    cleaned = str(resource_name or "").strip()
    if not cleaned:
        return ""
    return cleaned if cleaned.startswith("people/") else f"people/{cleaned}"


def is_valid_google_person_resource(resource_name: Optional[str]) -> bool:
    """Return True if resource_name normalizes to a valid `people/<id>` resource name."""
    norm = normalize_google_resource_name(resource_name)
    if not norm.startswith("people/"):
        return False
    suffix = norm[len("people/"):]
    return bool(suffix) and "/" not in suffix and not any(ch.isspace() for ch in suffix)


def extract_google_organization(person: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    """Extract (company, title) from all `organizations` entries regardless of metadata.primary."""
    orgs = [e for e in (person.get("organizations") or []) if isinstance(e, dict)]
    ordered = sorted(
        orgs,
        key=lambda e: (
            0 if (isinstance(e.get("metadata"), dict) and e["metadata"].get("primary")) else 1,
            0 if e.get("current") else 1,
        ),
    )
    company: Optional[str] = None
    title: Optional[str] = None
    fallback_title: Optional[str] = None
    for entry in ordered:
        raw_name = str(entry.get("name") or entry.get("department") or "").strip()
        raw_title = str(entry.get("title") or "").strip()
        if raw_title and not fallback_title:
            fallback_title = raw_title
        if raw_name and company is None:
            company = raw_name
            if raw_title:
                title = raw_title
    if title is None and fallback_title:
        title = fallback_title
    return company, title


def extract_google_emails(person: Dict[str, Any]) -> List[Tuple[str, str]]:
    """Extract all (label, email) pairs from `emailAddresses` regardless of metadata.primary."""
    raw_items = [i for i in (person.get("emailAddresses") or []) if isinstance(i, dict)]
    ordered = sorted(
        raw_items,
        key=lambda i: 0 if (isinstance(i.get("metadata"), dict) and i["metadata"].get("primary")) else 1,
    )
    results: List[Tuple[str, str]] = []
    seen: Set[str] = set()
    for item in ordered:
        val = str(item.get("value") or "").strip()
        if not val:
            continue
        key = val.lower()
        if key in seen:
            continue
        seen.add(key)
        raw_label = str(item.get("type") or item.get("formattedType") or "Other").strip()
        label = raw_label.capitalize() if raw_label else "Other"
        results.append((label, val))
    return results


def format_google_api_error(resp: httpx.Response, context: str = "Google People API push") -> str:
    """Build a clear error message including Google's JSON error.message or raw response text."""
    status_code = getattr(resp, "status_code", 0)
    detail = ""
    api_status = ""
    try:
        payload = resp.json()
        if isinstance(payload, dict):
            err_obj = payload.get("error")
            if isinstance(err_obj, dict):
                api_status = str(err_obj.get("status") or "").strip()
                msg = str(err_obj.get("message") or "").strip()
                details_list = err_obj.get("details")
                extra_parts: List[str] = []
                if isinstance(details_list, list):
                    for item in details_list:
                        if not isinstance(item, dict):
                            continue
                        for fv in item.get("fieldViolations") or []:
                            if isinstance(fv, dict):
                                fld = str(fv.get("field") or "").strip()
                                desc = str(fv.get("description") or "").strip()
                                if fld or desc:
                                    extra_parts.append(f"{fld}: {desc}" if fld and desc else (fld or desc))
                if msg and extra_parts:
                    detail = f"{msg} ({'; '.join(extra_parts[:3])})"
                elif msg:
                    detail = msg
            elif payload.get("error_description"):
                detail = str(payload["error_description"]).strip()
    except Exception:
        pass

    if not detail:
        try:
            raw_text = (resp.text or "").strip()
            if raw_text:
                detail = raw_text[:500]
        except Exception:
            detail = ""

    status_part = f"HTTP {status_code} {api_status}".strip() if api_status else f"HTTP {status_code}"
    if detail:
        return f"{context} failed ({status_part}): {detail}"
    return f"{context} failed ({status_part})"


def _clean_google_field_type(raw_label: Optional[str]) -> Optional[str]:
    cleaned = re.sub(r"[^a-zA-Z0-9 _-]", "", str(raw_label or "").strip()).strip().lower()
    if not cleaned:
        return None
    if cleaned in _GOOGLE_ALLOWED_TYPES:
        return cleaned
    if cleaned == "cell":
        return "mobile"
    return cleaned[:32]


def build_google_person_payload(
    contact: CanonicalContact,
    etag: Optional[str] = None,
    for_create: bool = False,
) -> Tuple[Dict[str, Any], List[str]]:
    """Build a sanitized Google People API Person body and exact writable updatePersonFields.

    - Strips empty/invalid phone, email, address, name, nickname, and biography subfields.
    - Never emits `metadata` or `resourceName` in the payload.
    - Strips `etag` on createContact (`for_create=True`).
    - Returns `(body, update_fields)` where `update_fields` contains ONLY writable fields
      actually present in `body` (never `metadata`, `resourceName`, or `etag`).
    """
    body: Dict[str, Any] = {}

    first = str(contact.first_name or "").strip()
    last = str(contact.last_name or "").strip()
    name_entry: Dict[str, str] = {}
    if first:
        name_entry["givenName"] = first
    if last:
        name_entry["familyName"] = last
    if name_entry:
        body["names"] = [name_entry]

    nick = str(contact.nick_name or "").strip()
    if nick:
        body["nicknames"] = [{"value": nick}]

    emails: List[Dict[str, str]] = []
    seen_emails: Set[str] = set()
    for e in contact.emails or []:
        val = str(getattr(e, "email", "") or "").strip()
        if not val or "@" not in val or len(val) > 320:
            continue
        key = val.lower()
        if key in seen_emails:
            continue
        seen_emails.add(key)
        entry: Dict[str, str] = {"value": val}
        etype = _clean_google_field_type(getattr(e, "label", None))
        if etype:
            entry["type"] = etype
        emails.append(entry)
    if emails:
        body["emailAddresses"] = emails

    phones: List[Dict[str, str]] = []
    seen_phones: Set[str] = set()
    for p in contact.phones or []:
        val = str(getattr(p, "number", "") or "").strip()
        if not val or not any(ch.isdigit() for ch in val):
            continue
        if val in seen_phones:
            continue
        seen_phones.add(val)
        entry = {"value": val}
        ptype = _clean_google_field_type(getattr(p, "label", None))
        if ptype:
            entry["type"] = ptype
        phones.append(entry)
    if phones:
        body["phoneNumbers"] = phones

    addresses: List[Dict[str, str]] = []
    for a in contact.addresses or []:
        street = str(getattr(a, "street", None) or "").strip()
        city = str(getattr(a, "city", None) or "").strip()
        region = str(getattr(a, "state", None) or "").strip()
        postal = str(getattr(a, "zip", None) or "").strip()
        country = str(getattr(a, "country", None) or "").strip()
        formatted = str(getattr(a, "formatted", None) or "").strip()
        if not any((street, city, region, postal, country, formatted)):
            continue
        addr_entry: Dict[str, str] = {}
        atype = _clean_google_field_type(getattr(a, "label", None))
        if atype:
            addr_entry["type"] = atype
        if street:
            addr_entry["streetAddress"] = street
        if city:
            addr_entry["city"] = city
        if region:
            addr_entry["region"] = region
        if postal:
            addr_entry["postalCode"] = postal
        if country:
            addr_entry["country"] = country
        elif formatted and not any((street, city, region, postal)):
            addr_entry["formattedValue"] = formatted
        if any(k != "type" for k in addr_entry):
            addresses.append(addr_entry)
    if addresses:
        body["addresses"] = addresses

    company = str(getattr(contact, "company", None) or "").strip()
    title = str(getattr(contact, "title", None) or "").strip()
    if company or title:
        org_entry: Dict[str, str] = {}
        if company:
            org_entry["name"] = company
        if title:
            org_entry["title"] = title
        body["organizations"] = [org_entry]

    notes = str(contact.notes or "").strip()
    if notes:
        body["biographies"] = [{"value": notes, "contentType": "TEXT_PLAIN"}]

    # Strictly strip non-writable/create-disallowed keys
    body.pop("resourceName", None)
    body.pop("metadata", None)
    if for_create:
        body.pop("etag", None)
    else:
        clean_etag = str(etag or "").strip()
        if clean_etag:
            body["etag"] = clean_etag

    update_fields = [f for f in GOOGLE_WRITABLE_PERSON_FIELDS if f in body]
    return body, update_fields


def _parse_retry_after(resp: httpx.Response) -> Optional[float]:
    """Parse an HTTP Retry-After header (seconds or HTTP-date) into delay seconds."""
    raw = str(resp.headers.get("Retry-After") or resp.headers.get("retry-after") or "").strip()
    if not raw:
        return None
    try:
        secs = float(raw)
        return max(1.0, secs) if secs > 0 else None
    except ValueError:
        pass
    try:
        target = parsedate_to_datetime(raw)
        if target.tzinfo is None:
            target = target.replace(tzinfo=datetime.timezone.utc)
        delta = (target - datetime.datetime.now(tz=datetime.timezone.utc)).total_seconds()
        return max(1.0, delta)
    except Exception:
        return None


async def _google_request(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    pace: bool = False,
    retry_on_429: bool = True,
    context: str = "Google People API",
    **kwargs: Any,
) -> httpx.Response:
    """Central Google People API HTTP wrapper with ~0.75s unbatched pacing and HTTP 429 exponential backoff."""
    global _LAST_UNBATCHED_CALL_TS
    if pace:
        async with _get_pace_lock():
            now = time.monotonic()
            if _LAST_UNBATCHED_CALL_TS > 0.0:
                elapsed = now - _LAST_UNBATCHED_CALL_TS
                if elapsed < GOOGLE_UNBATCHED_PACING_SECONDS:
                    await asyncio.sleep(GOOGLE_UNBATCHED_PACING_SECONDS - elapsed)
            _LAST_UNBATCHED_CALL_TS = time.monotonic()

    is_create_post = method.upper() == "POST" and (
        ":createContact" in url or ":batchCreateContacts" in url
    )
    allow_429_retry = retry_on_429 and not is_create_post

    last_resp: Optional[httpx.Response] = None
    for attempt in range(len(GOOGLE_429_BACKOFF_SCHEDULE) + 1):
        resp = await client.request(method, url, **kwargs)
        last_resp = resp
        if pace:
            _LAST_UNBATCHED_CALL_TS = time.monotonic()
        if resp.status_code != 429 or not allow_429_retry or attempt >= len(GOOGLE_429_BACKOFF_SCHEDULE):
            return resp
        retry_after = _parse_retry_after(resp)
        wait_secs = retry_after if retry_after is not None else GOOGLE_429_BACKOFF_SCHEDULE[attempt]
        log_event(
            "WARN",
            "google",
            "rate_limit",
            (
                f"{context} hit HTTP 429 RESOURCE_EXHAUSTED "
                f"(attempt {attempt + 1}/{len(GOOGLE_429_BACKOFF_SCHEDULE) + 1}); "
                f"backing off {wait_secs:.1f}s before retry."
            ),
            details={
                "method": method.upper(),
                "url": url,
                "status_code": 429,
                "attempt": attempt + 1,
                "sleep_seconds": round(wait_secs, 2),
                "retry_after_header": resp.headers.get("Retry-After"),
            },
        )
        await asyncio.sleep(wait_secs)
        if pace:
            _LAST_UNBATCHED_CALL_TS = time.monotonic()

    assert last_resp is not None
    return last_resp


def is_stale_etag_response(resp: httpx.Response) -> bool:
    """Return True if a Google People update response indicates a stale or missing etag."""
    if resp.status_code in (409, 412):
        return True
    if resp.status_code == 400:
        body_low = (resp.text or "").lower()
        return any(
            tok in body_low
            for tok in ("etag", "precondition", "failed_precondition", "out of date", "must be set")
        )
    return False


def extract_google_person_etag(person: Optional[Dict[str, Any]]) -> str:
    """Extract the latest etag from a Google Person payload (top-level or CONTACT metadata.sources)."""
    if not isinstance(person, dict):
        return ""
    direct = str(person.get("etag") or "").strip()
    if direct:
        return direct
    meta = person.get("metadata")
    if isinstance(meta, dict):
        sources = meta.get("sources") or []
        if isinstance(sources, list):
            for src in sources:
                if not isinstance(src, dict):
                    continue
                if str(src.get("type") or "").strip().upper() != "CONTACT":
                    continue
                src_etag = str(src.get("etag") or "").strip()
                if src_etag:
                    return src_etag
    return ""


def extract_google_contact_source_etag(person_metadata: Optional[Dict[str, Any]]) -> str:
    """Extract the etag from the CONTACT entry in Google Person `metadata.sources`."""
    if not isinstance(person_metadata, dict):
        return ""
    sources = person_metadata.get("sources") or []
    if not isinstance(sources, list):
        return ""
    for src in sources:
        if not isinstance(src, dict):
            continue
        if str(src.get("type") or "").strip().upper() == "CONTACT":
            src_etag = str(src.get("etag") or "").strip()
            if src_etag:
                return src_etag
    return ""


def get_google_link_etag(link: Optional[ProviderLink]) -> str:
    """Read cached Google person etag from a ProviderLink (top-level or metadata)."""
    if link is None:
        return ""
    direct = str(getattr(link, "etag", None) or "").strip()
    if direct:
        return direct
    meta = getattr(link, "metadata", None)
    if isinstance(meta, dict):
        from_meta = str(meta.get("etag") or "").strip()
        if from_meta:
            return from_meta
        person_meta = meta.get("person_metadata")
        if isinstance(person_meta, dict):
            return extract_google_person_etag({"metadata": person_meta})
    return ""


def get_google_link_metadata(link: Optional[ProviderLink]) -> Optional[Dict[str, Any]]:
    """Read cached Google Person `metadata` (filtered to CONTACT `sources`) from a ProviderLink."""
    if link is None:
        return None
    meta = getattr(link, "metadata", None)
    if not isinstance(meta, dict):
        return None
    person_meta = meta.get("person_metadata")
    if isinstance(person_meta, dict):
        sanitized = _sanitize_google_person_metadata(person_meta)
        if sanitized is not None:
            return sanitized
    raw_sources = meta.get("sources")
    if isinstance(raw_sources, list):
        sanitized = _sanitize_google_person_metadata({"sources": raw_sources})
        if sanitized is not None:
            return sanitized
    return None


def _sanitize_google_person_metadata(person_metadata: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Return a clean copy of Google Person `metadata` containing ONLY `type == 'CONTACT'` sources."""
    if not isinstance(person_metadata, dict):
        return None
    raw_sources = person_metadata.get("sources")
    if not isinstance(raw_sources, list):
        return None
    sources = [
        dict(s)
        for s in raw_sources
        if isinstance(s, dict) and str(s.get("type") or "").strip().upper() == "CONTACT"
    ]
    if not sources:
        return None
    cleaned = dict(person_metadata)
    cleaned["sources"] = sources
    return cleaned


def _apply_refreshed_google_etag_and_metadata(
    payload: Dict[str, Any],
    fresh_etag: Optional[str],
    fresh_metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Strip read-only PROFILE/DOMAIN_PROFILE sources and attach fresh `etag` and CONTACT `metadata.sources`."""
    refreshed = dict(payload)
    refreshed.pop("metadata", None)
    clean_meta = _sanitize_google_person_metadata(fresh_metadata)
    clean_etag = str(fresh_etag or "").strip()
    if not clean_etag and clean_meta is not None:
        clean_etag = extract_google_person_etag({"metadata": clean_meta})
    if clean_etag:
        refreshed["etag"] = clean_etag
    if clean_meta is not None:
        refreshed["metadata"] = clean_meta
    return refreshed


def cache_google_link_etag(
    contact: CanonicalContact,
    resource_name: str,
    etag: Optional[str],
    person_metadata: Optional[Dict[str, Any]] = None,
) -> Optional[ProviderLink]:
    """Persist a Google person's resourceName, etag, and CONTACT source etag/metadata onto source_links."""
    norm_res = normalize_google_resource_name(resource_name)
    if not norm_res:
        return contact.links.get("google")
    clean_meta = _sanitize_google_person_metadata(person_metadata)
    contact_src_etag = extract_google_contact_source_etag(clean_meta) or None
    clean_etag = str(etag or "").strip() or None
    if not clean_etag and clean_meta is not None:
        clean_etag = extract_google_person_etag({"metadata": clean_meta}) or None
    existing = contact.links.get("google")
    if existing is None:
        meta: Dict[str, Any] = {}
        if clean_etag:
            meta["etag"] = clean_etag
        if contact_src_etag:
            meta["contact_source_etag"] = contact_src_etag
        if clean_meta is not None:
            meta["person_metadata"] = clean_meta
            meta["sources"] = clean_meta["sources"]
        link = ProviderLink(
            provider="google",
            remote_id=norm_res,
            etag=clean_etag,
            metadata=meta,
        )
        contact.links["google"] = link
    else:
        prev_etag = str(existing.etag or "").strip() or None
        existing.remote_id = norm_res
        if existing.metadata is None:
            existing.metadata = {}
        if clean_etag:
            existing.etag = clean_etag
            existing.metadata["etag"] = clean_etag
        if clean_meta is not None:
            existing.metadata["person_metadata"] = clean_meta
            existing.metadata["sources"] = clean_meta["sources"]
            if contact_src_etag:
                existing.metadata["contact_source_etag"] = contact_src_etag
        elif clean_etag and prev_etag and prev_etag != clean_etag:
            existing.metadata.pop("person_metadata", None)
            existing.metadata.pop("sources", None)
            existing.metadata.pop("contact_source_etag", None)
        link = existing
    contact.source_accounts["google"] = norm_res
    return link


def get_google_link_photo_hash(link: Optional[ProviderLink]) -> Optional[str]:
    """Read last_pushed_photo_hash from a Google ProviderLink (falling back to metadata / last_synced_avatar_hash)."""
    if link is None:
        return None
    direct = str(getattr(link, "last_pushed_photo_hash", None) or "").strip()
    if direct:
        return direct
    meta = getattr(link, "metadata", None)
    if isinstance(meta, dict):
        from_meta = str(meta.get("last_pushed_photo_hash") or "").strip()
        if from_meta:
            return from_meta
    synced = str(getattr(link, "last_synced_avatar_hash", None) or "").strip()
    return synced or None


def set_google_link_photo_hash(link: Optional[ProviderLink], photo_hash: str) -> None:
    """Persist last_pushed_photo_hash onto a Google ProviderLink and its metadata."""
    clean_hash = str(photo_hash or "").strip()
    if link is None or not clean_hash:
        return
    link.last_pushed_photo_hash = clean_hash
    link.last_synced_avatar_hash = clean_hash
    if link.metadata is None:
        link.metadata = {}
    link.metadata["last_pushed_photo_hash"] = clean_hash


def cache_connection_etags(
    connections: List[Dict[str, Any]],
    contacts: Optional[List[CanonicalContact]] = None,
    metadata_cache: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, str]:
    """Extract {resourceName: etag} from connections.list and cache etags + metadata on matching google links."""
    etag_by_res: Dict[str, str] = {}
    meta_by_res: Dict[str, Dict[str, Any]] = {}
    for person in connections or []:
        if not isinstance(person, dict):
            continue
        norm_res = normalize_google_resource_name(person.get("resourceName"))
        etag = extract_google_person_etag(person)
        clean_meta = _sanitize_google_person_metadata(person.get("metadata"))
        if norm_res and etag:
            etag_by_res[norm_res] = etag
        if norm_res and clean_meta is not None:
            meta_by_res[norm_res] = clean_meta
            if metadata_cache is not None:
                metadata_cache[norm_res] = clean_meta
    if contacts and (etag_by_res or meta_by_res):
        for contact in contacts:
            res = normalize_google_resource_name(_contact_google_resource(contact))
            if res and (res in etag_by_res or res in meta_by_res):
                cache_google_link_etag(
                    contact,
                    res,
                    etag_by_res.get(res),
                    person_metadata=meta_by_res.get(res),
                )
    return etag_by_res


def _normalize_google_email(email: Optional[str]) -> str:
    """Normalize an email address for Google contact deduplication matching."""
    cleaned = str(email or "").strip().lower()
    return cleaned if "@" in cleaned else ""


def _normalize_google_phone_last10(phone: Optional[str]) -> str:
    """Normalize a phone number to its last 10 digits (or 7-9 digits for shorter local numbers)."""
    digits = re.sub(r"\D", "", str(phone or ""))
    if len(digits) >= 10:
        return digits[-10:]
    if len(digits) >= 7:
        return digits
    return ""


def _normalize_google_full_name(first_name: Optional[str], last_name: Optional[str]) -> str:
    """Normalize first_name + last_name into a lowercase single-spaced key."""
    first = str(first_name or "").strip()
    last = str(last_name or "").strip()
    norm = " ".join(f"{first} {last}".lower().split())
    if not norm or norm == "unknown":
        return ""
    return norm


def extract_google_person_name(person: Dict[str, Any]) -> Tuple[str, str]:
    """Extract (first_name, last_name) from Google People `names`, preferring primary entries."""
    raw_names = [n for n in (person.get("names") or []) if isinstance(n, dict)]
    ordered = sorted(
        raw_names,
        key=lambda n: 0 if (isinstance(n.get("metadata"), dict) and n["metadata"].get("primary")) else 1,
    )
    for entry in ordered:
        first_name = str(entry.get("givenName") or "").strip()
        last_name = str(entry.get("familyName") or "").strip()
        if first_name or last_name:
            return first_name, last_name
        display = str(entry.get("displayName") or "").strip()
        if display:
            parts = display.split(None, 1)
            return parts[0], (parts[1] if len(parts) > 1 else "")
    return "", ""


def _extract_canonical_emails_and_phones(
    contact: CanonicalContact,
) -> Tuple[Set[str], Set[str]]:
    """Return normalized email and last-10 phone sets for a CanonicalContact."""
    emails = {
        _normalize_google_email(getattr(e, "email", None))
        for e in (contact.emails or [])
    }
    emails.discard("")
    phones = {
        _normalize_google_phone_last10(getattr(p, "number", None))
        for p in (contact.phones or [])
    }
    phones.discard("")
    return emails, phones


def _extract_google_person_emails_and_phones(
    person: Dict[str, Any],
) -> Tuple[Set[str], Set[str]]:
    """Return normalized email and last-10 phone sets for a Google Person dict."""
    emails = {
        _normalize_google_email(val)
        for _, val in extract_google_emails(person)
    }
    emails.discard("")
    phones = {
        _normalize_google_phone_last10(item.get("value"))
        for item in (person.get("phoneNumbers") or [])
        if isinstance(item, dict)
    }
    phones.discard("")
    return emails, phones


def _are_google_contact_endpoints_compatible(
    emails_a: Set[str],
    phones_a: Set[str],
    emails_b: Set[str],
    phones_b: Set[str],
) -> bool:
    """Return False when both sides have non-empty emails or phones that do not overlap."""
    if emails_a and emails_b and emails_a.isdisjoint(emails_b):
        return False
    if phones_a and phones_b and phones_a.isdisjoint(phones_b):
        return False
    return True


def index_google_person_into_connection_index(
    index: Dict[str, Dict[str, Any]],
    person: Dict[str, Any],
) -> None:
    """Insert a single Google Person dict into an existing connection index."""
    if not isinstance(person, dict):
        return
    meta = person.get("metadata")
    if isinstance(meta, dict) and meta.get("deleted"):
        return
    norm_res = normalize_google_resource_name(person.get("resourceName"))
    if not is_valid_google_person_resource(norm_res):
        return
    etag = extract_google_person_etag(person) or None
    clean_meta = _sanitize_google_person_metadata(meta if isinstance(meta, dict) else None)
    entry = (norm_res, etag)

    by_resource = index.setdefault("by_resource", {})
    by_metadata = index.setdefault("by_metadata", {})
    by_endpoints = index.setdefault("by_endpoints", {})
    by_email = index.setdefault("by_email", {})
    by_phone = index.setdefault("by_phone", {})
    by_name = index.setdefault("by_name", {})
    by_name_candidates = index.setdefault("by_name_candidates", {})

    by_resource.setdefault(norm_res, entry)
    if clean_meta is not None:
        by_metadata[norm_res] = clean_meta

    person_emails, person_phones = _extract_google_person_emails_and_phones(person)
    prev_ep = by_endpoints.get(norm_res)
    if prev_ep is not None:
        by_endpoints[norm_res] = (prev_ep[0] | person_emails, prev_ep[1] | person_phones)
    else:
        by_endpoints[norm_res] = (person_emails, person_phones)

    for norm_email in person_emails:
        by_email.setdefault(norm_email, entry)

    for norm_phone in person_phones:
        by_phone.setdefault(norm_phone, entry)

    first_name, last_name = extract_google_person_name(person)
    for norm_name in _google_name_cluster_keys(first_name, last_name):
        by_name.setdefault(norm_name, entry)
        cand_list = by_name_candidates.setdefault(norm_name, [])
        if all(existing_res != norm_res for existing_res, _ in cand_list):
            cand_list.append(entry)


def build_google_connection_index(
    connections: List[Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """Index Google connections by resourceName, CONTACT metadata, email, phone, and full name (first+last / last+first)."""
    index: Dict[str, Dict[str, Any]] = {
        "by_email": {},
        "by_phone": {},
        "by_name": {},
        "by_name_candidates": {},
        "by_endpoints": {},
        "by_resource": {},
        "by_metadata": {},
    }
    for person in connections or []:
        index_google_person_into_connection_index(index, person)
    return index


def get_google_connection_metadata(
    index: Dict[str, Dict[str, Any]],
    resource_name: Optional[str],
) -> Optional[Dict[str, Any]]:
    """Return cached CONTACT-only metadata for a resourceName from a connection index."""
    norm_res = normalize_google_resource_name(resource_name)
    if not norm_res:
        return None
    meta = (index.get("by_metadata") or {}).get(norm_res)
    return _sanitize_google_person_metadata(meta) if isinstance(meta, dict) else None


def match_google_connection(
    contact: CanonicalContact,
    index: Dict[str, Dict[str, Any]],
    claimed_resources: Optional[Set[str]] = None,
) -> Optional[Tuple[str, Optional[str], str]]:
    """Find an existing Google person matching a CanonicalContact by email, last-10 phone, or compatible full name."""
    c_emails, c_phones = _extract_canonical_emails_and_phones(contact)

    by_email = index.get("by_email") or {}
    for norm_email in c_emails:
        if norm_email in by_email:
            res, etag = by_email[norm_email]
            return res, etag, "email"

    by_phone = index.get("by_phone") or {}
    for norm_phone in c_phones:
        if norm_phone in by_phone:
            res, etag = by_phone[norm_phone]
            return res, etag, "phone"

    by_name = index.get("by_name") or {}
    by_name_candidates = index.get("by_name_candidates") or {}
    by_endpoints = index.get("by_endpoints") or {}
    for norm_name in _google_name_cluster_keys(contact.first_name, contact.last_name):
        candidates = list(by_name_candidates.get(norm_name) or [])
        if not candidates and norm_name in by_name:
            candidates = [by_name[norm_name]]
        for res, etag in candidates:
            if claimed_resources and res in claimed_resources:
                continue
            r_emails, r_phones = by_endpoints.get(res, (set(), set()))
            if not _are_google_contact_endpoints_compatible(c_emails, c_phones, r_emails, r_phones):
                continue
            return res, etag, "full_name"

    return None


def index_canonical_into_google_index(
    index: Dict[str, Dict[str, Any]],
    contact: CanonicalContact,
    resource_name: str,
    etag: Optional[str] = None,
) -> None:
    """Register a linked CanonicalContact's email/phone/name keys into a Google connection index."""
    norm_res = normalize_google_resource_name(resource_name)
    if not is_valid_google_person_resource(norm_res):
        return
    clean_etag = str(etag or "").strip() or None
    entry = (norm_res, clean_etag)
    by_resource = index.setdefault("by_resource", {})
    by_endpoints = index.setdefault("by_endpoints", {})
    by_email = index.setdefault("by_email", {})
    by_phone = index.setdefault("by_phone", {})
    by_name = index.setdefault("by_name", {})
    by_name_candidates = index.setdefault("by_name_candidates", {})
    by_resource.setdefault(norm_res, entry)
    c_emails, c_phones = _extract_canonical_emails_and_phones(contact)
    prev_ep = by_endpoints.get(norm_res)
    if prev_ep is not None:
        by_endpoints[norm_res] = (prev_ep[0] | c_emails, prev_ep[1] | c_phones)
    else:
        by_endpoints[norm_res] = (c_emails, c_phones)
    for norm_email in c_emails:
        by_email.setdefault(norm_email, entry)
    for norm_phone in c_phones:
        by_phone.setdefault(norm_phone, entry)
    for norm_name in _google_name_cluster_keys(contact.first_name, contact.last_name):
        by_name.setdefault(norm_name, entry)
        cand_list = by_name_candidates.setdefault(norm_name, [])
        if all(existing_res != norm_res for existing_res, _ in cand_list):
            cand_list.append(entry)


def google_person_to_canonical(person: Dict[str, Any]) -> Optional[CanonicalContact]:
    """Convert a Google People API person dict into a CanonicalContact linked to `google`."""
    if not isinstance(person, dict):
        return None
    meta = person.get("metadata")
    if isinstance(meta, dict) and meta.get("deleted"):
        return None
    norm_res = normalize_google_resource_name(person.get("resourceName"))
    if not is_valid_google_person_resource(norm_res):
        return None

    first_name, last_name = extract_google_person_name(person)
    nicknames = [n for n in (person.get("nicknames") or []) if isinstance(n, dict)]
    nick_name = str(nicknames[0].get("value") or "").strip() or None if nicknames else None
    company, title = extract_google_organization(person)

    emails: List[EmailEntry] = []
    for label, val in extract_google_emails(person):
        try:
            emails.append(EmailEntry(label=label, email=val))
        except Exception:
            pass

    phones: List[PhoneEntry] = []
    seen_phones: Set[str] = set()
    for item in person.get("phoneNumbers") or []:
        if not isinstance(item, dict):
            continue
        val = str(item.get("value") or "").strip()
        if not val or val in seen_phones:
            continue
        seen_phones.add(val)
        label = str(item.get("type") or "Mobile").strip().capitalize() or "Mobile"
        phones.append(PhoneEntry(label=label, number=val))

    addresses: List[AddressEntry] = []
    for item in person.get("addresses") or []:
        if not isinstance(item, dict):
            continue
        addresses.append(
            AddressEntry(
                label=str(item.get("type") or "Home").strip().capitalize() or "Home",
                street=item.get("streetAddress"),
                city=item.get("city"),
                state=item.get("region"),
                zip=item.get("postalCode"),
                country=item.get("country"),
                formatted=item.get("formattedValue"),
            )
        )

    bios = [b for b in (person.get("biographies") or []) if isinstance(b, dict)]
    notes = str(bios[0].get("value") or "").strip() or None if bios else None

    if not first_name and not last_name and not emails and not phones and not company:
        return None

    etag = extract_google_person_etag(person) or None
    contact = CanonicalContact(
        first_name=first_name or "Unknown",
        last_name=last_name,
        nick_name=nick_name,
        company=company,
        title=title,
        emails=emails,
        phones=phones,
        addresses=addresses,
        notes=notes,
        etag=etag,
    )
    cache_google_link_etag(
        contact,
        norm_res,
        etag,
        person_metadata=person.get("metadata") if isinstance(person.get("metadata"), dict) else None,
    )
    return contact


async def fetch_all_google_connections(
    client: httpx.AsyncClient,
    headers: Dict[str, str],
    person_fields: str = GOOGLE_PERSON_FIELDS,
) -> List[Dict[str, Any]]:
    """Fetch all existing Google connections via `people/me/connections` for duplicate prevention."""
    connections: List[Dict[str, Any]] = []
    page_token: Optional[str] = None
    while True:
        params: Dict[str, Any] = {
            "personFields": person_fields,
            "pageSize": 1000,
        }
        if page_token:
            params["pageToken"] = page_token
        resp = await _google_request(
            client,
            "GET",
            f"{PEOPLE_API_BASE}/people/me/connections",
            pace=False,
            context="Google People connections (dedupe index)",
            headers=headers,
            params=params,
        )
        if resp.status_code != 200:
            err_msg = format_google_api_error(resp, "Google People connections")
            log_event(
                "ERROR",
                "google",
                "push",
                err_msg,
                details={"status_code": resp.status_code, "response_body": (resp.text or "")[:1000]},
            )
            raise RuntimeError(err_msg)
        data = resp.json() or {}
        connections.extend(data.get("connections") or [])
        page_token = data.get("nextPageToken")
        if not page_token:
            break
    return connections


async def fetch_google_person_etag_and_metadata(
    client: httpx.AsyncClient,
    resource_name: str,
    headers: Dict[str, str],
) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """Fetch the latest `etag` and `metadata` for a Google Person resource via `people.get`."""
    norm_res = normalize_google_resource_name(resource_name)
    if not norm_res:
        return None, None
    resp = await _google_request(
        client,
        "GET",
        f"{PEOPLE_API_BASE}/{norm_res}",
        pace=True,
        context="Google People get etag",
        params={"personFields": "metadata"},
        headers=headers,
    )
    if resp.status_code == 200:
        try:
            data = resp.json() or {}
            etag = extract_google_person_etag(data) or None
            meta = _sanitize_google_person_metadata(data.get("metadata"))
            return etag, meta
        except Exception:
            return None, None
    return None, None


async def fetch_google_person_etag(
    client: httpx.AsyncClient,
    resource_name: str,
    headers: Dict[str, str],
) -> Optional[str]:
    """Fetch the latest `etag` for a Google Person resource via `people.get` (only on stale/missing etag)."""
    etag, _ = await fetch_google_person_etag_and_metadata(client, resource_name, headers)
    return etag


async def fetch_google_person_etags_batch(
    client: httpx.AsyncClient,
    resource_names: List[str],
    headers: Dict[str, str],
    contacts_by_res: Optional[Dict[str, CanonicalContact]] = None,
    etag_cache: Optional[Dict[str, str]] = None,
    metadata_cache: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, str]:
    """Refresh ETags and `metadata.sources` in chunks of 50 via `GET /v1/people:batchGet?personFields=metadata&resourceNames=...`."""
    unique_names: List[str] = []
    seen: Set[str] = set()
    for raw in resource_names or []:
        norm = normalize_google_resource_name(raw)
        if norm and norm not in seen:
            seen.add(norm)
            unique_names.append(norm)

    refreshed: Dict[str, str] = {}
    if not unique_names:
        return refreshed

    for start in range(0, len(unique_names), GOOGLE_BATCH_GET_CHUNK_SIZE):
        chunk = unique_names[start : start + GOOGLE_BATCH_GET_CHUNK_SIZE]
        params: List[Tuple[str, str]] = [("personFields", "metadata")] + [
            ("resourceNames", rn) for rn in chunk
        ]
        resp = await _google_request(
            client,
            "GET",
            "https://people.googleapis.com/v1/people:batchGet",
            pace=True,
            context="Google People batchGet etags",
            params=params,
            headers=headers,
        )
        if resp.status_code != 200:
            log_event(
                "WARN",
                "google",
                "push",
                f"{format_google_api_error(resp, 'Google People batchGet etags')} (chunk_size={len(chunk)}).",
                details={"status_code": resp.status_code, "chunk_size": len(chunk)},
            )
            continue
        try:
            payload = resp.json() or {}
        except Exception:
            continue
        for item in payload.get("responses") or []:
            if not isinstance(item, dict):
                continue
            http_code = int(item.get("httpStatusCode") or 200)
            if not (200 <= http_code < 300):
                continue
            person_obj = item.get("person")
            if not isinstance(person_obj, dict):
                continue
            clean_meta = _sanitize_google_person_metadata(person_obj.get("metadata"))
            etag = extract_google_person_etag(person_obj)
            if not etag:
                continue
            req_res = normalize_google_resource_name(item.get("requestedResourceName"))
            person_res = normalize_google_resource_name(person_obj.get("resourceName") or req_res)
            for key in {k for k in (req_res, person_res) if k}:
                refreshed[key] = etag
                if etag_cache is not None:
                    etag_cache[key] = etag
                if metadata_cache is not None and clean_meta is not None:
                    metadata_cache[key] = clean_meta
                if contacts_by_res and key in contacts_by_res:
                    cache_google_link_etag(
                        contacts_by_res[key],
                        person_res or key,
                        etag,
                        person_metadata=clean_meta,
                    )
    return refreshed


def _google_person_field_score(person: Dict[str, Any]) -> int:
    score = 0
    for key in (
        "names",
        "nicknames",
        "emailAddresses",
        "phoneNumbers",
        "addresses",
        "organizations",
        "biographies",
        "memberships",
    ):
        val = person.get(key)
        if isinstance(val, list):
            score += len(val)
    return score


def _google_person_has_photo(person: Dict[str, Any]) -> bool:
    for p in person.get("photos") or []:
        if isinstance(p, dict) and not p.get("default") and str(p.get("url") or "").strip():
            return True
    return False


def _google_name_cluster_keys(first_name: Optional[str], last_name: Optional[str]) -> List[str]:
    """Return normalized full-name keys (`first + last` and `last + first`) for clustering."""
    first = str(first_name or "").strip()
    last = str(last_name or "").strip()
    fwd = _normalize_google_full_name(first, last)
    if not fwd:
        return []
    keys = [fwd]
    if first and last:
        rev = _normalize_google_full_name(last, first)
        if rev and rev != fwd:
            keys.append(rev)
    return keys


def _merge_google_person_fields(
    winner: Dict[str, Any],
    duplicates: List[Dict[str, Any]],
) -> Set[str]:
    """Merge missing names, emails, phones, company/title, addresses, and notes onto winner."""
    changed_fields: Set[str] = set()

    w_first, w_last = extract_google_person_name(winner)
    if not _normalize_google_full_name(w_first, w_last):
        for dup in duplicates:
            df, dl = extract_google_person_name(dup)
            if _normalize_google_full_name(df, dl):
                name_entry: Dict[str, str] = {}
                if df:
                    name_entry["givenName"] = df
                if dl:
                    name_entry["familyName"] = dl
                if name_entry:
                    winner["names"] = [name_entry]
                    changed_fields.add("names")
                    break

    if not any(
        isinstance(n, dict) and str(n.get("value") or "").strip()
        for n in (winner.get("nicknames") or [])
    ):
        for dup in duplicates:
            for n in dup.get("nicknames") or []:
                if isinstance(n, dict) and str(n.get("value") or "").strip():
                    winner["nicknames"] = [{"value": str(n["value"]).strip()}]
                    changed_fields.add("nicknames")
                    break
            if "nicknames" in changed_fields:
                break

    existing_emails: Set[str] = set()
    clean_winner_emails: List[Dict[str, Any]] = []
    for item in winner.get("emailAddresses") or []:
        if not isinstance(item, dict):
            continue
        val = str(item.get("value") or "").strip()
        ne = _normalize_google_email(val)
        if ne and ne not in existing_emails:
            existing_emails.add(ne)
            entry: Dict[str, Any] = {"value": val}
            if item.get("type"):
                entry["type"] = item["type"]
            clean_winner_emails.append(entry)
    added_email = False
    for dup in duplicates:
        for item in dup.get("emailAddresses") or []:
            if not isinstance(item, dict):
                continue
            val = str(item.get("value") or "").strip()
            ne = _normalize_google_email(val)
            if ne and ne not in existing_emails:
                existing_emails.add(ne)
                entry = {"value": val}
                if item.get("type"):
                    entry["type"] = item["type"]
                clean_winner_emails.append(entry)
                added_email = True
    if added_email:
        winner["emailAddresses"] = clean_winner_emails
        changed_fields.add("emailAddresses")

    existing_phones: Set[str] = set()
    clean_winner_phones: List[Dict[str, Any]] = []
    for item in winner.get("phoneNumbers") or []:
        if not isinstance(item, dict):
            continue
        val = str(item.get("value") or "").strip()
        np = _normalize_google_phone_last10(val) or re.sub(r"\D", "", val)
        if np and np not in existing_phones:
            existing_phones.add(np)
            entry = {"value": val}
            if item.get("type"):
                entry["type"] = item["type"]
            clean_winner_phones.append(entry)
    added_phone = False
    for dup in duplicates:
        for item in dup.get("phoneNumbers") or []:
            if not isinstance(item, dict):
                continue
            val = str(item.get("value") or "").strip()
            np = _normalize_google_phone_last10(val) or re.sub(r"\D", "", val)
            if np and np not in existing_phones:
                existing_phones.add(np)
                entry = {"value": val}
                if item.get("type"):
                    entry["type"] = item["type"]
                clean_winner_phones.append(entry)
                added_phone = True
    if added_phone:
        winner["phoneNumbers"] = clean_winner_phones
        changed_fields.add("phoneNumbers")

    w_company, w_title = extract_google_organization(winner)
    if not w_company or not w_title:
        merged_company = w_company
        merged_title = w_title
        for dup in duplicates:
            d_company, d_title = extract_google_organization(dup)
            if not merged_company and d_company:
                merged_company = d_company
            if not merged_title and d_title:
                merged_title = d_title
            if merged_company and merged_title:
                break
        if (merged_company != w_company or merged_title != w_title) and (merged_company or merged_title):
            org_entry: Dict[str, str] = {}
            if merged_company:
                org_entry["name"] = merged_company
            if merged_title:
                org_entry["title"] = merged_title
            winner["organizations"] = [org_entry]
            changed_fields.add("organizations")

    if not any(isinstance(a, dict) and any(str(v or "").strip() for k, v in a.items() if k != "metadata") for a in (winner.get("addresses") or [])):
        for dup in duplicates:
            dup_addrs = [
                {k: v for k, v in a.items() if k != "metadata"}
                for a in (dup.get("addresses") or [])
                if isinstance(a, dict) and any(str(v or "").strip() for k, v in a.items() if k != "metadata")
            ]
            if dup_addrs:
                winner["addresses"] = dup_addrs
                changed_fields.add("addresses")
                break

    if not any(isinstance(b, dict) and str(b.get("value") or "").strip() for b in (winner.get("biographies") or [])):
        for dup in duplicates:
            for b in dup.get("biographies") or []:
                if isinstance(b, dict) and str(b.get("value") or "").strip():
                    winner["biographies"] = [
                        {"value": str(b["value"]).strip(), "contentType": b.get("contentType") or "TEXT_PLAIN"}
                    ]
                    changed_fields.add("biographies")
                    break
            if "biographies" in changed_fields:
                break

    existing_groups: Set[str] = set()
    merged_memberships: List[Dict[str, Any]] = []
    for m in winner.get("memberships") or []:
        if not isinstance(m, dict):
            continue
        cgm = m.get("contactGroupMembership")
        grn = str(cgm.get("contactGroupResourceName") or "").strip() if isinstance(cgm, dict) else ""
        if grn:
            existing_groups.add(grn)
        merged_memberships.append(m)
    for dup in duplicates:
        for m in dup.get("memberships") or []:
            if not isinstance(m, dict):
                continue
            cgm = m.get("contactGroupMembership")
            grn = str(cgm.get("contactGroupResourceName") or "").strip() if isinstance(cgm, dict) else ""
            if grn and grn not in existing_groups:
                existing_groups.add(grn)
                merged_memberships.append(m)
    if merged_memberships:
        winner["memberships"] = merged_memberships

    return changed_fields


def relink_contacts_to_consolidated_google_winners(
    contacts: Optional[List[CanonicalContact]],
    winner_clusters: List[Tuple[Dict[str, Any], Set[str]]],
) -> int:
    """Re-link every ContactsCraft contact matching a consolidated winner or deleted loser to the winner + fresh etag."""
    if not contacts or not winner_clusters:
        return 0
    relinked_count = 0
    for winner_person, raw_losers in winner_clusters:
        if not isinstance(winner_person, dict):
            continue
        winner_res = normalize_google_resource_name(winner_person.get("resourceName"))
        if not is_valid_google_person_resource(winner_res):
            continue
        fresh_etag = extract_google_person_etag(winner_person) or None
        fresh_meta = _sanitize_google_person_metadata(winner_person.get("metadata"))
        loser_set = {
            normalize_google_resource_name(r)
            for r in (raw_losers or set())
            if normalize_google_resource_name(r)
        }
        loser_set.discard(winner_res)

        winner_emails, winner_phones = _extract_google_person_emails_and_phones(winner_person)
        w_first, w_last = extract_google_person_name(winner_person)
        winner_names = set(_google_name_cluster_keys(w_first, w_last))

        def _apply_relink(contact: CanonicalContact, cur_res: str, match_reason: str) -> None:
            nonlocal relinked_count
            prev_etag = get_google_link_etag(contact.links.get("google"))
            cache_google_link_etag(
                contact,
                winner_res,
                fresh_etag or prev_etag or None,
                person_metadata=fresh_meta,
            )
            if cur_res != winner_res:
                relinked_count += 1
                log_event(
                    "INFO",
                    "google",
                    "dedupe",
                    (
                        f"Re-linked contact {str(contact.id)[:8]} from {cur_res or 'unlinked'} "
                        f"to consolidated Google winner {winner_res} ({match_reason})."
                    ),
                    details={
                        "contact_id": str(contact.id),
                        "previous_resource_name": cur_res or None,
                        "winner_resource_name": winner_res,
                        "match_reason": match_reason,
                    },
                )

        # Pass 1: exact remote_id / deleted_loser / email / phone matches.
        winner_claimed = False
        matched_cids: Set[str] = set()
        for contact in contacts:
            cur_res = normalize_google_resource_name(_contact_google_resource(contact))
            c_emails, c_phones = _extract_canonical_emails_and_phones(contact)
            match_reason: Optional[str] = None
            if cur_res and cur_res in loser_set:
                match_reason = "deleted_loser_remote_id"
            elif cur_res == winner_res:
                match_reason = "winner_remote_id"
            elif c_emails & winner_emails:
                match_reason = "email"
            elif c_phones & winner_phones:
                match_reason = "phone"

            if match_reason is None:
                continue
            winner_claimed = True
            matched_cids.add(str(contact.id))
            _apply_relink(contact, cur_res, match_reason)

        # Pass 2: full_name fallback ONLY if winner_res is unclaimed, contact has no different
        # valid Google resourceName, and endpoints (emails/phones) are compatible.
        if not winner_claimed and winner_names:
            for contact in contacts:
                if str(contact.id) in matched_cids:
                    continue
                cur_res = normalize_google_resource_name(_contact_google_resource(contact))
                if is_valid_google_person_resource(cur_res) and cur_res != winner_res and cur_res not in loser_set:
                    continue
                c_emails, c_phones = _extract_canonical_emails_and_phones(contact)
                if not _are_google_contact_endpoints_compatible(
                    c_emails, c_phones, winner_emails, winner_phones
                ):
                    continue
                if any(
                    nk in winner_names
                    for nk in _google_name_cluster_keys(contact.first_name, contact.last_name)
                ):
                    _apply_relink(contact, cur_res, "full_name")
                    break
    return relinked_count


async def consolidate_google_duplicate_connections(
    client: httpx.AsyncClient,
    headers: Dict[str, str],
    connections: List[Dict[str, Any]],
    existing_contacts: Optional[List[CanonicalContact]] = None,
    sync_mode: str = "two_way",
    winner_clusters_out: Optional[List[Tuple[Dict[str, Any], Set[str]]]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Cluster Google connections by email/phone/name, merge onto winner, and batchDeleteContacts in two_way."""
    if not connections:
        return connections, []
    norm_mode = str(sync_mode or "two_way").strip().lower()

    by_res: Dict[str, str] = {}
    linked_res_by_cid: Dict[str, str] = {}
    by_email: Dict[str, Set[str]] = {}
    by_phone: Dict[str, Set[str]] = {}
    by_name: Dict[str, Set[str]] = {}
    contact_endpoints_by_cid: Dict[str, Tuple[Set[str], Set[str]]] = {}

    for c in existing_contacts or []:
        cid = str(c.id)
        res = normalize_google_resource_name(_contact_google_resource(c))
        if is_valid_google_person_resource(res):
            by_res[res] = cid
            linked_res_by_cid[cid] = res
        c_emails, c_phones = _extract_canonical_emails_and_phones(c)
        contact_endpoints_by_cid[cid] = (c_emails, c_phones)
        for ne in c_emails:
            by_email.setdefault(ne, set()).add(cid)
        for np in c_phones:
            by_phone.setdefault(np, set()).add(cid)
        for nk in _google_name_cluster_keys(c.first_name, c.last_name):
            by_name.setdefault(nk, set()).add(cid)

    n = len(connections)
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
    email_first: Dict[str, int] = {}
    phone_first: Dict[str, int] = {}
    name_indices: Dict[str, List[int]] = {}
    person_endpoints: List[Tuple[Set[str], Set[str]]] = [(set(), set())] * n
    resolved_cids: List[Optional[str]] = [None] * n
    active_res_list: List[str] = [""] * n

    for idx, person in enumerate(connections):
        if not isinstance(person, dict):
            continue
        meta = person.get("metadata")
        if isinstance(meta, dict) and meta.get("deleted"):
            continue
        norm_res = normalize_google_resource_name(person.get("resourceName"))
        if not is_valid_google_person_resource(norm_res):
            continue
        active_res_list[idx] = norm_res
        canonical = google_person_to_canonical(person)
        if canonical is None:
            continue

        p_emails, p_phones = _extract_canonical_emails_and_phones(canonical)
        person_endpoints[idx] = (p_emails, p_phones)

        matched_cid: Optional[str] = by_res.get(norm_res)
        if matched_cid is None:
            for ne in p_emails:
                cids = by_email.get(ne)
                if cids and len(cids) == 1:
                    matched_cid = next(iter(cids))
                    break
        if matched_cid is None:
            for np in p_phones:
                cids = by_phone.get(np)
                if cids and len(cids) == 1:
                    matched_cid = next(iter(cids))
                    break
        name_keys = _google_name_cluster_keys(canonical.first_name, canonical.last_name)
        if matched_cid is None:
            for nk in name_keys:
                cids = by_name.get(nk)
                if cids and len(cids) == 1:
                    cand_cid = next(iter(cids))
                    cand_emails, cand_phones = contact_endpoints_by_cid.get(cand_cid, (set(), set()))
                    if _are_google_contact_endpoints_compatible(
                        p_emails, p_phones, cand_emails, cand_phones
                    ):
                        matched_cid = cand_cid
                        break

        resolved_cids[idx] = matched_cid
        if matched_cid is not None:
            if matched_cid in cid_first_idx:
                _union(cid_first_idx[matched_cid], idx)
            else:
                cid_first_idx[matched_cid] = idx

        for ne in p_emails:
            if ne in email_first:
                _union(email_first[ne], idx)
            else:
                email_first[ne] = idx

        for np in p_phones:
            if np in phone_first:
                _union(phone_first[np], idx)
            else:
                phone_first[np] = idx

        for nk in name_keys:
            prev_list = name_indices.setdefault(nk, [])
            for prev_idx in prev_list:
                prev_emails, prev_phones = person_endpoints[prev_idx]
                if not _are_google_contact_endpoints_compatible(
                    p_emails, p_phones, prev_emails, prev_phones
                ):
                    continue
                prev_cid = resolved_cids[prev_idx]
                if matched_cid is not None and prev_cid is not None and matched_cid != prev_cid:
                    continue
                _union(prev_idx, idx)
            prev_list.append(idx)

    groups_map: Dict[int, List[int]] = {}
    for idx in range(n):
        if active_res_list[idx]:
            groups_map.setdefault(_find(idx), []).append(idx)

    dropped_indices: Set[int] = set()
    to_delete_res: List[str] = []
    to_delete_seen: Set[str] = set()
    winner_updates: List[Tuple[int, str, Set[str]]] = []
    consolidated_clusters: List[Tuple[int, str, Set[str]]] = []

    for indices in groups_map.values():
        if len(indices) < 2:
            continue
        preferred_res: Set[str] = set()
        for i in indices:
            cid = resolved_cids[i]
            if cid and cid in linked_res_by_cid:
                preferred_res.add(linked_res_by_cid[cid])
        scored: List[Tuple[Tuple[int, int, int, int], int]] = []
        for i in indices:
            res = active_res_list[i]
            person = connections[i]
            is_linked = 1 if res in preferred_res else 0
            has_photo = 1 if _google_person_has_photo(person) else 0
            scored.append(((is_linked, has_photo, _google_person_field_score(person), -i), i))
        scored.sort(reverse=True)
        winner_idx = scored[0][1]
        winner_res = active_res_list[winner_idx]
        winner_person = connections[winner_idx]
        dup_people = [connections[dup_idx] for _, dup_idx in scored[1:]]
        changed_fields = _merge_google_person_fields(winner_person, dup_people)
        writable_changed = changed_fields & set(GOOGLE_WRITABLE_PERSON_FIELDS)
        if writable_changed:
            winner_updates.append((winner_idx, winner_res, writable_changed))
        cluster_losers: Set[str] = set()
        for _, dup_idx in scored[1:]:
            dropped_indices.add(dup_idx)
            dup_res = active_res_list[dup_idx]
            if dup_res and dup_res != winner_res:
                cluster_losers.add(dup_res)
                if dup_res not in to_delete_seen:
                    to_delete_seen.add(dup_res)
                    to_delete_res.append(dup_res)
        consolidated_clusters.append((winner_idx, winner_res, cluster_losers))

    if norm_mode == "two_way" and winner_updates:
        update_buckets: Dict[str, List[Tuple[int, str, Dict[str, Any]]]] = {}
        for winner_idx, winner_res, writable_changed in winner_updates:
            winner_person = connections[winner_idx]
            w_etag = extract_google_person_etag(winner_person)
            if not w_etag:
                continue
            mask_list = [f for f in GOOGLE_WRITABLE_PERSON_FIELDS if f in writable_changed and f in winner_person]
            if not mask_list:
                continue
            payload = {f: winner_person[f] for f in mask_list}
            payload["resourceName"] = winner_res
            payload = _apply_refreshed_google_etag_and_metadata(
                payload,
                w_etag,
                winner_person.get("metadata") if isinstance(winner_person.get("metadata"), dict) else None,
            )
            update_buckets.setdefault(",".join(mask_list), []).append((winner_idx, winner_res, payload))

        for update_mask, bucket in update_buckets.items():
            for start in range(0, len(bucket), GOOGLE_BATCH_UPDATE_CHUNK_SIZE):
                chunk = bucket[start : start + GOOGLE_BATCH_UPDATE_CHUNK_SIZE]
                contacts_map = {res: pl for _, res, pl in chunk}
                try:
                    upd_resp = await _google_request(
                        client,
                        "POST",
                        f"{PEOPLE_API_BASE}/people:batchUpdateContacts",
                        pace=True,
                        context="Google People duplicate winner merge",
                        headers=headers,
                        json={"contacts": contacts_map, "updateMask": update_mask, "readMask": "metadata"},
                    )
                    if upd_resp.status_code == 200:
                        upd_result = (upd_resp.json() or {}).get("updateResult") or {}
                        for winner_idx, winner_res, _ in chunk:
                            item_res = upd_result.get(winner_res)
                            if isinstance(item_res, dict) and isinstance(item_res.get("person"), dict):
                                p_out = item_res["person"]
                                if p_out.get("etag"):
                                    connections[winner_idx]["etag"] = p_out["etag"]
                                if isinstance(p_out.get("metadata"), dict):
                                    connections[winner_idx]["metadata"] = p_out["metadata"]
                    else:
                        log_event(
                            "WARN",
                            "google",
                            "dedupe",
                            format_google_api_error(upd_resp, "Google People duplicate winner merge"),
                            details={"status_code": upd_resp.status_code, "chunk_size": len(chunk)},
                        )
                except Exception as exc:
                    log_event(
                        "WARN",
                        "google",
                        "dedupe",
                        f"Google People duplicate winner merge failed: {exc}",
                    )

    deleted_ids: List[str] = []
    deleted_set: Set[str] = set()
    failed_deletes: List[str] = []
    if norm_mode == "two_way" and to_delete_res:
        batch_limit = min(max(1, int(GOOGLE_BATCH_DELETE_CHUNK_SIZE)), 500)
        for start in range(0, len(to_delete_res), batch_limit):
            raw_chunk = to_delete_res[start : start + batch_limit]
            chunk = [
                r if str(r).startswith("people/") else f"people/{r}"
                for r in raw_chunk
                if str(r).strip()
            ]
            if not chunk:
                continue
            batch_resp = await _google_request(
                client,
                "POST",
                f"{PEOPLE_API_BASE}/people:batchDeleteContacts",
                pace=True,
                context="Google People duplicate batchDeleteContacts",
                headers=headers,
                json={"resourceNames": chunk},
            )
            if 200 <= batch_resp.status_code < 300:
                for dup_res in chunk:
                    if dup_res not in deleted_set:
                        deleted_set.add(dup_res)
                        deleted_ids.append(dup_res)
                continue
            batch_body = (getattr(batch_resp, "text", "") or "").strip()
            log_event(
                "ERROR",
                "google",
                "dedupe",
                f"Google People batchDeleteContacts failed: HTTP {batch_resp.status_code} body={batch_body[:2000]!r}; falling back to individual deleteContact",
                details={
                    "status_code": batch_resp.status_code,
                    "response_body": batch_body[:2000],
                    "chunk_size": len(chunk),
                },
                category="sync",
            )
            for dup_res in chunk:
                del_resp = await _google_request(
                    client,
                    "DELETE",
                    f"{PEOPLE_API_BASE}/{dup_res}:deleteContact",
                    pace=True,
                    context="Google People duplicate deleteContact",
                    headers=headers,
                )
                if 200 <= del_resp.status_code < 300 or del_resp.status_code == 404:
                    if dup_res not in deleted_set:
                        deleted_set.add(dup_res)
                        deleted_ids.append(dup_res)
                else:
                    failed_deletes.append(dup_res)
                    del_body = (getattr(del_resp, "text", "") or "").strip()
                    log_event(
                        "ERROR",
                        "google",
                        "dedupe",
                        f"Google People deleteContact failed for {dup_res}: HTTP {del_resp.status_code} body={del_body[:2000]!r}",
                        details={
                            "duplicate_resource_name": dup_res,
                            "status_code": del_resp.status_code,
                            "response_body": del_body[:2000],
                        },
                        category="sync",
                    )

    if consolidated_clusters:
        winner_clusters: List[Tuple[Dict[str, Any], Set[str]]] = []
        for winner_idx, _, cluster_losers in consolidated_clusters:
            effective_losers = (
                (cluster_losers & deleted_set) if norm_mode == "two_way" else set(cluster_losers)
            )
            winner_clusters.append((connections[winner_idx], effective_losers))
        if winner_clusters_out is not None:
            winner_clusters_out.extend(winner_clusters)
        if existing_contacts:
            relink_contacts_to_consolidated_google_winners(existing_contacts, winner_clusters)

    if failed_deletes:
        log_event(
            "ERROR",
            "google",
            "dedupe",
            f"Google duplicate cleanup incomplete for {len(dropped_indices)} contact(s): {len(failed_deletes)} remote delete(s) failed ({len(deleted_ids)} succeeded)",
            details={
                "consolidated_count": len(dropped_indices),
                "deleted_count": len(deleted_ids),
                "failed_count": len(failed_deletes),
                "failed_resource_names": failed_deletes[:50],
            },
            category="sync",
        )
    elif deleted_ids:
        log_event(
            "INFO",
            "google",
            "dedupe",
            f"Clustered and consolidated {len(dropped_indices)} duplicate Google contact(s) (deleted {len(deleted_ids)} on Google)",
            details={
                "consolidated_count": len(dropped_indices),
                "deleted_count": len(deleted_ids),
                "deleted_resource_names": deleted_ids[:50],
            },
            category="sync",
        )
    elif dropped_indices:
        log_event(
            "INFO",
            "google",
            "dedupe",
            f"Clustered and consolidated {len(dropped_indices)} duplicate Google contact(s) in-memory (no remote deletes executed)",
            details={"consolidated_count": len(dropped_indices)},
            category="sync",
        )

    filtered = [
        p
        for idx, p in enumerate(connections)
        if idx not in dropped_indices and (not active_res_list[idx] or active_res_list[idx] not in deleted_set)
    ]
    return filtered, deleted_ids


def _google_person_display_name(person: Dict[str, Any], fallback: str = "") -> str:
    if isinstance(person, dict):
        names = person.get("names") or []
        if names and isinstance(names[0], dict):
            dn = str(names[0].get("displayName") or "").strip()
            if dn:
                return dn
            given = str(names[0].get("givenName") or "").strip()
            family = str(names[0].get("familyName") or "").strip()
            combined = " ".join(p for p in (given, family) if p)
            if combined:
                return combined
        emails = person.get("emailAddresses") or []
        if emails and isinstance(emails[0], dict) and emails[0].get("value"):
            return str(emails[0]["value"]).strip()
        phones = person.get("phoneNumbers") or []
        if phones and isinstance(phones[0], dict) and phones[0].get("value"):
            return str(phones[0]["value"]).strip()
    return fallback


def _canonical_contact_label(contact: CanonicalContact) -> str:
    full = " ".join(
        p for p in (str(contact.first_name or "").strip(), str(contact.last_name or "").strip()) if p
    )
    if full:
        return full
    if contact.company:
        return str(contact.company).strip()
    if contact.emails:
        return str(contact.emails[0].value).strip()
    if contact.phones:
        return str(contact.phones[0].value).strip()
    return str(contact.id)[:8]


def _read_env_value(key: str) -> Optional[str]:
    direct = os.environ.get(key)
    if direct and direct.strip():
        return direct.strip()
    for env_file in (REPO_ROOT / ".env", BRIDGE_DIR / ".env"):
        if not env_file.is_file():
            continue
        try:
            for raw_line in env_file.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() == key:
                    cleaned = v.strip().strip('"').strip("'")
                    if cleaned:
                        return cleaned
        except OSError:
            continue
    return None


def _fetch_google_profile_email(access_token: str) -> Optional[str]:
    if not access_token:
        return None
    try:
        ui_resp = httpx.get(
            "https://www.googleapis.com/oauth2/v2/userinfo",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=10.0,
        )
        if ui_resp.status_code == 200:
            ui_data = ui_resp.json()
            if ui_data.get("email"):
                return str(ui_data["email"]).strip()
    except Exception:
        pass
    try:
        resp = httpx.get(
            f"{PEOPLE_API_BASE}/people/me",
            headers={"Authorization": f"Bearer {access_token}"},
            params={"personFields": "emailAddresses,names"},
            timeout=10.0,
        )
        if resp.status_code == 200:
            data = resp.json()
            emails = data.get("emailAddresses") or []
            if emails and emails[0].get("value"):
                return str(emails[0]["value"]).strip()
    except Exception:
        pass
    return None


def start_browser_oauth(
    client_id: Optional[str] = None,
    client_secret: Optional[str] = None,
    credentials_path: Optional[str] = None,
    token_path: Optional[str] = None,
    scopes: Optional[List[str]] = None,
    port: int = 0,
    open_browser: bool = True,
) -> Dict[str, Any]:
    """Run Google OAuth 2.0 loopback flow in the user's browser on http://127.0.0.1.

    Reads GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET from arguments, environment / .env,
    or falls back to bridge/credentials.json. Saves the resulting token.json inside
    bridge/.state/.
    """
    if InstalledAppFlow is None:
        raise RuntimeError(
            "google-auth-oauthlib is not installed; install it in bridge/.venv to use browser OAuth."
        )

    effective_scopes = list(scopes or GOOGLE_OAUTH_SCOPES)
    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
    resolved_client_id = (client_id or "").strip() or _read_env_value("GOOGLE_CLIENT_ID")
    resolved_client_secret = (client_secret or "").strip() or _read_env_value("GOOGLE_CLIENT_SECRET")
    cred_file = Path(credentials_path) if credentials_path else DEFAULT_GOOGLE_CREDENTIALS_PATH

    if resolved_client_id and resolved_client_secret:
        client_config = {
            "installed": {
                "client_id": resolved_client_id,
                "client_secret": resolved_client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
                "redirect_uris": ["http://127.0.0.1"],
            }
        }
        flow = InstalledAppFlow.from_client_config(client_config, scopes=effective_scopes)
    elif cred_file.is_file():
        flow = InstalledAppFlow.from_client_secrets_file(str(cred_file), scopes=effective_scopes)
    else:
        raise ValueError(
            "Google OAuth credentials not configured. Set GOOGLE_CLIENT_ID and "
            "GOOGLE_CLIENT_SECRET in .env (or OAuth App Config), or place bridge/credentials.json."
        )

    creds = flow.run_local_server(
        host="127.0.0.1",
        port=port,
        open_browser=open_browser,
        authorization_prompt_message="Opening browser for Google Contacts authorization...",
        success_message="ContactsCraft is now connected to Google Contacts. You can close this tab.",
    )

    resolved_token_path = Path(token_path) if token_path else DEFAULT_GOOGLE_TOKEN_PATH
    _atomic_write_text(resolved_token_path, creds.to_json())

    access_token = str(creds.token or "")
    email = _fetch_google_profile_email(access_token)
    expiry_dt = getattr(creds, "expiry", None)
    expires_at: Optional[float] = None
    expiry_iso: Optional[str] = None
    if expiry_dt is not None:
        exp_utc = (
            expiry_dt.replace(tzinfo=datetime.timezone.utc)
            if expiry_dt.tzinfo is None
            else expiry_dt.astimezone(datetime.timezone.utc)
        )
        expires_at = exp_utc.timestamp()
        expiry_iso = exp_utc.isoformat()
    return {
        "access_token": access_token,
        "refresh_token": getattr(creds, "refresh_token", None),
        "token_uri": getattr(creds, "token_uri", None) or "https://oauth2.googleapis.com/token",
        "client_id": getattr(creds, "client_id", resolved_client_id),
        "client_secret": getattr(creds, "client_secret", resolved_client_secret),
        "scopes": list(getattr(creds, "scopes", None) or effective_scopes),
        "token_path": str(resolved_token_path),
        "expiry": expiry_iso,
        "expires_at": expires_at,
        "email": email,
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


def _stable_google_group_uuid(resource_name: str, fallback_name: str = "") -> uuid.UUID:
    seed = (resource_name or "").strip() or f"name:{fallback_name.strip().lower()}"
    return uuid.uuid5(uuid.NAMESPACE_DNS, f"google-contact-group:{seed}")


def is_user_contact_group(raw_group: Dict[str, Any]) -> bool:
    """Return True if a Google contactGroup dict is an active USER_CONTACT_GROUP label."""
    if not isinstance(raw_group, dict):
        return False
    group_type = str(raw_group.get("groupType") or "").strip()
    if group_type != USER_CONTACT_GROUP_TYPE or group_type == SYSTEM_CONTACT_GROUP_TYPE:
        return False
    metadata = raw_group.get("metadata") or {}
    if metadata.get("deleted") is True:
        return False
    name = (raw_group.get("name") or raw_group.get("formattedName") or "").strip()
    resource_name = (raw_group.get("resourceName") or "").strip()
    if not name or not resource_name or resource_name in _SYSTEM_GROUP_RESOURCES:
        return False
    return True


def extract_person_group_resource_names(person: Dict[str, Any]) -> List[str]:
    """Extract `contactGroups/<id>` resource names from a Google Person payload."""
    resources: List[str] = []
    seen: Set[str] = set()
    for membership in person.get("memberships") or []:
        if not isinstance(membership, dict):
            continue
        cgm = membership.get("contactGroupMembership")
        if not isinstance(cgm, dict):
            continue
        res = (cgm.get("contactGroupResourceName") or "").strip()
        if not res:
            gid = (cgm.get("contactGroupId") or "").strip()
            if gid:
                res = gid if gid.startswith("contactGroups/") else f"contactGroups/{gid}"
        if res and res not in seen:
            seen.add(res)
            resources.append(res)
    return resources


def _contact_google_resource(contact: CanonicalContact) -> Optional[str]:
    link = contact.links.get("google")
    ref = (link.remote_id if link else None) or contact.source_accounts.get("google")
    if ref and str(ref).strip():
        return str(ref).strip()
    return None


def _build_google_resource_index(contacts: List[CanonicalContact]) -> Dict[str, uuid.UUID]:
    index: Dict[str, uuid.UUID] = {}
    for contact in contacts:
        res = _contact_google_resource(contact)
        if res:
            index[res] = contact.id
            if res.startswith("people/"):
                index[res[len("people/"):]] = contact.id
    return index


def google_group_to_contact_group(
    raw_group: Dict[str, Any],
    resource_to_contact_id: Optional[Dict[str, uuid.UUID]] = None,
    existing_group: Optional[ContactGroup] = None,
) -> Optional[ContactGroup]:
    """Convert a Google `USER_CONTACT_GROUP` payload into a canonical `ContactGroup`."""
    if not is_user_contact_group(raw_group):
        return None

    resource_name = str(raw_group["resourceName"]).strip()
    name = str(raw_group.get("name") or raw_group.get("formattedName") or "").strip()
    group_id = existing_group.id if existing_group is not None else _stable_google_group_uuid(resource_name, name)

    members: List[uuid.UUID] = []
    seen_ids: Set[uuid.UUID] = set()
    if resource_to_contact_id:
        for member_res in raw_group.get("memberResourceNames") or []:
            res_key = str(member_res).strip()
            cid = resource_to_contact_id.get(res_key)
            if cid is None and res_key.startswith("people/"):
                cid = resource_to_contact_id.get(res_key[len("people/"):])
            if cid is not None and cid not in seen_ids:
                seen_ids.add(cid)
                members.append(cid)
    group_id = existing_group.id if existing_group is not None else _stable_google_group_uuid(resource_name)
    merged_remote_ids = dict(existing_group.remote_ids or {}) if existing_group is not None else {}
    merged_remote_ids["google"] = resource_name
    origin = existing_group.origin if existing_group is not None else "sync"
    return ContactGroup(
        id=group_id,
        name=name,
        origin=origin,
        provider="google",
        remote_id=resource_name,
        remote_ids=merged_remote_ids,
        members=members,
    )


def apply_google_groups_to_contacts(
    contacts: List[CanonicalContact],
    raw_groups: List[Dict[str, Any]],
    person_memberships: Optional[Dict[str, List[str]]] = None,
    existing_groups: Optional[List[ContactGroup]] = None,
) -> List[ContactGroup]:
    """Map Google `USER_CONTACT_GROUP` labels onto `ContactGroup` objects and `CanonicalContact.tags`.

    Non-Google / local-only tags are preserved untouched.
    """
    resource_index = _build_google_resource_index(contacts)
    existing_all = existing_groups or []

    existing_google_by_remote: Dict[str, ContactGroup] = {}
    existing_google_by_name: Dict[str, ContactGroup] = {}
    previous_google_names: Set[str] = set()
    previous_google_ids: Set[uuid.UUID] = set()
    local_group_names: Set[str] = set()

    for grp in existing_all:
        if grp.provider == "google":
            previous_google_names.add(grp.name)
            previous_google_ids.add(grp.id)
            if grp.remote_id:
                existing_google_by_remote[grp.remote_id] = grp
            existing_google_by_name[grp.name.strip().lower()] = grp
        elif grp.provider == "local":
            local_group_names.add(grp.name)

    synced_groups: List[ContactGroup] = []
    group_by_resource: Dict[str, ContactGroup] = {}

    for raw_group in raw_groups:
        if not is_user_contact_group(raw_group):
            continue
        res_name = str(raw_group["resourceName"]).strip()
        label_name = str(raw_group.get("name") or raw_group.get("formattedName") or "").strip()
        existing_match = (
            existing_google_by_remote.get(res_name)
            or existing_google_by_name.get(label_name.lower())
        )
        cg = google_group_to_contact_group(
            raw_group,
            resource_to_contact_id=resource_index,
            existing_group=existing_match,
        )
        if cg is not None:
            synced_groups.append(cg)
            group_by_resource[res_name] = cg

    # Fold per-person membership lists into ContactGroup.members
    if person_memberships:
        for person_res, group_resources in person_memberships.items():
            cid = resource_index.get(person_res)
            if cid is None and person_res.startswith("people/"):
                cid = resource_index.get(person_res[len("people/"):])
            if cid is None:
                continue
            for grp_res in group_resources:
                cg = group_by_resource.get(grp_res)
                if cg is not None and cid not in cg.members:
                    cg.members.append(cid)

    contact_to_group_names: Dict[uuid.UUID, List[str]] = {c.id: [] for c in contacts}
    contact_to_group_ids: Dict[uuid.UUID, List[uuid.UUID]] = {c.id: [] for c in contacts}

    for cg in synced_groups:
        for cid in cg.members:
            if cid in contact_to_group_names:
                contact_to_group_names[cid].append(cg.name)
                contact_to_group_ids[cid].append(cg.id)

    managed_google_names = (previous_google_names | {g.name for g in synced_groups}) - local_group_names
    managed_google_ids = previous_google_ids | {g.id for g in synced_groups}

    for contact in contacts:
        new_google_tags = contact_to_group_names.get(contact.id, [])
        preserved_tags = [tag for tag in contact.tags if tag not in managed_google_names]
        contact.tags = _dedupe_preserve_order(preserved_tags + new_google_tags)

        preserved_group_ids = [gid for gid in contact.groups if gid not in managed_google_ids]
        updated_group_ids = list(preserved_group_ids)
        for gid in contact_to_group_ids.get(contact.id, []):
            if gid not in updated_group_ids:
                updated_group_ids.append(gid)
        contact.groups = updated_group_ids

    return synced_groups


def find_missing_google_labels(
    contacts: List[CanonicalContact],
    remote_groups: List[Dict[str, Any]],
    extra_group_names: Optional[List[str]] = None,
    local_only_tags: Optional[Set[str]] = None,
) -> List[str]:
    """Return tag/label names that do not yet exist as Google `USER_CONTACT_GROUP` labels."""
    existing_lower: Set[str] = set()
    for raw_group in remote_groups:
        if is_user_contact_group(raw_group):
            name = str(raw_group.get("name") or raw_group.get("formattedName") or "").strip()
            if name:
                existing_lower.add(name.lower())

    excluded = {t.strip().lower() for t in (local_only_tags or set()) if t and t.strip()}
    missing: List[str] = []
    seen_lower: Set[str] = set()

    candidates: List[str] = []
    for contact in contacts:
        candidates.extend(contact.tags)
    if extra_group_names:
        candidates.extend(extra_group_names)

    for raw_label in candidates:
        cleaned = (raw_label or "").strip()
        key = cleaned.lower()
        if not cleaned or key in existing_lower or key in excluded or key in seen_lower:
            continue
        seen_lower.add(key)
        missing.append(cleaned)

    return missing


def build_google_memberships_for_contact(
    contact: CanonicalContact,
    label_to_resource: Dict[str, str],
    include_my_contacts: bool = True,
) -> List[Dict[str, Any]]:
    """Build Google People API `memberships` list from `CanonicalContact.tags`."""
    normalized_map = {k.strip().lower(): v for k, v in label_to_resource.items() if k and v}
    memberships: List[Dict[str, Any]] = []
    seen_resources: Set[str] = set()

    if include_my_contacts:
        seen_resources.add(MY_CONTACTS_RESOURCE)
        memberships.append(
            {"contactGroupMembership": {"contactGroupResourceName": MY_CONTACTS_RESOURCE}}
        )

    for tag in contact.tags:
        res = normalized_map.get((tag or "").strip().lower())
        if res and res not in seen_resources:
            seen_resources.add(res)
            memberships.append(
                {"contactGroupMembership": {"contactGroupResourceName": res}}
            )

    return memberships


_GOOGLE_PHOTO_SIZE_RE = re.compile(
    r"=(?:s\d+|w\d+-h\d+)(?:-[A-Za-z0-9]+)*(?=$|[?#&])"
)
_GOOGLE_PHOTO_SZ_QUERY_RE = re.compile(r"([?&]sz=)\d+(?=$|[&#])")
_GOOGLE_PHOTO_PATH_SIZE_RE = re.compile(r"/s\d+(?:-[A-Za-z0-9]+)*/")


def upgrade_google_photo_url(photo_url: str, target_size: int = 800) -> str:
    """Rewrite Google People thumbnail size suffixes (e.g. =s100, =s96-c) to =s800."""
    cleaned = (photo_url or "").strip()
    if not cleaned:
        return cleaned
    if _GOOGLE_PHOTO_SIZE_RE.search(cleaned):
        return _GOOGLE_PHOTO_SIZE_RE.sub(f"=s{target_size}", cleaned)
    if _GOOGLE_PHOTO_SZ_QUERY_RE.search(cleaned):
        return _GOOGLE_PHOTO_SZ_QUERY_RE.sub(rf"\g<1>{target_size}", cleaned)
    if _GOOGLE_PHOTO_PATH_SIZE_RE.search(cleaned):
        return _GOOGLE_PHOTO_PATH_SIZE_RE.sub(f"/s{target_size}/", cleaned)
    return cleaned


PHOTOS_CACHE_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    ".state",
    "photos",
)


def _photo_cache_path(cache_key: str) -> str:
    digest = hashlib.sha256(str(cache_key).encode("utf-8")).hexdigest()
    return os.path.join(PHOTOS_CACHE_DIR, f"{digest}.jpg")


def read_cached_photo_bytes(cache_key: str) -> Optional[bytes]:
    """Read cached photo bytes from bridge/.state/photos/ if present."""
    clean = str(cache_key or "").strip()
    if not clean:
        return None
    candidates = [
        os.path.join(PHOTOS_CACHE_DIR, f"{clean}.jpg"),
        _photo_cache_path(clean),
    ]
    for path in candidates:
        if os.path.isfile(path):
            try:
                with open(path, "rb") as f:
                    data = f.read()
                if data:
                    return data
            except OSError:
                continue
    return None


def cache_photo_bytes(cache_key: str, raw_bytes: bytes, direct_name: Optional[str] = None) -> Optional[str]:
    """Persist photo bytes under bridge/.state/photos/ atomically."""
    if not raw_bytes:
        return None
    try:
        os.makedirs(PHOTOS_CACHE_DIR, exist_ok=True)
        if direct_name:
            safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", direct_name).strip("._")
            target = os.path.join(PHOTOS_CACHE_DIR, f"{safe_name}.jpg") if safe_name else _photo_cache_path(cache_key)
        else:
            target = _photo_cache_path(cache_key)
        tmp_path = f"{target}.tmp"
        with open(tmp_path, "wb") as f:
            f.write(raw_bytes)
        os.replace(tmp_path, target)
        return target
    except OSError:
        return None


async def fetch_google_photo_bytes(
    photo_url: str,
    client: Optional[httpx.AsyncClient] = None,
    target_size: int = 800,
    auth_headers: Optional[Dict[str, str]] = None,
    cache_key: Optional[str] = None,
    force_refresh: bool = False,
) -> Optional[bytes]:
    """Download a Google People photo (=s800 first, follow redirects, optional Bearer fallback) and cache under bridge/.state/photos/."""
    cleaned = (photo_url or "").strip()
    if not cleaned:
        return None

    url_cache_key = cache_key or cleaned
    if not force_refresh:
        cached = read_cached_photo_bytes(cleaned)
        if cached:
            w, h = get_image_dimensions(cached)
            if w > 0 and h > 0:
                return cached

    upgraded = upgrade_google_photo_url(cleaned, target_size=target_size)
    candidates = [upgraded] if upgraded == cleaned else [upgraded, cleaned]

    async def _try_with_client(active_client: httpx.AsyncClient) -> Optional[bytes]:
        header_variants: List[Optional[Dict[str, str]]] = [None]
        if auth_headers:
            header_variants.append(auth_headers)
        for candidate_url in candidates:
            for hdrs in header_variants:
                try:
                    kwargs: Dict[str, Any] = {"follow_redirects": True}
                    if hdrs:
                        kwargs["headers"] = hdrs
                    resp = await active_client.get(candidate_url, **kwargs)
                    if resp.status_code == 200 and resp.content:
                        w, h = get_image_dimensions(resp.content)
                        if w > 0 and h > 0:
                            cache_photo_bytes(cleaned, resp.content)
                            if url_cache_key != cleaned:
                                cache_photo_bytes(url_cache_key, resp.content)
                            return resp.content
                except Exception:
                    continue
        return None

    if client is not None:
        return await _try_with_client(client)
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as own_client:
        return await _try_with_client(own_client)


class GooglePeopleClient:
    def __init__(
        self,
        credentials_path: Optional[str] = None,
        access_token: Optional[str] = None,
        sync_labels: bool = True,
        account_config: Optional[AccountConfig] = None,
    ):
        self.credentials_path = credentials_path
        self.access_token = access_token
        self.service = None
        if account_config is not None:
            creds = account_config.credentials or {}
            if not self.access_token and creds.get("access_token"):
                self.access_token = str(creds["access_token"])
            if "sync_labels" in creds:
                sync_labels = bool(creds["sync_labels"])
        self.sync_labels = bool(sync_labels)
        self._photo_rate_limited: bool = False
        self._last_photo_upload_ts: float = 0.0
        self._etag_cache: Dict[str, str] = {}
        self._metadata_cache: Dict[str, Dict[str, Any]] = {}

    def reset_photo_upload_cycle(self) -> None:
        """Reset per-sync-cycle photo upload throttle / HTTP 429 guard."""
        self._photo_rate_limited = False
        self._last_photo_upload_ts = 0.0

    async def _google_request(
        self,
        client: httpx.AsyncClient,
        method: str,
        url: str,
        *,
        pace: bool = False,
        context: str = "Google People API",
        **kwargs: Any,
    ) -> httpx.Response:
        """Execute a Google People API request with pacing and HTTP 429 exponential backoff."""
        return await _google_request(
            client,
            method,
            url,
            pace=pace,
            context=context,
            **kwargs,
        )

    def _auth_headers(self) -> Dict[str, str]:
        if not self.access_token:
            raise ValueError("GooglePeopleClient requires an access_token; call authenticate() first")
        return {"Authorization": f"Bearer {self.access_token}"}

    async def authenticate(self) -> Optional[str]:
        """Resolve an OAuth2 access token from token.json or credentials_path if not already set."""
        if self.access_token:
            return self.access_token
        token_file = (
            Path(self.credentials_path)
            if self.credentials_path and Path(self.credentials_path).name == "token.json"
            else DEFAULT_GOOGLE_TOKEN_PATH
        )
        if token_file.is_file() and GoogleOAuthCredentials is not None:
            creds = GoogleOAuthCredentials.from_authorized_user_file(
                str(token_file), scopes=GOOGLE_OAUTH_SCOPES
            )
            if creds.expired and creds.refresh_token and GoogleAuthRequest is not None:
                await asyncio.to_thread(creds.refresh, GoogleAuthRequest())
                _atomic_write_text(token_file, creds.to_json())
            if getattr(creds, "token", None):
                self.access_token = str(creds.token)
                return self.access_token
        if self.credentials_path and service_account is not None:
            creds = service_account.Credentials.from_service_account_file(
                self.credentials_path, scopes=GOOGLE_OAUTH_SCOPES
            )
            if build is not None:
                self.service = build("people", "v1", credentials=creds)
            if getattr(creds, "token", None):
                self.access_token = str(creds.token)
        return self.access_token

    @staticmethod
    def extract_photo_url(person: Dict[str, Any]) -> Optional[str]:
        """Return best non-default Google People photo URL: prefer CONTACT photos, fall back to non-default PROFILE photos."""
        photos = person.get("photos") or []
        contact_primary: Optional[str] = None
        contact_any: Optional[str] = None
        profile_primary: Optional[str] = None
        profile_any: Optional[str] = None
        other_primary: Optional[str] = None
        other_any: Optional[str] = None

        for photo in photos:
            if not isinstance(photo, dict):
                continue
            if photo.get("default") is True:
                continue
            url = str(photo.get("url") or "").strip()
            if not url:
                continue
            raw_meta = photo.get("metadata")
            meta: Dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
            raw_source = meta.get("source")
            source: Dict[str, Any] = raw_source if isinstance(raw_source, dict) else {}
            source_type = str(source.get("type") or "").strip().upper()
            is_primary = bool(meta.get("primary"))

            if source_type == "CONTACT":
                if is_primary and contact_primary is None:
                    contact_primary = url
                elif contact_any is None:
                    contact_any = url
            elif source_type == "PROFILE":
                if is_primary and profile_primary is None:
                    profile_primary = url
                elif profile_any is None:
                    profile_any = url
            else:
                if is_primary and other_primary is None:
                    other_primary = url
                elif other_any is None:
                    other_any = url

        return (
            contact_primary
            or contact_any
            or profile_primary
            or profile_any
            or other_primary
            or other_any
        )

    async def download_contact_photo(
        self,
        person: Dict[str, Any],
        contact: Optional[CanonicalContact] = None,
    ) -> Optional[bytes]:
        """Download a high-res non-default Google People photo (=s800 fallback) and cache non-destructively."""
        photo_url = self.extract_photo_url(person)
        if not photo_url:
            return None
        auth_headers = self._auth_headers() if self.access_token else None
        resource_name = str(person.get("resourceName") or "").strip() or None
        raw_bytes = await fetch_google_photo_bytes(
            photo_url,
            auth_headers=auth_headers,
            cache_key=resource_name,
        )
        if not raw_bytes:
            return None

        if contact is not None:
            try:
                inc_w, inc_h = get_image_dimensions(raw_bytes)
                local_w, local_h, local_size = get_contact_avatar_metrics(contact.id)
                local_w = local_w or (contact.avatar_width or 0)
                local_h = local_h or (contact.avatar_height or 0)
                has_local = bool(contact.avatar_hash or local_w * local_h > 0 or local_size > 0)
                if (
                    contact.avatar_hash
                    and inc_w > 0
                    and inc_h > 0
                    and inc_w == local_w
                    and inc_h == local_h
                ):
                    norm_res = normalize_google_resource_name(resource_name)
                    g_link = contact.links.get("google")
                    if g_link is None and is_valid_google_person_resource(norm_res):
                        g_link = cache_google_link_etag(
                            contact,
                            norm_res,
                            extract_google_person_etag(person) or None,
                            person_metadata=_sanitize_google_person_metadata(person.get("metadata")),
                        )
                    if g_link is not None:
                        set_google_link_photo_hash(g_link, contact.avatar_hash)
                    return raw_bytes
                if contact.avatar_source == "manual" and contact.avatar_hash:
                    return raw_bytes
                if has_local and (inc_w * inc_h) <= (local_w * local_h):
                    return raw_bytes
                saved = save_contact_avatar_with_meta(contact.id, raw_bytes)
                contact.avatar_url = saved["avatar_url"]
                contact.avatar_hash = saved["avatar_hash"]
                contact.avatar_width = saved["width"]
                contact.avatar_height = saved["height"]
                contact.avatar_source = "google"
                if saved.get("avatar_hash"):
                    cache_photo_bytes(saved["avatar_hash"], raw_bytes, direct_name=saved["avatar_hash"])
                    g_link = contact.links.get("google")
                    if g_link is not None:
                        set_google_link_photo_hash(g_link, saved["avatar_hash"])
            except Exception:
                return raw_bytes
        return raw_bytes

    async def update_contact_photo(
        self,
        resource_name: str,
        contact: CanonicalContact,
        photo_bytes: Optional[bytes] = None,
        force: bool = False,
        client: Optional[httpx.AsyncClient] = None,
    ) -> bool:
        """Upload a contact's high-res avatar via Google People updateContactPhoto when SHA-256 hash changes."""
        norm_res = normalize_google_resource_name(resource_name)
        if not norm_res or self._photo_rate_limited:
            return False
        link = contact.links.get("google")
        prev_pushed_hash = get_google_link_photo_hash(link)

        raw = photo_bytes if photo_bytes is not None else read_contact_original_avatar(contact.id)
        if not raw:
            return False
        photo_sha256 = hashlib.sha256(raw).hexdigest()
        local_avatar_hash = str(contact.avatar_hash or "").strip() or photo_sha256

        if not force:
            if (contact.avatar_source or "").strip().lower() == "google":
                if link is not None:
                    set_google_link_photo_hash(link, local_avatar_hash)
                return False
            if prev_pushed_hash and prev_pushed_hash in {photo_sha256, local_avatar_hash}:
                if link is not None and link.last_synced_avatar_hash != local_avatar_hash:
                    set_google_link_photo_hash(link, local_avatar_hash)
                return False

        headers = self._auth_headers()
        headers["Content-Type"] = "application/json"
        payload = {
            "photoBytes": base64.b64encode(raw).decode("ascii"),
            "personFields": "metadata,photos",
        }
        url = f"{PEOPLE_API_BASE}/{norm_res}:updateContactPhoto"
        if client is not None:
            resp = await self._google_request(
                client,
                "PATCH",
                url,
                pace=True,
                context="Google People updateContactPhoto",
                headers=headers,
                json=payload,
            )
        else:
            async with httpx.AsyncClient(timeout=20.0) as local_client:
                resp = await self._google_request(
                    local_client,
                    "PATCH",
                    url,
                    pace=True,
                    context="Google People updateContactPhoto",
                    headers=headers,
                    json=payload,
                )
        self._last_photo_upload_ts = time.monotonic()

        if resp.status_code == 200:
            if link is None:
                link = cache_google_link_etag(contact, norm_res, None)
            set_google_link_photo_hash(link, local_avatar_hash)
            try:
                resp_json = resp.json() or {}
                person_obj = resp_json.get("person") or {}
                new_etag = extract_google_person_etag(person_obj) or extract_google_person_etag(resp_json)
                new_meta = _sanitize_google_person_metadata(
                    person_obj.get("metadata") if isinstance(person_obj, dict) else None
                )
                if new_meta is not None:
                    self._metadata_cache[norm_res] = new_meta
                if new_etag or new_meta is not None:
                    if new_etag:
                        self._etag_cache[norm_res] = new_etag
                    cache_google_link_etag(contact, norm_res, new_etag, person_metadata=new_meta)
            except Exception:
                pass
            return True
        if resp.status_code == 429:
            self._photo_rate_limited = True
            log_event(
                "WARN",
                "google",
                "push",
                "Google People API updateContactPhoto remained HTTP 429 after backoff retries; pausing remaining photo uploads for this sync cycle.",
                details={
                    "contact_id": str(contact.id),
                    "resource_name": norm_res,
                    "status_code": 429,
                },
            )
            return False
        return False

    async def get_contacts(
        self,
        sync_token: Optional[str] = None,
        contacts: Optional[List[CanonicalContact]] = None,
        client: Optional[httpx.AsyncClient] = None,
    ) -> Dict[str, Any]:
        """Fetch contacts from Google People API and cache each person's etag in link metadata."""
        headers = self._auth_headers()
        connections: List[Dict[str, Any]] = []
        active_sync_token: Optional[str] = sync_token
        next_sync_token: Optional[str] = sync_token
        page_token: Optional[str] = None
        total_items: Optional[int] = None

        async def _run(active_client: httpx.AsyncClient) -> None:
            nonlocal active_sync_token, next_sync_token, page_token, total_items
            while True:
                req_params: Dict[str, Any] = {
                    "personFields": GOOGLE_PERSON_FIELDS,
                    "pageSize": 1000,
                    "requestSyncToken": "true",
                }
                if active_sync_token:
                    req_params["syncToken"] = active_sync_token
                if page_token:
                    req_params["pageToken"] = page_token
                resp = await self._google_request(
                    active_client,
                    "GET",
                    f"{PEOPLE_API_BASE}/people/me/connections",
                    pace=False,
                    context="Google People connections",
                    headers=headers,
                    params=req_params,
                )
                if resp.status_code == 410 and active_sync_token:
                    active_sync_token = None
                    next_sync_token = None
                    page_token = None
                    total_items = None
                    connections.clear()
                    continue
                if resp.status_code != 200:
                    err_msg = format_google_api_error(resp, "Google People connections")
                    log_event(
                        "ERROR",
                        "google",
                        "pull",
                        err_msg,
                        details={"status_code": resp.status_code, "response_body": (resp.text or "")[:1000]},
                    )
                    raise RuntimeError(err_msg)
                data = resp.json() or {}
                raw_total = data.get("totalItems")
                if raw_total is None:
                    raw_total = data.get("totalPeople")
                if raw_total is not None:
                    try:
                        total_items = int(raw_total)
                    except (TypeError, ValueError):
                        pass
                connections.extend(data.get("connections") or [])
                if data.get("nextSyncToken"):
                    next_sync_token = data["nextSyncToken"]
                page_token = data.get("nextPageToken")
                if not page_token:
                    break

        if client is not None:
            await _run(client)
        else:
            async with httpx.AsyncClient(timeout=20.0) as local_client:
                await _run(local_client)

        etag_map = cache_connection_etags(
            connections, contacts=contacts, metadata_cache=self._metadata_cache
        )
        self._etag_cache.update(etag_map)

        return {
            "connections": connections,
            "nextSyncToken": next_sync_token,
            "etags": etag_map,
            "totalItems": total_items,
            "usedSyncToken": bool(active_sync_token),
        }

    async def pull(
        self,
        sync_token: Optional[str] = None,
        contacts: Optional[List[CanonicalContact]] = None,
        client: Optional[httpx.AsyncClient] = None,
        sync_mode: str = "two_way",
        full_sync: bool = False,
    ) -> Dict[str, Any]:
        """Pull existing Google connections and map/link them cleanly without creating duplicates."""
        result = await self.get_contacts(sync_token=sync_token, contacts=contacts, client=client)
        connections: List[Dict[str, Any]] = list(result.get("connections") or [])
        winner_clusters: List[Tuple[Dict[str, Any], Set[str]]] = []
        deleted_dup_ids: List[str] = []
        res_name_map: Dict[str, str] = {}
        for person in connections:
            if isinstance(person, dict):
                r = normalize_google_resource_name(person.get("resourceName"))
                if r:
                    res_name_map[r] = _google_person_display_name(person, r)
        total_remote_connections = len(connections)

        local_linked_resources: Set[str] = set()
        for c in contacts or []:
            res = normalize_google_resource_name(_contact_google_resource(c))
            if is_valid_google_person_resource(res):
                local_linked_resources.add(res)
        local_linked_count = len(local_linked_resources)

        norm_mode = str(sync_mode or "two_way").strip().lower()
        used_sync_token = bool(result.get("usedSyncToken"))
        total_items = result.get("totalItems")
        need_full_dedupe = (
            norm_mode == "two_way"
            and used_sync_token
            and (
                bool(full_sync)
                or (total_items is not None and total_items > local_linked_count)
            )
        )

        if need_full_dedupe or connections:
            headers = self._auth_headers()

            async def _dedupe_with_client(active_client: httpx.AsyncClient) -> None:
                nonlocal connections, total_remote_connections
                if need_full_dedupe:
                    full_connections = await fetch_all_google_connections(active_client, headers)
                    if full_connections:
                        total_remote_connections = len(full_connections)
                        for person in full_connections:
                            if isinstance(person, dict):
                                r = normalize_google_resource_name(person.get("resourceName"))
                                if r:
                                    res_name_map[r] = _google_person_display_name(person, r)
                        consolidated_full, del_ids = await consolidate_google_duplicate_connections(
                            active_client,
                            headers,
                            full_connections,
                            existing_contacts=contacts,
                            sync_mode=sync_mode,
                            winner_clusters_out=winner_clusters,
                        )
                        deleted_dup_ids.extend(del_ids or [])
                        surviving_res: Set[str] = set()
                        for person in consolidated_full:
                            if isinstance(person, dict):
                                r = normalize_google_resource_name(person.get("resourceName"))
                                if is_valid_google_person_resource(r):
                                    surviving_res.add(r)
                        merged_conns: List[Dict[str, Any]] = []
                        for person in connections:
                            if not isinstance(person, dict):
                                continue
                            meta = person.get("metadata")
                            r = normalize_google_resource_name(person.get("resourceName"))
                            if isinstance(meta, dict) and meta.get("deleted") and r not in surviving_res:
                                merged_conns.append(person)
                        merged_conns.extend(consolidated_full)
                        connections = merged_conns
                        etag_map = cache_connection_etags(
                            connections, contacts=contacts, metadata_cache=self._metadata_cache
                        )
                        self._etag_cache.update(etag_map)
                        result["etags"] = etag_map
                        return
                if connections:
                    connections, del_ids = await consolidate_google_duplicate_connections(
                        active_client,
                        headers,
                        connections,
                        existing_contacts=contacts,
                        sync_mode=sync_mode,
                        winner_clusters_out=winner_clusters,
                    )
                    deleted_dup_ids.extend(del_ids or [])

            if client is not None:
                await _dedupe_with_client(client)
            else:
                async with httpx.AsyncClient(timeout=20.0) as dedupe_client:
                    await _dedupe_with_client(dedupe_client)

            for winner_person, _ in winner_clusters:
                w_res = normalize_google_resource_name(winner_person.get("resourceName"))
                w_etag = extract_google_person_etag(winner_person) or None
                w_meta = _sanitize_google_person_metadata(winner_person.get("metadata"))
                if w_res and w_etag:
                    self._etag_cache[w_res] = w_etag
                if w_res and w_meta is not None:
                    self._metadata_cache[w_res] = w_meta

        by_res: Dict[str, CanonicalContact] = {}
        by_email: Dict[str, CanonicalContact] = {}
        by_phone: Dict[str, CanonicalContact] = {}
        by_name_list: Dict[str, List[CanonicalContact]] = {}
        claimed_google_res: Set[str] = set()

        if contacts is not None:
            for existing in contacts:
                res = normalize_google_resource_name(_contact_google_resource(existing))
                if is_valid_google_person_resource(res):
                    by_res.setdefault(res, existing)
                    claimed_google_res.add(res)
                e_set, p_set = _extract_canonical_emails_and_phones(existing)
                for ne in e_set:
                    by_email.setdefault(ne, existing)
                for np in p_set:
                    by_phone.setdefault(np, existing)
                for nk in _google_name_cluster_keys(existing.first_name, existing.last_name):
                    by_name_list.setdefault(nk, []).append(existing)

        imported_contacts: List[CanonicalContact] = []
        deleted_remote_ids: List[str] = []
        seen_resources: Set[str] = set()

        for person in connections:
            if not isinstance(person, dict):
                continue
            norm_res = normalize_google_resource_name(person.get("resourceName"))
            if not is_valid_google_person_resource(norm_res):
                continue
            meta = person.get("metadata")
            if isinstance(meta, dict) and meta.get("deleted"):
                deleted_remote_ids.append(norm_res)
                continue
            if norm_res in seen_resources:
                continue
            seen_resources.add(norm_res)

            canonical = google_person_to_canonical(person)
            if canonical is None:
                continue
            etag = extract_google_person_etag(person) or None
            clean_meta = _sanitize_google_person_metadata(meta if isinstance(meta, dict) else None)
            if etag:
                self._etag_cache[norm_res] = etag
            if clean_meta is not None:
                self._metadata_cache[norm_res] = clean_meta

            if contacts is not None:
                c_emails, c_phones = _extract_canonical_emails_and_phones(canonical)
                matched = by_res.get(norm_res)
                if matched is None:
                    for ne in c_emails:
                        if ne in by_email:
                            matched = by_email[ne]
                            break
                if matched is None:
                    for np in c_phones:
                        if np in by_phone:
                            matched = by_phone[np]
                            break
                if matched is None and norm_res not in claimed_google_res:
                    for nk in _google_name_cluster_keys(canonical.first_name, canonical.last_name):
                        for cand in by_name_list.get(nk, []):
                            cand_res = normalize_google_resource_name(_contact_google_resource(cand))
                            if is_valid_google_person_resource(cand_res) and cand_res != norm_res:
                                continue
                            cand_emails, cand_phones = _extract_canonical_emails_and_phones(cand)
                            if _are_google_contact_endpoints_compatible(
                                c_emails, c_phones, cand_emails, cand_phones
                            ):
                                matched = cand
                                break
                        if matched is not None:
                            break

                if matched is not None:
                    claimed_google_res.add(norm_res)
                    cache_google_link_etag(matched, norm_res, etag, person_metadata=clean_meta)
                    if not matched.company and canonical.company:
                        matched.company = canonical.company
                    if not matched.title and canonical.title:
                        matched.title = canonical.title
                    if not matched.notes and canonical.notes:
                        matched.notes = canonical.notes
                    imported_contacts.append(matched)
                    continue
                contacts.append(canonical)
                claimed_google_res.add(norm_res)
                by_res[norm_res] = canonical
                for ne in c_emails:
                    by_email.setdefault(ne, canonical)
                for np in c_phones:
                    by_phone.setdefault(np, canonical)
                for nk in _google_name_cluster_keys(canonical.first_name, canonical.last_name):
                    by_name_list.setdefault(nk, []).append(canonical)

            imported_contacts.append(canonical)
        did_full_fetch = (not used_sync_token) or bool(need_full_dedupe)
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
        return {
            "connections": connections,
            "contacts": imported_contacts,
            "deleted_remote_ids": deleted_remote_ids,
            "nextSyncToken": result.get("nextSyncToken"),
            "etags": result.get("etags") or {},
        }

    async def get_groups(self, user_only: bool = True) -> List[Dict[str, Any]]:
        """Fetch Google contactGroups, filtering to `USER_CONTACT_GROUP` labels by default."""
        headers = self._auth_headers()
        raw_groups: List[Dict[str, Any]] = []
        page_token: Optional[str] = None

        async with httpx.AsyncClient(timeout=20.0) as client:
            while True:
                params: Dict[str, Any] = {
                    "pageSize": 1000,
                    "groupFields": "name,groupType,memberCount,metadata",
                }
                if page_token:
                    params["pageToken"] = page_token
                resp = await self._google_request(
                    client,
                    "GET",
                    f"{PEOPLE_API_BASE}/contactGroups",
                    pace=False,
                    context="Google contactGroups list",
                    headers=headers,
                    params=params,
                )
                if resp.status_code != 200:
                    err_msg = format_google_api_error(resp, "Google contactGroups list")
                    log_event(
                        "ERROR",
                        "google",
                        "pull",
                        err_msg,
                        details={"status_code": resp.status_code, "response_body": (resp.text or "")[:1000]},
                    )
                    raise RuntimeError(err_msg)
                data = resp.json()
                for grp in data.get("contactGroups") or []:
                    if not user_only or is_user_contact_group(grp):
                        raw_groups.append(grp)
                page_token = data.get("nextPageToken")
                if not page_token:
                    break

        return raw_groups

    async def pull_user_contact_groups(
        self,
        person_memberships: Optional[Dict[str, List[str]]] = None,
    ) -> List[Dict[str, Any]]:
        """Pull all active `USER_CONTACT_GROUP` labels (including empty ones) from Google.

        Excludes all `SYSTEM_CONTACT_GROUP` entries (e.g. myContacts, starred, chatContacts).
        """
        raw_groups = await self.get_groups(user_only=True)
        members_by_group: Dict[str, Set[str]] = {}
        for person_res, group_resources in (person_memberships or {}).items():
            norm_person = normalize_google_resource_name(person_res)
            if not is_valid_google_person_resource(norm_person):
                continue
            for g_res in group_resources or []:
                clean_g = str(g_res or "").strip()
                if clean_g and clean_g not in _SYSTEM_GROUP_RESOURCES:
                    members_by_group.setdefault(clean_g, set()).add(norm_person)

        headers = self._auth_headers()
        pulled: List[Dict[str, Any]] = []
        async with httpx.AsyncClient(timeout=20.0) as client:
            for raw_group in raw_groups:
                if not is_user_contact_group(raw_group):
                    continue
                res_name = str(raw_group.get("resourceName") or "").strip()
                label_name = str(raw_group.get("name") or raw_group.get("formattedName") or "").strip()
                if not res_name or not label_name or res_name in _SYSTEM_GROUP_RESOURCES:
                    continue

                member_set: Set[str] = set(members_by_group.get(res_name, set()))
                for m_res in raw_group.get("memberResourceNames") or []:
                    norm_m = normalize_google_resource_name(m_res)
                    if is_valid_google_person_resource(norm_m):
                        member_set.add(norm_m)

                try:
                    member_count = int(raw_group.get("memberCount") or 0)
                except (TypeError, ValueError):
                    member_count = 0

                if member_count > 0 and len(member_set) < member_count:
                    try:
                        detail_resp = await self._google_request(
                            client,
                            "GET",
                            f"{PEOPLE_API_BASE}/{res_name}",
                            pace=False,
                            context=f"Google contactGroup detail ({res_name})",
                            params={"maxMembers": 10000},
                            headers=headers,
                        )
                        if detail_resp.status_code == 200:
                            gdata = detail_resp.json()
                            if str(gdata.get("groupType") or "") == SYSTEM_CONTACT_GROUP_TYPE:
                                continue
                            for m_res in gdata.get("memberResourceNames") or []:
                                norm_m = normalize_google_resource_name(m_res)
                                if is_valid_google_person_resource(norm_m):
                                    member_set.add(norm_m)
                    except Exception:
                        pass

                pulled.append(
                    {
                        "remote_id": res_name,
                        "name": label_name,
                        "member_remote_ids": sorted(member_set),
                        "member_count": max(member_count, len(member_set)),
                    }
                )
        return pulled

    async def get_contact_groups(
        self,
        existing_groups: Optional[List[ContactGroup]] = None,
        resource_to_contact_id: Optional[Dict[str, uuid.UUID]] = None,
    ) -> List[ContactGroup]:
        """Fetch `USER_CONTACT_GROUP` labels and return them as `ContactGroup` models."""
        raw_groups = await self.get_groups(user_only=True)
        existing_by_remote: Dict[str, ContactGroup] = {}
        existing_by_name: Dict[str, ContactGroup] = {}
        for grp in existing_groups or []:
            if grp.provider == "google":
                if grp.remote_id:
                    existing_by_remote[grp.remote_id] = grp
                existing_by_name[grp.name.strip().lower()] = grp

        result: List[ContactGroup] = []
        for raw_group in raw_groups:
            res = str(raw_group.get("resourceName") or "").strip()
            name = str(raw_group.get("name") or raw_group.get("formattedName") or "").strip()
            match = existing_by_remote.get(res) or existing_by_name.get(name.lower())
            cg = google_group_to_contact_group(
                raw_group,
                resource_to_contact_id=resource_to_contact_id,
                existing_group=match,
            )
            if cg is not None:
                result.append(cg)
        return result

    async def create_contact_group(self, name: str) -> Optional[Dict[str, Any]]:
        """Create a new Google `USER_CONTACT_GROUP` label."""
        cleaned = (name or "").strip()
        if not cleaned:
            return None
        headers = self._auth_headers()
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await self._google_request(
                client,
                "POST",
                f"{PEOPLE_API_BASE}/contactGroups",
                pace=True,
                context="Google contactGroup create",
                headers=headers,
                json={"contactGroup": {"name": cleaned}},
            )
            if 200 <= resp.status_code < 300:
                created = resp.json()
                created.setdefault("groupType", USER_CONTACT_GROUP_TYPE)
                created.setdefault("name", cleaned)
                return created
        return None

    async def modify_group_members(
        self,
        resource_name: str,
        add_resources: Optional[List[str]] = None,
        remove_resources: Optional[List[str]] = None,
    ) -> bool:
        """Add or remove contact resourceNames on a Google contactGroup."""
        to_add = [r for r in (add_resources or []) if r]
        to_remove = [r for r in (remove_resources or []) if r]
        if not to_add and not to_remove:
            return True
        headers = self._auth_headers()
        body: Dict[str, Any] = {}
        if to_add:
            body["resourceNamesToAdd"] = to_add
        if to_remove:
            body["resourceNamesToRemove"] = to_remove

        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await self._google_request(
                client,
                "POST",
                f"{PEOPLE_API_BASE}/{resource_name}/members:modify",
                pace=True,
                context=f"Google contactGroup modify members ({resource_name})",
                headers=headers,
                json=body,
            )
            return 200 <= resp.status_code < 300

    async def ensure_labels(
        self,
        label_names: List[str],
        existing_remote_groups: Optional[List[Dict[str, Any]]] = None,
        sync_labels: Optional[bool] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """Return a mapping of lowercase label name -> Google contactGroup dict.

        When `sync_labels` is enabled, any missing labels are created in Google Contacts.
        """
        effective_sync = self.sync_labels if sync_labels is None else bool(sync_labels)
        remote_groups = (
            list(existing_remote_groups)
            if existing_remote_groups is not None
            else await self.get_groups(user_only=True)
        )

        by_lower: Dict[str, Dict[str, Any]] = {}
        for grp in remote_groups:
            if is_user_contact_group(grp):
                name = str(grp.get("name") or grp.get("formattedName") or "").strip()
                if name:
                    by_lower[name.lower()] = grp

        if effective_sync:
            for label in _dedupe_preserve_order(label_names):
                key = label.lower()
                if key in by_lower:
                    continue
                created = await self.create_contact_group(label)
                if created and created.get("resourceName"):
                    by_lower[key] = created

        return by_lower

    async def sync_groups_from_google(
        self,
        contacts: List[CanonicalContact],
        person_memberships: Optional[Dict[str, List[str]]] = None,
        existing_groups: Optional[List[ContactGroup]] = None,
    ) -> List[ContactGroup]:
        """Pull Google `USER_CONTACT_GROUP` labels and map them to ContactGroup & CanonicalContact.tags."""
        raw_groups = await self.get_groups(user_only=True)
        return apply_google_groups_to_contacts(
            contacts=contacts,
            raw_groups=raw_groups,
            person_memberships=person_memberships,
            existing_groups=existing_groups,
        )

    async def push_tags_to_google(
        self,
        contacts: List[CanonicalContact],
        existing_groups: Optional[List[ContactGroup]] = None,
        sync_labels: Optional[bool] = None,
        local_only_tags: Optional[Set[str]] = None,
    ) -> Dict[str, Any]:
        """Push `CanonicalContact.tags` and Google `ContactGroup` memberships to Google `contactGroups`.

        Creates missing `USER_CONTACT_GROUP` labels only when `sync_labels` is enabled.
        """
        effective_sync = self.sync_labels if sync_labels is None else bool(sync_labels)
        remote_groups = await self.get_groups(user_only=True)

        excluded_lower: Set[str] = {
            t.strip().lower() for t in (local_only_tags or set()) if t and t.strip()
        }
        for grp in existing_groups or []:
            if grp.provider == "local":
                excluded_lower.add(grp.name.strip().lower())

        desired_labels: List[str] = []
        for grp in existing_groups or []:
            if grp.provider == "google" and grp.name.strip():
                desired_labels.append(grp.name.strip())

        google_contacts: List[CanonicalContact] = []
        for contact in contacts:
            res = _contact_google_resource(contact)
            if not res:
                continue
            google_contacts.append(contact)
            for tag in contact.tags:
                cleaned = (tag or "").strip()
                if cleaned and cleaned.lower() not in excluded_lower:
                    desired_labels.append(cleaned)

        before_keys = {
            str(g.get("name") or g.get("formattedName") or "").strip().lower()
            for g in remote_groups
            if is_user_contact_group(g)
        }
        label_map = await self.ensure_labels(
            label_names=desired_labels,
            existing_remote_groups=remote_groups,
            sync_labels=effective_sync,
        )
        created_labels = [
            str(g.get("name") or g.get("formattedName") or "").strip()
            for key, g in label_map.items()
            if key not in before_keys
        ]

        # Compute desired members per Google contactGroup and sync membership diffs
        desired_members_by_res: Dict[str, Set[str]] = {
            str(g["resourceName"]): set() for g in label_map.values() if g.get("resourceName")
        }
        for contact in google_contacts:
            person_res = _contact_google_resource(contact)
            if not person_res:
                continue
            for tag in contact.tags:
                key = (tag or "").strip().lower()
                if key in excluded_lower:
                    continue
                grp_dict = label_map.get(key)
                if grp_dict and grp_dict.get("resourceName"):
                    desired_members_by_res[str(grp_dict["resourceName"])].add(person_res)

        updated_groups = 0
        for grp_dict in label_map.values():
            res_name = str(grp_dict.get("resourceName") or "").strip()
            if not res_name:
                continue
            current_members = set(grp_dict.get("memberResourceNames") or [])
            desired_members = desired_members_by_res.get(res_name, set())
            # Only manage members that are tracked in the passed `google_contacts` set
            tracked_person_resources = {
                res for res in (_contact_google_resource(c) for c in google_contacts) if res
            }
            to_add = sorted(desired_members - current_members)
            to_remove = sorted((current_members & tracked_person_resources) - desired_members)
            if to_add or to_remove:
                ok = await self.modify_group_members(
                    resource_name=res_name,
                    add_resources=to_add,
                    remove_resources=to_remove,
                )
                if ok:
                    updated_groups += 1
                    grp_dict["memberResourceNames"] = sorted(
                        (current_members - set(to_remove)) | set(to_add)
                    )

        resource_index = _build_google_resource_index(contacts)
        existing_by_remote = {
            g.remote_id: g for g in (existing_groups or []) if g.provider == "google" and g.remote_id
        }
        synced_contact_groups: List[ContactGroup] = []
        for grp_dict in label_map.values():
            res_name = str(grp_dict.get("resourceName") or "").strip()
            cg = google_group_to_contact_group(
                grp_dict,
                resource_to_contact_id=resource_index,
                existing_group=existing_by_remote.get(res_name),
            )
            if cg is not None:
                synced_contact_groups.append(cg)

        return {
            "groups": synced_contact_groups,
            "created_labels": created_labels,
            "updated_groups": updated_groups,
            "sync_labels_enabled": effective_sync,
        }

    async def _resolve_existing_google_links(
        self,
        contacts: List[CanonicalContact],
        active_client: httpx.AsyncClient,
        headers: Dict[str, str],
    ) -> Dict[str, Dict[str, Any]]:
        """Fetch live connections.list index and reconcile stored/unlinked contacts before update vs. create."""
        if not contacts:
            return build_google_connection_index([])

        connections = await fetch_all_google_connections(active_client, headers)
        conn_index = build_google_connection_index(connections)
        by_resource = conn_index.get("by_resource") or {}
        for res_name, (_, res_etag) in by_resource.items():
            if res_etag:
                self._etag_cache[res_name] = res_etag
            res_meta = get_google_connection_metadata(conn_index, res_name)
            if res_meta is not None:
                self._metadata_cache[res_name] = res_meta

        for contact in contacts:
            norm_res = normalize_google_resource_name(_contact_google_resource(contact))
            if is_valid_google_person_resource(norm_res):
                if norm_res in by_resource:
                    live_res, live_etag = by_resource[norm_res]
                    live_meta = get_google_connection_metadata(conn_index, live_res)
                    cache_google_link_etag(
                        contact,
                        live_res,
                        live_etag or get_google_link_etag(contact.links.get("google")) or None,
                        person_metadata=live_meta,
                    )
                    continue

                # Stored remote_id is missing from live Google connections (e.g., deleted during consolidation).
                matched = match_google_connection(contact, conn_index)
                if matched:
                    matched_res, matched_etag, match_reason = matched
                    matched_meta = get_google_connection_metadata(conn_index, matched_res)
                    cache_google_link_etag(
                        contact, matched_res, matched_etag, person_metadata=matched_meta
                    )
                    if matched_etag:
                        self._etag_cache[matched_res] = matched_etag
                    if matched_meta is not None:
                        self._metadata_cache[matched_res] = matched_meta
                    log_event(
                        "INFO",
                        "google",
                        "push",
                        (
                            f"Stored Google remote_id {norm_res} is missing from live connections; "
                            f"re-linked to surviving {matched_res} by {match_reason} and updating instead of creating duplicate."
                        ),
                        details={
                            "contact_id": str(contact.id),
                            "stale_resource_name": norm_res,
                            "resource_name": matched_res,
                            "match_reason": match_reason,
                        },
                    )
                else:
                    if isinstance(contact.links, dict):
                        contact.links.pop("google", None)
                    if isinstance(contact.source_accounts, dict):
                        contact.source_accounts.pop("google", None)
                    log_event(
                        "INFO",
                        "google",
                        "push",
                        (
                            f"Stored Google remote_id {norm_res} is missing from live connections and no live match exists; "
                            f"clearing stale link so contact can be created cleanly."
                        ),
                        details={
                            "contact_id": str(contact.id),
                            "stale_resource_name": norm_res,
                        },
                    )
                continue

            matched = match_google_connection(contact, conn_index)
            if not matched:
                continue
            matched_res, matched_etag, match_reason = matched
            matched_meta = get_google_connection_metadata(conn_index, matched_res)
            cache_google_link_etag(
                contact, matched_res, matched_etag, person_metadata=matched_meta
            )
            if matched_etag:
                self._etag_cache[matched_res] = matched_etag
            if matched_meta is not None:
                self._metadata_cache[matched_res] = matched_meta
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

        # Also index already-linked contacts in this batch so unlinked siblings link instead of creating duplicates.
        for contact in contacts:
            linked_res = normalize_google_resource_name(_contact_google_resource(contact))
            if is_valid_google_person_resource(linked_res):
                linked_etag = get_google_link_etag(contact.links.get("google")) or self._etag_cache.get(linked_res)
                index_canonical_into_google_index(conn_index, contact, linked_res, linked_etag)

        for contact in contacts:
            linked_res = normalize_google_resource_name(_contact_google_resource(contact))
            if is_valid_google_person_resource(linked_res):
                continue
            matched = match_google_connection(contact, conn_index)
            if not matched:
                continue
            matched_res, matched_etag, match_reason = matched
            matched_meta = get_google_connection_metadata(conn_index, matched_res) or self._metadata_cache.get(matched_res)
            cache_google_link_etag(
                contact, matched_res, matched_etag, person_metadata=matched_meta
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
        return conn_index

    async def _batch_create_contacts(
        self,
        contacts_to_create: List[CanonicalContact],
        active_client: httpx.AsyncClient,
        headers: Dict[str, str],
        conn_index: Dict[str, Dict[str, Any]],
        results: Dict[str, Dict[str, Any]],
        upload_photos: bool = True,
    ) -> None:
        """Create unlinked contacts in chunks of 200 via `people:batchCreateContacts` with 429 dedupe guard."""
        if not contacts_to_create:
            return

        to_update_instead: List[CanonicalContact] = []
        pending_create: List[CanonicalContact] = list(contacts_to_create)

        async def _record_linked_match(
            contact: CanonicalContact,
            matched_res: str,
            matched_etag: Optional[str],
            matched_meta: Optional[Dict[str, Any]],
            reason: str,
        ) -> None:
            cache_google_link_etag(
                contact, matched_res, matched_etag, person_metadata=matched_meta
            )
            if matched_etag:
                self._etag_cache[matched_res] = matched_etag
            if matched_meta is not None:
                self._metadata_cache[matched_res] = matched_meta
            if upload_photos:
                await self.update_contact_photo(matched_res, contact, client=active_client)
                matched_etag = (
                    get_google_link_etag(contact.links.get("google"))
                    or matched_etag
                )
            results[str(contact.id)] = {
                "resourceName": matched_res,
                "etag": matched_etag,
                "deduped_existing": True,
                "match_reason": reason,
            }

        async def _reconcile_429_via_connections_list(
            chunk_contacts: List[CanonicalContact],
            wait_secs: float,
        ) -> List[CanonicalContact]:
            log_event(
                "WARN",
                "google",
                "rate_limit",
                (
                    f"Google People batchCreateContacts hit HTTP 429 for {len(chunk_contacts)} contact(s); "
                    f"backing off {wait_secs:.1f}s and checking connections.list before any retry."
                ),
                details={"chunk_size": len(chunk_contacts), "sleep_seconds": round(wait_secs, 2)},
            )
            await asyncio.sleep(wait_secs)
            live_connections = await fetch_all_google_connections(active_client, headers)
            fresh_index = build_google_connection_index(live_connections)
            for key_name in ("by_resource", "by_metadata", "by_email", "by_phone", "by_name"):
                conn_index.setdefault(key_name, {}).update(fresh_index.get(key_name) or {})
            for r_name, (_, r_etag) in (fresh_index.get("by_resource") or {}).items():
                if r_etag:
                    self._etag_cache[r_name] = r_etag
                r_meta = get_google_connection_metadata(fresh_index, r_name)
                if r_meta is not None:
                    self._metadata_cache[r_name] = r_meta

            still_missing: List[CanonicalContact] = []
            for c in chunk_contacts:
                matched = match_google_connection(c, conn_index)
                if matched:
                    m_res, m_etag, m_reason = matched
                    m_meta = get_google_connection_metadata(conn_index, m_res)
                    await _record_linked_match(c, m_res, m_etag, m_meta, f"429_reconcile:{m_reason}")
                else:
                    still_missing.append(c)
            return still_missing

        async def _send_create_chunk(
            chunk_items: List[Tuple[CanonicalContact, Dict[str, Any]]],
            allow_429_retry: bool = True,
        ) -> None:
            if not chunk_items:
                return
            payload = {
                "contacts": [{"contactPerson": body} for _, body in chunk_items],
                "readMask": "metadata,names,emailAddresses,phoneNumbers",
            }
            resp = await self._google_request(
                active_client,
                "POST",
                f"{PEOPLE_API_BASE}/people:batchCreateContacts",
                pace=True,
                retry_on_429=False,
                context="Google People batchCreateContacts",
                headers=headers,
                json=payload,
            )

            if resp.status_code == 429:
                wait_secs = _parse_retry_after(resp) or GOOGLE_429_BACKOFF_SCHEDULE[0]
                remaining = await _reconcile_429_via_connections_list(
                    [c for c, _ in chunk_items], wait_secs
                )
                if remaining and allow_429_retry:
                    retry_pairs: List[Tuple[CanonicalContact, Dict[str, Any]]] = []
                    for c in remaining:
                        b, _ = build_google_person_payload(c, etag=None, for_create=True)
                        if b:
                            retry_pairs.append((c, b))
                    if retry_pairs:
                        await _send_create_chunk(retry_pairs, allow_429_retry=False)
                elif remaining:
                    for c in remaining:
                        results[str(c.id)] = {
                            "resourceName": None,
                            "etag": None,
                            "error": "rate_limited",
                        }
                return

            if resp.status_code >= 400:
                err_msg = format_google_api_error(resp, "Google People batchCreateContacts")
                log_event(
                    "ERROR",
                    "google",
                    "push",
                    err_msg,
                    details={
                        "status_code": resp.status_code,
                        "chunk_size": len(chunk_items),
                        "response_body": (resp.text or "")[:1000],
                    },
                )
                for c, _ in chunk_items:
                    results[str(c.id)] = {
                        "resourceName": None,
                        "etag": None,
                        "error": err_msg,
                    }
                return

            data = resp.json() or {}
            created_people = data.get("createdPeople") or []
            item_429_contacts: List[CanonicalContact] = []

            for idx, (contact, _) in enumerate(chunk_items):
                item_res = created_people[idx] if idx < len(created_people) else None
                if not isinstance(item_res, dict):
                    results[str(contact.id)] = {
                        "resourceName": None,
                        "etag": None,
                        "error": "batchCreateContacts missing response entry",
                    }
                    continue
                http_code = int(item_res.get("httpStatusCode") or 200)
                status_obj = item_res.get("status")
                status_code = int(status_obj.get("code") or 0) if isinstance(status_obj, dict) else 0
                status_msg = str(status_obj.get("message") or "") if isinstance(status_obj, dict) else ""
                person_data = item_res.get("person")
                if 200 <= http_code < 300 and status_code == 0 and isinstance(person_data, dict):
                    returned_res = normalize_google_resource_name(person_data.get("resourceName"))
                    returned_etag = extract_google_person_etag(person_data) or None
                    returned_meta = _sanitize_google_person_metadata(person_data.get("metadata"))
                    if returned_res:
                        if returned_etag:
                            self._etag_cache[returned_res] = returned_etag
                        if returned_meta is not None:
                            self._metadata_cache[returned_res] = returned_meta
                        cache_google_link_etag(
                            contact,
                            returned_res,
                            returned_etag,
                            person_metadata=returned_meta,
                        )
                        index_google_person_into_connection_index(conn_index, person_data)
                        if upload_photos:
                            await self.update_contact_photo(
                                returned_res, contact, client=active_client
                            )
                            returned_etag = (
                                get_google_link_etag(contact.links.get("google"))
                                or returned_etag
                            )
                    results[str(contact.id)] = {
                        "resourceName": returned_res or None,
                        "etag": returned_etag,
                        "person": person_data,
                        "created": True,
                    }
                elif http_code == 429 or status_code == 8:
                    item_429_contacts.append(contact)
                else:
                    results[str(contact.id)] = {
                        "resourceName": None,
                        "etag": None,
                        "error": status_msg or f"HTTP {http_code}",
                    }

            if item_429_contacts:
                remaining = await _reconcile_429_via_connections_list(
                    item_429_contacts, GOOGLE_429_BACKOFF_SCHEDULE[0]
                )
                if remaining and allow_429_retry:
                    retry_pairs = []
                    for c in remaining:
                        b, _ = build_google_person_payload(c, etag=None, for_create=True)
                        if b:
                            retry_pairs.append((c, b))
                    if retry_pairs:
                        await _send_create_chunk(retry_pairs, allow_429_retry=False)
                elif remaining:
                    for c in remaining:
                        results[str(c.id)] = {
                            "resourceName": None,
                            "etag": None,
                            "error": "rate_limited",
                        }

        # Process in chunks of 200 while preventing intra-batch duplicates across the entire push batch.
        chunk_items: List[Tuple[CanonicalContact, Dict[str, Any]]] = []
        queued_email_owner: Dict[str, CanonicalContact] = {}
        queued_phone_owner: Dict[str, CanonicalContact] = {}
        queued_name_owner: Dict[str, List[CanonicalContact]] = {}
        deferred_to_owner: List[Tuple[CanonicalContact, Optional[CanonicalContact]]] = []
        batch_claimed_res: Set[str] = set()

        for contact in pending_create:
            matched = match_google_connection(
                contact, conn_index, claimed_resources=batch_claimed_res
            )
            if matched:
                m_res, m_etag, _ = matched
                batch_claimed_res.add(m_res)
                m_meta = get_google_connection_metadata(conn_index, m_res)
                cache_google_link_etag(contact, m_res, m_etag, person_metadata=m_meta)
                deferred_to_owner.append((contact, None))
                continue

            c_emails, c_phones = _extract_canonical_emails_and_phones(contact)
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
                    for cand_owner in queued_name_owner.get(k, []):
                        o_emails, o_phones = _extract_canonical_emails_and_phones(cand_owner)
                        if _are_google_contact_endpoints_compatible(
                            c_emails, c_phones, o_emails, o_phones
                        ):
                            owner_contact = cand_owner
                            break
                    if owner_contact is not None:
                        break

            if owner_contact is not None:
                deferred_to_owner.append((contact, owner_contact))
                continue

            body, _ = build_google_person_payload(contact, etag=None, for_create=True)
            if not body:
                results[str(contact.id)] = {
                    "resourceName": None,
                    "etag": None,
                    "skipped": True,
                }
                continue

            for k in c_emails:
                queued_email_owner.setdefault(k, contact)
            for k in c_phones:
                queued_phone_owner.setdefault(k, contact)
            for k in c_names:
                queued_name_owner.setdefault(k, []).append(contact)
            chunk_items.append((contact, body))

            if len(chunk_items) >= GOOGLE_BATCH_CREATE_CHUNK_SIZE:
                await _send_create_chunk(chunk_items, allow_429_retry=True)
                chunk_items = []

        if chunk_items:
            await _send_create_chunk(chunk_items, allow_429_retry=True)

        # Any intra-batch duplicate contacts that matched an existing or newly created contact get updated instead.
        if deferred_to_owner:
            failed_deferred: List[CanonicalContact] = []
            ready_to_update: List[CanonicalContact] = []
            for c, owner_c in deferred_to_owner:
                cur_res = normalize_google_resource_name(_contact_google_resource(c))
                if is_valid_google_person_resource(cur_res):
                    ready_to_update.append(c)
                    continue
                matched = match_google_connection(c, conn_index)
                if matched:
                    m_res, m_etag, _ = matched
                    m_meta = get_google_connection_metadata(conn_index, m_res)
                    cache_google_link_etag(c, m_res, m_etag, person_metadata=m_meta)
                    ready_to_update.append(c)
                    continue
                if owner_c is not None:
                    owner_entry = results.get(str(owner_c.id)) or {}
                    owner_res = normalize_google_resource_name(
                        owner_entry.get("resourceName") or _contact_google_resource(owner_c)
                    )
                    if is_valid_google_person_resource(owner_res):
                        owner_etag = owner_entry.get("etag") or self._etag_cache.get(owner_res)
                        owner_meta = self._metadata_cache.get(owner_res) or get_google_connection_metadata(conn_index, owner_res)
                        cache_google_link_etag(c, owner_res, owner_etag, person_metadata=owner_meta)
                        ready_to_update.append(c)
                        continue
                failed_deferred.append(c)
            if ready_to_update:
                upd_res = await self.batch_update_contacts(
                    ready_to_update,
                    client=active_client,
                    upload_photos=upload_photos,
                    _prefetched_conn_index=conn_index,
                )
                results.update(upd_res)
            for c in failed_deferred:
                if str(c.id) not in results:
                    results[str(c.id)] = {
                        "resourceName": None,
                        "etag": None,
                        "error": "duplicate_create_deferred_missing_target",
                    }

    async def push_contact(
        self,
        contact: CanonicalContact,
        resource_name: Optional[str] = None,
        etag: Optional[str] = None,
        client: Optional[httpx.AsyncClient] = None,
        upload_photo: bool = False,
        _skip_existing_check: bool = False,
    ) -> Dict[str, Any]:
        """Push a CanonicalContact via paced updateContact (PATCH) or batchCreateContacts (POST).

        Before creating a new Google contact, checks `connections.list` for a match by
        normalized email, last-10 phone, or normalized full name (first+last / last+first)
        and updates via `batchUpdateContacts` if found. Never blindly retries creation on HTTP 429
        without first checking `connections.list`.
        """
        headers = self._auth_headers()
        norm_res = normalize_google_resource_name(resource_name or _contact_google_resource(contact))
        existing_link = contact.links.get("google")
        resolved_etag = str(
            etag
            or get_google_link_etag(existing_link)
            or (self._etag_cache.get(norm_res) if norm_res else "")
            or ""
        ).strip()

        async def _run(active_client: httpx.AsyncClient) -> Dict[str, Any]:
            nonlocal norm_res, existing_link, resolved_etag
            if not _skip_existing_check or not is_valid_google_person_resource(norm_res):
                conn_index = await self._resolve_existing_google_links(
                    [contact], active_client, headers
                )
                norm_res = normalize_google_resource_name(_contact_google_resource(contact))
                existing_link = contact.links.get("google")
                resolved_etag = str(
                    etag
                    or get_google_link_etag(existing_link)
                    or (self._etag_cache.get(norm_res) if norm_res else "")
                    or ""
                ).strip()
                if not is_valid_google_person_resource(norm_res):
                    batch_res: Dict[str, Dict[str, Any]] = {}
                    await self._batch_create_contacts(
                        [contact],
                        active_client,
                        headers,
                        conn_index,
                        batch_res,
                        upload_photos=upload_photo,
                    )
                    res_entry = batch_res.get(str(contact.id)) or {}
                    if res_entry.get("error"):
                        raise RuntimeError(str(res_entry["error"]))
                    return res_entry

            if norm_res:
                if not resolved_etag:
                    resolved_etag, fetched_meta = await fetch_google_person_etag_and_metadata(
                        active_client, norm_res, headers
                    )
                    resolved_etag = resolved_etag or ""
                    if fetched_meta is not None:
                        self._metadata_cache[norm_res] = fetched_meta
                body, update_fields = build_google_person_payload(
                    contact, etag=resolved_etag, for_create=False
                )
                if not update_fields:
                    return {
                        "resourceName": norm_res,
                        "etag": resolved_etag or None,
                        "skipped": True,
                    }
                cached_meta = self._metadata_cache.get(norm_res) or get_google_link_metadata(existing_link)
                body = _apply_refreshed_google_etag_and_metadata(
                    body, resolved_etag, cached_meta
                )
                resp = await self._google_request(
                    active_client,
                    "PATCH",
                    f"{PEOPLE_API_BASE}/{norm_res}:updateContact",
                    pace=True,
                    context="Google People updateContact",
                    params={"updatePersonFields": ",".join(update_fields)},
                    json=body,
                    headers=headers,
                )
                if is_stale_etag_response(resp):
                    fresh_etag, fresh_meta = await fetch_google_person_etag_and_metadata(
                        active_client, norm_res, headers
                    )
                    if fresh_etag or fresh_meta is not None:
                        if fresh_etag:
                            resolved_etag = fresh_etag
                            self._etag_cache[norm_res] = fresh_etag
                        if fresh_meta is not None:
                            self._metadata_cache[norm_res] = fresh_meta
                        cache_google_link_etag(
                            contact, norm_res, resolved_etag, person_metadata=fresh_meta
                        )
                        body, update_fields = build_google_person_payload(
                            contact, etag=resolved_etag, for_create=False
                        )
                        body = _apply_refreshed_google_etag_and_metadata(
                            body, resolved_etag, fresh_meta
                        )
                        resp = await self._google_request(
                            active_client,
                            "PATCH",
                            f"{PEOPLE_API_BASE}/{norm_res}:updateContact",
                            pace=True,
                            context="Google People updateContact (stale etag retry)",
                            params={"updatePersonFields": ",".join(update_fields)},
                            json=body,
                            headers=headers,
                        )
            else:
                batch_res = {}
                await self._batch_create_contacts(
                    [contact],
                    active_client,
                    headers,
                    build_google_connection_index([]),
                    batch_res,
                    upload_photos=upload_photo,
                )
                res_entry = batch_res.get(str(contact.id)) or {}
                if res_entry.get("error"):
                    raise RuntimeError(str(res_entry["error"]))
                return res_entry

            if resp.status_code >= 400:
                err_msg = format_google_api_error(resp, "Google People API push")
                log_event(
                    "ERROR",
                    "google",
                    "push",
                    err_msg,
                    details={
                        "contact_id": str(contact.id),
                        "resource_name": norm_res or None,
                        "status_code": resp.status_code,
                        "response_body": (resp.text or "")[:1000],
                    },
                )
                raise RuntimeError(err_msg)

            data = resp.json()
            returned_res = normalize_google_resource_name(data.get("resourceName") or norm_res)
            returned_etag = extract_google_person_etag(data) or resolved_etag or None
            returned_meta = _sanitize_google_person_metadata(data.get("metadata"))
            if returned_res:
                if returned_etag:
                    self._etag_cache[returned_res] = returned_etag
                if returned_meta is not None:
                    self._metadata_cache[returned_res] = returned_meta
                cache_google_link_etag(
                    contact, returned_res, returned_etag, person_metadata=returned_meta
                )
                if upload_photo:
                    await self.update_contact_photo(returned_res, contact, client=active_client)
                    refreshed_etag = get_google_link_etag(contact.links.get("google"))
                    if refreshed_etag:
                        data["etag"] = refreshed_etag
            return data

        if client is not None:
            return await _run(client)
        async with httpx.AsyncClient(timeout=20.0) as local_client:
            return await _run(local_client)

    async def batch_update_contacts(
        self,
        contacts: List[CanonicalContact],
        client: Optional[httpx.AsyncClient] = None,
        upload_photos: bool = True,
        _prefetched_conn_index: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """Batch-update and batch-create Google contacts in chunks of up to 200.

        - Fetches the live `connections.list` index before classifying contacts into update vs. create.
        - Re-links contacts whose stored `remote_id` is missing from live connections (e.g. deleted
          during duplicate consolidation) to the surviving Google person and updates instead of creating.
        - Strips read-only `PROFILE` / `DOMAIN_PROFILE` sources from `metadata.sources` and refreshes
          ETags via `people:batchGet` (`personFields=metadata`).
        - Creates genuinely new contacts via `people:batchCreateContacts` (chunks of 200) and never
          blindly retries creation on HTTP 429 without first checking `connections.list`.
        """
        headers = self._auth_headers()
        results: Dict[str, Dict[str, Any]] = {}
        if not contacts:
            return results

        initial_res_by_cid: Dict[str, str] = {
            str(c.id): normalize_google_resource_name(_contact_google_resource(c))
            for c in contacts
        }

        async def _run(active_client: httpx.AsyncClient) -> Dict[str, Dict[str, Any]]:
            # Fetch live connections.list index before classifying contacts into update vs. create.
            conn_index = (
                _prefetched_conn_index
                if _prefetched_conn_index is not None
                else await self._resolve_existing_google_links(contacts, active_client, headers)
            )

            # Next, batch-fetch missing ETags in chunks of 50 via https://people.googleapis.com/v1/people:batchGet.
            missing_etag_contacts: Dict[str, CanonicalContact] = {}
            for contact in contacts:
                norm_res = normalize_google_resource_name(_contact_google_resource(contact))
                if not norm_res:
                    continue
                existing_link = contact.links.get("google")
                cached_etag = str(
                    get_google_link_etag(existing_link)
                    or self._etag_cache.get(norm_res)
                    or ""
                ).strip()
                if not cached_etag:
                    missing_etag_contacts[norm_res] = contact

            if missing_etag_contacts:
                await fetch_google_person_etags_batch(
                    active_client,
                    list(missing_etag_contacts.keys()),
                    headers,
                    contacts_by_res=missing_etag_contacts,
                    etag_cache=self._etag_cache,
                    metadata_cache=self._metadata_cache,
                )

            # Partition into batchable updates (with cached etag), fallback updates, and batch creates.
            # Deduplicate by resourceName so at most one update is queued per unique Google people/{id}.
            mask_buckets: Dict[str, List[Tuple[CanonicalContact, str, str, Dict[str, Any]]]] = {}
            seen_update_resources: Set[str] = set()
            primary_cid_by_res: Dict[str, str] = {}
            dup_contacts_by_res: Dict[str, List[CanonicalContact]] = {}
            individual_queue: List[Tuple[CanonicalContact, str, Optional[str]]] = []
            create_queue: List[CanonicalContact] = []

            for contact in contacts:
                norm_res = normalize_google_resource_name(_contact_google_resource(contact))
                if not norm_res:
                    create_queue.append(contact)
                    continue
                existing_link = contact.links.get("google")
                cached_etag = str(
                    get_google_link_etag(existing_link)
                    or self._etag_cache.get(norm_res)
                    or ""
                ).strip()
                body, update_fields = build_google_person_payload(
                    contact, etag=cached_etag, for_create=False
                )
                if not update_fields:
                    results[str(contact.id)] = {
                        "resourceName": norm_res,
                        "etag": cached_etag or None,
                        "skipped": True,
                    }
                    continue
                if norm_res in seen_update_resources:
                    cached_meta = self._metadata_cache.get(norm_res) or get_google_link_metadata(existing_link)
                    cache_google_link_etag(
                        contact, norm_res, cached_etag or None, person_metadata=cached_meta
                    )
                    dup_contacts_by_res.setdefault(norm_res, []).append(contact)
                    continue
                seen_update_resources.add(norm_res)
                primary_cid_by_res[norm_res] = str(contact.id)
                if not cached_etag:
                    individual_queue.append((contact, norm_res, None))
                    continue
                update_mask = ",".join(update_fields)
                cached_meta = self._metadata_cache.get(norm_res) or get_google_link_metadata(existing_link)
                person_payload = dict(body)
                person_payload["resourceName"] = norm_res
                person_payload = _apply_refreshed_google_etag_and_metadata(
                    person_payload, cached_etag, cached_meta
                )
                mask_buckets.setdefault(update_mask, []).append(
                    (contact, norm_res, cached_etag, person_payload)
                )

            saw_batch_429 = False

            async def _execute_batch_chunk(
                update_mask: str,
                chunk: List[Tuple[CanonicalContact, str, str, Dict[str, Any]]],
                allow_stale_retry: bool = True,
            ) -> None:
                nonlocal saw_batch_429
                if not chunk:
                    return
                contacts_map: Dict[str, Dict[str, Any]] = {}
                entry_by_res: Dict[str, Tuple[CanonicalContact, str, Dict[str, Any]]] = {}
                contacts_by_res: Dict[str, CanonicalContact] = {}
                for contact, norm_res, cached_etag, person_payload in chunk:
                    contacts_map[norm_res] = person_payload
                    entry_by_res[norm_res] = (contact, cached_etag, person_payload)
                    contacts_by_res[norm_res] = contact

                batch_payload = {
                    "contacts": contacts_map,
                    "updateMask": update_mask,
                    "readMask": "metadata",
                }
                try:
                    resp = await self._google_request(
                        active_client,
                        "POST",
                        f"{PEOPLE_API_BASE}/people:batchUpdateContacts",
                        pace=True,
                        context="Google People batchUpdateContacts",
                        headers=headers,
                        json=batch_payload,
                    )
                except Exception as exc:
                    log_event(
                        "WARN",
                        "google",
                        "push",
                        f"Google batchUpdateContacts raised error; falling back to individual updateContact: {exc}",
                    )
                    for contact, norm_res, cached_etag, _ in chunk:
                        individual_queue.append((contact, norm_res, cached_etag))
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
                            retry_chunk: List[Tuple[CanonicalContact, str, str, Dict[str, Any]]] = []
                            for contact, norm_res, cached_etag, person_payload in chunk:
                                fresh_etag = fresh_etags.get(norm_res)
                                fresh_meta = retry_meta_cache.get(norm_res)
                                if fresh_etag:
                                    refreshed_payload = _apply_refreshed_google_etag_and_metadata(
                                        person_payload, fresh_etag, fresh_meta
                                    )
                                    retry_chunk.append((contact, norm_res, fresh_etag, refreshed_payload))
                                else:
                                    results[str(contact.id)] = {
                                        "resourceName": norm_res,
                                        "etag": cached_etag,
                                        "error": "stale_etag_refresh_missing",
                                    }
                            if retry_chunk:
                                await _execute_batch_chunk(
                                    update_mask, retry_chunk, allow_stale_retry=False
                                )
                            return
                        err_msg = format_google_api_error(resp, "Google People batchUpdateContacts (stale etag retry)")
                        log_event(
                            "ERROR",
                            "google",
                            "push",
                            err_msg,
                            details={"status_code": resp.status_code, "chunk_size": len(chunk)},
                        )
                        for contact, norm_res, cached_etag, _ in chunk:
                            results[str(contact.id)] = {
                                "resourceName": norm_res,
                                "etag": cached_etag,
                                "error": err_msg,
                            }
                        return

                    log_event(
                        "WARN",
                        "google",
                        "push",
                        (
                            f"{format_google_api_error(resp, 'Google People batchUpdateContacts')}; "
                            f"skipping individual fallback for {len(chunk)} contact(s)."
                            if resp.status_code == 429
                            else (
                                f"{format_google_api_error(resp, 'Google People batchUpdateContacts')}; "
                                f"falling back to individual updateContact for {len(chunk)} contact(s)."
                            )
                        ),
                        details={"status_code": resp.status_code, "chunk_size": len(chunk)},
                    )
                    if resp.status_code == 429:
                        for contact, norm_res, cached_etag, _ in chunk:
                            results[str(contact.id)] = {
                                "resourceName": norm_res,
                                "etag": cached_etag,
                                "error": "rate_limited",
                            }
                        return
                    for contact, norm_res, cached_etag, _ in chunk:
                        individual_queue.append((contact, norm_res, cached_etag))
                    return

                payload = resp.json() or {}
                update_result = payload.get("updateResult") or {}
                stale_retry_items: List[Tuple[CanonicalContact, str, str, Dict[str, Any]]] = []

                for norm_res, (contact, cached_etag, person_payload) in entry_by_res.items():
                    item_res = update_result.get(norm_res)
                    if not isinstance(item_res, dict):
                        individual_queue.append((contact, norm_res, cached_etag))
                        continue
                    http_code = int(item_res.get("httpStatusCode") or 200)
                    status_obj = item_res.get("status")
                    status_code = int(status_obj.get("code") or 0) if isinstance(status_obj, dict) else 0
                    status_msg = str(status_obj.get("message") or "") if isinstance(status_obj, dict) else ""
                    raw_person = item_res.get("person")
                    person_data: Dict[str, Any] = raw_person if isinstance(raw_person, dict) else {}
                    if 200 <= http_code < 300 and status_code == 0:
                        returned_res = normalize_google_resource_name(
                            person_data.get("resourceName") or norm_res
                        )
                        returned_etag = extract_google_person_etag(person_data) or cached_etag or None
                        returned_meta = _sanitize_google_person_metadata(person_data.get("metadata"))
                        if returned_etag:
                            self._etag_cache[returned_res] = returned_etag
                        if returned_meta is not None:
                            self._metadata_cache[returned_res] = returned_meta
                        cache_google_link_etag(
                            contact, returned_res, returned_etag, person_metadata=returned_meta
                        )
                        if upload_photos:
                            await self.update_contact_photo(
                                returned_res, contact, client=active_client
                            )
                            returned_etag = (
                                get_google_link_etag(contact.links.get("google"))
                                or returned_etag
                            )
                        results[str(contact.id)] = {
                            "resourceName": returned_res,
                            "etag": returned_etag,
                            "person": person_data,
                        }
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
                                stale_retry_items.append((contact, norm_res, cached_etag, person_payload))
                            else:
                                results[str(contact.id)] = {
                                    "resourceName": norm_res,
                                    "etag": cached_etag,
                                    "error": status_msg or f"HTTP {http_code}",
                                }
                        elif http_code == 429 or status_code == 8:
                            results[str(contact.id)] = {
                                "resourceName": norm_res,
                                "etag": cached_etag,
                                "error": status_msg or "rate_limited",
                            }
                        else:
                            individual_queue.append((contact, norm_res, cached_etag))

                if stale_retry_items and allow_stale_retry:
                    stale_contacts_by_res = {res: c for c, res, _, _ in stale_retry_items}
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
                    retry_chunk: List[Tuple[CanonicalContact, str, str, Dict[str, Any]]] = []
                    for contact, norm_res, cached_etag, person_payload in stale_retry_items:
                        fresh_etag = fresh_etags.get(norm_res)
                        fresh_meta = retry_meta_cache.get(norm_res)
                        if fresh_etag:
                            refreshed_payload = _apply_refreshed_google_etag_and_metadata(
                                person_payload, fresh_etag, fresh_meta
                            )
                            retry_chunk.append((contact, norm_res, fresh_etag, refreshed_payload))
                        else:
                            results[str(contact.id)] = {
                                "resourceName": norm_res,
                                "etag": cached_etag,
                                "error": "stale_etag_refresh_missing",
                            }
                    if retry_chunk:
                        await _execute_batch_chunk(
                            update_mask, retry_chunk, allow_stale_retry=False
                        )

            for update_mask, entries in mask_buckets.items():
                for start in range(0, len(entries), GOOGLE_BATCH_UPDATE_CHUNK_SIZE):
                    chunk = entries[start : start + GOOGLE_BATCH_UPDATE_CHUNK_SIZE]
                    await _execute_batch_chunk(update_mask, chunk, allow_stale_retry=True)

            if saw_batch_429 and (individual_queue or create_queue):
                await asyncio.sleep(GOOGLE_429_BACKOFF_SCHEDULE[0])

            for contact, norm_res, cached_etag in individual_queue:
                data = await self.push_contact(
                    contact,
                    resource_name=norm_res,
                    etag=cached_etag,
                    client=active_client,
                    upload_photo=upload_photos,
                    _skip_existing_check=True,
                )
                results[str(contact.id)] = data

            if create_queue:
                await self._batch_create_contacts(
                    create_queue,
                    active_client,
                    headers,
                    conn_index,
                    results,
                    upload_photos=upload_photos,
                )

            for norm_res, dup_contacts in dup_contacts_by_res.items():
                primary_cid = primary_cid_by_res.get(norm_res)
                primary_res = results.get(primary_cid) if primary_cid else None
                for dup_c in dup_contacts:
                    if str(dup_c.id) in results:
                        continue
                    if isinstance(primary_res, dict) and not primary_res.get("error") and not primary_res.get("skipped"):
                        final_res = normalize_google_resource_name(
                            primary_res.get("resourceName") or norm_res
                        ) or norm_res
                        final_etag = primary_res.get("etag") or self._etag_cache.get(final_res)
                        final_meta = self._metadata_cache.get(final_res)
                        cache_google_link_etag(
                            dup_c, final_res, final_etag, person_metadata=final_meta
                        )
                        results[str(dup_c.id)] = {
                            "resourceName": final_res,
                            "etag": final_etag,
                            "deduped_batch_update": True,
                        }
                    elif isinstance(primary_res, dict):
                        results[str(dup_c.id)] = dict(primary_res)
                    else:
                        results[str(dup_c.id)] = {
                            "resourceName": norm_res,
                            "etag": self._etag_cache.get(norm_res),
                            "deduped_batch_update": True,
                        }

            if _prefetched_conn_index is None:
                created_names: List[str] = []
                created_count = 0
                updated_count = 0
                relinked_count = 0
                skipped_count = 0
                for contact in contacts:
                    cid = str(contact.id)
                    entry = results.get(cid)
                    if not isinstance(entry, dict):
                        continue
                    if entry.get("skipped"):
                        skipped_count += 1
                        continue
                    if entry.get("error"):
                        continue
                    if entry.get("created"):
                        created_count += 1
                        if len(created_names) < 10:
                            created_names.append(_canonical_contact_label(contact))
                        continue
                    init_res = initial_res_by_cid.get(cid, "")
                    final_res = normalize_google_resource_name(
                        entry.get("resourceName") or _contact_google_resource(contact)
                    )
                    if entry.get("deduped_existing") or (final_res and final_res != init_res):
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

        if client is not None:
            return await _run(client)
        async with httpx.AsyncClient(timeout=30.0) as local_client:
            return await _run(local_client)

    async def push(
        self,
        contacts: List[CanonicalContact],
        upload_photos: bool = True,
    ) -> Dict[str, Dict[str, Any]]:
        """Push a collection of contacts using batched `people:batchUpdateContacts` with fallback."""
        return await self.batch_update_contacts(contacts, upload_photos=upload_photos)

    async def delete_contact(
        self,
        remote_id: str,
        client: Optional[httpx.AsyncClient] = None,
    ) -> bool:
        """Delete a Google contact via People API, treating 404 as already deleted."""
        norm_res = normalize_google_resource_name(remote_id)
        if not norm_res:
            return True
        headers = self._auth_headers()
        url = f"{PEOPLE_API_BASE}/{norm_res}:deleteContact"
        if client is not None:
            resp = await self._google_request(
                client,
                "DELETE",
                url,
                pace=True,
                context="Google People deleteContact",
                headers=headers,
            )
        else:
            async with httpx.AsyncClient(timeout=15.0) as local_client:
                resp = await self._google_request(
                    local_client,
                    "DELETE",
                    url,
                    pace=True,
                    context="Google People deleteContact",
                    headers=headers,
                )
        if resp.status_code in (200, 204, 404):
            return True
        err_msg = format_google_api_error(resp, "Google People API delete")
        log_event(
            "ERROR",
            "google",
            "delete",
            err_msg,
            details={
                "resource_name": norm_res,
                "status_code": resp.status_code,
                "response_body": (resp.text or "")[:500],
            },
        )
        return False

    async def delete_contact_group(
        self,
        resource_name: str,
        client: Optional[httpx.AsyncClient] = None,
    ) -> bool:
        """Delete a user-created Google contactGroup (`DELETE /v1/{resourceName}`), never touching system groups."""
        res = str(resource_name or "").strip()
        if not res:
            return True
        if not res.startswith("contactGroups/"):
            res = f"contactGroups/{res}"
        if res in _SYSTEM_GROUP_RESOURCES:
            return True
        headers = self._auth_headers()
        url = f"{PEOPLE_API_BASE}/{res}"
        params = {"deleteContacts": "false"}
        if client is not None:
            resp = await self._google_request(
                client,
                "DELETE",
                url,
                pace=True,
                context=f"Google contactGroup delete ({res})",
                params=params,
                headers=headers,
            )
        else:
            async with httpx.AsyncClient(timeout=20.0) as local_client:
                resp = await self._google_request(
                    local_client,
                    "DELETE",
                    url,
                    pace=True,
                    context=f"Google contactGroup delete ({res})",
                    params=params,
                    headers=headers,
                )
        if resp.status_code in (200, 204, 404):
            return True
        log_event(
            "WARN",
            "google",
            "group",
            format_google_api_error(resp, f"Google contactGroup delete ({res})"),
            details={"resource_name": res, "status_code": resp.status_code},
        )
        return False

    async def sync_groups(
        self,
        groups: List[ContactGroup],
        contacts: List[CanonicalContact],
        deleted_groups: Optional[List[DeletedGroupTombstone]] = None,
    ) -> Dict[str, Any]:
        """Push unified groups, memberships, and queued deletions to Google People `USER_CONTACT_GROUP` labels."""
        summary: Dict[str, Any] = {
            "created": 0,
            "updated": 0,
            "deleted": 0,
            "added_members": 0,
            "removed_members": 0,
            "cleared_tombstone_ids": [],
            "errors": [],
        }

        all_remote_groups = await self.get_groups(user_only=False)
        system_resources: Set[str] = set(_SYSTEM_GROUP_RESOURCES)
        user_groups_by_res: Dict[str, Dict[str, Any]] = {}
        user_groups_by_name: Dict[str, List[str]] = {}

        def _norm_label(val: Any) -> str:
            return " ".join(str(val or "").strip().lower().split())

        for raw in all_remote_groups:
            res = str(raw.get("resourceName") or "").strip()
            gtype = str(raw.get("groupType") or "").strip()
            if not res:
                continue
            if gtype == SYSTEM_CONTACT_GROUP_TYPE or res in _SYSTEM_GROUP_RESOURCES or (gtype and gtype != USER_CONTACT_GROUP_TYPE):
                system_resources.add(res)
                continue
            user_groups_by_res[res] = raw
            for raw_label in (raw.get("name"), raw.get("formattedName")):
                gname = _norm_label(raw_label)
                if gname:
                    bucket = user_groups_by_name.setdefault(gname, [])
                    if res not in bucket:
                        bucket.append(res)

        contact_google_res: Dict[uuid.UUID, str] = {}
        for c in contacts or []:
            raw_rid = (
                c.links["google"].remote_id
                if "google" in (c.links or {}) and c.links["google"].remote_id
                else (c.source_accounts or {}).get("google", "")
            )
            norm = normalize_google_resource_name(raw_rid)
            if is_valid_google_person_resource(norm):
                contact_google_res[c.id] = norm

        headers = self._auth_headers()
        async with httpx.AsyncClient(timeout=20.0) as client:
            # 1. Delete any USER_CONTACT_GROUP matching a tombstone by resourceName AND normalized name.
            for tombstone in deleted_groups or []:
                candidate_resources: List[str] = []
                stored_res = str((tombstone.remote_ids or {}).get("google") or "").strip()
                if stored_res:
                    if not stored_res.startswith("contactGroups/"):
                        stored_res = f"contactGroups/{stored_res}"
                    if stored_res not in system_resources:
                        candidate_resources.append(stored_res)

                t_low = _norm_label(tombstone.name)
                if t_low:
                    for matched_res in list(user_groups_by_name.get(t_low, [])):
                        if (
                            matched_res in user_groups_by_res
                            and matched_res not in system_resources
                            and matched_res not in candidate_resources
                        ):
                            candidate_resources.append(matched_res)

                if not candidate_resources:
                    summary["cleared_tombstone_ids"].append(tombstone.group_id)
                    continue

                all_deleted = True
                for target_res in candidate_resources:
                    if await self.delete_contact_group(target_res, client=client):
                        summary["deleted"] += 1
                        removed_raw = user_groups_by_res.pop(target_res, {})
                        for raw_label in (removed_raw.get("name"), removed_raw.get("formattedName"), tombstone.name):
                            low_label = _norm_label(raw_label)
                            if low_label and low_label in user_groups_by_name:
                                remaining = [r for r in user_groups_by_name[low_label] if r != target_res]
                                if remaining:
                                    user_groups_by_name[low_label] = remaining
                                else:
                                    user_groups_by_name.pop(low_label, None)
                    else:
                        all_deleted = False
                        summary["errors"].append(
                            f"Failed deleting Google contactGroup '{tombstone.name}' ({target_res})"
                        )
                if all_deleted:
                    summary["cleared_tombstone_ids"].append(tombstone.group_id)

            # 2. Create/update USER_CONTACT_GROUP labels and reconcile memberships.
            for group in groups or []:
                g_prov = (group.provider or "all").strip().lower()
                if g_prov not in ("all", "google", "local", "") and "google" not in (group.remote_ids or {}):
                    continue
                clean_name = (group.name or "").strip()
                if not clean_name:
                    continue

                res_name = str((group.remote_ids or {}).get("google") or "").strip()
                if not res_name and group.provider == "google" and group.remote_id:
                    res_name = str(group.remote_id).strip()
                if res_name and not res_name.startswith("contactGroups/"):
                    res_name = f"contactGroups/{res_name}"

                if res_name in system_resources:
                    continue

                created_now = False
                norm_clean_name = _norm_label(clean_name)
                if not res_name or res_name not in user_groups_by_res:
                    matched_list = user_groups_by_name.get(norm_clean_name) or []
                    matched_res = next(
                        (r for r in matched_list if r in user_groups_by_res and r not in system_resources),
                        None,
                    )
                    if matched_res:
                        res_name = matched_res
                    else:
                        create_resp = await self._google_request(
                            client,
                            "POST",
                            f"{PEOPLE_API_BASE}/contactGroups",
                            pace=True,
                            context=f"Create Google group '{clean_name}'",
                            headers=headers,
                            json={"contactGroup": {"name": clean_name}},
                        )
                        if create_resp.status_code >= 300:
                            summary["errors"].append(
                                format_google_api_error(create_resp, f"Create Google group '{clean_name}'")
                            )
                            continue
                        created_payload = create_resp.json()
                        res_name = str(created_payload.get("resourceName") or "").strip()
                        if not res_name:
                            continue
                        user_groups_by_res[res_name] = created_payload
                        user_groups_by_name.setdefault(norm_clean_name, []).append(res_name)
                        summary["created"] += 1
                        created_now = True

                if res_name in system_resources:
                    continue

                if group.remote_ids is None:
                    group.remote_ids = {}
                group.remote_ids["google"] = res_name
                if group.provider == "google" or not group.remote_id:
                    group.remote_id = res_name

                remote_meta = user_groups_by_res.get(res_name) or {}
                remote_name = str(remote_meta.get("name") or remote_meta.get("formattedName") or "").strip()
                if not created_now and remote_name and remote_name != clean_name:
                    upd_body: Dict[str, Any] = {
                        "contactGroup": {
                            "resourceName": res_name,
                            "name": clean_name,
                        },
                        "updateGroupFields": "name",
                    }
                    if remote_meta.get("etag"):
                        upd_body["contactGroup"]["etag"] = remote_meta["etag"]
                    upd_resp = await self._google_request(
                        client,
                        "PUT",
                        f"{PEOPLE_API_BASE}/{res_name}",
                        pace=True,
                        context=f"Rename Google group '{clean_name}'",
                        headers=headers,
                        json=upd_body,
                    )
                    if 200 <= upd_resp.status_code < 300:
                        user_groups_by_res[res_name] = upd_resp.json()
                        summary["updated"] += 1
                    else:
                        summary["errors"].append(
                            format_google_api_error(upd_resp, f"Rename Google group '{clean_name}'")
                        )

                # Fetch current members of this USER_CONTACT_GROUP.
                current_members: Set[str] = set()
                if not created_now:
                    get_resp = await self._google_request(
                        client,
                        "GET",
                        f"{PEOPLE_API_BASE}/{res_name}",
                        pace=True,
                        context=f"Fetch Google group members '{clean_name}'",
                        params={"maxMembers": 10000},
                        headers=headers,
                    )
                    if get_resp.status_code == 200:
                        gdata = get_resp.json()
                        if str(gdata.get("groupType") or "") == SYSTEM_CONTACT_GROUP_TYPE:
                            system_resources.add(res_name)
                            continue
                        for m_res in gdata.get("memberResourceNames") or []:
                            norm_m = normalize_google_resource_name(m_res)
                            if is_valid_google_person_resource(norm_m):
                                current_members.add(norm_m)

                desired_members: Set[str] = set()
                member_uuid_set = set(group.members or [])
                for c in contacts or []:
                    if group.id in (c.groups or []) or c.id in member_uuid_set:
                        c_res = contact_google_res.get(c.id)
                        if c_res and is_valid_google_person_resource(c_res):
                            desired_members.add(c_res)

                to_add = sorted(desired_members - current_members)
                to_remove = sorted(
                    m for m in (current_members - desired_members) if is_valid_google_person_resource(m)
                )

                chunk_size = 500
                max_len = max(len(to_add), len(to_remove))
                for offset in range(0, max_len, chunk_size):
                    add_chunk = to_add[offset : offset + chunk_size]
                    rem_chunk = to_remove[offset : offset + chunk_size]
                    if not add_chunk and not rem_chunk:
                        continue
                    mod_body: Dict[str, Any] = {}
                    if add_chunk:
                        mod_body["resourceNamesToAdd"] = add_chunk
                    if rem_chunk:
                        mod_body["resourceNamesToRemove"] = rem_chunk
                    mod_resp = await self._google_request(
                        client,
                        "POST",
                        f"{PEOPLE_API_BASE}/{res_name}/members:modify",
                        pace=True,
                        context=f"Modify members for Google group '{clean_name}'",
                        headers=headers,
                        json=mod_body,
                    )
                    if 200 <= mod_resp.status_code < 300:
                        summary["added_members"] += len(add_chunk)
                        summary["removed_members"] += len(rem_chunk)
                        if not created_now:
                            summary["updated"] += 1
                    else:
                        summary["errors"].append(
                            format_google_api_error(mod_resp, f"Modify members for Google group '{clean_name}'")
                        )

        return summary


async def fetch_google_remote_count(access_token: str) -> Optional[int]:
    """Fetch total remote Google Contacts count without storing any contact records."""
    token = (access_token or "").strip()
    if not token:
        return None
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            resp = await client.get(
                f"{PEOPLE_API_BASE}/people/me/connections",
                params={"personFields": "names", "pageSize": "1"},
                headers={"Authorization": f"Bearer {token}"},
            )
            if resp.status_code != 200:
                return None
            data = resp.json()
            total = data.get("totalItems")
            if total is None:
                total = data.get("totalPeople")
            return int(total) if total is not None else None
    except Exception:
        return None

