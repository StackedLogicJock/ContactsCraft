import re
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Set, Tuple, Union

import httpx
import vobject

from bridge.avatars import (
    embed_vcard_photo,
    extract_vcard_photo,
    get_contact_avatar_metrics,
    get_image_dimensions,
    read_contact_original_avatar,
    save_contact_avatar_with_meta,
)
from bridge.models import (
    AddressEntry,
    CanonicalContact,
    ContactGroup,
    EmailEntry,
    PhoneEntry,
)

CARDDAV_NS = {"d": "DAV:", "card": "urn:ietf:params:xml:ns:carddav"}
_MEMBER_URN_PREFIX = "urn:uuid:"


def _unfold_vcard_lines(vcard_text: str) -> List[str]:
    """Unfold RFC 2425 / RFC 6350 folded vCard lines."""
    normalized = vcard_text.replace("\r\n", "\n").replace("\r", "\n")
    unfolded: List[str] = []
    for raw_line in normalized.split("\n"):
        if not raw_line:
            continue
        if raw_line[0] in (" ", "\t") and unfolded:
            unfolded[-1] += raw_line[1:]
        else:
            unfolded.append(raw_line)
    return unfolded


def _extract_uid_from_remote_ref(remote_ref: Optional[str]) -> Optional[str]:
    """Extract the bare UID from a CardDAV href or remote_id."""
    if not remote_ref:
        return None
    cleaned = remote_ref.strip()
    if not cleaned:
        return None
    if cleaned.lower().startswith(_MEMBER_URN_PREFIX):
        cleaned = cleaned[len(_MEMBER_URN_PREFIX):].strip()
    parsed = urllib.parse.urlparse(cleaned)
    tail = (parsed.path or cleaned).rstrip("/").split("/")[-1]
    if tail.lower().endswith(".vcf"):
        tail = tail[:-4]
    tail = urllib.parse.unquote(tail).strip()
    return tail or None


def _stable_group_uuid(raw_uid: Optional[str], fallback_name: str) -> uuid.UUID:
    """Convert a CardDAV group UID into a deterministic UUID."""
    candidate = (raw_uid or "").strip()
    if candidate:
        try:
            return uuid.UUID(candidate)
        except ValueError:
            return uuid.uuid5(uuid.NAMESPACE_DNS, f"icloud-group:{candidate}")
    return uuid.uuid5(uuid.NAMESPACE_DNS, f"icloud-group-name:{fallback_name.strip().lower()}")


def _escape_vcard_text(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("\r\n", " ")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .strip()
    )


def _unescape_vcard_text(value: str) -> str:
    return (
        value.replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\;", ";")
        .replace("\\,", ",")
        .replace("\\\\", "\\")
        .strip()
    )


def is_group_vcard(vcard_text: str) -> bool:
    """Return True if the vCard represents a CardDAV group (KIND:group or X-ADDRESSBOOKSERVER-KIND:group)."""
    if not vcard_text or not vcard_text.strip():
        return False
    for line in _unfold_vcard_lines(vcard_text):
        if ":" not in line:
            continue
        prop_part, val_part = line.split(":", 1)
        prop_name = prop_part.split(";", 1)[0].strip().upper()
        # Strip optional vCard group prefix (e.g. item1.KIND)
        if "." in prop_name:
            prop_name = prop_name.rsplit(".", 1)[-1]
        if prop_name in ("KIND", "X-ADDRESSBOOKSERVER-KIND"):
            if val_part.strip().lower() == "group":
                return True
    return False


