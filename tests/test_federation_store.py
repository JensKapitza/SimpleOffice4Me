import tempfile
import unittest
from pathlib import Path

from flask import Flask

from app.federation_store import FederationStore, PeerTokenUnavailable


class FederationStoreTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, SECRET_KEY="test-secret")
        self.context = self.app.app_context()
        self.context.push()
        self.store = FederationStore(self.root)

    def tearDown(self):
        self.context.pop()
        self.temp.cleanup()

    def test_peer_token_is_encrypted_at_rest(self):
        peer = self.store.save_peer(
            "backup-01", "Backup", "http://127.0.0.1:8081", "super-secret",
            {"documents": {"receive": True}}, True,
        )
        self.assertTrue(peer["has_token"])
        self.assertTrue(peer["token_enc"].startswith("enc:v1:"))
        self.assertNotIn("super-secret", peer["token_enc"])
        self.assertEqual(self.store.peer_token("backup-01"), "super-secret")

    def test_peer_token_with_changed_secret_key_fails_as_controlled_value_error(self):
        self.store.save_peer(
            "backup-01", "Backup", "http://127.0.0.1:8081", "super-secret",
            {"documents": {"receive": True}}, True,
        )
        with self.app.app_context():
            self.app.config["SECRET_KEY"] = "rotated-test-secret"
            with self.assertRaises(PeerTokenUnavailable):
                self.store.peer_token("backup-01")

    def test_peer_credential_recovery_preserves_peer_policy_and_transfer_progress(self):
        peer_id = "backup-01"
        policy = {"documents": {"receive": True}}
        url = "https://backup.example"
        original_token = "test-original-peer-token"
        replacement_token = "test-replacement-peer-token"
        first = self.store.save_peer(peer_id, "Backup", url, original_token, policy)
        self.store.create_transfer(
            "job-recovery", direction="incoming", operation="COPY",
            blob_hash="a" * 64, source_peer=peer_id, total_bytes=100, total_chunks=4,
        )
        self.store.set_have("job-recovery", {0, 2}, 4)
        original_transfer = self.store.get_transfer("job-recovery")

        restarted = Flask("restarted-federation-fixture")
        restarted.config.update(TESTING=True, SECRET_KEY="new-fixture-app-key")
        with restarted.app_context():
            store = FederationStore(self.root)
            with self.assertRaises(PeerTokenUnavailable):
                store.peer_token(peer_id)
            self.assertEqual(first["token_enc"], store.get_peer(peer_id)["token_enc"])
            self.assertEqual(original_transfer, store.get_transfer("job-recovery"))
            restarted.config["SECRET_KEY"] = self.app.config["SECRET_KEY"]
            self.assertEqual(original_token, store.peer_token(peer_id))

            restarted.config["SECRET_KEY"] = "new-fixture-app-key"
            store.save_peer(peer_id, "Backup", url, replacement_token, policy)

        final = Flask("reopened-federation-fixture")
        final.config.update(TESTING=True, SECRET_KEY="new-fixture-app-key")
        with final.app_context():
            store = FederationStore(self.root)
            self.assertEqual(replacement_token, store.peer_token(peer_id))
            peer = store.get_peer(peer_id)
            self.assertEqual(first["created_at"], peer["created_at"])
            self.assertEqual(policy, peer["policy"])
            self.assertEqual(url, peer["base_url"])
            self.assertEqual(original_transfer, store.get_transfer("job-recovery"))
            self.assertEqual({0, 2}, store.have("job-recovery"))

    def test_transfer_state_survives_store_reopen(self):
        self.store.create_transfer(
            "job-1", direction="incoming", operation="COPY",
            blob_hash="a" * 64, total_bytes=100, total_chunks=4,
        )
        self.store.set_have("job-1", {0, 2}, 4)
        reopened = FederationStore(self.root)
        transfer = reopened.get_transfer("job-1")
        self.assertEqual(transfer["blob_hash"], "a" * 64)
        self.assertEqual(reopened.have("job-1"), {0, 2})

    def test_nonce_can_only_be_claimed_once(self):
        self.assertTrue(self.store.claim_nonce("nonce-1", 4_000_000_000))
        self.assertFalse(self.store.claim_nonce("nonce-1", 4_000_000_000))


if __name__ == "__main__":
    unittest.main()
