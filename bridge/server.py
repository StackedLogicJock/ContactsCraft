import asyncio
import csv
import datetime
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import weakref
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Literal, Optional, Set, Tuple
from uuid import UUID, uuid4

import httpx
import msal
import vobject
from fastapi import Body, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from pydantic import BaseModel, Field

_sync_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()
_is_syncing: bool = False


def _get_sync_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _sync_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _sync_locks[loop] = lock
    return lock

from bridge.audit_helpers import (
    compute_account_health,
    compute_contact_field_changes,
    contact_display_name,
    infer_contact_provider,
)
from bridge.avatars import (
    AVATARS_DIR,
    avatar_file_path,
    avatar_original_path,
    extract_vcard_photo,
    read_contact_avatar,
    save_contact_avatar,
    save_contact_avatar_with_meta,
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
    BridgedContainer,
    CanonicalContact,
    ContactGroup,
    ContactProfile,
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
from bridge.providers.google import (
    fetch_google_remote_count,
    start_browser_oauth as start_google_browser_oauth,
)
from bridge.providers.m365 import (
    apply_graph_categories_to_contact,
    build_contact_groups_from_m365_categories,
    canonical_groups_to_graph_categories,
    extract_graph_categories,
    fetch_m365_remote_count,
    start_browser_oauth as start_m365_browser_oauth,
)
from bridge.providers.macos_contacts import MacOSContactsProvider, inspect_macos_containers
from bridge.sync_engine import (
    HubSyncEngine,
    MASS_DELETE_THRESHOLD,
    MassDeletionBlockedError,
    STATE_DIR,
    _is_token_expired,
    normalize_email,
    normalize_phone_e164,
)

_background_sync_enabled: bool = True
_background_sync_task: Optional[asyncio.Task] = None
_last_bg_sync_by_account: Dict[str, float] = {}


def _due_background_accounts(now_ts: Optional[float] = None) -> List[AccountConfig]:
    """Return active accounts whose auto_sync_minutes interval has elapsed."""
    if not _background_sync_enabled:
        return []
    now = now_ts if now_ts is not None else time.time()
    due: List[AccountConfig] = []
    for acc in sync_engine.accounts.values():
        if not acc.enabled or acc.paused:
            continue
        interval_min = int(acc.auto_sync_minutes or 0)
        if interval_min <= 0:
            continue
        ptype = str(acc.type or "").strip().lower()
        if ptype != "macos" and not sync_engine.get_credentials(acc.id):
            continue
        last_ts = _last_bg_sync_by_account.get(acc.id)
        if last_ts is None:
            last_ts = float(sync_engine.last_synced or now)
            _last_bg_sync_by_account[acc.id] = last_ts
        if (now - last_ts) >= interval_min * 60:
            due.append(acc)
    return due


async def _background_sync_loop() -> None:
    """Quietly run scheduled syncs in the background without overlapping manual syncs."""
    global _is_syncing
    while True:
        try:
            await asyncio.sleep(60.0)
            if not _background_sync_enabled:
                continue
            due = _due_background_accounts()
            if not due:
                continue
            sync_lock = _get_sync_lock()
            if _is_syncing or sync_lock.locked():
                continue
            async with sync_lock:
                _is_syncing = True
                try:
                    for acc in due:
                        _last_bg_sync_by_account[acc.id] = time.time()
                        await sync_engine.sync(provider_filter=acc.id)
                except Exception as exc:
                    log_event("WARN", "hub", "background_sync", f"Quiet background sync skipped/failed: {exc}")
                finally:
                    _is_syncing = False
        except asyncio.CancelledError:
            break
        except Exception:
            await asyncio.sleep(60.0)


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    global _background_sync_task
    if os.environ.get("CONTACTSCRAFT_DISABLE_BG_SYNC") != "1":
        _background_sync_task = asyncio.create_task(_background_sync_loop())
    try:
        yield
    finally:
        if _background_sync_task is not None:
            _background_sync_task.cancel()
            try:
                await _background_sync_task
            except asyncio.CancelledError:
                pass
            _background_sync_task = None


app = FastAPI(title="ContactsCraft Bridge", lifespan=_lifespan)
deduplicator = ContactDeduplicator()

# CORS for frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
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
CREDENTIALS_STORE_PATH = os.path.join(STATE_DIR, "credentials.json")


def _sanitize_credentials_for_disk(creds: Dict[str, Any]) -> Dict[str, Any]:
    return {
        str(k): v
        for k, v in creds.items()
        if isinstance(k, str) and not k.startswith("_") and v is not None
    }


def _save_credentials_store() -> str:
    """Persist provider credentials to bridge/.state/credentials.json with 0600 permissions."""
    os.makedirs(os.path.dirname(CREDENTIALS_STORE_PATH), exist_ok=True)
    payload: Dict[str, Dict[str, Any]] = {}
    for provider_id, raw_creds in list(sync_engine._credentials.items()):
        if not isinstance(raw_creds, dict) or not raw_creds:
            continue
        cleaned = _sanitize_credentials_for_disk(raw_creds)
        if cleaned:
            payload[str(provider_id)] = cleaned

    state_dir = os.path.dirname(CREDENTIALS_STORE_PATH)
    fd, tmp_path = tempfile.mkstemp(prefix="credentials_", suffix=".tmp", dir=state_dir)
    try:
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp_path, CREDENTIALS_STORE_PATH)
        try:
            os.chmod(CREDENTIALS_STORE_PATH, 0o600)
        except OSError:
            pass
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return CREDENTIALS_STORE_PATH


def _bootstrap_legacy_provider_tokens() -> bool:
    """Migrate existing token.json / m365_token_cache.json into credentials store if absent."""
    bootstrapped = False
    google_token_path = os.path.join(STATE_DIR, "token.json")
    if "google" not in sync_engine._credentials and os.path.isfile(google_token_path):
        try:
            with open(google_token_path, "r", encoding="utf-8") as f:
                tok = json.load(f)
            if isinstance(tok, dict) and (tok.get("token") or tok.get("refresh_token")):
                g_creds: Dict[str, Any] = {
                    "auth_method": "oauth_browser",
                    "access_token": tok.get("token") or tok.get("access_token") or "",
                    "refresh_token": tok.get("refresh_token"),
                    "token_uri": tok.get("token_uri") or "https://oauth2.googleapis.com/token",
                    "client_id": tok.get("client_id"),
                    "client_secret": tok.get("client_secret"),
                    "scopes": tok.get("scopes") or ["https://www.googleapis.com/auth/contacts"],
                    "expiry": tok.get("expiry"),
                    "token_path": google_token_path,
                }
                sync_engine.set_credentials(
                    "google", _sanitize_credentials_for_disk(g_creds), persist=False
                )
                bootstrapped = True
        except Exception:
            pass

    m365_cache_path = os.path.join(STATE_DIR, "m365_token_cache.json")
    if "m365" not in sync_engine._credentials and os.path.isfile(m365_cache_path):
        try:
            with open(m365_cache_path, "r", encoding="utf-8") as f:
                cache_raw = json.load(f)
            if isinstance(cache_raw, dict):
                at_map = cache_raw.get("AccessToken") or {}
                rt_map = cache_raw.get("RefreshToken") or {}
                acc_map = cache_raw.get("Account") or {}
                m_creds: Dict[str, Any] = {
                    "auth_method": "oauth_browser",
                    "cache_path": m365_cache_path,
                }
                if isinstance(at_map, dict):
                    for entry in at_map.values():
                        if isinstance(entry, dict) and entry.get("secret"):
                            m_creds["access_token"] = str(entry["secret"])
                            if entry.get("client_id"):
                                m_creds["client_id"] = str(entry["client_id"])
                            if entry.get("realm"):
                                m_creds["tenant_id"] = str(entry["realm"])
                            if entry.get("expires_on"):
                                try:
                                    exp_ts = float(entry["expires_on"])
                                    m_creds["expires_at"] = exp_ts
                                    m_creds["expiry"] = datetime.datetime.fromtimestamp(
                                        exp_ts, tz=datetime.timezone.utc
                                    ).isoformat()
                                except (TypeError, ValueError):
                                    pass
                            if entry.get("target"):
                                m_creds["scopes"] = str(entry["target"]).split()
                            break
                if isinstance(rt_map, dict):
                    for entry in rt_map.values():
                        if isinstance(entry, dict) and entry.get("secret"):
                            m_creds["refresh_token"] = str(entry["secret"])
                            if not m_creds.get("client_id") and entry.get("client_id"):
                                m_creds["client_id"] = str(entry["client_id"])
                            break
                if isinstance(acc_map, dict):
                    for entry in acc_map.values():
                        if isinstance(entry, dict) and entry.get("username"):
                            m_creds["email"] = str(entry["username"])
                            break
                if m_creds.get("access_token") or m_creds.get("refresh_token"):
                    m_creds.setdefault("tenant_id", "common")
                    sync_engine.set_credentials(
                        "m365", _sanitize_credentials_for_disk(m_creds), persist=False
                    )
                    bootstrapped = True
        except Exception:
            pass

    return bootstrapped


