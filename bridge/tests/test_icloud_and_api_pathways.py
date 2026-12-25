import importlib
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from bridge.dedupe import ContactDeduplicator
from bridge.models import (
    AccountConfig,
    BackupSettings,
    CanonicalContact,
    EmailEntry,
    PhoneEntry,
    ProviderLink,
)
from bridge.sync_engine import (
    BaseSyncAdapter,
    HubSyncEngine,
    ICloudSyncAdapter,
    PullResult,
    PushResult,
    RemoteContactRecord,
)


def _mock_http_response(status_code: int, text: str = "", headers=None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.headers = headers or {}
    return resp


class _FakeCloudAdapter(BaseSyncAdapter):
    def __init__(self, provider: str):
        self.provider = provider
        self.remote_records = {}
        self.pulls = 0
        self.pushed = []
        self.deleted = []

    async def pull(self, credentials, sync_token=None):
        self.pulls += 1
        return PullResult(
            records=list(self.remote_records.values()),
            deleted_remote_ids=[],
            next_sync_token=f"{self.provider}-tok-{self.pulls}",
        )

    async def push(self, credentials, contact, link=None):
        self.pushed.append(str(contact.id))
        remote_id = (
            link.remote_id
            if link
            else f"{self.provider}/fake-{contact.id}"
        )
        etag = f'"{self.provider}-etag-{len(self.pushed)}"'
        self.remote_records[remote_id] = RemoteContactRecord(
            provider=self.provider,
            remote_id=remote_id,
            etag=etag,
            first_name=contact.first_name,
            last_name=contact.last_name,
            company=contact.company,
            emails=list(contact.emails),
            phones=list(contact.phones),
        )
        return PushResult(remote_id=remote_id, etag=etag)

    async def delete(self, credentials, link):
        self.deleted.append(link.remote_id)
        self.remote_records.pop(link.remote_id, None)
        return True


class TestICloudAdapter(unittest.IsolatedAsyncioTestCase):
    async def test_icloud_pull_parses_carddav_vcard(self):
        vcard = (
            "BEGIN:VCARD\r\n"
            "VERSION:3.0\r\n"
            "UID:synthetic-icloud-uid-1\r\n"
            "FN:Alex Example\r\n"
            "N:Example;Alex;;;\r\n"
            "ORG:Example Cloud\r\n"
            "EMAIL;TYPE=WORK:alex@example.com\r\n"
            "TEL;TYPE=CELL:+15550100123\r\n"
            "END:VCARD\r\n"
        )
        multistatus_xml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<d:multistatus xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">'
            "  <d:response>"
            "    <d:href>/123/carddavhome/card/synthetic-icloud-uid-1.vcf</d:href>"
            "    <d:propstat>"
            "      <d:prop>"
            '        <d:getetag>"icloud-etag-1"</d:getetag>'
            f"        <card:address-data>{vcard}</card:address-data>"
            "      </d:prop>"
            "      <d:status>HTTP/1.1 200 OK</d:status>"
            "    </d:propstat>"
            "  </d:response>"
            "  <d:sync-token>https://contacts.icloud.com/sync/tok-1</d:sync-token>"
            "</d:multistatus>"
        )

        client = MagicMock()
        client.request = AsyncMock(return_value=_mock_http_response(207, text=multistatus_xml))
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)

        adapter = ICloudSyncAdapter()
        creds = {
            "apple_id": "alex@example.com",
            "app_password": "fake-app-password",
            "addressbook_url": "https://contacts.icloud.com/123/carddavhome/card",
        }
        with patch("bridge.sync_engine.httpx.AsyncClient", return_value=client):
            result = await adapter.pull(creds, sync_token=None)

        self.assertEqual(len(result.records), 1)
        rec = result.records[0]
        self.assertEqual(rec.first_name, "Alex")
        self.assertEqual(rec.last_name, "Example")
        self.assertEqual(rec.emails[0].email, "alex@example.com")
        self.assertEqual(result.next_sync_token, "https://contacts.icloud.com/sync/tok-1")

    async def test_icloud_push_puts_vcard_and_returns_etag(self):
        client = MagicMock()
        client.put = AsyncMock(
            return_value=_mock_http_response(201, headers={"etag": '"icloud-etag-2"'})
        )
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)

        adapter = ICloudSyncAdapter()
        creds = {
            "apple_id": "alex@example.com",
            "app_password": "fake-app-password",
            "addressbook_url": "https://contacts.icloud.com/123/carddavhome/card",
        }
        contact = CanonicalContact(
            first_name="Jordan",
            last_name="Cloud",
            emails=[EmailEntry(label="Work", email="jordan@example.com")],
            phones=[PhoneEntry(label="Mobile", number="+15550100456")],
        )

        with patch("bridge.sync_engine.httpx.AsyncClient", return_value=client):
            res = await adapter.push(creds, contact, link=None)

        self.assertEqual(res.etag, '"icloud-etag-2"')
        self.assertIn(".vcf", res.remote_id)
        put_call = client.put.call_args_list[-1]
        self.assertIn("FN:Jordan Cloud", put_call.kwargs["content"].decode("utf-8"))

    async def test_icloud_delete_resolves_non_url_remote_id(self):
        client = MagicMock()
        client.delete = AsyncMock(return_value=_mock_http_response(204))
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)

        adapter = ICloudSyncAdapter()
        creds = {
            "apple_id": "alex@example.com",
            "app_password": "fake-app-password",
            "addressbook_url": "https://contacts.icloud.com/123/carddavhome/card",
        }
        link = ProviderLink(
            provider="icloud",
            remote_id="CF3FD8D1-8F67-40B0-B35E-5DFD27D3A633:ABPerson",
        )
        with patch("bridge.sync_engine.httpx.AsyncClient", return_value=client):
            ok = await adapter.delete(creds, link)

        self.assertTrue(ok)
        delete_url = client.delete.call_args_list[-1].args[0]
        self.assertTrue(delete_url.startswith("https://contacts.icloud.com/123/carddavhome/card/"))
        self.assertTrue(delete_url.endswith(".vcf"))

    async def test_icloud_push_skips_on_per_card_403_without_crashing(self):
        client = MagicMock()
        client.put = AsyncMock(return_value=_mock_http_response(403, text="Forbidden"))
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)

        adapter = ICloudSyncAdapter()
        creds = {
            "apple_id": "alex@example.com",
            "app_password": "fake-app-password",
            "addressbook_url": "https://contacts.icloud.com/123/carddavhome/card",
        }
        contact = CanonicalContact(
            first_name="Jordan",
            last_name="Forbidden",
            emails=[EmailEntry(label="Work", email="jordan@example.com")],
        )
        with patch("bridge.sync_engine.httpx.AsyncClient", return_value=client), patch(
            "bridge.sync_engine.log_event"
        ):
            res = await adapter.push(creds, contact, link=None)

        self.assertTrue(res.skipped)
        self.assertEqual(res.skip_reason, "icloud_http_403")

    async def test_icloud_push_404_recreates_at_canonical_uid(self):
        responses = [
            _mock_http_response(404, text="Not Found"),
            _mock_http_response(201, headers={"etag": '"recreated-etag"'}),
        ]
        client = MagicMock()
        client.put = AsyncMock(side_effect=responses)
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)

        adapter = ICloudSyncAdapter()
        creds = {
            "apple_id": "alex@example.com",
            "app_password": "fake-app-password",
            "addressbook_url": "https://contacts.icloud.com/123/carddavhome/card",
        }
        contact = CanonicalContact(
            first_name="Jordan",
            last_name="StaleUrl",
            company="Example\nCorp; LLC",
            notes="Line1\r\nLine2",
            emails=[EmailEntry(label="Work", email="jordan@example.com")],
        )
        stale_link = ProviderLink(
            provider="icloud",
            remote_id="https://contacts.icloud.com/123/carddavhome/card/stale-id.vcf",
            etag='"old-etag"',
        )
        with patch("bridge.sync_engine.httpx.AsyncClient", return_value=client):
            res = await adapter.push(creds, contact, link=stale_link)

        self.assertFalse(res.skipped)
        self.assertEqual(res.etag, '"recreated-etag"')
        self.assertEqual(client.put.await_count, 2)
        recreated_vcard = client.put.call_args_list[1].kwargs["content"].decode("utf-8")
        self.assertIn("ORG:Example Corp\\; LLC", recreated_vcard)
        self.assertIn("NOTE:Line1\\nLine2", recreated_vcard)


