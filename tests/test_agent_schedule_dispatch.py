"""One-shot dispatch reservations on the real SQLite queue; no provider calls."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from inspect import unwrap
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from flask import Flask
from jinja2 import DictLoader, Environment, select_autoescape
from werkzeug.exceptions import HTTPException

from app.v3_jobs import JobStore
from app.v3_jobs_admin import retry


class AgentDispatchReservationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = temporary.name
        self.queue = JobStore(self.root)

    def enqueue(self, *, max_attempts=1):
        with patch("app.v3_jobs.time.time", return_value=1000):
            return self.queue.enqueue("agents.recurring_request", {"rule_version": 1}, "user:42",
                                      idempotency_key="synthetic-slot", not_before=1000,
                                      max_attempts=max_attempts)

    def test_reservation_survives_restart_progress_and_blocks_manual_retry(self):
        original = self.enqueue()
        job = self.queue.claim("worker", now=1000, lease_seconds=5)
        self.assertTrue(self.queue.reserve_first_dispatch(job, now=1001))
        reopened = JobStore(self.root)
        self.assertFalse(reopened.reserve_first_dispatch(job, now=1001))
        with patch("app.v3_jobs.time.time", return_value=1002):
            progressed = reopened.update_progress(
                job.job_id, "worker", {"step": 1}, claim_generation=job.claim_generation,
            )
        self.assertFalse(reopened.reserve_first_dispatch(progressed, now=1002))
        failed = reopened.fail(original.job_id, "synthetic uncertain outcome", retryable=False, now=1003,
                               worker="worker", claim_generation=job.claim_generation)
        restarted = JobStore(self.root)
        with self.assertRaisesRegex(ValueError, "dispatch already reserved"):
            restarted.retry_failed(original.job_id, now=1004)
        self.assertEqual(failed, restarted.get(original.job_id))
        self.assertIsNone(restarted.claim("worker", now=1004))
        with restarted._db() as db:
            self.assertEqual(1, db.execute("SELECT dispatch_reserved FROM v3_job WHERE job_id=?",
                                           (original.job_id,)).fetchone()[0])

    def test_concurrent_manual_retry_only_one_transition(self):
        original = self.enqueue()
        self.queue.claim("worker", now=1000)
        self.queue.fail(original.job_id, "before dispatch", retryable=False, now=1001)
        second = JobStore(self.root)
        barrier = Barrier(2)

        def retry_once(queue):
            barrier.wait(timeout=10)
            try:
                queue.retry_failed(original.job_id, now=1002)
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            first_result = pool.submit(retry_once, self.queue)
            second_result = pool.submit(retry_once, second)
            self.assertEqual([False, True], sorted((first_result.result(), second_result.result())))
        claimed = second.claim("worker", now=1002)
        self.assertTrue(second.reserve_first_dispatch(claimed, now=1003))

    def test_admin_retry_returns_conflict_for_reserved_job_and_not_found_for_missing_job(self):
        original = self.enqueue()
        job = self.queue.claim("worker", now=1000)
        self.assertTrue(self.queue.reserve_first_dispatch(job, now=1001))
        failed = self.queue.fail(original.job_id, "synthetic uncertain outcome", retryable=False, now=1002,
                                 worker="worker", claim_generation=job.claim_generation)
        # Isolate the route body; existing login/admin wrappers are unchanged.
        with Flask(__name__).test_request_context(), \
                patch("app.v3_jobs_admin.enabled", return_value=True), \
                patch("app.v3_jobs_admin._store", return_value=self.queue):
            for identifier, code in ((original.job_id, 409), ("missing", 404)):
                with self.subTest(code=code), self.assertRaises(HTTPException) as raised:
                    unwrap(retry)(job_id=identifier)
                self.assertEqual(code, raised.exception.code)
        self.assertEqual(failed, self.queue.get(original.job_id))

    def test_admin_view_blocks_reserved_restart_but_retains_normal_retry(self):
        original = self.enqueue()
        claimed = self.queue.claim("worker", now=1000, lease_seconds=5)
        self.assertTrue(self.queue.reserve_first_dispatch(claimed, now=1001))
        self.assertIsNone(self.queue.claim("other", now=1005))
        normal = self.queue.enqueue("test", {}, "user:42", idempotency_key="normal")
        self.queue.claim("worker", now=1006)
        self.queue.fail(normal.job_id, "before dispatch", retryable=False, now=1007)
        jobs = JobStore(self.root).list()
        template = (Path(__file__).resolve().parents[1] / "templates/admin/v3_jobs.html").read_text(
            encoding="utf-8",
        )
        env = Environment(loader=DictLoader({
            "admin/v3_jobs.html": template,
            "layout.html": "{% block header %}{% endblock %}{% block body %}{% endblock %}",
            "documents/nav.html": "",
        }), autoescape=select_autoescape(("html",)))
        for language, label in (("en", "Dispatch reserved; restart blocked."),
                                ("de", "Ausführung reserviert; Neustart gesperrt.")):
            with self.subTest(language=language):
                html = env.get_template("admin/v3_jobs.html").render(
                    g={"language": language}, enabled=True, jobs=jobs, metrics=self.queue.metrics(),
                    url_for=lambda endpoint, **kwargs: "/" + endpoint + "/" + kwargs.get("job_id", ""),
                    csrf_token=lambda: "synthetic-token",
                )
                self.assertIn(label, html)
                self.assertNotIn("/v3_jobs_admin.retry/" + original.job_id, html)
                self.assertIn("/v3_jobs_admin.retry/" + normal.job_id, html)
                self.assertEqual(1, html.count('name="_csrf_token"'))

    def test_database_lease_and_identity_are_checked(self):
        queued = self.enqueue()
        self.assertFalse(self.queue.reserve_first_dispatch(queued, now=1000))
        job = self.queue.claim("worker", now=1000, lease_seconds=5)
        for invalid in (replace(job, kind="other"), replace(job, principal="user:43"),
                        replace(job, idempotency_key="other"), replace(job, payload={"rule_version": True}),
                        replace(job, available_at=1001), replace(job, lease_owner="other"),
                        replace(job, lease_owner=""), replace(job, lease_until=1006),
                        replace(job, started_at=999), replace(job, attempt=2), replace(job, max_attempts=2)):
            with self.subTest(job=invalid):
                self.assertFalse(self.queue.reserve_first_dispatch(invalid, now=1001))
        self.assertFalse(self.queue.reserve_first_dispatch(job, now=999))
        self.assertFalse(self.queue.reserve_first_dispatch(job, now=1005))
        reclaimed = self.queue.claim("replacement", now=1005)
        self.assertEqual(2, reclaimed.attempt)
        self.assertFalse(self.queue.reserve_first_dispatch(reclaimed, now=1006))
        self.assertFalse(self.queue.reserve_first_dispatch(job, now=1001))

    def test_two_connections_can_reserve_only_once(self):
        self.enqueue()
        job = self.queue.claim("worker", now=1000, lease_seconds=5)
        second = JobStore(self.root)
        barrier = Barrier(2)

        def reserve(queue):
            barrier.wait(timeout=10)
            return queue.reserve_first_dispatch(job, now=1001)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first_result = pool.submit(reserve, self.queue)
            second_result = pool.submit(reserve, second)
            self.assertEqual([False, True], sorted((first_result.result(), second_result.result())))
        self.assertFalse(second.reserve_first_dispatch(job, now=1002))

    def test_legacy_queue_migration_preserves_existing_job(self):
        original = self.enqueue()
        # Reconstruct the prior schema using the actual queue database.
        with self.queue._db() as db:
            db.execute("ALTER TABLE v3_job DROP COLUMN dispatch_reserved")
            db.execute("ALTER TABLE v3_job DROP COLUMN claim_generation")
        reopened = JobStore(self.root)
        self.assertEqual(original, reopened.get(original.job_id))
        claimed = reopened.claim("worker", now=1000)
        self.assertTrue(reopened.reserve_first_dispatch(claimed, now=1001))
        self.assertFalse(JobStore(self.root).reserve_first_dispatch(claimed, now=1001))

    def test_stale_claim_after_same_second_manual_retry_cannot_reserve(self):
        original = self.enqueue()
        first = self.queue.claim("worker", now=1000, lease_seconds=5)
        self.queue.fail(original.job_id, "synthetic failure before dispatch", retryable=False, now=1000)
        self.queue.retry_failed(original.job_id, now=1000)
        reopened = JobStore(self.root)
        second = reopened.claim("worker", now=1000, lease_seconds=5)
        self.assertEqual((first.attempt, first.available_at, first.started_at, first.lease_until),
                         (second.attempt, second.available_at, second.started_at, second.lease_until))
        self.assertFalse(reopened.reserve_first_dispatch(first, now=1001))
        self.assertFalse(reopened.reserve_first_dispatch(replace(second, claim_generation=True), now=1001))
        self.assertGreater(second.claim_generation, first.claim_generation)
        self.assertTrue(reopened.reserve_first_dispatch(second, now=1001))
        self.assertFalse(reopened.reserve_first_dispatch(second, now=1001))

    def test_legacy_running_claim_requires_fresh_generation(self):
        self.enqueue()
        legacy = self.queue.claim("worker", now=1000, lease_seconds=5)
        with self.queue._db() as db:
            db.execute("ALTER TABLE v3_job DROP COLUMN claim_generation")
        reopened = JobStore(self.root)
        current = reopened.get(legacy.job_id)
        self.assertEqual(0, current.claim_generation)
        self.assertFalse(reopened.reserve_first_dispatch(current, now=1001))
        self.assertFalse(reopened.reserve_first_dispatch(legacy, now=1001))

    def test_exclusive_deadline_uses_clock_after_lock_and_preserves_marker(self):
        self.enqueue()
        job = self.queue.claim("worker", now=1000, lease_seconds=30)
        for expiry in (True, 1005.0, "1005", -1, 1 << 63):
            with self.subTest(expiry=expiry):
                self.assertFalse(self.queue.reserve_first_dispatch(job, now=1004, expires_at=expiry))
        with patch("app.v3_jobs.time.time", return_value=1005):
            self.assertFalse(self.queue.reserve_first_dispatch(job, expires_at=1005))
        self.assertFalse(self.queue.reserve_first_dispatch(job, now=1006, expires_at=1005))
        self.assertTrue(self.queue.reserve_first_dispatch(job, now=1004, expires_at=1005))
        self.assertFalse(self.queue.reserve_first_dispatch(job, now=1004, expires_at=1005))

    def test_retryable_job_is_not_eligible(self):
        self.enqueue(max_attempts=2)
        job = self.queue.claim("worker", now=1000)
        self.assertFalse(self.queue.reserve_first_dispatch(job, now=1001))