def _load_credentials_store() -> Dict[str, Dict[str, Any]]:
    """Load persisted provider credentials from bridge/.state/credentials.json on startup."""
    loaded: Dict[str, Dict[str, Any]] = {}
    if os.path.isfile(CREDENTIALS_STORE_PATH):
        try:
            with open(CREDENTIALS_STORE_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                for provider_id, creds in raw.items():
                    if isinstance(provider_id, str) and isinstance(creds, dict) and creds:
                        sync_engine.set_credentials(provider_id, dict(creds), persist=False)
                        loaded[provider_id] = dict(creds)
        except Exception:
            pass

    if _bootstrap_legacy_provider_tokens():
        _save_credentials_store()
        loaded = {k: dict(v) for k, v in sync_engine._credentials.items()}
    return loaded


sync_engine.set_credentials_change_callback(_save_credentials_store)
_load_credentials_store()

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


_loaded_groups, smart_filters_db = _load_hub_collections(sync_engine.state_path)
if not sync_engine.groups and _loaded_groups:
    sync_engine.groups.extend(_loaded_groups)
groups_db: List[ContactGroup] = sync_engine.groups

sync_engine.set_extra_state_provider(
    lambda: {"smart_filters": [sf.model_dump(mode="json") for sf in smart_filters_db]}
)

_APPLE_MUTUALLY_EXCLUSIVE_PAIRS: Dict[str, str] = {
    "macos": "icloud",
    "icloud": "macos",
}


def _is_account_active(acc: Optional[AccountConfig]) -> bool:
    if acc is None:
        return False
    if acc.paused is True:
        return False
    return bool(acc.enabled) and str(acc.status or "").strip().lower() != "paused"


def _enforce_apple_mutual_exclusion(active_provider: str) -> Optional[str]:
    """Pause the sibling Apple provider (macos <-> icloud) whenever active_provider becomes active."""
    active_key = str(active_provider or "").strip().lower()
    other_key = _APPLE_MUTUALLY_EXCLUSIVE_PAIRS.get(active_key)
    if not other_key:
        return None
    paused_any = False
    for acc_id, acc in list(sync_engine.accounts.items()):
        acc_type = str(acc.type or acc_id or "").strip().lower()
        if acc_type == other_key and _is_account_active(acc):
            sync_engine.accounts[acc_id] = acc.model_copy(
                update={"enabled": False, "paused": True, "status": "paused", "last_error": None}
            )
            paused_any = True
    if paused_any:
        sync_engine.save_state()
        log_event(
            "INFO",
            "system",
            "provider_switch",
            f"Paused '{other_key}' because '{active_key}' was activated",
            category="sync",
            details={"paused_provider": other_key, "activated_provider": active_key},
        )
        return other_key
    return None


def _reconcile_startup_apple_exclusivity() -> None:
    """On startup, if both macos and icloud are active in state, automatically pause icloud."""
    macos_active = any(
        str(acc.type or acc_id or "").strip().lower() == "macos" and _is_account_active(acc)
        for acc_id, acc in sync_engine.accounts.items()
    )
    icloud_active = any(
        str(acc.type or acc_id or "").strip().lower() == "icloud" and _is_account_active(acc)
        for acc_id, acc in sync_engine.accounts.items()
    )
    if macos_active and icloud_active:
        _enforce_apple_mutual_exclusion("macos")


_reconcile_startup_apple_exclusivity()

_ACCOUNT_META_KEYS = {
    "id",
    "name",
    "type",
    "enabled",
    "paused",
    "status",
    "sync_direction",
    "auto_sync_minutes",
    "push_icloud_contacts",
    "account_profile",
    "scoped_groups",
    "last_error",
    "stats",
    "credentials",
    "bridged_containers",
    "disconnect",
    "clear_credentials",
}


class BulkDeleteRequest(BaseModel):
    contact_ids: List[UUID]


class BulkUpdateRequest(BaseModel):
    contact_ids: List[UUID]
    company: Optional[str] = None
    title: Optional[str] = None
    profile: Optional[ContactProfile] = None
    pinned: Optional[bool] = None
    notes: Optional[str] = None
    notes_mode: Literal["keep", "append", "replace", "clear"] = "keep"
    add_group_ids: List[UUID] = Field(default_factory=list)
    remove_group_ids: List[UUID] = Field(default_factory=list)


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
    type: str  # "sync", "merge", "import", "backup", "details"
    timestamp: str
    summary: str
    counts: Dict[str, int] = Field(default_factory=dict)
    details: Optional[Dict[str, Any]] = None
    category: Optional[str] = None
    provider: Optional[str] = None
    affected_contacts: Optional[List[Dict[str, str]]] = None
    field_changes: Optional[List[Dict[str, Any]]] = None


ACTIVITY_LOG_PATH = os.path.join(STATE_DIR, "activity_log.json")
MAX_ACTIVITY_EVENTS = 25
_ACTIVITY_LOCK = threading.RLock()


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
        log_dir = os.path.dirname(ACTIVITY_LOG_PATH)
        os.makedirs(log_dir, exist_ok=True)
        serialized = [
            e.model_dump() if hasattr(e, "model_dump") else e.dict()
            for e in events[:MAX_ACTIVITY_EVENTS]
        ]
        fd, tmp_path = tempfile.mkstemp(prefix="activity_log_", suffix=".tmp", dir=log_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(serialized, f, indent=2)
            os.replace(tmp_path, ACTIVITY_LOG_PATH)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
    except Exception:
        pass


activity_log: List[ActivityEvent] = _load_activity_log()


def _record_activity(
    event_type: str,
    summary: str,
    counts: Optional[Dict[str, int]] = None,
    details: Optional[Dict[str, Any]] = None,
    category: Optional[str] = None,
    provider: Optional[str] = None,
    affected_contacts: Optional[List[Dict[str, str]]] = None,
    field_changes: Optional[List[Dict[str, Any]]] = None,
) -> ActivityEvent:
    event = ActivityEvent(
        id=str(uuid4()),
        type=event_type,
        timestamp=datetime.datetime.now(tz=datetime.timezone.utc).isoformat(),
        summary=summary,
        counts=counts or {},
        details=details,
        category=category,
        provider=provider,
        affected_contacts=affected_contacts,
        field_changes=field_changes,
    )
    with _ACTIVITY_LOCK:
        activity_log.insert(0, event)
        del activity_log[MAX_ACTIVITY_EVENTS:]
        _save_activity_log(list(activity_log))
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


_CSV_HEADER_SIGNALS = (
    "first name",
    "given name",
    "last name",
    "family name",
    "surname",
    "full name",
    "email address",
    "e mail",
    "email",
    "company",
    "organization",
    "position",
    "connected on",
)


def _strip_csv_preamble(cleaned: str) -> str:
    """Skip leading metadata/notes lines (e.g. LinkedIn Connections.csv preamble) before the header row."""
    raw_rows = list(csv.reader(io.StringIO(cleaned)))
    if len(raw_rows) < 2:
        return cleaned
    header_idx = 0
    for idx, row in enumerate(raw_rows[:15]):
        norm_cells = [_normalize_csv_header(cell) for cell in row]
        if len(norm_cells) < 2:
            continue
        hits = sum(
            1
            for cell in norm_cells
            if any(cell == sig or sig in cell for sig in _CSV_HEADER_SIGNALS)
        )
        if hits >= 2:
            header_idx = idx
            break
    if header_idx == 0:
        return cleaned
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerows(raw_rows[header_idx:])
    return buf.getvalue()


def _parse_csv_contacts(content: str) -> List[CanonicalContact]:
    cleaned = content.lstrip("\ufeff")
    if not cleaned.strip():
        return []

    cleaned = _strip_csv_preamble(cleaned)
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
            norm_row.get("position")
            or norm_row.get("title")
            or norm_row.get("job title")
            or norm_row.get("organization title")
            or norm_row.get("role")
            or None
        )
        connected_on = norm_row.get("connected on") or None
        note_segments: List[str] = []
        base_notes = norm_row.get("notes") or norm_row.get("note")
        if base_notes:
            note_segments.append(base_notes)
        if connected_on:
            note_segments.append(f"Connected on LinkedIn: {connected_on}")
        notes_raw = "\n".join(note_segments) if note_segments else None
        tags: List[str] = ["LinkedIn"] if connected_on else []
        raw_groups = (
            norm_row.get("groups")
            or norm_row.get("group")
            or norm_row.get("tags")
            or norm_row.get("tag")
            or ""
        )
        if raw_groups:
            for grp in re.split(r"[;|,]", raw_groups):
                cleaned_grp = grp.strip()
                if cleaned_grp and cleaned_grp not in tags:
                    tags.append(cleaned_grp)

        street = norm_row.get("street") or norm_row.get("address") or norm_row.get("street address") or None
        city = norm_row.get("city") or None
        state = norm_row.get("state") or norm_row.get("province") or norm_row.get("region") or None
        postal = (
            norm_row.get("postal code")
            or norm_row.get("zip")
            or norm_row.get("zip code")
            or norm_row.get("postcode")
            or None
        )
        country = norm_row.get("country") or None
        addresses: List[AddressEntry] = []
        if any((street, city, state, postal, country)):
            formatted_parts = [p for p in (street, city, state, postal, country) if p]
            addresses.append(
                AddressEntry(
                    label="Work",
                    street=street,
                    city=city,
                    state=state,
                    zip=postal,
                    country=country,
                    formatted=", ".join(formatted_parts) or None,
                )
            )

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
                company=company,
                title=title,
                emails=emails,
                phones=phones,
                addresses=addresses,
                tags=tags,
                notes=notes_raw,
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


PHOTOS_CACHE_DIR = os.path.join(STATE_DIR, "photos")
_PHOTO_EXTENSIONS: Tuple[Tuple[str, str], ...] = (
    (".jpg", "image/jpeg"),
    (".jpeg", "image/jpeg"),
    (".png", "image/png"),
    (".webp", "image/webp"),
)
_EXT_TO_MEDIA: Dict[str, str] = dict(_PHOTO_EXTENSIONS)
_SAFE_PHOTO_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _is_safe_photo_key(value: str) -> bool:
    cleaned = (value or "").strip()
    return bool(cleaned and cleaned not in (".", "..") and _SAFE_PHOTO_ID_RE.match(cleaned))


def _is_external_http_url(url: Optional[str]) -> bool:
    cleaned = (url or "").strip().lower()
    return cleaned.startswith("http://") or cleaned.startswith("https://")


def _detect_image_media_type(data: bytes, default: str = "image/jpeg") -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return default


def _build_photo_dir_index() -> Dict[str, Any]:
    photos_by_stem: Dict[str, Tuple[str, str, Optional[os.stat_result]]] = {}
    if os.path.isdir(PHOTOS_CACHE_DIR):
        try:
            with os.scandir(PHOTOS_CACHE_DIR) as it:
                for entry in it:
                    if not entry.is_file():
                        continue
                    stem, ext = os.path.splitext(entry.name)
                    media = _EXT_TO_MEDIA.get(ext.lower())
                    if not media:
                        continue
                    try:
                        st = entry.stat()
                        if st.st_size > 0 and stem not in photos_by_stem:
                            photos_by_stem[stem] = (entry.path, media, st)
                    except OSError:
                        continue
        except OSError:
            pass
    avatars_by_name: Dict[str, Tuple[str, Optional[os.stat_result]]] = {}
    if os.path.isdir(AVATARS_DIR):
        try:
            with os.scandir(AVATARS_DIR) as it:
                for entry in it:
                    if not entry.is_file():
                        continue
                    try:
                        st = entry.stat()
                        if st.st_size > 0:
                            avatars_by_name[entry.name] = (entry.path, st)
                    except OSError:
                        continue
        except OSError:
            pass
    return {"photos": photos_by_stem, "avatars": avatars_by_name}


def _lookup_photo_in_dir(
    base_key: str,
    photo_index: Optional[Dict[str, Any]] = None,
) -> Optional[Tuple[str, str]]:
    if not _is_safe_photo_key(base_key):
        return None
    if photo_index is not None:
        hit = photo_index["photos"].get(base_key)
        if hit is not None:
            return hit[0], hit[1]
        return None
    for ext, media_type in _PHOTO_EXTENSIONS:
        candidate = os.path.join(PHOTOS_CACHE_DIR, f"{base_key}{ext}")
        if os.path.isfile(candidate):
            try:
                if os.path.getsize(candidate) > 0:
                    return candidate, media_type
            except OSError:
                continue
    return None


def _find_contact_by_id_str(contact_id: str) -> Optional[CanonicalContact]:
    target = str(contact_id or "").strip()
    if not target:
        return None
    for contact in sync_engine.contacts:
        if str(contact.id) == target:
            return contact
    return None


def _find_cached_photo_file(
    contact_id: str,
    contact: Optional[CanonicalContact] = None,
    photo_index: Optional[Dict[str, Any]] = None,
) -> Optional[Tuple[str, str]]:
    """Locate cached photo file in bridge/.state/photos/ (or bridge/.state/avatars/ fallback)."""
    cid = str(contact_id or "").strip()
    direct = _lookup_photo_in_dir(cid, photo_index=photo_index)
    if direct:
        return direct

    if contact and contact.avatar_hash:
        by_hash = _lookup_photo_in_dir(contact.avatar_hash, photo_index=photo_index)
        if by_hash:
            return by_hash

    if _is_safe_photo_key(cid):
        if photo_index is not None:
            av_map = photo_index["avatars"]
            for fname in (f"{cid}.jpg", f"{cid}_orig.jpg"):
                hit = av_map.get(fname)
                if hit is not None:
                    return hit[0], "image/jpeg"
        else:
            for av_path in (avatar_file_path(cid), avatar_original_path(cid)):
                if os.path.isfile(av_path):
                    try:
                        if os.path.getsize(av_path) > 0:
                            return av_path, "image/jpeg"
                    except OSError:
                        continue

    if contact:
        seen_keys: Set[str] = set()
        linked_keys: List[str] = []

        def _add_key(raw: str) -> None:
            k = (raw or "").strip()
            if k and k not in seen_keys:
                seen_keys.add(k)
                linked_keys.append(k)

        for prov, link in (contact.links or {}).items():
            if link.last_synced_avatar_hash:
                _add_key(link.last_synced_avatar_hash)
            rid = (link.remote_id or "").strip()
            if rid:
                _add_key(rid)
                for raw_id in (
                    rid,
                    f"{prov}:{rid}",
                    f"https://graph.microsoft.com/v1.0/me/contacts/{rid}/photo/$value",
                ):
                    _add_key(hashlib.sha256(raw_id.encode("utf-8")).hexdigest())

        for prov, ext_id in (contact.source_accounts or {}).items():
            rid = str(ext_id or "").strip()
            if rid:
                _add_key(rid)
                for raw_id in (rid, f"{prov}:{rid}"):
                    _add_key(hashlib.sha256(raw_id.encode("utf-8")).hexdigest())

        for key in linked_keys:
            found = _lookup_photo_in_dir(key, photo_index=photo_index)
            if found:
                return found

    return None


def _serialize_contact_with_photo(
    contact: CanonicalContact,
    photo_index: Optional[Dict[str, Any]] = None,
) -> CanonicalContact:
    cid = str(contact.id)
    is_unsynced = sync_engine.is_contact_unsynced(contact)
    found = _find_cached_photo_file(cid, contact, photo_index=photo_index)
    if found:
        file_path, _ = found
        if contact.avatar_hash:
            version = contact.avatar_hash[:12]
        else:
            try:
                st = None
                if photo_index is not None:
                    stem = os.path.splitext(os.path.basename(file_path))[0]
                    p_hit = photo_index["photos"].get(stem)
                    if p_hit and p_hit[0] == file_path:
                        st = p_hit[2]
                    else:
                        a_hit = photo_index["avatars"].get(os.path.basename(file_path))
                        if a_hit and a_hit[0] == file_path:
                            st = a_hit[1]
                if st is None:
                    st = os.stat(file_path)
                version = hashlib.sha256(
                    f"{st.st_mtime_ns}:{st.st_size}".encode("utf-8")
                ).hexdigest()[:12]
            except OSError:
                version = "1"
        photo_url = f"/api/photos/{cid}?v={version}"
        return contact.model_copy(
            update={"photo_url": photo_url, "avatar_url": photo_url, "is_unsynced": is_unsynced}
        )

    external_url: Optional[str] = None
    if _is_external_http_url(contact.photo_url):
        external_url = (contact.photo_url or "").strip()
    elif _is_external_http_url(contact.avatar_url):
        external_url = (contact.avatar_url or "").strip()

    if external_url:
        return contact.model_copy(
            update={"photo_url": external_url, "avatar_url": external_url, "is_unsynced": is_unsynced}
        )
    return contact.model_copy(update={"is_unsynced": is_unsynced})


def _build_photo_response(contact_id: str) -> Response:
    if not _is_safe_photo_key(contact_id):
        raise HTTPException(status_code=400, detail="Invalid contact ID")
    contact = _find_contact_by_id_str(contact_id)
    found = _find_cached_photo_file(contact_id, contact)
    if not found:
        raise HTTPException(status_code=404, detail="Photo not found")
    file_path, default_media_type = found
    try:
        with open(file_path, "rb") as f:
            data = f.read()
    except OSError:
        raise HTTPException(status_code=404, detail="Photo not found")
    if not data:
        raise HTTPException(status_code=404, detail="Photo not found")
    media_type = _detect_image_media_type(data, default=default_media_type)
    return Response(
        content=data,
        media_type=media_type,
        headers={
            "Cache-Control": "no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.get("/health")
async def health():
    pending = sync_engine.compute_pending_changes()
    return {
        "status": "ok",
        "pending_changes": pending["pending_changes"],
        "is_syncing": bool(_is_syncing),
        "platform": sys.platform,
    }


def _parse_semver_tuple(version_str: str) -> Tuple[int, ...]:
    cleaned = str(version_str or "").strip().lstrip("vV")
    parts: List[int] = []
    for seg in cleaned.split("."):
        digits = "".join(ch for ch in seg if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


@app.get("/updates/check")
async def check_for_updates(current: Optional[str] = Query(default=None)):
    """Check GitHub Releases for a newer ContactsCraft version (manual opt-in)."""
    current_version = (current or os.environ.get("CONTACTSCRAFT_VERSION") or "0.1.8").strip().lstrip("vV")
    release_url = "https://github.com/StackedLogicJock/ContactsCraft/releases/latest"
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            resp = await client.get(
                "https://api.github.com/repos/StackedLogicJock/ContactsCraft/releases/latest",
                headers={"Accept": "application/vnd.github+json"},
            )
        if resp.status_code != 200:
            return {
                "current_version": current_version,
                "latest_version": None,
                "update_available": False,
                "release_url": release_url,
                "error": f"GitHub API returned HTTP {resp.status_code}",
            }
        data = resp.json()
        raw_tag = str(data.get("tag_name") or "").strip()
        latest_version = raw_tag.lstrip("vV") or None
        update_available = bool(
            latest_version and _parse_semver_tuple(latest_version) > _parse_semver_tuple(current_version)
        )
        return {
            "current_version": current_version,
            "latest_version": latest_version,
            "update_available": update_available,
            "release_url": str(data.get("html_url") or release_url),
            "published_at": data.get("published_at"),
        }
    except Exception as exc:
        return {
            "current_version": current_version,
            "latest_version": None,
            "update_available": False,
            "release_url": release_url,
            "error": str(exc),
        }


@app.get("/contacts", response_model=List[CanonicalContact])
@app.get("/api/contacts", response_model=List[CanonicalContact])
async def get_contacts():
    photo_index = await run_in_threadpool(_build_photo_dir_index)
    return [_serialize_contact_with_photo(c, photo_index=photo_index) for c in sync_engine.contacts]


@app.get("/contacts/{contact_id}", response_model=CanonicalContact)
@app.get("/api/contacts/{contact_id}", response_model=CanonicalContact)
async def get_contact(contact_id: UUID):
    for existing in sync_engine.contacts:
        if existing.id == contact_id:
            return _serialize_contact_with_photo(existing)
    raise HTTPException(status_code=404, detail="Contact not found")


@app.post("/contacts", response_model=CanonicalContact)
async def create_contact(contact: CanonicalContact):
    async with _get_sync_lock():
        now_ts = datetime.datetime.now(tz=datetime.timezone.utc).timestamp()
        contact.updated_at = now_ts
        contact.last_modified = now_ts
        valid_group_ids = {g.id for g in groups_db}
        if contact.groups:
            contact.groups = [gid for gid in contact.groups if gid in valid_group_ids]
            c_gids = set(contact.groups)
            for grp in groups_db:
                if grp.id in c_gids and contact.id not in grp.members:
                    grp.members.append(contact.id)
        sync_engine.contacts.append(contact)
        await run_in_threadpool(sync_engine.save_state)
        return _serialize_contact_with_photo(contact)


@app.put("/contacts/{contact_id}", response_model=CanonicalContact)
async def update_contact(contact_id: UUID, contact: CanonicalContact):
    async with _get_sync_lock():
        return await _update_contact_locked(contact_id, contact)


async def _update_contact_locked(contact_id: UUID, contact: CanonicalContact) -> CanonicalContact:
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
                contact.avatar_source = existing.avatar_source
                contact.avatar_width = existing.avatar_width
                contact.avatar_height = existing.avatar_height
            elif contact.avatar_hash and contact.avatar_hash == existing.avatar_hash:
                if contact.avatar_source is None:
                    contact.avatar_source = existing.avatar_source
                if contact.avatar_width is None:
                    contact.avatar_width = existing.avatar_width
                if contact.avatar_height is None:
                    contact.avatar_height = existing.avatar_height
            now_ts = datetime.datetime.now(tz=datetime.timezone.utc).timestamp()
            contact.updated_at = now_ts
            contact.last_modified = now_ts
            if contact.last_pushed_at is None:
                contact.last_pushed_at = existing.last_pushed_at
            for pkey, existing_link in (existing.links or {}).items():
                if pkey in contact.links:
                    if contact.links[pkey].last_pushed_at is None:
                        contact.links[pkey].last_pushed_at = existing_link.last_pushed_at
                    if not contact.links[pkey].read_only and existing_link.read_only:
                        contact.links[pkey].read_only = existing_link.read_only
                        if not contact.links[pkey].read_only_reason:
                            contact.links[pkey].read_only_reason = existing_link.read_only_reason
                else:
                    contact.links[pkey] = existing_link
            sync_engine.contacts[i] = contact
            contact_group_set = set(contact.groups or [])
            for grp in groups_db:
                if grp.id in contact_group_set:
                    if contact.id not in grp.members:
                        grp.members.append(contact.id)
                elif contact.id in grp.members:
                    grp.members = [mid for mid in grp.members if mid != contact.id]
            sync_engine.save_state()
            field_changes = compute_contact_field_changes(existing, contact)
            if field_changes:
                cname = contact_display_name(contact)
                cprov = infer_contact_provider(contact)
                changed_labels = ", ".join(fc["field"] for fc in field_changes[:4])
                if len(field_changes) > 4:
                    changed_labels += f" (+{len(field_changes) - 4})"
                log_event(
                    "INFO",
                    cprov,
                    "edit",
                    f"Updated {cname} ({changed_labels})",
                    category="details",
                    affected_contacts=[{"id": str(contact.id), "name": cname}],
                    field_changes=field_changes,
                )
            changed_group_ids = set(existing.groups or []) ^ contact_group_set
            if changed_group_ids:
                for grp in list(groups_db):
                    if grp.id not in changed_group_ids:
                        continue
                    member_set = set(grp.members)
                    matched_contacts = [c for c in sync_engine.contacts if c.id in member_set]
                    try:
                        await _sync_group_update_to_provider(
                            grp,
                            matched_contacts,
                            remove_missing=True,
                            affected_contacts=[contact],
                        )
                    except Exception:
                        pass
            return _serialize_contact_with_photo(contact)
    raise HTTPException(status_code=404, detail="Contact not found")


@app.get("/api/photos/{contact_id}")
async def get_contact_photo(contact_id: str):
    return _build_photo_response(contact_id)


@app.get("/avatars/{contact_id}")
async def get_contact_avatar(contact_id: str):
    data = read_contact_avatar(contact_id)
    if data:
        return Response(
            content=data,
            media_type=_detect_image_media_type(data, default="image/jpeg"),
            headers={
                "Cache-Control": "no-cache",
                "X-Content-Type-Options": "nosniff",
            },
        )
    return _build_photo_response(contact_id)


@app.post("/contacts/{contact_id}/avatar", response_model=CanonicalContact)
async def upload_contact_avatar(contact_id: UUID, file: UploadFile = File(...)):
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded image file is empty")
    if len(raw_bytes) > 15 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Image exceeds 15 MB upload limit")

    async with _get_sync_lock():
        target: Optional[CanonicalContact] = None
        for existing in sync_engine.contacts:
            if existing.id == contact_id:
                target = existing
                break
        if target is None:
            raise HTTPException(status_code=404, detail="Contact not found")

        try:
            saved = await run_in_threadpool(
                save_contact_avatar_with_meta,
                target.id,
                raw_bytes,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid image upload: {exc}")

        def _cache_direct_photo() -> None:
            os.makedirs(PHOTOS_CACHE_DIR, exist_ok=True)
            direct_photo_path = os.path.join(PHOTOS_CACHE_DIR, f"{target.id}.jpg")
            fd, tmp_photo_path = tempfile.mkstemp(
                prefix="avatar_tmp_", suffix=".tmp", dir=PHOTOS_CACHE_DIR
            )
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(saved["orig_bytes"])
                os.replace(tmp_photo_path, direct_photo_path)
            except OSError:
                pass
            finally:
                if os.path.exists(tmp_photo_path):
                    try:
                        os.unlink(tmp_photo_path)
                    except OSError:
                        pass

        await run_in_threadpool(_cache_direct_photo)

    old_photo = (
        f"{target.avatar_width}x{target.avatar_height} ({target.avatar_source or 'existing'})"
        if (target.avatar_hash and target.avatar_width and target.avatar_height)
        else ("existing photo" if target.avatar_hash else None)
    )
    target.avatar_url = f"/api/photos/{target.id}?v={saved['avatar_hash'][:12]}"
    target.photo_url = target.avatar_url
    target.avatar_hash = saved["avatar_hash"]
    target.avatar_width = saved["width"]
    target.avatar_height = saved["height"]
    target.avatar_source = "manual"
    now_ts = datetime.datetime.now(tz=datetime.timezone.utc).timestamp()
    target.updated_at = now_ts
    target.last_modified = now_ts
    sync_engine.save_state()
    cname = contact_display_name(target)
    new_photo = f"{saved['width']}x{saved['height']} (manual)"
    log_event(
        "INFO",
        infer_contact_provider(target),
        "photo",
        f"Updated photo for {cname}",
        category="details",
        affected_contacts=[{"id": str(target.id), "name": cname}],
        field_changes=[{
            "contact_name": cname,
            "field": "photo",
            "old_value": old_photo,
            "new_value": new_photo,
        }],
    )
    return _serialize_contact_with_photo(target)


@app.delete("/contacts/{contact_id}")
async def delete_contact(contact_id: UUID):
    async with _get_sync_lock():
        deleted = sync_engine.delete_contacts([contact_id])
        await run_in_threadpool(sync_engine.save_state)
        return {"status": "deleted", "deleted_count": deleted}


@app.get("/trash")
async def get_trash():
    """List recently deleted contacts within the 90-day recovery window."""
    return sync_engine.list_trash()


@app.post("/trash/{contact_id}/restore", response_model=CanonicalContact)
async def restore_trash_contact(contact_id: str):
    """Restore a deleted contact from 90-day Trash back into the local hub."""
    async with _get_sync_lock():
        restored = sync_engine.restore_from_trash(contact_id)
        if restored is None:
            raise HTTPException(status_code=404, detail="Trashed contact not found")
        if restored.groups:
            valid_gids = {g.id for g in groups_db}
            restored.groups = [gid for gid in restored.groups if gid in valid_gids]
            restored_gset = set(restored.groups)
            for grp in groups_db:
                if grp.id in restored_gset and restored.id not in grp.members:
                    grp.members.append(restored.id)
        await run_in_threadpool(sync_engine.save_state)
        name = contact_display_name(restored)
        _record_activity("restore", f"Restored {name} from 90-day Trash", counts={"restored": 1})
        return restored


@app.delete("/trash/{contact_id}")
async def purge_trash_contact(contact_id: str):
    """Permanently remove a contact from local Trash."""
    async with _get_sync_lock():
        removed = sync_engine.purge_trash(contact_id)
        if removed == 0:
            raise HTTPException(status_code=404, detail="Trashed contact not found")
        await run_in_threadpool(sync_engine.save_state)
        return {"status": "purged", "removed_count": removed}


@app.delete("/trash")
async def empty_trash():
    """Permanently empty all items from local Trash."""
    async with _get_sync_lock():
        removed = sync_engine.purge_trash(None)
        await run_in_threadpool(sync_engine.save_state)
        return {"status": "emptied", "removed_count": removed}


@app.post("/contacts/bulk-delete")
async def bulk_delete_contacts(
    payload: BulkDeleteRequest,
    force: bool = Query(default=False),
):
    unique_ids = set(payload.contact_ids)
    _enforce_mass_delete_guard(len(unique_ids), force, "bulk delete")
    async with _get_sync_lock():
        if len(unique_ids) > MASS_DELETE_THRESHOLD and sync_engine.contacts:
            backup_entry = await run_in_threadpool(
                create_provider_snapshot, "unified", list(sync_engine.contacts), reason="manual"
            )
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

        deleted = sync_engine.delete_contacts(unique_ids)
        await run_in_threadpool(sync_engine.save_state)
        return {"status": "deleted", "deleted_count": deleted}


@app.post("/contacts/bulk-update")
async def bulk_update_contacts(payload: BulkUpdateRequest):
    unique_ids = set(payload.contact_ids)
    if not unique_ids:
        raise HTTPException(status_code=400, detail="contact_ids is required")

    has_field_change = (
        payload.company is not None
        or payload.title is not None
        or payload.profile is not None
        or payload.pinned is not None
        or payload.notes_mode != "keep"
        or bool(payload.add_group_ids)
        or bool(payload.remove_group_ids)
    )
    if not has_field_change:
        return {"status": "updated", "updated_count": 0}

    async with _get_sync_lock():
        if len(unique_ids) >= 2 and sync_engine.contacts:
            backup_entry = await run_in_threadpool(
                create_provider_snapshot, "unified", list(sync_engine.contacts), reason="manual"
            )
            _record_activity(
                "backup",
                f"Pre-bulk-edit backup saved ({backup_entry.filename})",
                counts={"contacts": len(sync_engine.contacts)},
                details={
                    "provider": backup_entry.provider,
                    "filename": backup_entry.filename,
                    "trigger": "bulk_update",
                },
            )

        valid_group_ids = {g.id for g in groups_db}
        add_gids = [gid for gid in payload.add_group_ids if gid in valid_group_ids]
        remove_gid_set = {gid for gid in payload.remove_group_ids if gid in valid_group_ids}
        now_ts = datetime.datetime.now(tz=datetime.timezone.utc).timestamp()

        updated_count = 0
        matched_ids: Set[UUID] = set()
        affected_contacts: List[Dict[str, str]] = []
        affected_contact_objs: List[CanonicalContact] = []

        for contact in sync_engine.contacts:
            if contact.id not in unique_ids:
                continue
            matched_ids.add(contact.id)
            changed = False

            if payload.company is not None:
                new_company = payload.company.strip() or None
                if contact.company != new_company:
                    contact.company = new_company
                    changed = True

            if payload.title is not None:
                new_title = payload.title.strip() or None
                if contact.title != new_title:
                    contact.title = new_title
                    changed = True

            if payload.profile is not None and contact.profile != payload.profile:
                contact.profile = payload.profile
                changed = True

            if payload.pinned is not None and contact.pinned != payload.pinned:
                contact.pinned = payload.pinned
                changed = True

            if payload.notes_mode == "clear":
                if contact.notes:
                    contact.notes = None
                    changed = True
            elif payload.notes_mode == "replace":
                new_notes = (payload.notes or "").strip() or None
                if contact.notes != new_notes:
                    contact.notes = new_notes
                    changed = True
            elif payload.notes_mode == "append":
                addition = (payload.notes or "").strip()
                if addition:
                    existing_notes = (contact.notes or "").strip()
                    contact.notes = f"{existing_notes}\n{addition}" if existing_notes else addition
                    changed = True

            if add_gids or remove_gid_set:
                current_groups = list(contact.groups or [])
                new_groups = [gid for gid in current_groups if gid not in remove_gid_set]
                for gid in add_gids:
                    if gid not in new_groups:
                        new_groups.append(gid)
                if new_groups != current_groups:
                    contact.groups = new_groups
                    changed = True

            if changed:
                contact.updated_at = now_ts
                contact.last_modified = now_ts
                updated_count += 1
                affected_contact_objs.append(contact)
                if len(affected_contacts) < 25:
                    affected_contacts.append({"id": str(contact.id), "name": contact_display_name(contact)})

        group_members_changed = False
        touched_groups: List[ContactGroup] = []
        if (add_gids or remove_gid_set) and matched_ids:
            add_gid_set = set(add_gids)
            for grp in groups_db:
                before_members = list(grp.members)
                if grp.id in add_gid_set:
                    existing_members = set(grp.members)
                    for cid in matched_ids:
                        if cid not in existing_members:
                            grp.members.append(cid)
                            existing_members.add(cid)
                if grp.id in remove_gid_set:
                    grp.members = [mid for mid in grp.members if mid not in matched_ids]
                if grp.members != before_members:
                    group_members_changed = True
                if grp.id in add_gid_set or grp.id in remove_gid_set:
                    touched_groups.append(grp)

        if updated_count > 0 or group_members_changed:
            await run_in_threadpool(sync_engine.save_state)
        if touched_groups:
            for grp in touched_groups:
                mset = set(grp.members)
                mcontacts = [c for c in sync_engine.contacts if c.id in mset]
                try:
                    await _sync_group_update_to_provider(
                        grp,
                        mcontacts,
                        remove_missing=grp.id in remove_gid_set,
                        affected_contacts=affected_contact_objs,
                    )
                except Exception:
                    pass
        if updated_count > 0:
            _record_activity(
                "details",
                f"Bulk edited {updated_count} {'contact' if updated_count == 1 else 'contacts'}",
                counts={"contacts": updated_count},
                details={"trigger": "bulk_update"},
            )
            log_event(
                "INFO",
                "unified",
                "edit",
                f"Bulk edited {updated_count} {'contact' if updated_count == 1 else 'contacts'}",
                category="details",
                affected_contacts=affected_contacts,
            )

        return {"status": "updated", "updated_count": updated_count}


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
        parsed_contacts = await run_in_threadpool(_parse_vcf_contacts, payload.content or "")
    else:
        parsed_contacts = await run_in_threadpool(_parse_csv_contacts, payload.content or "")

    async with _get_sync_lock():
        return await run_in_threadpool(
            _import_contacts_locked, parsed_contacts, filename, ext
        )


def _import_contacts_locked(
    parsed_contacts: List[CanonicalContact],
    filename: str,
    ext: str,
) -> Dict[str, int]:
    backup_entry = create_provider_snapshot("unified", list(sync_engine.contacts), reason="pre_import")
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
    existing_names_by_prefix: Dict[str, List[str]] = {}
    for existing in sync_engine.contacts:
        emails, phones, full_name = _contact_match_keys(existing)
        existing_emails.update(emails)
        existing_phones.update(phones)
        if full_name and full_name != "unknown":
            existing_names_by_prefix.setdefault(full_name[:2], []).append(full_name)

    groups_by_name_lower: Dict[str, ContactGroup] = {
        (g.name or "").strip().lower(): g
        for g in groups_db
        if (g.name or "").strip()
    }

    imported = 0
    skipped = 0
    for candidate in parsed_contacts:
        cand_emails, cand_phones, cand_name = _contact_match_keys(candidate)
        is_dup = bool(
            (cand_emails and cand_emails.intersection(existing_emails))
            or (cand_phones and cand_phones.intersection(existing_phones))
        )
        if not is_dup and cand_name and cand_name != "unknown":
            for ex_name in existing_names_by_prefix.get(cand_name[:2], ()):
                if deduplicator._jaro_winkler_similarity(cand_name, ex_name) > 0.9:
                    is_dup = True
                    break
        if is_dup:
            skipped += 1
            continue
        if ext == ".vcf" and candidate.raw_vcard:
            photo_bytes, _ = extract_vcard_photo(candidate.raw_vcard)
            if photo_bytes:
                try:
                    saved = save_contact_avatar_with_meta(candidate.id, photo_bytes)
                    candidate.avatar_url = saved["avatar_url"]
                    candidate.avatar_hash = saved["avatar_hash"]
                    candidate.avatar_width = saved["width"]
                    candidate.avatar_height = saved["height"]
                    candidate.avatar_source = "import"
                except Exception:
                    pass
        for raw_tag in candidate.tags or []:
            tag_name = str(raw_tag or "").strip()
            if not tag_name:
                continue
            tag_key = tag_name.lower()
            grp = groups_by_name_lower.get(tag_key)
            if grp is None:
                grp = ContactGroup(
                    name=tag_name,
                    origin="import",
                    provider="all",
                    members=[],
                )
                groups_db.append(grp)
                groups_by_name_lower[tag_key] = grp
            if candidate.id not in grp.members:
                grp.members.append(candidate.id)
            if grp.id not in candidate.groups:
                candidate.groups.append(grp.id)
        sync_engine.contacts.append(candidate)
        existing_emails.update(cand_emails)
        existing_phones.update(cand_phones)
        if cand_name and cand_name != "unknown":
            existing_names_by_prefix.setdefault(cand_name[:2], []).append(cand_name)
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
    if provider == "macos":
        if not MacOSContactsProvider.is_available():
            return False
        account = sync_engine.accounts.get("macos")
        return bool(account is None or account.enabled)
    if provider not in {"icloud", "google", "m365"}:
        return False
    account = sync_engine.accounts.get(provider)
    if not account or not account.enabled:
        return False
    return bool(sync_engine.get_credentials(provider))


def _extract_m365_remote_id(contact: CanonicalContact) -> Optional[str]:
    link = contact.links.get("m365")
    ref = (link.remote_id if link else None) or contact.source_accounts.get("m365")
    clean = str(ref or "").strip()
    return clean or None


async def _patch_m365_contact_categories(
    contacts: List[CanonicalContact],
    include_group: Optional[ContactGroup] = None,
    exclude_group_id: Optional[UUID] = None,
) -> None:
    adapter = sync_engine.adapters.get("m365")
    if adapter is None or not _is_provider_connected("m365"):
        return
    creds = await sync_engine.ensure_fresh_credentials("m365")
    token = await adapter._resolve_token(creds)  # type: ignore[attr-defined]
    effective_groups: List[ContactGroup] = [
        g for g in groups_db if exclude_group_id is None or g.id != exclude_group_id
    ]
    if include_group is not None and not any(g.id == include_group.id for g in effective_groups):
        effective_groups.append(include_group)

    seen_ids: Set[UUID] = set()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=15.0) as client:
        for contact in contacts:
            if contact.id in seen_ids:
                continue
            seen_ids.add(contact.id)
            remote_id = _extract_m365_remote_id(contact)
            if not remote_id:
                continue
            categories = canonical_groups_to_graph_categories(contact, groups=effective_groups)
            await client.patch(
                f"https://graph.microsoft.com/v1.0/me/contacts/{remote_id}",
                headers=headers,
                json={"categories": categories},
            )


async def _sync_m365_categories_into_groups() -> None:
    """Pull Microsoft Graph contact `categories` into unified `groups_db` (`provider='m365'`)."""
    adapter = sync_engine.adapters.get("m365")
    account = sync_engine.accounts.get("m365")
    if (
        adapter is None
        or not _is_provider_connected("m365")
        or (account is not None and account.sync_direction in ("push_only", "push"))
    ):
        return
    try:
        creds = await sync_engine.ensure_fresh_credentials("m365")
        token = await adapter._resolve_token(creds)  # type: ignore[attr-defined]
        by_remote: Dict[str, CanonicalContact] = {}
        for contact in sync_engine.contacts:
            remote_id = _extract_m365_remote_id(contact)
            if remote_id:
                by_remote[remote_id] = contact
        if not by_remote:
            return

        categories_by_contact: Dict[UUID, List[str]] = {}
        url: Optional[str] = "https://graph.microsoft.com/v1.0/me/contacts?$select=id,categories&$top=500"
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(timeout=15.0) as client:
            while url:
                resp = await client.get(url, headers=headers)
                if resp.status_code != 200:
                    break
                payload = resp.json()
                for item in payload.get("value") or []:
                    rid = str(item.get("id") or "").strip()
                    contact = by_remote.get(rid)
                    if contact is None:
                        continue
                    cats = [
                        c
                        for c in extract_graph_categories(item)
                        if not sync_engine.is_group_tombstoned("m365", c)
                    ]
                    categories_by_contact[contact.id] = cats
                    apply_graph_categories_to_contact(
                        contact,
                        categories=cats,
                        existing_groups=groups_db,
                    )
                url = payload.get("@odata.nextLink")

        m365_groups = [
            grp
            for grp in build_contact_groups_from_m365_categories(
                contacts=sync_engine.contacts,
                existing_groups=groups_db,
                categories_by_contact=categories_by_contact,
            )
            if not sync_engine.is_group_tombstoned("m365", grp.name)
        ]
        non_m365 = [g for g in groups_db if g.provider != "m365"]
        groups_db[:] = non_m365 + m365_groups
        _deduplicate_groups_by_name()
        sync_engine.save_state()
    except Exception:
        return


_SYNCABLE_GROUP_PROVIDERS = ("macos", "icloud", "google", "m365")


def _target_providers_for_group(group: ContactGroup) -> List[str]:
    provider = (group.provider or "all").strip().lower()
    if provider in _SYNCABLE_GROUP_PROVIDERS:
        return [provider] if _is_provider_connected(provider) else []
    if provider in ("all", "local", ""):
        return [p for p in _SYNCABLE_GROUP_PROVIDERS if _is_provider_connected(p)]
    return []


def _get_group_remote_id(group: ContactGroup, provider: str) -> Optional[str]:
    rid = (group.remote_ids or {}).get(provider)
    if rid:
        return str(rid).strip() or None
    if group.provider == provider and group.remote_id:
        return str(group.remote_id).strip() or None
    return None


def _set_group_remote_id(group: ContactGroup, provider: str, remote_id: Optional[str]) -> None:
    clean = str(remote_id or "").strip()
    if not clean:
        return
    if group.remote_ids is None:
        group.remote_ids = {}
    group.remote_ids[provider] = clean
    if group.provider == provider or not group.remote_id:
        group.remote_id = clean


def _extract_macos_member_remote_ids(member_contacts: List[CanonicalContact]) -> List[str]:
    remote_ids: List[str] = []
    seen: Set[str] = set()
    for contact in member_contacts:
        link = contact.links.get("macos")
        ref = (link.remote_id if link else None) or contact.source_accounts.get("macos")
        clean = str(ref or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            remote_ids.append(clean)
    return remote_ids


def _extract_google_member_resources(member_contacts: List[CanonicalContact]) -> List[str]:
    resources: List[str] = []
    seen: Set[str] = set()
    for contact in member_contacts:
        link = contact.links.get("google")
        ref = (link.remote_id if link else None) or contact.source_accounts.get("google")
        clean = str(ref or "").strip()
        if clean.startswith("people/") and clean not in seen:
            seen.add(clean)
            resources.append(clean)
    return resources


def _extract_icloud_member_contacts(member_contacts: List[CanonicalContact]) -> List[CanonicalContact]:
    linked: List[CanonicalContact] = []
    for contact in member_contacts:
        link = contact.links.get("icloud")
        ref = (link.remote_id if link else None) or contact.source_accounts.get("icloud")
        if str(ref or "").strip():
            linked.append(contact)
    return linked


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
    for contact in _extract_icloud_member_contacts(member_contacts):
        link = contact.links.get("icloud")
        remote_ref = (link.remote_id if link else None) or contact.source_accounts.get("icloud")
        if not remote_ref:
            continue
        tail = str(remote_ref).rstrip("/").split("/")[-1]
        if tail.lower().endswith(".vcf"):
            tail = tail[:-4]
        member_uid = tail or str(contact.id)
        lines.append(f"X-ADDRESSBOOKSERVER-MEMBER:urn:uuid:{member_uid}")
    lines.append("END:VCARD")
    return "\r\n".join(lines) + "\r\n"


async def _sync_group_create_to_single_provider(
    provider: str, group: ContactGroup, member_contacts: List[CanonicalContact]
) -> Optional[str]:
    if not _is_provider_connected(provider):
        return None
    creds = await sync_engine.ensure_fresh_credentials(provider)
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
                resource_name: Optional[str] = None
                if 200 <= resp.status_code < 300:
                    resource_name = resp.json().get("resourceName")
                elif resp.status_code == 409:
                    list_resp = await client.get(
                        "https://people.googleapis.com/v1/contactGroups",
                        headers=headers,
                        params={"pageSize": 1000},
                    )
                    if 200 <= list_resp.status_code < 300:
                        target_name = group.name.strip().lower()
                        for cg in list_resp.json().get("contactGroups") or []:
                            if str(cg.get("name") or "").strip().lower() == target_name:
                                resource_name = cg.get("resourceName")
                                break
                if not resource_name:
                    return None
                member_resources = _extract_google_member_resources(member_contacts)
                if member_resources:
                    await client.post(
                        f"https://people.googleapis.com/v1/{resource_name}/members:modify",
                        headers=headers,
                        json={"resourceNamesToAdd": member_resources},
                    )
                return str(resource_name)

        if provider == "m365":
            m365_members = [c for c in member_contacts if _extract_m365_remote_id(c)]
            if m365_members:
                await _patch_m365_contact_categories(m365_members, include_group=group)
            return group.name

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

        if provider == "macos":
            mac_provider = MacOSContactsProvider()
            created_id = await run_in_threadpool(mac_provider.save_group_sync, group.name, None)
            if created_id and member_contacts:
                member_remote_ids = _extract_macos_member_remote_ids(member_contacts)
                if member_remote_ids:
                    await run_in_threadpool(
                        mac_provider.sync_group_members_sync,
                        created_id,
                        member_remote_ids,
                        None,
                        False,
                    )
            return created_id
    except Exception as exc:
        log_event("WARN", provider, "group", f"Group create sync failed for '{group.name}': {exc}")
        return None
    return None


async def _sync_group_create_to_provider(
    group: ContactGroup, member_contacts: List[CanonicalContact]
) -> Optional[str]:
    first_remote_id: Optional[str] = None
    for provider in _target_providers_for_group(group):
        rid = await _sync_group_create_to_single_provider(provider, group, member_contacts)
        if rid:
            _set_group_remote_id(group, provider, rid)
            if first_remote_id is None:
                first_remote_id = rid
    return first_remote_id


async def _sync_group_update_to_single_provider(
    provider: str,
    group: ContactGroup,
    member_contacts: List[CanonicalContact],
    remove_missing: bool = True,
    affected_contacts: Optional[List[CanonicalContact]] = None,
) -> None:
    if not _is_provider_connected(provider):
        return
    remote_id = _get_group_remote_id(group, provider)
    if provider != "m365" and not remote_id:
        created_id = await _sync_group_create_to_single_provider(provider, group, member_contacts)
        if created_id:
            _set_group_remote_id(group, provider, created_id)
        return
    creds = await sync_engine.ensure_fresh_credentials(provider)
    try:
        if provider == "google" and remote_id:
            adapter = sync_engine.adapters.get("google")
            if adapter is None:
                return
            async with httpx.AsyncClient(timeout=10.0) as client:
                token = await adapter._resolve_token(client, creds)  # type: ignore[attr-defined]
                headers = {"Authorization": f"Bearer {token}"}
                get_resp = await client.get(
                    f"https://people.googleapis.com/v1/{remote_id}",
                    headers=headers,
                    params={"maxMembers": 1000},
                )
                if get_resp.status_code == 404:
                    created_id = await _sync_group_create_to_single_provider(
                        provider, group, member_contacts
                    )
                    if created_id:
                        _set_group_remote_id(group, provider, created_id)
                    return
                get_data = get_resp.json() if 200 <= get_resp.status_code < 300 else {}
                etag = get_data.get("etag")
                body: Dict[str, Any] = {"contactGroup": {"name": group.name}}
                if etag:
                    body["contactGroup"]["etag"] = etag
                await client.put(
                    f"https://people.googleapis.com/v1/{remote_id}",
                    headers=headers,
                    json=body,
                )
                desired = _extract_google_member_resources(member_contacts)
                desired_set = set(desired)
                existing_remote = set(get_data.get("memberResourceNames") or [])
                to_add = [r for r in desired if r not in existing_remote]
                to_remove: List[str] = []
                if remove_missing:
                    if affected_contacts is not None:
                        affected_google = set(_extract_google_member_resources(affected_contacts))
                        to_remove = [
                            r for r in (affected_google & existing_remote) if r not in desired_set
                        ]
                    else:
                        to_remove = [r for r in existing_remote if r not in desired_set]
                if to_add or to_remove:
                    mod_body: Dict[str, Any] = {}
                    if to_add:
                        mod_body["resourceNamesToAdd"] = to_add
                    if to_remove:
                        mod_body["resourceNamesToRemove"] = to_remove
                    await client.post(
                        f"https://people.googleapis.com/v1/{remote_id}/members:modify",
                        headers=headers,
                        json=mod_body,
                    )
        elif provider == "m365":
            _set_group_remote_id(group, "m365", group.name)
            targets = affected_contacts if affected_contacts is not None else member_contacts
            m365_targets = [c for c in targets if _extract_m365_remote_id(c)]
            if m365_targets:
                await _patch_m365_contact_categories(m365_targets, include_group=group)
        elif provider == "icloud" and remote_id:
            adapter = sync_engine.adapters.get("icloud")
            if adapter is None:
                return
            auth, _ = adapter._auth_and_base(creds)  # type: ignore[attr-defined]
            async with httpx.AsyncClient(auth=auth, timeout=10.0, follow_redirects=True) as client:
                vcard_body = _build_icloud_group_vcard(group, member_contacts)
                await client.put(
                    remote_id,
                    headers={"Content-Type": "text/vcard; charset=utf-8"},
                    content=vcard_body.encode("utf-8"),
                )
        elif provider == "macos" and remote_id:
            mac_provider = MacOSContactsProvider()
            member_remote_ids = _extract_macos_member_remote_ids(member_contacts)
            await run_in_threadpool(
                mac_provider.sync_group_members_sync,
                remote_id,
                member_remote_ids,
                group.name,
                remove_missing,
            )
    except Exception as exc:
        log_event("WARN", provider, "group", f"Group update sync failed for '{group.name}': {exc}")
        return


async def _sync_group_update_to_provider(
    group: ContactGroup,
    member_contacts: List[CanonicalContact],
    remove_missing: bool = True,
    affected_contacts: Optional[List[CanonicalContact]] = None,
) -> None:
    before_remote_ids = dict(group.remote_ids or {})
    before_remote_id = group.remote_id
    for provider in _target_providers_for_group(group):
        await _sync_group_update_to_single_provider(
            provider,
            group,
            member_contacts,
            remove_missing=remove_missing,
            affected_contacts=affected_contacts,
        )
    if group.remote_ids != before_remote_ids or group.remote_id != before_remote_id:
        sync_engine.save_state()


async def _sync_group_delete_to_single_provider(
    provider: str,
    group: ContactGroup,
    member_contacts: Optional[List[CanonicalContact]] = None,
) -> bool:
    if not _is_provider_connected(provider):
        return False
    remote_id = _get_group_remote_id(group, provider)
    if provider not in ("m365", "macos") and not remote_id:
        return False
    creds = await sync_engine.ensure_fresh_credentials(provider)
    try:
        if provider == "google" and remote_id:
            adapter = sync_engine.adapters.get("google")
            if adapter is None:
                return False
            async with httpx.AsyncClient(timeout=10.0) as client:
                token = await adapter._resolve_token(client, creds)  # type: ignore[attr-defined]
                resp = await client.delete(
                    f"https://people.googleapis.com/v1/{remote_id}",
                    params={"deleteContacts": "false"},
                    headers={"Authorization": f"Bearer {token}"},
                )
                return resp.status_code in (200, 204, 404)
        elif provider == "m365":
            targets = member_contacts if member_contacts is not None else [
                c for c in sync_engine.contacts
                if group.id in c.groups or c.id in group.members
            ]
            m365_targets = [c for c in targets if _extract_m365_remote_id(c)]
            if m365_targets:
                await _patch_m365_contact_categories(m365_targets, exclude_group_id=group.id)
            return True
        elif provider == "icloud" and remote_id:
            adapter = sync_engine.adapters.get("icloud")
            if adapter is None:
                return False
            auth, _ = adapter._auth_and_base(creds)  # type: ignore[attr-defined]
            async with httpx.AsyncClient(auth=auth, timeout=10.0, follow_redirects=True) as client:
                resp = await client.delete(remote_id)
                return resp.status_code in (200, 204, 404)
        elif provider == "macos":
            mac_provider = MacOSContactsProvider()
            return bool(
                await run_in_threadpool(
                    mac_provider.delete_group_sync,
                    remote_id or "",
                    None,
                    None,
                    group.name,
                )
            )
    except Exception as exc:
        log_event("WARN", provider, "group", f"Group delete sync failed for '{group.name}': {exc}")
        return False
    return False


async def _sync_group_delete_to_provider(
    group: ContactGroup,
    member_contacts: Optional[List[CanonicalContact]] = None,
) -> List[str]:
    target_providers = _target_providers_for_group(group)
    for prov in (group.remote_ids or {}).keys():
        if prov not in target_providers and _is_provider_connected(prov):
            target_providers.append(prov)
    if "macos" not in target_providers and _is_provider_connected("macos"):
        target_providers.append("macos")
    succeeded: List[str] = []
    for provider in target_providers:
        ok = await _sync_group_delete_to_single_provider(provider, group, member_contacts)
        if ok:
            succeeded.append(provider)
    return succeeded


def _deduplicate_groups_by_name(save_if_changed: bool = True) -> List[ContactGroup]:
    buckets: Dict[str, List[ContactGroup]] = {}
    order: List[str] = []
    for grp in groups_db:
        key = (grp.name or "").strip().lower() or str(grp.id)
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(grp)

    # Single-pass O(C) index of contact memberships per group ID
    contacts_by_gid: Dict[UUID, List[CanonicalContact]] = {}
    for contact in sync_engine.contacts:
        for gid in contact.groups or ():
            contacts_by_gid.setdefault(gid, []).append(contact)

    changed = False
    deduped: List[ContactGroup] = []
    for key in order:
        bucket = buckets[key]
        primary = next((g for g in bucket if g.provider == "all"), bucket[0])
        bucket_ids = {g.id for g in bucket}

        merged_remote_ids: Dict[str, str] = {}
        for grp in bucket:
            for prov, rid in (grp.remote_ids or {}).items():
                clean_rid = str(rid or "").strip()
                if prov and clean_rid:
                    merged_remote_ids.setdefault(prov, clean_rid)
            if grp.provider in _SYNCABLE_GROUP_PROVIDERS and grp.remote_id:
                clean_rid = str(grp.remote_id).strip()
                if clean_rid:
                    merged_remote_ids.setdefault(grp.provider, clean_rid)

        # Preserve origin precedence: sync > import > local
        origin_rank = {"sync": 2, "import": 1, "local": 0}
        winning_origin = max(bucket, key=lambda g: origin_rank.get(g.origin, 0)).origin

        seen_members: Set[UUID] = set()
        merged_members: List[UUID] = []
        for grp in bucket:
            for mid in grp.members:
                if mid not in seen_members:
                    seen_members.add(mid)
                    merged_members.append(mid)

        bucket_contacts: List[CanonicalContact] = []
        seen_cids: Set[UUID] = set()
        for gid in bucket_ids:
            for c in contacts_by_gid.get(gid, ()):
                if c.id not in seen_cids:
                    seen_cids.add(c.id)
                    bucket_contacts.append(c)

        for contact in bucket_contacts:
            if contact.id not in seen_members:
                seen_members.add(contact.id)
                merged_members.append(contact.id)
            if len(bucket) > 1:
                rebuilt: List[UUID] = []
                for gid in contact.groups:
                    mapped = primary.id if gid in bucket_ids else gid
                    if mapped not in rebuilt:
                        rebuilt.append(mapped)
                if rebuilt != contact.groups:
                    contact.groups = rebuilt
                    changed = True

        if len(bucket) > 1:
            changed = True
            if primary.provider != "all":
                primary.provider = "all"
        if primary.origin != winning_origin:
            primary.origin = winning_origin
            changed = True
        if merged_remote_ids != (primary.remote_ids or {}):
            primary.remote_ids = merged_remote_ids
            changed = True
        if merged_members != primary.members:
            primary.members = merged_members
            changed = True
        deduped.append(primary)

    if len(deduped) != len(groups_db):
        changed = True
    if changed:
        groups_db[:] = deduped
        if save_if_changed:
            sync_engine.save_state()
    return groups_db


class BulkTagRequest(BaseModel):
    contact_ids: List[str] = Field(default_factory=list)
    group_id: str


class AddGroupMembersRequest(BaseModel):
    contact_ids: Optional[List[str]] = None
    member_ids: Optional[List[str]] = None


async def _add_members_to_group(
    target_group: ContactGroup,
    raw_member_ids: List[str],
) -> Tuple[int, int]:
    incoming_uuids = _parse_member_uuids(raw_member_ids)
    incoming_set = set(incoming_uuids)

    existing_members: List[UUID] = []
    seen_members: Set[UUID] = set()
    for mid in target_group.members:
        if mid not in seen_members:
            seen_members.add(mid)
            existing_members.append(mid)

    for contact in sync_engine.contacts:
        if target_group.id in contact.groups and contact.id not in seen_members:
            seen_members.add(contact.id)
            existing_members.append(contact.id)

    matched_count = 0
    added_count = 0
    for contact in sync_engine.contacts:
        if contact.id in incoming_set:
            matched_count += 1
            if target_group.id not in contact.groups:
                contact.groups.append(target_group.id)
                added_count += 1
            if contact.id not in seen_members:
                seen_members.add(contact.id)
                existing_members.append(contact.id)

    for uid in incoming_uuids:
        if uid not in seen_members:
            seen_members.add(uid)
            existing_members.append(uid)

    target_group.members = existing_members
    sync_engine.save_state()

    member_set = set(target_group.members)
    matched_contacts = [c for c in sync_engine.contacts if c.id in member_set]
    await _sync_group_update_to_provider(target_group, matched_contacts, remove_missing=False)
    return matched_count, added_count


@app.get("/groups", response_model=List[ContactGroup])
async def get_groups():
    return _deduplicate_groups_by_name()


@app.post("/groups", response_model=ContactGroup)
async def create_group(payload: CreateGroupRequest):
    async with _get_sync_lock():
        name = (payload.name or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="Group name is required")

        member_uuids = _parse_member_uuids(payload.member_ids)
        new_group = ContactGroup(
            name=name,
            origin=payload.origin or "local",
            provider=payload.provider or "all",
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
        _deduplicate_groups_by_name(save_if_changed=False)
        await run_in_threadpool(sync_engine.save_state)
        name_key = name.lower()
        for group in groups_db:
            if group.id == new_group.id or (group.name or "").strip().lower() == name_key:
                return group
        return new_group


@app.put("/groups/{group_id}", response_model=ContactGroup)
async def update_group(group_id: UUID, payload: UpdateGroupRequest):
    async with _get_sync_lock():
        return await _update_group_locked(group_id, payload)


async def _update_group_locked(group_id: UUID, payload: UpdateGroupRequest) -> ContactGroup:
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

    next_provider = payload.provider or "all"
    if target_group.provider in _SYNCABLE_GROUP_PROVIDERS and target_group.remote_id:
        _set_group_remote_id(target_group, target_group.provider, target_group.remote_id)
    target_group.provider = next_provider

    previous_member_set = set(target_group.members)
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

    sync_engine.save_state()

    current_member_set = set(target_group.members)
    matched_contacts = [c for c in sync_engine.contacts if c.id in current_member_set]
    affected_ids = current_member_set | previous_member_set
    affected_contacts = [c for c in sync_engine.contacts if c.id in affected_ids]
    await _sync_group_update_to_provider(
        target_group,
        matched_contacts,
        remove_missing=True,
        affected_contacts=affected_contacts,
    )

    _deduplicate_groups_by_name()
    name_key = (target_group.name or "").strip().lower()
    for group in groups_db:
        if group.id == target_group.id or (group.name or "").strip().lower() == name_key:
            return group
    return target_group


@app.post("/groups/{group_id}/members", response_model=ContactGroup)
async def add_group_members(group_id: UUID, payload: AddGroupMembersRequest):
    async with _get_sync_lock():
        target_group: Optional[ContactGroup] = None
        for group in groups_db:
            if group.id == group_id:
                target_group = group
                break
        if target_group is None:
            raise HTTPException(status_code=404, detail="Group not found")

        raw_ids = payload.member_ids if payload.member_ids is not None else (payload.contact_ids or [])
        await _add_members_to_group(target_group, raw_ids)
        return target_group


@app.delete("/groups/{group_id}")
async def delete_group(group_id: UUID):
    async with _get_sync_lock():
        return await _delete_group_locked(group_id)


async def _delete_group_locked(group_id: UUID) -> Dict[str, Any]:
    target_index: Optional[int] = None
    for idx, group in enumerate(groups_db):
        if group.id == group_id:
            target_index = idx
            break
    if target_index is None:
        raise HTTPException(status_code=404, detail="Group not found")

    removed_group = groups_db.pop(target_index)
    tombstone = sync_engine.queue_group_deletion(removed_group)
    clean_group_name = (removed_group.name or "").strip()
    if clean_group_name:
        tombstone.name = clean_group_name

    group_id_str = str(group_id)
    former_members = [
        c for c in sync_engine.contacts
        if group_id in (c.groups or [])
        or any(str(gid) == group_id_str for gid in (c.groups or []))
        or c.id in (removed_group.members or [])
    ]
    cleared_contacts = 0
    for contact in sync_engine.contacts:
        before_groups = list(contact.groups or [])
        filtered_groups = [
            gid for gid in before_groups if gid != group_id and str(gid) != group_id_str
        ]
        if len(filtered_groups) != len(before_groups):
            contact.groups = filtered_groups
            cleared_contacts += 1
        raw_group_ids = getattr(contact, "group_ids", None)
        if isinstance(raw_group_ids, list):
            filtered_gids = [
                gid for gid in raw_group_ids if gid != group_id and str(gid) != group_id_str
            ]
            if len(filtered_gids) != len(raw_group_ids):
                setattr(contact, "group_ids", filtered_gids)

    deleted_providers = await _sync_group_delete_to_provider(
        removed_group, member_contacts=former_members
    )
    for prov in deleted_providers:
        sync_engine._clear_group_tombstone_provider(tombstone, prov)

    log_event(
        "INFO",
        "local",
        "group",
        f"Deleted local group '{tombstone.name}' (cleared from {cleared_contacts} contact(s), remote deleted: {deleted_providers or 'queued'})",
        details={
            "group_id": group_id_str,
            "name": tombstone.name,
            "remote_ids": dict(tombstone.remote_ids or {}),
            "deleted_providers": deleted_providers,
            "cleared_contacts": cleared_contacts,
        },
        category="sync",
    )
    sync_engine.save_state()
    return {
        "status": "deleted",
        "id": group_id_str,
        "name": tombstone.name,
        "tombstoned": True,
        "deleted_providers": deleted_providers,
        "cleared_contacts": cleared_contacts,
    }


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
async def bulk_tag(payload: BulkTagRequest):
    try:
        group_uuid = UUID(str(payload.group_id).strip())
    except Exception:
        raise HTTPException(status_code=400, detail=f"Invalid group UUID: {payload.group_id}")

    async with _get_sync_lock():
        target_group: Optional[ContactGroup] = None
        for group in groups_db:
            if group.id == group_uuid:
                target_group = group
                break
        if target_group is None:
            raise HTTPException(status_code=404, detail="Group not found")

        matched_count, added_count = await _add_members_to_group(target_group, payload.contact_ids)
        return {
            "status": "success",
            "count": matched_count,
            "added": added_count,
            "group": target_group,
        }


def _deterministic_cluster_id(contact_ids: List[UUID]) -> UUID:
    import uuid as _uuid

    key = ",".join(sorted(str(cid) for cid in contact_ids))
    return _uuid.uuid5(_uuid.NAMESPACE_OID, key)


class MergeDuplicatesRequest(BaseModel):
    cluster_id: Optional[str] = None
    contact_ids: Optional[List[UUID]] = None
    resolved_contact: Optional[CanonicalContact] = None


@app.get("/duplicates", response_model=List[DuplicateCluster])
async def get_duplicates():
    raw_clusters = await run_in_threadpool(
        deduplicator.find_duplicates, list(sync_engine.contacts)
    )
    return [
        DuplicateCluster(
            cluster_id=_deterministic_cluster_id(c["contacts"]),
            contacts=c["contacts"],
            confidence=c["confidence"],
            reason=c["reason"] or "Match detected",
        )
        for c in raw_clusters
    ]


@app.post("/duplicates/merge", response_model=CanonicalContact)
async def merge_duplicate_cluster(req: MergeDuplicatesRequest):
    async with _get_sync_lock():
        return await run_in_threadpool(_merge_duplicate_cluster_locked, req)


def _merge_duplicate_cluster_locked(req: MergeDuplicatesRequest) -> CanonicalContact:
    contact_map = {c.id: c for c in sync_engine.contacts}
    member_ids: List[UUID] = []
    if req.contact_ids:
        member_ids = [cid for cid in req.contact_ids if cid in contact_map]
    if len(member_ids) < 2 and req.cluster_id:
        for raw_cluster in deduplicator.find_duplicates(sync_engine.contacts):
            cid = _deterministic_cluster_id(raw_cluster["contacts"])
            if str(cid) == str(req.cluster_id):
                member_ids = [x for x in raw_cluster["contacts"] if x in contact_map]
                break
    if len(member_ids) < 2 and req.resolved_contact is not None:
        rid = req.resolved_contact.id
        if rid in contact_map:
            member_ids = [rid]
            for other in sync_engine.contacts:
                if other.id == rid:
                    continue
                if any(
                    prov in req.resolved_contact.source_accounts
                    and req.resolved_contact.source_accounts[prov] == remote_id
                    for prov, remote_id in other.source_accounts.items()
                ):
                    member_ids.append(other.id)

    if len(member_ids) < 2:
        raise HTTPException(
            status_code=404,
            detail="Duplicate cluster not found or has fewer than 2 contacts",
        )

    members = [contact_map[cid] for cid in member_ids]
    primary_id = req.resolved_contact.id if req.resolved_contact and req.resolved_contact.id in contact_map else members[0].id
    merged = deduplicator.merge_contacts(members, primary_id=primary_id)

    if req.resolved_contact is not None:
        # Preserve any user-edited fields while keeping the highest-resolution merged avatar.
        merged.first_name = req.resolved_contact.first_name or merged.first_name
        merged.last_name = req.resolved_contact.last_name
        if req.resolved_contact.nick_name is not None:
            merged.nick_name = req.resolved_contact.nick_name
        if req.resolved_contact.company is not None:
            merged.company = req.resolved_contact.company
        if req.resolved_contact.title is not None:
            merged.title = req.resolved_contact.title
        if req.resolved_contact.emails:
            merged.emails = req.resolved_contact.emails
        if req.resolved_contact.phones:
            merged.phones = req.resolved_contact.phones
        if req.resolved_contact.addresses:
            merged.addresses = req.resolved_contact.addresses
        if req.resolved_contact.tags:
            merged.tags = req.resolved_contact.tags
        if req.resolved_contact.groups:
            merged.groups = req.resolved_contact.groups
        if req.resolved_contact.notes is not None:
            merged.notes = req.resolved_contact.notes
        merged.pinned = req.resolved_contact.pinned or merged.pinned

    now_ts = datetime.datetime.now(tz=datetime.timezone.utc).timestamp()
    merged.updated_at = now_ts
    merged.last_modified = now_ts
    removed_ids = {m.id for m in members if m.id != merged.id}
    new_contacts: List[CanonicalContact] = []
    for c in sync_engine.contacts:
        if c.id == merged.id:
            new_contacts.append(merged)
        elif c.id not in removed_ids:
            new_contacts.append(c)
    sync_engine.contacts = new_contacts
    sync_engine.queue_duplicate_remote_deletions(
        merged, [m for m in members if m.id != merged.id]
    )
    sync_engine.save_state()

    merged_name = contact_display_name(merged)
    primary_before = contact_map[primary_id]
    merge_field_changes = compute_contact_field_changes(primary_before, merged)
    merged_from_names = [contact_display_name(m) for m in members if m.id != merged.id]
    if merged_from_names:
        merge_field_changes.insert(
            0,
            {
                "contact_name": merged_name,
                "field": "merged_records",
                "old_value": ", ".join(merged_from_names[:6]),
                "new_value": merged_name,
            },
        )
    merge_affected = [{"id": str(merged.id), "name": merged_name}]
    merge_provider = infer_contact_provider(merged)
    merge_summary = f"Merged {len(members)} duplicate contacts into {merged_name}".strip()
    log_event(
        "INFO",
        merge_provider,
        "merge",
        merge_summary,
        details={"primary_id": str(merged.id), "removed_count": len(removed_ids)},
        category="merge",
        affected_contacts=merge_affected,
        field_changes=merge_field_changes,
    )
    _record_activity(
        "merge",
        merge_summary,
        counts={"merged": len(members)},
        details={"primary_id": str(merged.id), "removed_ids": [str(x) for x in removed_ids]},
        category="merge",
        provider=merge_provider,
        affected_contacts=merge_affected,
        field_changes=merge_field_changes,
    )
    return merged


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
    merged = await merge_duplicate_cluster(MergeDuplicatesRequest(cluster_id=str(cluster_id)))
    return {"status": "merged", "cluster_id": str(cluster_id), "contact_id": str(merged.id)}


class ApplyHygieneFixRequest(BaseModel):
    contact_id: Optional[UUID] = None
    issue_type: Optional[str] = None
    fix_all: bool = False


@app.post("/duplicates/merge-exact")
async def merge_exact_duplicates():
    """Batch-merge all exact-match (confidence >= 1.0) duplicate clusters after taking a pre-merge backup."""
    async with _get_sync_lock():
        return await run_in_threadpool(_merge_exact_duplicates_locked)


def _merge_exact_duplicates_locked() -> Dict[str, Any]:
    exact_clusters = [
        c for c in deduplicator.find_duplicates(sync_engine.contacts)
        if float(c.get("confidence", 0.0)) >= 1.0 and len(c.get("contacts", [])) >= 2
    ]
    if not exact_clusters:
        return {"merged_clusters": 0, "removed_contacts": 0, "backup_filename": None}

    backup_entry = create_provider_snapshot("unified", sync_engine.contacts, reason="pre_merge")
    contact_map = {c.id: c for c in sync_engine.contacts}
    replacements: Dict[UUID, CanonicalContact] = {}
    removed_ids: set[UUID] = set()
    merged_clusters = 0
    now_ts = datetime.datetime.now(tz=datetime.timezone.utc).timestamp()

    for raw_cluster in exact_clusters:
        members = [contact_map[cid] for cid in raw_cluster["contacts"] if cid in contact_map and cid not in removed_ids]
        if len(members) < 2:
            continue
        merged = deduplicator.merge_contacts(members, primary_id=members[0].id)
        merged.updated_at = now_ts
        merged.last_modified = now_ts
        replacements[merged.id] = merged
        sync_engine.queue_duplicate_remote_deletions(
            merged, [m for m in members if m.id != merged.id]
        )
        for m in members:
            if m.id != merged.id:
                removed_ids.add(m.id)
        merged_clusters += 1

    if merged_clusters > 0:
        sync_engine.contacts = [
            replacements.get(c.id, c) for c in sync_engine.contacts if c.id not in removed_ids
        ]
        sync_engine.save_state()
        summary = f"Batch-merged {merged_clusters} exact duplicate cluster(s) ({len(removed_ids)} removed)"
        log_event(
            "INFO",
            "hub",
            "merge",
            summary,
            details={"merged_clusters": merged_clusters, "removed_contacts": len(removed_ids)},
            category="merge",
        )
        _record_activity(
            "merge",
            summary,
            counts={"merged_clusters": merged_clusters, "removed_contacts": len(removed_ids)},
            category="merge",
            provider="hub",
        )

    return {
        "merged_clusters": merged_clusters,
        "removed_contacts": len(removed_ids),
        "backup_filename": backup_entry.filename if backup_entry else None,
    }


@app.get("/duplicates/fixes")
async def get_hygiene_fixes():
    """Return single-contact hygiene issues (duplicate fields, unformatted phones, empty stubs)."""
    return await run_in_threadpool(deduplicator.find_hygiene_issues, list(sync_engine.contacts))


@app.post("/duplicates/fixes/apply")
async def apply_hygiene_fixes(req: ApplyHygieneFixRequest):
    """Apply one or all safe single-contact hygiene fixes."""
    async with _get_sync_lock():
        return await run_in_threadpool(_apply_hygiene_fixes_locked, req)


def _apply_hygiene_fixes_locked(req: ApplyHygieneFixRequest) -> Dict[str, int]:
    now_ts = datetime.datetime.now(tz=datetime.timezone.utc).timestamp()
    fixed_count = 0
    deleted_count = 0

    if req.fix_all:
        issues = deduplicator.find_hygiene_issues(sync_engine.contacts)
        issue_types_by_id: Dict[str, List[str]] = {}
        for item in issues:
            if item["issue_type"] in ("duplicate_fields", "unformatted_phones"):
                issue_types_by_id.setdefault(str(item["contact_id"]), []).append(item["issue_type"])

        updated_list: List[CanonicalContact] = []
        for c in sync_engine.contacts:
            types = issue_types_by_id.get(str(c.id), [])
            if not types:
                updated_list.append(c)
                continue
            cur = c
            any_changed = False
            for t in types:
                cur, ch = deduplicator.apply_hygiene_fix(cur, t)
                any_changed = any_changed or ch
            if any_changed:
                cur.updated_at = now_ts
                cur.last_modified = now_ts
                fixed_count += 1
            updated_list.append(cur)

        if fixed_count > 0:
            sync_engine.contacts = updated_list
            sync_engine.save_state()
    else:
        if not req.contact_id or not req.issue_type:
            raise HTTPException(status_code=400, detail="contact_id and issue_type are required")
        if req.issue_type == "empty_stub":
            deleted_count = sync_engine.delete_contacts([req.contact_id])
            if deleted_count == 0:
                raise HTTPException(status_code=404, detail="Contact not found")
            sync_engine.save_state()
        else:
            found = False
            new_contacts: List[CanonicalContact] = []
            for c in sync_engine.contacts:
                if c.id == req.contact_id:
                    found = True
                    cur, ch = deduplicator.apply_hygiene_fix(c, req.issue_type)
                    if ch:
                        cur.updated_at = now_ts
                        cur.last_modified = now_ts
                        fixed_count += 1
                    new_contacts.append(cur)
                else:
                    new_contacts.append(c)
            if not found:
                raise HTTPException(status_code=404, detail="Contact not found")
            if fixed_count > 0:
                sync_engine.contacts = new_contacts
                sync_engine.save_state()

    return {"fixed_count": fixed_count, "deleted_count": deleted_count}


def _get_macos_bridged_containers(request_if_needed: bool = False) -> List[BridgedContainer]:
    try:
        raw = inspect_macos_containers(request_if_needed=request_if_needed)
    except Exception:
        return []
    result: List[BridgedContainer] = []
    for item in raw:
        try:
            result.append(BridgedContainer.model_validate(item))
        except Exception:
            continue
    return result


_EMAIL_BACKFILL_ATTEMPTED: Set[str] = set()


async def _backfill_google_account_email(acc_id: str) -> None:
    """One-time background attempt to populate missing email on older Google tokens."""
    creds = sync_engine.get_credentials(acc_id)
    if not isinstance(creds, dict) or creds.get("email"):
        return
    token = creds.get("access_token")
    if not token:
        return
    try:
        from bridge.providers.google import _fetch_google_profile_email

        found_email = await run_in_threadpool(_fetch_google_profile_email, str(token))
        if found_email:
            updated_creds = dict(creds)
            updated_creds["email"] = found_email
            acc = sync_engine.accounts.get(acc_id)
            if acc is not None:
                new_name = acc.name
                if "(" not in (new_name or ""):
                    new_name = f"Google Contacts ({found_email})"
                sync_engine.upsert_account(
                    acc.model_copy(update={"name": new_name}),
                    credentials=updated_creds,
                )
                _save_credentials_store()
    except Exception:
        pass


@app.get("/accounts", response_model=List[AccountConfig])
async def get_accounts():
    accounts = sync_engine.list_accounts()
    enriched: List[AccountConfig] = []
    for acc in accounts:
        creds = sync_engine.get_credentials(acc.id)
        if (
            acc.type == "google"
            and isinstance(creds, dict)
            and not creds.get("email")
            and creds.get("access_token")
            and acc.id not in _EMAIL_BACKFILL_ATTEMPTED
        ):
            _EMAIL_BACKFILL_ATTEMPTED.add(acc.id)
            asyncio.create_task(_backfill_google_account_email(acc.id))
        acc_status, has_creds, is_expired = compute_account_health(acc, creds, _is_token_expired)
        updates: Dict[str, Any] = {
            "status": acc_status,
            "paused": acc_status == "paused",
            "credentials_present": has_creds,
            "credentials_expired": is_expired,
        }
        if acc_status == "paused":
            updates["last_error"] = None
        if acc.type in {"google", "m365", "icloud"} and "(" not in (acc.name or ""):
            ident = str(
                (creds.get("email") or creds.get("apple_id") or creds.get("username") or "")
                if isinstance(creds, dict)
                else ""
            ).strip()
            if ident:
                updates["name"] = f"{acc.name} ({ident})"
            elif ":" in acc.id:
                suffix = acc.id.split(":", 1)[1]
                updates["name"] = f"{acc.name} (Account {suffix})"
        if acc.type == "macos":
            updates["bridged_containers"] = await run_in_threadpool(_get_macos_bridged_containers, False)
            updates["credentials"] = {
                "skip_providers": list(creds.get("skip_providers") or [])
                if isinstance(creds, dict)
                else []
            }
        enriched.append(acc.model_copy(update=updates))
    return enriched


MAX_ACCOUNTS_PER_PROVIDER = 5


def _provider_from_account_id(account_id: str) -> str:
    raw = str(account_id or "").strip().lower()
    return raw.split(":", 1)[0] if ":" in raw else raw


def _find_matching_account_id_by_identity(
    provider_key: str, email_or_user: Optional[str]
) -> Optional[str]:
    pkey = str(provider_key or "").strip().lower()
    ident = str(email_or_user or "").strip().lower()
    if not ident:
        return None
    for acc in sync_engine.accounts.values():
        if acc.type.lower() != pkey:
            continue
        creds = sync_engine.get_credentials(acc.id) or {}
        acc_ident = str(
            creds.get("email") or creds.get("apple_id") or creds.get("username") or ""
        ).strip().lower()
        if acc_ident == ident or acc.id.lower() == f"{pkey}:{ident}":
            return acc.id
    return None


def _resolve_account_id(
    provider_key: str,
    email_or_user: Optional[str] = None,
    explicit_id: Optional[str] = None,
    add_new: bool = False,
) -> str:
    """Resolve a unique AccountConfig.id for single or multi-account cloud setups (soft cap 5 per provider)."""
    pkey = str(provider_key or "").strip().lower()
    if pkey == "macos":
        return "macos"

    existing_match = _find_matching_account_id_by_identity(pkey, email_or_user)
    if add_new and existing_match:
        raise HTTPException(
            status_code=400,
            detail=f"{email_or_user} is already connected under {pkey}.",
        )

    if explicit_id:
        clean_id = str(explicit_id).strip().lower()
        if clean_id == pkey or clean_id.startswith(f"{pkey}:"):
            if existing_match and existing_match != clean_id:
                raise HTTPException(
                    status_code=400,
                    detail=f"{email_or_user} is already connected as another {pkey} account.",
                )
            return clean_id

    if existing_match:
        return existing_match

    ident = str(email_or_user or "").strip().lower()
    same_type = [a for a in sync_engine.accounts.values() if a.type.lower() == pkey]

    if not same_type:
        return pkey

    if len(same_type) >= MAX_ACCOUNTS_PER_PROVIDER:
        raise HTTPException(
            status_code=400,
            detail=f"Soft limit of {MAX_ACCOUNTS_PER_PROVIDER} {pkey} accounts reached.",
        )

    base = f"{pkey}:{ident}" if ident else f"{pkey}:{len(same_type) + 1}"
    candidate = base
    suffix = 2
    while candidate in sync_engine.accounts:
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate


@app.post("/accounts/oauth/{provider}", response_model=AccountConfig)
async def oauth_connect_account(provider: str, payload: Dict[str, Any] = Body(default={})):
    """Trigger interactive browser OAuth 2.0 loopback flow for google or m365 and connect the account."""
    provider_key = provider.lower()
    if provider_key not in {"google", "m365"}:
        raise HTTPException(
            status_code=400,
            detail=f"Browser OAuth is only supported for google and m365, not: {provider}",
        )

    explicit_id = payload.get("account_id")
    add_new = bool(payload.get("add_new"))
    if add_new:
        same_type = [a for a in sync_engine.accounts.values() if a.type.lower() == provider_key]
        if len(same_type) >= MAX_ACCOUNTS_PER_PROVIDER:
            raise HTTPException(
                status_code=400,
                detail=f"Soft limit of {MAX_ACCOUNTS_PER_PROVIDER} {provider_key} accounts reached.",
            )

    lookup_id = str(explicit_id).strip().lower() if explicit_id else provider_key
    raw_saved = dict(sync_engine.get_credentials(lookup_id)) if not add_new else {}
    saved_creds: Dict[str, Any] = {}
    if add_new:
        base_creds = sync_engine.get_credentials(provider_key) or {}
        for k in ("client_id", "client_secret", "tenant_id"):
            if base_creds.get(k):
                saved_creds[k] = base_creds[k]
    else:
        saved_creds = raw_saved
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
            if oauth_result.get("client_secret"):
                creds["client_secret"] = oauth_result["client_secret"]
            creds.update(
                {
                    "auth_method": "oauth_browser",
                    "access_token": oauth_result.get("access_token"),
                    "refresh_token": oauth_result.get("refresh_token") or saved_creds.get("refresh_token"),
                    "token_uri": oauth_result.get("token_uri") or "https://oauth2.googleapis.com/token",
                    "client_id": oauth_result.get("client_id") or merged_input.get("client_id"),
                    "token_path": oauth_result.get("token_path"),
                    "scopes": oauth_result.get("scopes"),
                    "expiry": oauth_result.get("expiry"),
                    "expires_at": oauth_result.get("expires_at"),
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
            if merged_input.get("client_secret"):
                creds["client_secret"] = merged_input["client_secret"]
            creds.update(
                {
                    "auth_method": "oauth_browser",
                    "access_token": oauth_result.get("access_token"),
                    "refresh_token": oauth_result.get("refresh_token") or saved_creds.get("refresh_token"),
                    "client_id": oauth_result.get("client_id") or merged_input.get("client_id"),
                    "tenant_id": oauth_result.get("tenant_id") or merged_input.get("tenant_id") or "common",
                    "cache_path": oauth_result.get("cache_path"),
                    "scopes": oauth_result.get("scopes"),
                    "expiry": oauth_result.get("expiry"),
                    "expires_at": oauth_result.get("expires_at"),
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

    email = oauth_result.get("email")
    target_id = _resolve_account_id(
        provider_key,
        email_or_user=email,
        explicit_id=explicit_id,
        add_new=add_new,
    )
    existing = sync_engine.accounts.get(target_id)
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

    initial_stats = dict(existing.stats) if existing and existing.stats else {"pulled": 0, "pushed": 0, "conflicts": 0}
    access_tok = str(creds.get("access_token") or "")
    if access_tok:
        remote_total = (
            await fetch_google_remote_count(access_tok)
            if provider_key == "google"
            else await fetch_m365_remote_count(access_tok)
        )
        if remote_total is not None:
            initial_stats["remote_total"] = remote_total

    account = AccountConfig(
        id=target_id,
        name=account_name,
        type=provider_key,
        credentials={},
        enabled=True,
        sync_direction=sync_direction,
        auto_sync_minutes=auto_sync_minutes,
        last_error=None,
        stats=initial_stats,
    )
    connected = sync_engine.upsert_account(account, credentials=creds)
    _save_credentials_store()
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
    loop = asyncio.get_running_loop()

    async def _apply_oauth_tokens(creds: Dict[str, Any]) -> None:
        async with _get_sync_lock():
            target_id = _resolve_account_id(
                provider_key,
                email_or_user=creds.get("email"),
                explicit_id=payload.get("account_id"),
                add_new=bool(payload.get("add_new")),
            )
            existing = sync_engine.accounts.get(target_id)
            merged_creds = dict(sync_engine.get_credentials(target_id))
            merged_creds.update(creds)
            resolved_name = (
                existing.name
                if existing
                else (f"{display_name} ({creds['email']})" if creds.get("email") else display_name)
            )
            account = AccountConfig(
                id=target_id,
                name=resolved_name,
                type=provider_key,
                credentials={},
                enabled=True,
                sync_direction=existing.sync_direction if existing else sync_direction,
                auto_sync_minutes=existing.auto_sync_minutes if existing else auto_sync_minutes,
                last_error=None,
                stats=existing.stats if existing else {"pulled": 0, "pushed": 0, "conflicts": 0},
            )
            sync_engine.upsert_account(account, credentials=merged_creds)
            _record_activity("sync", f"Connected {display_name} via browser OAuth", details={"provider": provider_key})
            log_event(
                "INFO",
                provider_key,
                "oauth",
                f"Completed browser OAuth sign-in for {provider_key}",
            )

    def _on_tokens(creds: Dict[str, Any]) -> None:
        fut = asyncio.run_coroutine_threadsafe(_apply_oauth_tokens(creds), loop)
        fut.result(timeout=15.0)

    log_event("INFO", provider_key, "oauth", f"Started browser OAuth flow for {provider_key}")
    saved_creds = {} if payload.get("add_new") else sync_engine.get_credentials(provider_key)
    return start_loopback_oauth(
        provider=provider_key,
        payload=payload,
        saved_creds=saved_creds,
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
    account_id = provider.lower()
    provider_key = _provider_from_account_id(account_id)
    if provider_key not in {"macos", "icloud", "google", "m365"}:
        raise HTTPException(status_code=400, detail=f"Unsupported provider: {provider}")

    if provider_key == "macos":
        def _test_macos_sync() -> Dict[str, Any]:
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

        return await run_in_threadpool(_test_macos_sync)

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
        if merged_config.get("refresh_token") and not config.get("access_token"):
            try:
                refreshed = await sync_engine.ensure_fresh_credentials("google")
                if refreshed:
                    merged_config.update(refreshed)
            except Exception:
                pass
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
    if (
        merged_config.get("refresh_token") or merged_config.get("cache_path")
    ) and not config.get("access_token"):
        try:
            refreshed = await sync_engine.ensure_fresh_credentials("m365")
            if refreshed:
                merged_config.update(refreshed)
        except Exception:
            pass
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
            token_resp = await run_in_threadpool(
                msal_app.acquire_token_for_client,
                scopes=["https://graph.microsoft.com/.default"],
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


async def _trigger_initial_pull_reconcile(provider_key: str) -> None:
    """Run a pull-only reconcile when a provider is newly activated or unpaused."""
    global _is_syncing
    sync_lock = _get_sync_lock()
    if _is_syncing or sync_lock.locked():
        return
    async with sync_lock:
        if _is_syncing:
            return
        _is_syncing = True
        try:
            await sync_engine.sync(
                provider_filter=provider_key,
                pull_only_reconcile=True,
            )
            log_event(
                "INFO",
                provider_key,
                "sync_complete",
                f"Completed automatic initial pull-only reconcile for '{provider_key}'",
                category="sync",
            )
        except Exception as exc:
            log_event(
                "WARN",
                provider_key,
                "pull",
                f"Automatic initial pull-only reconcile failed for '{provider_key}': {exc}",
                category="sync",
            )
        finally:
            _is_syncing = False


@app.post("/accounts/{provider}", response_model=AccountConfig)
async def add_account(provider: str, config: Dict[str, Any] = Body(default={})):
    reconcile_target_id: Optional[str] = None
    async with _get_sync_lock():
        saved, reconcile_target_id = await run_in_threadpool(_add_account_locked, provider, config)
    if reconcile_target_id:
        asyncio.create_task(_trigger_initial_pull_reconcile(reconcile_target_id))
    return saved


def _add_account_locked(provider: str, config: Dict[str, Any]) -> Tuple[AccountConfig, Optional[str]]:
    raw_id = provider.lower()
    provider_key = _provider_from_account_id(raw_id)
    if provider_key not in {"macos", "icloud", "google", "m365"}:
        raise HTTPException(status_code=400, detail=f"Unsupported provider: {provider}")
    target_id = raw_id
    if raw_id == provider_key and provider_key == "icloud":
        raw_creds = config.get("credentials") if isinstance(config.get("credentials"), dict) else config
        apple_ident = raw_creds.get("apple_id") or raw_creds.get("username") if isinstance(raw_creds, dict) else None
        if apple_ident or config.get("add_new"):
            target_id = _resolve_account_id(
                "icloud",
                email_or_user=apple_ident,
                explicit_id=config.get("account_id"),
                add_new=bool(config.get("add_new")),
            )
    prev_acc = sync_engine.accounts.get(target_id)
    was_active = bool(prev_acc and prev_acc.enabled and not prev_acc.paused)

    sync_direction = config.get("sync_direction", "two_way")
    if "paused" in config and config["paused"] is not None:
        enabled = not bool(config["paused"])
    else:
        enabled = bool(config.get("enabled", True))
    paused_flag = not enabled

    auto_sync_minutes = config.get("auto_sync_minutes", 15)
    push_icloud_contacts = bool(config.get("push_icloud_contacts", False))
    existing_acct = sync_engine.accounts.get(target_id)
    raw_prof = str(config.get("account_profile") or (existing_acct.account_profile if existing_acct else "all")).strip().lower()
    account_profile = raw_prof if raw_prof in ("all", "work", "personal") else "all"
    raw_scoped = config.get("scoped_groups")
    if isinstance(raw_scoped, list):
        scoped_groups = [str(g).strip() for g in raw_scoped if str(g).strip()]
    elif existing_acct is not None:
        scoped_groups = list(existing_acct.scoped_groups or [])
    else:
        scoped_groups = []
    default_name = "macOS Contacts" if provider_key == "macos" else provider_key
    name = config.get("name", default_name)
    last_error = None if not enabled else config.get("last_error")
    stats = config.get("stats") or {"pulled": 0, "pushed": 0, "conflicts": 0}
    bridged_containers: List[BridgedContainer] = []

    if provider_key == "macos":
        mac_provider = MacOSContactsProvider()
        ok, msg = mac_provider.ensure_access(request_if_needed=True)
        if not ok:
            last_error = msg
        else:
            try:
                containers = mac_provider.inspect_containers(request_if_needed=True)
                bridged_containers = [BridgedContainer.model_validate(c) for c in containers]
                container_names = list(dict.fromkeys(c["name"] for c in containers))
                if container_names and name == "macOS Contacts":
                    name = f"macOS Contacts ({', '.join(container_names)})"
                for grp in mac_provider.list_groups_sync():
                    if not any(_get_group_remote_id(g, "macos") == grp.remote_id for g in groups_db):
                        groups_db.append(grp)
                _deduplicate_groups_by_name()
            except Exception as exc:
                last_error = str(exc)
        credentials: Dict[str, Any] = {}
        if config.get("container_id"):
            credentials["container_id"] = str(config["container_id"])
        raw_skip = (
            config.get("skip_providers")
            if isinstance(config.get("skip_providers"), list)
            else (
                config.get("credentials", {}).get("skip_providers")
                if isinstance(config.get("credentials"), dict)
                and isinstance(config["credentials"].get("skip_providers"), list)
                else None
            )
        )
        if raw_skip is not None:
            credentials["skip_providers"] = sorted(
                {str(p).strip().lower() for p in raw_skip if str(p).strip()}
            )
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
        id=target_id,
        name=name,
        type=provider_key,
        credentials={},
        enabled=enabled,
        paused=paused_flag,
        sync_direction=sync_direction,
        auto_sync_minutes=auto_sync_minutes,
        push_icloud_contacts=push_icloud_contacts,
        account_profile=account_profile,
        scoped_groups=scoped_groups,
        last_error=last_error,
        status="paused" if paused_flag else None,
        stats=stats,
        bridged_containers=bridged_containers,
    )
    reconcile_id: Optional[str] = None
    should_disconnect = bool(config.get("disconnect") or config.get("clear_credentials"))
    if should_disconnect:
        sync_engine.remove_credentials(target_id, persist=False)
        saved = sync_engine.upsert_account(new_account, credentials={})
        _save_credentials_store()
    else:
        merged_credentials = dict(sync_engine.get_credentials(target_id))
        if credentials:
            merged_credentials.update(credentials)
        if (
            enabled
            and provider_key in {"google", "m365"}
            and not merged_credentials.get("access_token")
            and not merged_credentials.get("refresh_token")
        ):
            raise HTTPException(
                status_code=400,
                detail=f"Please click Sign in with Browser or provide OAuth token credentials for {provider_key}.",
            )
        saved = sync_engine.upsert_account(new_account, credentials=merged_credentials)
        if enabled and provider_key in _APPLE_MUTUALLY_EXCLUSIVE_PAIRS:
            _enforce_apple_mutual_exclusion(provider_key)
        reconcile_id = (
            target_id
            if (enabled and not was_active and sync_direction not in ("push", "push_only"))
            else None
        )
    if provider_key == "macos":
        saved_creds = sync_engine.get_credentials(provider_key)
        return (
            saved.model_copy(
                update={
                    "bridged_containers": bridged_containers,
                    "credentials": {
                        "skip_providers": list(saved_creds.get("skip_providers") or [])
                        if isinstance(saved_creds, dict)
                        else []
                    },
                }
            ),
            reconcile_id,
        )
    return saved, reconcile_id if not should_disconnect else None


@app.delete("/accounts/{provider}")
async def disconnect_account(provider: str):
    target_id = provider.lower()
    provider_key = _provider_from_account_id(target_id)
    if provider_key not in {"macos", "icloud", "google", "m365"}:
        raise HTTPException(status_code=400, detail=f"Unsupported provider: {provider}")
    async with _get_sync_lock():
        sync_engine.remove_credentials(target_id, persist=False)
        if target_id in sync_engine.accounts:
            sync_engine.accounts.pop(target_id, None)
            await run_in_threadpool(sync_engine.save_state)
        _save_credentials_store()
        log_event("INFO", provider_key, "account", f"Disconnected {target_id} account and cleared credentials")
        return {"status": "disconnected", "provider": provider_key, "account_id": target_id}


@app.get("/sync/status")
@app.get("/api/sync/status")
async def get_sync_status():
    summary = sync_engine.compute_pending_changes()
    return {
        "status": "syncing" if _is_syncing else "idle",
        "is_syncing": bool(_is_syncing),
        "pending_changes": summary["pending_changes"],
        "unsynced_contacts": summary["unsynced_contacts"],
        "pending_deleted_contacts": summary["pending_deleted_contacts"],
        "pending_deleted_groups": summary["pending_deleted_groups"],
        "active_push_providers": summary["active_push_providers"],
        "last_synced": summary["last_synced"],
    }


@app.get("/sync/background")
async def get_background_sync():
    return {
        "enabled": _background_sync_enabled,
        "due_accounts": [a.id for a in _due_background_accounts()],
    }


@app.post("/sync/background")
async def set_background_sync(payload: Dict[str, Any] = Body(default={})):
    global _background_sync_enabled
    _background_sync_enabled = bool(payload.get("enabled", True))
    return {"enabled": _background_sync_enabled}


@app.get("/sync/pending")
@app.get("/api/sync/pending")
async def get_sync_pending():
    return sync_engine.compute_pending_details()


@app.post("/sync")
async def run_sync(
    force: bool = Query(default=False),
    planned_deletions: int = Query(default=0),
    provider: Optional[str] = Query(default=None),
    body: Optional[SyncRequest] = Body(default=None),
):
    global _is_syncing
    sync_lock = _get_sync_lock()
    if _is_syncing or sync_lock.locked():
        raise HTTPException(status_code=409, detail="Sync already in progress")

    async with sync_lock:
        if _is_syncing:
            raise HTTPException(status_code=409, detail="Sync already in progress")
        _is_syncing = True
        try:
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
                    manual=True,
                )
            except MassDeletionBlockedError as exc:
                raise HTTPException(status_code=409, detail=str(exc))

            if effective_provider in (None, "m365") and _is_provider_connected("m365"):
                await _sync_m365_categories_into_groups()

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
        finally:
            _is_syncing = False


@app.get("/activity", response_model=List[ActivityEvent])
async def get_activity():
    return activity_log[:MAX_ACTIVITY_EVENTS]


@app.get("/logs")
async def get_sync_logs(
    limit: int = Query(default=100, ge=1, le=200),
    level: Optional[str] = Query(default=None),
    provider: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
):
    return get_logs(limit=limit, level=level, provider=provider, category=category)


@app.get("/backups", response_model=List[BackupEntry])
async def get_backups(provider: Optional[str] = Query(default=None)):
    try:
        return await run_in_threadpool(list_provider_backups, provider=provider)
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
    async with _get_sync_lock():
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


class ParseRawRequest(BaseModel):
    raw_text: str


@app.post("/contacts/parse-raw")
async def parse_raw_contact(payload: ParseRawRequest):
    return await parse_text(payload.raw_text)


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


_FRONTEND_DIR = os.environ.get("CONTACTSCRAFT_FRONTEND_DIR", "").strip()
if _FRONTEND_DIR and os.path.isfile(os.path.join(_FRONTEND_DIR, "index.html")):
    from fastapi.staticfiles import StaticFiles

    app.mount("/", StaticFiles(directory=_FRONTEND_DIR, html=True), name="frontend")
