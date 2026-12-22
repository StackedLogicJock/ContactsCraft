import datetime
import json
import os
from pathlib import Path
import time
import uuid
from typing import Any, Dict, List, Optional, Set

import httpx
import msal

from bridge.avatars import (
    get_contact_avatar_metrics,
    get_image_dimensions,
    read_contact_original_avatar,
    save_contact_avatar_with_meta,
)
from bridge.models import (
    AccountConfig,
    AddressEntry,
    CanonicalContact,
    ContactGroup,
    EmailEntry,
    PhoneEntry,
    ProviderLink,
)

GRAPH_API_BASE = "https://graph.microsoft.com/v1.0"
M365_OAUTH_SCOPES = ["Contacts.ReadWrite"]
BRIDGE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BRIDGE_DIR.parent
DEFAULT_M365_CACHE_PATH = BRIDGE_DIR / ".state" / "m365_token_cache.json"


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

    interactive_kwargs: Dict[str, Any] = {"scopes": effective_scopes}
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
        resolved_cache_path.write_text(token_cache.serialize(), encoding="utf-8")
        try:
            os.chmod(str(resolved_cache_path), 0o600)
        except OSError:
            pass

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
) -> Dict[str, Any]:
    """Serialize a `CanonicalContact` to a Microsoft Graph contact payload, mapping `groups` to `categories`."""
    display_name = f"{contact.first_name} {contact.last_name}".strip() or "Unnamed Contact"
    email_addresses = [
        {"name": display_name, "address": str(e.email)}
        for e in contact.emails
    ]
    mobile_phone: Optional[str] = None
    business_phones: List[str] = []
    home_phones: List[str] = []
    for p in contact.phones:
        lbl = (p.label or "").strip().lower()
        if lbl in ("mobile", "cell") and mobile_phone is None:
            mobile_phone = p.number
        elif lbl == "home":
            home_phones.append(p.number)
        else:
            business_phones.append(p.number)

    payload: Dict[str, Any] = {
        "givenName": contact.first_name,
        "surname": contact.last_name,
        "displayName": display_name,
        "emailAddresses": email_addresses,
        "businessPhones": business_phones,
        "homePhones": home_phones,
        "categories": canonical_groups_to_graph_categories(
            contact, groups=groups, excluded_names=excluded_tags
        ),
    }
    if contact.nick_name is not None:
        payload["nickName"] = contact.nick_name
    if mobile_phone is not None:
        payload["mobilePhone"] = mobile_phone
    if contact.notes is not None:
        payload["personalNotes"] = contact.notes

    for addr in contact.addresses:
        lbl = (addr.label or "").strip().lower()
        addr_dict = {
            "street": addr.street or "",
            "city": addr.city or "",
            "state": addr.state or "",
            "postalCode": addr.zip or "",
            "countryOrRegion": addr.country or "",
        }
        if lbl == "work":
            payload["businessAddress"] = addr_dict
        elif "homeAddress" not in payload:
            payload["homeAddress"] = addr_dict

    return payload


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
        groups.append(
            ContactGroup(
                id=grp_id,
                name=name,
                provider="m365",
                remote_id=name,
                members=member_ids,
            )
        )
    return groups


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
            result = self.app.acquire_token_for_client(scopes=self.scopes)
        else:
            accounts = self.app.get_accounts()
            result = (
                self.app.acquire_token_silent(self.scopes, account=accounts[0])
                if accounts
                else None
            ) or {}
        if isinstance(result, dict) and "access_token" in result:
            if self.token_cache.has_state_changed:
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                self.cache_path.write_text(self.token_cache.serialize(), encoding="utf-8")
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
        """Fetch `/me/contacts/{id}/photo/$value` from Microsoft Graph, handling 404 gracefully."""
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
                return resp.content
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
        """PUT JPEG bytes to `/me/contacts/{id}/photo/$value` when avatar_hash changes."""
        if not remote_id:
            return False
        link = contact.links.get("m365")
        if not force:
            if not contact.avatar_hash:
                return False
            if link and link.last_synced_avatar_hash == contact.avatar_hash:
                return False

        raw = photo_bytes if photo_bytes is not None else read_contact_original_avatar(contact.id)
        if not raw:
            return False

        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "image/jpeg",
        }
        url = f"{GRAPH_API_BASE}/me/contacts/{remote_id}/photo/$value"
        if client is not None:
            resp = await client.put(url, headers=headers, content=raw)
        else:
            async with httpx.AsyncClient(timeout=20.0) as local_client:
                resp = await local_client.put(url, headers=headers, content=raw)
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
    ) -> Dict[str, Any]:
        """Pull contacts via Graph delta and map `categories: List[str]` into unified `groups`."""
        delta = await self.get_contacts_delta(access_token=access_token, sync_token=sync_token)
        existing_map = existing_by_remote_id or {}

        contacts: List[CanonicalContact] = []
        deleted_ids: List[str] = []
        categories_by_contact: Dict[uuid.UUID, List[str]] = {}

        async with httpx.AsyncClient(timeout=15.0) as photo_client:
            for raw in delta.get("value") or []:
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
                                inc_w, inc_h = get_image_dimensions(photo_bytes)
                                local_w, local_h, local_size = get_contact_avatar_metrics(contact.id)
                                local_w = local_w or (contact.avatar_width or 0)
                                local_h = local_h or (contact.avatar_height or 0)
                                has_local = bool(contact.avatar_hash or local_w * local_h > 0 or local_size > 0)
                                if not has_local or (inc_w * inc_h) > (local_w * local_h):
                                    saved = save_contact_avatar_with_meta(contact.id, photo_bytes)
                                    contact.avatar_url = saved["avatar_url"]
                                    contact.avatar_hash = saved["avatar_hash"]
                                    contact.avatar_width = saved["width"]
                                    contact.avatar_height = saved["height"]
                                    contact.avatar_source = "m365"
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
            "next_sync_token": delta.get("@odata.deltaLink"),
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
        existing_link = contact.links.get("m365")
        prev_avatar_hash = existing_link.last_synced_avatar_hash if existing_link else None
        target_id = remote_id or (
            existing_link.remote_id if existing_link else None
        ) or contact.source_accounts.get("m365")

        async with httpx.AsyncClient(timeout=20.0) as client:
            if target_id:
                resp = await client.patch(
                    f"{GRAPH_API_BASE}/me/contacts/{target_id}",
                    headers=headers,
                    json=payload,
                )
            else:
                resp = await client.post(
                    f"{GRAPH_API_BASE}/me/contacts",
                    headers=headers,
                    json=payload,
                )
            if not (200 <= resp.status_code < 300):
                raise RuntimeError(
                    f"Microsoft Graph contact upsert failed (HTTP {resp.status_code})"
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
