import datetime
import json
import os
import re
import tempfile
import threading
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


_IGNORED_PAIRS_LOCK = threading.Lock()


def ignore_pair(
    contact_ids_or_a: Union[List[str], Tuple[str, ...], Set[str], str],
    id_b: Optional[str] = None,
    state_path: str = IGNORED_STATE_PATH,
) -> List[List[str]]:
    """Persist one or more ignored duplicate contact pairs to bridge/.state/ignored_duplicates.json."""
    with _IGNORED_PAIRS_LOCK:
        existing = load_ignored_pairs(state_path)
        if isinstance(contact_ids_or_a, str):
            if id_b is None:
                raise ValueError("Second contact ID required when passing string IDs")
            new_pairs = [_normalize_pair(contact_ids_or_a, id_b)]
        else:
            ids = [str(cid) for cid in contact_ids_or_a if cid]
            new_pairs = [_normalize_pair(a, b) for a, b in combinations(ids, 2)]

        existing.update(new_pairs)
        state_dir = os.path.dirname(state_path)
        os.makedirs(state_dir, exist_ok=True)
        serialized = sorted([list(p) for p in existing])
        fd, tmp_path = tempfile.mkstemp(prefix="ignored_dups_", suffix=".tmp", dir=state_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(serialized, f, indent=2)
            os.replace(tmp_path, state_path)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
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
            parsed_number = phonenumbers.parse(number, country_code or "US")
            if phonenumbers.is_valid_number(parsed_number):
                return phonenumbers.format_number(
                    parsed_number, phonenumbers.PhoneNumberFormat.E164
                )
        except Exception:
            pass
        return number

    def _phone_match_keys(self, number: str, country_code: Optional[str] = None) -> Set[str]:
        """Return normalized E.164 and digit-suffix keys for reliable phone matching."""
        keys: Set[str] = set()
        raw = (number or "").strip()
        if not raw:
            return keys
        e164 = self._normalize_phone(raw, country_code)
        if e164.startswith("+"):
            keys.add(e164)
        digits = re.sub(r"\D", "", e164 if e164.startswith("+") else raw)
        if len(digits) >= 10:
            keys.add(f"d10:{digits[-10:]}")
        elif len(digits) >= 7:
            keys.add(f"d:{digits}")
        return keys

    def _normalize_email(self, email: str) -> str:
        return email.strip().lower()

    def _normalize_name_tokens(self, contact: CanonicalContact) -> List[str]:
        raw = f"{contact.first_name or ''} {contact.last_name or ''}".lower()
        cleaned = re.sub(r"[^a-z0-9\s]", " ", raw)
        tokens = [t for t in cleaned.split() if t]
        if tokens == ["unknown"]:
            return []
        return tokens

    def _match_names(self, c1: CanonicalContact, c2: CanonicalContact) -> Optional[Tuple[str, float]]:
        """Compare two contacts' names using token-set, middle-initial, and Jaro-Winkler."""
        t1 = self._normalize_name_tokens(c1)
        t2 = self._normalize_name_tokens(c2)
        if not t1 or not t2:
            return None
        n1 = " ".join(t1)
        n2 = " ".join(t2)
        if len(n1) < 3 or len(n2) < 3:
            return None
        if len(t1) >= 2 and len(t2) >= 2 and set(t1) == set(t2):
            return ("Exact / swapped name match", 0.92)
        if len(t1) >= 2 and len(t2) >= 2 and t1[0] == t2[0] and t1[-1] == t2[-1]:
            longer, shorter = (t1, t2) if len(t1) >= len(t2) else (t2, t1)
            if len(shorter) == 2 and len(longer) == 3 and len(longer[1]) == 1:
                return ("Name match (middle initial)", 0.90)
        if self._jaro_winkler_similarity(n1, n2) > 0.9:
            return ("Fuzzy name match", 0.85)
        return None

    def _jaro_winkler_similarity(self, s1: str, s2: str) -> float:
        if _jaro_winkler_mod is not None:
            return _jaro_winkler_mod.jaro_winkler(s1, s2)
        return _pure_jaro_winkler(s1, s2)

    def find_duplicates(self, contacts: List[CanonicalContact]) -> List[Dict[str, Any]]:
        """
        Transitively clusters contacts using Union-Find based on:
        1. Exact email match (1.0)
        2. Exact E.164 / last-10-digit phone match (1.0)
        3. Swapped, middle-initial, or fuzzy Jaro-Winkler name match (0.85-0.92)
        Excludes pairs persisted in bridge/.state/ignored_duplicates.json.
        """
        n = len(contacts)
        if n < 2:
            return []

        ignored_pairs = self.load_ignored_pairs()
        email_sets = [{self._normalize_email(e.email) for e in c.emails if e.email} for c in contacts]
        phone_sets = []
        for c in contacts:
            pset: Set[str] = set()
            for p in c.phones:
                pset.update(self._phone_match_keys(p.number, p.country_code))
            phone_sets.append(pset)

        parent = list(range(n))

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: int, b: int) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                if ra < rb:
                    parent[rb] = ra
                else:
                    parent[ra] = rb

        best_edge_by_root: Dict[int, Tuple[float, str]] = {}
        id_strs = [str(c.id) for c in contacts]

        def _link_pair(a: int, b: int, confidence: float, reason: str) -> None:
            if _normalize_pair(id_strs[a], id_strs[b]) in ignored_pairs:
                return
            ri, rj = find(a), find(b)
            existing_i = best_edge_by_root.get(ri, (0.0, ""))
            existing_j = best_edge_by_root.get(rj, (0.0, ""))
            union(a, b)
            new_root = find(a)
            best_edge_by_root[new_root] = max(
                existing_i, existing_j, (confidence, reason), key=lambda x: x[0]
            )

        # Tier 1: Inverted indexes for exact email & phone matches (O(N))
        email_buckets: Dict[str, List[int]] = {}
        for idx, emails in enumerate(email_sets):
            for em in emails:
                email_buckets.setdefault(em, []).append(idx)
        for bucket in email_buckets.values():
            if len(bucket) < 2:
                continue
            anchor = bucket[0]
            for other in bucket[1:]:
                if find(anchor) != find(other) or best_edge_by_root.get(find(anchor), (0.0, ""))[0] < 1.0:
                    _link_pair(anchor, other, 1.0, "Email match")

        phone_buckets: Dict[str, List[int]] = {}
        for idx, phones in enumerate(phone_sets):
            for ph in phones:
                phone_buckets.setdefault(ph, []).append(idx)
        for bucket in phone_buckets.values():
            if len(bucket) < 2:
                continue
            anchor = bucket[0]
            for other in bucket[1:]:
                if find(anchor) != find(other) or best_edge_by_root.get(find(anchor), (0.0, ""))[0] < 1.0:
                    _link_pair(anchor, other, 1.0, "Phone match")

        # Tier 2: Precompute name tokens + inverted blocking keys for name matches
        tokens_list: List[List[str]] = []
        token_sets: List[frozenset] = []
        joined_names: List[str] = []
        prefix_buckets: Dict[str, List[int]] = {}
        for idx, c in enumerate(contacts):
            toks = self._normalize_name_tokens(c)
            joined = " ".join(toks)
            if not toks or len(joined) < 3:
                tokens_list.append([])
                token_sets.append(frozenset())
                joined_names.append("")
                continue
            tokens_list.append(toks)
            token_sets.append(frozenset(toks))
            joined_names.append(joined)
            seen_keys: Set[str] = set()
            for tok in toks:
                if len(tok) >= 2:
                    seen_keys.add(f"p:{tok[:2]}")
                elif tok:
                    seen_keys.add(f"t:{tok}")
            for key in seen_keys:
                prefix_buckets.setdefault(key, []).append(idx)

        seen_name_pairs: Set[Tuple[int, int]] = set()
        for bucket in prefix_buckets.values():
            m = len(bucket)
            if m < 2 or m > 1000:
                continue
            for bi in range(m):
                i = bucket[bi]
                t1 = tokens_list[i]
                n1 = joined_names[i]
                ts1 = token_sets[i]
                for bj in range(bi + 1, m):
                    j = bucket[bj]
                    pair_key = (i, j) if i < j else (j, i)
                    if pair_key in seen_name_pairs:
                        continue
                    seen_name_pairs.add(pair_key)
                    ri, rj = find(i), find(j)
                    if ri == rj and best_edge_by_root.get(ri, (0.0, ""))[0] >= 0.92:
                        continue
                    t2 = tokens_list[j]
                    n2 = joined_names[j]
                    reason_name: Optional[str] = None
                    conf_name = 0.0
                    if len(t1) >= 2 and len(t2) >= 2 and ts1 == token_sets[j]:
                        reason_name, conf_name = ("Exact / swapped name match", 0.92)
                    elif len(t1) >= 2 and len(t2) >= 2 and t1[0] == t2[0] and t1[-1] == t2[-1]:
                        longer, shorter = (t1, t2) if len(t1) >= len(t2) else (t2, t1)
                        if len(shorter) == 2 and len(longer) == 3 and len(longer[1]) == 1:
                            reason_name, conf_name = ("Name match (middle initial)", 0.90)
                    if reason_name is None:
                        if ri == rj and best_edge_by_root.get(ri, (0.0, ""))[0] >= 0.85:
                            continue
                        if self._jaro_winkler_similarity(n1, n2) > 0.9:
                            reason_name, conf_name = ("Fuzzy name match", 0.85)
                    if reason_name is not None:
                        _link_pair(i, j, conf_name, reason_name)

        groups: Dict[int, List[int]] = {}
        for idx in range(n):
            root = find(idx)
            groups.setdefault(root, []).append(idx)

        duplicates: List[Dict[str, Any]] = []
        for root, indices in groups.items():
            if len(indices) > 1:
                conf, rsn = best_edge_by_root.get(root, (0.85, "Match detected"))
                duplicates.append({
                    "contacts": [contacts[idx].id for idx in indices],
                    "reason": rsn,
                    "confidence": conf,
                })

        duplicates.sort(key=lambda d: (-d["confidence"], len(d["contacts"])))
        return duplicates

    def find_hygiene_issues(self, contacts: List[CanonicalContact]) -> List[Dict[str, Any]]:
        """Detect single-contact hygiene issues: duplicate fields, unformatted phones, and empty stubs."""
        issues: List[Dict[str, Any]] = []
        for c in contacts:
            name = f"{c.first_name or ''} {c.last_name or ''}".strip()
            display_name = name if name and name.lower() != "unknown" else (c.company or "Unnamed Contact")

            # 1. Duplicate emails or phones within the same contact
            seen_emails: Set[str] = set()
            dup_email_count = 0
            for e in c.emails:
                ek = self._normalize_email(e.email)
                if ek in seen_emails:
                    dup_email_count += 1
                else:
                    seen_emails.add(ek)

            seen_phones: Set[str] = set()
            dup_phone_count = 0
            for p in c.phones:
                pkeys = self._phone_match_keys(p.number, p.country_code)
                if pkeys and pkeys.intersection(seen_phones):
                    dup_phone_count += 1
                else:
                    seen_phones.update(pkeys)

            if dup_email_count or dup_phone_count:
                parts = []
                if dup_email_count:
                    parts.append(f"{dup_email_count} duplicate email(s)")
                if dup_phone_count:
                    parts.append(f"{dup_phone_count} duplicate phone(s)")
                issues.append({
                    "contact_id": str(c.id),
                    "contact_name": display_name,
                    "issue_type": "duplicate_fields",
                    "summary": f"Repeated {' and '.join(parts)} on this contact",
                    "details": "Remove redundant entries while keeping unique values.",
                })

            # 2. Unformatted phone numbers that can be cleanly formatted to E.164
            unformatted: List[str] = []
            for p in c.phones:
                e164 = self._normalize_phone(p.number, p.country_code)
                if e164.startswith("+") and e164 != p.number.strip():
                    unformatted.append(f"{p.number.strip()} -> {e164}")
            if unformatted:
                issues.append({
                    "contact_id": str(c.id),
                    "contact_name": display_name,
                    "issue_type": "unformatted_phones",
                    "summary": f"Format {len(unformatted)} phone number(s) to standard E.164",
                    "details": ", ".join(unformatted[:3]),
                })

            # 3. Empty / stub contacts (no real name, no email, no phone)
            has_real_name = bool(name and name.lower() != "unknown")
            if not has_real_name and not c.emails and not c.phones:
                issues.append({
                    "contact_id": str(c.id),
                    "contact_name": display_name,
                    "issue_type": "empty_stub",
                    "summary": "Empty contact card with no name, email, or phone",
                    "details": "Safe to remove if no longer needed.",
                })

        return issues

    def apply_hygiene_fix(self, contact: CanonicalContact, issue_type: str) -> Tuple[CanonicalContact, bool]:
        """
        Apply a hygiene fix to a single contact.
        Returns (updated_contact, changed). Note: 'empty_stub' is handled by caller deletion.
        """
        updated = contact.model_copy(deep=True)
        changed = False

        if issue_type == "duplicate_fields":
            new_emails: List[EmailEntry] = []
            seen_e: Set[str] = set()
            for e in updated.emails:
                ek = self._normalize_email(e.email)
                if ek and ek not in seen_e:
                    seen_e.add(ek)
                    new_emails.append(e)
                else:
                    changed = True

            new_phones: List[PhoneEntry] = []
            seen_p: Set[str] = set()
            for p in updated.phones:
                pkeys = self._phone_match_keys(p.number, p.country_code)
                if pkeys and pkeys.intersection(seen_p):
                    changed = True
                else:
                    seen_p.update(pkeys)
                    new_phones.append(p)

            if changed:
                updated.emails = new_emails
                updated.phones = new_phones

        elif issue_type == "unformatted_phones":
            for p in updated.phones:
                e164 = self._normalize_phone(p.number, p.country_code)
                if e164.startswith("+") and e164 != p.number.strip():
                    p.number = e164
                    changed = True

        return updated, changed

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
