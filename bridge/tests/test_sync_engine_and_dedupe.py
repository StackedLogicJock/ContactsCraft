import os
import tempfile
import unittest
from unittest.mock import patch

from bridge.backups import (
    create_provider_snapshot,
    list_provider_backups,
    parse_vcf_content,
)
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
    MASS_DELETE_THRESHOLD,
    BaseSyncAdapter,
    HubSyncEngine,
    MassDeletionBlockedError,
    PullResult,
    PushResult,
    RemoteContactRecord,
    compute_contact_hash,
)


class _FakeSyncAdapter(BaseSyncAdapter):
    provider = "google"

    def __init__(self):
        self.remote_records = {}
        self.pushed = []
        self.deleted = []

    async def pull(self, credentials, sync_token=None):
        return PullResult(
            records=list(self.remote_records.values()),
            deleted_remote_ids=[],
            next_sync_token="tok-1",
        )

    async def push(self, credentials, contact, link=None):
        self.pushed.append(str(contact.id))
        remote_id = link.remote_id if link else f"people/fake-{contact.id}"
        etag = f"%etag-{len(self.pushed)}"
        self.remote_records[remote_id] = RemoteContactRecord(
            provider="google",
            remote_id=remote_id,
            etag=etag,
            first_name=contact.first_name,
            last_name=contact.last_name,
            emails=list(contact.emails),
            phones=list(contact.phones),
        )
        return PushResult(
            remote_id=remote_id,
            etag=etag,
        )

    async def delete(self, credentials, link):
        self.deleted.append(link.remote_id)
        self.remote_records.pop(link.remote_id, None)
        return True


