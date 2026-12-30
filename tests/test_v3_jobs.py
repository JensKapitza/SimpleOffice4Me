from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
import sqlite3
import tempfile
import unittest
from uuid import UUID
from pathlib import Path
from unittest.mock import patch

from app.v3_jobs import JobStore, JobWorker, RetryableJobError, default_handlers


class V3JobTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.store=JobStore(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def test_enqueue_is_idempotent(self):
        first=self.store.enqueue("test",{"x":1},"alice",idempotency_key="same")
        second=self.store.enqueue("test",{"x":2},"alice",idempotency_key="same")
        self.assertEqual(first.job_id,second.job_id)
        self.assertEqual({"x":1},second.payload)
        self.assertEqual(0,first.available_at)

    def test_idempotency_collision_does_not_return_another_principals_job(self):
        kind = "agents.recurring_request"
        original = self.store.enqueue(kind, {"prompt_ref": "synthetic-private"}, "user:42",
                                      idempotency_key="same")
        reopened = JobStore(self.root)
        with self.assertRaisesRegex(ValueError, "job idempotency key conflict"):
            reopened.enqueue(kind, {}, "user:43", idempotency_key="same")
        self.assertEqual(original, reopened.enqueue(kind, {}, "user:42", idempotency_key="same"))
        self.assertEqual(original, reopened.get(original.job_id))
        self.assertEqual(1, len(reopened.list()))

    def test_idempotency_collision_rejects_different_kind(self):
        original = self.store.enqueue("agents.recurring_request", {}, "user:42", idempotency_key="same")
        with self.assertRaisesRegex(ValueError, "job idempotency key conflict"):
            self.store.enqueue("documents.smart_folder_batch", {}, "user:42", idempotency_key="same")
        self.assertEqual(original, self.store.get(original.job_id))
        self.assertEqual(1, len(self.store.list()))

    def test_concurrent_idempotency_collision_never_returns_foreign_job(self):
        second = JobStore(self.root)
        barrier = Barrier(2)

        def enqueue(store, owner):
            barrier.wait(timeout=10)
            try:
                return store.enqueue("agents.recurring_request", {"owner": owner}, owner,
                                     idempotency_key="race")
            except ValueError as exc:
                self.assertEqual("job idempotency key conflict", str(exc))
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(enqueue, self.store, "user:42")
            other = pool.submit(enqueue, second, "user:43")
            results = [first.result(), other.result()]
        self.assertEqual(1, sum(job is not None for job in results))
        winner = next(job for job in results if job is not None)
        self.assertEqual(winner.principal, winner.payload["owner"])
        self.assertEqual([winner], second.list())

    def test_recent_jobs_preserve_latest_insert_at_the_same_second(self):
        kind = "workflow.peer_notice"
        identifiers = [UUID(int=value) for value in (30, 20, 10, 5, 1)]
        with patch("app.v3_jobs.time") as clock, patch("app.v3_jobs.uuid") as uuid:
            clock.time.return_value = 1_800_000_000
            uuid.uuid4.side_effect = identifiers
            oldest = self.store.enqueue(kind, {}, "alice", idempotency_key="oldest")
            second = self.store.enqueue(kind, {}, "alice", idempotency_key="middle")
            newest = self.store.enqueue(kind, {}, "alice", idempotency_key="newest")
            self.store.enqueue(kind, {}, "bob", idempotency_key="other-owner")
            self.store.enqueue("different.kind", {}, "alice", idempotency_key="other-kind")

        self.assertEqual([newest.job_id, second.job_id], [
            job.job_id for job in self.store.recent_for_principal("alice", kind, limit=2)
        ])
        self.store.cancel(oldest.job_id, now=1_800_000_001)
        reopened = JobStore(self.root)
        self.assertEqual([oldest.job_id, newest.job_id], [
            job.job_id for job in reopened.recent_for_principal("alice", kind, limit=2)
        ])

    def test_cancel_cannot_overwrite_concurrent_claim(self):
        job = self.store.enqueue("agents.recurring_request", {}, "user:42",
                                 idempotency_key="cancel-claim")
        other = JobStore(self.root)
        terminal = self.store._terminal
        claimed = []

        def compete(*args, **kwargs):
            claimed.append(other.claim("worker", now=100))
            return terminal(*args, **kwargs)

        with patch.object(self.store, "_terminal", side_effect=compete):
            with self.assertRaisesRegex(ValueError, "running jobs require cooperative cancellation"):
                self.store.cancel(job.job_id, now=101)
        self.assertEqual(claimed[0], other.get(job.job_id))
        self.assertEqual("running", claimed[0].state)

    def test_cancel_preserves_concurrent_terminal_result(self):
        job = self.store.enqueue("agents.recurring_request", {}, "user:42",
                                 idempotency_key="cancel-completion")
        other = JobStore(self.root)
        terminal = self.store._terminal
        finished = []

        def compete(*args, **kwargs):
            claimed = other.claim("worker", now=100)
            finished.append(other.fail(job.job_id, "synthetic failure", retryable=False, now=101,
                                       worker="worker", claim_generation=claimed.claim_generation))
            return terminal(*args, **kwargs)

        with patch.object(self.store, "_terminal", side_effect=compete):
            result = self.store.cancel(job.job_id, now=102)
        self.assertEqual(finished[0], result)
        self.assertEqual(result, other.get(job.job_id))

    def test_cancel_queued_is_idempotent_and_missing_is_rejected(self):
        job = self.store.enqueue("agents.recurring_request", {}, "user:42",
                                 idempotency_key="cancel-queued")
        cancelled = self.store.cancel(job.job_id, now=100)
        self.assertEqual("cancelled", cancelled.state)
        self.assertEqual(cancelled, self.store.cancel(job.job_id, now=101))
        self.assertIsNone(self.store.claim("worker", now=102))
        with self.assertRaises(LookupError):
            self.store.cancel("missing", now=103)

    def test_expired_running_lease_is_recovered(self):
        job=self.store.enqueue("test",{},"alice",idempotency_key="recover")
        claimed=self.store.claim("dead",lease_seconds=5,now=100)
        self.assertEqual(job.job_id,claimed.job_id)
        recovered=self.store.claim("new",lease_seconds=5,now=106)
        self.assertEqual(job.job_id,recovered.job_id)
        self.assertEqual(2,recovered.attempt)

    def test_reserved_dispatch_is_not_reclaimed_and_expiry_records_unknown_outcome(self):
        job = self.store.enqueue("test", {}, "alice", idempotency_key="reserved", max_attempts=1)
        claimed = self.store.claim("worker", now=100, lease_seconds=5)
        self.assertTrue(self.store.reserve_first_dispatch(claimed, now=101))
        self.assertIsNone(self.store.claim("worker", now=104))
        self.assertIsNone(self.store.claim("other", now=104))
        self.assertEqual(replace(claimed, dispatch_reserved=True), self.store.get(job.job_id))

        next_job = self.store.enqueue("test", {}, "alice", idempotency_key="next")
        reopened = JobStore(self.root)
        self.assertEqual(next_job.job_id, reopened.claim("other", now=105).job_id)
        expired = reopened.get(job.job_id)
        self.assertEqual("failed", expired.state)
        self.assertTrue(expired.dispatch_reserved)
        self.assertEqual(1, expired.attempt)
        self.assertEqual(105, expired.finished_at)
        self.assertIn("dispatch outcome unknown", expired.last_error)
        self.assertEqual(expired, self.store.succeed(job.job_id, now=106))
        self.assertEqual(expired, self.store.fail(job.job_id, "late failure", retryable=True, now=107))
        with self.assertRaisesRegex(ValueError, "dispatch already reserved"):
            reopened.retry_failed(job.job_id, now=108)

    def test_reserved_progress_requires_current_generation_and_live_lease(self):
        job = self.store.enqueue("test", {}, "alice", idempotency_key="reserved-progress", max_attempts=1)
        claimed = self.store.claim("worker", now=100, lease_seconds=5)
        self.assertTrue(self.store.reserve_first_dispatch(claimed, now=101))
        with patch("app.v3_jobs.time.time", return_value=104):
            for options in ({}, {"claim_generation": claimed.claim_generation + 1},
                            {"claim_generation": True}, {"claim_generation": 1 << 63}):
                with self.subTest(options=options), self.assertRaises(ValueError):
                    self.store.update_progress(job.job_id, "worker", {"completed": 1}, **options)
                self.assertEqual(replace(claimed, dispatch_reserved=True), self.store.get(job.job_id))
            with self.assertRaisesRegex(ValueError, "active worker lease"):
                self.store.update_progress(job.job_id, "other", {}, claim_generation=claimed.claim_generation)
            updated = self.store.update_progress(
                job.job_id, "worker", {"completed": 1}, lease_seconds=10,
                claim_generation=claimed.claim_generation,
            )
        self.assertEqual(114, updated.lease_until)
        self.assertEqual({"completed": 1}, updated.progress)
        with patch("app.v3_jobs.time.time", return_value=114):
            with self.assertRaisesRegex(ValueError, "active worker lease"):
                self.store.update_progress(job.job_id, "worker", {"completed": 2},
                                           claim_generation=claimed.claim_generation)
        self.assertEqual(updated, self.store.get(job.job_id))
        self.assertIsNone(self.store.claim("other", now=114))
        self.assertIn("dispatch outcome unknown", self.store.get(job.job_id).last_error)

    def test_explicit_progress_generation_fences_reclaimed_non_reserved_job(self):
        job = self.store.enqueue("test", {}, "alice", idempotency_key="progress-generation")
        first = self.store.claim("worker", now=100, lease_seconds=5)
        second = self.store.claim("worker", now=100, lease_seconds=5)
        with patch("app.v3_jobs.time.time", return_value=101):
            with self.assertRaisesRegex(ValueError, "active worker lease"):
                self.store.update_progress(job.job_id, "worker", {},
                                           claim_generation=first.claim_generation)
            self.assertEqual(second, self.store.get(job.job_id))
            updated = self.store.update_progress(job.job_id, "worker", {"completed": 1},
                                                 claim_generation=second.claim_generation)
        self.assertEqual({"completed": 1}, updated.progress)

    def test_explicit_completion_generation_fences_reclaimed_non_reserved_job(self):
        job = self.store.enqueue("test", {}, "alice", idempotency_key="terminal-generation")
        first = self.store.claim("worker", now=100, lease_seconds=5)
        second = self.store.claim("worker", now=100, lease_seconds=5)
        for options in ({"worker": "worker", "claim_generation": first.claim_generation},
                        {"worker": "other", "claim_generation": second.claim_generation},
                        {"worker": "worker", "claim_generation": True},
                        {"worker": "worker"}):
            with self.subTest(options=options):
                with self.assertRaisesRegex(ValueError, "active worker lease"):
                    self.store.succeed(job.job_id, now=104, **options)
                with self.assertRaisesRegex(ValueError, "active worker lease"):
                    self.store.fail(job.job_id, "stale", retryable=True, now=104, **options)
                self.assertEqual(second, self.store.get(job.job_id))
        valid = {"worker": "worker", "claim_generation": second.claim_generation}
        scheduled = self.store.fail(job.job_id, "temporary", retryable=True, now=104, **valid)
        self.assertEqual("retry_scheduled", scheduled.state)
        with self.assertRaisesRegex(ValueError, "active worker lease"):
            self.store.succeed(job.job_id, now=104, **valid)
        self.assertEqual(scheduled, self.store.get(job.job_id))

    def test_explicit_completion_lease_expiry_and_legacy_compatibility(self):
        job = self.store.enqueue("test", {}, "alice", idempotency_key="terminal-expiry")
        claimed = self.store.claim("worker", now=100, lease_seconds=5)
        valid = {"worker": "worker", "claim_generation": claimed.claim_generation}
        with self.assertRaisesRegex(ValueError, "active worker lease"):
            self.store.succeed(job.job_id, now=105, **valid)
        with self.assertRaisesRegex(ValueError, "active worker lease"):
            self.store.fail(job.job_id, "expired", retryable=True, now=105, **valid)
        self.assertEqual(claimed, self.store.get(job.job_id))
        replacement = self.store.claim("other", now=105, lease_seconds=5)
        done = self.store.succeed(job.job_id, now=106, worker="other",
                                  claim_generation=replacement.claim_generation)
        self.assertEqual("succeeded", done.state)
        with self.assertRaisesRegex(ValueError, "active worker lease"):
            self.store.fail(job.job_id, "late", retryable=True, now=107, **valid)
        self.assertEqual(done, self.store.get(job.job_id))
        legacy = self.store.enqueue("test", {}, "alice", idempotency_key="legacy-terminal")
        self.assertEqual("succeeded", self.store.succeed(legacy.job_id, now=108).state)

    def test_worker_lost_claim_does_not_finish_replacement(self):
        job = self.store.enqueue("test", {}, "alice", idempotency_key="worker-race")
        replacements = []

        def handler(claimed):
            self.assertEqual(job.job_id, claimed.job_id)
            replacements.append(self.store.claim("replacement", now=105, lease_seconds=5))
            clock.return_value = 106

        with patch("app.v3_jobs.time.time", return_value=100) as clock:
            result = JobWorker(self.store, {"test": handler}, "worker", lease_seconds=5).run_once()
        self.assertEqual(replacements[0], result)
        self.assertEqual("running", result.state)
        self.assertEqual("replacement", result.lease_owner)
        self.assertEqual(result, self.store.get(job.job_id))

    def test_reserved_dispatch_can_complete_before_recovery(self):
        job = self.store.enqueue("test", {}, "alice", idempotency_key="complete", max_attempts=1)
        claimed = self.store.claim("worker", now=100, lease_seconds=5)
        self.assertTrue(self.store.reserve_first_dispatch(claimed, now=101))
        succeeded = self.store.succeed(job.job_id, now=102, worker="worker",
                                       claim_generation=claimed.claim_generation)
        self.assertEqual("succeeded", succeeded.state)
        self.assertEqual(succeeded, self.store.fail(job.job_id, "late failure", retryable=False, now=103))
        self.assertIsNone(self.store.claim("other", now=105))

    def test_reserved_completion_requires_current_generation_and_live_lease(self):
        job = self.store.enqueue("test", {}, "alice", idempotency_key="terminal-fence", max_attempts=1)
        claimed = self.store.claim("worker", now=100, lease_seconds=5)
        self.assertTrue(self.store.reserve_first_dispatch(claimed, now=101))
        valid = {"worker": "worker", "claim_generation": claimed.claim_generation}
        for options in ({}, {"worker": "other", "claim_generation": claimed.claim_generation},
                        {"worker": "worker", "claim_generation": True},
                        {"worker": "worker", "claim_generation": claimed.claim_generation + 1}):
            with self.subTest(options=options):
                with self.assertRaises(ValueError):
                    self.store.succeed(job.job_id, now=104, **options)
                with self.assertRaises(ValueError):
                    self.store.fail(job.job_id, "stale", retryable=True, now=104, **options)
                self.assertEqual(replace(claimed, dispatch_reserved=True), self.store.get(job.job_id))
        with patch("app.v3_jobs.time.time", return_value=105):
            with self.assertRaisesRegex(ValueError, "active worker lease"):
                self.store.succeed(job.job_id, **valid)
            with self.assertRaisesRegex(ValueError, "active worker lease"):
                self.store.fail(job.job_id, "expired", retryable=True, **valid)
        self.assertEqual(replace(claimed, dispatch_reserved=True), self.store.get(job.job_id))
        self.assertIsNone(self.store.claim("replacement", now=105))
        expired = self.store.get(job.job_id)
        self.assertIn("dispatch outcome unknown", expired.last_error)
        self.assertEqual(expired, self.store.succeed(job.job_id, now=106, **valid))

    def test_worker_passes_current_claim_for_reserved_results(self):
        for outcome in ("succeeded", "failed", "expired"):
            with self.subTest(outcome=outcome), patch("app.v3_jobs.time.time", return_value=100) as clock:
                job = self.store.enqueue("test", {}, "alice", idempotency_key=outcome, max_attempts=1)

                def handler(claimed):
                    self.assertTrue(self.store.reserve_first_dispatch(claimed, now=101))
                    clock.return_value = 105 if outcome == "expired" else 104
                    if outcome == "failed":
                        raise RetryableJobError("unknown provider outcome")

                worker = JobWorker(self.store, {"test": handler}, "worker", lease_seconds=5)
                result = worker.run_once()
                self.assertEqual(job.job_id, result.job_id)
                if outcome == "expired":
                    self.assertEqual("running", result.state)
                    self.assertIsNone(worker.run_once())
                    result = self.store.get(job.job_id)
                    self.assertIn("dispatch outcome unknown", result.last_error)
                self.assertEqual("failed" if outcome == "expired" else outcome, result.state)
                self.assertIsNone(self.store.claim("replacement", now=106))

    def test_retry_backoff_and_terminal_failure(self):
        self.store.enqueue("test",{},"alice",idempotency_key="retry",max_attempts=2)
        first=self.store.claim("w",now=100)
        retry=self.store.fail(first.job_id,"temporary detail",retryable=True,now=100)
        self.assertEqual("retry_scheduled",retry.state)
        self.assertIsNone(self.store.claim("w2",now=104))
        second=self.store.claim("w2",now=retry.available_at)
        failed=self.store.fail(second.job_id,"still broken",retryable=True,now=retry.available_at)
        self.assertEqual("failed",failed.state)

    def test_broken_job_does_not_block_next_job(self):
        self.store.enqueue("bad",{},"alice",idempotency_key="1",priority=10,max_attempts=1)
        self.store.enqueue("good",{},"alice",idempotency_key="2")
        seen=[]
        worker=JobWorker(self.store,{"bad":lambda job: (_ for _ in ()).throw(RuntimeError("private")),"good":lambda job: seen.append(job.job_id)},"worker")
        self.assertEqual("failed",worker.run_once().state)
        self.assertEqual("succeeded",worker.run_once().state)
        self.assertEqual(1,len(seen))

    def test_retryable_handler_is_scheduled(self):
        self.store.enqueue("retry",{},"alice",idempotency_key="3")
        worker=JobWorker(self.store,{"retry":lambda job: (_ for _ in ()).throw(RetryableJobError("later"))},"worker")
        self.assertEqual("retry_scheduled",worker.run_once().state)

    def test_metrics_are_bounded_summary(self):
        self.store.enqueue("a",{},"alice",idempotency_key="4")
        metrics=self.store.metrics()
        self.assertEqual(1,metrics["queued"])

    def test_progress_requires_active_worker_lease_and_registers_batch_handler(self):
        job = self.store.enqueue("documents.smart_folder_batch", {}, "alice", idempotency_key="progress")
        claimed = self.store.claim("worker-progress")
        self.assertEqual(job.job_id, claimed.job_id)

        updated = self.store.update_progress(
            job.job_id,
            "worker-progress",
            {"completed": 2, "total": 5, "action": "preview"},
        )

        self.assertEqual(2, updated.progress["completed"])
        self.assertEqual(5, updated.progress["total"])
        with self.assertRaisesRegex(ValueError, "active worker lease"):
            self.store.update_progress(job.job_id, "other-worker", {"completed": 3, "total": 5})
        handlers = default_handlers(self.root, self.store, "worker-progress")
        self.assertIn("documents.smart_folder_batch", handlers)

    def test_batch_queue_limits_active_and_recent_jobs(self):
        options = {
            "max_open_per_principal": 1,
            "max_open_total": 1,
            "max_created_per_principal_window": 1,
            "max_created_total_window": 1,
        }
        first = self.store.enqueue(
            "documents.smart_folder_batch", {}, "alice",
            idempotency_key="batch-1", **options,
        )
        replay = self.store.enqueue(
            "documents.smart_folder_batch", {}, "alice",
            idempotency_key="batch-1", **options,
        )
        self.assertEqual(first.job_id, replay.job_id)
        with self.assertRaisesRegex(ValueError, "capacity"):
            self.store.enqueue(
                "documents.smart_folder_batch", {}, "alice",
                idempotency_key="batch-2", **options,
            )
        self.store.succeed(first.job_id)
        with self.assertRaisesRegex(ValueError, "rate limit"):
            self.store.enqueue(
                "documents.smart_folder_batch", {}, "alice",
                idempotency_key="batch-3", **options,
            )

    def test_progress_column_migrates_existing_job_database(self):
        root = self.root / "legacy"
        database = root / ".simpleoffice-meta" / "v3-jobs.sqlite3"
        database.parent.mkdir(parents=True)
        with sqlite3.connect(database) as db:
            db.execute(
                """CREATE TABLE v3_job(
                    job_id TEXT PRIMARY KEY,kind TEXT NOT NULL,state TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE,principal TEXT NOT NULL,
                    payload_json TEXT NOT NULL,priority INTEGER NOT NULL DEFAULT 0,
                    attempt INTEGER NOT NULL DEFAULT 0,max_attempts INTEGER NOT NULL DEFAULT 3,
                    available_at INTEGER NOT NULL,lease_owner TEXT NOT NULL DEFAULT '',
                    lease_until INTEGER NOT NULL DEFAULT 0,created_at INTEGER NOT NULL,
                    started_at INTEGER NOT NULL DEFAULT 0,finished_at INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL,last_error TEXT NOT NULL DEFAULT '')"""
            )
            db.execute(
                """INSERT INTO v3_job(job_id,kind,state,idempotency_key,principal,payload_json,
                   available_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)""",
                ("legacy-job", "test", "queued", "legacy-key", "alice", "{}", 0, 1, 1),
            )

        migrated = JobStore(root).get("legacy-job")

        self.assertIsNotNone(migrated)
        self.assertEqual({}, migrated.progress)


    def test_new_worker_instance_recovers_expired_process_lease(self):
        job=self.store.enqueue("test",{"payload":"kept"},"alice",idempotency_key="process-restart")
        abandoned=self.store.claim("worker-before-crash",lease_seconds=5,now=100)
        self.assertEqual(job.job_id,abandoned.job_id)
        self.assertEqual("running",abandoned.state)

        seen=[]
        replacement=JobWorker(
            JobStore(self.root),
            {"test":lambda current: seen.append((current.job_id,current.payload))},
            "worker-after-restart",
        )
        with patch("app.v3_jobs.time.time", return_value=104):
            self.assertIsNone(replacement.run_once())
        with patch("app.v3_jobs.time.time", return_value=106):
            recovered=replacement.run_once()
        self.assertEqual("succeeded",recovered.state)
        self.assertEqual(2,recovered.attempt)
        self.assertEqual([(job.job_id,{"payload":"kept"})],seen)


if __name__=="__main__":
    unittest.main()
