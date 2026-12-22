import csv
import datetime
import io
import json
import os
import re
import tempfile
from typing import Any, Dict, List, Optional, Set, Tuple
from uuid import UUID, uuid4

import httpx
import msal
import vobject
from fastapi import Body, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from pydantic import BaseModel, Field

from bridge.avatars import (
    extract_vcard_photo,
    read_contact_avatar,
    save_contact_avatar,
)
from bridge.dedupe import ContactDeduplicator, _parse_vcard_block
from bridge.backups import (
    CLOUD_PROVIDERS,
    create_provider_snapshot,
    delete_provider_backup,
    filter_contacts_for_provider,
    list_provider_backups,
    load_backup_settings,
    preview_backup,
    restore_provider_backup,
    save_backup_settings,
)
from bridge.logger import get_logs, log_event
from bridge.models import (
    AccountConfig,
    AddressEntry,
    BackupEntry,
    BackupProvider,
    BackupReason,
    BackupSettings,
    CanonicalContact,
    ContactGroup,
    CreateGroupRequest,
    DuplicateCluster,
    EmailEntry,
    IgnoreDuplicateRequest,
    PhoneEntry,
    RestoreBackupRequest,
    SmartFilter,
    UpdateGroupRequest,
)
from bridge.oauth_flow import get_oauth_status, start_loopback_oauth
from bridge.providers.google import start_browser_oauth as start_google_browser_oauth
from bridge.providers.m365 import start_browser_oauth as start_m365_browser_oauth
from bridge.providers.macos_contacts import MacOSContactsProvider
from bridge.sync_engine import (
    HubSyncEngine,
    MASS_DELETE_THRESHOLD,
    MassDeletionBlockedError,
    STATE_DIR,
    normalize_email,
    normalize_phone_e164,
)

app = FastAPI(title="ContactsCraft Bridge")
deduplicator = ContactDeduplicator()

# CORS for frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_SEED_CONTACTS: List[CanonicalContact] = [
    CanonicalContact(
        first_name="John",
        last_name="Doe",
        emails=[EmailEntry(label="Work", email="john.doe@example.com")],
        phones=[PhoneEntry(label="Mobile", number="+15550101234")],
    ),
    CanonicalContact(
        first_name="Jane",
        last_name="Smith",
        emails=[EmailEntry(label="Home", email="jane.smith@example.com")],
        phones=[PhoneEntry(label="Work", number="+15550105678")],
    ),
    CanonicalContact(
        first_name="Alice",
        last_name="Johnson",
        emails=[EmailEntry(label="Personal", email="alice.j@example.com")],
        phones=[PhoneEntry(label="Mobile", number="+442079460958")],
    ),
]

sync_engine = HubSyncEngine(deduplicator=deduplicator, seed_contacts=_SEED_CONTACTS)
groups_db: List[ContactGroup] = []
smart_filters_db: List[SmartFilter] = []


def _load_hub_collections(state_path: str) -> Tuple[List[ContactGroup], List[SmartFilter]]:
    loaded_groups: List[ContactGroup] = []
    loaded_filters: List[SmartFilter] = []
    if not os.path.isfile(state_path):
        return loaded_groups, loaded_filters
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return loaded_groups, loaded_filters
        for item in raw.get("groups") or []:
            try:
                loaded_groups.append(ContactGroup.model_validate(item))
            except Exception:
                continue
        for item in raw.get("smart_filters") or []:
            try:
                loaded_filters.append(SmartFilter.model_validate(item))
            except Exception:
                continue
    except Exception:
        pass
    return loaded_groups, loaded_filters


