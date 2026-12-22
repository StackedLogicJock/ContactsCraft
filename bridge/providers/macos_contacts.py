import asyncio
import sys
import threading
import uuid
from typing import Any, Dict, List, Optional, Tuple

Contacts: Any = None
try:
    import Contacts as _Contacts  # type: ignore[import-not-found]
    Contacts = _Contacts
except Exception:
    Contacts = None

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


def _clean_label(raw: Optional[str], default: str = "Other") -> str:
    text = str(raw or "").strip()
    if not text:
        return default
    return _LABEL_MAP.get(text, text.replace("_$!<", "").replace(">!$_", "") or default)


def _cn_label(label: str, is_phone: bool = False) -> Any:
    if Contacts is None:
        return label
    low = (label or "").strip().lower()
    if low == "home":
        return Contacts.CNLabelHome
    if low == "work":
        return Contacts.CNLabelWork
    if is_phone and low in ("mobile", "cell"):
        return Contacts.CNLabelPhoneNumberMobile
    return Contacts.CNLabelOther


def _classify_container(name: str, ctype: int) -> str:
    low = (name or "").strip().lower()
    if "icloud" in low:
        return "iCloud"
    if "google" in low or "gmail" in low:
        return "Google"
    if any(k in low for k in ("exchange", "office", "microsoft", "outlook")):
        return "Exchange"
    if Contacts is not None:
        if ctype == getattr(Contacts, "CNContainerTypeExchange", -1):
            return "Exchange"
        if ctype == getattr(Contacts, "CNContainerTypeLocal", -1):
            return "On My Mac"
    return (name or "").strip() or "On My Mac"


