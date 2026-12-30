"""Synthetic recurrence and actual existing SQLite queue; no provider dispatch."""
from dataclasses import replace
from datetime import datetime
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.agent_schedule import JOB_KIND, matches_current_job, plan_occurrence, reserve_current_dispatch
from app.v3_automation import AutomationStore
from app.v3_jobs import JobStore


def instant(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class AgentScheduleTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = temporary.name
        self.rules = AutomationStore(self.root)
        self.profile = str(uuid4())
        self.prompt = str(uuid4())
        self.calls = []

    def authorized(self, owner, profile, prompt):
        self.calls.append((owner, profile, prompt))
        return (owner, profile, prompt) == (42, self.profile, self.prompt)

    def create(self, trigger=None, *, owner="user:42", enabled=True, state="active", created="2026-01-01T00:00:00Z"):
        trigger = trigger or {"type": "schedule", "name": JOB_KIND, "recurrence": "interval",
                              "every_minutes": 10, "anchor_at": "2026-01-01T00:00:00Z"}
        with patch("app.v3_automation._utc", return_value=created):
            return self.rules.create(owner, {"name": "Synthetic private request", "enabled": enabled,
                "scope": {"agent_state": state}, "trigger": trigger,
                "actions": [{"type": JOB_KIND, "payload": {"profile_id": self.profile, "prompt_ref": self.prompt}}]})

    def plan(self, rule, value, *, auth=True):
        return plan_occurrence(rule, instant(value), authorized=self.authorized if auth else None)

    def test_inactive_absent_or_revoked_profile_and_prompt_fail_closed(self):
        rule = self.create()
        now = "2026-01-01T00:10:01Z"
        self.assertIsNone(self.plan(rule, now, auth=False))
        self.assertEqual([], self.calls)
        for inactive in (replace(rule, enabled=False), replace(rule, scope={"agent_state": "paused"}),
                         replace(rule, scope={"agent_state": "stopped"}), replace(rule, owner="user:43")):
            self.assertIsNone(self.plan(inactive, now))
        foreign_action = [{"type": JOB_KIND, "payload": {"profile_id": str(uuid4()), "prompt_ref": self.prompt}}]
        self.assertIsNone(self.plan(replace(rule, actions=foreign_action), now))
        self.assertIsNone(plan_occurrence(rule, instant(now), authorized=lambda *_: 1))
        with patch.object(self, "authorized", side_effect=LookupError("revoked")):
            self.assertIsNone(self.plan(rule, now))

    def test_once_has_one_fixed_slot_no_catchup_and_stable_queue_identity(self):
        trigger = {"type": "schedule", "name": JOB_KIND, "recurrence": "once",
                   "run_at": "2026-01-02T10:00:00+00:00"}
        rule = self.create(trigger)
        self.assertIsNone(self.plan(rule, "2026-01-02T09:59:59Z"))
        first = self.plan(rule, "2026-01-02T10:00:00Z")
        self.assertEqual(instant("2026-01-02T10:00:00Z"), first.due)
        self.assertEqual(first.key, self.plan(rule, "2026-01-02T10:04:59Z").key)
        self.assertEqual(first.key, self.plan(replace(rule, version=2), "2026-01-02T10:01:00Z").key)
        self.calls.clear()
        for value in ("2026-01-02T10:05:00Z", "2026-01-03T10:00:00Z"):
            self.assertIsNone(self.plan(rule, value))
        self.assertIsNone(self.plan(replace(rule, updated_at="2026-01-02T10:00:01Z"), "2026-01-02T10:01:00Z"))
        self.assertEqual([], self.calls)
        queue = JobStore(self.root)
        with patch("app.v3_jobs.time.time", return_value=first.due.timestamp()):
            queued = queue.enqueue(**first.queue_arguments())
            self.assertEqual(queued.job_id, JobStore(self.root).enqueue(**first.queue_arguments()).job_id)

    def test_once_invalid_instant_never_authorizes(self):
        common = {"type": "schedule", "name": JOB_KIND, "recurrence": "once"}
        for extra in ({}, {"run_at": True}, {"run_at": "2026-01-02T10:00"},
                      {"run_at": "2026-01-02T10:00:01+00:00"}, {"run_at": "2026-02-30T10:00:00+00:00"},
                      {"run_at": "2026-01-02T10:00:00+01:00"}, {"run_at": "9999-12-31T23:59:00+00:00"},
                      {"run_at": "2026-01-02T10:00:00+00:00", "extra": 1}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.plan(self.create({**common, **extra}), "2026-01-02T10:00:00Z")
        self.assertEqual([], self.calls)

    def test_fixed_interval_latest_grace_and_no_backlog(self):
        rule = self.create()
        first = self.plan(rule, "2026-01-01T00:10:01Z")
        self.assertEqual(instant("2026-01-01T00:10:00Z"), first.due)
        self.assertEqual(first.key, self.plan(rule, "2026-01-01T00:14:59Z").key)
        self.assertIsNone(self.plan(rule, "2026-01-01T00:15:00Z"))
        self.assertIsNone(self.plan(rule, "2025-12-31T23:59:59Z"))
        future = self.plan(rule, "2026-01-02T00:20:00Z")
        self.assertEqual(instant("2026-01-02T00:20:00Z"), future.due)
        self.assertNotEqual(first.key, future.key)
        # Shorter recurrence limits its catch-up window to a single slot.
        minute = replace(rule, trigger={**rule.trigger, "every_minutes": 1})
        self.assertEqual(instant("2026-01-01T00:11:00Z"), self.plan(minute, "2026-01-01T00:11:01Z").due)

    def test_daily_wall_clock_skips_gap_and_uses_later_fold_once(self):
        rule = self.create({"type": "schedule", "name": JOB_KIND, "recurrence": "daily",
                            "timezone": "Europe/Berlin", "local_time": "02:30"})
        for missing in ("2026-03-29T00:30:00Z", "2026-03-29T01:30:00Z", "2026-10-25T00:30:00Z"):
            self.assertIsNone(self.plan(rule, missing))
        summer = self.plan(rule, "2026-03-30T00:30:00Z")
        winter = self.plan(rule, "2026-10-25T01:30:01Z")
        self.assertEqual(instant("2026-03-30T00:30:00Z"), summer.due)
        self.assertEqual(instant("2026-10-25T01:30:00Z"), winter.due)
        self.assertEqual(winter.key, self.plan(rule, "2026-10-25T01:34:59Z").key)
        self.assertIsNone(self.plan(rule, "2026-10-25T01:35:00Z"))

    def test_weekly_wall_clock_respects_weekday_grace_and_no_backlog(self):
        rule = self.create({"type": "schedule", "name": JOB_KIND, "recurrence": "weekly",
                            "timezone": "Europe/Berlin", "local_time": "02:30", "weekday": 1})
        first = self.plan(rule, "2026-01-05T01:30:01Z")
        self.assertEqual(instant("2026-01-05T01:30:00Z"), first.due)
        self.assertEqual(first.key, self.plan(rule, "2026-01-05T01:34:59Z").key)
        self.calls.clear()
        for value in ("2026-01-05T01:35:00Z", "2026-01-06T01:30:01Z",
                      "2026-01-12T01:29:59Z"):
            self.assertIsNone(self.plan(rule, value))
        self.assertEqual([], self.calls)
        self.assertNotEqual(first.key, self.plan(rule, "2026-01-12T01:30:00Z").key)

    def test_weekly_grace_crosses_local_midnight_on_selected_day(self):
        rule = self.create({"type": "schedule", "name": JOB_KIND, "recurrence": "weekly",
                            "timezone": "Europe/Berlin", "local_time": "23:59", "weekday": 1})
        before = self.plan(rule, "2026-01-05T22:59:01Z")
        after = self.plan(rule, "2026-01-05T23:00:01Z")
        self.assertEqual(before.key, after.key)
        self.assertIsNone(self.plan(rule, "2026-01-05T23:04:00Z"))

    def test_weekly_dst_gap_and_fold(self):
        rule = self.create({"type": "schedule", "name": JOB_KIND, "recurrence": "weekly",
                            "timezone": "Europe/Berlin", "local_time": "02:30", "weekday": 7})
        self.assertIsNone(self.plan(rule, "2026-03-29T01:30:00Z"))
        self.assertIsNone(self.plan(rule, "2026-10-25T00:30:00Z"))
        later = self.plan(rule, "2026-10-25T01:30:01Z")
        self.assertEqual(instant("2026-10-25T01:30:00Z"), later.due)
        self.assertEqual(later.key, self.plan(rule, "2026-10-25T01:34:59Z").key)

    def test_weekly_invalid_weekday_rejected_before_authorization(self):
        trigger = {"type": "schedule", "name": JOB_KIND, "recurrence": "weekly",
                   "timezone": "Europe/Berlin", "local_time": "02:30"}
        for extra in ({}, {"weekday": True}, {"weekday": 0}, {"weekday": 8},
                      {"weekday": "1"}, {"weekday": 1.0}, {"weekday": 1, "extra": 0}):
            rule = self.create({**trigger, **extra})
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.plan(rule, "2026-01-05T01:30:00Z")
        self.assertEqual([], self.calls)

    def test_daily_grace_crosses_local_midnight_only_once(self):
        rule = self.create({"type": "schedule", "name": JOB_KIND, "recurrence": "daily",
                            "timezone": "Europe/Berlin", "local_time": "23:59"})
        before = self.plan(rule, "2026-01-02T22:59:01Z")
        after = self.plan(rule, "2026-01-02T23:00:01Z")
        self.assertEqual(before.key, after.key)
        self.assertIsNone(self.plan(rule, "2026-01-02T23:04:00Z"))

    def test_actual_queue_count_budget_limits_only_new_occurrences(self):
        rule = self.create({"type": "schedule", "name": JOB_KIND, "recurrence": "interval",
                            "every_minutes": 1, "anchor_at": "2026-01-01T00:00:00Z"})
        queue = JobStore(self.root)
        for minute in range(24):
            value = instant(f"2026-01-01T00:{minute:02d}:01Z")
            args = self.plan(rule, value.isoformat()).queue_arguments()
            with patch("app.v3_jobs.time.time", return_value=value.timestamp()):
                original = queue.enqueue(**args)
                queue.cancel(original.job_id)
                self.assertEqual(original.job_id, queue.enqueue(**args).job_id)
        value = instant("2026-01-01T00:24:01Z")
        with patch("app.v3_jobs.time.time", return_value=value.timestamp()), self.assertRaises(ValueError):
            queue.enqueue(**self.plan(rule, value.isoformat()).queue_arguments())
        self.assertEqual(24, len(queue.list(kind=JOB_KIND)))

    def test_pause_resume_revision_does_not_backdate(self):
        rule = self.create()
        before = self.plan(rule, "2026-01-01T00:10:01Z")
        with patch("app.v3_automation._utc", return_value="2026-01-01T00:10:02Z"):
            self.rules.set_enabled(rule.rule_id, rule.owner, False)
        self.assertIsNone(self.plan(self.rules.get(rule.rule_id, rule.owner), "2026-01-01T00:10:03Z"))
        with patch("app.v3_automation._utc", return_value="2026-01-01T00:11:00Z"):
            self.rules.set_enabled(rule.rule_id, rule.owner, True)
        latest = self.rules.get(rule.rule_id, rule.owner)
        self.assertIsNone(self.plan(latest, "2026-01-01T00:12:00Z"))
        after = self.plan(latest, "2026-01-01T00:20:00Z")
        self.assertNotEqual(before.key, after.key)
        self.assertEqual(before.key, self.plan(replace(rule, version=2), "2026-01-01T00:10:01Z").key)
        self.assertIsNone(self.plan(replace(latest, scope={"agent_state": "stopped"}), "2026-01-01T00:20:00Z"))

    def test_existing_queue_atomic_idempotency_after_restart_and_worker_preflight(self):
        rule = self.create()
        now = instant("2026-01-01T00:10:01Z")
        with self.rules.rule_lock(rule.rule_id), patch("app.v3_jobs.time.time", return_value=now.timestamp()):
            plan = self.plan(self.rules.get(rule.rule_id, rule.owner), now.isoformat())
            first = JobStore(self.root).enqueue(**plan.queue_arguments())
            # Reopen both stores, re-evaluate same slot, exact same job.
            restarted = AutomationStore(self.root).get(rule.rule_id, rule.owner)
            duplicate = JobStore(self.root).enqueue(**self.plan(restarted, now.isoformat()).queue_arguments())
            self.assertEqual(first.job_id, duplicate.job_id)
            self.assertEqual(1, len(JobStore(self.root).list(kind=JOB_KIND)))
            with self.assertRaises(ValueError):
                JobStore(self.root).enqueue(**self.plan(self.create(), now.isoformat()).queue_arguments())
        queue = JobStore(self.root)
        claimed = queue.claim("synthetic-worker", now=int(now.timestamp()), lease_seconds=5)
        self.assertTrue(matches_current_job(rule, claimed, now, authorized=self.authorized))
        self.assertFalse(matches_current_job(rule, claimed, now))
        self.assertFalse(matches_current_job(replace(rule, version=2), claimed, now, authorized=self.authorized))
        self.assertFalse(matches_current_job(replace(rule, enabled=False), claimed, now, authorized=self.authorized))
        self.assertFalse(matches_current_job(rule, replace(claimed, principal="user:43"), now, authorized=self.authorized))
        self.assertFalse(matches_current_job(rule, claimed, instant("2026-01-01T00:15:00Z"), authorized=self.authorized))
        reclaimed = queue.claim("replacement", now=int(now.timestamp())+6)
        self.assertEqual(first.job_id, reclaimed.job_id)
        self.assertEqual(2, reclaimed.attempt)
        self.assertFalse(matches_current_job(rule, reclaimed, now, authorized=self.authorized))
        # There is no registered provider handler or external request here.
        self.assertEqual({"rule_id", "rule_version", "profile_id", "prompt_ref", "due", "expires"}, set(first.payload))

    def test_worker_preflight_requires_current_lease_before_authorization(self):
        rule = self.create()
        now = instant("2026-01-01T00:10:01Z")
        queue = JobStore(self.root)
        with patch("app.v3_jobs.time.time", return_value=now.timestamp()):
            queue.enqueue(**self.plan(rule, now.isoformat()).queue_arguments())
        claimed = queue.claim("synthetic-worker", now=int(now.timestamp()), lease_seconds=5)
        self.assertTrue(matches_current_job(rule, claimed, instant("2026-01-01T00:10:05.999Z"),
                                            authorized=self.authorized))
        self.calls.clear()
        for job, checked in (
            (claimed, "2026-01-01T00:10:06Z"),
            (claimed, "2026-01-01T00:10:07Z"),
            (claimed, "2026-01-01T00:10:00Z"),
            (replace(claimed, lease_owner=""), "2026-01-01T00:10:02Z"),
        ):
            with self.subTest(checked=checked, worker=job.lease_owner):
                self.assertFalse(matches_current_job(rule, job, instant(checked),
                                                     authorized=self.authorized))
        self.assertEqual([], self.calls)

    def test_worker_preflight_checks_job_identity_before_authorization(self):
        rule = self.create()
        now = instant("2026-01-01T00:10:01Z")
        queue = JobStore(self.root)
        with patch("app.v3_jobs.time.time", return_value=now.timestamp()):
            queue.enqueue(**self.plan(rule, now.isoformat()).queue_arguments())
        claimed = queue.claim("synthetic-worker", now=int(now.timestamp()), lease_seconds=5)
        self.calls.clear()
        for invalid in (
            replace(claimed, principal="user:43"),
            replace(claimed, idempotency_key="wrong"),
            replace(claimed, payload={**claimed.payload, "rule_version": 2}),
            replace(claimed, payload={**claimed.payload, "rule_version": True}),
            replace(claimed, payload={**claimed.payload, "rule_version": 1.0}),
            replace(claimed, payload={**claimed.payload, "prompt_ref": str(uuid4())}),
            replace(claimed, available_at=claimed.available_at + 1),
            replace(claimed, max_attempts=2),
        ):
            with self.subTest(job=invalid):
                self.assertFalse(matches_current_job(rule, invalid, now, authorized=self.authorized))
                self.assertEqual([], self.calls)
                self.calls.clear()
        self.assertTrue(matches_current_job(rule, claimed, now, authorized=self.authorized))
        self.assertEqual([(42, self.profile, self.prompt)], self.calls)
        self.assertFalse(matches_current_job(rule, claimed, now))
        self.assertFalse(matches_current_job(rule, claimed, now, authorized=lambda *_: False))

    def test_dispatch_reservation_reloads_rule_and_checks_current_authorization(self):
        rule = self.create()
        now = instant("2026-01-01T00:10:01Z")
        queue = JobStore(self.root)
        with patch("app.v3_jobs.time.time", return_value=now.timestamp()):
            queue.enqueue(**self.plan(rule, now.isoformat()).queue_arguments())
        claimed = queue.claim("synthetic-worker", now=int(now.timestamp()), lease_seconds=30)
        self.calls.clear()
        with patch("app.agent_schedule.datetime", wraps=datetime) as clock, \
                patch("app.v3_jobs.time.time", return_value=now.timestamp()):
            clock.now.return_value = now
            self.assertFalse(reserve_current_dispatch(self.rules, queue, claimed))
            self.assertFalse(reserve_current_dispatch(self.rules, queue, claimed, authorized=lambda *_: False))
            for invalid in (replace(claimed, principal="user:43"),
                            replace(claimed, claim_generation=0)):
                self.assertFalse(reserve_current_dispatch(self.rules, queue, invalid, authorized=self.authorized))
            self.assertEqual([], self.calls)
            self.assertTrue(reserve_current_dispatch(self.rules, queue, claimed, authorized=self.authorized))
            self.assertEqual([(42, self.profile, self.prompt)], self.calls)
            self.calls.clear()
            self.assertFalse(reserve_current_dispatch(self.rules, queue, claimed, authorized=self.authorized))
            reserved = JobStore(self.root).get(claimed.job_id)
            self.assertTrue(reserved.dispatch_reserved)
            self.assertFalse(reserve_current_dispatch(self.rules, queue, reserved, authorized=self.authorized))
            self.assertFalse(matches_current_job(rule, reserved, now, authorized=self.authorized))
            self.assertEqual([], self.calls)

    def test_dispatch_reservation_denies_paused_rule_without_private_lookup(self):
        rule = self.create()
        now = instant("2026-01-01T00:10:01Z")
        queue = JobStore(self.root)
        with patch("app.v3_jobs.time.time", return_value=now.timestamp()):
            queue.enqueue(**self.plan(rule, now.isoformat()).queue_arguments())
        claimed = queue.claim("synthetic-worker", now=int(now.timestamp()), lease_seconds=30)
        self.rules.set_enabled(rule.rule_id, rule.owner, False)
        self.calls.clear()
        with patch("app.agent_schedule.datetime", wraps=datetime) as clock, \
                patch("app.v3_jobs.time.time", return_value=now.timestamp()):
            clock.now.return_value = now
            self.assertFalse(reserve_current_dispatch(self.rules, queue, claimed, authorized=self.authorized))
        self.assertEqual([], self.calls)

    def test_dispatch_reservation_denies_slot_expired_after_preflight(self):
        rule = self.create()
        now = instant("2026-01-01T00:14:59Z")
        queue = JobStore(self.root)
        with patch("app.v3_jobs.time.time", return_value=now.timestamp()):
            queue.enqueue(**self.plan(rule, now.isoformat()).queue_arguments())
        claimed = queue.claim("synthetic-worker", now=int(now.timestamp()), lease_seconds=30)
        with patch("app.agent_schedule.datetime", wraps=datetime) as clock, \
                patch("app.v3_jobs.time.time", return_value=now.timestamp() + 1):
            clock.now.return_value = now
            self.assertFalse(reserve_current_dispatch(self.rules, queue, claimed, authorized=self.authorized))
        with queue._db() as db:
            self.assertEqual(0, db.execute("SELECT dispatch_reserved FROM v3_job WHERE job_id=?",
                                           (claimed.job_id,)).fetchone()[0])

    def test_dispatch_reservation_rejects_missing_and_stale_claim_before_private_lookup(self):
        rule = self.create()
        now = instant("2026-01-01T00:10:01Z")
        queue = JobStore(self.root)
        with patch("app.v3_jobs.time.time", return_value=now.timestamp()):
            queue.enqueue(**self.plan(rule, now.isoformat()).queue_arguments())
        claimed = queue.claim("synthetic-worker", now=int(now.timestamp()), lease_seconds=30)
        self.calls.clear()
        with patch("app.agent_schedule.datetime", wraps=datetime) as clock, \
                patch("app.v3_jobs.time.time", return_value=now.timestamp()):
            clock.now.return_value = now
            self.assertFalse(reserve_current_dispatch(
                self.rules, queue, replace(claimed, job_id=str(uuid4())), authorized=self.authorized))
            queue.claim("synthetic-worker", now=int(now.timestamp()), lease_seconds=30)
            self.assertFalse(reserve_current_dispatch(self.rules, queue, claimed, authorized=self.authorized))
        self.assertEqual([], self.calls)

    def test_dispatch_reservation_rejects_queue_from_another_instance(self):
        rule = self.create()
        now = instant("2026-01-01T00:10:01Z")
        with TemporaryDirectory() as foreign_root:
            queue = JobStore(foreign_root)
            with patch("app.v3_jobs.time.time", return_value=now.timestamp()):
                queue.enqueue(**self.plan(rule, now.isoformat()).queue_arguments())
            claimed = queue.claim("synthetic-worker", now=int(now.timestamp()), lease_seconds=30)
            self.calls.clear()
            with patch("app.agent_schedule.datetime", wraps=datetime) as clock, \
                    patch("app.v3_jobs.time.time", return_value=now.timestamp()):
                clock.now.return_value = now
                self.assertFalse(reserve_current_dispatch(self.rules, queue, claimed, authorized=self.authorized))
            self.assertEqual([], self.calls)
            with queue._db() as db:
                self.assertEqual(0, db.execute("SELECT dispatch_reserved FROM v3_job WHERE job_id=?",
                                               (claimed.job_id,)).fetchone()[0])

    def test_invalid_input_never_calls_authorizer(self):
        rule = self.create()
        bad_triggers = ({**rule.trigger, "every_minutes": True}, {**rule.trigger, "every_minutes": 0},
                        {**rule.trigger, "anchor_at": "2026-01-01T00:00:00"}, {**rule.trigger, "extra": 1},
                        {"type": "schedule", "name": JOB_KIND, "recurrence": "daily", "timezone": "../bad", "local_time": "09:00"})
        for invalid in [replace(rule, trigger=value) for value in bad_triggers] + [
            replace(rule, owner="anonymous"), replace(rule, conditions=[{"op": "eq"}]),
            replace(rule, actions=[{"type": JOB_KIND, "payload": {"profile_id": self.profile, "prompt_ref": self.prompt, "secret": "no"}}]),
        ]:
            with self.subTest(case=invalid.trigger.get("recurrence")), self.assertRaises(ValueError):
                self.plan(invalid, "2026-01-01T00:10:00Z")
        self.assertEqual([], self.calls)