def _write_hub_collections(state_path: str) -> None:
    os.makedirs(os.path.dirname(state_path), exist_ok=True)
    payload: Dict[str, Any] = {}
    if os.path.isfile(state_path):
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                existing = json.load(f)
            if isinstance(existing, dict):
                payload = existing
        except Exception:
            payload = {}

    payload["groups"] = [g.model_dump(mode="json") for g in groups_db]
    payload["smart_filters"] = [sf.model_dump(mode="json") for sf in smart_filters_db]

    state_dir = os.path.dirname(state_path)
    fd, tmp_path = tempfile.mkstemp(prefix="hub_state_", suffix=".tmp", dir=state_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp_path, state_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


groups_db, smart_filters_db = _load_hub_collections(sync_engine.state_path)

_orig_sync_engine_save_state = sync_engine.save_state


def _save_hub_state_with_collections() -> str:
    state_path = _orig_sync_engine_save_state()
    _write_hub_collections(state_path)
    return state_path


sync_engine.save_state = _save_hub_state_with_collections  # type: ignore[method-assign]

_ACCOUNT_META_KEYS = {
    "id",
    "name",
    "type",
    "enabled",
    "sync_direction",
    "auto_sync_minutes",
    "last_error",
    "stats",
    "credentials",
}


class BulkDeleteRequest(BaseModel):
    contact_ids: List[UUID]


class CreateBackupRequest(BaseModel):
    provider: BackupProvider = "unified"
    reason: BackupReason = "manual"


class SyncRequest(BaseModel):
    planned_deletions: int = 0
    force: bool = False
    provider: Optional[str] = None


class ImportContactsRequest(BaseModel):
    filename: str
    content: str


class ActivityEvent(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    type: str  # "sync", "merge", "import", "backup"
    timestamp: str
    summary: str
    counts: Dict[str, int] = Field(default_factory=dict)
    details: Optional[Dict[str, Any]] = None


ACTIVITY_LOG_PATH = os.path.join(STATE_DIR, "activity_log.json")
MAX_ACTIVITY_EVENTS = 25


def _load_activity_log() -> List[ActivityEvent]:
    if not os.path.exists(ACTIVITY_LOG_PATH):
        return []
    try:
        with open(ACTIVITY_LOG_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, list):
            return []
        events: List[ActivityEvent] = []
        for item in raw[:MAX_ACTIVITY_EVENTS]:
            if isinstance(item, dict):
                events.append(ActivityEvent(**item))
        return events
    except Exception:
        return []


def _save_activity_log(events: List[ActivityEvent]) -> None:
    try:
        os.makedirs(os.path.dirname(ACTIVITY_LOG_PATH), exist_ok=True)
        serialized = [
            e.model_dump() if hasattr(e, "model_dump") else e.dict()
            for e in events[:MAX_ACTIVITY_EVENTS]
        ]
        with open(ACTIVITY_LOG_PATH, "w", encoding="utf-8") as f:
            json.dump(serialized, f, indent=2)
    except Exception:
        pass


activity_log: List[ActivityEvent] = _load_activity_log()


def _record_activity(
    event_type: str,
    summary: str,
    counts: Optional[Dict[str, int]] = None,
    details: Optional[Dict[str, Any]] = None,
) -> ActivityEvent:
    event = ActivityEvent(
        id=str(uuid4()),
        type=event_type,
        timestamp=datetime.datetime.now(tz=datetime.timezone.utc).isoformat(),
        summary=summary,
        counts=counts or {},
        details=details,
    )
    activity_log.insert(0, event)
    del activity_log[MAX_ACTIVITY_EVENTS:]
    _save_activity_log(activity_log)
    return event


def _compose_notes(
    company: Optional[str] = None,
    title: Optional[str] = None,
    notes: Optional[str] = None,
) -> Optional[str]:
    parts: List[str] = []
    if company and company.strip():
        parts.append(f"Company: {company.strip()}")
    if title and title.strip():
        parts.append(f"Title: {title.strip()}")
    if notes and notes.strip():
        parts.append(notes.strip())
    return "\n".join(parts) if parts else None


def _vcard_to_contact(card: Any) -> Optional[CanonicalContact]:
    first_name = ""
    last_name = ""
    nick_name: Optional[str] = None
    emails: List[EmailEntry] = []
    phones: List[PhoneEntry] = []
    addresses: List[AddressEntry] = []
    company: Optional[str] = None
    title: Optional[str] = None
    notes_raw: Optional[str] = None

    if hasattr(card, "n") and card.n.value:
        first_name = (getattr(card.n.value, "given", "") or "").strip()
        last_name = (getattr(card.n.value, "family", "") or "").strip()

    if (not first_name and not last_name) and hasattr(card, "fn") and card.fn.value:
        parts = str(card.fn.value).strip().split(None, 1)
        first_name = parts[0] if parts else ""
        last_name = parts[1] if len(parts) > 1 else ""

    if hasattr(card, "nickname") and card.nickname.value:
        nick_name = str(card.nickname.value).strip() or None

    if hasattr(card, "org") and card.org.value:
        org_val = card.org.value
        if isinstance(org_val, (list, tuple)):
            company = " ".join(str(x).strip() for x in org_val if str(x).strip()) or None
        else:
            company = str(org_val).strip() or None

    if hasattr(card, "title") and card.title.value:
        title = str(card.title.value).strip() or None

    if hasattr(card, "note") and card.note.value:
        notes_raw = str(card.note.value).strip() or None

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
        raw_vcard = card.serialize()
    except Exception:
        raw_vcard = None

    return CanonicalContact(
        first_name=first_name or (str(emails[0].email).split("@")[0] if emails else "Unknown"),
        last_name=last_name,
        nick_name=nick_name,
        emails=emails,
        phones=phones,
        addresses=addresses,
        notes=_compose_notes(company=company, title=title, notes=notes_raw),
        raw_vcard=raw_vcard,
        last_modified=datetime.datetime.now(tz=datetime.timezone.utc).timestamp(),
    )


def _parse_vcf_contacts(content: str) -> List[CanonicalContact]:
    cleaned = content.lstrip("\ufeff").strip()
    if not cleaned:
        return []

    contacts: List[CanonicalContact] = []
    try:
        for card in vobject.readComponents(cleaned):
            parsed = _vcard_to_contact(card)
            if parsed is not None:
                contacts.append(parsed)
        return contacts
    except Exception:
        pass

    # Fallback: parse individual VCARD blocks via vobject.readOne, then line parser
    contacts = []
    current_lines: List[str] = []
    in_card = False
    for line in cleaned.splitlines():
        stripped = line.strip().upper()
        if stripped == "BEGIN:VCARD":
            in_card = True
            current_lines = [line]
        elif stripped == "END:VCARD" and in_card:
            current_lines.append(line)
            block = "\n".join(current_lines)
            parsed: Optional[CanonicalContact] = None
            try:
                parsed = _vcard_to_contact(vobject.readOne(block))
            except Exception:
                parsed = _parse_vcard_block(block)
            if parsed is not None:
                contacts.append(parsed)
            in_card = False
            current_lines = []
        elif in_card:
            current_lines.append(line)

    return contacts


def _normalize_csv_header(header: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (header or "").strip().lower()).strip()


def _parse_csv_contacts(content: str) -> List[CanonicalContact]:
    cleaned = content.lstrip("\ufeff")
    if not cleaned.strip():
        return []

    reader = csv.DictReader(io.StringIO(cleaned))
    if not reader.fieldnames:
        return []

    contacts: List[CanonicalContact] = []
    now_ts = datetime.datetime.now(tz=datetime.timezone.utc).timestamp()

    for row in reader:
        if not row:
            continue

        norm_row: Dict[str, str] = {}
        email_cols: List[Tuple[str, str]] = []
        phone_cols: List[Tuple[str, str]] = []

        for raw_key, raw_val in row.items():
            if raw_key is None or raw_val is None:
                continue
            val = str(raw_val).strip()
            if not val:
                continue
            norm_key = _normalize_csv_header(raw_key)
            if norm_key not in norm_row:
                norm_row[norm_key] = val

            if "email" in norm_key or "e mail" in norm_key:
                if "type" not in norm_key and "label" not in norm_key:
                    label = "Work" if "work" in norm_key else "Home" if "home" in norm_key else "Other"
                    email_cols.append((label, val))
            elif any(tok in norm_key for tok in ("phone", "mobile", "cell", "tel", "telephone")):
                if "type" not in norm_key and "label" not in norm_key:
                    label = "Work" if "work" in norm_key else "Home" if "home" in norm_key else "Mobile"
                    phone_cols.append((label, val))

        first_name = (
            norm_row.get("first name")
            or norm_row.get("first")
            or norm_row.get("given name")
            or ""
        )
        last_name = (
            norm_row.get("last name")
            or norm_row.get("last")
            or norm_row.get("family name")
            or norm_row.get("surname")
            or ""
        )
        full_name = (
            norm_row.get("name")
            or norm_row.get("full name")
            or norm_row.get("display name")
            or ""
        )

        if not first_name and not last_name and full_name:
            parts = full_name.split(None, 1)
            first_name = parts[0] if parts else ""
            last_name = parts[1] if len(parts) > 1 else ""
        elif not first_name and full_name:
            first_name = full_name

        company = (
            norm_row.get("company")
            or norm_row.get("organization")
            or norm_row.get("organization name")
            or norm_row.get("org")
            or None
        )
        title = (
            norm_row.get("title")
            or norm_row.get("job title")
            or norm_row.get("organization title")
            or norm_row.get("role")
            or None
        )
        notes_raw = norm_row.get("notes") or norm_row.get("note") or None

        emails: List[EmailEntry] = []
        seen_emails: Set[str] = set()
        for label, raw_email_val in email_cols:
            for candidate in re.split(r"[;,]", raw_email_val):
                addr = candidate.strip()
                if not addr:
                    continue
                key = normalize_email(addr)
                if key in seen_emails:
                    continue
                try:
                    emails.append(EmailEntry(label=label, email=addr))
                    seen_emails.add(key)
                except Exception:
                    pass

        phones: List[PhoneEntry] = []
        seen_phones: Set[str] = set()
        for label, raw_phone_val in phone_cols:
            for candidate in re.split(r"[;,]", raw_phone_val):
                num = candidate.strip()
                if not num:
                    continue
                key = normalize_phone_e164(num)
                if key in seen_phones:
                    continue
                phones.append(PhoneEntry(label=label, number=num))
                seen_phones.add(key)

        if not first_name and not last_name and not emails and not phones:
            continue

        contacts.append(
            CanonicalContact(
                first_name=first_name or (str(emails[0].email).split("@")[0] if emails else "Unknown"),
                last_name=last_name,
                emails=emails,
                phones=phones,
                notes=_compose_notes(company=company, title=title, notes=notes_raw),
                last_modified=now_ts,
            )
        )

    return contacts


def _contact_match_keys(
    contact: CanonicalContact,
) -> Tuple[Set[str], Set[str], str]:
    emails = {normalize_email(str(e.email)) for e in contact.emails if e.email}
    phones = {
        normalize_phone_e164(p.number, p.country_code)
        for p in contact.phones
        if p.number
    }
    phones.discard("")
    full_name = f"{contact.first_name} {contact.last_name}".strip().lower()
    return emails, phones, full_name


def _is_duplicate_contact(
    candidate: CanonicalContact,
    existing_emails: Set[str],
    existing_phones: Set[str],
    existing_names: List[str],
) -> bool:
    cand_emails, cand_phones, cand_name = _contact_match_keys(candidate)
    if cand_emails and cand_emails.intersection(existing_emails):
        return True
    if cand_phones and cand_phones.intersection(existing_phones):
        return True
    if cand_name and cand_name != "unknown":
        for existing_name in existing_names:
            if (
                existing_name
                and existing_name != "unknown"
                and deduplicator._jaro_winkler_similarity(cand_name, existing_name) > 0.9
            ):
                return True
    return False


def _enforce_mass_delete_guard(delete_count: int, force: bool, operation: str) -> None:
    if delete_count > MASS_DELETE_THRESHOLD and not force:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Mass-deletion safety guard blocked {operation}: {delete_count} contacts "
                f"would be deleted (limit {MASS_DELETE_THRESHOLD}). Pass force=true to proceed."
            ),
        )


