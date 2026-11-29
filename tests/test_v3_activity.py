from __future__ import annotations

import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from app.contact_store import ContactStore
from app.document_store import DocumentStore
from app.project_store import ProjectStore
from app.settings_store import SettingsStore
from app.v3_activity import ActivityStore, EventBus
from app.v3_copy_notices import NOTICE_EVENTS, PEER_NOTICE, recent_copy_notices


class ActivityStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_event_ids_are_idempotent_and_queries_are_bounded(self):
        store = ActivityStore(self.root)
        first = store.record("contact.created", "alice", entity_type="contact", entity_id="c1", event_id="fixed")
        second = store.record("contact.created", "alice", entity_type="contact", entity_id="c1", event_id="fixed")
        self.assertEqual(first.event_id, second.event_id)
        self.assertEqual(1, len(store.list(entity_type="contact", entity_id="c1", limit=9999)))

    def test_copy_inbox_work_is_bounded_and_returns_only_current_account(self):
        SettingsStore(self.root).save({"v3": {"v3.activity": True}}, "alice")
        store = ActivityStore(self.root)
        kinds = (*NOTICE_EVENTS.values(), PEER_NOTICE)
        when = "2026-11-29T03:26:00Z"
        with store._db() as db:
            db.executemany(
                "INSERT INTO activity_event(event_id,event_type,occurred_at,actor,schema_version) VALUES(?,?,?,?,1)",
                (((f"noise-{i:05}", "document.indexed", when, "alice") if i % 2 else
                  (f"noise-{i:05}", PEER_NOTICE, when, "Alice")) for i in range(10000)),
            )
        ids = [f"notice-{i:02}" for i in range(16)]
        for i, event_id in enumerate(reversed(ids)):
            store.record(kinds[i % len(kinds)], "alice", event_id=event_id, occurred_at=when)

        advances = []
        original_db = ActivityStore._db

        @contextmanager
        def measured_db(instance):
            with original_db(instance) as db:
                def progress():
                    advances.append(1)
                    return 0
                db.set_progress_handler(progress, 100)
                yield db

        with patch.object(ActivityStore, "_db", measured_db):
            rows = recent_copy_notices(self.root, "alice", strict=True)
            self.assertEqual([], store.recent_for_actor_by_types("", kinds))
        self.assertEqual(list(reversed(ids[-10:])), [row.event_id for row in rows])
        self.assertTrue(all(row.actor == "alice" for row in rows))
        self.assertLess(len(advances), 100)  # Broad history scans exceed this by an order of magnitude.

    def test_sensitive_metadata_is_rejected(self):
        store = ActivityStore(self.root)
        with self.assertRaises(ValueError):
            store.record("x", "alice", metadata={"access_token": "secret"})

    def test_consumer_failure_is_isolated(self):
        store = ActivityStore(self.root)
        event = store.record("x", "alice")
        bus = EventBus()
        seen = []
        bus.subscribe(lambda value: (_ for _ in ()).throw(RuntimeError("down")))
        bus.subscribe(lambda value: seen.append(value.event_id))
        errors = bus.publish(event)
        self.assertEqual(1, len(errors))
        self.assertEqual([event.event_id], seen)

    def test_existing_contact_project_and_document_modules_emit_through_adapter(self):
        SettingsStore(self.root).save(
            {"v3": {"v3.activity": True}}, "v3-activity-test",
        )
        contact = ContactStore(self.root).upsert({"display_name": "Alice"}, "alice")
        project = ProjectStore(self.root).create_project({"title": "P"}, "alice")
        source = self.root.parent / (self.root.name + "-activity-source.txt")
        try:
            source.write_text("document", encoding="utf-8")
            DocumentStore(self.root).import_file(source, "alice")
        finally:
            source.unlink(missing_ok=True)

        rows = ActivityStore(self.root).list(limit=20)
        types = {row.event_type for row in rows}
        self.assertIn("contact.created", types)
        self.assertIn("project.created", types)
        self.assertIn("document.imported", types)
        self.assertTrue(any(row.entity_id == contact["contact_id"] for row in rows))
        self.assertTrue(any(row.entity_id == project["project_id"] for row in rows))


if __name__ == "__main__":
    unittest.main()
