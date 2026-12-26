import asyncio
import os
import sys
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Set, Tuple

Contacts: Any = None
try:
    import Contacts as _Contacts  # type: ignore[import-not-found]
    Contacts = _Contacts
except Exception:
    Contacts = None

Foundation: Any = None
try:
    import Foundation as _Foundation  # type: ignore[import-not-found]
    Foundation = _Foundation
except Exception:
    Foundation = None

objc: Any = None
try:
    import objc as _objc  # type: ignore[import-not-found]
    objc = _objc
except Exception:
    objc = None

_PHOTOS_CACHE_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    ".state",
    "photos",
)

from bridge.avatars import (
    compute_avatar_hash,
    normalize_original_avatar_bytes,
    read_contact_original_avatar,
)
from bridge.logger import log_event
from bridge.models import (
    AddressEntry,
    CanonicalContact,
    ContactGroup,
    DeletedGroupTombstone,
    EmailEntry,
    PhoneEntry,
    ProviderLink,
    ProviderType,
)
from bridge.sync_engine import BaseSyncAdapter, PullResult, PushResult, RemoteContactRecord

_LABEL_MAP = {
    "_$!<Home>!$_": "Home",
    "_$!<Work>!$_": "Work",
    "_$!<Mobile>!$_": "Mobile",
    "_$!<Other>!$_": "Other",
    "_$!<Main>!$_": "Main",
}

_READONLY_CONTAINER_MARKERS = (
    "found in apps",
    "siri",
    "suggestions",
    "suggested",
    "subscription",
    "read-only",
    "readonly",
    "birthdays",
    "holidays",
)

_EXCLUDED_CONTAINER_NAME_TERMS = (
    "google",
    "gmail",
    "exchange",
    "outlook",
    "microsoft",
    "office",
    "m365",
    "o365",
)

_FULL_KEY_NAMES = (
    "CNContactIdentifierKey",
    "CNContactTypeKey",
    "CNContactNamePrefixKey",
    "CNContactGivenNameKey",
    "CNContactMiddleNameKey",
    "CNContactFamilyNameKey",
    "CNContactPreviousFamilyNameKey",
    "CNContactNameSuffixKey",
    "CNContactNicknameKey",
    "CNContactPhoneticGivenNameKey",
    "CNContactPhoneticMiddleNameKey",
    "CNContactPhoneticFamilyNameKey",
    "CNContactPhoneticOrganizationNameKey",
    "CNContactOrganizationNameKey",
    "CNContactDepartmentNameKey",
    "CNContactJobTitleKey",
    "CNContactBirthdayKey",
    "CNContactNonGregorianBirthdayKey",
    "CNContactEmailAddressesKey",
    "CNContactPhoneNumbersKey",
    "CNContactPostalAddressesKey",
    "CNContactUrlAddressesKey",
    "CNContactRelationsKey",
    "CNContactSocialProfilesKey",
    "CNContactInstantMessageAddressesKey",
    "CNContactDatesKey",
    "CNContactImageDataKey",
    "CNContactThumbnailImageDataKey",
    "CNContactImageDataAvailableKey",
)


class MacOSContactSaveError(RuntimeError):
    """Per-contact CNContactStore save error isolated from the rest of a sync batch."""

    per_contact = True

    def __init__(self, message: str, contact_id: str = "", contact_name: str = "") -> None:
        super().__init__(message)
        self.contact_id = contact_id
        self.contact_name = contact_name


def _resolve_macos_remote_id(
    contact: CanonicalContact, link: Optional[ProviderLink] = None
) -> Optional[str]:
    """Resolve the native macOS CNContact identifier, never falling back to canonical UUID."""
    candidates: List[Optional[str]] = []
    if link is not None and link.provider == "macos" and link.remote_id:
        candidates.append(link.remote_id)
    macos_link = contact.links.get("macos")
    if macos_link is not None and macos_link.remote_id:
        candidates.append(macos_link.remote_id)
    if contact.source_accounts.get("macos"):
        candidates.append(contact.source_accounts.get("macos"))

    canonical_id_low = str(contact.id).strip().lower()
    for raw in candidates:
        cleaned = str(raw or "").strip()
        if not cleaned:
            continue
        # Never pass the canonical hub UUID as a CNContact identifier.
        if cleaned.lower() == canonical_id_low:
            continue
        return cleaned
    return None


def _is_skippable_macos_save_error(err: Any) -> Optional[str]:
    """Return a skip reason if a CNContactStore error is read-only/mirrored/missing."""
    if err is None:
        return None
    domain = ""
    code: Optional[int] = None
    underlying: Any = None
    try:
        if hasattr(err, "domain"):
            domain = str(err.domain() or "")
        if hasattr(err, "code"):
            code = int(err.code())
        if hasattr(err, "userInfo"):
            uinfo = err.userInfo()
            if uinfo is not None and hasattr(uinfo, "get"):
                underlying = uinfo.get("NSUnderlyingError")
    except Exception:
        pass

    text = str(err or "")
    try:
        repr_text = repr(err)
    except Exception:
        repr_text = ""
    low = f"{text} {repr_text}".lower()
    if (domain == "CNErrorDomain" and code == 206) or "code=206" in low or "record is read-only" in low:
        return "skipped_read_only"
    if (domain == "CNErrorDomain" and code == 205) or "code=205" in low or "container is read-only" in low:
        return "read_only_container"
    if (domain == "NSCocoaErrorDomain" and code == 134092) or "code=134092" in low or "134092" in low:
        return "mirrored_or_faulting_container"
    if (domain == "CNErrorDomain" and code == 200) or "code=200" in low or "record does not exist" in low:
        return "record_not_found"
    if underlying is not None and underlying is not err:
        return _is_skippable_macos_save_error(underlying)
    return None


def _clean_label(raw: Optional[str], default: str = "Other") -> str:
    text = str(raw or "").strip()
    if not text:
        return default
    return _LABEL_MAP.get(text, text.replace("_$!<", "").replace(">!$_", "") or default)


def _cn_label(label: Optional[str], is_phone: bool = False) -> str:
    low = str(label or "").strip().lower()
    if Contacts is None:
        return str(label or "").strip() or "Other"
    if low == "home":
        resolved = getattr(Contacts, "CNLabelHome", None)
    elif low == "work":
        resolved = getattr(Contacts, "CNLabelWork", None)
    elif is_phone and low in ("mobile", "cell"):
        resolved = getattr(Contacts, "CNLabelPhoneNumberMobile", None)
    elif is_phone and low == "main":
        resolved = getattr(Contacts, "CNLabelPhoneNumberMain", None)
    elif is_phone and low == "iphone":
        resolved = getattr(Contacts, "CNLabelPhoneNumberiPhone", None)
    else:
        resolved = getattr(Contacts, "CNLabelOther", None)
    text = str(resolved or "").strip()
    return text if text else "_$!<Other>!$_"


def _container_type_name(ctype: int) -> str:
    local_t = getattr(Contacts, "CNContainerTypeLocal", 1) if Contacts is not None else 1
    exchange_t = getattr(Contacts, "CNContainerTypeExchange", 2) if Contacts is not None else 2
    carddav_t = getattr(Contacts, "CNContainerTypeCardDAV", 3) if Contacts is not None else 3
    if ctype == local_t:
        return "local"
    if ctype == carddav_t:
        return "carddav"
    if ctype == exchange_t:
        return "exchange"
    return "unassigned"


def _is_apple_icloud_container(name: str, container_type: str, is_default: bool = False) -> bool:
    low = (name or "").strip().lower()
    if "icloud" in low or "apple" in low or "mobileme" in low:
        return True
    if container_type == "carddav" and is_default and low in ("", "card"):
        return True
    return False


def _infer_provider_hint(name: str, container_type: str, is_default: bool = False) -> Optional[str]:
    low = (name or "").strip().lower()
    if _is_apple_icloud_container(name, container_type, is_default=is_default):
        return "icloud"
    if "google" in low or "gmail" in low:
        return "google"
    if any(k in low for k in ("exchange", "office", "microsoft", "outlook", "m365", "o365")):
        return "m365"
    if container_type == "exchange":
        return "m365"
    if container_type == "local":
        return "local"
    return None


def _container_display_label(name: str, container_type: str, provider_hint: Optional[str]) -> str:
    if provider_hint == "icloud":
        return "iCloud (via macOS)"
    if provider_hint == "google":
        return "Google (via macOS)"
    if provider_hint == "m365":
        return "Exchange / Microsoft (via macOS)"
    if provider_hint == "local" or container_type == "local":
        return "Local Mac"
    clean = (name or "").strip()
    if clean:
        return f"{clean} (via macOS)"
    return "CardDAV (via macOS)" if container_type == "carddav" else "Local Mac"


def _classify_container(name: str, ctype: int, is_default: bool = False) -> str:
    ctype_name = _container_type_name(ctype)
    hint = _infer_provider_hint(name, ctype_name, is_default=is_default)
    if hint == "icloud":
        return "iCloud"
    if hint == "google":
        return "Google"
    if hint == "m365":
        return "Exchange"
    if hint == "local":
        return "On My Mac"
    clean = (name or "").strip()
    if clean:
        return clean
    return "CardDAV" if ctype_name == "carddav" else "On My Mac"


def _disambiguate_container_labels(items: List[Dict[str, Any]]) -> None:
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for item in items:
        if item.get("is_empty"):
            continue
        lbl = str(item.get("display_label") or "").strip()
        groups.setdefault(lbl, []).append(item)

    suffix = " (via macOS)"
    for lbl, group in groups.items():
        if len(group) <= 1:
            continue
        raw_counts: Dict[str, int] = {}
        for item in group:
            raw_key = str(item.get("raw_name") or "").strip().lower()
            raw_counts[raw_key] = raw_counts.get(raw_key, 0) + 1
        default_count = sum(1 for item in group if item.get("is_default"))
        seen_raw: Dict[str, int] = {}
        has_suffix = lbl.endswith(suffix)
        base = lbl[:-len(suffix)] if has_suffix else lbl
        for item in group:
            raw = str(item.get("raw_name") or "").strip()
            raw_key = raw.lower()
            if raw and raw_counts.get(raw_key, 0) == 1:
                detail = raw
            elif item.get("is_default") and default_count == 1:
                detail = f"{raw} · Default" if raw and raw_key not in ("card", base.lower()) else "Default"
            else:
                seen_raw[raw_key] = seen_raw.get(raw_key, 0) + 1
                idx = seen_raw[raw_key]
                detail = f"{raw} #{idx}" if raw else f"Account #{idx}"
            if has_suffix:
                if base.lower() in detail.lower():
                    item["display_label"] = f"{detail}{suffix}"
                else:
                    item["display_label"] = f"{base} · {detail}{suffix}"
            else:
                item["display_label"] = f"{base} · {detail}"


def _normalize_email(raw: Optional[str]) -> str:
    return str(raw or "").strip().lower()


def _normalize_phone_last10(raw: Optional[str]) -> str:
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if len(digits) >= 10:
        return digits[-10:]
    return digits if len(digits) >= 7 else ""


def _normalize_full_name(first: Optional[str], last: Optional[str]) -> str:
    return " ".join(f"{first or ''} {last or ''}".strip().lower().split())


def _normalize_name_variants(first: Optional[str], last: Optional[str]) -> List[str]:
    """Return normalized full-name variants covering both 'First Last' and 'Last First' order."""
    clean_first = " ".join(str(first or "").strip().lower().split())
    clean_last = " ".join(str(last or "").strip().lower().split())
    variants: List[str] = []
    forward = _normalize_full_name(clean_first, clean_last)
    if forward:
        variants.append(forward)
    if clean_first and clean_last:
        reversed_name = _normalize_full_name(clean_last, clean_first)
        if reversed_name and reversed_name not in variants:
            variants.append(reversed_name)
    elif forward:
        parts = forward.split()
        if len(parts) == 2:
            swapped = f"{parts[1]} {parts[0]}"
            if swapped not in variants:
                variants.append(swapped)
    return variants


def _cn_contact_has_image(cn_contact: Any) -> bool:
    if cn_contact is None:
        return False
    try:
        avail_key = getattr(Contacts, "CNContactImageDataAvailableKey", None)
        if avail_key is not None and (
            not hasattr(cn_contact, "isKeyAvailable_") or cn_contact.isKeyAvailable_(avail_key)
        ):
            if hasattr(cn_contact, "imageDataAvailable") and bool(cn_contact.imageDataAvailable()):
                return True
    except Exception:
        pass
    try:
        img_key = getattr(Contacts, "CNContactImageDataKey", None)
        if img_key is None or not hasattr(cn_contact, "isKeyAvailable_") or cn_contact.isKeyAvailable_(img_key):
            raw_img = cn_contact.imageData()
            return bool(raw_img and len(bytes(raw_img)) > 0)
    except Exception:
        pass
    return False


def _cn_contact_image_data(cn_contact: Any) -> Any:
    if cn_contact is None:
        return None
    try:
        img_key = getattr(Contacts, "CNContactImageDataKey", None)
        if img_key is None or not hasattr(cn_contact, "isKeyAvailable_") or cn_contact.isKeyAvailable_(img_key):
            raw_img = cn_contact.imageData()
            if raw_img and len(bytes(raw_img)) > 0:
                return raw_img
    except Exception:
        pass
    return None


def _cn_contact_note_safe(cn_contact: Any) -> str:
    if cn_contact is None:
        return ""
    try:
        note_key = getattr(Contacts, "CNContactNoteKey", None)
        if note_key is not None and hasattr(cn_contact, "isKeyAvailable_") and not cn_contact.isKeyAvailable_(note_key):
            return ""
        return str(cn_contact.note() or "").strip()
    except Exception:
        return ""


def _postal_address_key(addr: Any) -> Tuple[str, str, str, str, str]:
    if addr is None:
        return ("", "", "", "", "")
    try:
        return (
            str(addr.street() or "").strip().lower(),
            str(addr.city() or "").strip().lower(),
            str(addr.state() or "").strip().lower(),
            str(addr.postalCode() or "").strip().lower(),
            str(addr.country() or "").strip().lower(),
        )
    except Exception:
        return ("", "", "", "", "")


def _is_ab_account_identifier(identifier: Optional[str]) -> bool:
    """Return True if an identifier is an AddressBook :ABAccount wrapper rather than a CNContainer (:ABContainer)."""
    return str(identifier or "").strip().endswith(":ABAccount")


def _is_excluded_write_container(
    raw_name: str,
    ctype_int: int,
    is_default: bool = False,
) -> bool:
    """Return True if a CNContainer is Google, Gmail, Exchange, email-named CardDAV, Unassigned, or read-only."""
    clean_name = (raw_name or "").strip()
    low = clean_name.lower()
    if any(marker in low for marker in _READONLY_CONTAINER_MARKERS):
        return True
    if ctype_int == getattr(Contacts, "CNContainerTypeUnassigned", 0):
        return True
    if ctype_int == getattr(Contacts, "CNContainerTypeExchange", 2):
        return True
    if any(term in low for term in _EXCLUDED_CONTAINER_NAME_TERMS):
        return True
    if "@" in clean_name:
        return True
    ctype_name = _container_type_name(ctype_int)
    hint = _infer_provider_hint(clean_name, ctype_name, is_default=is_default)
    if hint in ("google", "m365"):
        return True
    return False


