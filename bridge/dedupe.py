import datetime
import json
import os
import uuid
from itertools import combinations
from typing import Any, Dict, List, Optional, Set, Tuple, Union

try:
    import jaro_winkler as _jaro_winkler_mod
except ImportError:
    _jaro_winkler_mod = None

import phonenumbers

from bridge.avatars import (
    copy_contact_avatar,
    get_contact_avatar_metrics,
    read_contact_original_avatar,
)
from bridge.models import BackupEntry, CanonicalContact, EmailEntry, PhoneEntry, ProviderLink


def _pure_jaro_winkler(s1: str, s2: str, prefix_weight: float = 0.1) -> float:
    if s1 == s2:
        return 1.0
    len1, len2 = len(s1), len(s2)
    if len1 == 0 or len2 == 0:
        return 0.0
    match_dist = max(len1, len2) // 2 - 1
    if match_dist < 0:
        match_dist = 0
    s1_matches = [False] * len1
    s2_matches = [False] * len2
    matches = 0
    for i in range(len1):
        start = max(0, i - match_dist)
        end = min(i + match_dist + 1, len2)
        for j in range(start, end):
            if s2_matches[j] or s1[i] != s2[j]:
                continue
            s1_matches[i] = True
            s2_matches[j] = True
            matches += 1
            break
    if matches == 0:
        return 0.0
    t = 0
    k = 0
    for i in range(len1):
        if not s1_matches[i]:
            continue
        while not s2_matches[k]:
            k += 1
        if s1[i] != s2[k]:
            t += 1
        k += 1
    jaro = (matches / len1 + matches / len2 + (matches - t / 2) / matches) / 3.0
    prefix = 0
    for i in range(min(4, len1, len2)):
        if s1[i] == s2[i]:
            prefix += 1
        else:
            break
    return jaro + prefix * prefix_weight * (1.0 - jaro)

IGNORED_STATE_PATH = os.path.join(
    os.environ.get("CONTACTSCRAFT_STATE_DIR")
    or os.path.join(os.path.dirname(os.path.abspath(__file__)), ".state"),
    "ignored_duplicates.json",
)
DEFAULT_BACKUP_DIR = "~/Backups/Contacts"


def _normalize_pair(id_a: str, id_b: str) -> Tuple[str, str]:
    a, b = str(id_a), str(id_b)
    return (a, b) if a <= b else (b, a)


def load_ignored_pairs(state_path: str = IGNORED_STATE_PATH) -> Set[Tuple[str, str]]:
    """Load persisted ignored duplicate contact ID pairs."""
    if not os.path.exists(state_path):
        return set()
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        pairs: Set[Tuple[str, str]] = set()
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, list) and len(item) == 2:
                    pairs.add(_normalize_pair(item[0], item[1]))
        return pairs
    except Exception:
        return set()


def ignore_pair(
    contact_ids_or_a: Union[List[str], Tuple[str, ...], Set[str], str],
    id_b: Optional[str] = None,
    state_path: str = IGNORED_STATE_PATH,
) -> List[List[str]]:
    """Persist one or more ignored duplicate contact pairs to bridge/.state/ignored_duplicates.json."""
    existing = load_ignored_pairs(state_path)
    if isinstance(contact_ids_or_a, str):
        if id_b is None:
            raise ValueError("Second contact ID required when passing string IDs")
        new_pairs = [_normalize_pair(contact_ids_or_a, id_b)]
    else:
        ids = [str(cid) for cid in contact_ids_or_a if cid]
        new_pairs = [_normalize_pair(a, b) for a, b in combinations(ids, 2)]

    existing.update(new_pairs)
    os.makedirs(os.path.dirname(state_path), exist_ok=True)
    serialized = sorted([list(p) for p in existing])
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(serialized, f, indent=2)
    return serialized


def list_backups(backup_dir: str = DEFAULT_BACKUP_DIR) -> List[BackupEntry]:
    """List partitioned .vcf backup snapshots sorted newest first."""
    from bridge.backups import list_provider_backups
    from bridge.models import BackupSettings

    settings = BackupSettings(backup_dir=backup_dir)
    return list_provider_backups(provider=None, settings=settings)


