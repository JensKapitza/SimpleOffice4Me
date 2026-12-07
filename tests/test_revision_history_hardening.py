import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.revision_history import RevisionHistory, _canonical_digest, _write_json


class RevisionHistoryHardeningTest(unittest.TestCase):
    def test_legacy_snapshot_secrets_are_redacted_before_audit_hashing(self):
        with tempfile.TemporaryDirectory() as temp:
            history = RevisionHistory(Path(temp))
            snapshot_path = history.root / "snapshots" / "settings" / "legacy.json"
            snapshot_path.parent.mkdir(parents=True)
            snapshot_path.write_text(
                json.dumps({"password": "legacy-cleartext", "theme": "light"}),
                encoding="utf-8",
            )
            digest_inputs = []

            def capture_digest(value):
                digest_inputs.append(value)
                return _canonical_digest(value)

            with patch("app.revision_history._canonical_digest", side_effect=capture_digest):
                history.record(
                    "settings_updated", "jens", "settings", "legacy",
                    {"password": "new-cleartext", "theme": "dark"},
                )

            self.assertTrue(digest_inputs)
            self.assertNotIn("legacy-cleartext", json.dumps(digest_inputs))
            self.assertNotIn("new-cleartext", json.dumps(digest_inputs))
            persisted = json.loads(snapshot_path.read_text(encoding="utf-8"))
            self.assertEqual("[REDACTED]", persisted["password"])
            events = history.events(category="settings", key="legacy")
            self.assertNotIn("legacy-cleartext", json.dumps(events))
            self.assertNotIn("new-cleartext", json.dumps(events))
            self.assertTrue(history.verify_event_chain()["valid"])

    def test_events_include_context_changes_hash_chain_and_redact_secrets(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            history = RevisionHistory(root)
            history.record(
                "settings_updated",
                "jens",
                "settings",
                "application-defaults",
                {
                    "updated_at": "2026-09-05T16:00:00+00:00",
                    "interface": {"timezone": "Europe/Berlin"},
                    "api_token": "super-secret-token",
                    "nested": {"password": "niemals-speichern"},
                },
            )
            history.record(
                "settings_updated",
                "jens",
                "settings",
                "application-defaults",
                {
                    "updated_at": "2026-09-05T16:01:00+00:00",
                    "interface": {"timezone": "Europe/Paris"},
                    "api_token": "anderes-geheimnis",
                    "nested": {"password": "auch-nicht"},
                },
            )

            snapshot = json.loads(
                (history.root / "snapshots" / "settings" / "application-defaults.json").read_text(encoding="utf-8")
            )
            self.assertEqual("[REDACTED]", snapshot["api_token"])
            self.assertEqual("[REDACTED]", snapshot["nested"]["password"])
            self.assertNotIn("anderes-geheimnis", json.dumps(snapshot))

            events = [json.loads(path.read_text(encoding="utf-8")) for path in sorted((history.root / "events").glob("*.json"))]
            self.assertEqual(2, len(events))
            self.assertEqual(2, events[-1]["schema_version"])
            self.assertEqual("Einstellungen geändert", events[-1]["action_label"])
            self.assertEqual("success", events[-1]["outcome"])
            self.assertEqual("info", events[-1]["severity"])
            self.assertIn("interface.timezone", events[-1]["changed_fields"])
            self.assertEqual(events[0]["event_hash"], events[1]["previous_event_hash"])
            self.assertTrue(history.verify_event_chain()["valid"])

    def test_secret_metadata_identifiers_remain_visible_while_secret_material_is_redacted(self):
        with tempfile.TemporaryDirectory() as temp:
            history = RevisionHistory(Path(temp))
            history.record(
                "credential_rotated",
                "jens",
                "webdav",
                "device-1",
                {
                    "credential_id": "cred-123",
                    "token_id": "token-456",
                    "credential_fingerprint": "SHA256:abcdef",
                    "credential_label": "Laptop",
                    "credential_type": "app-password",
                    "credential_scope": "documents",
                    "credential": "plaintext-secret",
                    "access_token": "top-secret",
                    "nested": {"password": "also-secret"},
                },
            )
            snapshot = json.loads(
                (history.root / "snapshots" / "webdav" / "device-1.json").read_text(encoding="utf-8")
            )
            self.assertEqual("cred-123", snapshot["credential_id"])
            self.assertEqual("token-456", snapshot["token_id"])
            self.assertEqual("SHA256:abcdef", snapshot["credential_fingerprint"])
            self.assertEqual("Laptop", snapshot["credential_label"])
            self.assertEqual("app-password", snapshot["credential_type"])
            self.assertEqual("documents", snapshot["credential_scope"])
            self.assertEqual("[REDACTED]", snapshot["credential"])
            self.assertEqual("[REDACTED]", snapshot["access_token"])
            self.assertEqual("[REDACTED]", snapshot["nested"]["password"])

    def test_change_count_keeps_real_total_when_display_paths_are_bounded(self):
        with tempfile.TemporaryDirectory() as temp:
            history = RevisionHistory(Path(temp))
            history.record("settings_updated", "jens", "settings", "bulk", {})
            history.record(
                "settings_updated",
                "jens",
                "settings",
                "bulk",
                {f"field_{index}": index for index in range(100)},
            )
            events = [json.loads(path.read_text(encoding="utf-8")) for path in sorted((history.root / "events").glob("*.json"))]
            event = events[-1]
            self.assertEqual(100, event["change_count"])
            self.assertEqual(80, len(event["changed_fields"]))
            self.assertTrue(event["changes_truncated"])

    def test_audit_identity_fields_strip_control_characters(self):
        with tempfile.TemporaryDirectory() as temp:
            history = RevisionHistory(Path(temp))
            history.record(
                "settings_updated\nforged",
                "jens\r\nattacker",
                "settings\tadmin",
                "key\x00value",
                {"request_id": "req-1\nforged"},
            )
            event_path = next((history.root / "events").glob("*.json"))
            event = json.loads(event_path.read_text(encoding="utf-8"))
            self.assertEqual("jens attacker", event["actor"])
            self.assertEqual("settings_updated forged", event["action"])
            self.assertEqual("settings admin", event["category"])
            self.assertEqual("key value", event["key"])
            self.assertEqual("req-1 forged", event["correlation_id"])
            self.assertNotIn("\n", event["actor"])

    def test_tampered_event_is_detected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            history = RevisionHistory(root)
            history.record("document_created", "jens", "documents", "doc-1", {"document_id": "doc-1", "path": "a.txt"})
            event_path = next((history.root / "events").glob("*.json"))
            event = json.loads(event_path.read_text(encoding="utf-8"))
            event["actor"] = "manipuliert"
            event_path.write_text(json.dumps(event), encoding="utf-8")

            result = history.verify_event_chain()
            self.assertFalse(result["valid"])
            self.assertTrue(any("event hash mismatch" in message for message in result["errors"]))

    def test_invalid_event_json_is_reported_instead_of_being_treated_as_legacy(self):
        with tempfile.TemporaryDirectory() as temp:
            history = RevisionHistory(Path(temp))
            history.record("document_created", "jens", "documents", "doc-1", {"document_id": "doc-1"})
            event_path = next((history.root / "events").glob("*.json"))
            event_path.write_text("{broken", encoding="utf-8")
            result = history.verify_event_chain()
            self.assertFalse(result["valid"])
            self.assertTrue(any("invalid JSON" in message for message in result["errors"]))

    def test_event_chain_head_sequence_and_hash_are_verified(self):
        with tempfile.TemporaryDirectory() as temp:
            history = RevisionHistory(Path(temp))
            history.record("document_created", "jens", "documents", "doc-1", {"document_id": "doc-1"})
            chain_path = history.root / "event-chain.json"
            chain = json.loads(chain_path.read_text(encoding="utf-8"))
            chain["sequence"] = 99
            chain_path.write_text(json.dumps(chain), encoding="utf-8")
            result = history.verify_event_chain()
            self.assertFalse(result["valid"])
            self.assertTrue(any("final sequence mismatch" in message for message in result["errors"]))

    def test_corrupt_chain_state_blocks_new_audit_write(self):
        with tempfile.TemporaryDirectory() as temp:
            history = RevisionHistory(Path(temp))
            history.record("document_created", "jens", "documents", "doc-1", {"document_id": "doc-1"})
            (history.root / "event-chain.json").write_text("{broken", encoding="utf-8")
            with self.assertRaises(ValueError):
                history.record("document_updated", "jens", "documents", "doc-1", {"document_id": "doc-1", "path": "b.txt"})

    def test_error_actions_are_classified_for_logbook(self):
        with tempfile.TemporaryDirectory() as temp:
            history = RevisionHistory(Path(temp))
            history.record(
                "malware_scan_failed",
                "scanner",
                "documents",
                "doc-2",
                {"document_id": "doc-2", "error": "scanner unavailable", "outcome": "failed"},
            )
            event_path = next((history.root / "events").glob("*.json"))
            event = json.loads(event_path.read_text(encoding="utf-8"))
            self.assertEqual("error", event["outcome"])
            self.assertEqual("error", event["severity"])
            self.assertEqual("scanner unavailable", event["details"]["error"])

    def test_record_persists_hash_chain_when_git_times_out(self):
        with tempfile.TemporaryDirectory() as temp:
            history = RevisionHistory(Path(temp))
            with patch("app.revision_history.shutil.which", return_value="/usr/bin/git"), patch.object(
                history, "_git", side_effect=RuntimeError("simulated git timeout")
            ):
                revision = history.record(
                    "project_updated",
                    "jens",
                    "projects",
                    "project-1",
                    {"project_id": "project-1", "status": "active"},
                )

            event_path = next((history.root / "events").glob("*.json"))
            event = json.loads(event_path.read_text(encoding="utf-8"))
            self.assertEqual(event["event_hash"], revision)
            self.assertTrue(history.verify_event_chain()["valid"])

    @unittest.skipUnless(shutil.which("git"), "real Git required for audit mirror regression")
    def test_git_mirror_stages_incrementally_and_recovers_unmirrored_audits(self):
        with tempfile.TemporaryDirectory() as temp:
            history = RevisionHistory(Path(temp))
            real_git = history._git

            def record(key):
                return history.record("document_updated", "fixture", "documents", key,
                                      {"document_id": key, "status": "saved"})

            record("first")
            with patch.object(history, "_git", wraps=real_git) as commands:
                record("second")
            additions = [call.args for call in commands.call_args_list if call.args[0] == "add"]
            self.assertEqual(1, len(additions))
            self.assertEqual(("add", "--", "snapshots/documents/second.json"), additions[0][:3])
            self.assertTrue(additions[0][3].startswith("events/"))
            self.assertEqual(("event-chain.json",), additions[0][4:])
            self.assertEqual("2", real_git("rev-list", "--count", "HEAD").strip())

            def fail_next_staging(*args, **kwargs):
                if args[0] == "add":
                    raise RuntimeError("synthetic staging failure")
                return real_git(*args, **kwargs)

            with patch.object(history, "_git", side_effect=fail_next_staging):
                missed = record("third")
            self.assertEqual(64, len(missed))
            self.assertEqual("2", real_git("rev-list", "--count", "HEAD").strip())
            with patch.object(history, "_git", wraps=real_git) as commands:
                record("fourth")
            commands.assert_any_call("add", "--", "snapshots", "events", "event-chain.json")
            mirrored = real_git("ls-tree", "-r", "--name-only", "HEAD").splitlines()
            events = sorted(path.relative_to(history.root).as_posix()
                            for path in (history.root / "events").glob("*.json"))
            self.assertEqual(4, len(events))
            self.assertEqual(events, sorted(path for path in mirrored if path.startswith("events/")))
            self.assertIn("snapshots/documents/third.json", mirrored)
            self.assertTrue(history.verify_event_chain()["valid"])

    @unittest.skipUnless(shutil.which("git"), "real Git required for audit mirror regression")
    def test_git_mirror_reconciles_after_interrupted_snapshot_write(self):
        with tempfile.TemporaryDirectory() as temp:
            history = RevisionHistory(Path(temp))
            history.record("document_updated", "fixture", "documents", "old", {"position": 1})
            tip = history._git("rev-parse", "HEAD:event-chain.json").strip()

            def fail_before_event(path, value):
                if path.parent.name == "events":
                    raise OSError("synthetic event write interruption")
                _write_json(path, value)

            with patch("app.revision_history._write_json", side_effect=fail_before_event):
                with self.assertRaises(OSError):
                    history.record("document_updated", "fixture", "documents", "old", {"position": 2})
            self.assertEqual(tip, history._git("rev-parse", "HEAD:event-chain.json").strip())
            self.assertTrue((history.root / ".git-mirror-pending").is_file())
            with patch.object(history, "_git", wraps=history._git) as commands:
                history.record("document_updated", "fixture", "documents", "new", {"position": 3})
            commands.assert_any_call("add", "--", "snapshots", "events", "event-chain.json")
            mirrored = json.loads(history._git("show", "HEAD:snapshots/documents/old.json"))
            self.assertEqual(2, mirrored["position"])
            self.assertFalse((history.root / ".git-mirror-pending").exists())
            self.assertTrue(history.verify_event_chain()["valid"])

    @unittest.skipUnless(shutil.which("git"), "real Git required for audit mirror regression")
    def test_git_mirror_recovers_interrupted_write_while_git_unavailable(self):
        with tempfile.TemporaryDirectory() as temp:
            history = RevisionHistory(Path(temp))
            history.record("document_updated", "fixture", "documents", "old", {"position": 1})
            tip = history._git("rev-parse", "HEAD:event-chain.json").strip()

            def fail_before_event(path, value):
                if path.parent.name == "events":
                    raise OSError("synthetic event write interruption")
                _write_json(path, value)

            with patch("app.revision_history.shutil.which", return_value=None), patch(
                "app.revision_history._write_json", side_effect=fail_before_event,
            ):
                with self.assertRaises(OSError):
                    history.record("document_updated", "fixture", "documents", "old", {"position": 2})

            self.assertEqual(tip, history._git("rev-parse", "HEAD:event-chain.json").strip())
            with patch.object(history, "_git", wraps=history._git) as commands:
                history.record("document_updated", "fixture", "documents", "new", {"position": 3})
            commands.assert_any_call("add", "--", "snapshots", "events", "event-chain.json")
            mirrored = json.loads(history._git("show", "HEAD:snapshots/documents/old.json"))
            self.assertEqual(2, mirrored["position"])
            self.assertFalse((history.root / ".git-mirror-pending").exists())
            self.assertTrue(history.verify_event_chain()["valid"])

    @unittest.skipUnless(shutil.which("git"), "real Git required for audit mirror regression")
    def test_git_mirror_reconciles_if_git_index_disappears(self):
        with tempfile.TemporaryDirectory() as temp:
            history = RevisionHistory(Path(temp))
            history.record("document_updated", "fixture", "documents", "first", {"position": 1})
            (history.root / ".git" / "index").unlink()
            with patch.object(history, "_git", wraps=history._git) as commands:
                history.record("document_updated", "fixture", "documents", "second", {"position": 2})
            commands.assert_any_call("add", "--", "snapshots", "events", "event-chain.json")
            mirrored = history._git("ls-tree", "-r", "--name-only", "HEAD").splitlines()
            self.assertIn("snapshots/documents/first.json", mirrored)
            self.assertEqual(2, sum(path.startswith("events/") for path in mirrored))
            self.assertTrue(history.verify_event_chain()["valid"])

    def test_record_persists_hash_chain_when_git_is_not_installed(self):
        with tempfile.TemporaryDirectory() as temp:
            history = RevisionHistory(Path(temp))
            with patch("app.revision_history.shutil.which", return_value=None):
                revision = history.record(
                    "contact_updated",
                    "jens",
                    "contacts",
                    "contact-1",
                    {"contact_id": "contact-1", "display_name": "Test"},
                )

            event_path = next((history.root / "events").glob("*.json"))
            event = json.loads(event_path.read_text(encoding="utf-8"))
            self.assertEqual(event["event_hash"], revision)
            self.assertFalse((history.root / ".git").exists())
            self.assertTrue(history.verify_event_chain()["valid"])


    def test_events_returns_bounded_exact_filtered_redacted_history(self):
        with tempfile.TemporaryDirectory() as temp:
            history = RevisionHistory(Path(temp))
            history.record(
                "mail_case_created", "alice", "mail-case", "case-a",
                {"status": "offen", "password": "must-not-leak"},
            )
            history.record(
                "mail_case_status_changed", "bob", "mail-case", "case-a",
                {"status": "wartet"},
            )
            history.record(
                "other_event", "alice", "other", "case-a", {"status": "ignored"},
            )
            rows = history.events(category="mail-case", key="case-a", limit=1)
            self.assertEqual(1, len(rows))
            self.assertEqual("mail_case_status_changed", rows[0]["action"])
            self.assertEqual("bob", rows[0]["actor"])

            all_rows = history.events(category="mail-case", key="case-a", limit=10)
            self.assertEqual(
                ["mail_case_status_changed", "mail_case_created"],
                [row["action"] for row in all_rows],
            )
            self.assertNotIn("must-not-leak", json.dumps(all_rows))


if __name__ == "__main__":
    unittest.main()
