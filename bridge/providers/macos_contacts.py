import asyncio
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
    try:
        if hasattr(err, "domain"):
            domain = str(err.domain() or "")
        if hasattr(err, "code"):
            code = int(err.code())
    except Exception:
        pass

    text = str(err or "")
    low = text.lower()
    if (domain == "CNErrorDomain" and code == 206) or "code=206" in low or "record is read-only" in low:
        return "read_only_record"
    if (domain == "CNErrorDomain" and code == 205) or "code=205" in low or "container is read-only" in low:
        return "read_only_container"
    if (domain == "NSCocoaErrorDomain" and code == 134092) or "code=134092" in low or "134092" in low:
        return "mirrored_or_faulting_container"
    if (domain == "CNErrorDomain" and code == 200) or "code=200" in low or "record does not exist" in low:
        return "record_not_found"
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


class MacOSContactsProvider(BaseSyncAdapter):
    """Zero-credential macOS Native Contacts provider backed by Contacts.CNContactStore."""

    provider: ProviderType = "macos"

    def __init__(self) -> None:
        self._store: Any = Contacts.CNContactStore.alloc().init() if Contacts is not None else None
        self._writable_ids_cache_key: Optional[Tuple[Tuple[str, ...], str]] = None
        self._writable_ids_cache_ts: float = 0.0
        self._writable_ids_cache: Optional[Set[str]] = None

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
        name_low = raw_name.lower()
        if any(marker in name_low for marker in _READONLY_CONTAINER_MARKERS):
            return False
        try:
            ctype = int(container.type())
        except Exception:
            ctype = 0
        if ctype == getattr(Contacts, "CNContainerTypeUnassigned", 0):
            return False
        # Exchange containers in macOS Contacts are commonly read-only/delegate-managed.
        if ctype == getattr(Contacts, "CNContainerTypeExchange", 2):
            return False
        if skip_providers:
            ctype_name = _container_type_name(ctype)
            is_default = bool(default_container_id and cid == default_container_id)
            hint = _infer_provider_hint(raw_name, ctype_name, is_default=is_default)
            if hint and hint in skip_providers:
                return False
        try:
            if hasattr(container, "isEnabled") and not bool(container.isEnabled()):
                return False
            if hasattr(container, "isGuardianRestricted") and bool(container.isGuardianRestricted()):
                return False
            perms = container.permissions() if hasattr(container, "permissions") else None
            if perms is not None and hasattr(perms, "canCreateContacts") and not bool(perms.canCreateContacts()):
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
        # Always exclude Google and Exchange containers from native write enumeration
        # to prevent CoreData NSCocoaErrorDomain Code=134092 faults on mirrored stores.
        if hint in ("google", "m365"):
            return False
        if is_default or (preferred_container_id and cid == str(preferred_container_id).strip()):
            return True
        return hint in ("icloud", "local")

    def _enumerate_writable_contact_ids(
        self,
        skip_providers: Optional[Set[str]] = None,
        preferred_container_id: Optional[str] = None,
        ttl_seconds: float = 30.0,
    ) -> Optional[Set[str]]:
        """Enumerate contact identifiers inside writable native containers only."""
        if self._store is None or Contacts is None:
            return None
        ok, _ = self.ensure_access(request_if_needed=False)
        if not ok:
            return None
        cache_key = (
            tuple(sorted(str(p).strip().lower() for p in (skip_providers or set()) if str(p).strip())),
            str(preferred_container_id or "").strip(),
        )
        now = time.monotonic()
        if (
            self._writable_ids_cache is not None
            and self._writable_ids_cache_key == cache_key
            and (now - self._writable_ids_cache_ts) < ttl_seconds
        ):
            return self._writable_ids_cache
        id_key = getattr(Contacts, "CNContactIdentifierKey", None)
        if id_key is None:
            return None
        try:
            containers, err = self._store.containersMatchingPredicate_error_(None, None)
        except Exception:
            return None
        if err is not None or containers is None:
            return None
        try:
            default_id = str(self._store.defaultContainerIdentifier() or "").strip()
        except Exception:
            default_id = ""
        writable_ids: Set[str] = set()
        for c in containers:
            if not self._is_writable_native_container(
                c,
                default_container_id=default_id,
                skip_providers=skip_providers,
                preferred_container_id=preferred_container_id,
            ):
                continue
            cid = str(c.identifier() or "").strip()
            if not cid:
                continue
            try:
                pred = Contacts.CNContact.predicateForContactsInContainerWithIdentifier_(cid)
                items, fetch_err = self._store.unifiedContactsMatchingPredicate_keysToFetch_error_(
                    pred, [id_key], None
                )
                if fetch_err is None and items is not None:
                    for item in items:
                        ident = str(item.identifier() or "").strip()
                        if ident:
                            writable_ids.add(ident)
            except Exception:
                continue
        self._writable_ids_cache_key = cache_key
        self._writable_ids_cache_ts = now
        self._writable_ids_cache = writable_ids
        return writable_ids

    def _resolve_writable_container_id(
        self,
        preferred_id: Optional[str] = None,
        skip_providers: Optional[Set[str]] = None,
    ) -> str:
        containers, err = self._store.containersMatchingPredicate_error_(None, None)
        if err is not None:
            raise RuntimeError(f"Failed to enumerate macOS Contacts containers: {err}")
        try:
            default_id = str(self._store.defaultContainerIdentifier() or "").strip()
        except Exception:
            default_id = ""
        writable = [
            c
            for c in (containers or [])
            if self._is_writable_container(
                c, skip_providers=skip_providers, default_container_id=default_id
            )
        ]
        by_id = {str(c.identifier()): c for c in writable}
        if preferred_id and str(preferred_id).strip() in by_id:
            return str(preferred_id).strip()
        if default_id and default_id in by_id:
            return default_id
        if writable:
            local_type = getattr(Contacts, "CNContainerTypeLocal", 1)
            for c in writable:
                try:
                    if int(c.type()) == local_type:
                        return str(c.identifier())
                except Exception:
                    pass
            return str(writable[0].identifier())
        raise RuntimeError(
            "No writable macOS Contacts container found (default and all containers are read-only or unavailable)."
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
                if skip_providers and hint and hint in skip_providers:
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

    def _fetch_contact_for_mutation(self, identifier: str) -> Optional[Any]:
        clean_id = str(identifier or "").strip()
        if not clean_id:
            return None
        for include_note in (True, False):
            keys = self._keys_to_fetch(include_note=include_note, full=True)
            try:
                contact, err = self._store.unifiedContactWithIdentifier_keysToFetch_error_(clean_id, keys, None)
            except Exception:
                if not include_note:
                    return None
                continue
            if contact is not None:
                return contact
            if err is not None and hasattr(err, "code") and int(err.code()) == 200:
                return None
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

    def _cn_to_record(self, cn: Any, container_name: Optional[str] = None) -> Optional[RemoteContactRecord]:
        first, last = str(cn.givenName() or "").strip(), str(cn.familyName() or "").strip()
        nick = str(cn.nickname() or "").strip() or None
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
            f"Company: {str(cn.organizationName() or '').strip()}" if str(cn.organizationName() or "").strip() else "",
            f"Title: {str(cn.jobTitle() or '').strip()}" if str(cn.jobTitle() or "").strip() else "",
            str(cn.note() or "").strip() if cn.isKeyAvailable_(Contacts.CNContactNoteKey) else "",
        ] if p]
        if not first and not last and not emails and not phones:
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
            first_name=first or (str(emails[0].email).split("@")[0] if emails else "Unknown"),
            last_name=last, nick_name=nick, emails=emails, phones=phones, addresses=addresses,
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
                    pred = Contacts.CNContact.predicateForContactsInContainerWithIdentifier_(cont["id"])
                    items, err = self._store.unifiedContactsMatchingPredicate_keysToFetch_error_(pred, keys, None)
                    if err is not None:
                        raise RuntimeError(str(err))
                    for cn in items or []:
                        cid = str(cn.identifier())
                        if cid not in seen_ids:
                            rec = self._cn_to_record(cn, container_name=cont["name"])
                            if rec is not None:
                                seen_ids.add(cid)
                                records.append(rec)
                if not all_containers:
                    req = Contacts.CNContactFetchRequest.alloc().initWithKeysToFetch_(keys)
                    def _blk(cn: Any, _stop: Any) -> None:
                        rec = self._cn_to_record(cn)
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
                provider="macos", remote_id=str(g.identifier()), members=[],
            )
            for g in groups
        ]

    def _populate_mutable_contact(self, mutable: Any, contact: CanonicalContact) -> None:
        mutable.setGivenName_(str(contact.first_name or "").strip())
        mutable.setFamilyName_(str(contact.last_name or "").strip())
        mutable.setNickname_(str(contact.nick_name or "").strip())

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
        allow_create: bool = False,
        skip_providers: Optional[Set[str]] = None,
        writable_contact_ids: Optional[Set[str]] = None,
    ) -> PushResult:
        ok, msg = self.ensure_access(request_if_needed=True)
        if not ok or self._store is None:
            raise RuntimeError(msg)

        contact_id = str(contact.id)
        contact_name = f"{contact.first_name or ''} {contact.last_name or ''}".strip() or "Unnamed Contact"
        remote_id = _resolve_macos_remote_id(contact, link)
        mutable, is_update = None, False

        if not remote_id:
            if not allow_create:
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
        else:
            effective_writable_ids = (
                writable_contact_ids
                if writable_contact_ids is not None
                else self._enumerate_writable_contact_ids(
                    skip_providers=skip_providers,
                    preferred_container_id=container_id,
                )
            )
            if effective_writable_ids is not None and remote_id not in effective_writable_ids:
                log_event(
                    "INFO",
                    "macos",
                    "push",
                    f"Skipping macOS push for '{contact_name}' (remote_id={remote_id}): not in writable native container.",
                    details={
                        "contact_id": contact_id,
                        "remote_id": remote_id,
                        "reason": "non_writable_container",
                    },
                )
                return PushResult(
                    remote_id=remote_id,
                    etag=link.etag if link else None,
                    conflict=False,
                    skipped=True,
                    skip_reason="non_writable_container",
                )
            writable, ro_reason = self._inspect_contact_writability(
                remote_id, skip_providers=skip_providers
            )
            if writable is False:
                log_event(
                    "INFO",
                    "macos",
                    "push",
                    f"Skipping macOS push for '{contact_name}' (remote_id={remote_id}): {ro_reason}.",
                    details={
                        "contact_id": contact_id,
                        "remote_id": remote_id,
                        "reason": ro_reason or "readonly_container",
                    },
                )
                return PushResult(
                    remote_id=remote_id,
                    etag=link.etag if link else None,
                    conflict=False,
                    skipped=True,
                    skip_reason=ro_reason or "readonly_container",
                )

            existing = self._fetch_contact_for_mutation(remote_id)
            if existing is not None:
                is_unified_flag = False
                try:
                    raw_unified = getattr(existing, "isUnified", None)
                    if callable(raw_unified):
                        is_unified_flag = bool(raw_unified())
                    elif isinstance(raw_unified, bool):
                        is_unified_flag = raw_unified
                except Exception:
                    is_unified_flag = False
                if is_unified_flag and writable is None:
                    log_event(
                        "INFO",
                        "macos",
                        "push",
                        f"Skipping unified macOS contact '{contact_name}' (remote_id={remote_id}) with indeterminate container writability.",
                        details={"contact_id": contact_id, "remote_id": remote_id, "reason": "unified_readonly"},
                    )
                    return PushResult(
                        remote_id=remote_id,
                        etag=link.etag if link else None,
                        conflict=False,
                        skipped=True,
                        skip_reason="unified_readonly",
                    )
                mutable, is_update = existing.mutableCopy(), True
            elif not allow_create:
                log_event(
                    "INFO",
                    "macos",
                    "push",
                    f"Skipping macOS push for '{contact_name}' (remote_id={remote_id}): native macOS record not found.",
                    details={"contact_id": contact_id, "remote_id": remote_id, "reason": "not_found_in_macos"},
                )
                return PushResult(
                    remote_id=remote_id,
                    etag=link.etag if link else None,
                    conflict=False,
                    skipped=True,
                    skip_reason="not_found_in_macos",
                )

        target_container_id: Optional[str] = None
        if mutable is None:
            target_container_id = self._resolve_writable_container_id(
                preferred_id=container_id, skip_providers=skip_providers
            )
            mutable = Contacts.CNMutableContact.alloc().init()

        self._populate_mutable_contact(mutable, contact)
        synced_avatar_hash = link.last_synced_avatar_hash if link else None
        if contact.avatar_hash and (not is_update or contact.avatar_hash != synced_avatar_hash):
            photo_bytes = read_contact_original_avatar(contact.id)
            if photo_bytes:
                try:
                    mutable.setImageData_(photo_bytes)
                    synced_avatar_hash = contact.avatar_hash
                except Exception:
                    pass
        req = Contacts.CNSaveRequest.alloc().init()
        if is_update:
            req.updateContact_(mutable)
        else:
            req.addContact_toContainerWithIdentifier_(mutable, target_container_id)

        action = "update" if is_update else f"add(container={target_container_id})"
        try:
            saved, err = self._store.executeSaveRequest_error_(req, None)
        except Exception as exc:
            skip_reason = _is_skippable_macos_save_error(exc)
            if skip_reason:
                log_event(
                    "INFO",
                    "macos",
                    "push",
                    f"Skipping macOS Contacts {action} for '{contact_name}' (remote_id={remote_id or 'new'}): {skip_reason} ({exc})",
                    details={
                        "contact_id": contact_id,
                        "remote_id": remote_id,
                        "action": action,
                        "reason": skip_reason,
                    },
                )
                return PushResult(
                    remote_id=remote_id or "",
                    etag=link.etag if link else None,
                    conflict=False,
                    skipped=True,
                    skip_reason=skip_reason,
                )
            err_msg = f"macOS Contacts {action} exception for '{contact_name}' (id={contact_id}): {exc}"
            log_event(
                "ERROR",
                "macos",
                "push",
                err_msg,
                details={"contact_id": contact_id, "contact_name": contact_name, "action": action},
            )
            raise MacOSContactSaveError(err_msg, contact_id=contact_id, contact_name=contact_name) from exc

        if not saved or err is not None:
            skip_reason = _is_skippable_macos_save_error(err)
            if skip_reason:
                log_event(
                    "INFO",
                    "macos",
                    "push",
                    f"Skipping macOS Contacts {action} for '{contact_name}' (remote_id={remote_id or 'new'}): {skip_reason} ({err})",
                    details={
                        "contact_id": contact_id,
                        "remote_id": remote_id,
                        "action": action,
                        "reason": skip_reason,
                        "error": str(err),
                    },
                )
                return PushResult(
                    remote_id=remote_id or "",
                    etag=link.etag if link else None,
                    conflict=False,
                    skipped=True,
                    skip_reason=skip_reason,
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
        if self._writable_ids_cache is not None and saved_remote_id:
            self._writable_ids_cache.add(saved_remote_id)
        return PushResult(
            remote_id=saved_remote_id,
            etag=None,
            conflict=False,
            synced_avatar_hash=synced_avatar_hash,
        )

    def delete_contact_sync(self, remote_id: str) -> bool:
        ok, msg = self.ensure_access(request_if_needed=True)
        if not ok or self._store is None:
            raise RuntimeError(msg)
        existing = self._fetch_contact_for_mutation(remote_id)
        if existing is None:
            return True
        req = Contacts.CNSaveRequest.alloc().init()
        req.deleteContact_(existing.mutableCopy())
        saved, err = self._store.executeSaveRequest_error_(req, None)
        if not saved or err is not None:
            log_event(
                "ERROR",
                "macos",
                "delete",
                f"Failed to delete macOS contact {remote_id}: {err}",
                details={"remote_id": remote_id, "error": str(err)},
            )
            return False
        return True

    def save_group_sync(self, name: str, remote_id: Optional[str] = None) -> Optional[str]:
        ok, _ = self.ensure_access(request_if_needed=False)
        if not ok or self._store is None:
            return None
        clean_name = str(name or "").strip() or "Untitled Group"
        req = Contacts.CNSaveRequest.alloc().init()
        if remote_id:
            pred = Contacts.CNGroup.predicateForGroupsWithIdentifiers_([remote_id])
            found, _ = self._store.groupsMatchingPredicate_error_(pred, None)
            if found:
                mg = found[0].mutableCopy()
                mg.setName_(clean_name)
                req.updateGroup_(mg)
                saved, _ = self._store.executeSaveRequest_error_(req, None)
                return str(mg.identifier()) if saved else None
        try:
            target_container_id = self._resolve_writable_container_id()
        except Exception as exc:
            log_event("ERROR", "macos", "push", f"Failed to resolve writable container for group '{clean_name}': {exc}")
            return None
        mg = Contacts.CNMutableGroup.alloc().init()
        mg.setName_(clean_name)
        req.addGroup_toContainerWithIdentifier_(mg, target_container_id)
        saved, _ = self._store.executeSaveRequest_error_(req, None)
        return str(mg.identifier()) if saved else None

    def _group_in_writable_container(self, group_remote_id: str) -> Optional[bool]:
        try:
            pred = Contacts.CNContainer.predicateForContainerOfGroupWithIdentifier_(group_remote_id)
            containers, err = self._store.containersMatchingPredicate_error_(pred, None)
            if err is not None or not containers:
                return None
            return any(self._is_writable_container(c) for c in containers)
        except Exception:
            return None

    def sync_group_members_sync(
        self,
        remote_id: str,
        member_remote_ids: List[str],
        name: Optional[str] = None,
        remove_missing: bool = False,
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
        if self._group_in_writable_container(clean_gid) is False:
            msg_ro = f"macOS group '{group_obj.name()}' ({clean_gid}) resides in a read-only container; keeping canonical state only."
            log_event("WARN", "macos", "group", msg_ro, details={"remote_id": clean_gid})
            result["errors"].append(msg_ro)
            return result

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

        existing_member_ids: Set[str] = set()
        try:
            m_pred = Contacts.CNContact.predicateForContactsInGroupWithIdentifier_(clean_gid)
            existing_contacts, m_err = self._store.unifiedContactsMatchingPredicate_keysToFetch_error_(
                m_pred, [Contacts.CNContactIdentifierKey], None
            )
            if m_err is None and existing_contacts:
                existing_member_ids = {str(c.identifier()) for c in existing_contacts if c.identifier()}
        except Exception as exc:
            log_event("WARN", "macos", "group", f"Could not inspect current members of macOS group {clean_gid}: {exc}")

        desired_ids = [str(mid).strip() for mid in member_remote_ids if str(mid or "").strip()]
        desired_set = set(desired_ids)

        for mid in desired_ids:
            if mid in existing_member_ids:
                continue
            cn_contact = self._fetch_contact_for_mutation(mid)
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
                cn_contact = self._fetch_contact_for_mutation(eid)
                if cn_contact is None:
                    continue
                try:
                    req = Contacts.CNSaveRequest.alloc().init()
                    req.removeMember_fromGroup_(cn_contact, group_obj)
                    saved, save_err = self._store.executeSaveRequest_error_(req, None)
                    if saved and save_err is None:
                        result["removed"] += 1
                    else:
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

    def delete_group_sync(self, remote_id: str) -> bool:
        ok, _ = self.ensure_access(request_if_needed=False)
        if not ok or self._store is None:
            return False
        pred = Contacts.CNGroup.predicateForGroupsWithIdentifiers_([remote_id])
        found, _ = self._store.groupsMatchingPredicate_error_(pred, None)
        if not found:
            return True
        req = Contacts.CNSaveRequest.alloc().init()
        req.deleteGroup_(found[0].mutableCopy())
        saved, _ = self._store.executeSaveRequest_error_(req, None)
        return bool(saved)

    async def pull(self, credentials: Dict[str, Any], sync_token: Optional[str] = None) -> PullResult:
        self._writable_ids_cache = None
        raw_skip = credentials.get("skip_providers") if isinstance(credentials, dict) else None
        skip_providers: Set[str] = set()
        if isinstance(raw_skip, (list, set, tuple)):
            skip_providers = {str(p).strip().lower() for p in raw_skip if str(p).strip()}
        records = await asyncio.to_thread(self.fetch_contacts_sync, skip_providers)
        return PullResult(records=records, deleted_remote_ids=[], next_sync_token=sync_token)

    async def push(self, credentials: Dict[str, Any], contact: CanonicalContact, link: Optional[ProviderLink] = None) -> PushResult:
        container_id = credentials.get("container_id") if isinstance(credentials, dict) else None
        allow_create = bool(credentials.get("_allow_create", False)) if isinstance(credentials, dict) else False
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
        )

    async def delete(self, credentials: Dict[str, Any], link: ProviderLink) -> bool:
        return await asyncio.to_thread(self.delete_contact_sync, link.remote_id)


def inspect_macos_containers(request_if_needed: bool = False) -> List[Dict[str, Any]]:
    """Inspect CNContactStore containers and return metadata, counts, and provider hints."""
    provider = MacOSContactsProvider()
    return provider.inspect_containers(request_if_needed=request_if_needed)