def _auth_guidance(provider_key: str, status_code: Optional[int] = None) -> str:
    if provider_key == "macos":
        return (
            "Grant Contacts access when prompted by macOS, or open System Settings -> "
            "Privacy & Security -> Contacts and enable ContactsCraft / Terminal."
        )
    if provider_key == "icloud":
        return (
            "Generate a 16-character App-Specific Password at https://appleid.apple.com "
            "(Sign-In and Security -> App-Specific Passwords, requires Two-Factor Authentication). "
            "Use your Apple ID email, the xxxx-xxxx-xxxx-xxxx password (not your regular password), "
            "and CardDAV server https://contacts.icloud.com."
        )
    if provider_key == "google":
        extra = (
            " Your token or refresh token appears expired or revoked — re-authorize to issue a new token."
            if status_code in (400, 401, 403)
            else ""
        )
        return (
            "In Google Cloud Console, enable the Google People API, configure the OAuth consent screen "
            "(add your account under Test Users if the app is in Testing mode), and create an OAuth 2.0 "
            "Client ID with scope https://www.googleapis.com/auth/contacts." + extra
        )
    extra = (
        " Verify that the bearer token has not expired and carries Contacts.ReadWrite permissions."
        if status_code in (401, 403)
        else ""
    )
    return (
        "In Microsoft Entra ID (Azure Portal -> App registrations), register an application, grant "
        "Microsoft Graph Contacts.ReadWrite permission (with admin consent if required by your tenant), "
        "and provide either a valid OAuth access_token or (client_id, tenant_id, client_secret)." + extra
    )


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/contacts", response_model=List[CanonicalContact])
async def get_contacts():
    return sync_engine.contacts


@app.post("/contacts", response_model=CanonicalContact)
async def create_contact(contact: CanonicalContact):
    sync_engine.contacts.append(contact)
    sync_engine.save_state()
    return contact


@app.put("/contacts/{contact_id}", response_model=CanonicalContact)
async def update_contact(contact_id: UUID, contact: CanonicalContact):
    for i, existing in enumerate(sync_engine.contacts):
        if existing.id == contact_id:
            if existing.etag and contact.etag and existing.etag != contact.etag:
                raise HTTPException(
                    status_code=409,
                    detail="ETag mismatch: contact was modified externally",
                )
            if contact.avatar_url is None and contact.avatar_hash is None and existing.avatar_hash:
                contact.avatar_url = existing.avatar_url
                contact.avatar_hash = existing.avatar_hash
            sync_engine.contacts[i] = contact
            sync_engine.save_state()
            return contact
    raise HTTPException(status_code=404, detail="Contact not found")


@app.get("/avatars/{contact_id}")
async def get_contact_avatar(contact_id: str):
    data = read_contact_avatar(contact_id)
    if not data:
        raise HTTPException(status_code=404, detail="Avatar not found")
    return Response(
        content=data,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "public, max-age=86400",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.post("/contacts/{contact_id}/avatar", response_model=CanonicalContact)
async def upload_contact_avatar(contact_id: UUID, file: UploadFile = File(...)):
    target: Optional[CanonicalContact] = None
    for existing in sync_engine.contacts:
        if existing.id == contact_id:
            target = existing
            break
    if target is None:
        raise HTTPException(status_code=404, detail="Contact not found")

    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded image file is empty")
    if len(raw_bytes) > 15 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Image exceeds 15 MB upload limit")

    try:
        avatar_url, avatar_hash, _ = await run_in_threadpool(
            save_contact_avatar,
            target.id,
            raw_bytes,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid image upload: {exc}")

    target.avatar_url = avatar_url
    target.avatar_hash = avatar_hash
    target.last_modified = datetime.datetime.now(tz=datetime.timezone.utc).timestamp()
    sync_engine.save_state()
    return target


@app.delete("/contacts/{contact_id}")
async def delete_contact(contact_id: UUID):
    sync_engine.contacts = [c for c in sync_engine.contacts if c.id != contact_id]
    sync_engine.save_state()
    return {"status": "deleted"}


@app.post("/contacts/bulk-delete")
async def bulk_delete_contacts(
    payload: BulkDeleteRequest,
    force: bool = Query(default=False),
):
    unique_ids = set(payload.contact_ids)
    _enforce_mass_delete_guard(len(unique_ids), force, "bulk delete")
    if len(unique_ids) > MASS_DELETE_THRESHOLD and sync_engine.contacts:
        backup_entry = create_provider_snapshot("unified", sync_engine.contacts, reason="manual")
        _record_activity(
            "backup",
            f"Pre-delete backup saved ({backup_entry.filename})",
            counts={"contacts": len(sync_engine.contacts)},
            details={
                "provider": backup_entry.provider,
                "filename": backup_entry.filename,
                "trigger": "bulk_delete",
            },
        )

    before = len(sync_engine.contacts)
    sync_engine.contacts = [c for c in sync_engine.contacts if c.id not in unique_ids]
    deleted = before - len(sync_engine.contacts)
    sync_engine.save_state()
    return {"status": "deleted", "deleted_count": deleted}


@app.post("/contacts/import")
async def import_contacts(payload: ImportContactsRequest):
    filename = (payload.filename or "").strip()
    if not filename:
        raise HTTPException(status_code=400, detail="filename is required")

    ext = os.path.splitext(filename)[1].lower()
    if ext not in {".vcf", ".csv"}:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext or 'unknown'}'. Expected .vcf or .csv.",
        )

    if ext == ".vcf":
        parsed_contacts = _parse_vcf_contacts(payload.content or "")
    else:
        parsed_contacts = _parse_csv_contacts(payload.content or "")

    backup_entry = create_provider_snapshot("unified", sync_engine.contacts, reason="pre_import")
    _record_activity(
        "backup",
        f"Pre-import backup saved ({backup_entry.filename})",
        counts={"contacts": len(sync_engine.contacts)},
        details={
            "provider": backup_entry.provider,
            "filename": backup_entry.filename,
            "trigger": "import",
        },
    )

    existing_emails: Set[str] = set()
    existing_phones: Set[str] = set()
    existing_names: List[str] = []
    for existing in sync_engine.contacts:
        emails, phones, full_name = _contact_match_keys(existing)
        existing_emails.update(emails)
        existing_phones.update(phones)
        if full_name:
            existing_names.append(full_name)

    imported = 0
    skipped = 0
    for candidate in parsed_contacts:
        if _is_duplicate_contact(candidate, existing_emails, existing_phones, existing_names):
            skipped += 1
            continue
        if ext == ".vcf" and candidate.raw_vcard:
            photo_bytes, _ = extract_vcard_photo(candidate.raw_vcard)
            if photo_bytes:
                try:
                    avatar_url, avatar_hash, _ = save_contact_avatar(candidate.id, photo_bytes)
                    candidate.avatar_url = avatar_url
                    candidate.avatar_hash = avatar_hash
                except Exception:
                    pass
        sync_engine.contacts.append(candidate)
        emails, phones, full_name = _contact_match_keys(candidate)
        existing_emails.update(emails)
        existing_phones.update(phones)
        if full_name:
            existing_names.append(full_name)
        imported += 1

    if imported > 0:
        sync_engine.save_state()

    safe_name = os.path.basename(filename)
    _record_activity(
        "import",
        f"Imported {imported} contact(s) from {safe_name} ({skipped} skipped)",
        counts={"imported": imported, "skipped": skipped, "total": imported + skipped},
        details={
            "filename": safe_name,
            "format": ext.lstrip("."),
            "backup": backup_entry.filename,
        },
    )

    return {"imported": imported, "skipped": skipped}


