import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from bridge.models import CanonicalContact, EmailEntry, PhoneEntry, ProviderLink
from bridge.providers import macos_contacts


class _FakeNSError:
    def __init__(self, domain: str, code: int, description: str = ""):
        self._domain = domain
        self._code = code
        self._description = description or f"{domain} Code={code}"

    def domain(self):
        return self._domain

    def code(self):
        return self._code

    def localizedDescription(self):
        return self._description

    def __str__(self):
        return self._description


def _fake_container(identifier: str, name: str, ctype: int):
    c = MagicMock()
    c.identifier.return_value = identifier
    c.name.return_value = name
    c.type.return_value = ctype
    c.isGuardianRestricted.return_value = False
    return c


class TestMacOSContactsProvider(unittest.TestCase):
    def setUp(self):
        p = patch.object(macos_contacts, "log_event")
        p.start()
        self.addCleanup(p.stop)
        if macos_contacts.Contacts is None:
            fake_contacts = SimpleNamespace(
                CNContainerTypeUnassigned=0,
                CNContainerTypeLocal=1,
                CNContainerTypeExchange=2,
                CNContainerTypeCardDAV=3,
                CNContactStore=MagicMock(),
                CNContact=MagicMock(),
                CNSaveRequest=MagicMock(),
                CNMutableContact=MagicMock(),
            )
            cp = patch.object(macos_contacts, "Contacts", fake_contacts)
            cp.start()
            self.addCleanup(cp.stop)

    def test_excluded_write_containers(self):
        for name in (
            "Google",
            "alex@gmail.com",
            "Work Exchange",
            "Outlook",
            "Microsoft 365",
            "Office 365",
        ):
            self.assertTrue(
                macos_contacts._is_excluded_write_container(name, 3),
                f"Expected {name!r} to be excluded",
            )

        for name in ("iCloud", "Card", "On My Mac", "Contacts"):
            self.assertFalse(
                macos_contacts._is_excluded_write_container(name, 3),
                f"Expected {name!r} to be allowed",
            )

    def test_skippable_macos_save_errors(self):
        ro_err = _FakeNSError("CNErrorDomain", 206, "Read-only record")
        self.assertEqual(
            macos_contacts._is_skippable_macos_save_error(ro_err), "skipped_read_only"
        )

        cd_err = _FakeNSError("NSCocoaErrorDomain", 134092, "CoreData fault")
        self.assertEqual(
            macos_contacts._is_skippable_macos_save_error(cd_err),
            "mirrored_or_faulting_container",
        )

        other_err = _FakeNSError("CNErrorDomain", 999, "Transient")
        self.assertIsNone(macos_contacts._is_skippable_macos_save_error(other_err))

    def test_primary_container_resolution_excludes_mirrored_accounts(self):
        containers = [
            _fake_container("local-1:ABContainer", "On My Mac", 1),
            _fake_container("exchange-1:ABContainer", "Exchange", 2),
            _fake_container("icloud-1:ABContainer", "iCloud", 3),
            _fake_container("google-1:ABContainer", "Google", 3),
            _fake_container("gmail-1:ABContainer", "alex@gmail.com", 3),
        ]
        store = MagicMock()
        store.containersMatchingPredicate_error_.return_value = (containers, None)
        store.defaultContainerIdentifier.return_value = "icloud-1:ABContainer"
        store.accountsMatchingPredicate_error_.return_value = ([], None)

        provider = macos_contacts.MacOSContactsProvider()
        provider._store = store

        with patch.object(macos_contacts, "Contacts", macos_contacts.Contacts):
            cid = provider._resolve_primary_writable_container_id()

        self.assertEqual(cid, "icloud-1:ABContainer")

    def test_save_contact_sync_skips_coredata_fault_without_creating_duplicate(self):
        store = MagicMock()
        store.containersMatchingPredicate_error_.return_value = (
            [_fake_container("icloud-1:ABContainer", "iCloud", 3)],
            None,
        )
        store.defaultContainerIdentifier.return_value = "icloud-1:ABContainer"
        store.accountsMatchingPredicate_error_.return_value = ([], None)

        existing_cn = MagicMock()
        mutable_cn = MagicMock()
        mutable_cn.identifier.return_value = "EXISTING-UUID:ABPerson"
        existing_cn.mutableCopy.return_value = mutable_cn
        store.unifiedContactWithIdentifier_keysToFetch_error_.return_value = (
            existing_cn,
            None,
        )
        store.unifiedContactsMatchingPredicate_keysToFetch_error_.return_value = ([], None)
        store.executeSaveRequest_error_.return_value = (
            False,
            _FakeNSError("NSCocoaErrorDomain", 134092, "CoreData fault"),
        )

        save_req = MagicMock()
        provider = macos_contacts.MacOSContactsProvider()
        provider._store = store
        provider.ensure_access = MagicMock(return_value=(True, "ok"))
        provider._dedup_done_container_ids.add("icloud-1:ABContainer")

        contact = CanonicalContact(
            first_name="Alex",
            last_name="Example",
            emails=[EmailEntry(label="Work", email="alex@example.com")],
            phones=[PhoneEntry(label="Mobile", number="+15550100101")],
        )
        link = ProviderLink(provider="macos", remote_id="EXISTING-UUID:ABPerson")

        with patch.object(
            macos_contacts.Contacts, "CNSaveRequest", return_value=save_req
        ), patch.object(
            provider, "_populate_mutable_contact"
        ), patch.object(
            provider,
            "_get_primary_container_index",
            return_value={
                "ids": {"EXISTING-UUID:ABPerson"},
                "contacts": {"EXISTING-UUID:ABPerson": existing_cn},
                "contact_container_by_id": {"EXISTING-UUID:ABPerson": "icloud-1:ABContainer"},
                "by_email": {},
                "by_email_all": {},
                "by_phone": {},
                "by_phone_all": {},
                "by_name": {},
                "by_name_all": {},
                "has_image": set(),
                "emails_by_id": {},
                "phones_by_id": {},
                "names_by_id": {},
                "display_name_by_id": {},
            },
        ):
            result = provider.save_contact_sync(contact, link=link)

        self.assertTrue(result.skipped)
        self.assertEqual(result.skip_reason, "mirrored_or_faulting_container")
        save_req.addContact_toContainerWithIdentifier_.assert_not_called()

    def test_save_contact_sync_blocks_container_none_fallback(self):
        store = MagicMock()
        store.containersMatchingPredicate_error_.return_value = (
            [
                _fake_container("icloud-1:ABContainer", "iCloud", 3),
                _fake_container("google-1:ABContainer", "Google", 3),
            ],
            None,
        )
        store.defaultContainerIdentifier.return_value = "icloud-1:ABContainer"
        store.accountsMatchingPredicate_error_.return_value = ([], None)
        store.unifiedContactsMatchingPredicate_keysToFetch_error_.return_value = ([], None)
        store.executeSaveRequest_error_.return_value = (
            False,
            _FakeNSError("CNErrorDomain", 500, "Simulated primary write failure"),
        )

        save_req = MagicMock()
        mutable_cn = MagicMock()
        mutable_cn.identifier.return_value = "NEW-UUID:ABPerson"

        provider = macos_contacts.MacOSContactsProvider()
        provider._store = store
        provider.ensure_access = MagicMock(return_value=(True, "ok"))
        provider._dedup_done_container_ids.add("icloud-1:ABContainer")

        contact = CanonicalContact(
            first_name="Jordan",
            last_name="Sample",
            emails=[EmailEntry(label="Work", email="jordan@example.com")],
        )

        with patch.object(
            macos_contacts.Contacts, "CNSaveRequest", return_value=save_req
        ), patch.object(
            macos_contacts.Contacts, "CNMutableContact", return_value=mutable_cn
        ), patch.object(
            provider, "_populate_mutable_contact"
        ), patch.object(
            provider,
            "_get_primary_container_index",
            return_value={
                "ids": set(),
                "contacts": {},
                "contact_container_by_id": {},
                "by_email": {},
                "by_email_all": {},
                "by_phone": {},
                "by_phone_all": {},
                "by_name": {},
                "by_name_all": {},
                "has_image": set(),
                "emails_by_id": {},
                "phones_by_id": {},
                "names_by_id": {},
                "display_name_by_id": {},
            },
        ):
            result = provider.save_contact_sync(contact, link=None)

        self.assertTrue(result.skipped)

        for call in save_req.addContact_toContainerWithIdentifier_.call_args_list:
            self.assertIsNotNone(call.args[1], "Must never pass container=None")
            self.assertNotEqual(call.args[1], "google-1:ABContainer")


if __name__ == "__main__":
    unittest.main()