def parse_group_vcard(
    vcard_text: str,
    remote_id: Optional[str] = None,
    uid_to_contact_id: Optional[Dict[str, uuid.UUID]] = None,
) -> Optional[Tuple[ContactGroup, List[str]]]:
    """Parse a CardDAV group vCard (`KIND:group` with `X-ADDRESSBOOKSERVER-MEMBER:urn:uuid:<uid>`).

    Returns `(ContactGroup, member_uids)` or `None` if the vCard is not a group.
    """
    if not is_group_vcard(vcard_text):
        return None

    uid_value: Optional[str] = None
    fn_value: Optional[str] = None
    n_value: Optional[str] = None
    member_uids: List[str] = []
    seen_members: Set[str] = set()

    for line in _unfold_vcard_lines(vcard_text):
        if ":" not in line:
            continue
        prop_part, raw_val = line.split(":", 1)
        prop_name = prop_part.split(";", 1)[0].strip().upper()
        if "." in prop_name:
            prop_name = prop_name.rsplit(".", 1)[-1]
        val = raw_val.strip()

        if prop_name == "UID" and val:
            uid_value = val
        elif prop_name == "FN" and val:
            fn_value = _unescape_vcard_text(val)
        elif prop_name == "N" and val and not n_value:
            parts = [p.strip() for p in val.split(";") if p.strip()]
            if parts:
                n_value = _unescape_vcard_text(" ".join(parts))
        elif prop_name in ("X-ADDRESSBOOKSERVER-MEMBER", "MEMBER") and val:
            member_ref = val
            if member_ref.lower().startswith(_MEMBER_URN_PREFIX):
                member_ref = member_ref[len(_MEMBER_URN_PREFIX):].strip()
            else:
                member_ref = _extract_uid_from_remote_ref(member_ref) or member_ref
            if member_ref and member_ref not in seen_members:
                seen_members.add(member_ref)
                member_uids.append(member_ref)

    # Secondary parse with vobject if FN/UID were encoded with special parameters (e.g. QUOTED-PRINTABLE)
    if (not fn_value or not uid_value) and vobject is not None:
        try:
            card = vobject.readOne(vcard_text)
            if not uid_value and hasattr(card, "uid") and card.uid.value:
                uid_value = str(card.uid.value).strip()
            if not fn_value and hasattr(card, "fn") and card.fn.value:
                fn_value = str(card.fn.value).strip()
        except Exception:
            pass

    if not uid_value:
        uid_value = _extract_uid_from_remote_ref(remote_id)
    group_name = (fn_value or n_value or uid_value or "Untitled Group").strip()
    group_uuid = _stable_group_uuid(uid_value, group_name)

    resolved_members: List[uuid.UUID] = []
    seen_uuids: Set[uuid.UUID] = set()
    if uid_to_contact_id:
        for m_uid in member_uids:
            matched_id = (
                uid_to_contact_id.get(m_uid)
                or uid_to_contact_id.get(m_uid.lower())
                or uid_to_contact_id.get(str(uuid.uuid5(uuid.NAMESPACE_DNS, m_uid)))
            )
            if matched_id and matched_id not in seen_uuids:
                seen_uuids.add(matched_id)
                resolved_members.append(matched_id)

    resolved_rid = remote_id or uid_value
    group = ContactGroup(
        id=group_uuid,
        name=group_name,
        origin="sync",
        provider="icloud",
        remote_id=resolved_rid,
        remote_ids={"icloud": resolved_rid} if resolved_rid else {},
        members=resolved_members,
    )
    return group, member_uids


def build_group_vcard(
    group: ContactGroup,
    contacts_by_id: Optional[Dict[uuid.UUID, CanonicalContact]] = None,
    member_uids: Optional[List[str]] = None,
) -> str:
    """Serialize a ContactGroup into a CardDAV group vCard (`KIND:group`)."""
    group_uid = _extract_uid_from_remote_ref(group.remote_id) or str(group.id)
    safe_name = _escape_vcard_text(group.name or "Untitled Group")

    resolved_uids: List[str] = []
    seen: Set[str] = set()

    def _add_uid(raw: Optional[str]) -> None:
        uid_clean = _extract_uid_from_remote_ref(raw)
        if uid_clean and uid_clean not in seen:
            seen.add(uid_clean)
            resolved_uids.append(uid_clean)

    if member_uids:
        for uid_item in member_uids:
            _add_uid(uid_item)

    lookup = contacts_by_id or {}
    for member_id in group.members:
        contact = lookup.get(member_id)
        if contact is not None:
            link = contact.links.get("icloud")
            remote_ref = (link.remote_id if link else None) or contact.source_accounts.get("icloud")
            _add_uid(remote_ref or str(contact.id))
        else:
            _add_uid(str(member_id))

    lines = [
        "BEGIN:VCARD",
        "VERSION:3.0",
        "PRODID:-//ContactsCraft//EN",
        f"UID:{group_uid}",
        f"FN:{safe_name}",
        f"N:{safe_name};;;;",
        "KIND:group",
        "X-ADDRESSBOOKSERVER-KIND:group",
    ]
    for m_uid in resolved_uids:
        lines.append(f"X-ADDRESSBOOKSERVER-MEMBER:{_MEMBER_URN_PREFIX}{m_uid}")
    lines.append("END:VCARD")
    return "\r\n".join(lines) + "\r\n"