def _parse_member_uuids(member_ids: List[str]) -> List[UUID]:
    parsed: List[UUID] = []
    seen: Set[UUID] = set()
    for raw_id in member_ids:
        try:
            uid = UUID(str(raw_id).strip())
        except Exception:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid member UUID: {raw_id}",
            )
        if uid not in seen:
            seen.add(uid)
            parsed.append(uid)
    return parsed


def _is_provider_connected(provider: str) -> bool:
    if provider not in {"icloud", "google", "m365"}:
        return False
    account = sync_engine.accounts.get(provider)
    if not account or not account.enabled:
        return False
    return bool(sync_engine.get_credentials(provider))


def _build_icloud_group_vcard(
    group: ContactGroup, member_contacts: List[CanonicalContact]
) -> str:
    safe_name = group.name.replace("\r", " ").replace("\n", " ").strip()
    lines = [
        "BEGIN:VCARD",
        "VERSION:3.0",
        "PRODID:-//ContactsCraft//EN",
        f"UID:{group.id}",
        f"FN:{safe_name}",
        f"N:{safe_name};;;;",
        "X-ADDRESSBOOKSERVER-KIND:group",
    ]
    for contact in member_contacts:
        link = contact.links.get("icloud")
        remote_ref = (link.remote_id if link else None) or contact.source_accounts.get("icloud")
        member_uid = str(contact.id)
        if remote_ref:
            tail = remote_ref.rstrip("/").split("/")[-1]
            if tail.lower().endswith(".vcf"):
                tail = tail[:-4]
            if tail:
                member_uid = tail
        lines.append(f"X-ADDRESSBOOKSERVER-MEMBER:urn:uuid:{member_uid}")
    lines.append("END:VCARD")
    return "\r\n".join(lines) + "\r\n"


async def _sync_group_create_to_provider(
    group: ContactGroup, member_contacts: List[CanonicalContact]
) -> Optional[str]:
    provider = group.provider
    if provider == "local" or not _is_provider_connected(provider):
        return None
    creds = sync_engine.get_credentials(provider)
    try:
        if provider == "google":
            adapter = sync_engine.adapters.get("google")
            if adapter is None:
                return None
            async with httpx.AsyncClient(timeout=10.0) as client:
                token = await adapter._resolve_token(client, creds)  # type: ignore[attr-defined]
                headers = {"Authorization": f"Bearer {token}"}
                resp = await client.post(
                    "https://people.googleapis.com/v1/contactGroups",
                    headers=headers,
                    json={"contactGroup": {"name": group.name}},
                )
                if not (200 <= resp.status_code < 300):
                    return None
                data = resp.json()
                resource_name = data.get("resourceName")
                if resource_name and member_contacts:
                    member_resources: List[str] = []
                    for c in member_contacts:
                        link = c.links.get("google")
                        ref = (link.remote_id if link else None) or c.source_accounts.get("google")
                        if ref and ref.startswith("people/"):
                            member_resources.append(ref)
                    if member_resources:
                        await client.post(
                            f"https://people.googleapis.com/v1/{resource_name}/members:modify",
                            headers=headers,
                            json={"resourceNamesToAdd": member_resources},
                        )
                return str(resource_name) if resource_name else None

        if provider == "m365":
            adapter = sync_engine.adapters.get("m365")
            if adapter is None:
                return None
            token = await adapter._resolve_token(creds)  # type: ignore[attr-defined]
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    "https://graph.microsoft.com/v1.0/me/contactFolders",
                    headers={"Authorization": f"Bearer {token}"},
                    json={"displayName": group.name},
                )
                if 200 <= resp.status_code < 300:
                    folder_id = resp.json().get("id")
                    return str(folder_id) if folder_id else None
            return None

        if provider == "icloud":
            adapter = sync_engine.adapters.get("icloud")
            if adapter is None:
                return None
            auth, server_url = adapter._auth_and_base(creds)  # type: ignore[attr-defined]
            async with httpx.AsyncClient(auth=auth, timeout=10.0, follow_redirects=True) as client:
                addressbook_url = await adapter._discover_addressbook_url(  # type: ignore[attr-defined]
                    client, server_url, creds
                )
                group_url = f"{addressbook_url.rstrip('/')}/{group.id}.vcf"
                vcard_body = _build_icloud_group_vcard(group, member_contacts)
                resp = await client.put(
                    group_url,
                    headers={"Content-Type": "text/vcard; charset=utf-8"},
                    content=vcard_body.encode("utf-8"),
                )
                if 200 <= resp.status_code < 300:
                    return group_url
            return None
    except Exception:
        return None
    return None


async def _sync_group_update_to_provider(
    group: ContactGroup, member_contacts: List[CanonicalContact]
) -> None:
    provider = group.provider
    if provider == "local" or not group.remote_id or not _is_provider_connected(provider):
        return
    creds = sync_engine.get_credentials(provider)
    try:
        if provider == "google":
            adapter = sync_engine.adapters.get("google")
            if adapter is None:
                return
            async with httpx.AsyncClient(timeout=10.0) as client:
                token = await adapter._resolve_token(client, creds)  # type: ignore[attr-defined]
                headers = {"Authorization": f"Bearer {token}"}
                get_resp = await client.get(
                    f"https://people.googleapis.com/v1/{group.remote_id}",
                    headers=headers,
                )
                etag = get_resp.json().get("etag") if 200 <= get_resp.status_code < 300 else None
                body: Dict[str, Any] = {"contactGroup": {"name": group.name}}
                if etag:
                    body["contactGroup"]["etag"] = etag
                await client.put(
                    f"https://people.googleapis.com/v1/{group.remote_id}",
                    headers=headers,
                    json=body,
                )
        elif provider == "m365":
            adapter = sync_engine.adapters.get("m365")
            if adapter is None:
                return
            token = await adapter._resolve_token(creds)  # type: ignore[attr-defined]
            async with httpx.AsyncClient(timeout=10.0) as client:
                await client.patch(
                    f"https://graph.microsoft.com/v1.0/me/contactFolders/{group.remote_id}",
                    headers={"Authorization": f"Bearer {token}"},
                    json={"displayName": group.name},
                )
        elif provider == "icloud":
            adapter = sync_engine.adapters.get("icloud")
            if adapter is None:
                return
            auth, _ = adapter._auth_and_base(creds)  # type: ignore[attr-defined]
            async with httpx.AsyncClient(auth=auth, timeout=10.0, follow_redirects=True) as client:
                vcard_body = _build_icloud_group_vcard(group, member_contacts)
                await client.put(
                    group.remote_id,
                    headers={"Content-Type": "text/vcard; charset=utf-8"},
                    content=vcard_body.encode("utf-8"),
                )
    except Exception:
        return


