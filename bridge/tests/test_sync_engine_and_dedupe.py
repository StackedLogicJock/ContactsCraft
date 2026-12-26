import datetime
import json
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
    ContactGroup,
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

    def test_transitive_clustering_phone_fallback_and_name_tokens(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dedupe = ContactDeduplicator(
                backup_dir=os.path.join(tmpdir, "backups"),
                ignored_state_path=os.path.join(tmpdir, "ignored.json"),
            )
            # Transitive 3-way cluster: A<->B via email, B<->C via local/E.164 phone
            a = CanonicalContact(
                first_name="Jordan",
                last_name="Lee",
                emails=[EmailEntry(label="Work", email="jordan@example.com")],
            )
            b = CanonicalContact(
                first_name="J.",
                last_name="Lee",
                emails=[EmailEntry(label="Work", email="jordan@example.com")],
                phones=[PhoneEntry(label="Mobile", number="(604) 551-1943")],
            )
            c = CanonicalContact(
                first_name="Jordan",
                last_name="L.",
                phones=[PhoneEntry(label="Mobile", number="+16045511943")],
            )
            # Swapped name match ("Taylor, Chris" vs "Chris Taylor")
            s1 = CanonicalContact(first_name="Chris", last_name="Taylor")
            s2 = CanonicalContact(first_name="Taylor,", last_name="Chris")
            # Unknown placeholders should NOT cluster together
            u1 = CanonicalContact(first_name="Unknown", last_name="")
            u2 = CanonicalContact(first_name="Unknown", last_name="")

            clusters = dedupe.find_duplicates([a, b, c, s1, s2, u1, u2])
            cluster_sets = [({str(cid) for cid in cl["contacts"]}, cl["confidence"]) for cl in clusters]

            self.assertIn(({str(a.id), str(b.id), str(c.id)}, 1.0), cluster_sets)
            self.assertTrue(
                any(ids == {str(s1.id), str(s2.id)} and conf >= 0.9 for ids, conf in cluster_sets),
                f"Expected swapped name cluster in {cluster_sets}",
            )
            self.assertFalse(
                any(str(u1.id) in ids or str(u2.id) in ids for ids, _ in cluster_sets),
                "Unknown placeholders should not be clustered",
            )

    def test_hygiene_issue_detection_and_fixes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dedupe = ContactDeduplicator(
                backup_dir=os.path.join(tmpdir, "backups"),
                ignored_state_path=os.path.join(tmpdir, "ignored.json"),
            )
            dup_and_unformatted = CanonicalContact(
                first_name="Sam",
                last_name="Rivera",
                emails=[
                    EmailEntry(label="Work", email="sam@example.com"),
                    EmailEntry(label="Other", email="SAM@example.com"),
                ],
                phones=[
                    PhoneEntry(label="Mobile", number="(604) 551-1943"),
                    PhoneEntry(label="Home", number="+16045511943"),
                ],
            )
            stub = CanonicalContact(first_name="Unknown", last_name="")

            issues = dedupe.find_hygiene_issues([dup_and_unformatted, stub])
            issue_types = {(i["contact_id"], i["issue_type"]) for i in issues}
            self.assertIn((str(dup_and_unformatted.id), "duplicate_fields"), issue_types)
            self.assertIn((str(dup_and_unformatted.id), "unformatted_phones"), issue_types)
            self.assertIn((str(stub.id), "empty_stub"), issue_types)

            cleaned, changed = dedupe.apply_hygiene_fix(dup_and_unformatted, "duplicate_fields")
            self.assertTrue(changed)
            self.assertEqual(len(cleaned.emails), 1)
            self.assertEqual(len(cleaned.phones), 1)

            formatted, changed_fmt = dedupe.apply_hygiene_fix(cleaned, "unformatted_phones")
            self.assertTrue(changed_fmt)
            self.assertEqual(formatted.phones[0].number, "+16045511943")

    def test_merge_queues_tombstone_for_dropped_duplicate_remote_id(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = os.path.join(tmpdir, "hub_state.json")
            backup_dir = os.path.join(tmpdir, "backups")
            ignored_path = os.path.join(tmpdir, "ignored.json")
            dedupe = ContactDeduplicator(
                backup_dir=backup_dir, ignored_state_path=ignored_path
            )
            c1 = CanonicalContact(
                first_name="Jordan",
                last_name="Lee",
                emails=[EmailEntry(label="Work", email="jordan@example.com")],
                source_accounts={"google": "people/g-keep"},
                links={"google": ProviderLink(provider="google", remote_id="people/g-keep")},
            )
            c2 = CanonicalContact(
                first_name="Jordan",
                last_name="Lee",
                emails=[EmailEntry(label="Work", email="jordan@example.com")],
                source_accounts={"google": "people/g-drop", "icloud": "ic-keep"},
                links={
                    "google": ProviderLink(provider="google", remote_id="people/g-drop"),
                    "icloud": ProviderLink(provider="icloud", remote_id="ic-keep"),
                },
            )
            engine = HubSyncEngine(
                state_path=state_path,
                backup_dir=backup_dir,
                deduplicator=dedupe,
                adapters={},
                seed_contacts=[c1, c2],
            )
            merged = dedupe.merge_contacts([c1, c2], primary_id=c1.id)
            queued = engine.queue_duplicate_remote_deletions(merged, [c2])

            self.assertEqual(queued, 1)
            self.assertTrue(engine.is_remote_id_tombstoned("google", "people/g-drop"))
            self.assertFalse(engine.is_remote_id_tombstoned("google", "people/g-keep"))
            self.assertFalse(engine.is_remote_id_tombstoned("icloud", "ic-keep"))

    async def test_selective_sync_account_scoping(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = os.path.join(tmpdir, "hub_state.json")
            backup_dir = os.path.join(tmpdir, "backups")
            ignored_path = os.path.join(tmpdir, "ignored.json")
            adapter = _FakeSyncAdapter()
            dedupe = ContactDeduplicator(
                backup_dir=backup_dir, ignored_state_path=ignored_path
            )
            work_group = ContactGroup(name="Work")
            family_group = ContactGroup(name="Family")
            work_contact = CanonicalContact(
                first_name="Alex",
                last_name="Work",
                emails=[EmailEntry(label="Work", email="alex.work@example.com")],
                groups=[work_group.id],
                dirty_providers=["google"],
                create_in_providers=["google"],
            )
            family_contact = CanonicalContact(
                first_name="Sam",
                last_name="Family",
                emails=[EmailEntry(label="Home", email="sam.family@example.com")],
                groups=[family_group.id],
                dirty_providers=["google"],
                create_in_providers=["google"],
            )
            engine = HubSyncEngine(
                state_path=state_path,
                backup_dir=backup_dir,
                deduplicator=dedupe,
                adapters={"google": adapter},
                seed_contacts=[work_contact, family_contact],
            )
            engine.groups = [work_group, family_group]
            engine.accounts = {
                "google": AccountConfig(
                    id="google",
                    name="Google Work",
                    type="google",
                    enabled=True,
                    sync_direction="two_way",
                    scoped_groups=["Work"],
                    credentials={"access_token": "fake"},
                )
            }
            engine._credentials["google"] = {"access_token": "fake"}

            self.assertTrue(engine.is_contact_unsynced(work_contact))
            self.assertFalse(engine.is_contact_unsynced(family_contact))

            await engine.sync()
            self.assertEqual(adapter.pushed, [str(work_contact.id)])

    async def test_work_and_personal_account_isolation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = os.path.join(tmpdir, "hub_state.json")
            backup_dir = os.path.join(tmpdir, "backups")
            ignored_path = os.path.join(tmpdir, "ignored.json")

            google_work = _FakeSyncAdapter()
            google_work.remote_records["people/gw-1"] = RemoteContactRecord(
                provider="google",
                remote_id="people/gw-1",
                etag="%gw-1",
                first_name="Maya",
                last_name="WorkColleague",
                emails=[EmailEntry(label="Work", email="maya@company.com")],
            )
            m365_work = _FakeSyncAdapter()
            m365_work.provider = "m365"
            icloud_personal = _FakeSyncAdapter()
            icloud_personal.provider = "icloud"
            icloud_personal.remote_records["ic-p-1"] = RemoteContactRecord(
                provider="icloud",
                remote_id="ic-p-1",
                etag='"ic-p-1"',
                first_name="Liam",
                last_name="FamilyFriend",
                emails=[EmailEntry(label="Home", email="liam@home.org")],
            )

            dedupe = ContactDeduplicator(
                backup_dir=backup_dir, ignored_state_path=ignored_path
            )
            engine = HubSyncEngine(
                state_path=state_path,
                backup_dir=backup_dir,
                deduplicator=dedupe,
                adapters={
                    "google": google_work,
                    "m365": m365_work,
                    "icloud": icloud_personal,
                },
                seed_contacts=[],
            )
            engine.accounts = {
                "google": AccountConfig(
                    id="google",
                    name="Google (Work)",
                    type="google",
                    enabled=True,
                    sync_direction="two_way",
                    account_profile="work",
                ),
                "m365": AccountConfig(
                    id="m365",
                    name="Microsoft 365 (Work)",
                    type="m365",
                    enabled=True,
                    sync_direction="two_way",
                    account_profile="work",
                ),
                "icloud": AccountConfig(
                    id="icloud",
                    name="Apple iCloud (Personal)",
                    type="icloud",
                    enabled=True,
                    sync_direction="two_way",
                    account_profile="personal",
                ),
            }
            for k in engine.accounts:
                engine._credentials[k] = {"access_token": "fake"}

            # First sync pulls Maya (Work) from Google and Liam (Personal) from iCloud.
            await engine.sync()
            by_first = {c.first_name: c for c in engine.contacts}
            self.assertEqual(by_first["Maya"].profile, "work")
            self.assertEqual(by_first["Liam"].profile, "personal")

            # Maya (Work) is pushed ONLY to m365 (Work), NEVER to icloud (Personal).
            self.assertEqual(m365_work.pushed, [str(by_first["Maya"].id)])
            self.assertEqual(icloud_personal.pushed, [])
            # Liam (Personal) is NEVER pushed to google (Work) or m365 (Work).
            self.assertEqual(google_work.pushed, [])

    async def test_provider_filter_preserves_star_dirty_and_90_day_tombstones(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = os.path.join(tmpdir, "hub_state.json")
            backup_dir = os.path.join(tmpdir, "backups")
            ignored_path = os.path.join(tmpdir, "ignored.json")

            g_adapter = _FakeSyncAdapter()
            m_adapter = _FakeSyncAdapter()
            m_adapter.provider = "m365"
            c1 = CanonicalContact(
                first_name="Nora",
                last_name="Star",
                emails=[EmailEntry(label="Work", email="nora@example.com")],
                dirty_providers=["*"],
                create_in_providers=["*"],
            )
            engine = HubSyncEngine(
                state_path=state_path,
                backup_dir=backup_dir,
                deduplicator=ContactDeduplicator(backup_dir=backup_dir, ignored_state_path=ignored_path),
                adapters={"google": g_adapter, "m365": m_adapter},
                seed_contacts=[c1],
            )
            engine.accounts = {
                "google": AccountConfig(id="google", name="Google", type="google", enabled=True, sync_direction="two_way"),
                "m365": AccountConfig(id="m365", name="M365", type="m365", enabled=True, sync_direction="two_way"),
            }
            for k in engine.accounts:
                engine._credentials[k] = {"access_token": "fake"}

            # Single-provider sync must push to google WITHOUT wiping m365 from '*' queue.
            await engine.sync(provider_filter="google")
            self.assertEqual(g_adapter.pushed, [str(c1.id)])
            self.assertIn("m365", c1.create_in_providers)

            # Completed tombstone aged 45 days must remain in 90-day Trash across sync().
            removed = CanonicalContact(first_name="Old", last_name="Trash")
            tomb = engine.queue_contact_deletion(removed)
            assert tomb is not None
            tomb.provider_ids = {}
            tomb.deleted_at = (
                datetime.datetime.now(tz=datetime.timezone.utc) - datetime.timedelta(days=45)
            ).isoformat()
            await engine.sync(provider_filter="google")
            self.assertEqual(len(engine.deleted_contacts), 1)
            self.assertEqual(engine.deleted_contacts[0].contact_id, str(removed.id))

    async def test_multi_account_link_key_delete_and_scope_update_block(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = os.path.join(tmpdir, "hub_state.json")
            backup_dir = os.path.join(tmpdir, "backups")
            ignored_path = os.path.join(tmpdir, "ignored.json")

            g_adapter = _FakeSyncAdapter()
            linked_c = CanonicalContact(
                first_name="Linked",
                last_name="WorkUser",
                profile="work",
                links={
                    "google_work": ProviderLink(
                        provider="google",
                        remote_id="people/work-1",
                        etag="e1",
                        last_synced_hash="stale-hash",
                    )
                },
            )
            del_c = CanonicalContact(
                first_name="Drop",
                last_name="WorkUser",
                links={
                    "google_work": ProviderLink(
                        provider="google",
                        remote_id="people/work-del-1",
                    )
                },
            )
            engine = HubSyncEngine(
                state_path=state_path,
                backup_dir=backup_dir,
                deduplicator=ContactDeduplicator(backup_dir=backup_dir, ignored_state_path=ignored_path),
                adapters={"google": g_adapter},
                seed_contacts=[linked_c, del_c],
            )
            engine.accounts = {
                "google_work": AccountConfig(
                    id="google_work",
                    name="Google Work",
                    type="google",
                    enabled=True,
                    sync_direction="push_only",
                    account_profile="work",
                ),
            }
            engine._credentials["google_work"] = {"access_token": "fake"}

            # Move already-linked contact to personal -> push to google_work must be skipped.
            linked_c.profile = "personal"
            linked_c.first_name = "UpdatedName"
            engine.delete_contacts([del_c.id])
            await engine.sync()
            self.assertEqual(g_adapter.pushed, [])
            self.assertEqual(g_adapter.deleted, ["people/work-del-1"])
            self.assertEqual(engine.deleted_contacts[0].provider_ids, {})

            # Extra state provider writes once with extra fields.
            engine.set_extra_state_provider(lambda: {"smart_filters": [{"id": "sf1", "name": "VIP", "rules": []}]})
            engine.save_state()
            with open(state_path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(len(saved["smart_filters"]), 1)
            self.assertEqual(saved["smart_filters"][0]["id"], "sf1")


if __name__ == "__main__":
    unittest.main()