class TestCloudPathwaysWithoutMacOS(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        p = patch("bridge.sync_engine.log_event")
        p.start()
        self.addCleanup(p.stop)

    async def test_pausing_cloud_connection_and_sync_directions(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            icloud = _FakeCloudAdapter("icloud")
            google = _FakeCloudAdapter("google")
            m365 = _FakeCloudAdapter("m365")

            # Seed one remote contact on iCloud to test pull
            icloud.remote_records["icloud/remote-1.vcf"] = RemoteContactRecord(
                provider="icloud",
                remote_id="icloud/remote-1.vcf",
                etag='"ic-1"',
                first_name="Remote",
                last_name="ICloud",
                emails=[EmailEntry(label="Work", email="remote.icloud@example.com")],
            )

            local_contact = CanonicalContact(
                first_name="Local",
                last_name="Created",
                emails=[EmailEntry(label="Work", email="local.created@example.com")],
                create_in_providers=["icloud", "google", "m365"],
            )

            dedupe = ContactDeduplicator(
                backup_dir=os.path.join(tmpdir, "backups"),
                ignored_state_path=os.path.join(tmpdir, "ignored.json"),
            )
            engine = HubSyncEngine(
                state_path=os.path.join(tmpdir, "hub_state.json"),
                backup_dir=os.path.join(tmpdir, "backups"),
                deduplicator=dedupe,
                adapters={"icloud": icloud, "google": google, "m365": m365},
                seed_contacts=[local_contact],
            )

            # 1) Active iCloud (two_way), PAUSED Google, push_only M365 (NO macOS)
            engine.accounts = {
                "icloud": AccountConfig(
                    id="icloud",
                    name="iCloud",
                    type="icloud",
                    enabled=True,
                    paused=False,
                    sync_direction="two_way",
                ),
                "google": AccountConfig(
                    id="google",
                    name="Google",
                    type="google",
                    enabled=False,
                    paused=True,
                    sync_direction="two_way",
                ),
                "m365": AccountConfig(
                    id="m365",
                    name="Microsoft 365",
                    type="m365",
                    enabled=True,
                    paused=False,
                    sync_direction="push_only",
                ),
            }
            engine._credentials = {
                "icloud": {"apple_id": "alex@example.com", "app_password": "fake"},
                "google": {"access_token": "fake"},
                "m365": {"access_token": "fake"},
            }

            await engine.sync()
            # iCloud pulled + pushed; M365 pushed both local + newly pulled iCloud contact (0 pulls); paused Google did neither
            self.assertEqual(icloud.pulls, 1)
            self.assertEqual(len(icloud.pushed), 1)
            self.assertEqual(m365.pulls, 0)
            self.assertEqual(len(m365.pushed), 2)
            self.assertEqual(google.pulls, 0)
            self.assertEqual(len(google.pushed), 0)
            self.assertTrue(
                any(c.first_name == "Remote" for c in engine.contacts),
                "Expected remote iCloud contact to be pulled into hub",
            )

            # 2) Unpause Google and verify it syncs; switch iCloud to pull_only and verify no push
            engine.accounts["google"].enabled = True
            engine.accounts["google"].paused = False
            engine.accounts["icloud"].sync_direction = "pull_only"
            icloud.pushed.clear()
            google.pushed.clear()

            # Update local_contact and mark dirty for both icloud and google
            stored_local = next(
                c for c in engine.contacts if str(c.id) == str(local_contact.id)
            )
            stored_local.company = "Updated Cloud Co"
            stored_local.dirty_providers = ["icloud", "google"]

            await engine.sync()
            self.assertEqual(len(icloud.pushed), 0, "pull_only iCloud must not push")
            self.assertEqual(google.pulls, 1)
            self.assertEqual(len(google.pushed), 2, "unpaused Google should catch up both contacts")


class TestFastAPIWithoutMacOS(unittest.TestCase):
    def test_create_update_pause_sync_and_validate_via_api(self):
        with patch("os.makedirs"):
            server_mod = importlib.import_module("bridge.server")
        with tempfile.TemporaryDirectory() as tmpdir:
            icloud = _FakeCloudAdapter("icloud")
            google = _FakeCloudAdapter("google")
            dedupe = ContactDeduplicator(
                backup_dir=os.path.join(tmpdir, "backups"),
                ignored_state_path=os.path.join(tmpdir, "ignored.json"),
            )
            isolated_engine = HubSyncEngine(
                state_path=os.path.join(tmpdir, "hub_state.json"),
                backup_dir=os.path.join(tmpdir, "backups"),
                deduplicator=dedupe,
                adapters={"icloud": icloud, "google": google},
                seed_contacts=[],
            )
            isolated_settings = BackupSettings(
                backup_dir=os.path.join(tmpdir, "backups"),
                auto_backup_before_sync=False,
            )

            with patch.object(server_mod, "sync_engine", isolated_engine), patch.object(
                server_mod, "groups_db", []
            ), patch.object(
                server_mod, "smart_filters_db", []
            ), patch.object(
                server_mod, "_save_credentials_store"
            ), patch.object(
                server_mod, "load_backup_settings", return_value=isolated_settings
            ), patch.object(
                server_mod, "log_event"
            ), patch(
                "bridge.logger.log_event"
            ):
                client = TestClient(server_mod.app)

                # Health check
                health = client.get("/health")
                self.assertEqual(health.status_code, 200)

                # Configure iCloud (active) and Google (paused), no macOS
                r_ic = client.post(
                    "/accounts/icloud",
                    json={
                        "apple_id": "casey@example.com",
                        "app_password": "fake-app-password",
                        "sync_direction": "two_way",
                        "paused": False,
                    },
                )
                self.assertEqual(r_ic.status_code, 200)
                self.assertTrue(r_ic.json()["enabled"])

                r_g = client.post(
                    "/accounts/google",
                    json={"paused": True, "sync_direction": "two_way"},
                )
                self.assertEqual(r_g.status_code, 200)
                self.assertFalse(r_g.json()["enabled"])
                self.assertEqual(r_g.json()["status"], "paused")

                # Create a contact via API
                r_create = client.post(
                    "/contacts",
                    json={
                        "first_name": "Casey",
                        "last_name": "Cloud",
                        "emails": [{"label": "Work", "email": "casey@example.com"}],
                        "phones": [{"label": "Mobile", "number": "+15550100888"}],
                        "create_in_providers": ["icloud", "google"],
                    },
                )
                self.assertEqual(r_create.status_code, 200)
                created = r_create.json()
                cid = created["id"]

                # Update the contact via API
                created["company"] = "Cloud Labs"
                r_update = client.put(f"/contacts/{cid}", json=created)
                self.assertEqual(r_update.status_code, 200)
                self.assertEqual(r_update.json()["company"], "Cloud Labs")

                # Sync via API (should push to iCloud, skip paused Google)
                r_sync = client.post("/sync")
                self.assertEqual(r_sync.status_code, 200)
                self.assertEqual(len(icloud.pushed), 1)
                self.assertEqual(len(google.pushed), 0)

                # Quick read-only endpoint checks
                self.assertEqual(client.get("/contacts").status_code, 200)
                self.assertEqual(client.get("/groups").status_code, 200)
                self.assertEqual(client.get("/smart-filters").status_code, 200)
                self.assertEqual(client.get("/backups").status_code, 200)

                # Delete contact via API
                r_del = client.delete(f"/contacts/{cid}")
                self.assertEqual(r_del.status_code, 200)
                self.assertEqual(len(client.get("/contacts").json()), 0)

    def test_activating_provider_triggers_initial_pull_only_reconcile(self):
        with patch("os.makedirs"):
            server_mod = importlib.import_module("bridge.server")
        with tempfile.TemporaryDirectory() as tmpdir:
            icloud = _FakeCloudAdapter("icloud")
            icloud.remote_records["icloud/remote-99.vcf"] = RemoteContactRecord(
                provider="icloud",
                remote_id="icloud/remote-99.vcf",
                etag='"ic-99"',
                first_name="Pulled",
                last_name="OnActivate",
                emails=[EmailEntry(label="Work", email="pulled.activate@example.com")],
            )
            queued_local = CanonicalContact(
                first_name="Queued",
                last_name="Local",
                emails=[EmailEntry(label="Work", email="queued.local@example.com")],
                create_in_providers=["icloud"],
            )
            dedupe = ContactDeduplicator(
                backup_dir=os.path.join(tmpdir, "backups"),
                ignored_state_path=os.path.join(tmpdir, "ignored.json"),
            )
            isolated_engine = HubSyncEngine(
                state_path=os.path.join(tmpdir, "hub_state.json"),
                backup_dir=os.path.join(tmpdir, "backups"),
                deduplicator=dedupe,
                adapters={"icloud": icloud},
                seed_contacts=[queued_local],
            )
            isolated_settings = BackupSettings(
                backup_dir=os.path.join(tmpdir, "backups"),
                auto_backup_before_sync=False,
            )

            with patch.object(server_mod, "sync_engine", isolated_engine), patch.object(
                server_mod, "groups_db", []
            ), patch.object(
                server_mod, "smart_filters_db", []
            ), patch.object(
                server_mod, "_save_credentials_store"
            ), patch.object(
                server_mod, "load_backup_settings", return_value=isolated_settings
            ), patch.object(
                server_mod, "log_event"
            ), patch(
                "bridge.logger.log_event"
            ):
                client = TestClient(server_mod.app)
                r_ic = client.post(
                    "/accounts/icloud",
                    json={
                        "apple_id": "casey@example.com",
                        "app_password": "fake-app-password",
                        "sync_direction": "two_way",
                        "paused": False,
                    },
                )
                self.assertEqual(r_ic.status_code, 200)

            # Background task ran pull-only reconcile: pulled remote, did NOT push queued_local
            self.assertEqual(icloud.pulls, 1)
            self.assertEqual(len(icloud.pushed), 0)
            self.assertTrue(
                any(c.first_name == "Pulled" for c in isolated_engine.contacts),
                "Expected automatic initial pull to import remote iCloud contact",
            )

    def test_multi_account_creation_and_soft_cap_of_5(self):
        with patch("os.makedirs"):
            server_mod = importlib.import_module("bridge.server")
        with tempfile.TemporaryDirectory() as tmpdir:
            icloud = _FakeCloudAdapter("icloud")
            dedupe = ContactDeduplicator(
                backup_dir=os.path.join(tmpdir, "backups"),
                ignored_state_path=os.path.join(tmpdir, "ignored.json"),
            )
            isolated_engine = HubSyncEngine(
                state_path=os.path.join(tmpdir, "hub_state.json"),
                backup_dir=os.path.join(tmpdir, "backups"),
                deduplicator=dedupe,
                adapters={"icloud": icloud},
                seed_contacts=[],
            )
            isolated_settings = BackupSettings(
                backup_dir=os.path.join(tmpdir, "backups"),
                auto_backup_before_sync=False,
            )

            with patch.object(server_mod, "sync_engine", isolated_engine), patch.object(
                server_mod, "groups_db", []
            ), patch.object(
                server_mod, "smart_filters_db", []
            ), patch.object(
                server_mod, "_save_credentials_store"
            ), patch.object(
                server_mod, "load_backup_settings", return_value=isolated_settings
            ), patch.object(
                server_mod, "log_event"
            ), patch(
                "bridge.logger.log_event"
            ):
                client = TestClient(server_mod.app)
                for i in range(1, 6):
                    resp = client.post(
                        "/accounts/icloud",
                        json={
                            "name": f"Apple iCloud (user{i}@example.com)",
                            "apple_id": f"user{i}@example.com",
                            "app_password": "fake-app-password",
                            "sync_direction": "two_way",
                            "paused": False,
                            "add_new": i > 1,
                        },
                    )
                    self.assertEqual(resp.status_code, 200, resp.text)

                self.assertEqual(len(isolated_engine.accounts), 5)

                # Duplicate same Apple ID with add_new=True is rejected
                dup_resp = client.post(
                    "/accounts/icloud",
                    json={
                        "name": "Apple iCloud (user1@example.com)",
                        "apple_id": "user1@example.com",
                        "app_password": "fake-app-password",
                        "sync_direction": "two_way",
                        "paused": False,
                        "add_new": True,
                    },
                )
                self.assertEqual(dup_resp.status_code, 400)
                self.assertIn("already connected", dup_resp.json()["detail"])

                # 6th account hits soft cap of 5
                over_cap = client.post(
                    "/accounts/icloud",
                    json={
                        "name": "Apple iCloud (user6@example.com)",
                        "apple_id": "user6@example.com",
                        "app_password": "fake-app-password",
                        "sync_direction": "two_way",
                        "paused": False,
                        "add_new": True,
                    },
                )
                self.assertEqual(over_cap.status_code, 400)
                self.assertIn("Soft limit of 5", over_cap.json()["detail"])


if __name__ == "__main__":
    unittest.main()
