"""Pure transition tests independent of Flask and hardware."""
import unittest

from app.library import presence


FIRST = "10000000-0000-0000-0000-000000000001"
SECOND = "10000000-0000-0000-0000-000000000002"


class PresenceTests(unittest.TestCase):
    def setUp(self):
        self.state = {
            "locations": [{"location_id": "a", "code": "BOX-A"}, {"location_id": "b", "code": "BOX-B"}],
            "assignments": {FIRST: {"location_id": "a"}, SECOND: {"location_id": "b"}},
        }

    def observe(self, action, obj, box, movement="", *, actor="owner", new_id="movement-1"):
        return presence.observe(
            self.state, obj, box, action, movement, actor=actor, recorded_at="test-time", new_id=new_id
        )

    def test_return_checks_exact_copy_and_box_without_altering_assignment(self):
        first, changed = self.observe("take", FIRST, "BOX-A")
        self.assertTrue(changed)
        pending, changed = self.observe("return", FIRST, "BOX-B", first["movement_id"])
        self.assertFalse(changed)
        self.assertEqual("wrong_box", pending["status"])
        self.assertEqual("", self.state["presence"][FIRST]["returned_at"])
        with self.assertRaisesRegex(presence.PresenceRefused, "stale_movement"):
            self.observe("return", SECOND, "BOX-B", first["movement_id"])
        complete, changed = self.observe("return", FIRST, "BOX-A", first["movement_id"], actor="operator")
        self.assertTrue(changed)
        self.assertEqual(("owner", "operator"), (complete["taken_by"], complete["returned_by"]))
        self.assertEqual("a", self.state["assignments"][FIRST]["location_id"])
        self.assertNotIn(SECOND, self.state["presence"])
        self.assertEqual(("already_returned", False), self._status("return", FIRST, "BOX-A", first["movement_id"]))

    def _status(self, *args):
        row, changed = self.observe(*args)
        return row["status"], changed

    def test_stale_return_cannot_clear_a_new_reminder(self):
        self.observe("take", FIRST, "BOX-A")
        self.observe("return", FIRST, "BOX-A", "movement-1")
        self.observe("take", FIRST, "BOX-A", new_id="movement-2")
        with self.assertRaisesRegex(presence.PresenceRefused, "stale_movement"):
            self.observe("return", FIRST, "BOX-A", "movement-1")
        self.assertEqual(("already_pending", False), self._status("take", FIRST, "BOX-A"))

    def test_item_or_location_labels_are_not_guessed(self):
        with self.assertRaisesRegex(presence.PresenceRefused, "invalid_copy"):
            self.observe("take", "9780140328721", "BOX-A")
        with self.assertRaisesRegex(presence.PresenceRefused, "invalid_box"):
            self.observe("take", FIRST, "Unknown box")
        self.assertEqual(("wrong_box", False), self._status("take", FIRST, "BOX-B"))

    def test_unavailable_or_invalid_registry_never_accepts_old_primary_label(self):
        self.state["location_codes"] = None
        with self.assertRaisesRegex(presence.PresenceRefused, "invalid_box"):
            self.observe("take", FIRST, "BOX-A")
        self.assertNotIn("presence", self.state)

    def test_recent_history_ignores_non_physical_and_caps_results(self):
        details = {"object_id": FIRST, "expected_location_id": "a", "movement_id": "not-for-display"}
        accepted = [{"kind": "physical_copy_taken", "detail": details, "actor": str(i), "at": str(i)}
                    for i in range(24)]
        accepted += [{"kind": "object_assigned", "detail": details, "actor": "ignore"}]
        result = presence.recent_observations(accepted)
        self.assertEqual([str(i) for i in range(23, 3, -1)], [row["actor"] for row in result])
        self.assertNotIn("movement_id", result[0])
