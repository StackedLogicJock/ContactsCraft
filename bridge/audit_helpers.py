import re
from typing import Any, Callable, Dict, List, Optional, Tuple

MAX_AFFECTED_CONTACTS = 50
MAX_FIELD_CHANGES = 50

_SECRET_FIELD_TOKENS = (
    "password", "passwd", "pwd", "secret", "token",
    "authorization", "cookie", "api_key", "apikey", "credential",
)

_SECRET_PATTERNS = (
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
)

_PROVIDER_PRIORITY = ("google", "m365", "icloud", "macos")


def redact_secrets(value: Any) -> str:
    """Strip OAuth tokens, passwords, and auth headers while keeping readable field diffs."""
    cleaned = str(value if value is not None else "")
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def _truncate(text: Optional[str], limit: int = 160) -> Optional[str]:
    if text is None:
        return None
    clean = redact_secrets(text).strip()
    if not clean:
        return None
    if len(clean) > limit:
        return clean[: limit - 1] + "…"
    return clean


def sanitize_affected_contacts(
    items: Optional[List[Dict[str, Any]]],
    limit: int = MAX_AFFECTED_CONTACTS,
) -> List[Dict[str, str]]:
    if not items:
        return []
    out: List[Dict[str, str]] = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("id") or "").strip()
        name = _truncate(str(item.get("name") or "").strip() or "Unnamed", limit=120) or "Unnamed"
        if not cid or cid in seen:
            continue
        seen.add(cid)
        out.append({"id": cid, "name": name})
        if len(out) >= limit:
            break
    return out


def sanitize_field_changes(
    items: Optional[List[Dict[str, Any]]],
    limit: int = MAX_FIELD_CHANGES,
) -> List[Dict[str, Any]]:
    if not items:
        return []
    out: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        field = str(item.get("field") or "").strip()
        if not field:
            continue
        lowered_field = field.lower()
        is_secret_field = any(tok in lowered_field for tok in _SECRET_FIELD_TOKENS)
        contact_name = _truncate(str(item.get("contact_name") or "").strip() or "Unnamed", limit=120) or "Unnamed"
        old_val = "[REDACTED]" if is_secret_field else _truncate(
            None if item.get("old_value") is None else str(item.get("old_value"))
        )
        new_val = "[REDACTED]" if is_secret_field else _truncate(
            None if item.get("new_value") is None else str(item.get("new_value"))
        )
        out.append({
            "contact_name": contact_name,
            "field": field,
            "old_value": old_val,
            "new_value": new_val,
        })
        if len(out) >= limit:
            break
    return out


def contact_display_name(contact: Any) -> str:
    first = (getattr(contact, "first_name", "") or "").strip()
    last = (getattr(contact, "last_name", "") or "").strip()
    full = f"{first} {last}".strip()
    if full:
        return full
    emails = getattr(contact, "emails", None) or []
    if emails:
        val = str(getattr(emails[0], "email", "") or "").strip()
        if val:
            return val
    phones = getattr(contact, "phones", None) or []
    if phones:
        val = str(getattr(phones[0], "number", "") or "").strip()
        if val:
            return val
    return "Unnamed"


def infer_contact_provider(contact: Any) -> str:
    links = getattr(contact, "links", None) or {}
    sources = getattr(contact, "source_accounts", None) or {}
    for prov in _PROVIDER_PRIORITY:
        if prov in links or prov in sources:
            return prov
    return "local"


def _fmt_list_attr(contact: Any, list_attr: str, item_attr: str) -> str:
    vals = [str(getattr(x, item_attr, "") or "").strip() for x in (getattr(contact, list_attr, None) or [])]
    return ", ".join(v for v in vals if v)


def _fmt_addresses(contact: Any) -> str:
    out: List[str] = []
    for addr in getattr(contact, "addresses", None) or []:
        formatted = (getattr(addr, "formatted", None) or "").strip()
        if formatted:
            out.append(formatted)
            continue
        parts = [(getattr(addr, k, None) or "").strip() for k in ("street", "city", "state", "zip", "country")]
        joined = ", ".join(p for p in parts if p)
        if joined:
            out.append(joined)
    return "; ".join(out)


def _fmt_photo(contact: Any) -> str:
    if not getattr(contact, "avatar_hash", None):
        return ""
    w, h, src = getattr(contact, "avatar_width", None), getattr(contact, "avatar_height", None), getattr(contact, "avatar_source", None)
    dims = f"{w}x{h}" if (w and h) else "photo"
    return f"{dims} ({src})" if src else dims


def compute_contact_field_changes(before: Any, after: Any) -> List[Dict[str, Any]]:
    """Compare two CanonicalContact snapshots and return redacted field diff records."""
    name = contact_display_name(after) or contact_display_name(before)
    str_fields = ("first_name", "last_name", "nick_name", "company", "title", "notes")
    checks: List[Tuple[str, str, str]] = [
        (f, (getattr(before, f, None) or "").strip(), (getattr(after, f, None) or "").strip())
        for f in str_fields
    ]
    checks.extend([
        ("emails", _fmt_list_attr(before, "emails", "email"), _fmt_list_attr(after, "emails", "email")),
        ("phones", _fmt_list_attr(before, "phones", "number"), _fmt_list_attr(after, "phones", "number")),
        ("addresses", _fmt_addresses(before), _fmt_addresses(after)),
        (
            "groups",
            ", ".join(sorted(str(g) for g in (getattr(before, "groups", None) or []))),
            ", ".join(sorted(str(g) for g in (getattr(after, "groups", None) or []))),
        ),
        ("pinned", "Yes" if getattr(before, "pinned", False) else "No", "Yes" if getattr(after, "pinned", False) else "No"),
    ])
    changes: List[Dict[str, Any]] = [
        {"contact_name": name, "field": field, "old_value": old_v or None, "new_value": new_v or None}
        for field, old_v, new_v in checks
        if old_v != new_v
    ]
    if getattr(before, "avatar_hash", None) != getattr(after, "avatar_hash", None):
        changes.append({"contact_name": name, "field": "photo", "old_value": _fmt_photo(before) or None, "new_value": _fmt_photo(after) or None})
    return sanitize_field_changes(changes)


def compute_account_health(
    acc: Any,
    creds: Dict[str, Any],
    is_token_expired_fn: Callable[[Dict[str, Any]], bool],
) -> Tuple[str, bool, bool]:
    """Return (status, credentials_present, credentials_expired) for an AccountConfig."""
    ptype = (getattr(acc, "type", "") or "").lower()
    if ptype == "icloud":
        has_creds = bool(
            (creds.get("apple_id") or creds.get("username"))
            and (creds.get("app_password") or creds.get("password"))
        )
        expired = False
    elif ptype in {"google", "m365"}:
        has_creds = bool(creds.get("access_token") or creds.get("refresh_token"))
        expired = bool(has_creds and not creds.get("refresh_token") and is_token_expired_fn(creds))
    else:
        has_creds = True
        expired = False

    if not getattr(acc, "enabled", False):
        return "paused", has_creds, expired
    if getattr(acc, "last_error", None):
        return "error", has_creds, expired
    if ptype in {"google", "m365", "icloud"} and (not has_creds or expired):
        return "error", has_creds, expired
    return "healthy", has_creds, expired
