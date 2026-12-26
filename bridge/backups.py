import datetime
import json
import os
import re
import tempfile
from typing import Any, Dict, List, Literal, Optional, Set, Tuple

try:
    import vobject
except ImportError:
    vobject = None

from bridge.avatars import (
    copy_contact_avatar,
    embed_vcard_photo,
    extract_vcard_photo,
    read_contact_avatar,
    save_contact_avatar,
)
from bridge.dedupe import _parse_vcard_block
from bridge.logger import log_event
from bridge.models import (
    AddressEntry,
    BackupEntry,
    BackupProvider,
    BackupReason,
    BackupSettings,
    CanonicalContact,
    EmailEntry,
    PhoneEntry,
    ProviderLink,
)

VALID_BACKUP_PROVIDERS: Tuple[str, ...] = ("macos", "icloud", "google", "m365", "unified")
CLOUD_PROVIDERS: Tuple[str, ...] = ("macos", "icloud", "google", "m365")
VALID_BACKUP_REASONS: Tuple[str, ...] = ("pre_sync", "pre_merge", "pre_import", "manual")

STATE_DIR = os.environ.get("CONTACTSCRAFT_STATE_DIR") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), ".state"
)
BACKUP_SETTINGS_PATH = os.path.join(STATE_DIR, "backup_settings.json")

_SNAPSHOT_FILENAME_RE = re.compile(
    r"^(?P<timestamp>\d{8}_\d{6}(?:_\d+)?)_"
    r"(?P<reason>pre_sync|pre_merge|pre_import|manual)_"
    r"(?P<provider>macos|icloud|google|m365|unified)_"
    r"(?P<count>\d+)\.vcf$",
    re.IGNORECASE,
)


def _validate_provider(provider: str) -> BackupProvider:
    norm = (provider or "").strip().lower()
    if norm not in VALID_BACKUP_PROVIDERS:
        raise ValueError(
            f"Invalid backup provider '{provider}'. Expected one of: {', '.join(VALID_BACKUP_PROVIDERS)}"
        )
    return norm  # type: ignore[return-value]


def _validate_reason(reason: str) -> BackupReason:
    norm = (reason or "").strip().lower()
    if norm not in VALID_BACKUP_REASONS:
        raise ValueError(
            f"Invalid backup reason '{reason}'. Expected one of: {', '.join(VALID_BACKUP_REASONS)}"
        )
    return norm  # type: ignore[return-value]