async def _sync_group_delete_to_provider(group: ContactGroup) -> None:
    provider = group.provider
    if provider == "local" or not group.remote_id or not _is_provider_connected(provider):
        return
    creds = sync_engine.get_credentials(provider)
    try:
        if provider == "google":
            adapter = sync_engine.adapters.get("google")
            if adapter is None:
                return
            async with httpx.AsyncClient(timeout=10.0) as client:
                token = await adapter._resolve_token(client, creds)  # type: ignore[attr-defined]
                await client.delete(
                    f"https://people.googleapis.com/v1/{group.remote_id}",
                    headers={"Authorization": f"Bearer {token}"},
                )
        elif provider == "m365":
            adapter = sync_engine.adapters.get("m365")
            if adapter is None:
                return
            token = await adapter._resolve_token(creds)  # type: ignore[attr-defined]
            async with httpx.AsyncClient(timeout=10.0) as client:
                await client.delete(
                    f"https://graph.microsoft.com/v1.0/me/contactFolders/{group.remote_id}",
                    headers={"Authorization": f"Bearer {token}"},
                )
        elif provider == "icloud":
            adapter = sync_engine.adapters.get("icloud")
            if adapter is None:
                return
            auth, _ = adapter._auth_and_base(creds)  # type: ignore[attr-defined]
            async with httpx.AsyncClient(auth=auth, timeout=10.0, follow_redirects=True) as client:
                await client.delete(group.remote_id)
    except Exception:
        return


@app.get("/groups", response_model=List[ContactGroup])
async def get_groups():
    return groups_db


