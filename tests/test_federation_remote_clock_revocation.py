"""Discard stale in-flight remote clock results after local authorization changes."""
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from app import federation_remote_clock_client as client


class PeerClockRevocationTests(unittest.TestCase):
    peer_id = "clock-fixture"
    origin = "https://clock.example.test"
    reply = b'{"version":1,"kind":"clock","time":"2026-12-13T04:30:01+05:30","timezone":"IST"}'

    @contextmanager
    def transport(self, *, changed_peer=None, changed_token=None, revoked=False):
        first = {"peer_id": self.peer_id, "base_url": self.origin}
        second = PermissionError("clock peer not permitted") if revoked else (changed_peer or first)
        with patch.object(client, "authorized_clock_peer", side_effect=[first, second]) as authorize, patch.object(
            client, "FederationStore"
        ) as store, patch.object(client, "normalize_endpoint", side_effect=lambda url: url), patch.object(
            client, "local_peer_id", return_value="local-fixture"
        ), patch.object(client, "headers", return_value={"fixture": "signed"}), patch.object(
            client, "_read_clock", return_value=self.reply
        ) as read:
            store.return_value.peer_token.side_effect = ["fixture-token", "fixture-token" if changed_token is None else changed_token]
            yield authorize, read
            read.assert_called_once_with(self.origin, {"fixture": "signed"})

    def test_revoked_permission_discards_successful_reply(self):
        with self.transport(revoked=True) as (authorize, _read):
            with self.assertRaises(PermissionError):
                client.fetch_peer_clock("fixture-root", self.peer_id)
            self.assertEqual(authorize.call_count, 2)

    def test_changed_endpoint_or_credential_discards_reply(self):
        for change in ({"changed_peer": {"peer_id": self.peer_id, "base_url": "https://other.example.test"}},
                       {"changed_token": "replacement-fixture-token"}, {"changed_token": ""}):
            with self.subTest(change=change), self.transport(**change):
                with self.assertRaises(PermissionError) as raised:
                    client.fetch_peer_clock("fixture-root", self.peer_id)
                self.assertNotIn("fixture-token", str(raised.exception))

    def test_unchanged_target_returns_validated_value_without_repeat_request(self):
        with self.transport() as (authorize, _read):
            result = client.fetch_peer_clock("fixture-root", self.peer_id)
            self.assertEqual(result["time"], "2026-12-13T04:30:01+05:30")
            self.assertEqual(authorize.call_count, 2)

    def test_invalid_new_endpoint_is_a_denied_result(self):
        with self.transport(changed_peer={"peer_id": self.peer_id, "base_url": "http://other.example.test"}):
            with self.assertRaises(PermissionError):
                client.fetch_peer_clock("fixture-root", self.peer_id)