def load_backup_settings(settings_path: str = BACKUP_SETTINGS_PATH) -> BackupSettings:
    """Load persisted BackupSettings from disk, falling back to defaults."""
    if not os.path.isfile(settings_path):
        return BackupSettings()
    try:
        with open(settings_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            return BackupSettings.model_validate(raw)
    except Exception:
        pass
    return BackupSettings()


def save_backup_settings(
    settings: BackupSettings,
    settings_path: str = BACKUP_SETTINGS_PATH,
) -> BackupSettings:
    """Validate and atomically persist BackupSettings to disk."""
    if settings.retention_count < 1:
        raise ValueError("retention_count must be at least 1")
    if not (settings.backup_dir or "").strip():
        raise ValueError("backup_dir cannot be empty")

    os.makedirs(os.path.dirname(settings_path), exist_ok=True)
    payload = settings.model_dump(mode="json")
    state_dir = os.path.dirname(settings_path)
    fd, tmp_path = tempfile.mkstemp(prefix="backup_settings_", suffix=".tmp", dir=state_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp_path, settings_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return settings


def _provider_dir(provider: str, settings: BackupSettings) -> str:
    base_dir = os.path.expanduser(settings.backup_dir)
    return os.path.join(base_dir, provider)


def _resolve_backup_path(provider: str, filename: str, settings: BackupSettings) -> str:
    provider_key = _validate_provider(provider)
    safe_name = os.path.basename(filename or "")
    if not safe_name or safe_name != filename or not safe_name.lower().endswith(".vcf"):
        raise ValueError("Invalid backup filename; must be a plain .vcf file name")
    target_dir = _provider_dir(provider_key, settings)
    filepath = os.path.abspath(os.path.join(target_dir, safe_name))
    abs_dir = os.path.abspath(target_dir)
    if os.path.dirname(filepath) != abs_dir:
        raise ValueError("Invalid backup path")
    return filepath


def filter_contacts_for_provider(
    contacts: List[CanonicalContact],
    provider: str,
) -> List[CanonicalContact]:
    """Return contacts belonging to a specific provider, or all contacts for 'unified'."""
    provider_key = _validate_provider(provider)
    if provider_key == "unified":
        return list(contacts)
    return [
        c
        for c in contacts
        if provider_key in c.links or provider_key in c.source_accounts
    ]


def _serialize_contact_vcard(contact: CanonicalContact, provider: str) -> str:
    """Serialize a CanonicalContact to UTF-8 vCard 3.0, preserving raw_vcard when available."""
    raw_candidate: Optional[str] = None
    if provider != "unified" and provider in contact.links:
        link_raw = contact.links[provider].raw_vcard
        if link_raw and link_raw.strip():
            raw_candidate = link_raw.strip()
    if not raw_candidate and contact.raw_vcard and contact.raw_vcard.strip():
        raw_candidate = contact.raw_vcard.strip()

    if raw_candidate:
        upper = raw_candidate.upper()
        if "BEGIN:VCARD" in upper and "END:VCARD" in upper:
            normalized = raw_candidate.replace("\r\n", "\n").replace("\r", "\n").strip()
            avatar_bytes = read_contact_avatar(contact.id)
            if avatar_bytes:
                normalized = embed_vcard_photo(normalized, avatar_bytes)
            return normalized + "\n"

    full_name = f"{contact.first_name} {contact.last_name}".strip() or "Unnamed Contact"
    lines: List[str] = [
        "BEGIN:VCARD",
        "VERSION:3.0",
        f"UID:{contact.id}",
        f"N:{contact.last_name};{contact.first_name};;;",
        f"FN:{full_name}",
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
        escaped_notes = contact.notes.replace("\r\n", "\n").replace("\n", "\\n")
        lines.append(f"NOTE:{escaped_notes}")
    lines.append("END:VCARD")
    vcard_str = "\n".join(lines)
    avatar_bytes = read_contact_avatar(contact.id)
    if avatar_bytes:
        vcard_str = embed_vcard_photo(vcard_str, avatar_bytes)
    return vcard_str + "\n"


def _vobject_card_to_contact(card: Any) -> Optional[CanonicalContact]:
    first_name = ""
    last_name = ""
    nick_name: Optional[str] = None
    emails: List[EmailEntry] = []
    phones: List[PhoneEntry] = []
    addresses: List[AddressEntry] = []
    notes: Optional[str] = None

    if hasattr(card, "n") and card.n.value:
        first_name = (getattr(card.n.value, "given", "") or "").strip()
        last_name = (getattr(card.n.value, "family", "") or "").strip()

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
        label = "Work" if "WORK" in params else "Home" if "HOME" in params else "Other"
        street = (getattr(val, "street", "") or "").strip() or None
        city = (getattr(val, "city", "") or "").strip() or None
        state = (getattr(val, "region", "") or "").strip() or None
        zip_code = (getattr(val, "code", "") or "").strip() or None
        country = (getattr(val, "country", "") or "").strip() or None
        if any([street, city, state, zip_code, country]):
            addresses.append(
                AddressEntry(
                    label=label,
                    street=street,
                    city=city,
                    state=state,
                    zip=zip_code,
                    country=country,
                )
            )

    if not first_name and not last_name and not emails and not phones:
        return None

    try:
        raw_vcard = card.serialize().strip()
    except Exception:
        raw_vcard = None

    uid_val: Optional[UUID] = None
    if hasattr(card, "uid") and card.uid.value:
        try:
            uid_val = UUID(str(card.uid.value).strip())
        except Exception:
            uid_val = None

    kwargs: Dict[str, Any] = {
        "first_name": first_name or (str(emails[0].email).split("@")[0] if emails else "Unknown"),
        "last_name": last_name,
        "nick_name": nick_name,
        "emails": emails,
        "phones": phones,
        "addresses": addresses,
        "notes": notes,
        "raw_vcard": raw_vcard,
        "last_modified": datetime.datetime.now(tz=datetime.timezone.utc).timestamp(),
    }
    if uid_val is not None:
        kwargs["id"] = uid_val
    return CanonicalContact(**kwargs)


def parse_vcf_content(content: str, cache_avatars: bool = False) -> List[CanonicalContact]:
    """Parse UTF-8 vCard text into CanonicalContact records, preserving raw_vcard blocks."""
    cleaned = (content or "").lstrip("\ufeff").strip()
    if not cleaned:
        return []

    contacts: List[CanonicalContact] = []
    seen_ids: Set[UUID] = set()
    current_lines: List[str] = []
    in_card = False

    for line in cleaned.splitlines():
        stripped = line.strip().upper()
        if stripped == "BEGIN:VCARD":
            in_card = True
            current_lines = [line]
        elif stripped == "END:VCARD" and in_card:
            current_lines.append(line)
            block = "\n".join(current_lines).strip()
            parsed: Optional[CanonicalContact] = None
            if vobject is not None:
                try:
                    parsed = _vobject_card_to_contact(vobject.readOne(block))
                except Exception:
                    parsed = None
            if parsed is None:
                parsed = _parse_vcard_block(block)
            if parsed is not None:
                if parsed.id in seen_ids:
                    from uuid import uuid4
                    parsed.id = uuid4()
                seen_ids.add(parsed.id)
                parsed.raw_vcard = block
                if cache_avatars:
                    photo_bytes, _ = extract_vcard_photo(block)
                    if photo_bytes:
                        try:
                            avatar_url, avatar_hash, _ = save_contact_avatar(
                                parsed.id, photo_bytes
                            )
                            parsed.avatar_url = avatar_url
                            parsed.avatar_hash = avatar_hash
                        except Exception:
                            pass
                contacts.append(parsed)
            in_card = False
            current_lines = []
        elif in_card:
            current_lines.append(line)

    return contacts


def _count_vcards_in_file(filepath: str) -> int:
    count = 0
    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.strip().upper() == "BEGIN:VCARD":
                    count += 1
    except OSError:
        return 0
    return count


def _parse_entry_from_file(provider: BackupProvider, filepath: str) -> BackupEntry:
    filename = os.path.basename(filepath)
    stat = os.stat(filepath)
    created_iso = datetime.datetime.fromtimestamp(
        stat.st_mtime, tz=datetime.timezone.utc
    ).isoformat()

    reason: BackupReason = "manual"
    contact_count: Optional[int] = None

    match = _SNAPSHOT_FILENAME_RE.match(filename)
    if match:
        matched_reason = match.group("reason").lower()
        if matched_reason in VALID_BACKUP_REASONS:
            reason = matched_reason  # type: ignore[assignment]
        try:
            contact_count = int(match.group("count"))
        except ValueError:
            contact_count = None

    if contact_count is None:
        contact_count = _count_vcards_in_file(filepath)

    return BackupEntry(
        id=f"{provider}/{filename}",
        provider=provider,
        reason=reason,
        filename=filename,
        path=os.path.abspath(filepath),
        created_at=created_iso,
        contact_count=contact_count,
        size_bytes=stat.st_size,
    )


def _prune_provider_backups(provider_dir: str, retention_count: int) -> List[str]:
    """Delete oldest .vcf snapshots in provider_dir beyond retention_count."""
    if retention_count < 1 or not os.path.isdir(provider_dir):
        return []

    candidates: List[Tuple[float, str, str]] = []
    for name in os.listdir(provider_dir):
        if not name.lower().endswith(".vcf"):
            continue
        full_path = os.path.join(provider_dir, name)
        if not os.path.isfile(full_path):
            continue
        try:
            mtime = os.stat(full_path).st_mtime
        except OSError:
            continue
        candidates.append((mtime, name, full_path))

    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    removed: List[str] = []
    for _, name, full_path in candidates[retention_count:]:
        try:
            os.unlink(full_path)
            removed.append(name)
        except OSError:
            pass
    return removed


def create_provider_snapshot(
    provider: str,
    contacts: List[CanonicalContact],
    reason: str = "manual",
    settings: Optional[BackupSettings] = None,
) -> BackupEntry:
    """Write a UTF-8 vCard 3.0 snapshot under <backup_dir>/<provider>/ and enforce retention."""
    provider_key = _validate_provider(provider)
    reason_key = _validate_reason(reason)
    active_settings = settings or load_backup_settings()

    target_dir = _provider_dir(provider_key, active_settings)
    os.makedirs(target_dir, exist_ok=True)

    now = datetime.datetime.now(tz=datetime.timezone.utc)
    timestamp = now.strftime("%Y%m%d_%H%M%S")
    count = len(contacts)
    filename = f"{timestamp}_{reason_key}_{provider_key}_{count}.vcf"
    filepath = os.path.join(target_dir, filename)

    if os.path.exists(filepath):
        timestamp_us = now.strftime("%Y%m%d_%H%M%S_%f")
        filename = f"{timestamp_us}_{reason_key}_{provider_key}_{count}.vcf"
        filepath = os.path.join(target_dir, filename)

    blocks = [_serialize_contact_vcard(contact, provider_key) for contact in contacts]
    content = "".join(blocks)

    fd, tmp_path = tempfile.mkstemp(prefix="backup_", suffix=".tmp", dir=target_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp_path, filepath)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    _prune_provider_backups(target_dir, active_settings.retention_count)

    entry = _parse_entry_from_file(provider_key, filepath)
    log_event(
        "INFO",
        provider_key,
        "backup",
        f"Created {reason_key} snapshot {entry.filename} ({entry.contact_count} contact(s))",
        details={"filename": entry.filename, "reason": reason_key, "contact_count": entry.contact_count},
    )
    return entry


def list_provider_backups(
    provider: Optional[str] = None,
    settings: Optional[BackupSettings] = None,
) -> List[BackupEntry]:
    """Scan ~/Backups/Contacts/{icloud,google,m365,unified}/*.vcf and return sorted BackupEntry items."""
    active_settings = settings or load_backup_settings()
    providers_to_scan: Tuple[str, ...]
    if provider is not None:
        providers_to_scan = (_validate_provider(provider),)
    else:
        providers_to_scan = VALID_BACKUP_PROVIDERS

    collected: List[Tuple[float, str, BackupEntry]] = []
    for prov in providers_to_scan:
        prov_dir = _provider_dir(prov, active_settings)
        if not os.path.isdir(prov_dir):
            continue
        for name in os.listdir(prov_dir):
            if not name.lower().endswith(".vcf"):
                continue
            full_path = os.path.join(prov_dir, name)
            if not os.path.isfile(full_path):
                continue
            try:
                mtime = os.stat(full_path).st_mtime
                entry = _parse_entry_from_file(prov, full_path)  # type: ignore[arg-type]
                collected.append((mtime, name, entry))
            except OSError:
                continue

    collected.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [entry for _, _, entry in collected]


def delete_provider_backup(
    provider: str,
    filename: str,
    settings: Optional[BackupSettings] = None,
) -> Dict[str, Any]:
    """Delete a specific provider backup snapshot."""
    active_settings = settings or load_backup_settings()
    provider_key = _validate_provider(provider)
    filepath = _resolve_backup_path(provider_key, filename, active_settings)
    if not os.path.isfile(filepath):
        raise FileNotFoundError(f"Backup not found: {provider_key}/{filename}")
    os.unlink(filepath)
    log_event(
        "INFO",
        provider_key,
        "backup",
        f"Deleted backup snapshot {filename}",
        details={"filename": filename},
    )
    return {
        "status": "deleted",
        "provider": provider_key,
        "filename": filename,
    }


def preview_backup(
    provider: str,
    filename: str,
    sample_limit: int = 10,
    settings: Optional[BackupSettings] = None,
) -> Dict[str, Any]:
    """Parse a .vcf snapshot and return its contact count and sample display names."""
    active_settings = settings or load_backup_settings()
    provider_key = _validate_provider(provider)
    filepath = _resolve_backup_path(provider_key, filename, active_settings)
    if not os.path.isfile(filepath):
        raise FileNotFoundError(f"Backup not found: {provider_key}/{filename}")

    with open(filepath, "r", encoding="utf-8", errors="replace") as f:
        content = f.read()

    contacts = parse_vcf_content(content)
    entry = _parse_entry_from_file(provider_key, filepath)

    sample_names: List[str] = []
    for contact in contacts[: max(1, sample_limit)]:
        name = f"{contact.first_name} {contact.last_name}".strip()
        if not name and contact.emails:
            name = str(contact.emails[0].email)
        sample_names.append(name or "Unknown")

    return {
        "id": entry.id,
        "provider": provider_key,
        "reason": entry.reason,
        "filename": entry.filename,
        "path": entry.path,
        "created_at": entry.created_at,
        "size_bytes": entry.size_bytes,
        "contact_count": len(contacts),
        "sample_names": sample_names,
    }


def _merge_restored_into_existing(
    existing: CanonicalContact,
    restored: CanonicalContact,
    provider_key: str,
) -> None:
    if restored.first_name and restored.first_name != "Unknown":
        existing.first_name = restored.first_name
    if restored.last_name:
        existing.last_name = restored.last_name
    if restored.nick_name:
        existing.nick_name = restored.nick_name
    if restored.notes:
        existing.notes = restored.notes
    if restored.raw_vcard:
        existing.raw_vcard = restored.raw_vcard
    if restored.avatar_hash:
        copied = copy_contact_avatar(restored.id, existing.id)
        if copied is not None:
            existing.avatar_url, existing.avatar_hash = copied

    existing_emails = {str(e.email).strip().lower() for e in existing.emails}
    for email in restored.emails:
        norm = str(email.email).strip().lower()
        if norm and norm not in existing_emails:
            existing.emails.append(email)
            existing_emails.add(norm)

    existing_phones = {re.sub(r"[^0-9+]", "", p.number) for p in existing.phones}
    for phone in restored.phones:
        norm = re.sub(r"[^0-9+]", "", phone.number)
        if norm and norm not in existing_phones:
            existing.phones.append(phone)
            existing_phones.add(norm)

    existing.source_accounts[provider_key] = (
        existing.source_accounts.get(provider_key) or str(existing.id)
    )
    existing.last_modified = datetime.datetime.now(tz=datetime.timezone.utc).timestamp()


async def restore_provider_backup(
    provider: str,
    filename: str,
    mode: Literal["local_only", "push_to_cloud"] = "local_only",
    sync_engine: Any = None,
    settings: Optional[BackupSettings] = None,
) -> Dict[str, Any]:
    """
    Restore a .vcf snapshot into the local hub (switching sync_direction to pull_only when
    mode == 'local_only') or push the restored contacts upstream when mode == 'push_to_cloud'.
    Always captures a fresh safety snapshot before modifying state.
    """
    if mode not in ("local_only", "push_to_cloud"):
        raise ValueError(f"Invalid restore mode '{mode}'. Expected 'local_only' or 'push_to_cloud'.")

    active_settings = settings or load_backup_settings()
    provider_key = _validate_provider(provider)
    filepath = _resolve_backup_path(provider_key, filename, active_settings)
    if not os.path.isfile(filepath):
        raise FileNotFoundError(f"Backup not found: {provider_key}/{filename}")

    with open(filepath, "r", encoding="utf-8", errors="replace") as f:
        content = f.read()

    restored_contacts = parse_vcf_content(content, cache_avatars=True)

    if sync_engine is None:
        return {
            "status": "restored",
            "provider": provider_key,
            "filename": filename,
            "mode": mode,
            "restored_count": len(restored_contacts),
            "contacts": restored_contacts,
            "safety_backup": None,
            "sync_directions_updated": [],
            "push_summary": None,
        }

    # Pre-validate cloud targets before mutating state if push_to_cloud was requested
    push_targets: List[str] = []
    if mode == "push_to_cloud":
        if provider_key == "unified":
            for acc in sync_engine.accounts.values():
                if acc.enabled and acc.id in CLOUD_PROVIDERS and sync_engine.get_credentials(acc.id):
                    if sync_engine.adapters.get(acc.id):
                        push_targets.append(acc.id)
            if not push_targets:
                raise ValueError(
                    "No enabled cloud providers have loaded credentials in memory for push_to_cloud restore"
                )
        else:
            if not sync_engine.adapters.get(provider_key):
                raise ValueError(f"No sync adapter registered for provider '{provider_key}'")
            if not sync_engine.get_credentials(provider_key):
                raise ValueError(
                    f"Credentials not loaded in memory for '{provider_key}'; reconnect account before pushing to cloud"
                )
            push_targets = [provider_key]

    # 1. Take a fresh safety snapshot before mutating hub state
    current_scope = filter_contacts_for_provider(sync_engine.contacts, provider_key)
    safety_entry = create_provider_snapshot(
        provider_key,
        current_scope,
        reason="manual",
        settings=active_settings,
    )

    # 2. Restore contacts into the local hub
    restored_hub_contacts: List[CanonicalContact] = []
    if provider_key == "unified":
        sync_engine.contacts = list(restored_contacts)
        restored_hub_contacts = list(sync_engine.contacts)
    else:
        preserved: List[CanonicalContact] = []
        for existing in sync_engine.contacts:
            has_this = provider_key in existing.links or provider_key in existing.source_accounts
            has_other = any(k != provider_key for k in existing.links.keys()) or any(
                k != provider_key for k in existing.source_accounts.keys()
            )
            if not has_this:
                preserved.append(existing)
            elif has_other:
                existing.links.pop(provider_key, None)
                existing.source_accounts.pop(provider_key, None)
                preserved.append(existing)

        preserved_by_email: Dict[str, CanonicalContact] = {}
        preserved_by_phone: Dict[str, CanonicalContact] = {}
        for existing in preserved:
            for e in existing.emails:
                em = str(e.email).strip().lower()
                if em and em not in preserved_by_email:
                    preserved_by_email[em] = existing
            for p in existing.phones:
                ph = re.sub(r"[^0-9+]", "", p.number or "")
                if ph and ph not in preserved_by_phone:
                    preserved_by_phone[ph] = existing

        for candidate in restored_contacts:
            matched: Optional[CanonicalContact] = None
            for e in candidate.emails:
                em = str(e.email).strip().lower()
                if em and em in preserved_by_email:
                    matched = preserved_by_email[em]
                    break
            if matched is None:
                for p in candidate.phones:
                    ph = re.sub(r"[^0-9+]", "", p.number or "")
                    if ph and ph in preserved_by_phone:
                        matched = preserved_by_phone[ph]
                        break

            if matched is not None:
                _merge_restored_into_existing(matched, candidate, provider_key)
                restored_hub_contacts.append(matched)
            else:
                candidate.source_accounts[provider_key] = str(candidate.id)
                preserved.append(candidate)
                for e in candidate.emails:
                    em = str(e.email).strip().lower()
                    if em and em not in preserved_by_email:
                        preserved_by_email[em] = candidate
                for p in candidate.phones:
                    ph = re.sub(r"[^0-9+]", "", p.number or "")
                    if ph and ph not in preserved_by_phone:
                        preserved_by_phone[ph] = candidate
                restored_hub_contacts.append(candidate)

        sync_engine.contacts = preserved

    # Prune any group member UUIDs that are no longer present in the restored hub
    valid_contact_ids = {c.id for c in sync_engine.contacts}
    for grp in sync_engine.groups:
        if grp.members:
            grp.members = [mid for mid in grp.members if mid in valid_contact_ids]

    # 3. Apply safety mode or upstream cloud push
    updated_directions: List[str] = []
    push_summary: Optional[Dict[str, Any]] = None

    if mode == "local_only":
        target_account_ids = (
            list(sync_engine.accounts.keys())
            if provider_key == "unified"
            else ([provider_key] if provider_key in sync_engine.accounts else [])
        )
        for acc_id in target_account_ids:
            account = sync_engine.accounts[acc_id]
            if account.sync_direction != "pull_only":
                account.sync_direction = "pull_only"
            updated_directions.append(acc_id)
    else:
        from bridge.sync_engine import compute_contact_hash

        push_summary = {"providers": {}, "pushed": 0, "conflicts": 0, "errors": 0}
        for target_prov in push_targets:
            adapter = sync_engine.adapters[target_prov]
            creds = sync_engine.get_credentials(target_prov)
            prov_stats: Dict[str, Any] = {"pushed": 0, "conflicts": 0, "errors": []}

            for contact in restored_hub_contacts:
                existing_link = contact.links.get(target_prov)
                try:
                    push_result = await adapter.push(creds, contact, existing_link)
                except Exception as exc:
                    prov_stats["errors"].append(str(exc))
                    push_summary["errors"] += 1
                    log_event("ERROR", target_prov, "restore", f"Restore push failed on {target_prov}: {exc}")
                    continue

                if push_result.conflict:
                    prov_stats["conflicts"] += 1
                    push_summary["conflicts"] += 1
                    log_event(
                        "WARN",
                        target_prov,
                        "conflict",
                        f"ETag conflict restoring contact {str(contact.id)[:8]} to {target_prov}",
                    )
                    continue

                current_hash = compute_contact_hash(contact)
                synced_avatar = getattr(push_result, "synced_avatar_hash", None) or contact.avatar_hash
                contact.links[target_prov] = ProviderLink(
                    provider=target_prov,  # type: ignore[arg-type]
                    remote_id=push_result.remote_id,
                    etag=push_result.etag,
                    last_synced_hash=current_hash,
                    last_synced_avatar_hash=synced_avatar,
                    raw_vcard=push_result.raw_vcard or contact.raw_vcard,
                )
                contact.source_accounts[target_prov] = push_result.remote_id
                prov_stats["pushed"] += 1
                push_summary["pushed"] += 1

            push_summary["providers"][target_prov] = prov_stats

    sync_engine.save_state()

    restore_level = "INFO"
    if push_summary and (push_summary.get("errors", 0) > 0 or push_summary.get("conflicts", 0) > 0):
        restore_level = "WARN"
    log_event(
        restore_level,
        provider_key,
        "restore",
        f"Restored {len(restored_contacts)} contact(s) from {filename} ({mode})",
        details={
            "filename": filename,
            "mode": mode,
            "restored_count": len(restored_contacts),
            "push_summary": push_summary,
        },
    )

    return {
        "status": "restored",
        "provider": provider_key,
        "filename": filename,
        "mode": mode,
        "restored_count": len(restored_contacts),
        "safety_backup": safety_entry.model_dump(mode="json"),
        "sync_directions_updated": updated_directions,
        "push_summary": push_summary,
    }
