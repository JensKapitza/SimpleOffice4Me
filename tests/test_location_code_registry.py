"""Pure location code decisions, using synthetic shelves and no application state."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import unittest

spec = spec_from_file_location("location_code_rules", Path(__file__).resolve().parents[1] / "app/library/location_codes.py")
module = module_from_spec(spec)
spec.loader.exec_module(module)
from_rules = module


class LocationCodeRegistryTests(unittest.TestCase):
    def setUp(self):
        self.state = {
            "locations": [
                {"location_id": "original", "name": "Kiste", "code": "BOX-01",
                 "created_by": "alice", "created_at": "2026-11-29T11:00:00Z"},
                {"location_id": "split", "name": "Kiste geteilt", "code": "BOX-02"},
                {"location_id": "other", "name": "BOX-01", "code": "BOX-03"},
            ],
        }

    def apply(self, action, target, *, source="", code="box-01", actor="alice", expected=None):
        revision = expected or from_rules.plan_change(
            self.state, code, action, target, source=source, actor=actor,
        )["revision"]
        return from_rules.apply_change(self.state, code, action, target, source=source, actor=actor,
                                       expected=revision, at="2026-11-30T12:00:00Z")

    def test_explicit_split_deactivate_and_reactivate(self):
        self.assertEqual(["original"], from_rules.resolve_code(self.state, "box-01")["active"])
        joined = self.apply("add", "split")
        self.assertEqual("shared", joined["status"])
        self.assertEqual(["original", "split"], joined["active"])
        cut = self.apply("deactivate", "original")
        self.assertEqual(["split"], cut["active"])
        self.assertEqual(["original"], cut["inactive"])
        with self.assertRaises(ValueError):
            self.apply("add", "original")
        self.assertEqual("shared", self.apply("reactivate", "original")["status"])
        history = self.state["location_codes"]["BOX-01"]["history"]
        self.assertEqual(["legacy", "add", "deactivate", "reactivate"], [row["action"] for row in history])

    def test_inactive_code_remains_reserved_and_is_not_silently_reused(self):
        self.assertEqual("inactive", self.apply("deactivate", "original")["status"])
        self.assertEqual([], from_rules.resolve_code(self.state, "BOX-01")["active"])
        for action in ("create", "add"):
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.apply(action, "other")
        self.assertEqual("single", self.apply("reactivate", "original")["status"])

    def test_transfer_touches_only_reviewed_target_and_source(self):
        self.apply("add", "split")
        result = self.apply("transfer", "other", source="split")
        self.assertEqual(["original", "other"], result["active"])
        self.assertEqual(["split"], result["inactive"])

    def test_review_is_bound_to_actor_and_fails_after_another_change(self):
        revision = from_rules.plan_change(self.state, "BOX-01", "deactivate", "original", actor="alice")["revision"]
        with self.assertRaisesRegex(ValueError, "inzwischen"):
            self.apply("deactivate", "original", actor="bob", expected=revision)
        self.apply("add", "split")
        with self.assertRaisesRegex(ValueError, "inzwischen"):
            self.apply("deactivate", "original", expected=revision)
        self.assertEqual(["original", "split"], from_rules.resolve_code(self.state, "BOX-01")["active"])

    def test_namespace_rejects_non_ascii_and_malformed_registry(self):
        for value in ("ß5", "BOX X", "a", "foo?"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                from_rules.normalize_code(value)
        self.state["location_codes"] = ["damaged"]
        with self.assertRaises(ValueError):
            from_rules.resolve_code(self.state, "BOX-01")
