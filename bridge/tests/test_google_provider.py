import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from bridge.providers.google import (
    consolidate_google_duplicate_connections,
    extract_google_person_etag,
)


def _make_response(status_code: int, json_body=None, text: str = ""):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_body if json_body is not None else {}
    resp.text = text
    return resp


class TestGoogleProvider(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        p = patch("bridge.providers.google.log_event")
        p.start()
        self.addCleanup(p.stop)

    def test_extract_google_person_etag_prefers_contact_source(self):
        person = {
            "resourceName": "people/c100",
            "metadata": {
                "sources": [
                    {"type": "PROFILE", "id": "p1", "etag": "%profile-etag"},
                    {"type": "CONTACT", "id": "c100", "etag": "%contact-etag"},
                ]
            },
        }
        self.assertEqual(extract_google_person_etag(person), "%contact-etag")

    def test_extract_google_person_etag_ignores_profile_only(self):
        person = {
            "resourceName": "people/c101",
            "metadata": {
                "sources": [
                    {"type": "PROFILE", "id": "p2", "etag": "%profile-only-etag"},
                ]
            },
        }
        self.assertEqual(extract_google_person_etag(person), "")

    async def test_consolidate_google_duplicate_connections_merges_and_deletes(self):
        dup_a = {
            "resourceName": "people/c1",
            "etag": "%etag1",
            "metadata": {"sources": [{"type": "CONTACT", "id": "c1", "etag": "%etag1"}]},
            "names": [{"givenName": "Alex", "familyName": "Example", "displayName": "Alex Example"}],
            "emailAddresses": [{"value": "alex@example.com", "type": "work"}],
            "phoneNumbers": [{"value": "+15550100200", "type": "mobile"}],
        }
        dup_b = {
            "resourceName": "people/c2",
            "etag": "%etag2",
            "metadata": {"sources": [{"type": "CONTACT", "id": "c2", "etag": "%etag2"}]},
            "names": [{"givenName": "Alex", "familyName": "Example", "displayName": "Alex Example"}],
            "emailAddresses": [{"value": "alex@example.com", "type": "work"}],
            "organizations": [{"name": "Example Corp", "title": "Engineer"}],
            "biographies": [{"value": "Synthetic test note"}],
        }

        client = MagicMock()
        client.request = AsyncMock(return_value=_make_response(200, {}))

        survivors, deleted = await consolidate_google_duplicate_connections(
            client=client,
            headers={"Authorization": "Bearer fake-token"},
            connections=[dup_a, dup_b],
        )

        self.assertEqual(len(survivors), 1)
        self.assertEqual(len(deleted), 1)
        self.assertEqual(survivors[0]["organizations"][0]["name"], "Example Corp")
        self.assertEqual(survivors[0]["biographies"][0]["value"], "Synthetic test note")

        req_urls = [call.args[1] for call in client.request.call_args_list]
        self.assertTrue(
            any("people:batchUpdateContacts" in u for u in req_urls),
            f"Expected batchUpdateContacts call, got {req_urls}",
        )
        self.assertTrue(
            any("people:batchDeleteContacts" in u for u in req_urls),
            f"Expected batchDeleteContacts call, got {req_urls}",
        )

    async def test_consolidate_batch_delete_failure_falls_back_to_single_delete(self):
        dup_a = {
            "resourceName": "people/c10",
            "etag": "%etag10",
            "metadata": {"sources": [{"type": "CONTACT", "id": "c10", "etag": "%etag10"}]},
            "names": [{"givenName": "Sam", "familyName": "Sample", "displayName": "Sam Sample"}],
            "emailAddresses": [{"value": "sam@example.com"}],
        }
        dup_b = {
            "resourceName": "people/c11",
            "etag": "%etag11",
            "metadata": {"sources": [{"type": "CONTACT", "id": "c11", "etag": "%etag11"}]},
            "names": [{"givenName": "Sam", "familyName": "Sample", "displayName": "Sam Sample"}],
            "emailAddresses": [{"value": "sam@example.com"}],
            "phoneNumbers": [{"value": "+15550100999"}],
        }

        async def fake_request(method, url, **kwargs):
            if "batchDeleteContacts" in url:
                return _make_response(500, text="Internal Server Error")
            return _make_response(200, {})

        client = MagicMock()
        client.request = AsyncMock(side_effect=fake_request)

        survivors, deleted = await consolidate_google_duplicate_connections(
            client=client,
            headers={"Authorization": "Bearer fake-token"},
            connections=[dup_a, dup_b],
        )

        self.assertEqual(len(survivors), 1)
        self.assertEqual(len(deleted), 1)
        delete_calls = [
            call for call in client.request.call_args_list if call.args[0] == "DELETE"
        ]
        self.assertGreaterEqual(len(delete_calls), 1)


if __name__ == "__main__":
    unittest.main()