class TestSyncEngineAndDedupe(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for target in ("bridge.sync_engine.log_event", "bridge.backups.log_event"):
            p = patch(target)
            p.start()
            self.addCleanup(p.stop)

    async def test_three_way_baseline_suppresses_echo_loops(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = os.path.join(tmpdir, "hub_state.json")
            backup_dir = os.path.join(tmpdir, "backups")
            ignored_path = os.path.join(tmpdir, "ignored.json")

            adapter = _FakeSyncAdapter()
            dedupe = ContactDeduplicator(
                backup_dir=backup_dir, ignored_state_path=ignored_path
            )
            seed = [
                CanonicalContact(
                    first_name="Alex",
                    last_name="Example",
                    emails=[EmailEntry(label="Work", email="alex@example.com")],
                    phones=[PhoneEntry(label="Mobile", number="+15550100123")],
                    create_in_providers=["google"],
                )
            ]
            seed_id = str(seed[0].id)
            engine = HubSyncEngine(
                state_path=state_path,
                backup_dir=backup_dir,
                deduplicator=dedupe,
                adapters={"google": adapter},
                seed_contacts=seed,
            )
            engine.accounts = {
                "google": AccountConfig(
                    id="google",
                    name="Google Test",
                    type="google",
                    enabled=True,
                    sync_direction="two_way",
                    credentials={"access_token": "fake"},
                )
            }
            engine._credentials["google"] = {"access_token": "fake"}

            first = await engine.sync()
            self.assertEqual(len(adapter.pushed), 1, f"Sync result: {first}")
            self.assertIn("accounts", first)

            stored = next(c for c in engine.contacts if str(c.id) == seed_id)
            g_link = stored.links["google"]
            self.assertEqual(g_link.last_synced_hash, compute_contact_hash(stored))

            # Second back-to-back sync should produce zero redundant pushes
            adapter.pushed.clear()
            await engine.sync()
            self.assertEqual(len(adapter.pushed), 0)

    async def test_mass_deletion_threshold_guard(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = os.path.join(tmpdir, "hub_state.json")
            backup_dir = os.path.join(tmpdir, "backups")
            ignored_path = os.path.join(tmpdir, "ignored.json")

            adapter = _FakeSyncAdapter()
            dedupe = ContactDeduplicator(
                backup_dir=backup_dir, ignored_state_path=ignored_path
            )
            engine = HubSyncEngine(
                state_path=state_path,
                backup_dir=backup_dir,
                deduplicator=dedupe,
                adapters={"google": adapter},
                seed_contacts=[],
            )
            engine.accounts = {
                "google": AccountConfig(
                    id="google",
                    name="Google Test",
                    type="google",
                    enabled=True,
                    sync_direction="two_way",
                    credentials={"access_token": "fake"},
                )
            }
            engine._credentials["google"] = {"access_token": "fake"}

            with self.assertRaises(MassDeletionBlockedError):
                await engine.sync(
                    force=False, planned_deletions=MASS_DELETE_THRESHOLD + 1
                )

    def test_connecting_new_provider_does_not_inflate_pending_changes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = os.path.join(tmpdir, "hub_state.json")
            backup_dir = os.path.join(tmpdir, "backups")
            ignored_path = os.path.join(tmpdir, "ignored.json")

            existing_synced = CanonicalContact(
                first_name="Alex",
                last_name="Synced",
                emails=[EmailEntry(label="Work", email="alex.synced@example.com")],
            )
            c_hash = compute_contact_hash(existing_synced)
            existing_synced.links["google"] = ProviderLink(
                provider="google",
                remote_id="people/synced-1",
                last_synced_hash=c_hash,
            )

            brand_new_local = CanonicalContact(
                first_name="Brand",
                last_name="New",
                emails=[EmailEntry(label="Work", email="brand.new@example.com")],
            )

            dedupe = ContactDeduplicator(
                backup_dir=backup_dir, ignored_state_path=ignored_path
            )
            engine = HubSyncEngine(
                state_path=state_path,
                backup_dir=backup_dir,
                deduplicator=dedupe,
                adapters={},
                seed_contacts=[existing_synced, brand_new_local],
            )
            engine.accounts = {
                "google": AccountConfig(
                    id="google",
                    name="Google",
                    type="google",
                    enabled=True,
                    sync_direction="two_way",
                ),
                "icloud": AccountConfig(
                    id="icloud",
                    name="iCloud",
                    type="icloud",
                    enabled=True,
                    sync_direction="two_way",
                ),
            }

            summary = engine.compute_pending_changes()
            self.assertEqual(summary["unsynced_contacts"], 1)
            self.assertEqual(summary["pending_changes"], 1)
            details = engine.compute_pending_details()
            flagged_ids = {item["contact_id"] for item in details["items"]}
            self.assertIn(str(brand_new_local.id), flagged_ids)
            self.assertNotIn(str(existing_synced.id), flagged_ids)

    async def test_pulled_contact_queues_for_other_active_push_accounts(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = os.path.join(tmpdir, "hub_state.json")
            backup_dir = os.path.join(tmpdir, "backups")
            ignored_path = os.path.join(tmpdir, "ignored.json")

            google = _FakeSyncAdapter()
            google.remote_records["people/remote-new"] = RemoteContactRecord(
                provider="google",
                remote_id="people/remote-new",
                etag="%etag-new",
                first_name="Pulled",
                last_name="FromGoogle",
                emails=[EmailEntry(label="Work", email="pulled.google@example.com")],
            )
            icloud = _FakeSyncAdapter()
            icloud.provider = "icloud"

            dedupe = ContactDeduplicator(
                backup_dir=backup_dir, ignored_state_path=ignored_path
            )
            engine = HubSyncEngine(
                state_path=state_path,
                backup_dir=backup_dir,
                deduplicator=dedupe,
                adapters={"google": google, "icloud": icloud},
                seed_contacts=[],
            )
            engine.accounts = {
                "google": AccountConfig(
                    id="google",
                    name="Google",
                    type="google",
                    enabled=True,
                    sync_direction="two_way",
                ),
                "icloud": AccountConfig(
                    id="icloud",
                    name="iCloud",
                    type="icloud",
                    enabled=True,
                    sync_direction="two_way",
                ),
            }
            engine._credentials = {
                "google": {"access_token": "fake"},
                "icloud": {"apple_id": "alex@example.com", "app_password": "fake"},
            }

            # Pull-only reconcile pulls from Google and queues for iCloud without pushing yet
            await engine.sync(provider_filter="google", pull_only_reconcile=True)
            self.assertEqual(len(engine.contacts), 1)
            self.assertIn("icloud", engine.contacts[0].create_in_providers)
            self.assertEqual(len(icloud.pushed), 0)
            self.assertEqual(engine.compute_pending_changes()["pending_changes"], 1)

            # Full sync propagates the queued contact out to iCloud
            await engine.sync()
            self.assertEqual(len(icloud.pushed), 1)
            self.assertEqual(engine.compute_pending_changes()["pending_changes"], 0)

    def test_deduplicator_finds_synthetic_duplicate_cluster(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dedupe = ContactDeduplicator(
                backup_dir=os.path.join(tmpdir, "backups"),
                ignored_state_path=os.path.join(tmpdir, "ignored.json"),
            )
            self.assertEqual(dedupe._normalize_phone("(415) 555-0100", "US"), "+14155550100")

            c1 = CanonicalContact(
                first_name="Alex",
                last_name="Example",
                emails=[EmailEntry(label="Work", email="alex@example.com")],
                phones=[PhoneEntry(label="Mobile", number="+14155550100")],
            )
            c2 = CanonicalContact(
                first_name="Alex",
                last_name="Example",
                emails=[EmailEntry(label="Work", email="ALEX@example.com")],
                company="Example Labs",
            )
            clusters = dedupe.find_duplicates([c1, c2])
            self.assertEqual(len(clusters), 1)
            cluster_ids = {str(cid) for cid in clusters[0]["contacts"]}
            self.assertEqual(cluster_ids, {str(c1.id), str(c2.id)})

    def test_vcf_backup_snapshot_round_trip_isolated(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = BackupSettings(backup_dir=tmpdir, retention_count=5)
            c1 = CanonicalContact(
                first_name="Morgan",
                last_name="Tester",
                company="Synthetic Inc",
                emails=[EmailEntry(label="Work", email="morgan@example.com")],
                phones=[PhoneEntry(label="Mobile", number="+15550100777")],
                links={"local": ProviderLink(provider="local", remote_id="snap-1")},
            )

            entry = create_provider_snapshot(
                provider="unified",
                contacts=[c1],
                reason="manual",
                settings=settings,
            )
            self.assertEqual(entry.contact_count, 1)
            entries = list_provider_backups(provider="unified", settings=settings)
            self.assertEqual(len(entries), 1)

            with open(entry.path, "r", encoding="utf-8") as f:
                parsed = parse_vcf_content(f.read(), cache_avatars=False)
            self.assertEqual(len(parsed), 1)
            self.assertEqual(parsed[0].first_name, "Morgan")
            self.assertEqual(parsed[0].last_name, "Tester")
            self.assertEqual(parsed[0].emails[0].email, "morgan@example.com")


if __name__ == "__main__":
    unittest.main()
