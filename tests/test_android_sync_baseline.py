import unittest

from app.android_sync_baseline import import_origin, plan_from_origin
from app.android_sync_reconcile import Decision

SECRET = b"synthetic-only"
START = {"id": "41", "name": "", "first_name": "A", "last_name": "Person",
         "phones": ["555-123", "555-125"], "emails": ["person@example.test"], "birthday": "--02-29"}


class AndroidCommonBaselineTests(unittest.TestCase):
    def setUp(self):
        self.origin = import_origin(SECRET, "owner", "contacts", "opaque-key", START)

    def plan(self, android, office, origin=None, actor="owner"):
        return plan_from_origin(SECRET, actor, "contacts", "opaque-key",
                                self.origin if origin is None else origin, android, office)

    def test_per_field_hmac_baseline_handles_disjoint_changes_without_old_values(self):
        self.assertNotIn("person@example.test", str(self.origin))
        self.assertNotIn("--02-29", str(self.origin))
        self.assertEqual(Decision.IN_SYNC, self.plan(START, {**START, "name": "A Person",
                                                             "phones": ["555-125", "555-123"]}).decision)
        device = {**START, "phones": ["555-420"]}
        office = {**START, "birthday": "2000-02-29"}
        decision = self.plan(device, office)
        self.assertEqual(Decision.MERGE, decision.decision)
        self.assertEqual((("phones", ("555-420",)),), decision.to_office)
        self.assertEqual((("birthday", "2000-02-29"),), decision.to_android)

    def test_wrong_actor_or_legacy_baseline_cannot_assume_a_direction(self):
        device = {**START, "birthday": "--05-01"}
        for output in (self.plan(device, START, actor="other"),
                       self.plan(device, START, origin={"provider": "android_device_sources", "source_id": "opaque-key"})):
            self.assertEqual(Decision.REVIEW, output.decision)
            self.assertEqual(("--05-01", "--02-29"), (output.conflicts[0].android, output.conflicts[0].office))
            self.assertEqual((), output.to_office)

    def test_missing_is_not_a_delete_and_conflicts_defer_the_other_changes(self):
        self.assertEqual(Decision.UNAVAILABLE, self.plan(None, START).decision)
        both = self.plan({**START, "birthday": "--05-01", "emails": []},
                         {**START, "birthday": "--06-01"})
        self.assertEqual(Decision.REVIEW, both.decision)
        self.assertEqual((), both.to_office)
        cleared = self.plan({**START, "emails": []}, START)
        self.assertEqual((("emails", ()),), cleared.to_office)
