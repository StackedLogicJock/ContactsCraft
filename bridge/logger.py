import collections
import datetime
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import threading
from typing import Any, Deque, Dict, List, Optional

from bridge.audit_helpers import sanitize_affected_contacts, sanitize_field_changes

STATE_DIR = os.environ.get("CONTACTSCRAFT_STATE_DIR") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), ".state"
)
LOG_FILE_PATH = os.path.join(STATE_DIR, "sync.log")
MAX_LOG_BYTES = 2 * 1024 * 1024  # 2 MB
BACKUP_COUNT = 3
RING_BUFFER_SIZE = 200

VALID_LEVELS = ("INFO", "WARN", "ERROR")
VALID_PROVIDERS = ("icloud", "google", "m365", "macos", "local", "system")
VALID_CATEGORIES = ("sync", "merge", "details", "backup")
VALID_ACTIONS = (
    "sync_start",
    "sync_complete",
    "pull",
    "push",
    "conflict",
    "backup",
    "restore",
    "oauth",
    "merge",
    "edit",
    "photo",
    "details",
)

_SECRET_FIELDS = (
    "password", "passwd", "pwd", "secret", "token",
    "authorization", "cookie", "api_key", "apikey", "credential",
)
_PII_FIELDS = (
    "email", "phone", "mobile", "address", "street", "notes", "raw_vcard",
)

_REDACTION_PATTERNS = (
    (
        re.compile(r"(?i)(authorization\s*[:=]\s*['\"]?)(bearer|basic|digest|token)\s+[^\s,'\"};]+"),
        r"\1\2 [REDACTED]",
    ),
    (re.compile(r"(?i)(authorization\s*[:=]\s*['\"]?)[^\s,'\"};]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9\-._~+/=]{8,}"), r"\1 [REDACTED]"),
    (re.compile(r"(https?://)([^:@/\s]+):([^@/\s]+)@"), r"\1[REDACTED]:[REDACTED]@"),
    (
        re.compile(
            r"(?i)(['\"]?(?:app_password|password|passwd|client_secret|access_token|"
            r"refresh_token|id_token|oauth_token|token|secret|api_key|authorization)"
            r"['\"]?\s*[:=]\s*['\"]?)([^'\"\s,&}]+)"
        ),
        r"\1[REDACTED]",
    ),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bya29\.[A-Za-z0-9._-]{12,}\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"\b[a-z]{4}-[a-z]{4}-[a-z]{4}-[a-z]{4}\b"), "[REDACTED_PASSWORD]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
)

_buffer_lock = threading.Lock()
_ring_buffer: Deque[Dict[str, Any]] = collections.deque(maxlen=RING_BUFFER_SIZE)