def _build_contact_uid_index(contacts: List[CanonicalContact]) -> Dict[str, uuid.UUID]:
    """Map all known iCloud UIDs, hrefs, normalized UUID5s, and canonical IDs to contact UUIDs."""
    index: Dict[str, uuid.UUID] = {}
    for contact in contacts:
        cid_str = str(contact.id)
        index[cid_str] = contact.id
        index[cid_str.lower()] = contact.id

        refs: List[Optional[str]] = [contact.source_accounts.get("icloud")]
        link = contact.links.get("icloud")
        if link and link.remote_id:
            refs.append(link.remote_id)
        if contact.raw_vcard:
            for line in _unfold_vcard_lines(contact.raw_vcard):
                if line.upper().startswith("UID:"):
                    refs.append(line.split(":", 1)[1].strip())
                    break

        for ref in refs:
            if not ref:
                continue
            index[ref] = contact.id
            index[ref.lower()] = contact.id
            bare = _extract_uid_from_remote_ref(ref)
            if bare:
                index[bare] = contact.id
                index[bare.lower()] = contact.id
                norm = str(uuid.uuid5(uuid.NAMESPACE_DNS, bare))
                index[norm] = contact.id
                index[norm.lower()] = contact.id
    return index


def _dedupe_preserve_order(items: List[str]) -> List[str]:
    result: List[str] = []
    seen: Set[str] = set()
    for item in items:
        cleaned = (item or "").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def apply_icloud_groups_to_contacts(
    contacts: List[CanonicalContact],
    parsed_groups: List[Tuple[ContactGroup, List[str]]],
    existing_groups: Optional[List[ContactGroup]] = None,
) -> List[ContactGroup]:
    """Apply pulled iCloud groups onto ContactGroup list and CanonicalContact.tags/groups.

    Local-only tags (tags not managed by iCloud groups, or belonging to local groups)
    are preserved untouched.
    """
    uid_index = _build_contact_uid_index(contacts)
    existing_all = existing_groups or []

    existing_icloud_by_remote: Dict[str, ContactGroup] = {}
    existing_icloud_by_name: Dict[str, ContactGroup] = {}
    local_group_names: Set[str] = set()
    previous_icloud_names: Set[str] = set()
    previous_icloud_ids: Set[uuid.UUID] = set()

    for grp in existing_all:
        if grp.provider == "icloud":
            previous_icloud_names.add(grp.name)
            previous_icloud_ids.add(grp.id)
            if grp.remote_id:
                existing_icloud_by_remote[grp.remote_id] = grp
                bare = _extract_uid_from_remote_ref(grp.remote_id)
                if bare:
                    existing_icloud_by_remote[bare] = grp
            existing_icloud_by_name[grp.name.strip().lower()] = grp
        elif grp.provider == "local":
            local_group_names.add(grp.name)

    synced_icloud_groups: List[ContactGroup] = []
    contact_to_group_names: Dict[uuid.UUID, List[str]] = {c.id: [] for c in contacts}
    contact_to_group_ids: Dict[uuid.UUID, List[uuid.UUID]] = {c.id: [] for c in contacts}

    for parsed_group, member_uids in parsed_groups:
        bare_remote = _extract_uid_from_remote_ref(parsed_group.remote_id)
        existing_match = (
            (existing_icloud_by_remote.get(parsed_group.remote_id) if parsed_group.remote_id else None)
            or (existing_icloud_by_remote.get(bare_remote) if bare_remote else None)
            or existing_icloud_by_name.get(parsed_group.name.strip().lower())
        )
        group_id = existing_match.id if existing_match else parsed_group.id

        resolved_members: List[uuid.UUID] = []
        seen_member_ids: Set[uuid.UUID] = set()
        for m_uid in member_uids:
            cid = (
                uid_index.get(m_uid)
                or uid_index.get(m_uid.lower())
                or uid_index.get(str(uuid.uuid5(uuid.NAMESPACE_DNS, m_uid)))
            )
            if cid and cid not in seen_member_ids:
                seen_member_ids.add(cid)
                resolved_members.append(cid)

        group_obj = ContactGroup(
            id=group_id,
            name=parsed_group.name,
            provider="icloud",
            remote_id=parsed_group.remote_id,
            members=resolved_members,
        )
        synced_icloud_groups.append(group_obj)

        for cid in resolved_members:
            if cid in contact_to_group_names:
                contact_to_group_names[cid].append(group_obj.name)
                contact_to_group_ids[cid].append(group_obj.id)

    managed_icloud_names = (previous_icloud_names | {g.name for g in synced_icloud_groups}) - local_group_names
    managed_icloud_ids = previous_icloud_ids | {g.id for g in synced_icloud_groups}

    for contact in contacts:
        new_icloud_tags = contact_to_group_names.get(contact.id, [])
        # Keep every local-only tag (and any non-iCloud provider tag) untouched
        preserved_tags = [
            tag for tag in contact.tags if tag not in managed_icloud_names
        ]
        contact.tags = _dedupe_preserve_order(preserved_tags + new_icloud_tags)

        # Keep non-iCloud group memberships untouched; replace iCloud group IDs
        preserved_group_ids = [
            gid for gid in contact.groups if gid not in managed_icloud_ids
        ]
        updated_group_ids = list(preserved_group_ids)
        for gid in contact_to_group_ids.get(contact.id, []):
            if gid not in updated_group_ids:
                updated_group_ids.append(gid)
        contact.groups = updated_group_ids

    return synced_icloud_groups


