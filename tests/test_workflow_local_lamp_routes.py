"""Real Flask authenticated lamp setup against a synthetic adapter."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from app import app
from app.settings_store import SettingsStore
from app.v3_jobs import JobStore
from app.workflow_local_lamp import settings
from tests.http_api_fixture import PublicHttpTestCase

PATH = "/automation-v3/local-lamp"
INDEX = "/automation-v3"
PROFILE = {
    "operation": "save", "revision": "", "address": "192.168.13.5", "hostname": "fritz.fixture",
    "unit_uid": "00001 0000001-1", "username": "fixture-router-account", "password": "fixture-router-password",
    "trust_pem": "", "source": "browser", "action": "on", "timeout_seconds": "120", "zone": "Europe/Berlin",
}


class LocalLampRouteTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.root = Path(app.config["DOCUMENT_ROOT"])
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config_file = Path(temp.name) / "app-config.json"
        p = patch("app.app_config_store.settings_path", return_value=self.config_file)
        p.start()
        self.addCleanup(p.stop)
        SettingsStore(self.root).save({"v3": {"v3.activity": True, "v3.automation": True, "v3.jobs": True}}, "owner")
        self.csrf = self._csrf_headers(self.client, INDEX)

    def _post(self, **data):
        return self.client.post(PATH, data=data, headers=self.csrf)

    def _profile(self):
        with app.app_context():
            return settings(self.root).load()

    def test_setup_disarmed_no_connection_and_no_credential_echo(self):
        gateway = Mock()
        with patch("app.workflow_local_lamp.LampGateway", gateway):
            self.assertEqual(self.client.post(PATH, data=PROFILE).status_code, 403)
            self.assertFalse(self.config_file.exists())
            self.assertEqual(self._post(**PROFILE).status_code, 303)
            p = self._profile()
            self.assertIsNotNone(p)
            self.assertFalse(p.enabled)
            self.assertNotIn(PROFILE["password"], self.config_file.read_text())
            self.assertIn("enc:v1:", self.config_file.read_text())
            page = self.client.get(INDEX)
            self.assertEqual(page.status_code, 200)
            self.assertIn("no-store", page.headers["Cache-Control"])
            self.assertIn(b"local-copy-lamp", page.data)
            self.assertIn(b"operation", page.data)
            self.assertNotIn(PROFILE["password"].encode(), page.data)
            self.assertNotIn(PROFILE["username"].encode(), page.data)
        gateway.assert_not_called()

    def test_countdown_requirement_is_optional_and_only_configures_while_paused(self):
        gateway = Mock()
        with patch("app.workflow_local_lamp.LampGateway", gateway):
            self.assertEqual(self._post(**{**PROFILE, "required_off_countdown": "10"}).status_code, 303)
            profile = self._profile()
            self.assertFalse(profile.enabled)
            self.assertEqual(10, profile.required_off_countdown)
            self.assertIn(b'name="required_off_countdown" value="10"', self.client.get(INDEX).data)
            saved = {**PROFILE, "revision": profile.revision}
            self.assertEqual(self._post(**{**saved, "required_off_countdown": "-1"}).status_code, 400)
            self.assertEqual(self._post(**{**saved, "required_off_countdown": "1441"}).status_code, 303)
            self.assertEqual(self._post(**{**saved, "action": "off"}).status_code, 303)
            self.assertEqual(profile.revision, self._profile().revision)
            self.assertEqual(self._post(**saved).status_code, 303)
            self.assertEqual(10, self._profile().required_off_countdown)
            self.assertEqual(self._post(**{**saved, "revision": self._profile().revision,
                                          "action": "off", "required_off_countdown": ""}).status_code, 303)
            self.assertFalse(self._profile().active)
            self.assertIsNone(self._profile().required_off_countdown)
        gateway.assert_not_called()

    def test_edit_times_keeps_credentials_only_for_the_unchanged_target(self):
        from bs4 import BeautifulSoup

        gateway = Mock()
        with patch("app.workflow_local_lamp.LampGateway", gateway):
            self.assertEqual(303, self._post(**PROFILE).status_code)
            original = self._profile()
            self.assertEqual(303, self._post(operation="arm", revision=original.revision).status_code)
            active = self._profile()
            markup = self.client.get(INDEX).data
            form = BeautifulSoup(markup, "html.parser")
            for name in ("username", "password"):
                field = form.select_one(f"#local-lamp-{name}")
                self.assertIsNone(field.get("required"))
                self.assertIsNone(field.get("value"))
            timing = {**PROFILE, "revision": active.revision, "username": "", "password": "",
                      "timeout_seconds": "30", "required_off_countdown": "10"}
            for changed in ({"address": "192.168.13.6"}, {"hostname": "second.fixture"},
                            {"unit_uid": "00001 0000002-1"}, {"trust_pem": "new-certificate"},
                            {"username": "different-account"}, {"password": "only-password"},
                            {"revision": original.revision}):
                self.assertEqual(303, self._post(**{**timing, **changed}).status_code)
                self.assertEqual(active, self._profile())

            self.assertEqual(303, self._post(**timing).status_code)
            paused = self._profile()
            self.assertFalse(paused.enabled)
            self.assertEqual((30, 10), (paused.timeout_seconds, paused.required_off_countdown))
            self.assertEqual((active.username, active.password), (paused.username, paused.password))
            self.assertEqual((active.hostname, active.address, active.unit_uid, active.trust_pem),
                             (paused.hostname, paused.address, paused.unit_uid, paused.trust_pem))
            self.assertNotEqual(active.revision, paused.revision)
            self.assertNotIn(paused.password, self.config_file.read_text())
        gateway.assert_not_called()

    def test_blank_certificate_preserves_custom_ca_and_clear_is_explicit(self):
        certificate = "-----BEGIN CERTIFICATE-----\nfixture\n-----END CERTIFICATE-----"
        with patch("app.fritz_lamp_config.ssl.create_default_context"):
            self.assertEqual(303, self._post(**{**PROFILE, "trust_pem": certificate}).status_code)
        configured = self._profile()
        self.assertEqual(certificate, configured.trust_pem)
        page = self.client.get(INDEX)
        self.assertTrue(b"saved custom CA is kept" in page.data
                        or "eigenes CA-Zertifikat bleibt erhalten".encode() in page.data)
        self.assertNotIn(certificate.encode(), page.data)

        update = {**PROFILE, "revision": configured.revision, "trust_pem": ""}
        with patch("app.fritz_lamp_config.ssl.create_default_context"):
            self.assertEqual(303, self._post(**update).status_code)
        preserved = self._profile()
        self.assertEqual(certificate, preserved.trust_pem)

        self.assertEqual(303, self._post(operation="arm", revision=preserved.revision).status_code)
        active = self._profile()
        page = self.client.get(INDEX)
        self.assertTrue(b"Saving changes below pauses this rule" in page.data
                        or "wird diese Regel pausiert".encode() in page.data)
        with patch("app.fritz_lamp_config.ssl.create_default_context"):
            self.assertEqual(303, self._post(**{**update, "revision": active.revision}).status_code)
        paused = self._profile()
        self.assertFalse(paused.enabled)
        self.assertEqual(certificate, paused.trust_pem)

        clear = {**update, "revision": paused.revision, "clear_trust": "1"}
        self.assertEqual(303, self._post(**clear).status_code)
        self.assertEqual("", self._profile().trust_pem)

    def test_scheduled_replication_switches_only_for_fresh_changed_runs_with_recipient(self):
        from app import workflow_local_lamp as lamp
        from app.replication_store import ReplicationStore
        from app.v3_jobs import JobWorker

        uid = "Z0017880108AFB58C0B"
        self.assertEqual(303, self._post(**{**PROFILE, "source": "job", "unit_uid": uid}).status_code)
        self.assertEqual(303, self._post(operation="arm", revision=self._profile().revision).status_code)
        profile = self._profile()
        self.assertTrue(profile.enabled)
        replication = ReplicationStore(self.root)
        replication.control.mkdir(parents=True, exist_ok=True)
        source = replication.control / "notes.json"
        destination = self.root.parent / "scheduled-copy-output"
        destination.mkdir()
        target = replication.add_target({"label": "Synthetic target", "path": str(destination)}, "owner")
        replication.add_rule({"label": "Synthetic replication", "target_id": target["target_id"],
                              "categories": ["notes"]}, "owner")
        output = destination / "SimpleOffice-Spiegelung/control/notes.json"

        gateway = Mock()
        gateway.open_session.return_value = "abcd000000000001"
        # Each independent run starts from a simulated off state; no real switch or timer.
        gateway.read_unit.return_value = {
            "UID": uid, "unitType": "avmPlugSocket", "isConnected": True, "isGroupUnit": False,
            "interfaces": {"onOffInterface": {"active": False, "state": "valid", "isLockedDeviceApi": False}},
        }
        queue = JobStore(self.root)
        worker = JobWorker(queue, {lamp.KIND: lamp.job_handler(self.root)}, "scheduled-fritz-fixture")
        outcomes = (
            ("First changed contents", "scheduled-one", ["--notify-account", "owner"], 1),
            ("Changed even on retry", "scheduled-one", ["--notify-account", "owner"], 1),
            ("Second independent changed run", "scheduled-two", ["--notify-account", "owner"], 2),
            ("Second independent changed run", "scheduled-unchanged", ["--notify-account", "owner"], 2),
            ("Changed but no recipient", "scheduled-no-recipient", ["--actor", "owner"], 2),
            ("First generated ID", None, ["--notify-account", "owner"], 3),
            ("Second generated ID", None, ["--notify-account", "owner"], 4),
        )
        with (patch.object(lamp, "LampGateway", return_value=gateway),
              patch.object(lamp, "_SESSION", ("", "", 0.0))):
            emitted = []
            for content, occurrence, args, expected_total in outcomes:
                with self.subTest(occurrence=occurrence, content=content):
                    source.write_text(content, encoding="utf-8")
                    run_id = ["--run-id", occurrence] if occurrence else []
                    result = app.test_cli_runner().invoke(args=["run-replications", *run_id, *args])
                    self.assertEqual(0, result.exit_code, result.output or str(result.exception))
                    self.assertEqual(content, output.read_text(encoding="utf-8"))
                    self.assertEqual(len(emitted), gateway.write_state.call_count, "Only the worker may switch")
                    job = worker.run_once()
                    if expected_total > len(emitted):
                        self.assertIsNotNone(job, "A fresh changed copy with an explicitly named recipient must enqueue")
                        self.assertEqual("succeeded", job.state, job.last_error)
                        self.assertEqual("system", job.payload["actor"])
                        self.assertEqual("owner", job.principal)
                        self.assertNotIn(job.payload["event_id"], emitted)
                        emitted.append(job.payload["event_id"])
                    else:
                        self.assertIsNone(job, "No actuator job may be queued for this copy")
                    self.assertEqual(expected_total, gateway.write_state.call_count)
                    self.assertIsNone(worker.run_once())
            self.assertEqual(4, len(emitted))

            # A partially successful batch must not switch, even when one target was updated.
            missing = self.root.parent / "scheduled-copy-secondary"
            missing.mkdir()
            second = replication.add_target({"label": "Temporary target", "path": str(missing)}, "owner")
            replication.add_rule({"label": "Second replication", "target_id": second["target_id"],
                                  "categories": ["notes"]}, "owner")
            missing.rmdir()
            source.write_text("Partial batch contents", encoding="utf-8")
            retry_args = ["run-replications", "--run-id", "scheduled-partial", "--notify-account", "owner"]
            result = app.test_cli_runner().invoke(args=retry_args)
            self.assertNotEqual(0, result.exit_code, result.output)
            self.assertIn("one or more replications failed", result.output)
            self.assertEqual("Partial batch contents", output.read_text(encoding="utf-8"))
            self.assertIsNone(worker.run_once())
            self.assertEqual(4, gateway.write_state.call_count)

            # Reconnect the missing target and retry the same incomplete run.
            missing.mkdir()
            result = app.test_cli_runner().invoke(args=retry_args)
            self.assertEqual(0, result.exit_code, result.output or str(result.exception))
            self.assertEqual("Partial batch contents",
                             (missing / "SimpleOffice-Spiegelung/control/notes.json").read_text(encoding="utf-8"))
            self.assertEqual(4, gateway.write_state.call_count)
            job = worker.run_once()
            self.assertIsNotNone(job)
            self.assertEqual("succeeded", job.state, job.last_error)
            self.assertEqual("owner", job.principal)
            self.assertNotIn(job.payload["event_id"], emitted)
            self.assertEqual(5, gateway.write_state.call_count)
            self.assertIsNone(worker.run_once())
            for command in gateway.write_state.call_args_list:
                self.assertEqual(("/api/v0/smarthome/overview/units/" + uid, True), command.args)

    def test_receipt_shows_both_offsets_across_the_repeated_hour_without_sending(self):
        from bs4 import BeautifulSoup
        from app import workflow_local_lamp as lamp
        from app.v3_activity import ActivityStore
        from app.v3_jobs import JobStore

        origin = datetime.fromisoformat("2026-10-25T00:59:30+00:00")
        after = datetime.fromisoformat("2026-10-25T01:01:31+00:00")
        with (patch.object(lamp, "_clock", return_value=origin) as now,
              patch.object(lamp, "LampGateway") as gateway,
              patch("app.fritz_lamp_config.datetime", wraps=datetime) as settings_clock):
            settings_clock.now.return_value = origin
            self.assertEqual(303, self._post(**{**PROFILE, "required_off_countdown": "10"}).status_code)
            self.assertEqual(303, self._post(operation="arm", revision=self._profile().revision).status_code)
            record = ActivityStore(self.root).record(
                "document.copy_completed", "owner", event_id="test-dst-copy",
                source="browser.document_copy", occurred_at=origin.isoformat(),
            )
            with app.app_context():
                lamp.dispatch(self.root, record, "owner")
            now.return_value = after
            page = self.client.get(INDEX)
            self.assertIn("no-store", page.headers["Cache-Control"])
            row = BeautifulSoup(page.data, "html.parser").select_one("#local-lamp-receipts li")
            first, second = row.select("time")
            self.assertEqual("2026-10-25 02:59:30 (UTC+02:00)", first.get_text(strip=True))
            self.assertEqual("2026-10-25 02:01:30 (UTC+01:00)", second.get_text(strip=True))
            self.assertIn("Europe/Berlin", row.text)
            self.assertRegex(row.text, r"vorausgesetzter Abschalt-Countdown: 10 Min|Required switch-off countdown for this attempt: 10 min")
            self.assertRegex(row.text, r"Zeitfenster verpasst|Missed time window")
            self.assertEqual(120, (datetime.fromisoformat(second["datetime"]) -
                                   datetime.fromisoformat(first["datetime"])).total_seconds())
            # A projected missed window is not a recorded worker completion.
            self.assertIsNone(row.select_one("time[data-lamp-finished]"))
            queue = JobStore(self.root)
            job, = queue.recent_for_principal("owner", lamp.KIND, limit=12)
            queue.fail(job.job_id, "lamp_window_missed", retryable=False, now=int(after.timestamp()))
            completed = BeautifulSoup(self.client.get(INDEX).data, "html.parser")
            finish_time = completed.select_one("#local-lamp-receipts time[data-lamp-finished]")
            self.assertEqual("2026-10-25 02:01:31 (UTC+01:00)", finish_time.get_text(strip=True))
            self.assertEqual(after, datetime.fromisoformat(finish_time["datetime"]))
        gateway.assert_not_called()

    def test_explicit_enable_pause_peer_exclusion_and_stale_revision(self):
        self.assertEqual(self._post(**PROFILE).status_code, 303)
        first = self._profile()
        self.assertEqual(self._post(operation="arm", revision=first.revision).status_code, 303)
        armed = self._profile()
        self.assertTrue(armed.enabled)
        self.assertNotEqual(first.revision, armed.revision)
        self.assertEqual(self._post(operation="pause", revision=first.revision).status_code, 303)
        self.assertTrue(self._profile().enabled)
        self.assertEqual(self._post(operation="pause", revision=armed.revision).status_code, 303)
        self.assertFalse(self._profile().enabled)

        self._register(self.client, "other")
        other = app.test_client()
        self._login(other, "other")
        self.assertEqual(other.post(PATH, data={"operation": "arm", "revision": self._profile().revision},
                                    headers=self._csrf_headers(other, INDEX)).status_code, 403)
        self.assertNotIn(b"local-copy-lamp", other.get(INDEX).data)

    def test_read_only_check_verifies_only_saved_bulb(self):
        self.assertEqual(self._post(**PROFILE).status_code, 303)
        profile = self._profile()
        gateway = Mock()
        gateway.open_session.return_value = "abcd000000000001"
        gateway.read_unit.return_value = {
            "UID": PROFILE["unit_uid"], "unitType": "dimmableColorBulb", "isConnected": True, "isGroupUnit": False,
            "interfaces": {"onOffInterface": {"active": False, "state": "valid", "isLockedDeviceApi": False}},
        }
        with (patch("app.workflow_local_lamp.LampGateway", return_value=gateway),
              patch("app.workflow_local_lamp._SESSION", ("", "", 0.0))):
            self.assertEqual(self._post(operation="check", revision=profile.revision).status_code, 303)
        gateway.open_session.assert_called_once()
        gateway.read_unit.assert_called_once()
        gateway.write_state.assert_not_called()
        self.assertFalse(self._profile().enabled)
        self.assertEqual(JobStore(self.root).list(kind="automation.local_copy_lamp"), [])


    def test_diagnostics_are_actionable_and_do_not_disclose_router_errors(self):
        from app.fritz_lamp_tls import GatewayCertificateError, GatewayError, GatewayLoginDenied

        self.assertEqual(303, self._post(**PROFILE).status_code)
        profile = self._profile()
        raw = "private socket details must never appear"
        for error, expected in (
            (GatewayCertificateError(raw), r"HTTPS.certificate could not be verified|HTTPS-Zertifikat konnte nicht geprüft werden"),
            (GatewayLoginDenied(raw), r"Check the account and its Smart Home write permission|Prüfe das Konto und das Smart-Home-Schreibrecht"),
            (GatewayError(raw), r"No usable gateway response|Keine verwendbare Antwort vom Gateway"),
        ):
            with self.subTest(error=type(error).__name__):
                gateway = Mock()
                gateway.open_session.side_effect = error
                with (patch("app.workflow_local_lamp.LampGateway", return_value=gateway),
                      patch("app.workflow_local_lamp._SESSION", ("", "", 0.0))):
                    self.assertEqual(303, self._post(operation="check", revision=profile.revision).status_code)
                    page = self.client.get(INDEX)
                    self.assertRegex(page.get_data(as_text=True), expected)
                    self.assertIn("no-store", page.headers["Cache-Control"])
                    self.assertNotIn(raw, page.get_data(as_text=True))
                    self.assertEqual(303, self._post(operation="check", revision=profile.revision).status_code)
                    self.assertRegex(self.client.get(INDEX).get_data(as_text=True),
                                     r"temporarily blocked|vorübergehend gesperrt")
                gateway.open_session.assert_called_once()
                gateway.read_unit.assert_not_called()
                gateway.write_state.assert_not_called()
        self.assertEqual(profile.revision, self._profile().revision)
        self.assertFalse(self._profile().enabled)
        self.assertEqual(JobStore(self.root).list(kind="automation.local_copy_lamp"), [])

    def test_missing_and_offline_lamp_are_not_a_success(self):
        self.assertEqual(303, self._post(**{**PROFILE, "unit_uid": ""}).status_code)
        profile = self._profile()
        with patch("app.workflow_local_lamp.LampGateway") as gateway:
            self.assertEqual(303, self._post(operation="check", revision=profile.revision).status_code)
            self.assertRegex(self.client.get(INDEX).get_data(as_text=True), r"Select and save an actuator|Wähle einen Aktor und speichere ihn")
            gateway.assert_not_called()
        self.assertEqual(303, self._post(**{**PROFILE, "revision": profile.revision}).status_code)
        profile = self._profile()
        gateway = Mock()
        gateway.open_session.return_value = "abcd000000000001"
        gateway.read_unit.return_value = {"UID": profile.unit_uid, "isConnected": False}
        with (patch("app.workflow_local_lamp.LampGateway", return_value=gateway),
              patch("app.workflow_local_lamp._SESSION", ("", "", 0.0))):
            self.assertEqual(303, self._post(operation="check", revision=profile.revision).status_code)
            self.assertRegex(self.client.get(INDEX).get_data(as_text=True),
                             r"The selected actuator is offline|Der gewählte Aktor ist offline")
        gateway.read_unit.assert_called_once()
        gateway.write_state.assert_not_called()
        self.assertFalse(self._profile().enabled)

    def test_countdown_reports_only_exact_active_configuration_without_switching(self):
        self.assertEqual(303, self._post(**PROFILE).status_code)
        profile = self._profile()
        gateway = Mock()
        gateway.open_session.return_value = "abcd000000000001"
        countdown = {"mode": "turnOff", "time": 10}
        timer = {"timerMode": "countdown", "countdown": countdown}
        device = {
            "UID": profile.unit_uid, "unitType": "dimmableColorBulb", "isConnected": True,
            "isGroupUnit": False, "name": "Sensitive raw gateway value", "timer": timer,
        }
        with (patch("app.workflow_local_lamp.LampGateway", return_value=gateway),
              patch("app.workflow_local_lamp._SESSION", ("", "", 0.0))):
            self.assertEqual(403, self.client.post(PATH, data={"operation": "countdown", "revision": profile.revision}).status_code)
            self.assertEqual(400, self._post(operation="countdown", revision=profile.revision, unit_uid="other").status_code)
            self.assertEqual(303, self._post(operation="countdown", revision="obsolete").status_code)
            gateway.open_session.assert_not_called()
            self.client.get(INDEX)
            for record in (device, {**device, "UID": "other"}, {**device, "isGroupUnit": True},
                           {**device, "timer": {**timer, "timerMode": "disabled"}},
                           {**device, "timer": {**timer, "countdown": {**countdown, "mode": "turnOn"}}},
                           {**device, "timer": {**timer, "countdown": {**countdown, "time": True}}}):
                gateway.read_unit_configuration.return_value = record
                self.assertEqual(303, self._post(operation="countdown", revision=profile.revision).status_code)
                page = self.client.get(INDEX)
                self.assertIn("no-store", page.headers["Cache-Control"])
                markup = page.get_data(as_text=True)
                self.assertNotIn(device["name"], markup)
                if record is device:
                    self.assertRegex(markup, r"switch-off countdown: 10 min|Abschalt-Countdown: 10 Min")
                else:
                    self.assertRegex(markup, r"No configured switch-off countdown|kein konfigurierter Abschalt-Countdown lesbar")
            self.assertEqual({profile.unit_uid}, {entry.args[0] for entry in gateway.read_unit_configuration.call_args_list})
        gateway.write_state.assert_not_called()
        gateway.read_units.assert_not_called()
        self.assertEqual(profile.revision, self._profile().revision)
        self.assertFalse(self._profile().enabled)
        self.assertEqual([], JobStore(self.root).list(kind="automation.local_copy_lamp"))

    def test_chooser_is_private_read_only_and_saves_only_a_current_eligible_unit(self):
        self.assertEqual(self._post(**{**PROFILE, "unit_uid": ""}).status_code, 303)
        first = self._profile()
        self.assertFalse(first.unit_uid)
        self.assertEqual(self._post(operation="arm", revision=first.revision).status_code, 303)
        self.assertEqual(first.revision, self._profile().revision)
        bulb = {
            "UID": "unit-1", "unitType": "dimmableColorBulb", "isConnected": True, "isGroupUnit": False,
            "interfaces": {"onOffInterface": {"active": False, "state": "valid", "isLockedDeviceApi": False}},
            "deviceUid": "private-parent-1", "name": "<Kitchen>",
        }
        gateway = Mock()
        gateway.open_session.return_value = "abcd000000000001"
        gateway.read_units.return_value = [
            bulb, {**bulb, "UID": "unit-2"}, {**bulb, "UID": "group-1", "isGroupUnit": True},
            {**bulb, "UID": "Z0017880108AFB58C0B", "name": "Zigbee socket", "unitType": "avmPlugSocket"},
        ]
        with (patch("app.workflow_local_lamp.LampGateway", return_value=gateway),
              patch("app.workflow_local_lamp._SESSION", ("", "", 0.0))):
            page = self._post(operation="discover", revision=first.revision)
            self.assertEqual(page.status_code, 200)
            self.assertIn("no-store", page.headers["Cache-Control"])
            self.assertIn(b"&lt;Kitchen&gt; (unit-1)", page.data)
            self.assertIn(b"&lt;Kitchen&gt; (unit-2)", page.data)
            self.assertIn(b"Zigbee socket (Z0017880108AFB58C0B)", page.data)
            for private in (b"group-1", b"private-parent-1", PROFILE["password"].encode()):
                self.assertNotIn(private, page.data)
            self.assertEqual(first.revision, self._profile().revision)
            self.assertEqual(self._post(operation="select", revision=first.revision, unit_uid="group-1").status_code, 303)
            self.assertEqual(first.revision, self._profile().revision)
            gateway.read_units.return_value = [bulb, gateway.read_units.return_value[3]]
            self.assertEqual(self._post(operation="select", revision=first.revision, unit_uid="unit-2").status_code, 303)
            self.assertEqual(first.revision, self._profile().revision)
            self.assertEqual(self._post(operation="select", revision=first.revision, unit_uid="Z0017880108AFB58C0B").status_code, 303)
            selected = self._profile()
            self.assertEqual(selected.unit_uid, "Z0017880108AFB58C0B")
            self.assertFalse(selected.enabled)
            self.assertEqual(selected.password, first.password)
            self.assertNotEqual(selected.revision, first.revision)
            calls = gateway.read_units.call_count
            self.assertEqual(self._post(operation="discover", revision=first.revision).status_code, 303)
            self.assertEqual(gateway.read_units.call_count, calls)
        gateway.read_unit.assert_not_called()
        gateway.write_state.assert_not_called()
        self.assertEqual(JobStore(self.root).list(kind="automation.local_copy_lamp"), [])