class MacOSContactsProvider(BaseSyncAdapter):
    """Zero-credential macOS Native Contacts provider backed by Contacts.CNContactStore."""

    provider: ProviderType = "macos"

    def __init__(self) -> None:
        self._store: Any = Contacts.CNContactStore.alloc().init() if Contacts is not None else None

    @staticmethod
    def is_available() -> bool:
        return sys.platform == "darwin" and Contacts is not None

    def _keys_to_fetch(self, include_note: bool = True) -> List[Any]:
        keys = [
            Contacts.CNContactIdentifierKey, Contacts.CNContactGivenNameKey,
            Contacts.CNContactFamilyNameKey, Contacts.CNContactNicknameKey,
            Contacts.CNContactEmailAddressesKey, Contacts.CNContactPhoneNumbersKey,
            Contacts.CNContactPostalAddressesKey, Contacts.CNContactOrganizationNameKey,
            Contacts.CNContactJobTitleKey,
        ]
        if include_note:
            keys.append(Contacts.CNContactNoteKey)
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

    def list_containers(self) -> List[Dict[str, str]]:
        ok, msg = self.ensure_access(request_if_needed=True)
        if not ok or self._store is None:
            raise RuntimeError(msg)
        containers, err = self._store.containersMatchingPredicate_error_(None, None)
        if err is not None or not containers:
            return []
        return [
            {"id": str(c.identifier()), "name": _classify_container(str(c.name() or ""), int(c.type())),
             "raw_name": str(c.name() or "").strip() or "On My Mac"}
            for c in containers
        ]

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
        return RemoteContactRecord(
            provider="macos", remote_id=str(cn.identifier()),
            first_name=first or (str(emails[0].email).split("@")[0] if emails else "Unknown"),
            last_name=last, nick_name=nick, emails=emails, phones=phones, addresses=addresses,
            notes="\n".join(note_parts) if note_parts else None,
        )

    def fetch_contacts_sync(self) -> List[RemoteContactRecord]:
        ok, msg = self.ensure_access(request_if_needed=True)
        if not ok or self._store is None:
            raise RuntimeError(msg)
        records, seen_ids = [], set()
        containers = self.list_containers()
        for include_note in (True, False):
            keys = self._keys_to_fetch(include_note=include_note)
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
                if not containers:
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

    def save_contact_sync(self, contact: CanonicalContact, link: Optional[ProviderLink] = None) -> PushResult:
        ok, msg = self.ensure_access(request_if_needed=True)
        if not ok or self._store is None:
            raise RuntimeError(msg)
        mutable, is_update = None, False
        if link and link.remote_id:
            pred = Contacts.CNContact.predicateForContactsWithIdentifiers_([link.remote_id])
            found, _ = self._store.unifiedContactsMatchingPredicate_keysToFetch_error_(pred, self._keys_to_fetch(False), None)
            if found:
                mutable, is_update = found[0].mutableCopy(), True
        if mutable is None:
            mutable = Contacts.CNMutableContact.alloc().init()
        mutable.setGivenName_(contact.first_name or "")
        mutable.setFamilyName_(contact.last_name or "")
        mutable.setNickname_(contact.nick_name or "")
        mutable.setEmailAddresses_([Contacts.CNLabeledValue.labeledValueWithLabel_value_(_cn_label(e.label), str(e.email)) for e in contact.emails])
        mutable.setPhoneNumbers_([Contacts.CNLabeledValue.labeledValueWithLabel_value_(_cn_label(p.label, True), Contacts.CNPhoneNumber.phoneNumberWithStringValue_(p.number)) for p in contact.phones])
        addr_vals = []
        for a in contact.addresses:
            pa = Contacts.CNMutablePostalAddress.alloc().init()
            pa.setStreet_(a.street or ""); pa.setCity_(a.city or ""); pa.setState_(a.state or "")
            pa.setPostalCode_(a.zip or ""); pa.setCountry_(a.country or "")
            addr_vals.append(Contacts.CNLabeledValue.labeledValueWithLabel_value_(_cn_label(a.label), pa))
        mutable.setPostalAddresses_(addr_vals)
        req = Contacts.CNSaveRequest.alloc().init()
        req.updateContact_(mutable) if is_update else req.addContact_toContainerWithIdentifier_(mutable, None)
        saved, err = self._store.executeSaveRequest_error_(req, None)
        if not saved or err is not None:
            raise RuntimeError(f"Failed to save macOS contact: {err}")
        return PushResult(remote_id=str(mutable.identifier()), etag=None, conflict=False)

    def delete_contact_sync(self, remote_id: str) -> bool:
        ok, msg = self.ensure_access(request_if_needed=True)
        if not ok or self._store is None:
            raise RuntimeError(msg)
        pred = Contacts.CNContact.predicateForContactsWithIdentifiers_([remote_id])
        found, _ = self._store.unifiedContactsMatchingPredicate_keysToFetch_error_(pred, [Contacts.CNContactIdentifierKey], None)
        if not found:
            return True
        req = Contacts.CNSaveRequest.alloc().init()
        req.deleteContact_(found[0].mutableCopy())
        saved, _ = self._store.executeSaveRequest_error_(req, None)
        return bool(saved)

    def save_group_sync(self, name: str, remote_id: Optional[str] = None) -> Optional[str]:
        ok, _ = self.ensure_access(request_if_needed=False)
        if not ok or self._store is None:
            return None
        req = Contacts.CNSaveRequest.alloc().init()
        if remote_id:
            pred = Contacts.CNGroup.predicateForGroupsWithIdentifiers_([remote_id])
            found, _ = self._store.groupsMatchingPredicate_error_(pred, None)
            if found:
                mg = found[0].mutableCopy()
                mg.setName_(name)
                req.updateGroup_(mg)
                saved, _ = self._store.executeSaveRequest_error_(req, None)
                return str(mg.identifier()) if saved else None
        mg = Contacts.CNMutableGroup.alloc().init()
        mg.setName_(name)
        req.addGroup_toContainerWithIdentifier_(mg, None)
        saved, _ = self._store.executeSaveRequest_error_(req, None)
        return str(mg.identifier()) if saved else None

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
        records = await asyncio.to_thread(self.fetch_contacts_sync)
        return PullResult(records=records, deleted_remote_ids=[], next_sync_token=sync_token)

    async def push(self, credentials: Dict[str, Any], contact: CanonicalContact, link: Optional[ProviderLink] = None) -> PushResult:
        return await asyncio.to_thread(self.save_contact_sync, contact, link)

    async def delete(self, credentials: Dict[str, Any], link: ProviderLink) -> bool:
        return await asyncio.to_thread(self.delete_contact_sync, link.remote_id)
