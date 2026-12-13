"""Offline checks for the Docker fixture, not Docker runtime acceptance."""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tools.federation_docker_peer import FIXTURE_ENV, PEERS, QUEUE_HTTP_TIMEOUT, SIZE, _guard_local_fixture, payload, run_queue
from tools.smoke_federation_docker import (
    Deployment, _engine_failure, _events, _failure, create_tls, main, validate_download_counts,
)


class FederationDockerFixtureTests(unittest.TestCase):
    def test_nonempty_multichunk_samples_are_distinct_and_reproducible(self):
        samples = [payload(name, case) for name in PEERS for case in ("initial", "outage")]
        self.assertTrue(all(len(sample) == SIZE and SIZE > 4 * 1024 * 1024 for sample in samples))
        self.assertEqual(len(samples), len({hashlib.sha256(sample).digest() for sample in samples}))
        self.assertEqual(samples[0], payload(PEERS[0], "initial"))

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL is required for actual SAN certificates")
    def test_private_peer_certificates_verify_with_only_their_assigned_ip_san(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            peers = dict(zip(PEERS, ("10.213.5.2", "10.213.5.3")))
            create_tls(base, peers)
            for name, ip in peers.items():
                other = next(value for value in peers.values() if value != ip)
                command = ["openssl", "verify", "-CAfile", str(base / "ca.crt"),
                           "-purpose", "sslserver", "-verify_ip"]
                candidate = str(base / (name + ".crt"))
                self.assertEqual(0, subprocess.run([*command, ip, candidate], capture_output=True).returncode)
                self.assertNotEqual(0, subprocess.run([*command, other, candidate], capture_output=True).returncode)

    def test_log_projection_retains_retry_context_but_not_tokens_or_urls(self):
        lines = [
            "2026-11-25T18:00:01.000Z federation download deferred request=11111111-1111-4111-a111-111111111111 "
            "attempts=1 retry_in=15 error=https://synthetic/private?secret=not-for-artifact",
            "2026-11-25T18:00:01.001Z GET /blocks?proof=only-test-private Authorization: Bearer secret",
            "2026-11-25T18:00:02.000Z Traceback sensitive raw line",
        ]
        self.assertEqual(list(_events("\n".join(lines))), [
            {"kind": "download-deferred", "utc": "2026-11-25T18:00:01.000Z",
             "job": "11111111-1111-4111-a111-111111111111", "attempts": 1, "retry_in": 15},
            {"kind": "application-exception", "utc": "2026-11-25T18:00:02.000Z"},
        ])
        self.assertEqual({"exit": 1, "class": "urllib.error.HTTPError", "http_status": 404},
                         _failure(SimpleNamespace(returncode=1, stderr=
                             "urllib.error.HTTPError: HTTP Error 404: hidden/https://private?token=secret")))

    def test_only_synchronous_queue_post_gets_a_longer_bounded_wait(self):
        browser = Mock()
        run_queue(browser, {"path": "/admin/federation?view=transfers"})
        browser.page.assert_called_once_with("/admin/federation?view=transfers")
        browser.submit.assert_called_once_with(
            browser.page.return_value.select_one.return_value, {"limit": 1}, timeout=QUEUE_HTTP_TIMEOUT,
        )
        self.assertLess(30, QUEUE_HTTP_TIMEOUT)
        self.assertLess(QUEUE_HTTP_TIMEOUT, 120)

    def test_exec_inherits_stderr_only_logging_from_container_config(self):
        deployment = Deployment("image", None, None, None)
        deployment.fixture["addresses"] = dict(zip(PEERS, ("10.213.5.2", "10.213.5.3")))
        self.assertIn("SIMPLEOFFICE_LOG_STDERR_ONLY=1", deployment._owner_env())

    def test_peers_and_read_only_clients_get_bounded_application_owned_scratch(self):
        with tempfile.TemporaryDirectory() as directory:
            deployment = Deployment("image", directory, Path(directory), Path(directory))
            deployment.fixture["addresses"] = dict(zip(PEERS, ("10.213.5.2", "10.213.5.3")))
            peer = deployment._app_args(PEERS[0])
            with patch.object(deployment, "command", return_value=SimpleNamespace(
                returncode=0, stdout='{}',
            )) as launch:
                deployment.invoke("pair")
            client = launch.call_args.args
            for args, limit in ((peer, 256), (client, 32)):
                with self.subTest(limit=limit):
                    self.assertEqual("10001:10001", args[args.index("--user") + 1])
                    self.assertIn("no-new-privileges=true", args)
                    mount = args[args.index("--tmpfs") + 1]
                    path, options = mount.split(":", 1)
                    self.assertEqual("/run/simpleoffice-federation-scratch", path)
                    self.assertIn(f"TMPDIR={path}", args)
                    self.assertEqual({"rw", "nosuid", "nodev", "noexec", f"size={limit}m", "mode=0700",
                                      "uid=10001", "gid=10001"}, set(options.split(",")))
            self.assertIn("--read-only", client)
            self.assertIn('"scratch_limit_mib": 32', (Path(directory) / "timeline.jsonl").read_text())

    def test_rootless_podman_uses_owned_memory_mount_without_docker_uid_flags(self):
        with tempfile.TemporaryDirectory() as directory:
            deployment = Deployment("image", directory, Path(directory), Path(directory), engine="podman")
            deployment.fixture["addresses"] = dict(zip(PEERS, ("10.213.5.2", "10.213.5.3")))
            peer = deployment._app_args(PEERS[0])
            with patch.object(deployment, "command", return_value=SimpleNamespace(
                returncode=0, stdout='{}',
            )) as launch:
                deployment.invoke("pair")
            for args, limit in ((peer, 256), (launch.call_args.args, 32)):
                with self.subTest(limit=limit):
                    self.assertEqual("10001:10001", args[args.index("--user") + 1])
                    self.assertNotIn("--tmpfs", args)
                    mount = [value for value in args if value.startswith("type=tmpfs,")]
                    self.assertEqual(len(mount), 1)
                    self.assertEqual(set(mount[0].split(",")), {
                        "type=tmpfs", "dst=/run/simpleoffice-federation-scratch", "rw", "nosuid",
                        "nodev", "noexec", f"tmpfs-size={limit * 1024 * 1024}", "tmpfs-mode=0700",
                        "U=true", "notmpcopyup",
                    })
            self.assertIn("--read-only", launch.call_args.args)

    def test_only_allowlisted_stage_names_and_peers_appear_in_failure_diagnostics(self):
        result = SimpleNamespace(returncode=1, stderr="fixture-progress uploaded deployment-b\n"
                                                  "fixture-progress queued deployment-a\n"
                                                  "fixture-progress queued non-fixture-peer\n"
                                                  "TimeoutError: private diagnostic\n")
        self.assertEqual(_failure(result), {"exit": 1, "class": "TimeoutError",
                                           "peer": "deployment-a", "last_progress": "queued"})

    def test_engine_errors_show_a_fixed_operation_and_reason_without_raw_stderr(self):
        failed = SimpleNamespace(returncode=125, stderr="Error: catatonit missing at /tmp/never-export-me")
        self.assertEqual(_engine_failure(("run", "--private-synthetic", "never-export-me"), failed), {
            "exit": 125, "class": "command", "operation": "run", "reason": "init-helper",
        })
        failed.stderr = "Error: unknown runner problem private=https://localhost/?token=never-export-me"
        self.assertEqual(_engine_failure(("start", "never-export-me"), failed), {
            "exit": 125, "class": "command", "operation": "start",
        })

    def test_scope_requires_actual_multiblock_diagnostic_evidence(self):
        job = {"job": "fixture-only"}
        snapshot = {
            "queue": [{**job, "status": "complete"}],
            "events": [{**job, "kind": "download_completed"}],
        }
        with self.assertRaisesRegex(AssertionError, "multiple"):
            validate_download_counts(snapshot, job)
        snapshot["events"].append({**job, "kind": "scoped_content_blocks_reused",
                                   "network_blocks": 3, "network_bytes": SIZE})
        validate_download_counts(snapshot, job)

    def test_engine_selection_uses_real_podman_and_never_switches_to_docker(self):
        with patch("tools.smoke_federation_docker.subprocess.run", return_value=SimpleNamespace(
            returncode=0,
        )) as runner:
            Deployment("image", None, None, None, engine="podman").command("info")
            self.assertEqual(["podman", "info"], runner.call_args.args[0])
        deployment = Deployment("image", None, None, None, engine="podman")
        with patch.object(deployment, "command", return_value=SimpleNamespace(stdout="5.4.0 false\n")) as info:
            with self.assertRaisesRegex(AssertionError, "Rootless Podman"):
                deployment.prepare()
            info.assert_called_once()
        with self.assertRaisesRegex(AssertionError, "Unsupported container engine"):
            Deployment("image", None, None, None, engine="not-podman")

    def test_missing_docker_is_failure_never_a_simulated_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            argv = ["docker-acceptance", "--image", "unused", "--html-deps", directory,
                    "--artifacts", directory]
            with patch("sys.argv", argv), patch("tools.smoke_federation_docker.shutil.which", return_value=None):
                self.assertEqual(1, main())
            self.assertIn("No fallback run", (target / "unavailable.txt").read_text())


    def test_local_fixture_preparation_refuses_a_normal_environment(self):
        with patch.dict("os.environ", {FIXTURE_ENV: ""}):
            with self.assertRaisesRegex(AssertionError, "disposable"):
                _guard_local_fixture({"run": "so-fed-deployment-123456789abc"}, PEERS[0])
