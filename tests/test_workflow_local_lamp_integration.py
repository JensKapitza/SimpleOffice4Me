"""Real SQLite queue/worker and event storage against a synthetic gateway."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from app import workflow_local_lamp as lamp
from app.fritz_lamp_config import LampProfile
from app.v3_activity import ActivityStore
from app.v3_jobs import JobStore, JobWorker


class CopyLampBridgeTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.now = datetime.now(timezone.utc)
        self.activity = ActivityStore(self.root)
        self.event = self.activity.record(
            "document.copy_completed", "alice", event_id="synthetic_copy", source="browser.document_copy"
        )
        p = LampProfile(True, 12, "fritz.fixture", "192.168.13.5", "00001 0000001-1", "dummy", "",
                        self.event.event_type, True, 120, "Europe/Berlin", "synthetic password",
                        "a" * 32, (self.now - timedelta(minutes=1)).isoformat())
        for name, value in (("available", True), ("_account", (12, 1)), ("_clock", self.now)):
            patcher = patch.object(lamp, name, return_value=value)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        self.source = Mock()
        self.source.load.return_value = p
        self.setup = patch.object(lamp, "settings", return_value=self.source)
        self.setup.start()
        self.addCleanup(self.setup.stop)

        self.router = Mock()
        self.router.open_session.return_value = "abcd000000000001"
        self.router.read_unit.return_value = {
            "UID": p.unit_uid, "unitType": "dimmableColorBulb", "isConnected": True, "isGroupUnit": False,
            "interfaces": {"onOffInterface": {"active": False, "state": "valid", "isLockedDeviceApi": False}},
        }
        for name, value in (("LampGateway", self.router), ("_SESSION", ("", "", 0.0))):
            patcher = patch.object(lamp, name, return_value=value) if name == "LampGateway" else patch.object(lamp, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.queue = JobStore(self.root)
        self.worker = JobWorker(self.queue, {lamp.KIND: lambda job: lamp.deliver(self.root, job)}, "test-worker")

    def enqueue(self):
        self._clock.return_value = self.now + timedelta(seconds=5)
        lamp.dispatch(self.root, self.event, "alice")
        self.router.open_session.assert_not_called()
        self.router.write_state.assert_not_called()

    def test_enqueue_restart_and_replay_do_not_switch_twice(self):
        self.enqueue()
        self.enqueue()
        job = self.worker.run_once()
        self.assertEqual(job.state, "succeeded", job.last_error)
        self.assertIsNone(self.worker.run_once())
        lamp.deliver(self.root, job)
        self.router.write_state.assert_called_once()
        self.assertNotIn("password", str(job.payload))

    def test_copy_switches_only_the_approved_zigbee_unit(self):
        uid = "Z0017880108AFB58C0B"
        self.source.load.return_value = replace(self.source.load.return_value, unit_uid=uid, active=False)
        self.router.read_unit.return_value.update(UID=uid, unitType="avmPlugSocket")
        self.enqueue()
        job = self.worker.run_once()
        self.assertEqual(job.state, "succeeded", job.last_error)
        self.router.write_state.assert_called_once()
        self.assertEqual(self.router.write_state.call_args.args,
                         ("/api/v0/smarthome/overview/units/" + uid, False))
        lamp.deliver(self.root, job)
        self.router.write_state.assert_called_once()

    def test_expired_copy_and_revoked_account_are_never_sent(self):
        self.enqueue()
        self._clock.return_value = self.now + timedelta(minutes=5)
        job = self.worker.run_once()
        self.assertEqual(job.last_error, "lamp_window_missed")
        self.router.open_session.assert_not_called()
        self.router.write_state.assert_not_called()

    def test_owner_revision_changes_after_queue(self):
        self.enqueue()
        self._account.return_value = (12, 2)
        job = self.worker.run_once()
        self.assertEqual(job.last_error, "lamp_denied")
        self.router.open_session.assert_not_called()
        self.router.write_state.assert_not_called()

    def test_clearing_grant_inside_gateway_read_prevents_write(self):
        self.enqueue()
        unit = self.router.read_unit.return_value
        def read(*args, **kwargs):
            self.source.load.return_value = None
            return unit
        self.router.read_unit.side_effect = read
        job = self.worker.run_once()
        self.assertEqual(job.last_error, "lamp_denied")
        self.router.write_state.assert_not_called()

    def test_status_distinguishes_expired_queue_and_hides_settings_from_other_owner(self):
        self.enqueue()
        self._clock.return_value = self.now + timedelta(minutes=5)
        self.assertIsNone(lamp.management_view(self.root, "bob", 13))
        view = lamp.management_view(self.root, "alice", 12)
        self.assertEqual([x["state"] for x in view["receipts"]], ["missed"])
        self.assertNotIn("synthetic password", str(view))
        self.assertNotIn("dummy", str(view))
        self.router.open_session.assert_not_called()

    def test_received_command_is_not_presented_as_device_confirmed(self):
        self.enqueue()
        job = self.worker.run_once()
        self.assertEqual(job.state, "succeeded", job.last_error)
        view = lamp.management_view(self.root, "alice", 12)
        self.assertEqual(view["receipts"][0]["state"], "accepted")

    def test_receipt_keeps_original_action_and_deadline_after_rule_edit(self):
        self.enqueue()
        original = self.source.load.return_value
        self.source.load.return_value = replace(original, revision="b" * 32, active=False)
        receipt, = lamp.management_view(self.root, "alice", 12)["receipts"]
        self.assertEqual(("on", "blocked", "Europe/Berlin"),
                         (receipt["action"], receipt["state"], receipt["zone"]))
        self.assertEqual(timedelta(seconds=120), datetime.fromisoformat(receipt["expires"]) -
                         datetime.fromisoformat(receipt["when"]))
        self.assertEqual("lamp_denied", self.worker.run_once().last_error)
        self.router.write_state.assert_not_called()

    def test_mutated_action_is_refused_even_under_current_revision(self):
        self.enqueue()
        self.source.load.return_value = replace(self.source.load.return_value, active=False)
        self.assertEqual("lamp_denied", self.worker.run_once().last_error)
        self.router.write_state.assert_not_called()

    def _countdown_rule(self, actual=10):
        self.source.load.return_value = replace(self.source.load.return_value, required_off_countdown=10)
        unit = {**self.router.read_unit.return_value,
                "timer": {"timerMode": "countdown", "countdown": {"mode": "turnOff", "time": actual}}}
        self.router.read_unit_configuration.return_value = unit
        return unit

    def test_countdown_requirement_rejects_mismatch_and_preserves_receipt(self):
        self._countdown_rule(actual=8)
        self.enqueue()
        result = self.worker.run_once()
        self.assertEqual("lamp_countdown_unverified", result.last_error)
        self.router.read_unit_configuration.assert_called_once()
        self.router.read_unit.assert_not_called()
        self.router.write_state.assert_not_called()
        receipt, = lamp.management_view(self.root, "alice", 12)["receipts"]
        self.assertEqual("countdown_unverified", receipt["state"])
        self.assertIsNone(self.worker.run_once())

    def test_receipt_keeps_original_countdown_after_rule_edit(self):
        self._countdown_rule()
        self.enqueue()
        original = self.source.load.return_value
        self.source.load.return_value = replace(original, revision="b" * 32, required_off_countdown=5)
        receipt, = lamp.management_view(self.root, "alice", 12)["receipts"]
        self.assertEqual(("blocked", 10), (receipt["state"], receipt["required_off_countdown"]))
        self.assertEqual("lamp_denied", self.worker.run_once().last_error)
        self.router.write_state.assert_not_called()

    def test_changed_countdown_is_refused_even_under_current_revision(self):
        self._countdown_rule()
        self.enqueue()
        self.source.load.return_value = replace(self.source.load.return_value, required_off_countdown=5)
        self.assertEqual("lamp_denied", self.worker.run_once().last_error)
        self.router.open_session.assert_not_called()
        self.router.write_state.assert_not_called()

    def test_countdown_requirement_does_not_restart_an_existing_on_state(self):
        self._countdown_rule()
        self.router.read_unit.return_value["interfaces"]["onOffInterface"]["active"] = True
        self.enqueue()
        self.assertEqual("lamp_already_on", self.worker.run_once().last_error)
        self.assertEqual("already_on", lamp.management_view(self.root, "alice", 12)["receipts"][0]["state"])
        self.router.write_state.assert_not_called()

    def test_countdown_requirement_rechecks_window_after_read(self):
        unit = self._countdown_rule()
        def slow_gateway(*args, **kwargs):
            self._clock.return_value = self.now + timedelta(seconds=130)
            return unit
        self.router.read_unit_configuration.side_effect = slow_gateway
        self.enqueue()
        self.assertEqual("lamp_window_missed", self.worker.run_once().last_error)
        self.router.read_unit.assert_not_called()
        self.router.write_state.assert_not_called()

    def test_countdown_requirement_uses_one_switch_write_for_an_off_lamp(self):
        self._countdown_rule()
        self.enqueue()
        job = self.worker.run_once()
        self.assertEqual("succeeded", job.state, job.last_error)
        lamp.deliver(self.root, job)
        self.router.read_unit_configuration.assert_called_once()
        self.router.write_state.assert_called_once()
        self.assertIs(self.router.write_state.call_args.args[1], True)

    def test_setup_check_reads_bulb_with_rule_paused_and_never_switches(self):
        current = replace(self.source.load.return_value, enabled=False)
        self.source.load.return_value = current
        self.assertEqual("ready", lamp.check_connection(self.root, "alice", 12, current.revision))
        self.router.open_session.assert_called_once()
        self.router.read_unit.assert_called_once()
        self.router.write_state.assert_not_called()
        self.assertIsNone(self.worker.run_once())

    def test_setup_check_denies_wrong_owner_and_stale_revision_without_contact(self):
        current = self.source.load.return_value
        self.assertEqual("settings_changed", lamp.check_connection(self.root, "alice", 12, "other"))
        self.assertEqual("settings_changed", lamp.check_connection(self.root, "bob", 13, current.revision))
        self.router.open_session.assert_not_called()
        self.router.read_unit.assert_not_called()

    def test_rejected_session_is_evicted_for_next_copy_without_resending_failed_switch(self):
        self.enqueue()
        from app.fritz_lamp_tls import GatewaySessionRejected
        self.router.write_state.side_effect = GatewaySessionRejected()
        first = self.worker.run_once()
        self.assertEqual(first.last_error, "lamp_unconfirmed")
        self.router.write_state.assert_called_once()
        self.router.open_session.assert_called_once()
        self.assertIsNone(self.worker.run_once())

        next_event = self.activity.record(
            "document.copy_completed", "alice", event_id="synthetic_copy_2", source="browser.document_copy"
        )
        lamp.dispatch(self.root, next_event, "alice")
        self.router.write_state.side_effect = None
        next_job = self.worker.run_once()
        self.assertEqual(next_job.state, "succeeded", next_job.last_error)
        self.assertEqual(self.router.open_session.call_count, 2)
        self.assertEqual(self.router.write_state.call_count, 2)