def _parse_vcard_block(block: str) -> Optional[CanonicalContact]:
    first_name = ""
    last_name = ""
    emails: List[EmailEntry] = []
    phones: List[PhoneEntry] = []
    notes: Optional[str] = None

    for raw_line in block.splitlines():
        line = raw_line.strip()
        if not line or ":" not in line:
            continue
        key_part, value = line.split(":", 1)
        upper_key = key_part.upper()
        value = value.strip()

        if upper_key == "FN" and value:
            parts = value.split(None, 1)
            first_name = parts[0]
            last_name = parts[1] if len(parts) > 1 else ""
        elif upper_key.startswith("N") and upper_key.split(";")[0] == "N" and not first_name:
            segs = value.split(";")
            last_name = segs[0].strip() if len(segs) > 0 else ""
            first_name = segs[1].strip() if len(segs) > 1 else ""
        elif upper_key.startswith("TEL") and value:
            label = "Work" if "WORK" in upper_key else "Home" if "HOME" in upper_key else "Mobile"
            phones.append(PhoneEntry(label=label, number=value))
        elif upper_key.startswith("EMAIL") and value:
            label = "Work" if "WORK" in upper_key else "Home" if "HOME" in upper_key else "Other"
            try:
                emails.append(EmailEntry(label=label, email=value))
            except Exception:
                pass
        elif upper_key.startswith("NOTE") and value:
            notes = value

    if not first_name and not last_name and not emails and not phones:
        return None

    return CanonicalContact(
        first_name=first_name or "Unknown",
        last_name=last_name,
        emails=emails,
        phones=phones,
        notes=notes,
        raw_vcard=block.strip(),
        last_modified=datetime.datetime.now(tz=datetime.timezone.utc).timestamp(),
    )


def restore_backup(filename: str, backup_dir: str = DEFAULT_BACKUP_DIR) -> List[CanonicalContact]:
    """Read and parse contacts from a .vcf snapshot in ~/Backups/Contacts."""
    safe_name = os.path.basename(filename)
    if safe_name != filename or not safe_name.lower().endswith(".vcf"):
        raise ValueError("Invalid backup filename; must be a .vcf file name")

    expanded = os.path.expanduser(backup_dir)
    filepath = os.path.join(expanded, safe_name)
    if not os.path.isfile(filepath):
        raise FileNotFoundError(f"Backup not found: {safe_name}")

    with open(filepath, "r", encoding="utf-8") as f:
        content = f.read()

    contacts: List[CanonicalContact] = []
    current_lines: List[str] = []
    in_card = False

    for line in content.splitlines():
        stripped = line.strip().upper()
        if stripped == "BEGIN:VCARD":
            in_card = True
            current_lines = [line]
        elif stripped == "END:VCARD" and in_card:
            current_lines.append(line)
            parsed = _parse_vcard_block("\n".join(current_lines))
            if parsed is not None:
                contacts.append(parsed)
            in_card = False
            current_lines = []
        elif in_card:
            current_lines.append(line)

    return contacts