def build_icloud_group_vcards_for_push(
    contacts: List[CanonicalContact],
    groups: List[ContactGroup],
    addressbook_url: Optional[str] = None,
    tag_driven: bool = False,
) -> List[Dict[str, Any]]:
    """Build CardDAV group vCard payloads for iCloud ContactGroups without touching local-only tags/groups.

    Only `ContactGroup` objects with `provider == "icloud"` are emitted.
    Local-only tags on `CanonicalContact.tags` that do not match an iCloud `ContactGroup`
    are ignored and left untouched.
    """
    contacts_by_id: Dict[uuid.UUID, CanonicalContact] = {c.id: c for c in contacts}
    base_url = addressbook_url.rstrip("/") if addressbook_url else None
    payloads: List[Dict[str, Any]] = []

    for group in groups:
        if group.provider != "icloud":
            continue

        member_ids: List[uuid.UUID] = []
        seen_ids: Set[uuid.UUID] = set()

        for contact in contacts:
            in_tags = group.name in contact.tags
            in_groups = group.id in contact.groups or contact.id in group.members
            is_member = in_tags if tag_driven else (in_tags or in_groups)
            if is_member and contact.id not in seen_ids:
                seen_ids.add(contact.id)
                member_ids.append(contact.id)

        # Keep synced group.members aligned with resolved members
        group.members = list(member_ids)
        vcard_str = build_group_vcard(group, contacts_by_id=contacts_by_id)

        group_uid = _extract_uid_from_remote_ref(group.remote_id) or str(group.id)
        if group.remote_id and group.remote_id.startswith("http"):
            target_url = group.remote_id
        elif base_url:
            target_url = f"{base_url}/{group_uid}.vcf"
        else:
            target_url = f"{group_uid}.vcf"

        member_uids: List[str] = []
        for cid in member_ids:
            contact = contacts_by_id.get(cid)
            if contact is not None:
                link = contact.links.get("icloud")
                ref = (link.remote_id if link else None) or contact.source_accounts.get("icloud")
                uid_val = _extract_uid_from_remote_ref(ref) or str(contact.id)
                if uid_val not in member_uids:
                    member_uids.append(uid_val)

        payloads.append(
            {
                "group": group,
                "url": target_url,
                "vcard": vcard_str,
                "member_uids": member_uids,
            }
        )

    return payloads


