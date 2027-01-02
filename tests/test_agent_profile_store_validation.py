"""Profile store rejects malformed metadata without persisting or changing drafts."""
import sqlite3
import unittest

from app.agent_profile_drafts import (
    ProfileChangedError, create_draft, draft_fingerprint, ensure_agent_profile_drafts,
    get_draft, list_drafts, update_draft,
)


class AgentProfileStoreValidationTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("CREATE TABLE user(id INTEGER PRIMARY KEY, is_disabled INTEGER, auth_version INTEGER)")
        self.db.execute("INSERT INTO user VALUES(1,0,1)")
        ensure_agent_profile_drafts(self.db)
        self.db.commit()
        self.valid = ("Fixture", "assistant", "local", "model:tag")

    def malformed(self):
        for index in range(4):
            for value in (None, 42, False, b"", [], {}):
                values = list(self.valid)
                values[index] = value
                yield index, value, tuple(values)

    def test_create_rejects_nontext_fields(self):
        for index, value, values in self.malformed():
            with self.subTest(index=index, value=value):
                with self.assertRaises(ValueError):
                    create_draft(self.db, 1, 1, values)
                self.assertEqual([], list_drafts(self.db, 1))
                self.assertFalse(self.db.in_transaction)

    def test_update_rejects_nontext_without_changing_revision(self):
        profile_id = create_draft(self.db, 1, 1, self.valid)
        before = dict(get_draft(self.db, 1, profile_id))
        revision = draft_fingerprint(before)
        for index, value, values in self.malformed():
            with self.subTest(index=index, value=value):
                with self.assertRaises(ValueError):
                    update_draft(self.db, 1, 1, profile_id, values, expected_revision=revision)
                self.assertEqual(before, dict(get_draft(self.db, 1, profile_id)))
                self.assertFalse(self.db.in_transaction)

    def test_owner_and_revision_checked_before_malformed_values(self):
        profile_id = create_draft(self.db, 1, 1, self.valid)
        invalid = (None, "assistant", "local", "")
        with self.assertRaises(ProfileChangedError):
            update_draft(self.db, 1, 1, profile_id, invalid, expected_revision="stale")
        with self.assertRaises(PermissionError):
            create_draft(self.db, 1, 0, invalid)
        with self.assertRaises(PermissionError):
            update_draft(self.db, 1, 0, profile_id, invalid)
        self.assertEqual(1, len(list_drafts(self.db, 1)))
        self.assertFalse(self.db.in_transaction)

    def test_valid_trimmed_strings_and_empty_model_are_supported(self):
        profile_id = create_draft(self.db, 1, 1, (" Fixture ", "assistant", "local", " "))
        row = get_draft(self.db, 1, profile_id)
        self.assertEqual(("Fixture", ""), (row["name"], row["model"]))
        self.assertTrue(update_draft(self.db, 1, 1, profile_id, self.valid,
                                     expected_revision=draft_fingerprint(row)))
        self.assertEqual("model:tag", get_draft(self.db, 1, profile_id)["model"])