class ContactDeduplicator:
    def __init__(
        self,
        backup_dir: str = DEFAULT_BACKUP_DIR,
        ignored_state_path: str = IGNORED_STATE_PATH,
    ):
        self.backup_dir = os.path.expanduser(backup_dir)
        self.ignored_state_path = ignored_state_path
        os.makedirs(self.backup_dir, exist_ok=True)

    def load_ignored_pairs(self) -> Set[Tuple[str, str]]:
        return load_ignored_pairs(self.ignored_state_path)

    def ignore_pair(
        self,
        contact_ids_or_a: Union[List[str], Tuple[str, ...], Set[str], str],
        id_b: Optional[str] = None,
    ) -> List[List[str]]:
        return ignore_pair(contact_ids_or_a, id_b=id_b, state_path=self.ignored_state_path)

    def list_backups(self) -> List[BackupEntry]:
        return list_backups(self.backup_dir)

    def restore_backup(self, filename: str) -> List[CanonicalContact]:
        return restore_backup(filename, backup_dir=self.backup_dir)

    def _normalize_phone(self, number: str, country_code: Optional[str] = None) -> str:
        try:
            parsed_number = phonenumbers.parse(number, country_code)
            if phonenumbers.is_valid_number(parsed_number):
                return phonenumbers.format_number(
                    parsed_number, phonenumbers.PhoneNumberFormat.E164
                )
        except Exception:
            pass
        return number

    def _normalize_email(self, email: str) -> str:
        return email.strip().lower()

    def _jaro_winkler_similarity(self, s1: str, s2: str) -> float:
        if _jaro_winkler_mod is not None:
            return _jaro_winkler_mod.jaro_winkler(s1, s2)
        return _pure_jaro_winkler(s1, s2)

    def find_duplicates(self, contacts: List[CanonicalContact]) -> List[Dict[str, Any]]:
        """
        Clusters contacts based on:
        1. Exact E.164 phone match
        2. Exact email match
        3. Fuzzy name match
        Excludes pairs persisted in bridge/.state/ignored_duplicates.json.
        """
        ignored_pairs = self.load_ignored_pairs()
        duplicates: List[Dict[str, Any]] = []
        visited: Set[int] = set()

        for i, c1 in enumerate(contacts):
            if id(c1) in visited:
                continue

            cluster: Dict[str, Any] = {
                "contacts": [c1.id],
                "reason": None,
                "confidence": 0.0,
            }

            emails_c1 = {self._normalize_email(e.email) for e in c1.emails}
            phones_c1 = {self._normalize_phone(p.number) for p in c1.phones}

            for j, c2 in enumerate(contacts):
                if i == j or id(c2) in visited:
                    continue

                if _normalize_pair(str(c1.id), str(c2.id)) in ignored_pairs:
                    continue

                match_found = False

                emails_c2 = {self._normalize_email(e.email) for e in c2.emails}
                if emails_c1.intersection(emails_c2):
                    cluster["reason"] = "Email match"
                    cluster["confidence"] = 1.0
                    match_found = True

                if not match_found and phones_c1.intersection(
                    {self._normalize_phone(p.number) for p in c2.phones}
                ):
                    cluster["reason"] = "Phone match"
                    cluster["confidence"] = 1.0
                    match_found = True

                if not match_found:
                    name1 = f"{c1.first_name} {c1.last_name}".lower()
                    name2 = f"{c2.first_name} {c2.last_name}".lower()
                    if self._jaro_winkler_similarity(name1, name2) > 0.9:
                        cluster["reason"] = "Fuzzy name match"
                        cluster["confidence"] = 0.85
                        match_found = True

                if match_found:
                    cluster["contacts"].append(c2.id)
                    visited.add(id(c2))

            if len(cluster["contacts"]) > 1:
                duplicates.append(cluster)
                visited.add(id(c1))

        return duplicates

    def export_vcf_snapshot(self, contacts: List[CanonicalContact]) -> str:
        """Saves current state to a .vcf file in the backup directory."""
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"contacts_backup_{timestamp}.vcf"
        filepath = os.path.join(self.backup_dir, filename)

        with open(filepath, "w", encoding="utf-8") as f:
            for contact in contacts:
                f.write("BEGIN:VCARD\n")
                f.write("VERSION:3.0\n")
                f.write(f"FN:{contact.first_name} {contact.last_name}\n")
                for p in contact.phones:
                    f.write(f"TEL;TYPE=CELL:{p.number}\n")
                for e in contact.emails:
                    f.write(f"EMAIL;TYPE=INTERNET:{e.email}\n")
                if contact.notes:
                    f.write(f"NOTE:{contact.notes}\n")
                f.write("END:VCARD\n")

        return filepath

    def merge_contacts(
        self,
        contacts: List[CanonicalContact],
        primary_id: Optional[Union[str, uuid.UUID]] = None,
    ) -> CanonicalContact:
        """Union-merge duplicate contacts while selecting the highest-resolution photo."""
        return merge_contacts(contacts, primary_id=primary_id)


def rank_contact_avatar(contact: CanonicalContact) -> Tuple[int, int, int, int]:
    """Rank a contact's photo by (has_photo, pixel_area, file_byte_size, is_manual)."""
    disk_w, disk_h, disk_size = get_contact_avatar_metrics(contact.id)
    w = disk_w or int(contact.avatar_width or 0)
    h = disk_h or int(contact.avatar_height or 0)
    pixel_area = w * h
    has_photo = 1 if (
        pixel_area > 0
        or disk_size > 0
        or bool(contact.avatar_hash)
        or bool(contact.avatar_url)
    ) else 0
    is_manual = 1 if (has_photo and contact.avatar_source == "manual") else 0
    return (has_photo, pixel_area, disk_size, is_manual)


def select_best_avatar_candidate(
    contacts: List[CanonicalContact],
) -> Optional[CanonicalContact]:
    """Select the contact carrying the highest-resolution photo (width * height, fallback byte size)."""
    best_contact: Optional[CanonicalContact] = None
    best_rank = (0, 0, 0, 0)
    for c in contacts:
        rank = rank_contact_avatar(c)
        if rank[0] == 1 and rank > best_rank:
            best_rank = rank
            best_contact = c
    return best_contact