@app.post("/groups", response_model=ContactGroup)
async def create_group(payload: CreateGroupRequest):
    name = (payload.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Group name is required")

    member_uuids = _parse_member_uuids(payload.member_ids)
    new_group = ContactGroup(
        name=name,
        provider=payload.provider,
        members=member_uuids,
    )

    member_set = set(member_uuids)
    matched_contacts: List[CanonicalContact] = []
    if member_set:
        for contact in sync_engine.contacts:
            if contact.id in member_set:
                matched_contacts.append(contact)
                if new_group.id not in contact.groups:
                    contact.groups.append(new_group.id)

    remote_id = await _sync_group_create_to_provider(new_group, matched_contacts)
    if remote_id:
        new_group.remote_id = remote_id

    groups_db.append(new_group)
    sync_engine.save_state()
    return new_group


@app.put("/groups/{group_id}", response_model=ContactGroup)
async def update_group(group_id: UUID, payload: UpdateGroupRequest):
    target_group: Optional[ContactGroup] = None
    for group in groups_db:
        if group.id == group_id:
            target_group = group
            break
    if target_group is None:
        raise HTTPException(status_code=404, detail="Group not found")

    if payload.name is not None:
        cleaned_name = payload.name.strip()
        if not cleaned_name:
            raise HTTPException(status_code=400, detail="Group name cannot be empty")
        target_group.name = cleaned_name

    if payload.provider is not None:
        target_group.provider = payload.provider

    if payload.member_ids is not None:
        member_uuids = _parse_member_uuids(payload.member_ids)
        target_group.members = member_uuids
        member_set = set(member_uuids)
        for contact in sync_engine.contacts:
            if contact.id in member_set:
                if target_group.id not in contact.groups:
                    contact.groups.append(target_group.id)
            elif target_group.id in contact.groups:
                contact.groups = [gid for gid in contact.groups if gid != target_group.id]

    current_member_set = set(target_group.members)
    matched_contacts = [c for c in sync_engine.contacts if c.id in current_member_set]
    await _sync_group_update_to_provider(target_group, matched_contacts)

    sync_engine.save_state()
    return target_group


@app.delete("/groups/{group_id}")
async def delete_group(group_id: UUID):
    target_index: Optional[int] = None
    for idx, group in enumerate(groups_db):
        if group.id == group_id:
            target_index = idx
            break
    if target_index is None:
        raise HTTPException(status_code=404, detail="Group not found")

    removed_group = groups_db.pop(target_index)
    await _sync_group_delete_to_provider(removed_group)

    for contact in sync_engine.contacts:
        if group_id in contact.groups:
            contact.groups = [gid for gid in contact.groups if gid != group_id]

    sync_engine.save_state()
    return {"status": "deleted", "id": str(group_id)}


@app.get("/smart-filters", response_model=List[SmartFilter])
async def get_smart_filters():
    return smart_filters_db


@app.post("/smart-filters", response_model=SmartFilter)
async def save_smart_filter(payload: SmartFilter):
    name = (payload.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Smart filter name is required")

    filter_id = (payload.id or "").strip() or str(uuid4())
    saved_filter = payload.model_copy(update={"id": filter_id, "name": name})

    for idx, existing in enumerate(smart_filters_db):
        if existing.id == filter_id:
            smart_filters_db[idx] = saved_filter
            sync_engine.save_state()
            return saved_filter

    smart_filters_db.append(saved_filter)
    sync_engine.save_state()
    return saved_filter


@app.delete("/smart-filters/{filter_id}")
async def delete_smart_filter(filter_id: str):
    target_index: Optional[int] = None
    for idx, item in enumerate(smart_filters_db):
        if item.id == filter_id:
            target_index = idx
            break
    if target_index is None:
        raise HTTPException(status_code=404, detail="Smart filter not found")

    smart_filters_db.pop(target_index)
    sync_engine.save_state()
    return {"status": "deleted", "id": filter_id}


@app.post("/contacts/bulk-tag")
async def bulk_tag(contact_ids: List[UUID], group_id: UUID):
    id_set = set(contact_ids)
    for contact in sync_engine.contacts:
        if contact.id in id_set and group_id not in contact.groups:
            contact.groups.append(group_id)
    for group in groups_db:
        if group.id == group_id:
            for cid in contact_ids:
                if cid not in group.members:
                    group.members.append(cid)
            break
    sync_engine.save_state()
    return {"status": "success"}


@app.get("/duplicates", response_model=List[DuplicateCluster])
async def get_duplicates():
    raw_clusters = deduplicator.find_duplicates(sync_engine.contacts)
    return [
        DuplicateCluster(
            contacts=c["contacts"],
            confidence=c["confidence"],
            reason=c["reason"] or "Match detected",
        )
        for c in raw_clusters
    ]


@app.post("/duplicates/ignore")
async def ignore_duplicates(req: IgnoreDuplicateRequest):
    if len(req.contact_ids) < 2:
        raise HTTPException(
            status_code=400,
            detail="At least two contact_ids are required to ignore a duplicate cluster",
        )
    pairs = deduplicator.ignore_pair(req.contact_ids)
    return {
        "status": "ignored",
        "contact_ids": req.contact_ids,
        "total_ignored_pairs": len(pairs),
    }


@app.post("/contacts/merge")
async def merge_contacts(cluster_id: UUID):
    _record_activity(
        "merge",
        f"Merged duplicate cluster {cluster_id}",
        counts={"merged": 1},
        details={"cluster_id": str(cluster_id)},
    )
    return {"status": "merged", "cluster_id": str(cluster_id)}


@app.get("/accounts", response_model=List[AccountConfig])
async def get_accounts():
    return sync_engine.list_accounts()


@app.post("/accounts/oauth/{provider}", response_model=AccountConfig)
async def oauth_connect_account(provider: str, payload: Dict[str, Any] = Body(default={})):
    """Trigger interactive browser OAuth 2.0 loopback flow for google or m365 and connect the account."""
    provider_key = provider.lower()
    if provider_key not in {"google", "m365"}:
        raise HTTPException(
            status_code=400,
            detail=f"Browser OAuth is only supported for google and m365, not: {provider}",
        )

    saved_creds = dict(sync_engine.get_credentials(provider_key))
    payload_creds = payload.get("credentials")
    merged_input: Dict[str, Any] = dict(saved_creds)
    if isinstance(payload_creds, dict):
        merged_input.update(payload_creds)
    for k, v in payload.items():
        if k not in _ACCOUNT_META_KEYS and v is not None:
            merged_input[k] = v

    try:
        if provider_key == "google":
            oauth_result = await run_in_threadpool(
                start_google_browser_oauth,
                client_id=merged_input.get("client_id") or None,
                client_secret=merged_input.get("client_secret") or None,
                credentials_path=merged_input.get("credentials_path") or None,
            )
            creds: Dict[str, Any] = dict(saved_creds)
            if merged_input.get("client_secret"):
                creds["client_secret"] = merged_input["client_secret"]
            creds.update(
                {
                    "auth_method": "oauth_browser",
                    "access_token": oauth_result.get("access_token"),
                    "refresh_token": oauth_result.get("refresh_token"),
                    "client_id": oauth_result.get("client_id") or merged_input.get("client_id"),
                    "token_path": oauth_result.get("token_path"),
                    "scopes": oauth_result.get("scopes"),
                    "expiry": oauth_result.get("expiry"),
                    "email": oauth_result.get("email"),
                }
            )
            default_label = "Google Contacts"
        else:
            oauth_result = await run_in_threadpool(
                start_m365_browser_oauth,
                client_id=merged_input.get("client_id") or None,
                tenant_id=merged_input.get("tenant_id") or None,
            )
            creds = dict(saved_creds)
            creds.update(
                {
                    "auth_method": "oauth_browser",
                    "access_token": oauth_result.get("access_token"),
                    "client_id": oauth_result.get("client_id") or merged_input.get("client_id"),
                    "tenant_id": oauth_result.get("tenant_id") or merged_input.get("tenant_id") or "common",
                    "cache_path": oauth_result.get("cache_path"),
                    "scopes": oauth_result.get("scopes"),
                    "email": oauth_result.get("email"),
                }
            )
            default_label = "Microsoft 365"
    except ValueError as exc:
        log_event("WARN", provider_key, "oauth", f"OAuth setup error for {provider_key}: {exc}")
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        log_event("ERROR", provider_key, "oauth", f"Browser OAuth sign-in failed for {provider_key}: {exc}")
        raise HTTPException(status_code=502, detail=f"Browser OAuth sign-in failed: {exc}")

    existing = sync_engine.accounts.get(provider_key)
    email = oauth_result.get("email")
    requested_name = (payload.get("name") or "").strip() if isinstance(payload.get("name"), str) else ""
    if requested_name:
        account_name = requested_name
    elif email:
        account_name = f"{default_label} ({email})"
    elif existing:
        account_name = existing.name
    else:
        account_name = default_label

    sync_direction = payload.get("sync_direction") or (existing.sync_direction if existing else "two_way")
    auto_sync_minutes = payload.get("auto_sync_minutes") or (existing.auto_sync_minutes if existing else 15)

    account = AccountConfig(
        id=provider_key,
        name=account_name,
        type=provider_key,
        credentials={},
        enabled=True,
        sync_direction=sync_direction,
        auto_sync_minutes=auto_sync_minutes,
        last_error=None,
        stats=existing.stats if existing else {"pulled": 0, "pushed": 0, "conflicts": 0},
    )
    connected = sync_engine.upsert_account(account, credentials=creds)
    _record_activity(
        "sync",
        f"Connected {account.name} via browser OAuth",
        details={"provider": provider_key, "email": email},
    )
    log_event(
        "INFO",
        provider_key,
        "oauth",
        f"Completed browser OAuth sign-in for {default_label}",
    )
    return connected


@app.post("/accounts/oauth/start/{provider}")
async def start_account_oauth(provider: str, payload: Dict[str, Any] = Body(default={})):
    provider_key = provider.lower()
    if provider_key not in {"google", "m365"}:
        raise HTTPException(status_code=400, detail=f"Browser OAuth is only supported for google and m365, not: {provider}")

    sync_direction = payload.get("sync_direction", "two_way")
    auto_sync_minutes = payload.get("auto_sync_minutes", 15)
    display_name = payload.get("name") or ("Google Contacts" if provider_key == "google" else "Microsoft 365")

    def _on_tokens(creds: Dict[str, Any]) -> None:
        existing = sync_engine.accounts.get(provider_key)
        account = AccountConfig(
            id=provider_key,
            name=existing.name if existing else display_name,
            type=provider_key,
            credentials={},
            enabled=True,
            sync_direction=existing.sync_direction if existing else sync_direction,
            auto_sync_minutes=existing.auto_sync_minutes if existing else auto_sync_minutes,
            last_error=None,
            stats=existing.stats if existing else {"pulled": 0, "pushed": 0, "conflicts": 0},
        )
        sync_engine.upsert_account(account, credentials=creds)
        _record_activity("sync", f"Connected {display_name} via browser OAuth", details={"provider": provider_key})
        log_event(
            "INFO",
            provider_key,
            "oauth",
            f"Completed browser OAuth sign-in for {provider_key}",
        )

    log_event("INFO", provider_key, "oauth", f"Started browser OAuth flow for {provider_key}")
    return start_loopback_oauth(
        provider=provider_key,
        payload=payload,
        saved_creds=sync_engine.get_credentials(provider_key),
        on_tokens=_on_tokens,
    )


@app.get("/accounts/oauth/status/{provider}")
async def account_oauth_status(provider: str):
    provider_key = provider.lower()
    if provider_key not in {"google", "m365"}:
        raise HTTPException(status_code=400, detail=f"Unsupported OAuth provider: {provider}")
    return get_oauth_status(provider_key)


@app.post("/accounts/{provider}/test")
async def test_account(provider: str, config: Dict[str, Any] = Body(default={})):
    provider_key = provider.lower()
    if provider_key not in {"macos", "icloud", "google", "m365"}:
        raise HTTPException(status_code=400, detail=f"Unsupported provider: {provider}")

    if provider_key == "macos":
        mac_provider = MacOSContactsProvider()
        ok, msg = mac_provider.ensure_access(request_if_needed=True)
        if not ok:
            return {
                "ok": False,
                "provider": "macos",
                "detail": msg,
                "guidance": _auth_guidance("macos"),
            }
        try:
            containers = mac_provider.list_containers()
            groups = mac_provider.list_groups_sync()
            names = [c["name"] for c in containers]
            summary = ", ".join(dict.fromkeys(names)) if names else "On My Mac"
            return {
                "ok": True,
                "provider": "macos",
                "containers": containers,
                "groups_count": len(groups),
                "detail": f"Connected to macOS Contacts ({summary}) with {len(groups)} list(s).",
            }
        except Exception as exc:
            return {
                "ok": False,
                "provider": "macos",
                "detail": f"Failed reading macOS Contacts: {exc}",
                "guidance": _auth_guidance("macos"),
            }

    merged_config = dict(sync_engine.get_credentials(provider_key))
    if isinstance(config.get("credentials"), dict):
        merged_config.update(config["credentials"])
    for k, v in config.items():
        if k != "credentials" and v is not None:
            merged_config[k] = v

    if provider_key == "icloud":
        user = merged_config.get("apple_id") or merged_config.get("username")
        pwd = merged_config.get("app_password") or merged_config.get("password")
        url = merged_config.get("server_url") or "https://contacts.icloud.com"
        if not user or not pwd:
            return {
                "ok": False,
                "provider": provider_key,
                "detail": "Missing required fields: apple_id and app_password",
                "guidance": _auth_guidance("icloud"),
            }
        try:
            async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
                resp = await client.request(
                    "PROPFIND",
                    url,
                    auth=(user, pwd),
                    headers={"Depth": "0", "Content-Type": "application/xml; charset=utf-8"},
                    content=(
                        '<?xml version="1.0" encoding="utf-8"?>'
                        '<d:propfind xmlns:d="DAV:"><d:prop><d:current-user-principal/></d:prop></d:propfind>'
                    ),
                )
            ok = resp.status_code in {200, 204, 207}
            result: Dict[str, Any] = {
                "ok": ok,
                "provider": provider_key,
                "status_code": resp.status_code,
                "detail": (
                    "iCloud CardDAV endpoint reachable and authenticated"
                    if ok
                    else f"iCloud CardDAV authentication/request failed (HTTP {resp.status_code})"
                ),
            }
            if not ok:
                result["guidance"] = _auth_guidance("icloud", resp.status_code)
            return result
        except Exception as exc:
            return {
                "ok": False,
                "provider": provider_key,
                "detail": f"Connection failed: {exc}",
                "guidance": _auth_guidance("icloud"),
            }

    if provider_key == "google":
        access_token = merged_config.get("access_token")
        has_oauth = all(merged_config.get(k) for k in ("client_id", "client_secret", "refresh_token"))
        if not access_token and not has_oauth:
            return {
                "ok": False,
                "provider": provider_key,
                "detail": "Missing required fields: access_token or (client_id, client_secret, refresh_token)",
                "guidance": _auth_guidance("google"),
            }
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                if access_token:
                    resp = await client.get(
                        "https://people.googleapis.com/v1/people/me/connections",
                        params={"personFields": "names", "pageSize": 1},
                        headers={"Authorization": f"Bearer {access_token}"},
                    )
                else:
                    resp = await client.post(
                        "https://oauth2.googleapis.com/token",
                        data={
                            "client_id": merged_config["client_id"],
                            "client_secret": merged_config["client_secret"],
                            "refresh_token": merged_config["refresh_token"],
                            "grant_type": "refresh_token",
                        },
                    )
            ok = 200 <= resp.status_code < 300
            result = {
                "ok": ok,
                "provider": provider_key,
                "status_code": resp.status_code,
                "detail": (
                    "Google People API credentials verified"
                    if ok
                    else f"Google People API returned HTTP {resp.status_code}"
                ),
            }
            if not ok:
                result["guidance"] = _auth_guidance("google", resp.status_code)
            return result
        except Exception as exc:
            return {
                "ok": False,
                "provider": provider_key,
                "detail": f"Connection failed: {exc}",
                "guidance": _auth_guidance("google"),
            }

    # m365
    access_token = merged_config.get("access_token")
    has_app_creds = all(merged_config.get(k) for k in ("client_id", "tenant_id", "client_secret"))
    if not access_token and not has_app_creds:
        return {
            "ok": False,
            "provider": provider_key,
            "detail": "Missing required credentials: access_token or (client_id, tenant_id, client_secret)",
            "guidance": _auth_guidance("m365"),
        }
    try:
        if not access_token and has_app_creds:
            authority = f"https://login.microsoftonline.com/{merged_config['tenant_id']}"
            msal_app = msal.ConfidentialClientApplication(
                merged_config["client_id"],
                authority=authority,
                client_credential=merged_config["client_secret"],
            )
            token_resp = msal_app.acquire_token_for_client(
                scopes=["https://graph.microsoft.com/.default"]
            )
            if not isinstance(token_resp, dict) or "access_token" not in token_resp:
                err_desc = (
                    token_resp.get("error_description", "Token acquisition rejected")
                    if isinstance(token_resp, dict)
                    else "Empty MSAL token response"
                )
                return {
                    "ok": False,
                    "provider": provider_key,
                    "detail": f"Microsoft Entra ID auth failed: {err_desc}",
                    "guidance": _auth_guidance("m365", 401),
                }
            access_token = token_resp["access_token"]

        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(
                "https://graph.microsoft.com/v1.0/me/contacts",
                params={"$top": 1},
                headers={"Authorization": f"Bearer {access_token}"},
            )
        ok = 200 <= resp.status_code < 300
        result = {
            "ok": ok,
            "provider": provider_key,
            "status_code": resp.status_code,
            "detail": (
                "Microsoft Graph credentials verified"
                if ok
                else f"Microsoft Graph returned HTTP {resp.status_code}"
            ),
        }
        if not ok:
            result["guidance"] = _auth_guidance("m365", resp.status_code)
        return result
    except Exception as exc:
        return {
            "ok": False,
            "provider": provider_key,
            "detail": f"Connection failed: {exc}",
            "guidance": _auth_guidance("m365"),
        }


@app.post("/accounts/{provider}", response_model=AccountConfig)
async def add_account(provider: str, config: Dict[str, Any] = Body(default={})):
    provider_key = provider.lower()
    if provider_key not in {"macos", "icloud", "google", "m365"}:
        raise HTTPException(status_code=400, detail=f"Unsupported provider: {provider}")

    sync_direction = config.get("sync_direction", "two_way")
    enabled = config.get("enabled", True)
    auto_sync_minutes = config.get("auto_sync_minutes", 15)
    default_name = "macOS Contacts" if provider_key == "macos" else provider_key
    name = config.get("name", default_name)
    last_error = config.get("last_error")
    stats = config.get("stats") or {"pulled": 0, "pushed": 0, "conflicts": 0}

    if provider_key == "macos":
        mac_provider = MacOSContactsProvider()
        ok, msg = mac_provider.ensure_access(request_if_needed=True)
        if not ok:
            last_error = msg
        else:
            try:
                containers = mac_provider.list_containers()
                container_names = list(dict.fromkeys(c["name"] for c in containers))
                if container_names and name == "macOS Contacts":
                    name = f"macOS Contacts ({', '.join(container_names)})"
                for grp in mac_provider.list_groups_sync():
                    if not any(g.remote_id == grp.remote_id and g.provider == "macos" for g in groups_db):
                        groups_db.append(grp)
            except Exception as exc:
                last_error = str(exc)
        credentials: Dict[str, Any] = {}
    elif isinstance(config.get("credentials"), dict):
        credentials = dict(config["credentials"])
    else:
        credentials = {k: v for k, v in config.items() if k not in _ACCOUNT_META_KEYS}

    if provider_key == "icloud":
        apple_id = credentials.get("apple_id") or credentials.get("username")
        app_password = credentials.get("app_password") or credentials.get("password")
        if apple_id:
            credentials["apple_id"] = apple_id
            credentials["username"] = apple_id
        if app_password:
            credentials["app_password"] = app_password
            credentials["password"] = app_password
        if not credentials.get("server_url"):
            credentials["server_url"] = "https://contacts.icloud.com"
        credentials["auto_discover"] = True

    new_account = AccountConfig(
        id=provider_key,
        name=name,
        type=provider_key,
        credentials={},
        enabled=enabled,
        sync_direction=sync_direction,
        auto_sync_minutes=auto_sync_minutes,
        last_error=last_error,
        stats=stats,
    )
    return sync_engine.upsert_account(new_account, credentials=credentials)


@app.post("/sync")
async def run_sync(
    force: bool = Query(default=False),
    planned_deletions: int = Query(default=0),
    provider: Optional[str] = Query(default=None),
    body: Optional[SyncRequest] = Body(default=None),
):
    effective_force = force or (body.force if body else False)
    effective_deletions = max(planned_deletions, body.planned_deletions if body else 0)
    effective_provider = provider or (body.provider if body else None)

    backup_settings = load_backup_settings()
    pre_sync_backups: List[BackupEntry] = []
    if backup_settings.auto_backup_before_sync:
        providers_to_snapshot: List[str] = []
        if effective_provider:
            norm_provider = effective_provider.strip().lower()
            if norm_provider in CLOUD_PROVIDERS:
                providers_to_snapshot.append(norm_provider)
        else:
            enabled_providers = [
                acc.id
                for acc in sync_engine.accounts.values()
                if acc.enabled and acc.id in CLOUD_PROVIDERS
            ]
            providers_to_snapshot.extend(enabled_providers)
            for prov in CLOUD_PROVIDERS:
                if prov not in providers_to_snapshot and filter_contacts_for_provider(
                    sync_engine.contacts, prov
                ):
                    providers_to_snapshot.append(prov)

        for prov in providers_to_snapshot:
            scoped_contacts = filter_contacts_for_provider(sync_engine.contacts, prov)
            entry = create_provider_snapshot(
                prov,
                scoped_contacts,
                reason="pre_sync",
                settings=backup_settings,
            )
            pre_sync_backups.append(entry)

        unified_entry = create_provider_snapshot(
            "unified",
            sync_engine.contacts,
            reason="pre_sync",
            settings=backup_settings,
        )
        pre_sync_backups.append(unified_entry)

    try:
        result = await sync_engine.sync(
            force=effective_force,
            planned_deletions=effective_deletions,
            provider_filter=effective_provider,
        )
    except MassDeletionBlockedError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    if pre_sync_backups:
        result["pre_sync_backups"] = [entry.model_dump(mode="json") for entry in pre_sync_backups]
        _record_activity(
            "backup",
            f"Pre-sync snapshots saved ({len(pre_sync_backups)} partition(s))",
            counts={"contacts": len(sync_engine.contacts), "snapshots": len(pre_sync_backups)},
            details={
                "trigger": "sync",
                "providers": [entry.provider for entry in pre_sync_backups],
                "filenames": [entry.filename for entry in pre_sync_backups],
            },
        )
    else:
        backup_path = result.get("backup_path")
        if backup_path:
            _record_activity(
                "backup",
                f"Pre-sync backup saved ({os.path.basename(backup_path)})",
                counts={"contacts": len(sync_engine.contacts)},
                details={"filename": os.path.basename(backup_path), "trigger": "sync"},
            )

    totals = result.get("totals") or {}
    pulled = int(totals.get("pulled", 0))
    pushed = int(totals.get("pushed", 0))
    conflicts = int(totals.get("conflicts", 0))
    deleted = int(totals.get("deleted", 0))
    active_accounts = int(result.get("active_accounts", 0))
    target_label = effective_provider or "all accounts"
    _record_activity(
        "sync",
        f"Synced {target_label}: {pulled} pulled, {pushed} pushed, {conflicts} conflicts",
        counts={
            "pulled": pulled,
            "pushed": pushed,
            "conflicts": conflicts,
            "deleted": deleted,
            "active_accounts": active_accounts,
        },
        details={
            "provider": effective_provider,
            "status": result.get("status", "completed"),
        },
    )
    return result


@app.get("/activity", response_model=List[ActivityEvent])
async def get_activity():
    return activity_log[:MAX_ACTIVITY_EVENTS]


@app.get("/logs")
async def get_sync_logs(
    limit: int = Query(default=100, ge=1, le=200),
    level: Optional[str] = Query(default=None),
    provider: Optional[str] = Query(default=None),
):
    return get_logs(limit=limit, level=level, provider=provider)


@app.get("/backups", response_model=List[BackupEntry])
async def get_backups(provider: Optional[str] = Query(default=None)):
    try:
        return list_provider_backups(provider=provider)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/backups/settings", response_model=BackupSettings)
async def get_backup_settings():
    return load_backup_settings()


@app.put("/backups/settings", response_model=BackupSettings)
async def put_backup_settings(payload: BackupSettings):
    try:
        return save_backup_settings(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/backups/create", response_model=BackupEntry)
async def post_create_backup(payload: CreateBackupRequest):
    try:
        scoped_contacts = filter_contacts_for_provider(sync_engine.contacts, payload.provider)
        entry = create_provider_snapshot(
            payload.provider,
            scoped_contacts,
            reason=payload.reason,
        )
    except ValueError as exc:
        log_event("ERROR", payload.provider, "backup", f"Backup creation failed: {exc}")
        raise HTTPException(status_code=400, detail=str(exc))

    _record_activity(
        "backup",
        f"Created {entry.provider} backup ({entry.filename}, {entry.contact_count} contact(s))",
        counts={"contacts": entry.contact_count},
        details={
            "provider": entry.provider,
            "filename": entry.filename,
            "reason": entry.reason,
            "action": "create",
        },
    )
    return entry


@app.post("/backups/restore")
async def post_restore_backup(payload: RestoreBackupRequest):
    try:
        result = await restore_provider_backup(
            provider=payload.provider,
            filename=payload.filename,
            mode=payload.mode,
            sync_engine=sync_engine,
        )
    except ValueError as exc:
        log_event("ERROR", payload.provider, "restore", f"Restore failed for {payload.filename}: {exc}")
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError as exc:
        log_event("ERROR", payload.provider, "restore", f"Backup not found for restore: {payload.filename}")
        raise HTTPException(status_code=404, detail=str(exc))

    safety_backup = result.get("safety_backup") or {}
    _record_activity(
        "backup",
        f"Restored {result['restored_count']} contact(s) for {payload.provider} ({payload.mode})",
        counts={"restored": result["restored_count"]},
        details={
            "provider": payload.provider,
            "filename": payload.filename,
            "mode": payload.mode,
            "action": "restore",
            "safety_backup": safety_backup.get("filename"),
            "sync_directions_updated": result.get("sync_directions_updated", []),
        },
    )
    return result


@app.get("/backups/{provider}/{filename}/preview")
async def get_backup_preview(
    provider: str,
    filename: str,
    limit: int = Query(default=10, ge=1, le=100),
):
    try:
        return preview_backup(provider=provider, filename=filename, sample_limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.delete("/backups/{provider}/{filename}")
async def delete_backup(provider: str, filename: str):
    try:
        result = delete_provider_backup(provider=provider, filename=filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    _record_activity(
        "backup",
        f"Deleted {provider} backup ({filename})",
        counts={"deleted": 1},
        details={"provider": provider, "filename": filename, "action": "delete"},
    )
    return result


@app.post("/parse")
async def parse_text(text: str):
    # Proxy to local LLM
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                "http://127.0.0.1:11434/api/generate",
                json={
                    "model": "llama3",
                    "prompt": f"Extract contact info from this text: {text}",
                    "stream": False,
                },
                timeout=10.0,
            )
            return resp.json()
    except Exception:
        emails = re.findall(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+", text)
        phones = re.findall(r"\+?\d{7,15}", text)
        return {
            "detected_emails": emails,
            "detected_phones": phones,
            "note": "LLM unavailable, used regex fallback",
        }