class MacOSContactsProvider(BaseSyncAdapter):
    """Zero-credential macOS Native Contacts provider backed by Contacts.CNContactStore."""

    provider: ProviderType = "macos"

    def __init__(self) -> None:
        self._cache_lock = threading.RLock()
        self._store: Any = Contacts.CNContactStore.alloc().init() if Contacts is not None else None
        self._writable_ids_cache_key: Optional[Tuple[Tuple[str, ...], str]] = None
        self._writable_ids_cache_ts: float = 0.0
        self._writable_ids_cache: Optional[Set[str]] = None
        self._primary_index_cache_key: Optional[str] = None
        self._primary_index_cache_ts: float = 0.0
        self._primary_index_cache: Optional[Dict[str, Any]] = None
        self.matched_or_created_icloud_ids: Set[str] = set()
        self._run_canonical_to_icloud_id: Dict[str, str] = {}
        self._merged_id_map: Dict[str, str] = {}
        self._dedup_done_container_ids: Set[str] = set()
        self._resolved_primary_container_info: Dict[str, Dict[str, Any]] = {}
        self._logged_push_container_ids: Set[str] = set()
        self._logged_add_container_ids: Set[str] = set()
        self._logged_container_enumeration: bool = False
        self._logged_index_summary: bool = False
        self._logged_save_outcome_samples: int = 0

    def _reset_push_run_state(self) -> None:
        with self._cache_lock:
            self.matched_or_created_icloud_ids = set()
            self._run_canonical_to_icloud_id = {}
            self._merged_id_map = {}
            self._dedup_done_container_ids = set()
            self._add_container_cache: Dict[str, Optional[str]] = {}
            self._is_icloud_container_cache: Dict[str, bool] = {}
            self._logged_push_container_ids = set()
            self._logged_add_container_ids = set()
            self._logged_container_enumeration = False
            self._logged_index_summary = False
            self._logged_save_outcome_samples = 0

    def _invalidate_caches(self) -> None:
        with self._cache_lock:
            self._writable_ids_cache = None
            self._writable_ids_cache_key = None
            self._writable_ids_cache_ts = 0.0
            self._primary_index_cache = None
            self._primary_index_cache_key = None
            self._primary_index_cache_ts = 0.0
            self._resolved_primary_container_info = {}
            self._reset_push_run_state()

    @staticmethod
    def is_available() -> bool:
        return sys.platform == "darwin" and Contacts is not None

    def _keys_to_fetch(self, include_note: bool = True, full: bool = False) -> List[Any]:
        if full:
            keys = [getattr(Contacts, name) for name in _FULL_KEY_NAMES if getattr(Contacts, name, None) is not None]
        else:
            keys = [
                Contacts.CNContactIdentifierKey,
                Contacts.CNContactGivenNameKey,
                Contacts.CNContactFamilyNameKey,
                Contacts.CNContactNicknameKey,
                Contacts.CNContactEmailAddressesKey,
                Contacts.CNContactPhoneNumbersKey,
                Contacts.CNContactPostalAddressesKey,
                Contacts.CNContactOrganizationNameKey,
                Contacts.CNContactJobTitleKey,
            ]
            for img_key_name in ("CNContactImageDataAvailableKey", "CNContactImageDataKey"):
                img_key = getattr(Contacts, img_key_name, None)
                if img_key is not None:
                    keys.append(img_key)
        note_key = getattr(Contacts, "CNContactNoteKey", None)
        if include_note and note_key is not None:
            keys.append(note_key)
        return keys

    def ensure_access(self, request_if_needed: bool = True, timeout: float = 15.0) -> Tuple[bool, str]:
        if not self.is_available() or self._store is None:
            return False, "macOS Contacts framework requires macOS and pyobjc-framework-Contacts."
        status = Contacts.CNContactStore.authorizationStatusForEntityType_(Contacts.CNEntityTypeContacts)
        if status == Contacts.CNAuthorizationStatusAuthorized:
            return True, "Authorized"
        if status == Contacts.CNAuthorizationStatusNotDetermined and request_if_needed:
            done, holder = threading.Event(), {"granted": False, "error": None}
            def _cb(granted: bool, err: Any) -> None:
                holder["granted"], holder["error"] = bool(granted), (str(err) if err else None)
                done.set()
            self._store.requestAccessForEntityType_completionHandler_(Contacts.CNEntityTypeContacts, _cb)
            done.wait(timeout=timeout)
            return (True, "Authorized") if holder["granted"] else (False, holder["error"] or "macOS Contacts access not granted.")
        return False, "Contacts access denied. Enable access in System Settings -> Privacy & Security -> Contacts."

    def _container_account_descriptions(self) -> Dict[str, str]:
        """Map CNContainer identifiers to their parent CNAccount description text."""
        mapping: Dict[str, str] = {}
        if self._store is None or Contacts is None:
            return mapping
        try:
            if not hasattr(self._store, "accountsMatchingPredicate_error_"):
                return mapping
            accounts, err = self._store.accountsMatchingPredicate_error_(None, None)
            if err is not None or not accounts:
                return mapping
            cn_container_cls = getattr(Contacts, "CNContainer", None)
            pred_fn = (
                getattr(cn_container_cls, "predicateForContainersInAccountWithIdentifier_", None)
                if cn_container_cls is not None
                else None
            )
            for acct in accounts:
                try:
                    acct_id = str(acct.identifier() or "").strip()
                    parts: List[str] = []
                    for attr in ("description", "externalIdentifier", "name"):
                        fn = getattr(acct, attr, None)
                        if callable(fn):
                            val = str(fn() or "").strip()
                            if val:
                                parts.append(val)
                    desc_text = " ".join(parts).strip()
                    if acct_id:
                        mapping[f"account:{acct_id}"] = desc_text
                    if pred_fn is not None and acct_id:
                        pred = pred_fn(acct_id)
                        acct_containers, cerr = self._store.containersMatchingPredicate_error_(pred, None)
                        if cerr is None and acct_containers:
                            for ac in acct_containers:
                                acid = str(ac.identifier() or "").strip()
                                if acid:
                                    mapping[acid] = desc_text
                except Exception:
                    continue
        except Exception:
            pass
        return mapping

    def _parent_account_description(
        self,
        container: Any,
        account_map: Dict[str, str],
    ) -> str:
        cid = str(container.identifier() or "").strip() if container is not None else ""
        if cid and cid in account_map:
            return account_map[cid]
        try:
            if container is not None and hasattr(container, "accountIdentifier"):
                aid = str(container.accountIdentifier() or "").strip()
                if aid and f"account:{aid}" in account_map:
                    return account_map[f"account:{aid}"]
        except Exception:
            pass
        return ""

    def _is_writable_container(
        self,
        container: Any,
        skip_providers: Optional[Set[str]] = None,
        default_container_id: Optional[str] = None,
    ) -> bool:
        if container is None:
            return False
        cid = str(container.identifier() or "").strip()
        if not cid:
            return False
        raw_name = str(container.name() or "").strip()
        try:
            ctype = int(container.type())
        except Exception:
            ctype = 0
        is_default = bool(default_container_id and cid == default_container_id)
        if _is_excluded_write_container(raw_name, ctype, is_default=is_default):
            return False
        if skip_providers:
            ctype_name = _container_type_name(ctype)
            hint = _infer_provider_hint(raw_name, ctype_name, is_default=is_default)
            if hint and hint in skip_providers:
                return False
        try:
            if hasattr(container, "isGuardianRestricted") and bool(container.isGuardianRestricted()):
                return False
        except Exception:
            pass
        return True

    def _is_writable_native_container(
        self,
        container: Any,
        default_container_id: Optional[str] = None,
        skip_providers: Optional[Set[str]] = None,
        preferred_container_id: Optional[str] = None,
    ) -> bool:
        if not self._is_writable_container(
            container,
            skip_providers=skip_providers,
            default_container_id=default_container_id,
        ):
            return False
        cid = str(container.identifier() or "").strip()
        raw_name = str(container.name() or "").strip()
        try:
            ctype = int(container.type())
        except Exception:
            ctype = 0
        ctype_name = _container_type_name(ctype)
        is_default = bool(default_container_id and cid == default_container_id)
        hint = _infer_provider_hint(raw_name, ctype_name, is_default=is_default)
        if hint in ("google", "m365"):
            return False
        if is_default or (preferred_container_id and cid == str(preferred_container_id).strip()):
            return True
        return hint in ("icloud", "local") or ctype == getattr(Contacts, "CNContainerTypeCardDAV", 3)

    def _resolve_primary_writable_container_id(
        self,
        preferred_id: Optional[str] = None,
        skip_providers: Optional[Set[str]] = None,
    ) -> str:
        """Resolve the single primary writable container (iCloud CardDAV or Local).

        Enumerates CNContactStore.containersMatchingPredicate_error_(None, None) and accepts
        any CNContainer where container.type() in (1, 3) (CNContainerTypeLocal or
        CNContainerTypeCardDAV), including primary iCloud ':ABAccount' containers, where
        container.name() is not 'Google', 'Gmail', 'Exchange', or '@' (and parent CNAccount
        description does not reference Google/Gmail/Exchange). Prefers containers named
        'iCloud' or matching self._store.defaultContainerIdentifier().
        """
        if self._store is None or Contacts is None:
            raise RuntimeError("macOS Contacts store is unavailable.")
        containers, err = self._store.containersMatchingPredicate_error_(None, None)
        if err is not None:
            raise RuntimeError(f"Failed to enumerate macOS Contacts containers: {err}")
        try:
            default_id = str(self._store.defaultContainerIdentifier() or "").strip()
        except Exception:
            default_id = ""

        local_type = int(getattr(Contacts, "CNContainerTypeLocal", 1))
        carddav_type = int(getattr(Contacts, "CNContainerTypeCardDAV", 3))
        allowed_types = (local_type, carddav_type)
        account_map = self._container_account_descriptions()
        excluded_terms = _EXCLUDED_CONTAINER_NAME_TERMS

        # (cid, raw_name, ctype, is_default)
        eligible_candidates: List[Tuple[str, str, int, bool]] = []
        eligible_by_id: Dict[str, Tuple[str, str, int, bool]] = {}
        enumerated_meta: List[Tuple[str, str, int]] = []
        enumerated_by_id: Dict[str, Tuple[str, str, int]] = {}

        for c in containers or []:
            cid = str(c.identifier() or "").strip()
            raw_name = str(c.name() or "").strip()
            try:
                ctype = int(c.type())
            except Exception:
                ctype = 0
            enumerated_meta.append((raw_name, cid, ctype))
            if cid:
                enumerated_by_id[cid] = (raw_name, cid, ctype)
            if not cid:
                continue
            low_name = raw_name.lower()
            try:
                if hasattr(c, "isGuardianRestricted") and bool(c.isGuardianRestricted()):
                    continue
            except Exception:
                pass
            if any(marker in low_name for marker in _READONLY_CONTAINER_MARKERS):
                continue

            is_default = bool(default_id and cid == default_id)
            is_primary_icloud = low_name == "icloud" and ctype == carddav_type
            parent_desc = self._parent_account_description(c, account_map)
            combined_low = low_name if is_primary_icloud else f"{low_name} {parent_desc.lower()}"
            has_excluded_provider = (
                any(term in combined_low for term in excluded_terms)
                or "@" in raw_name
            )

            if ctype in allowed_types and not has_excluded_provider:
                entry = (cid, raw_name, ctype, is_default)
                eligible_by_id[cid] = entry
                eligible_candidates.append(entry)

        if not self._logged_container_enumeration:
            self._logged_container_enumeration = True
            enumerated_details = [
                {
                    "identifier": cid,
                    "name": raw_name,
                    "type": ctype,
                    "type_name": _container_type_name(ctype),
                }
                for raw_name, cid, ctype in enumerated_meta
            ]
            log_event(
                "INFO",
                "macos",
                "container_resolve",
                f"Enumerated {len(enumerated_details)} macOS Contacts container(s): {enumerated_details}",
                details={"default_container_id": default_id, "containers": enumerated_details},
                category="sync",
            )

        def _record_and_return(item: Tuple[str, str, int, bool]) -> str:
            cid, raw_name, ctype, _ = item
            self._resolved_primary_container_info[cid] = {
                "name": raw_name,
                "identifier": cid,
                "type": ctype,
                "type_name": _container_type_name(ctype),
            }
            return cid

        def _pick_best(candidates: List[Tuple[str, str, int, bool]]) -> Tuple[str, str, int, bool]:
            # Prefer iCloud or defaultContainerIdentifier() first, then CardDAV over Local.
            return sorted(
                candidates,
                key=lambda item: (
                    0 if (item[3] or item[1].lower() == "icloud") else 1,
                    0 if item[1].lower() == "icloud" else 1,
                    0 if item[3] else 1,
                    0 if item[2] == carddav_type else 1,
                    0 if item[0].endswith(":ABContainer") else 1,
                ),
            )[0]

        clean_pref = str(preferred_id or "").strip()
        if clean_pref and clean_pref in eligible_by_id:
            return _record_and_return(eligible_by_id[clean_pref])

        if eligible_candidates:
            return _record_and_return(_pick_best(eligible_candidates))

        if default_id:
            meta = enumerated_by_id.get(default_id)
            if meta is None or (
                not any(term in meta[0].lower() for term in excluded_terms)
                and "@" not in meta[0]
            ):
                self._resolved_primary_container_info[default_id] = {
                    "name": meta[0] if meta else "",
                    "identifier": default_id,
                    "type": meta[2] if meta else 0,
                    "type_name": _container_type_name(meta[2]) if meta else "default",
                }
                return default_id

        log_event(
            "ERROR",
            "macos",
            "container_resolve",
            f"No primary writable macOS Contacts container found; default_id={default_id!r}, "
            f"enumerated={enumerated_meta!r}",
        )
        raise RuntimeError(
            "No primary writable iCloud or Local macOS Contacts container found "
            f"(default_id={default_id!r}, enumerated={enumerated_meta!r}; "
            "Google, Gmail, Exchange, '@', and read-only containers are excluded)."
        )

    def _resolve_add_container_identifier(
        self,
        primary_container_id: Optional[str] = None,
    ) -> Optional[str]:
        """Return a writable CNContainer identifier for CNSaveRequest add calls."""
        if self._store is None or Contacts is None:
            return None
        clean_primary = str(primary_container_id or "").strip()
        if clean_primary:
            return clean_primary
        try:
            resolved = self._resolve_primary_writable_container_id(preferred_id=None)
            if resolved:
                return resolved
        except Exception:
            pass
        return None

    def _load_shared_addressbook(self) -> Any:
        """Load macOS AddressBook.framework shared instance when available."""
        if objc is None:
            return None
        try:
            ns_bundle = objc.lookUpClass("NSBundle")
            bundle = ns_bundle.bundleWithPath_("/System/Library/Frameworks/AddressBook.framework")
            if bundle is None or not bundle.load():
                return None
            ab_cls = objc.lookUpClass("ABAddressBook")
            return ab_cls.sharedAddressBook()
        except Exception:
            return None

    def _resolve_account_abcontainers(
        self,
        account_or_container_id: Optional[str],
    ) -> List[str]:
        """Return verified writable :ABContainer (and fallback) IDs strictly belonging to `account_or_container_id`."""
        clean_id = str(account_or_container_id or "").strip()
        if not clean_id or self._store is None or Contacts is None:
            return []
        acct_uuid = clean_id.split(":", 1)[0].strip()
        if not acct_uuid:
            return []

        abcontainer_ids: List[str] = []
        other_ids: List[str] = []
        seen: Set[str] = set()
        account_map = self._container_account_descriptions()

        def _record(cid: str, raw_name: str, parent_desc: str = "") -> None:
            val = str(cid or "").strip()
            if not val or val in seen:
                return
            combined = f"{raw_name} {parent_desc}".strip().lower()
            if (
                any(term in combined for term in _EXCLUDED_CONTAINER_NAME_TERMS)
                or "@" in raw_name
                or "@" in parent_desc
                or any(marker in combined for marker in _READONLY_CONTAINER_MARKERS)
            ):
                return
            seen.add(val)
            if val.endswith(":ABContainer"):
                abcontainer_ids.append(val)
            else:
                other_ids.append(val)

        cn_container_cls = getattr(Contacts, "CNContainer", None)
        acct_pred_fn = (
            getattr(cn_container_cls, "predicateForContainersInAccountWithIdentifier_", None)
            if cn_container_cls is not None
            else None
        )
        if acct_pred_fn is not None and hasattr(self._store, "containersMatchingPredicate_error_"):
            for candidate_acct in (clean_id, acct_uuid):
                try:
                    pred = acct_pred_fn(candidate_acct)
                    if pred is None:
                        continue
                    acct_conts, aerr = self._store.containersMatchingPredicate_error_(pred, None)
                    if aerr is None and acct_conts:
                        for ac in acct_conts:
                            acid = str(ac.identifier() or "").strip()
                            raw_aname = str(ac.name() or "").strip()
                            pdesc = self._parent_account_description(ac, account_map)
                            _record(acid, raw_aname, pdesc)
                except Exception:
                    continue

        return abcontainer_ids + other_ids

    def _resolve_abcontainer_via_addressbook(
        self,
        account_id: Optional[str] = None,
    ) -> Optional[str]:
        """Resolve the true :ABContainer UUID for the writable iCloud/Local account via AddressBook."""
        ab = self._load_shared_addressbook()
        if ab is None:
            return None
        clean_acct = str(account_id or "").strip()
        target_uuid = clean_acct.split(":", 1)[0].strip() if clean_acct else ""
        excluded_terms = _EXCLUDED_CONTAINER_NAME_TERMS
        icloud_uid: Optional[str] = None
        try:
            for cont in ab.containers() or []:
                uid = str(cont.uniqueId() or "").strip() if hasattr(cont, "uniqueId") else ""
                if not uid or not uid.endswith(":ABContainer"):
                    continue
                acct = cont.account() if hasattr(cont, "account") else None
                acct_uuid = (
                    str(acct.identifier() or "").strip().split(":", 1)[0].strip()
                    if acct is not None
                    else ""
                )
                acct_name = str(acct.name() or "").strip().lower() if acct is not None else ""
                cont_name = str(cont.name() or "").strip().lower() if hasattr(cont, "name") else ""
                combined_name = f"{cont_name} {acct_name}".strip()
                if (
                    any(term in combined_name for term in excluded_terms)
                    or "@" in combined_name
                    or any(marker in combined_name for marker in _READONLY_CONTAINER_MARKERS)
                ):
                    continue
                if target_uuid:
                    if acct_uuid == target_uuid:
                        return uid
                    continue
                if icloud_uid is None and "icloud" in acct_name:
                    icloud_uid = uid
            if target_uuid:
                return None
            if icloud_uid:
                return icloud_uid
            default_acct = ab.defaultAccount() if hasattr(ab, "defaultAccount") else None
            if default_acct is not None and hasattr(ab, "containersForAccounts_"):
                def_name = str(default_acct.name() or "").strip().lower()
                if (
                    not any(term in def_name for term in excluded_terms)
                    and "@" not in def_name
                    and not any(marker in def_name for marker in _READONLY_CONTAINER_MARKERS)
                ):
                    for cont in ab.containersForAccounts_([default_acct]) or []:
                        uid = str(cont.uniqueId() or "").strip() if hasattr(cont, "uniqueId") else ""
                        if uid and uid.endswith(":ABContainer"):
                            return uid
        except Exception:
            return None if target_uuid else icloud_uid
        return None if target_uuid else icloud_uid

    def _delete_group_via_addressbook(
        self,
        group_id: Optional[str] = None,
        group_name: Optional[str] = None,
    ) -> bool:
        """Delete a remote group via ABAddressBook when CNContactStore fails with faulting errors."""
        ab = self._load_shared_addressbook()
        if ab is None:
            return False
        target_id = str(group_id or "").strip()
        target_name = str(group_name or "").strip().lower()
        try:
            target_rec = ab.recordForUniqueId_(target_id) if target_id else None
            if target_rec is None and target_name:
                for grp in ab.groups() or []:
                    gname = str(grp.valueForProperty_("GroupName") or "").strip().lower()
                    if gname and gname == target_name:
                        target_rec = grp
                        break
            if target_rec is None:
                return False
            if not ab.removeRecord_(target_rec):
                return False
            return bool(ab.save())
        except Exception:
            return False

    def _resolve_abcontainer_from_person_ids(
        self,
        candidate_person_ids: List[str],
        primary_container_id: Optional[str] = None,
    ) -> Optional[str]:
        """Resolve the writable :ABContainer identifier strictly within `primary_container_id`."""
        if self._store is None or Contacts is None:
            return None
        clean_primary = str(primary_container_id or "").strip()
        allowed_abcontainers: Set[str] = set()
        if clean_primary:
            acct_cids = self._resolve_account_abcontainers(clean_primary)
            for acid in acct_cids:
                if acid.endswith(":ABContainer"):
                    return acid
            allowed_abcontainers = {c for c in acct_cids if c.endswith(":ABContainer")}

        cn_container_cls = getattr(Contacts, "CNContainer", None)
        pred_fn = (
            getattr(cn_container_cls, "predicateForContainerOfContactWithIdentifier_", None)
            if cn_container_cls is not None
            else None
        )
        if pred_fn is None or not hasattr(self._store, "containersMatchingPredicate_error_"):
            return self._resolve_abcontainer_via_addressbook(clean_primary or None)

        seen: Set[str] = set()
        ab_person_ids: List[str] = []
        other_ids: List[str] = []
        for raw_pid in candidate_person_ids:
            pid = str(raw_pid or "").strip()
            if not pid or pid == "new" or pid in seen:
                continue
            seen.add(pid)
            if pid.endswith(":ABPerson"):
                ab_person_ids.append(pid)
            else:
                other_ids.append(pid)
        ordered = ab_person_ids + other_ids

        excluded_terms = _EXCLUDED_CONTAINER_NAME_TERMS
        account_map = self._container_account_descriptions()
        fallback_cid: Optional[str] = None
        for pid in ordered[:25]:
            try:
                pred = pred_fn(pid)
                if pred is None:
                    continue
                containers, err = self._store.containersMatchingPredicate_error_(pred, None)
                if err is not None or not containers:
                    continue
                for c in containers:
                    cid = str(c.identifier() or "").strip()
                    if not cid:
                        continue
                    raw_cname = str(c.name() or "").strip()
                    cname_low = raw_cname.lower()
                    parent_desc = self._parent_account_description(c, account_map)
                    combined_low = f"{cname_low} {parent_desc.lower()}".strip()
                    if (
                        any(term in combined_low for term in excluded_terms)
                        or "@" in raw_cname
                        or "@" in parent_desc
                        or any(marker in combined_low for marker in _READONLY_CONTAINER_MARKERS)
                    ):
                        continue
                    if allowed_abcontainers and cid not in allowed_abcontainers:
                        continue
                    if cid.endswith(":ABContainer"):
                        return cid
                    if fallback_cid is None and not _is_ab_account_identifier(cid):
                        fallback_cid = cid
                    elif fallback_cid is None:
                        fallback_cid = cid
            except Exception:
                continue
        ab_container = self._resolve_abcontainer_via_addressbook(clean_primary or fallback_cid)
        if ab_container:
            return ab_container
        return fallback_cid

    def _is_icloud_primary_container(self, container_id: Optional[str]) -> bool:
        """Return True if the resolved primary container represents the writable iCloud CardDAV store."""
        if self._store is None or Contacts is None:
            return False
        clean_cid = str(container_id or "").strip()
        carddav_type = getattr(Contacts, "CNContainerTypeCardDAV", 3)
        try:
            default_id = str(self._store.defaultContainerIdentifier() or "").strip()
        except Exception:
            default_id = ""
        try:
            containers, err = self._store.containersMatchingPredicate_error_(None, None)
        except Exception:
            return False
        if err is not None or not containers:
            return False
        target_id = clean_cid or default_id
        for c in containers:
            cid = str(c.identifier() or "").strip()
            if target_id and cid != target_id:
                continue
            raw_name = str(c.name() or "").strip()
            try:
                ctype = int(c.type())
            except Exception:
                ctype = 0
            is_default = bool(default_id and cid == default_id)
            hint = _infer_provider_hint(raw_name, _container_type_name(ctype), is_default=is_default)
            if hint in ("google", "m365") or "@" in raw_name:
                return False
            return hint == "icloud" or ctype == carddav_type
        return False

    def _get_primary_writable_container_id_safe(
        self,
        preferred_id: Optional[str] = None,
        skip_providers: Optional[Set[str]] = None,
    ) -> Optional[str]:
        if self._store is None or Contacts is None:
            return None
        ok, _ = self.ensure_access(request_if_needed=False)
        if not ok:
            return None
        try:
            return self._resolve_primary_writable_container_id(
                preferred_id=preferred_id,
                skip_providers=skip_providers,
            )
        except Exception:
            return None

    def _resolve_writable_membership_container_ids(
        self,
        primary_container_id: Optional[str] = None,
    ) -> List[str]:
        """Return ordered container IDs covering `primary_container_id` and all non-mirrored iCloud/local containers."""
        ordered: List[str] = []
        seen: Set[str] = set()

        def _add(raw_cid: Optional[str]) -> None:
            val = str(raw_cid or "").strip()
            if val and val not in seen:
                seen.add(val)
                ordered.append(val)

        clean_primary = str(primary_container_id or "").strip()
        if clean_primary:
            _add(clean_primary)

        if self._store is None or Contacts is None:
            return ordered

        local_type = int(getattr(Contacts, "CNContainerTypeLocal", 1))
        carddav_type = int(getattr(Contacts, "CNContainerTypeCardDAV", 3))
        allowed_types = (local_type, carddav_type)
        account_map = self._container_account_descriptions()
        excluded_terms = _EXCLUDED_CONTAINER_NAME_TERMS

        try:
            containers, err = self._store.containersMatchingPredicate_error_(None, None)
            if err is None and containers:
                for c in containers:
                    cid = str(c.identifier() or "").strip()
                    if not cid:
                        continue
                    if cid == clean_primary:
                        _add(cid)
                        continue
                    raw_name = str(c.name() or "").strip()
                    low_name = raw_name.lower()
                    try:
                        ctype = int(c.type())
                    except Exception:
                        ctype = 0
                    try:
                        if hasattr(c, "isGuardianRestricted") and bool(c.isGuardianRestricted()):
                            continue
                    except Exception:
                        pass
                    if any(marker in low_name for marker in _READONLY_CONTAINER_MARKERS):
                        continue
                    is_primary_icloud = low_name == "icloud" and ctype == carddav_type
                    parent_desc = self._parent_account_description(c, account_map)
                    combined_low = low_name if is_primary_icloud else f"{low_name} {parent_desc.lower()}"
                    has_excluded_provider = (
                        any(term in combined_low for term in excluded_terms)
                        or "@" in raw_name
                    )
                    if ctype in allowed_types and not has_excluded_provider:
                        _add(cid)
        except Exception:
            pass

        if clean_primary and _is_ab_account_identifier(clean_primary):
            for acct_cid in self._resolve_account_abcontainers(clean_primary):
                _add(acct_cid)

        return ordered

    def _get_primary_container_index(
        self,
        primary_container_id: str,
        ttl_seconds: float = 30.0,
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        """Return cached non-unified contact index covering `primary_container_id` and non-mirrored iCloud/local containers."""
        clean_cid = str(primary_container_id or "").strip()
        now = time.monotonic()
        if (
            not force_refresh
            and self._primary_index_cache is not None
            and self._primary_index_cache_key == clean_cid
            and (now - self._primary_index_cache_ts) < ttl_seconds
        ):
            return self._primary_index_cache

        ids: Set[str] = set()
        contacts_map: Dict[str, Any] = {}
        contact_container_by_id: Dict[str, str] = {}
        by_email: Dict[str, str] = {}
        by_email_all: Dict[str, List[str]] = {}
        by_phone: Dict[str, str] = {}
        by_phone_all: Dict[str, List[str]] = {}
        by_name: Dict[str, str] = {}
        by_name_all: Dict[str, List[str]] = {}
        has_image: Set[str] = set()
        emails_by_id: Dict[str, Set[str]] = {}
        phones_by_id: Dict[str, Set[str]] = {}
        names_by_id: Dict[str, List[str]] = {}
        display_name_by_id: Dict[str, str] = {}
        membership_container_ids = (
            self._resolve_writable_membership_container_ids(clean_cid) if clean_cid else []
        )

        if membership_container_ids and self._store is not None and Contacts is not None:
            keys: List[Any] = [
                Contacts.CNContactIdentifierKey,
                Contacts.CNContactGivenNameKey,
                Contacts.CNContactFamilyNameKey,
                Contacts.CNContactEmailAddressesKey,
                Contacts.CNContactPhoneNumbersKey,
            ]
            for extra_key_name in (
                "CNContactOrganizationNameKey",
                "CNContactImageDataAvailableKey",
                "CNContactImageDataKey",
            ):
                extra_key = getattr(Contacts, extra_key_name, None)
                if extra_key is not None:
                    keys.append(extra_key)

            per_container_counts: Dict[str, int] = {}
            per_container_errors: Dict[str, str] = {}
            for target_cont_id in membership_container_ids:
                per_container_counts[target_cont_id] = 0
                try:
                    fetch_req = Contacts.CNContactFetchRequest.alloc().initWithKeysToFetch_(keys)
                    fetch_req.setUnifyResults_(False)
                    fetch_req.setPredicate_(
                        Contacts.CNContact.predicateForContactsInContainerWithIdentifier_(target_cont_id)
                    )

                    def _make_collect(_cont_id: str) -> Any:
                        def _collect(cn_contact: Any, _stop: Any) -> None:
                            cid = str(cn_contact.identifier() or "").strip()
                            if not cid:
                                return
                            per_container_counts[_cont_id] = per_container_counts.get(_cont_id, 0) + 1
                            if cid in ids:
                                return
                            ids.add(cid)
                            contacts_map[cid] = cn_contact
                            contact_container_by_id[cid] = _cont_id
                            img_present = _cn_contact_has_image(cn_contact)
                            if img_present:
                                has_image.add(cid)

                            c_emails: Set[str] = set()
                            try:
                                for lv in cn_contact.emailAddresses() or []:
                                    norm_e = _normalize_email(lv.value())
                                    if not norm_e:
                                        continue
                                    c_emails.add(norm_e)
                                    bucket = by_email_all.setdefault(norm_e, [])
                                    if cid not in bucket:
                                        bucket.append(cid)
                                    if norm_e not in by_email or (img_present and by_email[norm_e] not in has_image):
                                        by_email[norm_e] = cid
                            except Exception:
                                pass
                            emails_by_id[cid] = c_emails

                            c_phones: Set[str] = set()
                            try:
                                for lv in cn_contact.phoneNumbers() or []:
                                    pn = lv.value()
                                    raw_num = pn.stringValue() if pn is not None and hasattr(pn, "stringValue") else str(pn or "")
                                    norm_p = _normalize_phone_last10(raw_num)
                                    if not norm_p:
                                        continue
                                    c_phones.add(norm_p)
                                    bucket = by_phone_all.setdefault(norm_p, [])
                                    if cid not in bucket:
                                        bucket.append(cid)
                                    if norm_p not in by_phone or (img_present and by_phone[norm_p] not in has_image):
                                        by_phone[norm_p] = cid
                            except Exception:
                                pass
                            phones_by_id[cid] = c_phones

                            c_variants: List[str] = []
                            try:
                                given = str(cn_contact.givenName() or "").strip()
                                family = str(cn_contact.familyName() or "").strip()
                                org = ""
                                try:
                                    org_key = getattr(Contacts, "CNContactOrganizationNameKey", None)
                                    if org_key is None or not hasattr(cn_contact, "isKeyAvailable_") or cn_contact.isKeyAvailable_(org_key):
                                        org = str(cn_contact.organizationName() or "").strip()
                                except Exception:
                                    org = ""
                                display_name_by_id[cid] = f"{given} {family}".strip() or org or cid
                                c_variants = _normalize_name_variants(given, family)
                                for norm_name in c_variants:
                                    bucket = by_name_all.setdefault(norm_name, [])
                                    if cid not in bucket:
                                        bucket.append(cid)
                                    if norm_name not in by_name or (img_present and by_name[norm_name] not in has_image):
                                        by_name[norm_name] = cid
                            except Exception:
                                display_name_by_id[cid] = cid
                            names_by_id[cid] = c_variants

                        return _collect

                    enum_res = self._store.enumerateContactsWithFetchRequest_error_usingBlock_(
                        fetch_req, None, _make_collect(target_cont_id)
                    )
                    if isinstance(enum_res, tuple) and len(enum_res) > 1 and enum_res[1] is not None:
                        per_container_errors[target_cont_id] = repr(enum_res[1])
                except Exception as exc:
                    per_container_errors[target_cont_id] = repr(exc)
                    log_event(
                        "WARN",
                        "macos",
                        "push",
                        f"Failed indexing writable macOS container {target_cont_id}: {exc}",
                    )
            if not self._logged_index_summary:
                self._logged_index_summary = True
                log_event(
                    "INFO",
                    "macos",
                    "container_resolve",
                    f"Indexed primary writable containers: counts={per_container_counts}, unique_ids={len(ids)}, errors={per_container_errors}",
                    details={
                        "primary_container_id": clean_cid,
                        "membership_container_ids": list(membership_container_ids),
                        "per_container_counts": per_container_counts,
                        "per_container_errors": per_container_errors,
                        "unique_ids": len(ids),
                    },
                    category="sync",
                )

        index: Dict[str, Any] = {
            "container_id": clean_cid,
            "container_ids": set(membership_container_ids),
            "contact_container_by_id": contact_container_by_id,
            "ids": ids,
            "contacts": contacts_map,
            "by_email": by_email,
            "by_email_all": by_email_all,
            "by_phone": by_phone,
            "by_phone_all": by_phone_all,
            "by_name": by_name,
            "by_name_all": by_name_all,
            "has_image": has_image,
            "emails_by_id": emails_by_id,
            "phones_by_id": phones_by_id,
            "names_by_id": names_by_id,
            "display_name_by_id": display_name_by_id,
        }
        self._primary_index_cache_key = clean_cid
        self._primary_index_cache_ts = now
        self._primary_index_cache = index
        return index

    @staticmethod
    def _collect_candidate_remote_ids(
        contact: CanonicalContact,
        link: Optional[ProviderLink] = None,
        merged_id_map: Optional[Dict[str, str]] = None,
    ) -> List[str]:
        """Collect non-canonical candidate macOS/iCloud remote IDs attached to a contact."""
        raw_candidates: List[Optional[str]] = []
        if link is not None and link.remote_id:
            raw_candidates.append(link.remote_id)
        for prov in ("macos", "icloud"):
            p_link = (contact.links or {}).get(prov)
            if p_link is not None and p_link.remote_id:
                raw_candidates.append(p_link.remote_id)
            sa_rid = (contact.source_accounts or {}).get(prov)
            if sa_rid:
                raw_candidates.append(sa_rid)
        canonical_low = str(contact.id).strip().lower()
        resolved: List[str] = []
        seen: Set[str] = set()
        for raw in raw_candidates:
            cid = str(raw or "").strip()
            if not cid or cid.lower() == canonical_low:
                continue
            if merged_id_map and cid in merged_id_map:
                cid = merged_id_map[cid]
            if cid and cid not in seen:
                seen.add(cid)
                resolved.append(cid)
        return resolved

    @staticmethod
    def _find_matching_primary_contact_ids(
        contact: CanonicalContact,
        index: Dict[str, Any],
        link: Optional[ProviderLink] = None,
        merged_id_map: Optional[Dict[str, str]] = None,
    ) -> List[str]:
        """Return all existing matching contact IDs in the primary writable index for `contact`."""
        primary_ids: Set[str] = index.get("ids") or set()
        emails_by_id: Dict[str, Set[str]] = index.get("emails_by_id") or {}
        phones_by_id: Dict[str, Set[str]] = index.get("phones_by_id") or {}

        matched: List[str] = []
        seen: Set[str] = set()

        def _add_match(cid: Optional[str]) -> None:
            clean = str(cid or "").strip()
            if clean and (not primary_ids or clean in primary_ids) and clean not in seen:
                seen.add(clean)
                matched.append(clean)

        # 1. Exact remote_id matches
        for cand_rid in MacOSContactsProvider._collect_candidate_remote_ids(
            contact, link=link, merged_id_map=merged_id_map
        ):
            if cand_rid in primary_ids:
                _add_match(cand_rid)

        # 2. Overlapping normalized email addresses
        c_emails: Set[str] = set()
        by_email_all: Dict[str, List[str]] = index.get("by_email_all") or {}
        by_email: Dict[str, str] = index.get("by_email") or {}
        for e in contact.emails or []:
            norm_e = _normalize_email(getattr(e, "email", None))
            if not norm_e:
                continue
            c_emails.add(norm_e)
            for cid in by_email_all.get(norm_e) or ([by_email[norm_e]] if norm_e in by_email else []):
                _add_match(cid)

        # 3. Overlapping normalized phone numbers (last 10 digits)
        c_phones: Set[str] = set()
        by_phone_all: Dict[str, List[str]] = index.get("by_phone_all") or {}
        by_phone: Dict[str, str] = index.get("by_phone") or {}
        for p in contact.phones or []:
            norm_p = _normalize_phone_last10(getattr(p, "number", None))
            if not norm_p:
                continue
            c_phones.add(norm_p)
            for cid in by_phone_all.get(norm_p) or ([by_phone[norm_p]] if norm_p in by_phone else []):
                _add_match(cid)

        # 4. Exact normalized full name without conflicting emails/phones
        by_name_all: Dict[str, List[str]] = index.get("by_name_all") or {}
        by_name: Dict[str, str] = index.get("by_name") or {}
        for variant in _normalize_name_variants(contact.first_name, contact.last_name):
            for cid in by_name_all.get(variant) or ([by_name[variant]] if variant in by_name else []):
                card_emails = emails_by_id.get(cid, set())
                card_phones = phones_by_id.get(cid, set())
                email_conflict = bool(c_emails and card_emails and not (c_emails & card_emails))
                phone_conflict = bool(
                    c_phones and card_phones and not (c_phones & card_phones) and not (c_emails & card_emails)
                )
                if not email_conflict and not phone_conflict:
                    _add_match(cid)

        return matched

    @staticmethod
    def _match_primary_contact_id(
        contact: CanonicalContact,
        index: Dict[str, Any],
        link: Optional[ProviderLink] = None,
        merged_id_map: Optional[Dict[str, str]] = None,
    ) -> Optional[str]:
        """Match the best existing contact ID in the primary writable container."""
        primary_ids: Set[str] = index.get("ids") or set()
        has_image: Set[str] = index.get("has_image") or set()

        def _pick_best(candidates: List[str]) -> Optional[str]:
            valid = [c for c in candidates if c and (not primary_ids or c in primary_ids)]
            if not valid:
                return None
            for c in valid:
                if c in has_image:
                    return c
            return valid[0]

        matches = MacOSContactsProvider._find_matching_primary_contact_ids(
            contact, index, link=link, merged_id_map=merged_id_map
        )
        return _pick_best(matches)

    def _register_contact_in_primary_index(
        self,
        primary_container_id: str,
        saved_remote_id: str,
        contact: CanonicalContact,
        has_image: bool = False,
    ) -> None:
        clean_rid = str(saved_remote_id or "").strip()
        if not clean_rid:
            return
        with self._cache_lock:
            self.matched_or_created_icloud_ids.add(clean_rid)
            self._run_canonical_to_icloud_id[str(contact.id)] = clean_rid
            if self._writable_ids_cache is not None:
                self._writable_ids_cache.add(clean_rid)
            if (
                self._primary_index_cache is not None
                and self._primary_index_cache_key == str(primary_container_id or "").strip()
            ):
                self._primary_index_cache["ids"].add(clean_rid)
                if has_image:
                    self._primary_index_cache.setdefault("has_image", set()).add(clean_rid)

                by_email: Dict[str, str] = self._primary_index_cache.setdefault("by_email", {})
                by_email_all: Dict[str, List[str]] = self._primary_index_cache.setdefault("by_email_all", {})
                c_emails: Set[str] = self._primary_index_cache.setdefault("emails_by_id", {}).setdefault(clean_rid, set())
                for e in contact.emails or []:
                    norm_e = _normalize_email(getattr(e, "email", None))
                    if not norm_e:
                        continue
                    c_emails.add(norm_e)
                    if norm_e not in by_email:
                        by_email[norm_e] = clean_rid
                    bucket = by_email_all.setdefault(norm_e, [])
                    if clean_rid not in bucket:
                        bucket.append(clean_rid)

                by_phone: Dict[str, str] = self._primary_index_cache.setdefault("by_phone", {})
                by_phone_all: Dict[str, List[str]] = self._primary_index_cache.setdefault("by_phone_all", {})
                c_phones: Set[str] = self._primary_index_cache.setdefault("phones_by_id", {}).setdefault(clean_rid, set())
                for p in contact.phones or []:
                    norm_p = _normalize_phone_last10(getattr(p, "number", None))
                    if not norm_p:
                        continue
                    c_phones.add(norm_p)
                    if norm_p not in by_phone:
                        by_phone[norm_p] = clean_rid
                    bucket = by_phone_all.setdefault(norm_p, [])
                    if clean_rid not in bucket:
                        bucket.append(clean_rid)

                by_name: Dict[str, str] = self._primary_index_cache.setdefault("by_name", {})
                by_name_all: Dict[str, List[str]] = self._primary_index_cache.setdefault("by_name_all", {})
                variants = _normalize_name_variants(contact.first_name, contact.last_name)
                if variants:
                    self._primary_index_cache.setdefault("names_by_id", {})[clean_rid] = variants
                for norm_name in variants:
                    if norm_name not in by_name:
                        by_name[norm_name] = clean_rid
                    bucket = by_name_all.setdefault(norm_name, [])
                    if clean_rid not in bucket:
                        bucket.append(clean_rid)

    def _get_me_contact_ids(self) -> Set[str]:
        """Best-effort lookup of the macOS 'My Card' contact identifier(s) to avoid deleting read-only Me cards."""
        me_ids: Set[str] = set()
        if self._store is None or Contacts is None:
            return me_ids
        keys = [Contacts.CNContactIdentifierKey]
        for method_name in (
            "unifiedMeContactWithKeysToFetch_error_",
            "_crossPlatformUnifiedMeContactWithKeysToFetch_error_",
        ):
            fn = getattr(self._store, method_name, None)
            if not callable(fn):
                continue
            try:
                res = fn(keys, None)
                me_cn: Any = res[0] if isinstance(res, tuple) else res
                if me_cn is not None:
                    mid = str(me_cn.identifier() or "").strip()
                    if mid:
                        me_ids.add(mid)
            except Exception:
                continue
        return me_ids

    @staticmethod
    def _merge_cn_contacts_into_winner(
        winner_cn: Any,
        duplicate_cns: List[Any],
        include_note: bool = True,
    ) -> Tuple[Any, bool]:
        """Merge union of emails, phones, addresses, notes, imageData, and core fields onto winner."""
        mutable = winner_cn.mutableCopy()
        changed = False

        # Fill missing scalar identity fields from duplicates.
        if not str(mutable.givenName() or "").strip():
            for dup in duplicate_cns:
                val = str(dup.givenName() or "").strip()
                if val:
                    mutable.setGivenName_(val)
                    changed = True
                    break
        if not str(mutable.familyName() or "").strip():
            for dup in duplicate_cns:
                val = str(dup.familyName() or "").strip()
                if val:
                    mutable.setFamilyName_(val)
                    changed = True
                    break
        if hasattr(mutable, "nickname") and not str(mutable.nickname() or "").strip():
            for dup in duplicate_cns:
                try:
                    val = str(dup.nickname() or "").strip()
                except Exception:
                    val = ""
                if val:
                    mutable.setNickname_(val)
                    changed = True
                    break
        if hasattr(mutable, "organizationName") and not str(mutable.organizationName() or "").strip():
            for dup in duplicate_cns:
                try:
                    val = str(dup.organizationName() or "").strip()
                except Exception:
                    val = ""
                if val:
                    mutable.setOrganizationName_(val)
                    changed = True
                    break
        if hasattr(mutable, "jobTitle") and not str(mutable.jobTitle() or "").strip():
            for dup in duplicate_cns:
                try:
                    val = str(dup.jobTitle() or "").strip()
                except Exception:
                    val = ""
                if val:
                    mutable.setJobTitle_(val)
                    changed = True
                    break

        # Union of email addresses
        merged_emails = list(mutable.emailAddresses() or [])
        seen_emails: Set[str] = set()
        for lv in merged_emails:
            norm_e = _normalize_email(lv.value())
            if norm_e:
                seen_emails.add(norm_e)
        emails_added = False
        for dup in duplicate_cns:
            for lv in dup.emailAddresses() or []:
                raw_val = str(lv.value() or "").strip()
                norm_e = _normalize_email(raw_val)
                if not norm_e or norm_e in seen_emails:
                    continue
                seen_emails.add(norm_e)
                new_lv = Contacts.CNLabeledValue.labeledValueWithLabel_value_(lv.label(), raw_val)
                if new_lv is not None:
                    merged_emails.append(new_lv)
                    emails_added = True
        if emails_added:
            mutable.setEmailAddresses_(merged_emails)
            changed = True

        # Union of phone numbers (deduped by last 10 digits)
        merged_phones = list(mutable.phoneNumbers() or [])
        seen_phones: Set[str] = set()
        for lv in merged_phones:
            pn = lv.value()
            raw_num = pn.stringValue() if pn is not None and hasattr(pn, "stringValue") else str(pn or "")
            key = _normalize_phone_last10(raw_num) or raw_num.strip()
            if key:
                seen_phones.add(key)
        phones_added = False
        for dup in duplicate_cns:
            for lv in dup.phoneNumbers() or []:
                pn = lv.value()
                raw_num = (pn.stringValue() if pn is not None and hasattr(pn, "stringValue") else str(pn or "")).strip()
                if not raw_num:
                    continue
                key = _normalize_phone_last10(raw_num) or raw_num
                if key in seen_phones:
                    continue
                seen_phones.add(key)
                cn_pn = Contacts.CNPhoneNumber.phoneNumberWithStringValue_(raw_num)
                if cn_pn is not None:
                    new_lv = Contacts.CNLabeledValue.labeledValueWithLabel_value_(lv.label(), cn_pn)
                    if new_lv is not None:
                        merged_phones.append(new_lv)
                        phones_added = True
        if phones_added:
            mutable.setPhoneNumbers_(merged_phones)
            changed = True

        # Union of postal addresses
        merged_addrs = list(mutable.postalAddresses() or [])
        seen_addrs: Set[Tuple[str, str, str, str, str]] = set()
        for lv in merged_addrs:
            akey = _postal_address_key(lv.value())
            if any(akey):
                seen_addrs.add(akey)
        addrs_added = False
        for dup in duplicate_cns:
            for lv in dup.postalAddresses() or []:
                addr_obj = lv.value()
                akey = _postal_address_key(addr_obj)
                if not any(akey) or akey in seen_addrs:
                    continue
                seen_addrs.add(akey)
                pa = Contacts.CNMutablePostalAddress.alloc().init()
                pa.setStreet_(str(addr_obj.street() or "").strip())
                pa.setCity_(str(addr_obj.city() or "").strip())
                pa.setState_(str(addr_obj.state() or "").strip())
                pa.setPostalCode_(str(addr_obj.postalCode() or "").strip())
                pa.setCountry_(str(addr_obj.country() or "").strip())
                new_lv = Contacts.CNLabeledValue.labeledValueWithLabel_value_(lv.label(), pa)
                if new_lv is not None:
                    merged_addrs.append(new_lv)
                    addrs_added = True
        if addrs_added:
            mutable.setPostalAddresses_(merged_addrs)
            changed = True

        # Union of notes
        if include_note and hasattr(mutable, "setNote_"):
            winner_note = _cn_contact_note_safe(mutable)
            note_blocks: List[str] = [winner_note] if winner_note else []
            seen_blocks: Set[str] = {" ".join(winner_note.lower().split())} if winner_note else set()
            notes_added = False
            for dup in duplicate_cns:
                dup_note = _cn_contact_note_safe(dup)
                if not dup_note:
                    continue
                norm_block = " ".join(dup_note.lower().split())
                if norm_block in seen_blocks or (winner_note and norm_block in " ".join(winner_note.lower().split())):
                    continue
                seen_blocks.add(norm_block)
                note_blocks.append(dup_note)
                notes_added = True
            if notes_added:
                try:
                    note_key = getattr(Contacts, "CNContactNoteKey", None)
                    if (
                        note_key is None
                        or not hasattr(mutable, "isKeyAvailable_")
                        or mutable.isKeyAvailable_(note_key)
                    ):
                        mutable.setNote_("\n".join(note_blocks).strip())
                        changed = True
                except Exception:
                    pass

        # Copy imageData from a duplicate if winner lacks one
        if not _cn_contact_has_image(mutable):
            for dup in duplicate_cns:
                dup_img = _cn_contact_image_data(dup)
                if dup_img is not None:
                    try:
                        mutable.setImageData_(dup_img)
                        changed = True
                        break
                    except Exception:
                        continue

        return mutable, changed

    @staticmethod
    def _update_canonical_links_to_winner(
        canonical_contacts: List[CanonicalContact],
        cluster_ids: Set[str],
        winner_id: str,
        primary_is_icloud: bool = True,
    ) -> None:
        """Update macos/icloud source links on canonical contacts to point solely to `winner_id`."""
        clean_winner = str(winner_id or "").strip()
        if not clean_winner:
            return
        for c in canonical_contacts:
            touched = False
            macos_link = (c.links or {}).get("macos")
            macos_sa = str((c.source_accounts or {}).get("macos") or "").strip()
            if (macos_link is not None and str(macos_link.remote_id or "").strip() in cluster_ids) or (
                macos_sa in cluster_ids
            ):
                touched = True
            icloud_link = (c.links or {}).get("icloud")
            icloud_sa = str((c.source_accounts or {}).get("icloud") or "").strip()
            if (icloud_link is not None and str(icloud_link.remote_id or "").strip() in cluster_ids) or (
                icloud_sa in cluster_ids
            ):
                touched = True
            if not touched:
                continue

            c.source_accounts["macos"] = clean_winner
            if macos_link is not None:
                macos_link.remote_id = clean_winner
            else:
                c.links["macos"] = ProviderLink(provider="macos", remote_id=clean_winner)

            if primary_is_icloud:
                if (
                    not icloud_sa
                    or icloud_sa in cluster_ids
                    or icloud_sa.endswith(":ABPerson")
                ):
                    c.source_accounts["icloud"] = clean_winner
                if icloud_link is None:
                    c.links["icloud"] = ProviderLink(provider="icloud", remote_id=clean_winner)
                elif (
                    not str(icloud_link.remote_id or "").strip()
                    or str(icloud_link.remote_id or "").strip() in cluster_ids
                    or str(icloud_link.remote_id or "").strip().endswith(":ABPerson")
                ):
                    icloud_link.remote_id = clean_winner

    def consolidate_duplicate_icloud_contacts_sync(
        self,
        primary_container_id: str,
        canonical_contacts: Optional[List[CanonicalContact]] = None,
        skip_providers: Optional[Set[str]] = None,
    ) -> Dict[str, Any]:
        """Cluster and merge duplicate writable ABPerson records inside the primary writable iCloud container."""
        summary: Dict[str, Any] = {"clusters_merged": 0, "deleted_count": 0, "merged_map": {}}
        clean_cid = str(primary_container_id or "").strip()
        if not clean_cid or self._store is None or Contacts is None:
            return summary

        primary_is_icloud = self._is_icloud_primary_container(clean_cid)
        index = self._get_primary_container_index(clean_cid, force_refresh=True)
        primary_ids: Set[str] = set(index.get("ids") or set())
        if len(primary_ids) < 2:
            return summary

        emails_by_id: Dict[str, Set[str]] = index.get("emails_by_id") or {}
        phones_by_id: Dict[str, Set[str]] = index.get("phones_by_id") or {}
        names_by_id: Dict[str, List[str]] = index.get("names_by_id") or {}
        display_name_by_id: Dict[str, str] = index.get("display_name_by_id") or {}

        # Union-Find over primary container ABPerson IDs
        parent: Dict[str, str] = {cid: cid for cid in primary_ids}

        def _find(x: str) -> str:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def _union(a: str, b: str) -> None:
            ra, rb = _find(a), _find(b)
            if ra != rb:
                parent[rb] = ra

        canonical_list = list(canonical_contacts or [])
        canonical_primary_ids: Set[str] = set()
        cid_to_canonicals: Dict[str, List[CanonicalContact]] = {}

        # Grouping Rule 1: records mapping to the same canonical ContactsCraft contact_id
        for c in canonical_list:
            cand_rids = [
                rid
                for rid in self._collect_candidate_remote_ids(c, merged_id_map=self._merged_id_map)
                if rid in primary_ids
            ]
            run_rid = self._run_canonical_to_icloud_id.get(str(c.id))
            if run_rid and run_rid in primary_ids and run_rid not in cand_rids:
                cand_rids.append(run_rid)
            if not cand_rids:
                continue
            primary_rid = _resolve_macos_remote_id(c)
            if primary_rid and primary_rid in primary_ids:
                canonical_primary_ids.add(primary_rid)
            else:
                canonical_primary_ids.add(cand_rids[0])
            for rid in cand_rids:
                cid_to_canonicals.setdefault(rid, []).append(c)
            first_rid = cand_rids[0]
            for other_rid in cand_rids[1:]:
                _union(first_rid, other_rid)

        # Grouping Rule 2: exact same normalized full name AND
        # (overlapping normalized email OR overlapping last-10-digit phone OR
        #  one card is a strict subset with no conflicting emails/phones)
        name_buckets: Dict[str, List[str]] = {}
        for cid in primary_ids:
            for variant in names_by_id.get(cid) or []:
                if not variant:
                    continue
                bucket = name_buckets.setdefault(variant, [])
                if cid not in bucket:
                    bucket.append(cid)

        for _variant, bucket_cids in name_buckets.items():
            if len(bucket_cids) < 2:
                continue
            n = len(bucket_cids)
            for i in range(n):
                cid_a = bucket_cids[i]
                e_a = emails_by_id.get(cid_a, set())
                p_a = phones_by_id.get(cid_a, set())
                for j in range(i + 1, n):
                    cid_b = bucket_cids[j]
                    if _find(cid_a) == _find(cid_b):
                        continue
                    e_b = emails_by_id.get(cid_b, set())
                    p_b = phones_by_id.get(cid_b, set())
                    overlap_email = bool(e_a & e_b)
                    overlap_phone = bool(p_a & p_b)
                    subset_no_conflict = (e_a <= e_b and p_a <= p_b) or (e_b <= e_a and p_b <= p_a)
                    if overlap_email or overlap_phone or subset_no_conflict:
                        _union(cid_a, cid_b)

        clusters_map: Dict[str, List[str]] = {}
        for cid in primary_ids:
            clusters_map.setdefault(_find(cid), []).append(cid)
        dup_clusters = [cids for cids in clusters_map.values() if len(cids) >= 2]
        if not dup_clusters:
            return summary

        me_ids = self._get_me_contact_ids()

        # Enumerate writable CNGroup records strictly inside primary_container_id once.
        primary_groups_by_id: Dict[str, Any] = {}
        group_member_ids: Dict[str, Set[str]] = {}
        try:
            g_pred = Contacts.CNGroup.predicateForGroupsInContainerWithIdentifier_(clean_cid)
            cn_groups, g_err = self._store.groupsMatchingPredicate_error_(g_pred, None)
            if g_err is None and cn_groups:
                for cn_grp in cn_groups:
                    gid = str(cn_grp.identifier() or "").strip()
                    if not gid:
                        continue
                    primary_groups_by_id[gid] = cn_grp
                    group_member_ids[gid] = self._fetch_group_member_ids_ununified(gid)
        except Exception as exc:
            log_event(
                "WARN",
                "macos",
                "dedup",
                f"Could not inspect iCloud groups before duplicate consolidation: {exc}",
                details={"container_id": clean_cid},
                category="sync",
            )

        allowed_cids: Set[str] = set(index.get("container_ids") or ({clean_cid} if clean_cid else set()))

        for cluster_cids in dup_clusters:
            fetched: List[Tuple[str, Any, int]] = []
            for idx, cid in enumerate(cluster_cids):
                cn_obj = self._fetch_contact_for_mutation(
                    cid, container_id=clean_cid, allowed_container_ids=allowed_cids
                )
                if cn_obj is not None:
                    fetched.append((cid, cn_obj, idx))
            if len(fetched) < 2:
                continue

            def _candidate_score(item: Tuple[str, Any, int]) -> Tuple[int, int, int, int, int]:
                cid, cn_obj, orig_idx = item
                is_me = 1 if cid in me_ids else 0
                img_score = 1 if _cn_contact_has_image(cn_obj) else 0
                primary_score = 1 if cid in canonical_primary_ids else 0
                richness = 0
                try:
                    richness += len(cn_obj.emailAddresses() or [])
                    richness += len(cn_obj.phoneNumbers() or [])
                    richness += len(cn_obj.postalAddresses() or [])
                    if _cn_contact_note_safe(cn_obj):
                        richness += 1
                    if hasattr(cn_obj, "organizationName") and str(cn_obj.organizationName() or "").strip():
                        richness += 1
                    if hasattr(cn_obj, "jobTitle") and str(cn_obj.jobTitle() or "").strip():
                        richness += 1
                except Exception:
                    pass
                return (is_me, img_score, primary_score, richness, -orig_idx)

            ordered = sorted(fetched, key=_candidate_score, reverse=True)
            readonly_ids: Set[str] = set()
            winner_id: Optional[str] = None
            winner_cn: Any = None
            dup_entries: List[Tuple[str, Any]] = []

            # Pick first writable winner (skipping read-only records like My Card / Code=206).
            for cand_idx, (cand_id, cand_cn, _orig) in enumerate(ordered):
                if cand_id in readonly_ids:
                    continue
                remaining = [
                    (oid, ocn)
                    for oidx, (oid, ocn, _) in enumerate(ordered)
                    if oidx != cand_idx and oid not in readonly_ids and oid not in me_ids
                ]
                if not remaining:
                    break
                dup_cns = [ocn for _, ocn in remaining]
                merged_mut, changed = self._merge_cn_contacts_into_winner(
                    cand_cn, dup_cns, include_note=True
                )
                save_ok = True
                if changed:
                    req = Contacts.CNSaveRequest.alloc().init()
                    req.updateContact_(merged_mut)
                    try:
                        saved, err = self._store.executeSaveRequest_error_(req, None)
                    except Exception as exc:
                        saved, err = False, exc
                    if (not saved or err is not None) and err is not None:
                        pre_skip = _is_skippable_macos_save_error(err)
                        err_low = str(err).lower()
                        if pre_skip not in ("skipped_read_only", "read_only_record", "read_only_container") and (
                            "code=102" in err_low or "unauthorized" in err_low or "note" in err_low
                        ):
                            merged_mut, changed_nn = self._merge_cn_contacts_into_winner(
                                cand_cn, dup_cns, include_note=False
                            )
                            if changed_nn:
                                retry_req = Contacts.CNSaveRequest.alloc().init()
                                retry_req.updateContact_(merged_mut)
                                try:
                                    saved, err = self._store.executeSaveRequest_error_(retry_req, None)
                                except Exception as exc:
                                    saved, err = False, exc
                            else:
                                saved, err = True, None
                    if not saved or err is not None:
                        skip_reason = _is_skippable_macos_save_error(err)
                        if skip_reason in ("skipped_read_only", "read_only_record", "read_only_container"):
                            readonly_ids.add(cand_id)
                            save_ok = False
                            continue
                        log_event(
                            "WARN",
                            "macos",
                            "dedup",
                            f"Skipping duplicate merge for '{display_name_by_id.get(cand_id, cand_id)}': failed updating winner {cand_id}: {err}",
                            details={"winner_id": cand_id, "error": str(err)},
                            category="sync",
                        )
                        save_ok = False
                        break
                if save_ok:
                    winner_id = cand_id
                    winner_cn = (
                        self._fetch_contact_for_mutation(
                            cand_id, container_id=clean_cid, allowed_container_ids=allowed_cids
                        )
                        or cand_cn
                    )
                    dup_entries = remaining
                    break

            if not winner_id or not dup_entries:
                continue

            # Merge writable iCloud CNGroup memberships from duplicates onto winner.
            dup_id_set = {did for did, _ in dup_entries}
            for gid, cn_grp in primary_groups_by_id.items():
                members = group_member_ids.get(gid, set())
                if winner_id in members:
                    continue
                if not (members & dup_id_set):
                    continue
                try:
                    add_m_req = Contacts.CNSaveRequest.alloc().init()
                    add_m_req.addMember_toGroup_(winner_cn, cn_grp)
                    m_ok, m_err = self._store.executeSaveRequest_error_(add_m_req, None)
                    if m_ok and m_err is None:
                        members.add(winner_id)
                except Exception:
                    pass

            # Delete redundant duplicate ABPerson records via CNSaveRequest.deleteContact_.
            deleted_dup_ids: List[str] = []
            for dup_id, dup_cn in dup_entries:
                if dup_id in me_ids or dup_id == winner_id:
                    continue
                del_req = Contacts.CNSaveRequest.alloc().init()
                del_req.deleteContact_(dup_cn.mutableCopy())
                try:
                    d_ok, d_err = self._store.executeSaveRequest_error_(del_req, None)
                except Exception as exc:
                    d_ok, d_err = False, exc
                if d_ok and d_err is None:
                    deleted_dup_ids.append(dup_id)
                else:
                    skip_reason = _is_skippable_macos_save_error(d_err)
                    if skip_reason == "record_not_found":
                        deleted_dup_ids.append(dup_id)
                    elif skip_reason in ("skipped_read_only", "read_only_record", "read_only_container"):
                        log_event(
                            "INFO",
                            "macos",
                            "dedup",
                            f"Skipping read-only duplicate iCloud card {dup_id} ({skip_reason})",
                            details={"duplicate_id": dup_id, "winner_id": winner_id, "reason": skip_reason},
                            category="sync",
                        )
                    else:
                        log_event(
                            "WARN",
                            "macos",
                            "dedup",
                            f"Failed deleting duplicate iCloud card {dup_id}: {d_err}",
                            details={"duplicate_id": dup_id, "winner_id": winner_id, "error": str(d_err)},
                            category="sync",
                        )

            if not deleted_dup_ids:
                continue

            summary["clusters_merged"] += 1
            summary["deleted_count"] += len(deleted_dup_ids)
            cluster_all_ids = {winner_id} | set(deleted_dup_ids)
            for did in deleted_dup_ids:
                self._merged_id_map[did] = winner_id
                summary["merged_map"][did] = winner_id
                if self._writable_ids_cache is not None:
                    self._writable_ids_cache.discard(did)

            # Update canonical contacts' macos/icloud source links to surviving winner only.
            affected_canonicals: List[CanonicalContact] = []
            seen_canon_ids: Set[str] = set()
            for cid in cluster_all_ids:
                for c in cid_to_canonicals.get(cid, []):
                    c_key = str(c.id)
                    if c_key not in seen_canon_ids:
                        seen_canon_ids.add(c_key)
                        affected_canonicals.append(c)
                        self._run_canonical_to_icloud_id[c_key] = winner_id
            if affected_canonicals:
                self._update_canonical_links_to_winner(
                    affected_canonicals,
                    cluster_all_ids,
                    winner_id,
                    primary_is_icloud=primary_is_icloud,
                )

            display_name = display_name_by_id.get(winner_id) or "Unnamed Contact"
            log_event(
                "INFO",
                "macos",
                "dedup",
                f"Merged {len(deleted_dup_ids)} duplicate iCloud card(s) for '{display_name}' into {winner_id}",
                details={
                    "winner_id": winner_id,
                    "merged_count": len(deleted_dup_ids),
                    "deleted_ids": deleted_dup_ids,
                    "container_id": clean_cid,
                },
                category="sync",
            )

        if summary["deleted_count"] > 0:
            self._get_primary_container_index(clean_cid, force_refresh=True)
        return summary

    def _consolidate_matched_duplicate_cards(
        self,
        primary_container_id: str,
        candidate_ids: List[str],
        contact: CanonicalContact,
        link: Optional[ProviderLink] = None,
        allowed_container_ids: Optional[Set[str]] = None,
    ) -> Optional[str]:
        """Merge and delete redundant iCloud/local cards when multiple cards match `contact`."""
        clean_cid = str(primary_container_id or "").strip()
        unique_ids: List[str] = []
        seen: Set[str] = set()
        for raw in candidate_ids:
            cid = str(raw or "").strip()
            if cid and cid not in seen:
                seen.add(cid)
                unique_ids.append(cid)
        if not unique_ids:
            return None
        if len(unique_ids) == 1 or self._store is None or Contacts is None or not clean_cid:
            return unique_ids[0]

        allowed_cids: Set[str] = (
            set(allowed_container_ids)
            if allowed_container_ids
            else set(self._resolve_writable_membership_container_ids(clean_cid))
        )
        me_ids = self._get_me_contact_ids()
        preferred_rids = set(
            self._collect_candidate_remote_ids(contact, link=link, merged_id_map=self._merged_id_map)
        )

        fetched: List[Tuple[str, Any, int]] = []
        for idx, cid in enumerate(unique_ids):
            cn_obj = self._fetch_contact_for_mutation(
                cid, container_id=clean_cid, allowed_container_ids=allowed_cids
            )
            if cn_obj is not None:
                fetched.append((cid, cn_obj, idx))
        if not fetched:
            return unique_ids[0]
        if len(fetched) == 1:
            return fetched[0][0]

        def _score(item: Tuple[str, Any, int]) -> Tuple[int, int, int, int, int]:
            cid, cn_obj, orig_idx = item
            is_me = 1 if cid in me_ids else 0
            img_score = 1 if _cn_contact_has_image(cn_obj) else 0
            pref_score = 1 if cid in preferred_rids else 0
            richness = 0
            try:
                richness += len(cn_obj.emailAddresses() or [])
                richness += len(cn_obj.phoneNumbers() or [])
                richness += len(cn_obj.postalAddresses() or [])
                if _cn_contact_note_safe(cn_obj):
                    richness += 1
            except Exception:
                pass
            return (is_me, img_score, pref_score, richness, -orig_idx)

        ordered = sorted(fetched, key=_score, reverse=True)
        readonly_ids: Set[str] = set()
        winner_id: Optional[str] = None
        winner_cn: Any = None
        dup_entries: List[Tuple[str, Any]] = []

        for cand_idx, (cand_id, cand_cn, _orig) in enumerate(ordered):
            if cand_id in readonly_ids:
                continue
            remaining = [
                (oid, ocn)
                for oidx, (oid, ocn, _) in enumerate(ordered)
                if oidx != cand_idx and oid not in readonly_ids and oid not in me_ids
            ]
            if not remaining:
                winner_id = cand_id
                winner_cn = cand_cn
                break
            dup_cns = [ocn for _, ocn in remaining]
            merged_mut, changed = self._merge_cn_contacts_into_winner(cand_cn, dup_cns, include_note=True)
            if changed:
                req = Contacts.CNSaveRequest.alloc().init()
                req.updateContact_(merged_mut)
                try:
                    saved, err = self._store.executeSaveRequest_error_(req, None)
                except Exception as exc:
                    saved, err = False, exc
                if (not saved or err is not None) and err is not None:
                    pre_skip = _is_skippable_macos_save_error(err)
                    err_low = str(err).lower()
                    if pre_skip not in ("skipped_read_only", "read_only_record", "read_only_container") and (
                        "code=102" in err_low or "unauthorized" in err_low or "note" in err_low
                    ):
                        merged_mut, changed_nn = self._merge_cn_contacts_into_winner(
                            cand_cn, dup_cns, include_note=False
                        )
                        if changed_nn:
                            retry_req = Contacts.CNSaveRequest.alloc().init()
                            retry_req.updateContact_(merged_mut)
                            try:
                                saved, err = self._store.executeSaveRequest_error_(retry_req, None)
                            except Exception as exc:
                                saved, err = False, exc
                        else:
                            saved, err = True, None
                if not saved or err is not None:
                    skip_reason = _is_skippable_macos_save_error(err)
                    if skip_reason in ("skipped_read_only", "read_only_record", "read_only_container"):
                        readonly_ids.add(cand_id)
                        continue
                    continue
            winner_id = cand_id
            winner_cn = (
                self._fetch_contact_for_mutation(
                    cand_id, container_id=clean_cid, allowed_container_ids=allowed_cids
                )
                or cand_cn
            )
            dup_entries = remaining
            break

        if not winner_id:
            return ordered[0][0]

        if dup_entries and winner_cn is not None:
            try:
                g_pred = Contacts.CNGroup.predicateForGroupsInContainerWithIdentifier_(clean_cid)
                cn_groups, g_err = self._store.groupsMatchingPredicate_error_(g_pred, None)
                dup_id_set = {did for did, _ in dup_entries}
                if g_err is None and cn_groups:
                    for cn_grp in cn_groups:
                        gid = str(cn_grp.identifier() or "").strip()
                        if not gid:
                            continue
                        members = self._fetch_group_member_ids_ununified(gid)
                        if winner_id in members or not (members & dup_id_set):
                            continue
                        try:
                            add_m_req = Contacts.CNSaveRequest.alloc().init()
                            add_m_req.addMember_toGroup_(winner_cn, cn_grp)
                            self._store.executeSaveRequest_error_(add_m_req, None)
                        except Exception:
                            pass
            except Exception:
                pass

        deleted_dup_ids: List[str] = []
        for dup_id, dup_cn in dup_entries:
            if dup_id in me_ids or dup_id == winner_id:
                continue
            del_req = Contacts.CNSaveRequest.alloc().init()
            del_req.deleteContact_(dup_cn.mutableCopy())
            try:
                d_ok, d_err = self._store.executeSaveRequest_error_(del_req, None)
            except Exception as exc:
                d_ok, d_err = False, exc
            if d_ok and d_err is None:
                deleted_dup_ids.append(dup_id)
            else:
                skip_reason = _is_skippable_macos_save_error(d_err)
                if skip_reason == "record_not_found":
                    deleted_dup_ids.append(dup_id)

        if deleted_dup_ids:
            cluster_all_ids = {winner_id} | set(deleted_dup_ids)
            for did in deleted_dup_ids:
                self._merged_id_map[did] = winner_id
                if self._writable_ids_cache is not None:
                    self._writable_ids_cache.discard(did)
            self._run_canonical_to_icloud_id[str(contact.id)] = winner_id
            self._update_canonical_links_to_winner(
                [contact],
                cluster_all_ids,
                winner_id,
                primary_is_icloud=self._is_icloud_primary_container(clean_cid),
            )
            self._get_primary_container_index(clean_cid, force_refresh=True)
            cname = (
                getattr(contact, "full_name", None)
                or f"{contact.first_name or ''} {contact.last_name or ''}".strip()
                or str(contact.id)
            )
            log_event(
                "INFO",
                "macos",
                "dedup",
                f"Merged {len(deleted_dup_ids)} duplicate macOS card(s) for '{cname}' into {winner_id}",
                details={
                    "winner_id": winner_id,
                    "deleted_ids": deleted_dup_ids,
                    "container_id": clean_cid,
                },
                category="sync",
            )
        return winner_id

    def _enumerate_writable_contact_ids(
        self,
        skip_providers: Optional[Set[str]] = None,
        preferred_container_id: Optional[str] = None,
        ttl_seconds: float = 30.0,
    ) -> Optional[Set[str]]:
        """Enumerate non-unified contact identifiers strictly inside the primary writable container."""
        if self._store is None or Contacts is None:
            return None
        ok, _ = self.ensure_access(request_if_needed=False)
        if not ok:
            return None
        primary_cid = self._get_primary_writable_container_id_safe(
            preferred_id=preferred_container_id,
            skip_providers=skip_providers,
        )
        if not primary_cid:
            return set()
        index = self._get_primary_container_index(primary_cid, ttl_seconds=ttl_seconds)
        writable_ids = set(index["ids"])
        self._writable_ids_cache_key = (
            tuple(sorted(str(p).strip().lower() for p in (skip_providers or set()) if str(p).strip())),
            primary_cid,
        )
        self._writable_ids_cache_ts = time.monotonic()
        self._writable_ids_cache = writable_ids
        return writable_ids

    def get_primary_writable_contact_ids(
        self,
        credentials: Optional[Dict[str, Any]] = None,
    ) -> Optional[Set[str]]:
        """Return non-unified contact identifiers in the primary writable iCloud/Local container."""
        container_id = credentials.get("container_id") if isinstance(credentials, dict) else None
        raw_skip = credentials.get("skip_providers") if isinstance(credentials, dict) else None
        skip_providers: Set[str] = set()
        if isinstance(raw_skip, (list, set, tuple)):
            skip_providers = {str(p).strip().lower() for p in raw_skip if str(p).strip()}
        return self._enumerate_writable_contact_ids(
            skip_providers=skip_providers,
            preferred_container_id=container_id,
        )

    def describe_primary_writable_container(
        self,
        credentials: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Resolve and describe the primary writable CNContainer (name, identifier, type)."""
        self._reset_push_run_state()
        ok, msg = self.ensure_access(request_if_needed=False)
        if not ok or self._store is None:
            raise RuntimeError(msg)
        container_id = credentials.get("container_id") if isinstance(credentials, dict) else None
        raw_skip = credentials.get("skip_providers") if isinstance(credentials, dict) else None
        skip_providers: Set[str] = set()
        if isinstance(raw_skip, (list, set, tuple)):
            skip_providers = {str(p).strip().lower() for p in raw_skip if str(p).strip()}
        primary_cid = self._resolve_primary_writable_container_id(
            preferred_id=container_id,
            skip_providers=skip_providers,
        )
        try:
            default_id = str(self._store.defaultContainerIdentifier() or "").strip()
        except Exception:
            default_id = ""
        cname = "Unnamed"
        ctype_code = 0
        ctype_name = "unassigned"
        try:
            containers, err = self._store.containersMatchingPredicate_error_(None, None)
            if err is None and containers:
                for c in containers:
                    if str(c.identifier() or "").strip() == primary_cid:
                        cname = str(c.name() or "").strip() or "Unnamed"
                        try:
                            ctype_code = int(c.type())
                        except Exception:
                            ctype_code = 0
                        ctype_name = _container_type_name(ctype_code)
                        break
        except Exception:
            pass
        return {
            "name": cname,
            "identifier": primary_cid,
            "type": ctype_name,
            "type_code": ctype_code,
            "is_default": bool(default_id and primary_cid == default_id),
        }

    def _resolve_writable_container_id(
        self,
        preferred_id: Optional[str] = None,
        skip_providers: Optional[Set[str]] = None,
    ) -> str:
        return self._resolve_primary_writable_container_id(
            preferred_id=preferred_id,
            skip_providers=skip_providers,
        )

    def _inspect_contact_writability(
        self,
        identifier: str,
        skip_providers: Optional[Set[str]] = None,
    ) -> Tuple[Optional[bool], Optional[str]]:
        """Check whether a contact belongs to a writable, non-mirrored macOS container."""
        try:
            pred = Contacts.CNContainer.predicateForContainerOfContactWithIdentifier_(identifier)
            containers, err = self._store.containersMatchingPredicate_error_(pred, None)
            if err is not None or not containers:
                return None, None
            try:
                default_id = str(self._store.defaultContainerIdentifier() or "").strip()
            except Exception:
                default_id = ""

            writable_count = 0
            non_writable_reasons: List[str] = []
            for c in containers:
                if self._is_writable_container(
                    c, skip_providers=skip_providers, default_container_id=default_id
                ):
                    writable_count += 1
                    continue
                cname = str(c.name() or "Unknown").strip()
                try:
                    ctype = int(c.type())
                except Exception:
                    ctype = 0
                ctype_name = _container_type_name(ctype)
                hint = _infer_provider_hint(
                    cname, ctype_name, is_default=bool(default_id and str(c.identifier() or "") == default_id)
                )
                if hint in ("google", "m365") or (skip_providers and hint and hint in skip_providers):
                    non_writable_reasons.append(f"mirrored_{hint}_container")
                elif ctype == getattr(Contacts, "CNContainerTypeExchange", 2):
                    non_writable_reasons.append("exchange_readonly_container")
                else:
                    non_writable_reasons.append(f"readonly_container({cname})")

            if writable_count == 0:
                return False, non_writable_reasons[0] if non_writable_reasons else "readonly_container"
            return True, None
        except Exception:
            return None, None

    def _contact_in_writable_container(
        self,
        identifier: str,
        skip_providers: Optional[Set[str]] = None,
    ) -> Optional[bool]:
        writable, _ = self._inspect_contact_writability(identifier, skip_providers=skip_providers)
        return writable

    def _get_contact_container_id(self, identifier: str) -> Optional[str]:
        clean_id = str(identifier or "").strip()
        if not clean_id or self._store is None or Contacts is None:
            return None
        try:
            pred = Contacts.CNContainer.predicateForContainerOfContactWithIdentifier_(clean_id)
            containers, err = self._store.containersMatchingPredicate_error_(pred, None)
            if err is not None or not containers:
                return None
            cid = str(containers[0].identifier() or "").strip()
            return cid or None
        except Exception:
            return None

    def _fetch_contact_for_mutation(
        self,
        identifier: str,
        container_id: Optional[str] = None,
        allowed_container_ids: Optional[Set[str]] = None,
    ) -> Optional[Any]:
        """Fetch a single non-unified CNContact by identifier, verifying writable container ownership."""
        clean_id = str(identifier or "").strip()
        clean_cid = str(container_id or "").strip()
        if not clean_id or self._store is None or Contacts is None:
            return None
        allowed_cids: Set[str] = set()
        if allowed_container_ids:
            allowed_cids.update(str(x).strip() for x in allowed_container_ids if str(x).strip())
        if clean_cid:
            allowed_cids.add(clean_cid)
            if not allowed_container_ids:
                allowed_cids.update(self._resolve_writable_membership_container_ids(clean_cid))
        if allowed_cids:
            owner_cid = self._get_contact_container_id(clean_id)
            if owner_cid and owner_cid not in allowed_cids:
                return None
        for include_note in (True, False):
            keys = self._keys_to_fetch(include_note=include_note, full=True)
            try:
                fetch_req = Contacts.CNContactFetchRequest.alloc().initWithKeysToFetch_(keys)
                fetch_req.setUnifyResults_(False)
                fetch_req.setPredicate_(
                    Contacts.CNContact.predicateForContactsWithIdentifiers_([clean_id])
                )
                found: List[Any] = []

                def _collect(cn_contact: Any, _stop: Any) -> None:
                    found.append(cn_contact)

                res = self._store.enumerateContactsWithFetchRequest_error_usingBlock_(
                    fetch_req, None, _collect
                )
                err = res[1] if isinstance(res, tuple) and len(res) > 1 else None
                if found:
                    return found[0]
                if err is not None and hasattr(err, "code") and int(err.code()) == 200:
                    return None
            except Exception:
                if not include_note:
                    return None
                continue
        return None

    def _fetch_all_containers_raw(self) -> List[Any]:
        if self._store is None:
            return []
        if hasattr(self._store, "containersMatchingPredicate_error_"):
            containers, err = self._store.containersMatchingPredicate_error_(None, None)
            if err is not None:
                return []
            return list(containers or [])
        if hasattr(self._store, "containersMatchingPredicate_"):
            return list(self._store.containersMatchingPredicate_(None) or [])
        return []

    def inspect_containers(
        self,
        request_if_needed: bool = False,
        include_empty: bool = False,
    ) -> List[Dict[str, Any]]:
        if not self.is_available() or self._store is None:
            return []
        ok, msg = self.ensure_access(request_if_needed=request_if_needed)
        if not ok:
            if request_if_needed:
                raise RuntimeError(msg)
            return []
        containers = self._fetch_all_containers_raw()
        try:
            default_id = str(self._store.defaultContainerIdentifier() or "").strip()
        except Exception:
            default_id = ""
        id_key = getattr(Contacts, "CNContactIdentifierKey", None)
        results: List[Dict[str, Any]] = []
        for c in containers:
            cid = str(c.identifier() or "").strip()
            if not cid:
                continue
            raw_name = str(c.name() or "").strip()
            is_default = bool(default_id and cid == default_id)
            try:
                ctype_int = int(c.type())
            except Exception:
                ctype_int = 0
            ctype_name = _container_type_name(ctype_int)
            friendly = _classify_container(raw_name, ctype_int, is_default=is_default)
            hint = _infer_provider_hint(raw_name, ctype_name, is_default=is_default)
            label = _container_display_label(friendly, ctype_name, hint)
            count = 0
            if id_key is not None:
                try:
                    pred = Contacts.CNContact.predicateForContactsInContainerWithIdentifier_(cid)
                    items, err = self._store.unifiedContactsMatchingPredicate_keysToFetch_error_(pred, [id_key], None)
                    if err is None and items is not None:
                        count = len(items)
                except Exception:
                    count = 0
            is_empty = count == 0
            results.append(
                {
                    "id": cid,
                    "identifier": cid,
                    "name": friendly,
                    "raw_name": raw_name or friendly,
                    "type": ctype_name,
                    "contact_count": count,
                    "provider_hint": hint,
                    "display_label": label,
                    "is_default": is_default,
                    "is_empty": is_empty,
                }
            )
        if not include_empty:
            results = [r for r in results if not (r["is_empty"] and not r["is_default"])]
        _disambiguate_container_labels(results)
        return results

    def list_containers(self) -> List[Dict[str, Any]]:
        return self.inspect_containers(request_if_needed=True)

    def _cn_to_record(
        self,
        cn: Any,
        container_name: Optional[str] = None,
        known_group_names: Optional[Set[str]] = None,
    ) -> Optional[RemoteContactRecord]:
        if cn is None:
            return None
        cn_group_cls = getattr(Contacts, "CNGroup", None) if Contacts is not None else None
        if cn_group_cls is not None and isinstance(cn, cn_group_cls):
            return None
        if not hasattr(cn, "givenName") or not hasattr(cn, "familyName"):
            return None

        first, last = str(cn.givenName() or "").strip(), str(cn.familyName() or "").strip()
        nick = str(cn.nickname() or "").strip() or None
        org_name = str(cn.organizationName() or "").strip()
        emails: List[EmailEntry] = []
        for lv in cn.emailAddresses() or []:
            val = str(lv.value() or "").strip()
            if val:
                try:
                    emails.append(EmailEntry(label=_clean_label(lv.label(), "Other"), email=val))
                except Exception:
                    pass
        phones = [
            PhoneEntry(label=_clean_label(lv.label(), "Mobile"), number=str(lv.value().stringValue() or "").strip())
            for lv in (cn.phoneNumbers() or []) if lv.value() and str(lv.value().stringValue() or "").strip()
        ]
        addresses = [
            AddressEntry(
                label=_clean_label(lv.label(), "Home"),
                street=str(lv.value().street() or "").strip() or None,
                city=str(lv.value().city() or "").strip() or None,
                state=str(lv.value().state() or "").strip() or None,
                zip=str(lv.value().postalCode() or "").strip() or None,
                country=str(lv.value().country() or "").strip() or None,
            )
            for lv in (cn.postalAddresses() or []) if lv.value()
        ]
        note_parts = [p for p in [
            f"Account: {container_name}" if container_name else "",
            f"Company: {org_name}" if org_name else "",
            f"Title: {str(cn.jobTitle() or '').strip()}" if str(cn.jobTitle() or "").strip() else "",
            str(cn.note() or "").strip() if (Contacts is not None and cn.isKeyAvailable_(Contacts.CNContactNoteKey)) else "",
        ] if p]

        # Reject nameless/empty placeholders and group-stub records (e.g. "Unknown videochat",
        # "Unknown Speed", "Unknown Dog Walker", "Unknown Partners").
        if not first and not last and not emails and not phones:
            return None
        group_name_set = {g.strip().lower() for g in (known_group_names or set()) if g and g.strip()}
        group_name_set.update({"videochat", "speed", "dog walker", "partners"})
        if not emails and not phones:
            if not first:
                return None
            if first.lower() == "unknown" and (not last or last.lower() in group_name_set):
                return None
            if not last and first.lower() in group_name_set and not addresses and not org_name:
                return None

        resolved_first = first
        resolved_last = last
        if not resolved_first:
            if emails:
                resolved_first = str(emails[0].email).split("@")[0]
            elif resolved_last:
                resolved_first = resolved_last
                resolved_last = ""
            elif org_name:
                resolved_first = org_name
            elif phones:
                resolved_first = phones[0].number
            else:
                return None

        avatar_bytes: Optional[bytes] = None
        avatar_hash: Optional[str] = None
        avatar_width: Optional[int] = None
        avatar_height: Optional[int] = None
        try:
            img_key = getattr(Contacts, "CNContactImageDataKey", None)
            if img_key is not None and cn.isKeyAvailable_(img_key):
                raw_img = cn.imageData()
                if raw_img:
                    orig_bytes, w, h = normalize_original_avatar_bytes(bytes(raw_img))
                    avatar_bytes = orig_bytes
                    avatar_hash = compute_avatar_hash(orig_bytes)
                    avatar_width = w
                    avatar_height = h
        except Exception:
            pass
        return RemoteContactRecord(
            provider="macos", remote_id=str(cn.identifier()),
            first_name=resolved_first,
            last_name=resolved_last, nick_name=nick, emails=emails, phones=phones, addresses=addresses,
            notes="\n".join(note_parts) if note_parts else None,
            avatar_bytes=avatar_bytes,
            avatar_hash=avatar_hash,
            avatar_width=avatar_width,
            avatar_height=avatar_height,
        )

    def fetch_contacts_sync(self, skip_providers: Optional[Set[str]] = None) -> List[RemoteContactRecord]:
        ok, msg = self.ensure_access(request_if_needed=True)
        if not ok or self._store is None:
            raise RuntimeError(msg)
        records, seen_ids = [], set()
        skip_set = {str(p).strip().lower() for p in (skip_providers or set()) if str(p).strip()}
        known_group_names: Set[str] = set()
        try:
            all_cn_groups, g_err = self._store.groupsMatchingPredicate_error_(None, None)
            if g_err is None and all_cn_groups:
                for grp in all_cn_groups:
                    gname = str(grp.name() or "").strip().lower()
                    if gname:
                        known_group_names.add(gname)
        except Exception:
            pass
        all_containers = self.inspect_containers(request_if_needed=True, include_empty=True)
        containers: List[Dict[str, Any]] = []
        for cont in all_containers:
            if cont.get("is_empty"):
                continue
            hint = str(cont.get("provider_hint") or "").strip().lower()
            if hint and hint in skip_set:
                log_event(
                    "INFO",
                    "macos",
                    "pull",
                    f"Skipping macOS container '{cont.get('name')}' ({cont.get('type')}) because direct '{hint}' provider is enabled.",
                    details={"container_id": cont.get("identifier"), "provider_hint": hint},
                )
                continue
            containers.append(cont)
        for include_note in (True, False):
            keys = self._keys_to_fetch(include_note=include_note, full=False)
            try:
                for cont in containers:
                    fetch_req = Contacts.CNContactFetchRequest.alloc().initWithKeysToFetch_(keys)
                    fetch_req.setUnifyResults_(False)
                    fetch_req.setPredicate_(
                        Contacts.CNContact.predicateForContactsInContainerWithIdentifier_(cont["id"])
                    )
                    cont_items: List[Any] = []

                    def _collect_cont(cn_item: Any, _stop: Any) -> None:
                        cont_items.append(cn_item)

                    res = self._store.enumerateContactsWithFetchRequest_error_usingBlock_(
                        fetch_req, None, _collect_cont
                    )
                    err = res[1] if isinstance(res, tuple) and len(res) > 1 else None
                    if err is not None:
                        raise RuntimeError(str(err))
                    for cn in cont_items:
                        cid = str(cn.identifier())
                        if cid not in seen_ids:
                            rec = self._cn_to_record(
                                cn,
                                container_name=cont["name"],
                                known_group_names=known_group_names,
                            )
                            if rec is not None:
                                seen_ids.add(cid)
                                records.append(rec)
                if not all_containers:
                    req = Contacts.CNContactFetchRequest.alloc().initWithKeysToFetch_(keys)
                    req.setUnifyResults_(False)
                    def _blk(cn: Any, _stop: Any) -> None:
                        rec = self._cn_to_record(cn, known_group_names=known_group_names)
                        if rec is not None:
                            records.append(rec)
                    self._store.enumerateContactsWithFetchRequest_error_usingBlock_(req, None, _blk)
                return records
            except Exception:
                if not include_note:
                    raise
                records.clear()
                seen_ids.clear()
        return records

    def list_groups_sync(self) -> List[ContactGroup]:
        ok, msg = self.ensure_access(request_if_needed=True)
        if not ok or self._store is None:
            raise RuntimeError(msg)
        groups, err = self._store.groupsMatchingPredicate_error_(None, None)
        if err is not None or not groups:
            return []
        return [
            ContactGroup(
                id=uuid.uuid5(uuid.NAMESPACE_DNS, f"macos-group:{g.identifier()}"),
                name=str(g.name() or "Untitled Group").strip(),
                origin="sync",
                provider="macos",
                remote_id=str(g.identifier()),
                remote_ids={"macos": str(g.identifier())},
                members=[],
            )
            for g in groups
        ]

    def _populate_mutable_contact(
        self,
        mutable: Any,
        contact: CanonicalContact,
        include_note: bool = True,
    ) -> None:
        mutable.setGivenName_(str(contact.first_name or "").strip())
        mutable.setFamilyName_(str(contact.last_name or "").strip())
        mutable.setNickname_(str(contact.nick_name or "").strip())

        company = str(getattr(contact, "company", None) or "").strip()
        title = str(getattr(contact, "title", None) or "").strip()
        note_lines: List[str] = []
        for raw_line in str(contact.notes or "").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            low = line.lower()
            if low.startswith("account:"):
                continue
            if low.startswith("company:"):
                val = line.split(":", 1)[1].strip()
                if val and not company:
                    company = val
                continue
            if low.startswith("title:"):
                val = line.split(":", 1)[1].strip()
                if val and not title:
                    title = val
                continue
            note_lines.append(raw_line)

        if hasattr(mutable, "setOrganizationName_"):
            mutable.setOrganizationName_(company)
        if hasattr(mutable, "setJobTitle_"):
            mutable.setJobTitle_(title)
        note_text = "\n".join(note_lines).strip()
        if include_note and note_text and hasattr(mutable, "setNote_"):
            try:
                note_key = getattr(Contacts, "CNContactNoteKey", None)
                if (
                    note_key is None
                    or not hasattr(mutable, "isKeyAvailable_")
                    or mutable.isKeyAvailable_(note_key)
                ):
                    mutable.setNote_(note_text)
            except Exception:
                pass

        email_vals = []
        for e in contact.emails or []:
            val = str(getattr(e, "email", "") or "").strip()
            if not val:
                continue
            lv = Contacts.CNLabeledValue.labeledValueWithLabel_value_(_cn_label(getattr(e, "label", None)), val)
            if lv is not None:
                email_vals.append(lv)
        mutable.setEmailAddresses_(email_vals)

        phone_vals = []
        for p in contact.phones or []:
            num = str(getattr(p, "number", "") or "").strip()
            if not num:
                continue
            pn = Contacts.CNPhoneNumber.phoneNumberWithStringValue_(num)
            if pn is None:
                continue
            lv = Contacts.CNLabeledValue.labeledValueWithLabel_value_(_cn_label(getattr(p, "label", None), True), pn)
            if lv is not None:
                phone_vals.append(lv)
        mutable.setPhoneNumbers_(phone_vals)

        addr_vals = []
        for a in contact.addresses or []:
            street = str(getattr(a, "street", None) or "").strip()
            city = str(getattr(a, "city", None) or "").strip()
            state = str(getattr(a, "state", None) or "").strip()
            postal = str(getattr(a, "zip", None) or "").strip()
            country = str(getattr(a, "country", None) or "").strip()
            if not any((street, city, state, postal, country)):
                continue
            pa = Contacts.CNMutablePostalAddress.alloc().init()
            pa.setStreet_(street)
            pa.setCity_(city)
            pa.setState_(state)
            pa.setPostalCode_(postal)
            pa.setCountry_(country)
            lv = Contacts.CNLabeledValue.labeledValueWithLabel_value_(_cn_label(getattr(a, "label", None)), pa)
            if lv is not None:
                addr_vals.append(lv)
        mutable.setPostalAddresses_(addr_vals)

    def save_contact_sync(
        self,
        contact: CanonicalContact,
        link: Optional[ProviderLink] = None,
        container_id: Optional[str] = None,
        allow_create: bool = True,
        skip_providers: Optional[Set[str]] = None,
        writable_contact_ids: Optional[Set[str]] = None,
        sync_mode: Optional[str] = None,
        canonical_contacts: Optional[List[CanonicalContact]] = None,
    ) -> PushResult:
        ok, msg = self.ensure_access(request_if_needed=True)
        if not ok or self._store is None:
            raise RuntimeError(msg)

        contact_id = str(contact.id)
        contact_name = f"{contact.first_name or ''} {contact.last_name or ''}".strip() or "Unnamed Contact"
        primary_container_id = self._resolve_primary_writable_container_id(
            preferred_id=container_id,
            skip_providers=skip_providers,
        )
        if primary_container_id and primary_container_id not in self._logged_push_container_ids:
            self._logged_push_container_ids.add(primary_container_id)
            cinfo = self._resolved_primary_container_info.get(primary_container_id) or {}
            log_event(
                "INFO",
                "macos",
                "push",
                f"Resolved primary writable macOS container: name={cinfo.get('name', '')!r}, "
                f"identifier={primary_container_id}, type={cinfo.get('type', 0)}",
                details={
                    "name": cinfo.get("name", ""),
                    "identifier": primary_container_id,
                    "type": cinfo.get("type", 0),
                    "type_name": cinfo.get("type_name", "unknown"),
                },
                category="sync",
            )
        with self._cache_lock:
            add_cache = getattr(self, "_add_container_cache", {})
            if primary_container_id in add_cache:
                add_container_id = add_cache[primary_container_id]
            else:
                add_container_id = self._resolve_add_container_identifier(primary_container_id)
                add_cache[primary_container_id] = add_container_id
                self._add_container_cache = add_cache

            icloud_cache = getattr(self, "_is_icloud_container_cache", {})
            if primary_container_id in icloud_cache:
                primary_is_icloud = icloud_cache[primary_container_id]
            else:
                primary_is_icloud = self._is_icloud_primary_container(primary_container_id)
                icloud_cache[primary_container_id] = primary_is_icloud
                self._is_icloud_container_cache = icloud_cache

        norm_mode = str(sync_mode or "").strip().lower()
        is_write_mode = (
            norm_mode in ("two_way", "push", "push_only")
            if norm_mode
            else bool(allow_create)
        )

        # Auto-consolidate existing duplicate ABPerson records in the primary writable iCloud
        # container once per sync run (and whenever this contact maps to 2+ primary iCloud IDs).
        if is_write_mode and primary_container_id:
            if primary_container_id not in self._dedup_done_container_ids:
                self._dedup_done_container_ids.add(primary_container_id)
                dedup_canonicals: List[CanonicalContact] = list(canonical_contacts or [])
                if all(str(c.id) != contact_id for c in dedup_canonicals):
                    dedup_canonicals.append(contact)
                try:
                    self.consolidate_duplicate_icloud_contacts_sync(
                        primary_container_id=primary_container_id,
                        canonical_contacts=dedup_canonicals,
                        skip_providers=skip_providers,
                    )
                except Exception as dedup_exc:
                    log_event(
                        "WARN",
                        "macos",
                        "dedup",
                        f"Duplicate iCloud card consolidation encountered an error: {dedup_exc}",
                        details={"container_id": primary_container_id, "error": str(dedup_exc)},
                        category="sync",
                    )

        primary_index = self._get_primary_container_index(primary_container_id)
        primary_ids: Set[str] = primary_index["ids"]
        allowed_container_ids: Set[str] = set(
            primary_index.get("container_ids")
            or ([primary_container_id] if primary_container_id else [])
        )

        if is_write_mode and primary_container_id:
            pre_matched_ids = self._find_matching_primary_contact_ids(
                contact,
                primary_index,
                link=link,
                merged_id_map=self._merged_id_map,
            )
            if len(pre_matched_ids) >= 2:
                try:
                    self._consolidate_matched_duplicate_cards(
                        primary_container_id,
                        pre_matched_ids,
                        contact,
                        link=link,
                        allowed_container_ids=allowed_container_ids,
                    )
                    primary_index = self._get_primary_container_index(primary_container_id)
                    primary_ids = primary_index["ids"]
                    allowed_container_ids = set(
                        primary_index.get("container_ids")
                        or ([primary_container_id] if primary_container_id else [])
                    )
                except Exception as dedup_exc:
                    log_event(
                        "WARN",
                        "macos",
                        "dedup",
                        f"Per-contact duplicate iCloud card consolidation failed for '{contact_name}': {dedup_exc}",
                        details={"contact_id": contact_id, "error": str(dedup_exc)},
                        category="sync",
                    )

        remote_id = _resolve_macos_remote_id(contact, link)
        if remote_id and remote_id in self._merged_id_map:
            remote_id = self._merged_id_map[remote_id]
        target_remote_id: Optional[str] = None
        redirected_from_non_primary = False
        mutable, is_update = None, False
        synced_avatar_hash: Optional[str] = link.last_synced_avatar_hash if link else None

        def _rebind_macos_remote_id(
            new_rid: str,
            avatar_hash: Optional[str] = None,
            replace_icloud: bool = False,
        ) -> None:
            clean_new = str(new_rid or "").strip()
            if not clean_new:
                return
            contact.source_accounts["macos"] = clean_new
            if link is not None:
                link.remote_id = clean_new
            existing_macos_link = contact.links.get("macos")
            if existing_macos_link is not None:
                existing_macos_link.remote_id = clean_new
                if avatar_hash is not None:
                    existing_macos_link.last_synced_avatar_hash = avatar_hash
            else:
                contact.links["macos"] = ProviderLink(
                    provider="macos",
                    remote_id=clean_new,
                    last_synced_avatar_hash=avatar_hash,
                )
            if primary_is_icloud:
                cur_icloud_sa = str(contact.source_accounts.get("icloud") or "").strip()
                if (
                    not cur_icloud_sa
                    or cur_icloud_sa in self._merged_id_map
                    or (replace_icloud and cur_icloud_sa.endswith(":ABPerson"))
                ):
                    contact.source_accounts["icloud"] = clean_new
                existing_icloud_link = contact.links.get("icloud")
                cur_icloud_rid = (
                    str(existing_icloud_link.remote_id or "").strip()
                    if existing_icloud_link is not None
                    else ""
                )
                if existing_icloud_link is None or not cur_icloud_rid:
                    contact.links["icloud"] = ProviderLink(
                        provider="icloud",
                        remote_id=clean_new,
                        last_synced_avatar_hash=avatar_hash,
                    )
                elif (
                    cur_icloud_rid in self._merged_id_map
                    or (replace_icloud and cur_icloud_rid.endswith(":ABPerson"))
                ):
                    existing_icloud_link.remote_id = clean_new
                    if avatar_hash is not None:
                        existing_icloud_link.last_synced_avatar_hash = avatar_hash

        # Prevent adding the same canonical contact twice in one sync run.
        run_existing_id = self._run_canonical_to_icloud_id.get(contact_id)
        if run_existing_id and run_existing_id in self._merged_id_map:
            run_existing_id = self._merged_id_map[run_existing_id]
        if run_existing_id and run_existing_id in primary_ids:
            target_remote_id = run_existing_id
            remote_id = run_existing_id
            _rebind_macos_remote_id(run_existing_id, replace_icloud=True)
        elif remote_id and remote_id in primary_ids:
            target_remote_id = remote_id
            _rebind_macos_remote_id(remote_id, replace_icloud=True)
        else:
            if remote_id:
                redirected_from_non_primary = True
                log_event(
                    "INFO",
                    "macos",
                    "push",
                    f"Stored macOS remote_id={remote_id} for '{contact_name}' is outside primary writable container {primary_container_id}; matching or creating in primary writable container.",
                    details={
                        "contact_id": contact_id,
                        "stale_remote_id": remote_id,
                        "primary_container_id": primary_container_id,
                    },
                )
            matched_cids = self._find_matching_primary_contact_ids(
                contact,
                primary_index,
                link=link,
                merged_id_map=self._merged_id_map,
            )
            matched_id: Optional[str] = None
            if len(matched_cids) >= 2 and is_write_mode and primary_container_id:
                matched_id = self._consolidate_matched_duplicate_cards(
                    primary_container_id,
                    matched_cids,
                    contact,
                    link=link,
                    allowed_container_ids=allowed_container_ids,
                )
                primary_index = self._get_primary_container_index(primary_container_id)
                primary_ids = primary_index["ids"]
            if not matched_id:
                matched_id = self._match_primary_contact_id(
                    contact,
                    primary_index,
                    link=link,
                    merged_id_map=self._merged_id_map,
                )
            if matched_id:
                target_remote_id = matched_id
                remote_id = matched_id
                # Replace stale/missing remote_id in memory and source_links BEFORE updating fields/photo.
                _rebind_macos_remote_id(matched_id, replace_icloud=True)
            else:
                # Discard stale non-primary remote_id so we never target a mirrored container.
                remote_id = None

        if target_remote_id:
            existing = self._fetch_contact_for_mutation(
                target_remote_id,
                container_id=primary_container_id,
                allowed_container_ids=allowed_container_ids,
            )
            if existing is not None:
                mutable, is_update = existing.mutableCopy(), True
                self.matched_or_created_icloud_ids.add(target_remote_id)
                self._run_canonical_to_icloud_id[contact_id] = target_remote_id
            else:
                target_remote_id = None
                remote_id = None

        # Final pre-creation duplicate guard: never create a duplicate if this canonical contact
        # was already matched/created in this run or now matches an existing primary iCloud card.
        if mutable is None:
            guard_cids = self._find_matching_primary_contact_ids(
                contact,
                primary_index,
                link=link,
                merged_id_map=self._merged_id_map,
            )
            guard_rid = self._run_canonical_to_icloud_id.get(contact_id)
            if not guard_rid and len(guard_cids) >= 2 and is_write_mode and primary_container_id:
                guard_rid = self._consolidate_matched_duplicate_cards(
                    primary_container_id,
                    guard_cids,
                    contact,
                    link=link,
                    allowed_container_ids=allowed_container_ids,
                )
                primary_index = self._get_primary_container_index(primary_container_id)
                primary_ids = primary_index["ids"]
            if not guard_rid:
                guard_rid = self._match_primary_contact_id(
                    contact,
                    primary_index,
                    link=link,
                    merged_id_map=self._merged_id_map,
                )
            if guard_rid:
                guard_existing = self._fetch_contact_for_mutation(
                    guard_rid,
                    container_id=primary_container_id,
                    allowed_container_ids=allowed_container_ids,
                )
                if guard_existing is not None:
                    target_remote_id = guard_rid
                    remote_id = guard_rid
                    _rebind_macos_remote_id(guard_rid, replace_icloud=True)
                    mutable, is_update = guard_existing.mutableCopy(), True
                    self.matched_or_created_icloud_ids.add(guard_rid)
                    self._run_canonical_to_icloud_id[contact_id] = guard_rid

        if mutable is None:
            if not allow_create and not redirected_from_non_primary:
                log_event(
                    "INFO",
                    "macos",
                    "push",
                    f"Skipping macOS push for '{contact_name}' (id={contact_id}): no native macOS source link and not queued for creation.",
                    details={"contact_id": contact_id, "reason": "no_macos_link"},
                )
                return PushResult(
                    remote_id="",
                    etag=None,
                    conflict=False,
                    skipped=True,
                    skip_reason="no_macos_link",
                )
            mutable = Contacts.CNMutableContact.alloc().init()
            is_update = False

        self._populate_mutable_contact(mutable, contact)
        existing_has_image = False
        if is_update:
            try:
                img_key = getattr(Contacts, "CNContactImageDataKey", None)
                if img_key is None or mutable.isKeyAvailable_(img_key):
                    existing_img = mutable.imageData()
                    existing_has_image = bool(existing_img and len(bytes(existing_img)) > 0)
            except Exception:
                existing_has_image = False

        needs_photo_push = (
            not is_update
            or not existing_has_image
            or redirected_from_non_primary
            or (bool(contact.avatar_hash) and contact.avatar_hash != synced_avatar_hash)
        )
        photo_bytes: Optional[bytes] = None
        if needs_photo_push:
            photo_bytes = read_contact_original_avatar(contact.id)
            if not photo_bytes:
                for key in (contact.avatar_hash, str(contact.id)):
                    if not key:
                        continue
                    candidate_path = os.path.join(_PHOTOS_CACHE_DIR, f"{key}.jpg")
                    if os.path.isfile(candidate_path):
                        try:
                            with open(candidate_path, "rb") as pf:
                                photo_bytes = pf.read()
                            if photo_bytes:
                                break
                        except OSError:
                            continue
            if photo_bytes:
                try:
                    ns_data: Any = photo_bytes
                    if Foundation is not None and hasattr(Foundation, "NSData"):
                        ns_data = Foundation.NSData.dataWithBytes_length_(
                            photo_bytes, len(photo_bytes)
                        )
                    mutable.setImageData_(ns_data)
                    synced_avatar_hash = contact.avatar_hash or compute_avatar_hash(photo_bytes)
                except Exception as img_exc:
                    log_event(
                        "WARN",
                        "macos",
                        "push",
                        f"Could not set imageData on macOS contact '{contact_name}': {img_exc}",
                        details={"contact_id": contact_id, "remote_id": target_remote_id or ""},
                    )
            elif contact.avatar_hash and existing_has_image:
                synced_avatar_hash = contact.avatar_hash

        def _apply_photo_to_mutable(target_mutable: Any) -> None:
            nonlocal synced_avatar_hash
            if not photo_bytes:
                return
            try:
                ns_data_fb: Any = photo_bytes
                if Foundation is not None and hasattr(Foundation, "NSData"):
                    ns_data_fb = Foundation.NSData.dataWithBytes_length_(
                        photo_bytes, len(photo_bytes)
                    )
                target_mutable.setImageData_(ns_data_fb)
                synced_avatar_hash = contact.avatar_hash or compute_avatar_hash(photo_bytes)
            except Exception:
                pass

        try:
            default_container_id: Optional[str] = (
                str(self._store.defaultContainerIdentifier() or "").strip() or None
            )
        except Exception:
            default_container_id = None
        default_is_primary_writable = bool(
            default_container_id
            and primary_container_id
            and default_container_id == primary_container_id
        )
        effective_add_container_id: Optional[str] = add_container_id or (
            default_container_id if default_is_primary_writable else None
        )
        # Only attempt :ABContainer lookup from CNContactStore if effective_add_container_id is missing;
        # never replace a CNContactStore-enumerated :ABAccount container (e.g. iCloud) with an
        # ABAddressBook-only :ABContainer UUID, which causes CNContactStore to divert adds into Google.
        if effective_add_container_id is None and primary_container_id:
            acct_cids = self._resolve_account_abcontainers(primary_container_id)
            effective_add_container_id = acct_cids[0] if acct_cids else primary_container_id

        if (
            not is_update
            and effective_add_container_id
            and effective_add_container_id not in self._logged_add_container_ids
        ):
            self._logged_add_container_ids.add(effective_add_container_id)
            log_event(
                "INFO",
                "macos",
                "container_resolve",
                f"Resolved macOS add target container: {effective_add_container_id} (primary={primary_container_id})",
                details={
                    "add_container_id": effective_add_container_id,
                    "primary_container_id": primary_container_id or "",
                    "default_container_id": default_container_id or "",
                },
                category="sync",
            )
        initial_add_container_id = effective_add_container_id

        if not is_update and not effective_add_container_id:
            log_event(
                "ERROR",
                "macos",
                "push",
                f"Skipping macOS Contacts add for '{contact_name}' (id={contact_id}): no primary writable iCloud/Local container resolved (defaultContainerIdentifier={default_container_id!r}, primary={primary_container_id!r}).",
                details={
                    "contact_id": contact_id,
                    "default_container_id": default_container_id or "",
                    "primary_container_id": primary_container_id or "",
                    "reason": "no_primary_writable_container",
                },
            )
            return PushResult(
                remote_id="",
                etag=link.etag if link else None,
                conflict=False,
                skipped=True,
                skip_reason="no_primary_writable_container",
            )

        def _try_add_new(target_cid: Optional[str], include_note: bool = True) -> Tuple[Any, bool, Any]:
            # Guard against duplicate creation inside the same sync run.
            if not is_update:
                existing_run_rid = self._run_canonical_to_icloud_id.get(contact_id)
                if existing_run_rid and existing_run_rid in self._merged_id_map:
                    existing_run_rid = self._merged_id_map[existing_run_rid]
                if not existing_run_rid:
                    existing_run_rid = self._match_primary_contact_id(
                        contact,
                        primary_index,
                        link=link,
                        merged_id_map=self._merged_id_map,
                    )
                if existing_run_rid:
                    existing_cn = self._fetch_contact_for_mutation(
                        existing_run_rid,
                        container_id=primary_container_id,
                        allowed_container_ids=allowed_container_ids,
                    )
                    if existing_cn is not None:
                        upd_mut = existing_cn.mutableCopy()
                        self._populate_mutable_contact(upd_mut, contact, include_note=include_note)
                        _apply_photo_to_mutable(upd_mut)
                        upd_req = Contacts.CNSaveRequest.alloc().init()
                        upd_req.updateContact_(upd_mut)
                        try:
                            u_ok, u_err = self._store.executeSaveRequest_error_(upd_req, None)
                        except Exception as u_exc:
                            u_ok, u_err = False, u_exc
                        return upd_mut, bool(u_ok), u_err

            clean_target = str(target_cid or "").strip()
            if not clean_target:
                return (
                    Contacts.CNMutableContact.alloc().init(),
                    False,
                    RuntimeError(
                        "Refusing addContact_toContainerWithIdentifier_(..., None) fallback; explicit primary writable container identifier is required"
                    ),
                )
            fresh_mutable = Contacts.CNMutableContact.alloc().init()
            self._populate_mutable_contact(fresh_mutable, contact, include_note=include_note)
            _apply_photo_to_mutable(fresh_mutable)
            add_req = Contacts.CNSaveRequest.alloc().init()
            try:
                add_req.addContact_toContainerWithIdentifier_(fresh_mutable, clean_target)
                ok_save, save_err = self._store.executeSaveRequest_error_(add_req, None)
            except Exception as add_exc:
                ok_save, save_err = False, add_exc
            return fresh_mutable, bool(ok_save), save_err

        req = Contacts.CNSaveRequest.alloc().init()
        action = "update" if is_update else f"add(container={effective_add_container_id})"
        effective_rid = target_remote_id or ""
        try:
            if is_update:
                req.updateContact_(mutable)
            else:
                req.addContact_toContainerWithIdentifier_(mutable, effective_add_container_id)
            saved, err = self._store.executeSaveRequest_error_(req, None)
        except Exception as exc:
            saved, err = False, exc

        # If note entitlement or CoreData note faulting blocked an add/update, retry on the
        # resolved primary container without CNContactNoteKey (never fall back to non-primary default).
        has_note = bool(str(contact.notes or "").strip())
        pre_skip_reason = _is_skippable_macos_save_error(err) if (not saved or err is not None) else None
        if (
            (not saved or err is not None)
            and err is not None
            and pre_skip_reason not in ("skipped_read_only", "read_only_record", "read_only_container")
        ):
            err_low = str(err).lower()
            is_note_err = "code=102" in err_low or "unauthorized" in err_low or "note" in err_low
            is_fault_err = pre_skip_reason == "mirrored_or_faulting_container"
            if is_note_err or (has_note and is_fault_err):
                if is_update and target_remote_id:
                    refetched = self._fetch_contact_for_mutation(
                        target_remote_id,
                        container_id=primary_container_id,
                        allowed_container_ids=allowed_container_ids,
                    )
                    if refetched is not None:
                        retry_mut = refetched.mutableCopy()
                        self._populate_mutable_contact(retry_mut, contact, include_note=False)
                        _apply_photo_to_mutable(retry_mut)
                        retry_req = Contacts.CNSaveRequest.alloc().init()
                        retry_req.updateContact_(retry_mut)
                        try:
                            r_ok, r_err = self._store.executeSaveRequest_error_(retry_req, None)
                        except Exception as r_exc:
                            r_ok, r_err = False, r_exc
                        if r_ok and r_err is None:
                            mutable, saved, err = retry_mut, True, None
                elif not is_update and has_note and initial_add_container_id:
                    r_mut, r_ok, r_err = _try_add_new(initial_add_container_id, include_note=False)
                    if r_ok and r_err is None:
                        mutable, saved, err = r_mut, True, None

        # Never fall back to containerIdentifier=None, a secondary CardDAV container, or creating a new
        # duplicate card when updateContact_ fails with Code=134092; log the NSError and skip cleanly.
        fell_back_from_update = False
        initial_is_update = is_update

        if not saved or err is not None:
            skip_reason = _is_skippable_macos_save_error(err)
            if skip_reason or not is_update:
                resolved_skip = skip_reason or "primary_container_add_failed"
                log_level = "INFO" if skip_reason and is_update else "ERROR"
                log_event(
                    log_level,
                    "macos",
                    "push",
                    f"Skipping macOS Contacts {action} for '{contact_name}' (remote_id={effective_rid or 'new'}): {resolved_skip}; NSError={err!r}",
                    details={
                        "contact_id": contact_id,
                        "remote_id": effective_rid,
                        "action": action,
                        "primary_container_id": primary_container_id or "",
                        "default_container_id": default_container_id or "",
                        "reason": resolved_skip,
                        "error": str(err),
                        "error_repr": repr(err),
                    },
                )
                return PushResult(
                    remote_id=effective_rid,
                    etag=link.etag if link else None,
                    conflict=False,
                    skipped=True,
                    skip_reason=resolved_skip,
                )
            err_msg = f"macOS Contacts {action} failed for '{contact_name}' (id={contact_id}): {err}"
            log_event(
                "ERROR",
                "macos",
                "push",
                err_msg,
                details={
                    "contact_id": contact_id,
                    "contact_name": contact_name,
                    "action": action,
                    "error": str(err),
                },
            )
            raise MacOSContactSaveError(err_msg, contact_id=contact_id, contact_name=contact_name)

        saved_remote_id = str(mutable.identifier())
        actual_owner_cid = self._get_contact_container_id(saved_remote_id)
        if (
            primary_container_id
            and actual_owner_cid
            and actual_owner_cid != primary_container_id
            and actual_owner_cid not in allowed_container_ids
        ):
            if not is_update:
                try:
                    del_req = Contacts.CNSaveRequest.alloc().init()
                    del_req.deleteContact_(mutable)
                    self._store.executeSaveRequest_error_(del_req, None)
                except Exception:
                    pass
            log_event(
                "ERROR",
                "macos",
                "push",
                f"Blocked macOS save for '{contact_name}': CNContactStore placed {saved_remote_id} into unexpected container "
                f"{actual_owner_cid} instead of primary {primary_container_id}.",
                details={
                    "contact_id": contact_id,
                    "contact_name": contact_name,
                    "saved_remote_id": saved_remote_id,
                    "actual_owner_cid": actual_owner_cid,
                    "primary_container_id": primary_container_id,
                    "action": action,
                },
                category="sync",
            )
            return PushResult(
                remote_id=effective_rid if is_update else "",
                etag=link.etag if link else None,
                conflict=False,
                skipped=True,
                skip_reason="wrong_container_redirect",
            )
        if redirected_from_non_primary and self._logged_save_outcome_samples < 5:
            self._logged_save_outcome_samples += 1
            log_event(
                "INFO",
                "macos",
                "container_resolve",
                f"Saved redirected macOS contact '{contact_name}': action={action}, initial_is_update={initial_is_update}, "
                f"fell_back_from_update={fell_back_from_update}, saved_remote_id={saved_remote_id}, actual_owner_cid={actual_owner_cid}",
                details={
                    "contact_id": contact_id,
                    "contact_name": contact_name,
                    "action": action,
                    "initial_is_update": initial_is_update,
                    "fell_back_from_update": fell_back_from_update,
                    "saved_remote_id": saved_remote_id,
                    "actual_owner_cid": actual_owner_cid or "",
                },
                category="sync",
            )
        saved_has_image = bool(existing_has_image or photo_bytes or _cn_contact_has_image(mutable))
        _rebind_macos_remote_id(saved_remote_id, avatar_hash=synced_avatar_hash, replace_icloud=True)
        self._register_contact_in_primary_index(
            primary_container_id,
            saved_remote_id,
            contact,
            has_image=saved_has_image,
        )
        return PushResult(
            remote_id=saved_remote_id,
            etag=None,
            conflict=False,
            synced_avatar_hash=synced_avatar_hash,
        )

    def delete_contact_sync(
        self,
        remote_id: str,
        skip_providers: Optional[Set[str]] = None,
        container_id: Optional[str] = None,
    ) -> bool:
        clean_id = str(remote_id or "").strip()
        if not clean_id:
            return True
        ok, msg = self.ensure_access(request_if_needed=True)
        if not ok or self._store is None:
            raise RuntimeError(msg)

        # Guard against CoreData faults by deleting only IDs inside writable native containers.
        writable_ids = self._enumerate_writable_contact_ids(
            skip_providers=skip_providers,
            preferred_container_id=container_id,
        )
        if writable_ids is not None:
            if clean_id not in writable_ids:
                is_writable, reason = self._inspect_contact_writability(
                    clean_id, skip_providers=skip_providers
                )
                if is_writable is False or reason:
                    log_event(
                        "INFO",
                        "macos",
                        "delete",
                        f"Skipped deleting macOS contact {clean_id} in mirrored/read-only container ({reason or 'non_native_container'})",
                        details={"remote_id": clean_id, "reason": reason or "non_native_container"},
                    )
                else:
                    log_event(
                        "INFO",
                        "macos",
                        "delete",
                        f"Skipped deleting macOS contact {clean_id}: not in a writable native container (mirrored or already deleted)",
                        details={"remote_id": clean_id},
                    )
                return True
        else:
            is_writable, reason = self._inspect_contact_writability(
                clean_id, skip_providers=skip_providers
            )
            if is_writable is False:
                log_event(
                    "INFO",
                    "macos",
                    "delete",
                    f"Skipped deleting macOS contact {clean_id} in mirrored/read-only container ({reason or 'readonly_container'})",
                    details={"remote_id": clean_id, "reason": reason or "readonly_container"},
                )
                return True

        def _mark_cleared_if_not_in_primary(reason_label: str, err_detail: Any = None) -> bool:
            primary_ids = self._enumerate_writable_contact_ids(
                skip_providers=skip_providers,
                preferred_container_id=container_id,
                ttl_seconds=0.0,
            )
            if primary_ids is None:
                primary_ids = self.get_primary_writable_contact_ids(
                    {"container_id": container_id, "skip_providers": list(skip_providers or [])}
                )
            not_in_primary = (
                primary_ids is not None and clean_id not in primary_ids
            ) or (
                primary_ids is None and reason_label == "mirrored_or_faulting_container"
            )
            if not_in_primary:
                if self._writable_ids_cache is not None:
                    self._writable_ids_cache.discard(clean_id)
                if self._primary_index_cache is not None:
                    self._primary_index_cache["ids"].discard(clean_id)
                    self._primary_index_cache["contacts"].pop(clean_id, None)
                log_event(
                    "INFO",
                    "macos",
                    "delete",
                    f"Marked macOS deletion complete for {clean_id} ({reason_label}; not in primary writable container)",
                    details={"remote_id": clean_id, "error": str(err_detail) if err_detail is not None else None},
                )
                return True
            return False

        existing = self._fetch_contact_for_mutation(clean_id)
        if existing is None:
            return True
        try:
            req = Contacts.CNSaveRequest.alloc().init()
            req.deleteContact_(existing.mutableCopy())
            saved, err = self._store.executeSaveRequest_error_(req, None)
        except Exception as exc:
            err_reason = _is_skippable_macos_save_error(exc)
            if err_reason == "record_not_found":
                return True
            if _mark_cleared_if_not_in_primary(
                "Code=134092" if err_reason == "mirrored_or_faulting_container" else (err_reason or "exception"),
                exc,
            ):
                return True
            log_event(
                "ERROR",
                "macos",
                "delete",
                f"Exception deleting macOS contact {clean_id}: {exc}",
                details={"remote_id": clean_id, "error": str(exc)},
            )
            return False
        if not saved or err is not None:
            err_reason = _is_skippable_macos_save_error(err)
            if err_reason == "record_not_found":
                return True
            if _mark_cleared_if_not_in_primary(
                "Code=134092" if err_reason == "mirrored_or_faulting_container" else (err_reason or "save_returned_false"),
                err,
            ):
                return True
            log_event(
                "ERROR",
                "macos",
                "delete",
                f"Failed to delete macOS contact {clean_id}: {err}",
                details={"remote_id": clean_id, "error": str(err)},
            )
            return False
        if self._writable_ids_cache is not None:
            self._writable_ids_cache.discard(clean_id)
        if self._primary_index_cache is not None:
            self._primary_index_cache["ids"].discard(clean_id)
            self._primary_index_cache["contacts"].pop(clean_id, None)
        return True

    def save_group_sync(
        self,
        name: str,
        remote_id: Optional[str] = None,
        container_id: Optional[str] = None,
        skip_providers: Optional[Set[str]] = None,
    ) -> Optional[str]:
        ok, _ = self.ensure_access(request_if_needed=False)
        if not ok or self._store is None:
            return None
        clean_name = str(name or "").strip() or "Untitled Group"
        req = Contacts.CNSaveRequest.alloc().init()
        if remote_id:
            if self._group_in_writable_container(remote_id, skip_providers=skip_providers) is False:
                return None
            pred = Contacts.CNGroup.predicateForGroupsWithIdentifiers_([remote_id])
            found, _ = self._store.groupsMatchingPredicate_error_(pred, None)
            if found:
                mg = found[0].mutableCopy()
                mg.setName_(clean_name)
                req.updateGroup_(mg)
                saved, _ = self._store.executeSaveRequest_error_(req, None)
                return str(mg.identifier()) if saved else None
        try:
            target_container_id = self._resolve_writable_container_id(
                preferred_id=container_id,
                skip_providers=skip_providers,
            )
        except Exception as exc:
            log_event("ERROR", "macos", "push", f"Failed to resolve writable container for group '{clean_name}': {exc}")
            return None
        mg = Contacts.CNMutableGroup.alloc().init()
        mg.setName_(clean_name)
        add_group_container_id = self._resolve_add_container_identifier(target_container_id)
        if add_group_container_id is None or _is_ab_account_identifier(add_group_container_id):
            ab_group_cid = self._resolve_abcontainer_via_addressbook(
                add_group_container_id or target_container_id
            )
            if ab_group_cid:
                add_group_container_id = ab_group_cid
        try:
            req.addGroup_toContainerWithIdentifier_(mg, add_group_container_id)
            saved, group_err = self._store.executeSaveRequest_error_(req, None)
        except Exception as group_exc:
            saved, group_err = False, group_exc
        if (
            (not saved or group_err is not None)
            and add_group_container_id is not None
            and _is_skippable_macos_save_error(group_err) == "mirrored_or_faulting_container"
        ):
            mg = Contacts.CNMutableGroup.alloc().init()
            mg.setName_(clean_name)
            fb_req = Contacts.CNSaveRequest.alloc().init()
            try:
                fb_req.addGroup_toContainerWithIdentifier_(mg, None)
                saved, _ = self._store.executeSaveRequest_error_(fb_req, None)
            except Exception:
                saved = False
        return str(mg.identifier()) if saved else None

    def _get_group_container_id(self, group_remote_id: str) -> Optional[str]:
        """Return the CNContainer identifier that owns the given CNGroup, if resolvable."""
        if self._store is None or Contacts is None:
            return None
        try:
            pred = Contacts.CNContainer.predicateForContainerOfGroupWithIdentifier_(group_remote_id)
            containers, err = self._store.containersMatchingPredicate_error_(pred, None)
            if err is not None or not containers:
                return None
            cid = str(containers[0].identifier() or "").strip()
            return cid or None
        except Exception:
            return None

    def _enumerate_contacts_in_container_map(self, container_id: str) -> Dict[str, Any]:
        """Return {non_unified_contact_id: CNContact} for contacts strictly inside `container_id`."""
        contacts_by_id: Dict[str, Any] = {}
        clean_cid = str(container_id or "").strip()
        if not clean_cid or self._store is None or Contacts is None:
            return contacts_by_id
        try:
            fetch_req = Contacts.CNContactFetchRequest.alloc().initWithKeysToFetch_(
                [Contacts.CNContactIdentifierKey]
            )
            fetch_req.setUnifyResults_(False)
            fetch_req.setPredicate_(
                Contacts.CNContact.predicateForContactsInContainerWithIdentifier_(clean_cid)
            )

            def _collect(cn_contact: Any, _stop: Any) -> None:
                cid = str(cn_contact.identifier() or "").strip()
                if cid:
                    contacts_by_id[cid] = cn_contact

            self._store.enumerateContactsWithFetchRequest_error_usingBlock_(fetch_req, None, _collect)
        except Exception as exc:
            log_event(
                "WARN",
                "macos",
                "group",
                f"Failed enumerating contacts in macOS container {clean_cid}: {exc}",
            )
        return contacts_by_id

    def _fetch_group_member_ids_ununified(self, group_remote_id: str) -> Set[str]:
        """Return non-unified CNContact identifiers currently in the given CNGroup."""
        member_ids: Set[str] = set()
        if self._store is None or Contacts is None:
            return member_ids
        try:
            fetch_req = Contacts.CNContactFetchRequest.alloc().initWithKeysToFetch_(
                [Contacts.CNContactIdentifierKey]
            )
            fetch_req.setUnifyResults_(False)
            fetch_req.setPredicate_(
                Contacts.CNContact.predicateForContactsInGroupWithIdentifier_(group_remote_id)
            )

            def _collect(cn_contact: Any, _stop: Any) -> None:
                cid = str(cn_contact.identifier() or "").strip()
                if cid:
                    member_ids.add(cid)

            self._store.enumerateContactsWithFetchRequest_error_usingBlock_(fetch_req, None, _collect)
        except Exception as exc:
            log_event(
                "WARN",
                "macos",
                "group",
                f"Could not inspect current members of macOS group {group_remote_id}: {exc}",
            )
        return member_ids

    def fetch_writable_groups_sync(
        self,
        skip_providers: Optional[Set[str]] = None,
        container_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Fetch CNGroup records strictly inside the primary writable container (deduplicated by name)."""
        ok, msg = self.ensure_access(request_if_needed=False)
        if not ok or self._store is None or Contacts is None:
            log_event("WARN", "macos", "pull", f"Skipping macOS group pull: {msg}")
            return []

        primary_cid = self._get_primary_writable_container_id_safe(
            preferred_id=container_id,
            skip_providers=skip_providers,
        )
        if not primary_cid:
            return []

        primary_index = self._get_primary_container_index(primary_cid)
        primary_contact_ids: Set[str] = set(primary_index["ids"])

        try:
            g_pred = Contacts.CNGroup.predicateForGroupsInContainerWithIdentifier_(primary_cid)
            cn_groups, g_err = self._store.groupsMatchingPredicate_error_(g_pred, None)
        except Exception as exc:
            log_event("WARN", "macos", "pull", f"Failed fetching macOS groups in primary container {primary_cid}: {exc}")
            return []
        if g_err is not None or not cn_groups:
            return []

        pulled_groups: List[Dict[str, Any]] = []
        by_name_lower: Dict[str, Dict[str, Any]] = {}
        seen_group_ids: Set[str] = set()
        for cn_grp in cn_groups:
            gid = str(cn_grp.identifier() or "").strip()
            gname = str(cn_grp.name() or "").strip()
            if not gid or not gname or gid in seen_group_ids:
                continue
            seen_group_ids.add(gid)
            member_ids = sorted(
                mid for mid in self._fetch_group_member_ids_ununified(gid)
                if mid in primary_contact_ids
            )
            name_key = gname.lower()
            if name_key in by_name_lower:
                existing_entry = by_name_lower[name_key]
                merged_members = sorted(set(existing_entry["member_remote_ids"]) | set(member_ids))
                existing_entry["member_remote_ids"] = merged_members
                continue
            entry: Dict[str, Any] = {
                "remote_id": gid,
                "name": gname,
                "provider": "macos",
                "container_id": primary_cid,
                "member_remote_ids": member_ids,
            }
            by_name_lower[name_key] = entry
            pulled_groups.append(entry)
        return pulled_groups

    def _group_in_writable_container(
        self,
        group_remote_id: str,
        skip_providers: Optional[Set[str]] = None,
        preferred_container_id: Optional[str] = None,
    ) -> Optional[bool]:
        primary_cid = self._get_primary_writable_container_id_safe(
            preferred_id=preferred_container_id,
            skip_providers=skip_providers,
        )
        group_cid = self._get_group_container_id(group_remote_id)
        if not group_cid:
            return None
        if primary_cid:
            return group_cid == primary_cid
        return False

    def sync_group_members_sync(
        self,
        remote_id: str,
        member_remote_ids: List[str],
        name: Optional[str] = None,
        remove_missing: bool = False,
        writable_contact_ids: Optional[Set[str]] = None,
        skip_providers: Optional[Set[str]] = None,
        container_id: Optional[str] = None,
        container_contact_maps: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        result: Dict[str, Any] = {"synced": False, "added": 0, "removed": 0, "errors": []}
        ok, msg = self.ensure_access(request_if_needed=False)
        if not ok or self._store is None:
            log_event("WARN", "macos", "group", f"Skipping macOS group sync for {remote_id}: {msg}")
            result["errors"].append(msg)
            return result

        clean_gid = str(remote_id or "").strip()
        if not clean_gid:
            return result

        primary_cid = self._get_primary_writable_container_id_safe(
            preferred_id=container_id,
            skip_providers=skip_providers,
        )
        if not primary_cid:
            msg_no_primary = "No primary writable macOS Contacts container found for group sync."
            log_event("WARN", "macos", "group", msg_no_primary, details={"remote_id": clean_gid})
            result["errors"].append(msg_no_primary)
            return result

        try:
            pred = Contacts.CNGroup.predicateForGroupsWithIdentifiers_([clean_gid])
            found, err = self._store.groupsMatchingPredicate_error_(pred, None)
        except Exception as exc:
            log_event("WARN", "macos", "group", f"Failed to fetch macOS group {clean_gid}: {exc}")
            result["errors"].append(str(exc))
            return result

        if err is not None or not found:
            err_text = str(err) if err is not None else "Group not found in macOS Contacts"
            log_event("WARN", "macos", "group", f"macOS group {clean_gid} unavailable: {err_text}")
            result["errors"].append(err_text)
            return result

        group_obj = found[0]
        # Strictly enforce that the CNGroup belongs to the single primary writable container.
        group_container_id = self._get_group_container_id(clean_gid)
        if not group_container_id or group_container_id != primary_cid:
            msg_ro = (
                f"macOS group '{group_obj.name()}' ({clean_gid}) is outside primary writable "
                f"container {primary_cid} (owner={group_container_id}); skipping mutation."
            )
            log_event("WARN", "macos", "group", msg_ro, details={"remote_id": clean_gid})
            result["errors"].append(msg_ro)
            return result

        # Only use non-unified CNContact instances fetched from this exact primary writable container.
        if container_contact_maps is not None and primary_cid in container_contact_maps:
            same_container_contacts = container_contact_maps[primary_cid]
        else:
            same_container_contacts = self._enumerate_contacts_in_container_map(primary_cid)
            if container_contact_maps is not None:
                container_contact_maps[primary_cid] = same_container_contacts

        clean_name = str(name or "").strip()
        current_name = str(group_obj.name() or "").strip()
        if clean_name and clean_name != current_name:
            try:
                rename_req = Contacts.CNSaveRequest.alloc().init()
                mg = group_obj.mutableCopy()
                mg.setName_(clean_name)
                rename_req.updateGroup_(mg)
                saved, rename_err = self._store.executeSaveRequest_error_(rename_req, None)
                if not saved or rename_err is not None:
                    log_event(
                        "WARN",
                        "macos",
                        "group",
                        f"Could not rename macOS group {clean_gid} to '{clean_name}': {rename_err}",
                    )
                    result["errors"].append(str(rename_err or "rename failed"))
            except Exception as exc:
                log_event("WARN", "macos", "group", f"Exception renaming macOS group {clean_gid}: {exc}")
                result["errors"].append(str(exc))

        existing_member_ids = self._fetch_group_member_ids_ununified(clean_gid)
        same_container_ids = set(same_container_contacts.keys())
        resolved_writable_ids = (
            set(writable_contact_ids)
            if writable_contact_ids is not None
            else (
                self._enumerate_writable_contact_ids(
                    skip_providers=skip_providers,
                    preferred_container_id=primary_cid,
                )
                or set()
            )
        )
        writable_icloud_member_ids = same_container_ids & resolved_writable_ids
        allowed_member_cids = set(self._resolve_writable_membership_container_ids(primary_cid))

        desired_ids: List[str] = []
        seen_desired: Set[str] = set()
        for raw_mid in member_remote_ids:
            mid = str(raw_mid or "").strip()
            if not mid or mid in seen_desired:
                continue
            if mid not in writable_icloud_member_ids:
                continue
            seen_desired.add(mid)
            desired_ids.append(mid)
        desired_set = set(desired_ids)

        for mid in desired_ids:
            if mid in existing_member_ids:
                continue
            owner_cid = self._get_contact_container_id(mid)
            if owner_cid and owner_cid not in allowed_member_cids:
                continue
            cn_contact = same_container_contacts.get(mid)
            if cn_contact is None:
                continue
            try:
                req = Contacts.CNSaveRequest.alloc().init()
                req.addMember_toGroup_(cn_contact, group_obj)
                saved, save_err = self._store.executeSaveRequest_error_(req, None)
                if saved and save_err is None:
                    result["added"] += 1
                    existing_member_ids.add(mid)
                else:
                    skip_reason = _is_skippable_macos_save_error(save_err)
                    if skip_reason in (
                        "mirrored_or_faulting_container",
                        "skipped_read_only",
                        "read_only_record",
                        "read_only_container",
                    ):
                        continue
                    log_event(
                        "WARN",
                        "macos",
                        "group",
                        f"Could not add macOS contact {mid} to group {clean_gid}: {save_err}",
                        details={"group_remote_id": clean_gid, "contact_remote_id": mid},
                    )
                    result["errors"].append(str(save_err or "addMember failed"))
            except Exception as exc:
                log_event(
                    "WARN",
                    "macos",
                    "group",
                    f"Exception adding macOS contact {mid} to group {clean_gid}: {exc}",
                    details={"group_remote_id": clean_gid, "contact_remote_id": mid},
                )
                result["errors"].append(str(exc))

        if remove_missing:
            for eid in existing_member_ids - desired_set:
                if eid not in writable_icloud_member_ids:
                    continue
                owner_cid = self._get_contact_container_id(eid)
                if owner_cid and owner_cid not in allowed_member_cids:
                    continue
                cn_contact = same_container_contacts.get(eid)
                if cn_contact is None:
                    continue
                try:
                    req = Contacts.CNSaveRequest.alloc().init()
                    req.removeMember_fromGroup_(cn_contact, group_obj)
                    saved, save_err = self._store.executeSaveRequest_error_(req, None)
                    if saved and save_err is None:
                        result["removed"] += 1
                    else:
                        skip_reason = _is_skippable_macos_save_error(save_err)
                        if skip_reason in (
                            "mirrored_or_faulting_container",
                            "skipped_read_only",
                            "read_only_record",
                            "read_only_container",
                        ):
                            continue
                        log_event(
                            "WARN",
                            "macos",
                            "group",
                            f"Could not remove macOS contact {eid} from group {clean_gid}: {save_err}",
                        )
                        result["errors"].append(str(save_err or "removeMember failed"))
                except Exception as exc:
                    log_event(
                        "WARN",
                        "macos",
                        "group",
                        f"Exception removing macOS contact {eid} from group {clean_gid}: {exc}",
                    )
                    result["errors"].append(str(exc))

        result["synced"] = True
        return result

    def delete_group_sync(
        self,
        remote_id: str = "",
        skip_providers: Optional[Set[str]] = None,
        container_id: Optional[str] = None,
        name: Optional[str] = None,
    ) -> bool:
        clean_gid = str(remote_id or "").strip()
        clean_name = str(name or "").strip()
        clean_name_low = clean_name.lower()
        label = clean_name or clean_gid or "unknown"
        if not clean_gid and not clean_name_low:
            return True
        ok, msg = self.ensure_access(request_if_needed=False)
        if not ok or self._store is None:
            log_event(
                "WARN",
                "macos",
                "group",
                f"Cannot delete remote group '{label}': {msg}",
                details={"remote_id": clean_gid or None, "name": clean_name or None},
                category="sync",
            )
            return False

        primary_cid = self._get_primary_writable_container_id_safe(
            preferred_id=container_id,
            skip_providers=skip_providers,
        )
        if not primary_cid:
            log_event(
                "WARN",
                "macos",
                "group",
                f"Cannot delete remote group '{label}': no primary writable macOS container resolved",
                details={"remote_id": clean_gid or None, "name": clean_name or None},
                category="sync",
            )
            return False

        try:
            all_cn_groups, g_err = self._store.groupsMatchingPredicate_error_(None, None)
        except Exception as exc:
            log_event(
                "WARN",
                "macos",
                "group",
                f"Failed enumerating macOS groups while deleting '{label}': {exc}",
                details={"remote_id": clean_gid or None, "name": clean_name or None, "container_id": primary_cid},
                category="sync",
            )
            return False

        if g_err is not None:
            log_event(
                "WARN",
                "macos",
                "group",
                f"Error enumerating macOS groups while deleting '{label}': {g_err}",
                details={"remote_id": clean_gid or None, "name": clean_name or None, "container_id": primary_cid},
                category="sync",
            )
            return False

        matched: List[Tuple[str, str, Any, str]] = []
        for cn_grp in all_cn_groups or []:
            gid = str(cn_grp.identifier() or "").strip()
            gname = str(cn_grp.name() or "").strip()
            if not gid:
                continue
            id_match = bool(clean_gid and gid == clean_gid)
            name_match = bool(clean_name_low and gname.lower() == clean_name_low)
            if id_match or name_match:
                reason = "id+name" if (id_match and name_match) else ("id" if id_match else "name")
                matched.append((gid, gname, cn_grp, reason))

        if not matched:
            other_cid = self._get_group_container_id(clean_gid) if clean_gid else None
            log_level = "WARN" if (other_cid and other_cid != primary_cid) else "INFO"
            log_event(
                log_level,
                "macos",
                "group",
                f"No remote group matched tombstone '{label}'",
                details={
                    "remote_id": clean_gid or None,
                    "name": clean_name or None,
                    "container_id": primary_cid,
                    "other_container_id": other_cid,
                    "live_group_count": len(all_cn_groups or []),
                },
                category="sync",
            )
            return True

        all_ok = True
        for gid, gname, cn_grp, reason in matched:
            try:
                mutable_group = cn_grp.mutableCopy()
                req = Contacts.CNSaveRequest.alloc().init()
                req.deleteGroup_(mutable_group)
                saved, err = self._store.executeSaveRequest_error_(req, None)
                if bool(saved) and err is None:
                    log_event(
                        "INFO",
                        "macos",
                        "group",
                        f"Deleted remote group '{gname or label}' (id={gid})",
                        details={
                            "remote_id": gid,
                            "name": gname or clean_name,
                            "matched_by": reason,
                            "container_id": primary_cid,
                        },
                        category="sync",
                    )
                elif _is_skippable_macos_save_error(err) == "record_not_found":
                    log_event(
                        "INFO",
                        "macos",
                        "group",
                        f"Remote group '{gname or label}' (id={gid}) already absent",
                        details={
                            "remote_id": gid,
                            "name": gname or clean_name,
                            "matched_by": reason,
                            "container_id": primary_cid,
                            "error": str(err),
                        },
                        category="sync",
                    )
                else:
                    all_ok = False
                    log_event(
                        "WARN",
                        "macos",
                        "group",
                        f"Failed deleting remote group '{gname or label}' (id={gid}): {err}",
                        details={
                            "remote_id": gid,
                            "name": gname or clean_name,
                            "matched_by": reason,
                            "container_id": primary_cid,
                            "saved": bool(saved),
                        },
                        category="sync",
                    )
            except Exception as exc:
                all_ok = False
                log_event(
                    "WARN",
                    "macos",
                    "group",
                    f"Exception deleting remote group '{gname or label}' (id={gid}): {exc}",
                    details={
                        "remote_id": gid,
                        "name": gname or clean_name,
                        "matched_by": reason,
                        "container_id": primary_cid,
                    },
                    category="sync",
                )
        return all_ok

    def sync_groups_sync(
        self,
        groups: List[ContactGroup],
        contacts: List[CanonicalContact],
        deleted_groups: Optional[List[DeletedGroupTombstone]] = None,
        skip_providers: Optional[Set[str]] = None,
        container_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Push unified groups, deduplicate same-named groups, and sync same-container members."""
        summary: Dict[str, Any] = {
            "created": 0,
            "updated": 0,
            "deleted": 0,
            "added_members": 0,
            "removed_members": 0,
            "cleared_tombstone_ids": [],
            "errors": [],
        }
        ok, msg = self.ensure_access(request_if_needed=False)
        if not ok or self._store is None:
            log_event(
                "WARN",
                "macos",
                "group",
                f"Skipping macOS group sync: {msg}",
                category="sync",
            )
            summary["errors"].append(msg)
            return summary

        try:
            primary_container_id = self._resolve_primary_writable_container_id(
                preferred_id=container_id,
                skip_providers=skip_providers,
            )
        except Exception as exc:
            log_event(
                "WARN",
                "macos",
                "group",
                f"Failed resolving primary writable macOS container for group sync: {exc}",
                details={"preferred_container_id": container_id},
                category="sync",
            )
            summary["errors"].append(str(exc))
            return summary

        # Enumerate live CNGroup records directly from CNContactStore.
        live_groups: List[Tuple[str, str, Any]] = []
        try:
            all_cn_groups, g_err = self._store.groupsMatchingPredicate_error_(None, None)
            if g_err is not None:
                log_event(
                    "WARN",
                    "macos",
                    "group",
                    f"Failed enumerating macOS groups: {g_err}",
                    details={"container_id": primary_container_id},
                    category="sync",
                )
                summary["errors"].append(str(g_err))
            elif all_cn_groups:
                for cn_grp in all_cn_groups:
                    gid = str(cn_grp.identifier() or "").strip()
                    if not gid:
                        continue
                    live_groups.append((gid, str(cn_grp.name() or "").strip(), cn_grp))
        except Exception as exc:
            log_event(
                "WARN",
                "macos",
                "group",
                f"Exception enumerating macOS groups: {exc}",
                details={"container_id": primary_container_id},
                category="sync",
            )
            summary["errors"].append(str(exc))

        # 1. Apply deleted/pruned group tombstones against live CNGroup records.
        # Match any CNGroup whose identifier OR case-insensitive trimmed name matches
        # an entry in deleted_groups (even if its remote_id was missing, stale, or from another provider).
        deleted_gids: Set[str] = set()
        for tombstone in deleted_groups or []:
            t_name = str(tombstone.name or "").strip()
            t_name_low = t_name.lower()
            expected_rid = str((tombstone.remote_ids or {}).get("macos") or "").strip()
            prev_cleared_rid = str((tombstone.deleted_provider_ids or {}).get("macos") or "").strip()
            candidate_rids = {rid for rid in (expected_rid, prev_cleared_rid) if rid}
            already_cleared_macos = (
                "macos" in (tombstone.deleted_provider_ids or {})
                and "macos" not in (tombstone.remote_ids or {})
            )

            matched_groups: List[Tuple[str, str, Any, str]] = []
            for gid, gname, cn_grp in live_groups:
                if gid in deleted_gids:
                    continue
                id_match = bool(candidate_rids and gid in candidate_rids)
                name_match = bool(t_name_low and gname.lower() == t_name_low)
                if id_match or name_match:
                    reason = "id+name" if (id_match and name_match) else ("id" if id_match else "name")
                    matched_groups.append((gid, gname, cn_grp, reason))

            if matched_groups:
                all_deleted = True
                for gid, gname, cn_grp, reason in matched_groups:
                    try:
                        mutable_group = cn_grp.mutableCopy()
                        del_req = Contacts.CNSaveRequest.alloc().init()
                        del_req.deleteGroup_(mutable_group)
                        del_saved, del_err = self._store.executeSaveRequest_error_(del_req, None)
                        if (
                            (not bool(del_saved) or del_err is not None)
                            and _is_skippable_macos_save_error(del_err) == "mirrored_or_faulting_container"
                            and self._delete_group_via_addressbook(gid, gname or t_name)
                        ):
                            verify_groups, verify_err = self._store.groupsMatchingPredicate_error_(None, None)
                            if verify_err is None and not any(
                                str(vg.identifier() or "").strip() == gid
                                for vg in (verify_groups or [])
                            ):
                                del_saved, del_err = True, None
                        if bool(del_saved) and del_err is None:
                            deleted_gids.add(gid)
                            summary["deleted"] += 1
                            log_event(
                                "INFO",
                                "macos",
                                "group",
                                f"Deleted remote group '{gname or t_name}' (id={gid})",
                                details={
                                    "tombstone_group_id": tombstone.group_id,
                                    "tombstone_name": t_name,
                                    "remote_id": gid,
                                    "matched_by": reason,
                                    "container_id": primary_container_id,
                                },
                                category="sync",
                            )
                        elif _is_skippable_macos_save_error(del_err) == "record_not_found":
                            deleted_gids.add(gid)
                            log_event(
                                "INFO",
                                "macos",
                                "group",
                                f"Remote group '{gname or t_name}' (id={gid}) already absent",
                                details={
                                    "tombstone_group_id": tombstone.group_id,
                                    "tombstone_name": t_name,
                                    "remote_id": gid,
                                    "matched_by": reason,
                                    "container_id": primary_container_id,
                                    "error": str(del_err),
                                },
                                category="sync",
                            )
                        else:
                            all_deleted = False
                            err_msg = f"Failed deleting remote group '{gname or t_name}' (id={gid}): {del_err}"
                            summary["errors"].append(err_msg)
                            log_event(
                                "WARN",
                                "macos",
                                "group",
                                err_msg,
                                details={
                                    "tombstone_group_id": tombstone.group_id,
                                    "tombstone_name": t_name,
                                    "remote_id": gid,
                                    "matched_by": reason,
                                    "container_id": primary_container_id,
                                    "saved": bool(del_saved),
                                },
                                category="sync",
                            )
                    except Exception as exc:
                        all_deleted = False
                        err_msg = f"Exception deleting remote group '{gname or t_name}' (id={gid}): {exc}"
                        summary["errors"].append(err_msg)
                        log_event(
                            "WARN",
                            "macos",
                            "group",
                            err_msg,
                            details={
                                "tombstone_group_id": tombstone.group_id,
                                "tombstone_name": t_name,
                                "remote_id": gid,
                                "matched_by": reason,
                                "container_id": primary_container_id,
                            },
                            category="sync",
                        )
                if all_deleted:
                    summary["cleared_tombstone_ids"].append(tombstone.group_id)
            elif not already_cleared_macos:
                log_level = "WARN" if expected_rid else "INFO"
                log_event(
                    log_level,
                    "macos",
                    "group",
                    f"No remote group matched tombstone '{t_name or tombstone.group_id}'",
                    details={
                        "tombstone_group_id": tombstone.group_id,
                        "tombstone_name": t_name,
                        "expected_remote_id": expected_rid or None,
                        "container_id": primary_container_id,
                        "primary_group_count": len(live_groups) - len(deleted_gids),
                    },
                    category="sync",
                )
                summary["cleared_tombstone_ids"].append(tombstone.group_id)

        # Deduplicate remaining same-named groups (case-insensitive trimmed name): keep the first,
        # merge members into it, and delete duplicate CNGroup records via CNSaveRequest.deleteGroup_.
        primary_groups_by_id: Dict[str, Any] = {}
        primary_groups_by_name: Dict[str, str] = {}
        duplicate_groups_by_name: Dict[str, List[Any]] = {}
        dup_id_to_keeper: Dict[str, str] = {}
        for gid, gname, cn_grp in live_groups:
            if gid in deleted_gids:
                continue
            gname_low = gname.lower()
            if gname_low and gname_low in primary_groups_by_name:
                duplicate_groups_by_name.setdefault(gname_low, []).append(cn_grp)
                dup_id_to_keeper[gid] = primary_groups_by_name[gname_low]
                continue
            primary_groups_by_id[gid] = cn_grp
            if gname_low:
                primary_groups_by_name[gname_low] = gid

        if not duplicate_groups_by_name and not (groups or []):
            return summary

        # Enumerate non-unified CNContact records strictly inside the primary writable container.
        primary_index = self._get_primary_container_index(primary_container_id, force_refresh=True)
        primary_contacts_map: Dict[str, Any] = primary_index["contacts"]
        primary_contact_ids: Set[str] = set(primary_contacts_map.keys())
        container_contact_maps: Dict[str, Dict[str, Any]] = {
            primary_container_id: primary_contacts_map
        }

        for name_low, dup_list in duplicate_groups_by_name.items():
            keeper_gid = primary_groups_by_name.get(name_low)
            keeper_grp = primary_groups_by_id.get(keeper_gid) if keeper_gid else None
            if not keeper_gid or keeper_grp is None:
                continue
            keeper_members = self._fetch_group_member_ids_ununified(keeper_gid)
            for dup_grp in dup_list:
                dup_gid = str(dup_grp.identifier() or "").strip()
                if not dup_gid or dup_gid == keeper_gid:
                    continue
                dup_members = self._fetch_group_member_ids_ununified(dup_gid)
                for mid in dup_members - keeper_members:
                    cn_contact = primary_contacts_map.get(mid)
                    if cn_contact is None:
                        continue
                    try:
                        add_req = Contacts.CNSaveRequest.alloc().init()
                        add_req.addMember_toGroup_(cn_contact, keeper_grp)
                        saved_m, err_m = self._store.executeSaveRequest_error_(add_req, None)
                        if saved_m and err_m is None:
                            keeper_members.add(mid)
                            summary["added_members"] += 1
                        else:
                            summary["errors"].append(
                                f"Failed merging member {mid} from duplicate group '{dup_grp.name()}': {err_m}"
                            )
                    except Exception as exc:
                        summary["errors"].append(str(exc))
                try:
                    del_req = Contacts.CNSaveRequest.alloc().init()
                    del_req.deleteGroup_(dup_grp.mutableCopy())
                    del_saved, del_err = self._store.executeSaveRequest_error_(del_req, None)
                    if del_saved and del_err is None:
                        summary["deleted"] += 1
                        log_event(
                            "INFO",
                            "macos",
                            "group",
                            f"Merged and deleted duplicate macOS group '{dup_grp.name()}' ({dup_gid}) into '{keeper_grp.name()}' ({keeper_gid})",
                            details={
                                "kept_group_id": keeper_gid,
                                "deleted_group_id": dup_gid,
                                "container_id": primary_container_id,
                            },
                        )
                    elif not _is_skippable_macos_save_error(del_err):
                        summary["errors"].append(
                            f"Failed deleting duplicate macOS group '{dup_grp.name()}' ({dup_gid}): {del_err}"
                        )
                except Exception as exc:
                    summary["errors"].append(str(exc))

        # 2. Push active unified groups and sync member lists strictly inside the primary container.
        for group in groups or []:
            g_prov = (group.provider or "all").strip().lower()
            if g_prov not in ("all", "macos", "local", ""):
                continue
            clean_name = (group.name or "").strip()
            if not clean_name:
                continue

            member_remote_ids: List[str] = []
            seen_mids: Set[str] = set()
            member_uuid_set = set(group.members or [])
            for contact in contacts or []:
                if group.id not in (contact.groups or []) and contact.id not in member_uuid_set:
                    continue
                rid = _resolve_macos_remote_id(contact)
                if not rid or rid not in primary_contact_ids:
                    rid = self._match_primary_contact_id(contact, primary_index)
                if not rid or rid not in primary_contact_ids or rid in seen_mids:
                    continue
                seen_mids.add(rid)
                member_remote_ids.append(rid)

            remote_id = str((group.remote_ids or {}).get("macos") or "").strip()
            if not remote_id and group.provider == "macos" and group.remote_id:
                remote_id = str(group.remote_id).strip()
            if remote_id in dup_id_to_keeper:
                remote_id = dup_id_to_keeper[remote_id]
            if remote_id and remote_id not in primary_groups_by_id:
                remote_id = ""

            if not remote_id:
                matched_id = primary_groups_by_name.get(clean_name.lower())
                if matched_id:
                    remote_id = matched_id
                else:
                    created_id = self.save_group_sync(
                        clean_name,
                        None,
                        container_id=primary_container_id,
                        skip_providers=skip_providers,
                    )
                    if not created_id:
                        summary["errors"].append(f"Failed creating macOS group '{clean_name}'")
                        continue
                    remote_id = created_id
                    summary["created"] += 1
                    primary_groups_by_name[clean_name.lower()] = remote_id
                    primary_groups_by_id[remote_id] = True

            if group.remote_ids is None:
                group.remote_ids = {}
            group.remote_ids["macos"] = remote_id
            if group.provider == "macos" or not group.remote_id:
                group.remote_id = remote_id

            member_res = self.sync_group_members_sync(
                remote_id=remote_id,
                member_remote_ids=member_remote_ids,
                name=clean_name,
                remove_missing=True,
                writable_contact_ids=primary_contact_ids,
                skip_providers=skip_providers,
                container_id=primary_container_id,
                container_contact_maps=container_contact_maps,
            )
            if member_res.get("synced"):
                summary["updated"] += 1
                summary["added_members"] += int(member_res.get("added", 0))
                summary["removed_members"] += int(member_res.get("removed", 0))
            if member_res.get("errors"):
                summary["errors"].extend(member_res["errors"])

        return summary

    async def sync_groups(
        self,
        groups: List[ContactGroup],
        contacts: List[CanonicalContact],
        deleted_groups: Optional[List[DeletedGroupTombstone]] = None,
        credentials: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        container_id = credentials.get("container_id") if isinstance(credentials, dict) else None
        raw_skip = credentials.get("skip_providers") if isinstance(credentials, dict) else None
        skip_providers: Set[str] = set()
        if isinstance(raw_skip, (list, set, tuple)):
            skip_providers = {str(p).strip().lower() for p in raw_skip if str(p).strip()}
        return await asyncio.to_thread(
            self.sync_groups_sync,
            groups,
            contacts,
            deleted_groups,
            skip_providers,
            container_id,
        )

    async def pull(self, credentials: Dict[str, Any], sync_token: Optional[str] = None) -> PullResult:
        self._invalidate_caches()
        container_id = credentials.get("container_id") if isinstance(credentials, dict) else None
        raw_skip = credentials.get("skip_providers") if isinstance(credentials, dict) else None
        skip_providers: Set[str] = set()
        if isinstance(raw_skip, (list, set, tuple)):
            skip_providers = {str(p).strip().lower() for p in raw_skip if str(p).strip()}
        records = await asyncio.to_thread(self.fetch_contacts_sync, skip_providers)
        pulled_groups = await asyncio.to_thread(
            self.fetch_writable_groups_sync,
            skip_providers,
            container_id,
        )
        deleted_remote_ids: List[str] = []
        raw_contacts = credentials.get("_contacts") if isinstance(credentials, dict) else None
        if isinstance(raw_contacts, list) and raw_contacts:
            active_rids = {
                str(r.remote_id or "").strip()
                for r in records
                if not getattr(r, "deleted", False) and str(r.remote_id or "").strip()
            }
            for c in raw_contacts:
                lnk = (getattr(c, "links", None) or {}).get("macos")
                if not lnk or getattr(lnk, "read_only", False):
                    continue
                rid = str(getattr(lnk, "remote_id", "") or "").strip()
                if not rid or rid in active_rids:
                    continue
                meta = getattr(lnk, "metadata", None) or {}
                cname = str(meta.get("container_name") or "").strip().lower()
                if skip_providers and any(sp in cname for sp in skip_providers):
                    continue
                deleted_remote_ids.append(rid)
        return PullResult(
            records=records,
            deleted_remote_ids=deleted_remote_ids,
            next_sync_token=sync_token,
            groups=pulled_groups,
        )

    async def push(self, credentials: Dict[str, Any], contact: CanonicalContact, link: Optional[ProviderLink] = None) -> PushResult:
        container_id = credentials.get("container_id") if isinstance(credentials, dict) else None
        allow_create = bool(credentials.get("_allow_create", True)) if isinstance(credentials, dict) else True
        sync_mode: Optional[str] = None
        canonical_contacts: Optional[List[CanonicalContact]] = None
        if isinstance(credentials, dict):
            raw_mode = credentials.get("sync_direction") or credentials.get("sync_mode")
            if raw_mode is not None:
                sync_mode = str(raw_mode).strip().lower() or None
            raw_contacts = credentials.get("_contacts")
            if isinstance(raw_contacts, list):
                canonical_contacts = raw_contacts
        raw_skip = credentials.get("skip_providers") if isinstance(credentials, dict) else None
        skip_providers: Set[str] = set()
        if isinstance(raw_skip, (list, set, tuple)):
            skip_providers = {str(p).strip().lower() for p in raw_skip if str(p).strip()}
        writable_ids = await asyncio.to_thread(
            self._enumerate_writable_contact_ids,
            skip_providers,
            container_id,
        )
        return await asyncio.to_thread(
            self.save_contact_sync,
            contact,
            link,
            container_id,
            allow_create,
            skip_providers,
            writable_ids,
            sync_mode,
            canonical_contacts,
        )

    async def delete_contact(
        self,
        remote_id: str,
        skip_providers: Optional[Set[str]] = None,
        container_id: Optional[str] = None,
    ) -> bool:
        return await asyncio.to_thread(
            self.delete_contact_sync,
            remote_id,
            skip_providers,
            container_id,
        )

    async def delete(self, credentials: Dict[str, Any], link: ProviderLink) -> bool:
        container_id = credentials.get("container_id") if isinstance(credentials, dict) else None
        raw_skip = credentials.get("skip_providers") if isinstance(credentials, dict) else None
        skip_providers: Set[str] = set()
        if isinstance(raw_skip, (list, set, tuple)):
            skip_providers = {str(p).strip().lower() for p in raw_skip if str(p).strip()}
        return await self.delete_contact(
            link.remote_id,
            skip_providers=skip_providers,
            container_id=container_id,
        )


def inspect_macos_containers(request_if_needed: bool = False) -> List[Dict[str, Any]]:
    """Inspect CNContactStore containers and return metadata, counts, and provider hints."""
    provider = MacOSContactsProvider()
    return provider.inspect_containers(request_if_needed=request_if_needed)