def merge_contacts(
    contacts: List[CanonicalContact],
    primary_id: Optional[Union[str, uuid.UUID]] = None,
) -> CanonicalContact:
    """Merge duplicate CanonicalContact records, preserving the highest-resolution avatar."""
    if not contacts:
        raise ValueError("Cannot merge an empty list of contacts")
    if len(contacts) == 1:
        return contacts[0].model_copy(deep=True)

    primary = contacts[0]
    if primary_id is not None:
        pid_str = str(primary_id)
        for c in contacts:
            if str(c.id) == pid_str:
                primary = c
                break
    rest = [c for c in contacts if str(c.id) != str(primary.id)]

    merged = primary.model_copy(deep=True)
    seen_emails = {e.email.strip().lower() for e in merged.emails if e.email}
    seen_phones = {"".join(ch for ch in p.number if ch.isdigit()) for p in merged.phones if p.number}
    seen_addrs = {
        (a.formatted or f"{a.street or ''}|{a.city or ''}").strip().lower()
        for a in merged.addresses
    }
    tags_seen = {str(t).strip().lower(): t for t in (merged.tags or []) if t is not None}
    groups_seen = {str(g).strip().lower(): g for g in (merged.groups or []) if g is not None}
    notes_parts: List[str] = [merged.notes.strip()] if (merged.notes and merged.notes.strip()) else []
    merged_links: Dict[str, ProviderLink] = dict(merged.links)
    merged_sources: Dict[str, str] = dict(merged.source_accounts)

    for other in rest:
        if (not merged.first_name or merged.first_name == "Unknown") and other.first_name:
            merged.first_name = other.first_name
        if not merged.last_name and other.last_name:
            merged.last_name = other.last_name
        if not merged.nick_name and other.nick_name:
            merged.nick_name = other.nick_name
        for e in other.emails:
            key = e.email.strip().lower()
            if key and key not in seen_emails:
                seen_emails.add(key)
                merged.emails.append(e.model_copy(deep=True))
        for p in other.phones:
            digits = "".join(ch for ch in p.number if ch.isdigit())
            if digits and digits not in seen_phones:
                seen_phones.add(digits)
                merged.phones.append(p.model_copy(deep=True))
        for a in other.addresses:
            akey = (a.formatted or f"{a.street or ''}|{a.city or ''}").strip().lower()
            if akey and akey not in seen_addrs:
                seen_addrs.add(akey)
                merged.addresses.append(a.model_copy(deep=True))
        for t in (other.tags or []):
            if t is None:
                continue
            t_key = str(t).strip().lower()
            if t_key and t_key not in tags_seen:
                tags_seen[t_key] = t
        for g in (other.groups or []):
            if g is None:
                continue
            g_key = str(g).strip().lower()
            if g_key and g_key not in groups_seen:
                groups_seen[g_key] = g
        if other.notes and other.notes.strip() and other.notes.strip() not in notes_parts:
            notes_parts.append(other.notes.strip())
        if other.pinned:
            merged.pinned = True
        for prov, rid in other.source_accounts.items():
            merged_sources.setdefault(prov, rid)
        for prov, link in other.links.items():
            if prov not in merged_links:
                merged_links[prov] = link.model_copy(deep=True)

    merged.tags = list(tags_seen.values())
    merged.groups = list(groups_seen.values())
    merged.notes = "\n---\n".join(notes_parts) if notes_parts else None
    merged.source_accounts = merged_sources
    merged.links = merged_links

    # Rank candidate photos by pixel resolution (width * height, fallback file byte size).
    best_owner = select_best_avatar_candidate([primary] + rest)
    if best_owner is not None:
        if read_contact_original_avatar(best_owner.id):
            copied = copy_contact_avatar(best_owner.id, merged.id)
            if copied:
                av_url, av_hash = copied
                w, h, _ = get_contact_avatar_metrics(merged.id)
                merged.avatar_url = av_url
                merged.avatar_hash = av_hash
                merged.avatar_width = w or best_owner.avatar_width
                merged.avatar_height = h or best_owner.avatar_height
                merged.avatar_source = best_owner.avatar_source
        else:
            merged.avatar_url = best_owner.avatar_url
            merged.avatar_hash = best_owner.avatar_hash
            merged.avatar_width = best_owner.avatar_width
            merged.avatar_height = best_owner.avatar_height
            merged.avatar_source = best_owner.avatar_source

        # Mark any provider link without the winning photo dirty so next sync replicates it.
        if merged.avatar_hash:
            for link in merged.links.values():
                if link.last_synced_avatar_hash != merged.avatar_hash:
                    link.last_synced_hash = None

    return merged