def redact_text(text: Any) -> str:
    """Strip passwords, Authorization headers, OAuth tokens, and email PII from text."""
    cleaned = str(text if text is not None else "")
    for pattern, replacement in _REDACTION_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def redact_value(value: Any, key_hint: str = "") -> Any:
    """Recursively redact sensitive fields and freeform secret strings."""
    lowered_key = (key_hint or "").lower()
    if any(tok in lowered_key for tok in _SECRET_FIELDS):
        return "[REDACTED]"
    if any(tok in lowered_key for tok in _PII_FIELDS):
        return "[REDACTED_PII]"
    if isinstance(value, dict):
        return {str(k): redact_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_value(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def _normalize_level(level: str) -> str:
    upper = (level or "INFO").strip().upper()
    if upper == "WARNING":
        return "WARN"
    return upper if upper in VALID_LEVELS else "INFO"


def _normalize_provider(provider: Optional[str]) -> str:
    norm = (provider or "system").strip().lower()
    return norm if norm in VALID_PROVIDERS else "system"


def _normalize_action(action: Optional[str]) -> str:
    norm = (action or "sync_complete").strip().lower()
    return norm if norm in VALID_ACTIONS else (norm or "sync_complete")


def _build_file_logger() -> logging.Logger:
    os.makedirs(STATE_DIR, exist_ok=True)
    logger = logging.getLogger("contactscraft.audit")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    target_abs = os.path.abspath(LOG_FILE_PATH)
    has_handler = any(
        isinstance(h, RotatingFileHandler)
        and os.path.abspath(getattr(h, "baseFilename", "")) == target_abs
        for h in logger.handlers
    )
    if not has_handler:
        handler = RotatingFileHandler(
            LOG_FILE_PATH,
            maxBytes=MAX_LOG_BYTES,
            backupCount=BACKUP_COUNT,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    return logger


def _seed_ring_buffer_from_disk() -> None:
    if not os.path.isfile(LOG_FILE_PATH):
        return
    try:
        with open(LOG_FILE_PATH, "r", encoding="utf-8", errors="replace") as f:
            tail_lines = collections.deque(f, maxlen=RING_BUFFER_SIZE)
        with _buffer_lock:
            for raw_line in tail_lines:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    parsed = json.loads(line)
                    if isinstance(parsed, dict) and "message" in parsed:
                        _ring_buffer.append(parsed)
                except Exception:
                    continue
    except OSError:
        pass


_audit_logger = _build_file_logger()
_seed_ring_buffer_from_disk()


def _infer_category(action: str, category: Optional[str] = None) -> str:
    if category:
        norm = category.strip().lower()
        if norm in VALID_CATEGORIES:
            return norm
    act = (action or "").strip().lower()
    if act == "merge":
        return "merge"
    if act in {"backup", "restore"}:
        return "backup"
    if act in {"edit", "photo", "avatar", "details", "create", "delete", "group"}:
        return "details"
    return "sync"


def log_event(
    level: str,
    provider: str,
    action: str,
    message: str,
    details: Optional[Dict[str, Any]] = None,
    category: Optional[str] = None,
    affected_contacts: Optional[List[Dict[str, Any]]] = None,
    field_changes: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Emit a PII-safe structured JSONL audit event to the rotating log and ring buffer."""
    norm_action = _normalize_action(action)
    entry: Dict[str, Any] = {
        "timestamp": datetime.datetime.now(tz=datetime.timezone.utc).isoformat(),
        "level": _normalize_level(level),
        "category": _infer_category(norm_action, category),
        "provider": _normalize_provider(provider),
        "action": norm_action,
        "message": redact_text(message),
    }
    if details:
        entry["details"] = redact_value(details)
    clean_contacts = sanitize_affected_contacts(affected_contacts)
    if clean_contacts:
        entry["affected_contacts"] = clean_contacts
    clean_changes = sanitize_field_changes(field_changes)
    if clean_changes:
        entry["field_changes"] = clean_changes

    serialized = json.dumps(entry, ensure_ascii=True, separators=(",", ":"))
    with _buffer_lock:
        _ring_buffer.append(entry)
    try:
        _audit_logger.info(serialized)
    except Exception:
        pass
    return entry


def get_logs(
    limit: int = 100,
    level: Optional[str] = None,
    provider: Optional[str] = None,
    category: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Return recent structured audit log entries (newest first), optionally filtered."""
    clamped_limit = max(1, min(int(limit or 100), RING_BUFFER_SIZE))
    level_filter = _normalize_level(level) if (level and level.strip()) else None
    provider_filter = provider.strip().lower() if (provider and provider.strip()) else None
    category_filter = category.strip().lower() if (category and category.strip()) else None

    with _buffer_lock:
        snapshot = list(reversed(_ring_buffer))

    filtered: List[Dict[str, Any]] = []
    for raw in snapshot:
        entry = dict(raw)
        entry["category"] = _infer_category(str(entry.get("action") or ""), entry.get("category"))
        if level_filter and entry.get("level") != level_filter:
            continue
        if provider_filter and entry.get("provider") != provider_filter:
            continue
        if category_filter and entry.get("category") != category_filter:
            continue
        filtered.append(entry)
        if len(filtered) >= clamped_limit:
            break
    return filtered