class iCloudCardDAVClient:
    def __init__(self, username: str, app_password: str, base_url: str = "https://contacts.icloud.com"):
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.auth = (username, app_password)
        self.client = httpx.AsyncClient(http2=True, auth=self.auth, follow_redirects=True)

    async def discover(self, principal_url: str) -> List[Dict[str, Any]]:
        """PROPFIND discovery for CardDAV addressbook collections."""
        headers = {
            "Depth": "1",
            "Content-Type": "application/xml; charset=utf-8",
        }
        body = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<d:propfind xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">'
            "<d:prop><d:resourcetype/><d:displayname/></d:prop>"
            "</d:propfind>"
        )
        try:
            resp = await self.client.request("PROPFIND", principal_url, headers=headers, content=body)
            if resp.status_code not in (200, 207):
                return []
            root = ET.fromstring(resp.text)
            discovered: List[Dict[str, Any]] = []
            for response_el in root.findall(".//d:response", CARDDAV_NS):
                if response_el.find(".//card:addressbook", CARDDAV_NS) is None:
                    continue
                href_el = response_el.find("d:href", CARDDAV_NS)
                name_el = response_el.find(".//d:displayname", CARDDAV_NS)
                if href_el is not None and href_el.text:
                    discovered.append(
                        {
                            "href": urllib.parse.urljoin(principal_url, href_el.text.strip()),
                            "displayname": (name_el.text or "").strip() if name_el is not None else "",
                        }
                    )
            return discovered
        except Exception:
            return []

    async def sync_incremental(
        self,
        sync_token: Optional[str] = None,
        addressbook_url: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Run a CardDAV REPORT sync and return both contact and group (`KIND:group`) vCard entries."""
        target_url = (addressbook_url or self.base_url).rstrip("/") + "/"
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

        resp = await self.client.request(
            "REPORT",
            target_url,
            headers={"Depth": depth, "Content-Type": "application/xml; charset=utf-8"},
            content=report_body,
        )
        if resp.status_code not in (200, 207):
            return []

        entries = self._parse_multistatus_response(resp.text, base_url=target_url)
        for entry in entries:
            if entry.get("kind") == "contact" and entry.get("vcard"):
                entry["photo_bytes"] = await self.extract_contact_photo(
                    entry["vcard"],
                    base_url=entry.get("href") or target_url,
                )
        return entries

    async def extract_contact_photo(
        self,
        vcard_text: str,
        base_url: Optional[str] = None,
    ) -> Optional[bytes]:
        """Extract vCard PHOTO bytes from inline Base64 or an authenticated CardDAV URI."""
        inline_bytes, photo_uri = extract_vcard_photo(vcard_text)
        if inline_bytes:
            return inline_bytes
        if not photo_uri:
            return None
        resolved_url = urllib.parse.urljoin(base_url, photo_uri) if base_url else photo_uri
        try:
            resp = await self.client.get(resolved_url)
            if resp.status_code == 200 and resp.content:
                return resp.content
        except Exception:
            return None
        return None

    async def cache_contact_photo(
        self,
        contact: CanonicalContact,
        vcard_text: str,
        base_url: Optional[str] = None,
    ) -> bool:
        """Pull and locally cache a contact's vCard PHOTO non-destructively (resolution-wins)."""
        raw_bytes = await self.extract_contact_photo(vcard_text, base_url=base_url)
        if not raw_bytes:
            return False
        try:
            if contact.avatar_source == "manual" and contact.avatar_hash:
                return False
            inc_w, inc_h = get_image_dimensions(raw_bytes)
            local_w, local_h, local_size = get_contact_avatar_metrics(contact.id)
            local_w = local_w or (contact.avatar_width or 0)
            local_h = local_h or (contact.avatar_height or 0)
            has_local = bool(contact.avatar_hash or local_w * local_h > 0 or local_size > 0)
            if has_local and (inc_w * inc_h) <= (local_w * local_h):
                return False
            saved = save_contact_avatar_with_meta(contact.id, raw_bytes)
            contact.avatar_url = saved["avatar_url"]
            contact.avatar_hash = saved["avatar_hash"]
            contact.avatar_width = saved["width"]
            contact.avatar_height = saved["height"]
            contact.avatar_source = "icloud"
            return True
        except Exception:
            return False

    def embed_contact_photo(
        self,
        vcard_content: str,
        contact_id: Optional[Union[str, uuid.UUID]] = None,
        photo_bytes: Optional[bytes] = None,
    ) -> str:
        """Embed high-res PHOTO;ENCODING=b;TYPE=JPEG into a vCard string for CardDAV push."""
        data = photo_bytes
        if data is None and contact_id is not None:
            data = read_contact_original_avatar(contact_id)
        if not data:
            return vcard_content
        return embed_vcard_photo(vcard_content, data)

    def _parse_multistatus_response(
        self, xml_body: str, base_url: str
    ) -> List[Dict[str, Any]]:
        """Parse a CardDAV multistatus XML body into contact and group vCard entries."""
        root = ET.fromstring(xml_body)
        token_el = root.find(".//d:sync-token", CARDDAV_NS)
        next_token = token_el.text.strip() if (token_el is not None and token_el.text) else None

        entries: List[Dict[str, Any]] = []
        for response_el in root.findall(".//d:response", CARDDAV_NS):
            href_el = response_el.find("d:href", CARDDAV_NS)
            if href_el is None or not href_el.text:
                continue
            href = urllib.parse.urljoin(base_url, href_el.text.strip())
            status_el = response_el.find("d:status", CARDDAV_NS)
            if status_el is not None and status_el.text and "404" in status_el.text:
                entries.append(
                    {
                        "kind": "deleted",
                        "href": href,
                        "deleted": True,
                        "next_sync_token": next_token,
                    }
                )
                continue

            etag_el = response_el.find(".//d:getetag", CARDDAV_NS)
            etag = etag_el.text.strip() if (etag_el is not None and etag_el.text) else None
            data_el = response_el.find(".//card:address-data", CARDDAV_NS)
            vcard_text = data_el.text if (data_el is not None and data_el.text) else None
            if not vcard_text:
                continue

            parsed_group = parse_group_vcard(vcard_text, remote_id=href)
            if parsed_group is not None:
                group_obj, member_uids = parsed_group
                entries.append(
                    {
                        "kind": "group",
                        "href": href,
                        "etag": etag,
                        "vcard": vcard_text,
                        "group": group_obj,
                        "member_uids": member_uids,
                        "next_sync_token": next_token,
                    }
                )
            else:
                entries.append(
                    {
                        "kind": "contact",
                        "href": href,
                        "etag": etag,
                        "vcard": vcard_text,
                        "next_sync_token": next_token,
                    }
                )

        return entries

    async def sync_groups(
        self,
        contacts: List[CanonicalContact],
        existing_groups: Optional[List[ContactGroup]] = None,
        sync_token: Optional[str] = None,
        addressbook_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Pull CardDAV items, map `KIND:group` vCards to ContactGroup + CanonicalContact.tags.

        Local-only tags on contacts are left untouched.
        """
        entries = await self.sync_incremental(
            sync_token=sync_token,
            addressbook_url=addressbook_url,
        )
        parsed_groups: List[Tuple[ContactGroup, List[str]]] = []
        contact_vcards: List[Dict[str, Any]] = []
        deleted_hrefs: List[str] = []
        next_token: Optional[str] = sync_token

        for item in entries:
            if item.get("next_sync_token"):
                next_token = item["next_sync_token"]
            kind = item.get("kind")
            if kind == "group":
                parsed_groups.append((item["group"], item["member_uids"]))
            elif kind == "contact":
                contact_vcards.append(item)
            elif kind == "deleted":
                deleted_hrefs.append(item["href"])

        synced_groups = apply_icloud_groups_to_contacts(
            contacts=contacts,
            parsed_groups=parsed_groups,
            existing_groups=existing_groups,
        )
        return {
            "groups": synced_groups,
            "contact_vcards": contact_vcards,
            "deleted_hrefs": deleted_hrefs,
            "next_sync_token": next_token,
        }

    async def get_contact(self, vcard_url: str) -> Optional[Dict[str, Any]]:
        resp = await self.client.get(vcard_url)
        if resp.status_code == 200:
            photo_bytes = await self.extract_contact_photo(resp.text, base_url=vcard_url)
            return {
                "vcard": resp.text,
                "etag": resp.headers.get("etag"),
                "photo_bytes": photo_bytes,
            }
        return None

    async def get_group(
        self,
        vcard_url: str,
        uid_to_contact_id: Optional[Dict[str, uuid.UUID]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Fetch and parse a single CardDAV group vCard."""
        resp = await self.client.get(vcard_url)
        if resp.status_code != 200:
            return None
        parsed = parse_group_vcard(
            resp.text,
            remote_id=vcard_url,
            uid_to_contact_id=uid_to_contact_id,
        )
        if parsed is None:
            return None
        group_obj, member_uids = parsed
        return {
            "group": group_obj,
            "member_uids": member_uids,
            "vcard": resp.text,
            "etag": resp.headers.get("etag"),
        }

    async def update_contact(
        self,
        vcard_url: str,
        etag: str,
        vcard_content: str,
        contact_id: Optional[Union[str, uuid.UUID]] = None,
        photo_bytes: Optional[bytes] = None,
    ) -> bool:
        # Optimistic concurrency check
        payload = self.embed_contact_photo(
            vcard_content,
            contact_id=contact_id,
            photo_bytes=photo_bytes,
        )
        headers = {
            "If-Match": etag,
            "Content-Type": "text/vcard; charset=utf-8",
        }
        resp = await self.client.put(vcard_url, content=payload.encode("utf-8"), headers=headers)
        return resp.status_code in (200, 204)

    async def upsert_group(
        self,
        group: ContactGroup,
        addressbook_url: str,
        contacts_by_id: Optional[Dict[uuid.UUID, CanonicalContact]] = None,
        member_uids: Optional[List[str]] = None,
        etag: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Create or update a CardDAV group vCard (`KIND:group`) via HTTP PUT."""
        group_uid = _extract_uid_from_remote_ref(group.remote_id) or str(group.id)
        if group.remote_id and group.remote_id.startswith("http"):
            target_url = group.remote_id
        else:
            target_url = f"{addressbook_url.rstrip('/')}/{group_uid}.vcf"

        vcard_content = build_group_vcard(
            group,
            contacts_by_id=contacts_by_id,
            member_uids=member_uids,
        )
        headers: Dict[str, str] = {"Content-Type": "text/vcard; charset=utf-8"}
        if etag:
            headers["If-Match"] = etag

        resp = await self.client.put(
            target_url,
            content=vcard_content.encode("utf-8"),
            headers=headers,
        )
        if resp.status_code in (200, 201, 204):
            group.remote_id = target_url
            return {
                "remote_id": target_url,
                "etag": resp.headers.get("etag") or etag,
                "vcard": vcard_content,
            }
        return None

    async def push_groups(
        self,
        contacts: List[CanonicalContact],
        groups: List[ContactGroup],
        addressbook_url: str,
        etags: Optional[Dict[str, str]] = None,
        tag_driven: bool = False,
    ) -> List[Dict[str, Any]]:
        """Push all iCloud ContactGroups as `KIND:group` vCards, leaving local-only tags untouched."""
        payloads = build_icloud_group_vcards_for_push(
            contacts=contacts,
            groups=groups,
            addressbook_url=addressbook_url,
            tag_driven=tag_driven,
        )
        etag_map = etags or {}
        results: List[Dict[str, Any]] = []
        for item in payloads:
            group: ContactGroup = item["group"]
            target_url: str = item["url"]
            vcard_str: str = item["vcard"]
            headers: Dict[str, str] = {"Content-Type": "text/vcard; charset=utf-8"}
            match_etag = etag_map.get(target_url) or (etag_map.get(group.remote_id) if group.remote_id else None)
            if match_etag:
                headers["If-Match"] = match_etag
            resp = await self.client.put(
                target_url,
                content=vcard_str.encode("utf-8"),
                headers=headers,
            )
            ok = resp.status_code in (200, 201, 204)
            if ok:
                group.remote_id = target_url
            results.append(
                {
                    "group_id": str(group.id),
                    "name": group.name,
                    "remote_id": target_url,
                    "etag": resp.headers.get("etag") or match_etag,
                    "ok": ok,
                    "status_code": resp.status_code,
                    "member_uids": item["member_uids"],
                }
            )
        return results

    async def delete_contact(self, vcard_url: str, etag: str) -> bool:
        headers = {"If-Match": etag}
        resp = await self.client.delete(vcard_url, headers=headers)
        return resp.status_code in (200, 204, 202)

    async def delete_group(self, group_url: str, etag: Optional[str] = None) -> bool:
        headers: Dict[str, str] = {}
        if etag:
            headers["If-Match"] = etag
        resp = await self.client.delete(group_url, headers=headers)
        return resp.status_code in (200, 204, 202, 404)

    async def normalize_uid_to_uuid(self, icloud_uid: str) -> str:
        # iCloud UIDs are often non-UUID. Convert to a stable UUID for local mapping.
        namespace = uuid.NAMESPACE_DNS
        return str(uuid.uuid5(namespace, icloud_uid))
