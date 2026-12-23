import base64
import datetime
import os
from pathlib import Path
import re
import uuid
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

from bridge.models import AccountConfig, CanonicalContact, ContactGroup

PEOPLE_API_BASE = "https://people.googleapis.com/v1"
USER_CONTACT_GROUP_TYPE = "USER_CONTACT_GROUP"
MY_CONTACTS_RESOURCE = "contactGroups/myContacts"
GOOGLE_OAUTH_SCOPES = ["https://www.googleapis.com/auth/contacts"]
GOOGLE_WRITABLE_PERSON_FIELDS = (
    "names",
    "nicknames",
    "emailAddresses",
    "phoneNumbers",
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


async def fetch_google_person_etag(
    client: httpx.AsyncClient,
    resource_name: str,
    headers: Dict[str, str],
) -> Optional[str]:
    """Fetch the latest `etag` for a Google Person resource via `people.get`."""
    norm_res = normalize_google_resource_name(resource_name)
    if not norm_res:
        return None
    resp = await client.get(
        f"{PEOPLE_API_BASE}/{norm_res}",
        params={"personFields": "metadata"},
        headers=headers,
    )
    if resp.status_code == 200:
        try:
            data = resp.json()
            etag = str(data.get("etag") or "").strip()
            if etag:
                return etag
        except Exception:
            return None
    return None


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
    resolved_token_path.parent.mkdir(parents=True, exist_ok=True)
    resolved_token_path.write_text(creds.to_json(), encoding="utf-8")
    try:
        os.chmod(str(resolved_token_path), 0o600)
    except OSError:
        pass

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
    if raw_group.get("groupType") != USER_CONTACT_GROUP_TYPE:
        return False
    metadata = raw_group.get("metadata") or {}
    if metadata.get("deleted") is True:
        return False
    name = (raw_group.get("name") or raw_group.get("formattedName") or "").strip()
    resource_name = (raw_group.get("resourceName") or "").strip()
    return bool(name and resource_name)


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

    return ContactGroup(
        id=group_id,
        name=name,
        provider="google",
        remote_id=resource_name,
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


async def fetch_google_photo_bytes(
    photo_url: str,
    client: Optional[httpx.AsyncClient] = None,
    target_size: int = 800,
) -> Optional[bytes]:
    """Download a Google People photo requesting =s800 first, falling back to the original URL."""
    cleaned = (photo_url or "").strip()
    if not cleaned:
        return None
    upgraded = upgrade_google_photo_url(cleaned, target_size=target_size)
    candidates = [upgraded] if upgraded == cleaned else [upgraded, cleaned]

    async def _try_with_client(active_client: httpx.AsyncClient) -> Optional[bytes]:
        for candidate_url in candidates:
            try:
                resp = await active_client.get(candidate_url)
                if resp.status_code == 200 and resp.content:
                    w, h = get_image_dimensions(resp.content)
                    if w > 0 and h > 0:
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
                creds.refresh(GoogleAuthRequest())
                token_file.write_text(creds.to_json(), encoding="utf-8")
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
        """Return the primary non-default Google People photo URL, if any."""
        photos = person.get("photos") or []
        fallback_url: Optional[str] = None
        for photo in photos:
            if not isinstance(photo, dict):
                continue
            if photo.get("default") is True:
                continue
            url = str(photo.get("url") or "").strip()
            if not url:
                continue
            if (photo.get("metadata") or {}).get("primary"):
                return url
            if fallback_url is None:
                fallback_url = url
        return fallback_url

    async def download_contact_photo(
        self,
        person: Dict[str, Any],
        contact: Optional[CanonicalContact] = None,
    ) -> Optional[bytes]:
        """Download a high-res non-default Google People photo (=s800 fallback) and cache non-destructively."""
        photo_url = self.extract_photo_url(person)
        if not photo_url:
            return None
        raw_bytes = await fetch_google_photo_bytes(photo_url)
        if not raw_bytes:
            return None

        if contact is not None:
            try:
                if contact.avatar_source == "manual" and contact.avatar_hash:
                    return raw_bytes
                inc_w, inc_h = get_image_dimensions(raw_bytes)
                local_w, local_h, local_size = get_contact_avatar_metrics(contact.id)
                local_w = local_w or (contact.avatar_width or 0)
                local_h = local_h or (contact.avatar_height or 0)
                has_local = bool(contact.avatar_hash or local_w * local_h > 0 or local_size > 0)
                if has_local and (inc_w * inc_h) <= (local_w * local_h):
                    return raw_bytes
                saved = save_contact_avatar_with_meta(contact.id, raw_bytes)
                contact.avatar_url = saved["avatar_url"]
                contact.avatar_hash = saved["avatar_hash"]
                contact.avatar_width = saved["width"]
                contact.avatar_height = saved["height"]
                contact.avatar_source = "google"
            except Exception:
                return raw_bytes
        return raw_bytes

    async def update_contact_photo(
        self,
        resource_name: str,
        contact: CanonicalContact,
        photo_bytes: Optional[bytes] = None,
        force: bool = False,
    ) -> bool:
        """Upload a contact's high-res avatar via Google People updateContactPhoto when avatar_hash changes."""
        if not resource_name:
            return False
        link = contact.links.get("google")
        if not force:
            if not contact.avatar_hash:
                return False
            if link and link.last_synced_avatar_hash == contact.avatar_hash:
                return False

        raw = photo_bytes if photo_bytes is not None else read_contact_original_avatar(contact.id)
        if not raw:
            return False

        headers = self._auth_headers()
        headers["Content-Type"] = "application/json"
        payload = {
            "photoBytes": base64.b64encode(raw).decode("ascii"),
            "personFields": "photos",
        }
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.patch(
                f"{PEOPLE_API_BASE}/{resource_name}:updateContactPhoto",
                headers=headers,
                json=payload,
            )
            if resp.status_code == 200:
                if link is not None and contact.avatar_hash:
                    link.last_synced_avatar_hash = contact.avatar_hash
                return True
        return False

    async def get_contacts(self, sync_token: Optional[str] = None) -> Dict[str, Any]:
        """Fetch contacts from Google People API including photos and group memberships."""
        headers = self._auth_headers()
        params: Dict[str, Any] = {
            "personFields": "names,nicknames,emailAddresses,phoneNumbers,addresses,biographies,memberships,metadata,photos",
            "pageSize": 1000,
            "requestSyncToken": "true",
        }
        if sync_token:
            params["syncToken"] = sync_token

        connections: List[Dict[str, Any]] = []
        next_sync_token: Optional[str] = sync_token
        page_token: Optional[str] = None

        async with httpx.AsyncClient(timeout=20.0) as client:
            while True:
                req_params = dict(params)
                if page_token:
                    req_params["pageToken"] = page_token
                resp = await client.get(
                    f"{PEOPLE_API_BASE}/people/me/connections",
                    headers=headers,
                    params=req_params,
                )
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
                data = resp.json()
                connections.extend(data.get("connections") or [])
                if data.get("nextSyncToken"):
                    next_sync_token = data["nextSyncToken"]
                page_token = data.get("nextPageToken")
                if not page_token:
                    break

        return {
            "connections": connections,
            "nextSyncToken": next_sync_token,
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
                resp = await client.get(
                    f"{PEOPLE_API_BASE}/contactGroups",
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
            resp = await client.post(
                f"{PEOPLE_API_BASE}/contactGroups",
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
            resp = await client.post(
                f"{PEOPLE_API_BASE}/{resource_name}/members:modify",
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

    async def push_contact(
        self,
        contact: CanonicalContact,
        resource_name: Optional[str] = None,
        etag: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Push a CanonicalContact to Google People API via updateContact (PATCH) or createContact (POST)."""
        headers = self._auth_headers()
        norm_res = normalize_google_resource_name(resource_name or _contact_google_resource(contact))
        existing_link = contact.links.get("google")
        resolved_etag = str(etag or (existing_link.etag if existing_link else None) or "").strip()

        async with httpx.AsyncClient(timeout=15.0) as client:
            if norm_res:
                if not resolved_etag:
                    resolved_etag = await fetch_google_person_etag(client, norm_res, headers) or ""
                body, update_fields = build_google_person_payload(
                    contact, etag=resolved_etag, for_create=False
                )
                if not update_fields:
                    return {
                        "resourceName": norm_res,
                        "etag": resolved_etag or None,
                        "skipped": True,
                    }
                resp = await client.patch(
                    f"{PEOPLE_API_BASE}/{norm_res}:updateContact",
                    params={"updatePersonFields": ",".join(update_fields)},
                    json=body,
                    headers=headers,
                )
                if resp.status_code in (400, 409, 412):
                    fresh_etag = await fetch_google_person_etag(client, norm_res, headers)
                    if fresh_etag and fresh_etag != resolved_etag:
                        resolved_etag = fresh_etag
                        body, update_fields = build_google_person_payload(
                            contact, etag=resolved_etag, for_create=False
                        )
                        resp = await client.patch(
                            f"{PEOPLE_API_BASE}/{norm_res}:updateContact",
                            params={"updatePersonFields": ",".join(update_fields)},
                            json=body,
                            headers=headers,
                        )
            else:
                body, _ = build_google_person_payload(contact, etag=None, for_create=True)
                resp = await client.post(
                    f"{PEOPLE_API_BASE}/people:createContact",
                    json=body,
                    headers=headers,
                )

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
            returned_etag = data.get("etag") or resolved_etag or None
            if returned_res:
                from bridge.models import ProviderLink

                contact.links["google"] = ProviderLink(
                    provider="google",
                    remote_id=returned_res,
                    etag=returned_etag,
                    last_synced_hash=existing_link.last_synced_hash if existing_link else None,
                    last_synced_avatar_hash=existing_link.last_synced_avatar_hash if existing_link else None,
                )
                contact.source_accounts["google"] = returned_res
            return data
