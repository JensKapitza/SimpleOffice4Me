"""Exercise delayed copy notices through the real copy route and persisted worker."""
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from app import app
from app.db import get_db
from app.document_store import DocumentStore
from app.settings_store import SettingsStore
from app.v3_automation import AutomationStore
from app.v3_automation_timing import utc_instant
from app.v3_copy_notices import NOTICE_JOB_KIND
from app.v3_jobs import JobStore, JobWorker, default_handlers
from tests.http_api_fixture import PublicHttpTestCase


class DelayedCopyNoticeTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.root = Path(app.config["DOCUMENT_ROOT"])
        store = DocumentStore(self.root)
        self.original = store.import_upload(BytesIO(b"synthetic"), "sample.txt", "owner")
        (self.root / "copies").mkdir()
        self.settings = SettingsStore(self.root)
        self.settings.save({"v3": {"v3.activity": True, "v3.automation": True, "v3.jobs": True}}, "owner")
        self.csrf = self._csrf_headers(self.client)

    def _queue(self):
        response = self.client.post("/automation-v3/copy-notice", data={"delay": "30"}, headers=self.csrf)
        self.assertEqual(302, response.status_code)
        copy = self.client.post(
            f"/documents/{self.original['document_id']}/copy",
            data={"destination_folder": "copies"}, headers=self.csrf,
        )
        self.assertEqual(302, copy.status_code)
        self.assertEqual(b"synthetic", (self.root / "copies" / "sample.txt").read_bytes())
        job, = JobStore(self.root).list(kind=NOTICE_JOB_KIND)
        self.assertEqual("queued", job.state)
        return job

    def _advance(self, at, worker_id="fresh-worker"):
        queue = JobStore(self.root)
        worker = JobWorker(queue, default_handlers(self.root, queue, worker_id), worker_id)
        with (patch("app.v3_jobs.time.time", return_value=at.timestamp()),
              patch("app.v3_copy_notices._now", return_value=at)):
            return worker.run_once()

    def _feed(self):
        return self.client.get("/automation-v3/copy-notices").get_json()["notices"]

    def test_notice_appears_once_after_worker_restart_and_not_before_due(self):
        job = self._queue()
        due = utc_instant(job.payload["window"]["not_before"])
        self.assertIsNone(self._advance(due - timedelta(seconds=2)))
        self.assertEqual([], self._feed())
        completed = self._advance(due + timedelta(seconds=2))
        self.assertEqual("succeeded", completed.state)
        notice, = self._feed()
        self.assertEqual("browser", notice["kind"])
        self.assertIsNone(self._advance(due + timedelta(seconds=8), "another-worker"))
        self.assertEqual([notice], self._feed())

    def test_overdue_job_records_missed_window_and_does_not_emit_notice(self):
        job = self._queue()
        expires = utc_instant(job.payload["window"]["expires_at"])
        self.assertEqual("succeeded", self._advance(expires + timedelta(seconds=2)).state)
        self.assertEqual([], self._feed())
        self.assertIn("window_missed", [item["status"] for item in AutomationStore(self.root).logs("owner")])

    def test_rule_disabled_after_enqueue_cannot_deliver(self):
        job = self._queue()
        rule_id = job.payload["rule_id"]
        self.client.post(f"/automation-v3/{rule_id}/toggle", headers=self.csrf)
        due = utc_instant(job.payload["window"]["not_before"])
        self.assertEqual("failed", self._advance(due + timedelta(seconds=2)).state)
        self.assertEqual([], self._feed())

    def test_account_version_changed_after_enqueue_cannot_deliver(self):
        job = self._queue()
        with app.app_context():
            db = get_db()
            db.execute("UPDATE user SET auth_version=auth_version+1 WHERE username=?", ("owner",))
            db.commit()
        due = utc_instant(job.payload["window"]["not_before"])
        self.assertEqual("failed", self._advance(due + timedelta(seconds=2)).state)
        with app.app_context():
            db = get_db()
            db.execute("UPDATE user SET auth_version=auth_version-1 WHERE username=?", ("owner",))
            db.commit()
        self.assertEqual([], self._feed())

    def test_active_rule_timing_can_be_changed_without_toggling_and_old_job_is_discarded(self):
        old_job = self._queue()
        store = AutomationStore(self.root)
        rule = store.get(old_job.payload["rule_id"], "owner")
        url = f"/automation-v3/copy-notice/{rule.rule_id}/timing"
        page = self.client.get("/automation-v3").get_data(as_text=True)
        self.assertIn(f'action="{url}"', page)
        reply = self.client.post(url, data={"delay": "300", "version": rule.version}, headers=self.csrf)
        self.assertEqual(303, reply.status_code)
        updated = store.get(rule.rule_id, "owner")
        self.assertTrue(updated.enabled)
        self.assertEqual(rule.version + 1, updated.version)
        self.assertEqual(300, updated.actions[0]["timing"]["delay_seconds"])

        self.assertEqual(409, self.client.post(
            url, data={"delay": "0", "version": rule.version}, headers=self.csrf,
        ).status_code)
        self.assertEqual(303, self.client.post(
            url, data={"delay": "300", "version": updated.version}, headers=self.csrf,
        ).status_code)
        self.assertEqual(updated.version, store.get(rule.rule_id, "owner").version)

        (self.root / "other-copies").mkdir()
        copy = self.client.post(f"/documents/{self.original['document_id']}/copy",
                                data={"destination_folder": "other-copies"}, headers=self.csrf)
        self.assertEqual(302, copy.status_code)
        old_due = utc_instant(old_job.payload["window"]["not_before"])
        self.assertEqual("failed", self._advance(old_due + timedelta(seconds=2)).state)
        self.assertEqual([], self._feed())
        queued, = [job for job in JobStore(self.root).list(kind=NOTICE_JOB_KIND) if job.state == "queued"]
        due = utc_instant(queued.payload["window"]["not_before"])
        happened = utc_instant(queued.payload["window"]["requested_at"])
        self.assertEqual(timedelta(seconds=300), due - happened)
        self.assertEqual("succeeded", self._advance(due + timedelta(seconds=2)).state)
        self.assertEqual(1, len(self._feed()))

    def test_other_account_cannot_edit_the_active_notice_preset(self):
        job = self._queue()
        store = AutomationStore(self.root)
        rule = store.get(job.payload["rule_id"], "owner")
        from app.password_security import hash_password

        other = app.test_client()
        with app.app_context():
            db = get_db()
            db.execute("INSERT INTO user(username,password,is_admin) VALUES (?,?,0)",
                       ("unrelated-fixture", hash_password("unrelated-fixture-password")))
            db.commit()
        self.assertIn(other.post("/auth/login", data={
            "username": "unrelated-fixture", "password": "unrelated-fixture-password",
        }, headers=self._csrf_headers(other, "/auth/login")).status_code, {302, 303})
        response = other.post(
            f"/automation-v3/copy-notice/{rule.rule_id}/timing",
            data={"delay": "300", "version": rule.version}, headers=self._csrf_headers(other),
        )
        self.assertEqual(404, response.status_code)
        self.assertEqual(rule.version, store.get(rule.rule_id, "owner").version)

    def test_timer_requires_jobs_enabled_and_accepts_only_supported_values(self):
        route = "/automation-v3/copy-notice"
        self.assertEqual(400, self.client.post(route, data={"delay": "31"}, headers=self.csrf).status_code)
        self.settings.save({"v3": {"v3.activity": True, "v3.automation": True, "v3.jobs": False}}, "owner")
        self.assertEqual(409, self.client.post(route, data={"delay": "30"}, headers=self.csrf).status_code)
        self.assertEqual([], AutomationStore(self.root).list("owner"))
