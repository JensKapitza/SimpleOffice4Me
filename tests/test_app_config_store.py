"""Central user-home app config store (no environment)."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app
from app import app_config_store as store


class AppConfigStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        patcher = patch.object(
            store, "settings_path",
            return_value=Path(self.temp.name) / "app-config.json",
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_missing_file_reads_defaults(self):
        self.assertEqual("dflt", store.get("section", "key", "dflt"))
        self.assertEqual({}, store.section("section"))
        self.assertEqual("", store.secret("section", "key"))
        self.assertFalse(store.secret_configured("section", "key"))

    def test_put_and_get_roundtrip(self):
        store.put("vision", {"provider": "meta", "timeout": 60})
        self.assertEqual("meta", store.get("vision", "provider"))
        self.assertEqual({"provider": "meta", "timeout": 60}, store.section("vision"))
        store.put("vision", {"timeout": 30})
        self.assertEqual("meta", store.get("vision", "provider"))
        self.assertEqual(30, store.get("vision", "timeout"))

    def test_put_does_not_overwrite_corrupt_file(self):
        path = store.settings_path()
        path.write_text('{"vision":', encoding="utf-8")
        original = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "beschädigt"):
            store.put("vision", {"provider": "meta"})
        self.assertEqual(original, path.read_bytes())

    def test_put_fails_closed_without_overwriting_corrupt_file(self):
        path = store.settings_path()
        path.write_text('{"vision":', encoding="utf-8")
        original = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "beschädigt"):
            store.put("vision", {"provider": "meta"})
        self.assertEqual(original, path.read_bytes())

    def test_invalid_sections_preserved(self):
        path = store.settings_path()
        for invalid in (None, [], False, 0, "", [1], True, 1, "bad"):
            with self.subTest(invalid=invalid):
                original = json.dumps({"federation": invalid, "other": {"keep": 1}}).encode()
                path.write_bytes(original)
                with self.assertRaises(ValueError):
                    store.put("federation", {"token_enc": ""})
                self.assertEqual(original, path.read_bytes())

    def test_oversized_write_preserves_readable_configuration(self):
        store.put("other", {"keep": 1})
        path = store.settings_path()
        before = path.read_bytes()
        with self.assertRaises(ValueError):
            store.put("federation", {"label": "x" * store.MAX_CONFIG_BYTES})
        self.assertEqual(before, path.read_bytes())
        self.assertEqual(1, store.get("other", "keep"))

    def test_exact_limit_accepted_and_one_byte_over_rejected(self):
        empty_size = len((json.dumps({"federation": {"label": ""}}, indent=1) + "\n").encode())
        payload = "x" * (store.MAX_CONFIG_BYTES - empty_size)
        store.put("federation", {"label": payload})
        path = store.settings_path()
        self.assertEqual(store.MAX_CONFIG_BYTES, path.stat().st_size)
        self.assertEqual(payload, store.get("federation", "label"))
        before = path.read_bytes()
        with self.assertRaises(ValueError):
            store.put("federation", {"label": payload + "x"})
        self.assertEqual(before, path.read_bytes())

    def test_absent_and_empty_mapping_remain_writable(self):
        store.put("federation", {"label": "test"})
        store.put("federation", {"token_enc": ""})
        self.assertEqual({"label": "test", "token_enc": ""}, store.section("federation"))
        store.settings_path().write_text('{"federation": {}}', encoding="utf-8")
        self.assertEqual({"label": "new"}, store.put("federation", {"label": "new"}))

    def test_secret_encrypted_never_cleartext(self):
        with app.app_context():
            store.put_secret("vision", "meta_api_key", "sk-test-only")
        raw = store.settings_path().read_text(encoding="utf-8")
        self.assertNotIn("sk-test-only", raw)
        self.assertIn("enc:v1:", raw)
        self.assertTrue(store.secret_configured("vision", "meta_api_key"))
        with app.app_context():
            self.assertEqual("sk-test-only", store.secret("vision", "meta_api_key"))

    def test_unreadable_secret_is_not_empty_and_reentry_recovers(self):
        from flask import Flask

        fixture = Flask(__name__)
        fixture.config["SECRET_KEY"] = "fixture-original-key"
        with fixture.app_context():
            store.put_secret("federation", "token", "synthetic-token")
            before = store.settings_path().read_bytes()
            fixture.config["SECRET_KEY"] = "fixture-replacement-key"
            with self.assertRaises(store.SecretDecryptionError):
                store.secret("federation", "token")
            self.assertEqual(before, store.settings_path().read_bytes())
            store.put_secret("federation", "token", "synthetic-token")
            self.assertEqual("synthetic-token", store.secret("federation", "token"))

    def test_corrupt_secret_store_cannot_be_treated_as_unconfigured(self):
        path = store.settings_path()
        for content in ('{"federation":', '{"federation": {"token_enc": false}}', '{"federation": []}'):
            with self.subTest(content=content):
                path.write_text(content, encoding="utf-8")
                with self.assertRaises(store.SecretDecryptionError):
                    store.secret("federation", "token")
                self.assertEqual(content, path.read_text(encoding="utf-8"))

    def test_rejects_non_jsonable_and_bad_keys(self):
        with self.assertRaises(ValueError):
            store.put("vision", {"key": object()})
        with self.assertRaises(ValueError):
            store.put("vision", {"": "x"})
        with self.assertRaises(ValueError):
            store.put_secret("vision", "k", "")


if __name__ == "__main__":
    unittest.main()
