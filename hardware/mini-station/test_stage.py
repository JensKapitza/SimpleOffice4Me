from pathlib import Path
import hashlib
import json
import os
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from stage_overlay import stage
from stage_plan import stage_plan
from station_health import classify_network, first_boot_plan, local_network_status, main


SOURCE = Path(__file__).resolve().parent


class StagingTests(unittest.TestCase):
    def test_staged_agent_runs_and_keeps_unpaired_status(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "new-overlay"
            stage(SOURCE, output)
            payload = json.loads((output / "simpleoffice-scanstation.manifest.json").read_text())
            self.assertEqual(5, len(payload["files_sha256"]))
            for name, digest in payload["files_sha256"].items():
                self.assertEqual(digest, hashlib.sha256((output / name).read_bytes()).hexdigest())
            unit = output / "etc/systemd/system/multi-user.target.wants/simpleoffice-scanstation-health.service"
            self.assertTrue(unit.is_symlink())
            fixture = root / "model"
            fixture.write_bytes(b"Raspberry Pi Zero 2 W Rev 1.0\x00")
            status = root / "status.json"
            subprocess.run([sys.executable, "-I", str(output / "usr/lib/simpleoffice-scanstation/station_health.py"),
                            "--model-path", str(fixture), "--plan", str(root / "absent"), "--status", str(status)], check=True)
            status_content = json.loads(status.read_text())
            self.assertEqual("Raspberry Pi Zero 2 W", status_content["hardware"])
            self.assertEqual("unpaired", status_content["state"])
            self.assertEqual("not_requested", status_content["network_join"])
            self.assertEqual("not_provided", status_content["setup_plan"])
            self.assertEqual(0o600, stat.S_IMODE(status.stat().st_mode))

    def test_installed_profile_reports_target_different_and_unknown_without_guessing(self):
        for profile, target, different in (
            ("trixie-arm64", "Raspberry Pi Zero 2 W", "Raspberry Pi 5 Model B"),
            ("forky-arm64-preview", "Raspberry Pi 5 Model B", "Raspberry Pi Zero W"),
        ):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                output, model, status = root / "overlay", root / "model", root / "status.json"
                stage(SOURCE, output, profile)
                relative = "usr/share/simpleoffice-scanstation/image-profile"
                installed = output / relative
                manifest = json.loads((output / "simpleoffice-scanstation.manifest.json").read_text())
                self.assertEqual(hashlib.sha256(installed.read_bytes()).hexdigest(),
                                 manifest["files_sha256"][relative])
                self.assertEqual(0o644, stat.S_IMODE(installed.stat().st_mode))
                command = [sys.executable, "-I", str(output / "usr/lib/simpleoffice-scanstation/station_health.py"),
                           "--model-path", str(model), "--image-profile-path", str(installed),
                           "--plan", str(root / "absent"), "--status", str(status)]
                for value, expected in ((target, "target"), (different, "different"),
                                        ("Unverified fixture secret", "unknown")):
                    model.write_bytes((value + " Rev 1.0\0").encode("ascii"))
                    subprocess.run(command, check=True)
                    data = json.loads(status.read_text())
                    self.assertEqual((profile, expected), (data["image_profile"], data["image_model_match"]))
                    self.assertEqual(("unpaired", "not_requested"), (data["state"], data["network_join"]))
                    self.assertNotIn("Unverified fixture secret", status.read_text())
                installed.write_text("invalid-profile-secret")
                subprocess.run(command, check=True)
                self.assertEqual("unknown", json.loads(status.read_text())["image_profile"])
                self.assertNotIn("invalid-profile-secret", status.read_text())

    def test_native_legacy_profile_distinguishes_zero_from_zero_2_w(self):
        from station_health import boot_status, image_model_status
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            out = path / "overlay"
            stage(SOURCE, out, "trixie-armel-zero")
            marker = out / "usr/share/simpleoffice-scanstation/image-profile"
            model = path / "model"
            for name, expected in (("Raspberry Pi Zero Rev 1.2", "target"),
                                   ("Raspberry Pi Zero Rev 1.3", "target"),
                                   ("Raspberry Pi Zero W Rev 1.1", "target"),
                                   ("Raspberry Pi Zero 2 W Rev 1.0", "different")):
                with self.subTest(model=name):
                    model.write_bytes(name.encode("ascii") + b"\0")
                    hw = boot_status(model)["hardware"]
                    self.assertEqual(expected, image_model_status(marker, hw)["image_model_match"])

    def test_x64_missing_device_tree_matches_only_the_x64_test_image(self):
        from unittest.mock import patch
        from station_health import boot_status, image_model_status
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            marker = path / "profile"
            marker.write_text("trixie-amd64-test\n")
            with patch("station_health.platform.machine", return_value="x86_64"):
                hardware = boot_status(path / "nonexistent-device-tree")["hardware"]
            self.assertEqual("x64 PC/VM", hardware)
            self.assertEqual("target", image_model_status(marker, hardware)["image_model_match"])
            self.assertEqual("different", image_model_status(marker, "Raspberry Pi Zero 2 W")["image_model_match"])
            with patch("station_health.platform.machine", return_value="aarch64"):
                hardware = boot_status(path / "nonexistent-device-tree")["hardware"]
            self.assertEqual("unverified", hardware)

    def test_forky_theme_assets_are_optional_and_checksum_covered(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "overlay"
            stage(SOURCE, output, "trixie-arm64")
            theme = output / "usr/share/plymouth/themes/simpleoffice-forky"
            name = "forky-boot.png"
            png = (theme / name).read_bytes()
            self.assertEqual(b"\x89PNG\r\n\x1a\n", png[:8])
            self.assertEqual((800, 600), struct.unpack(">II", png[16:24]))
            files = json.loads((output / "simpleoffice-scanstation.manifest.json").read_text())["files_sha256"]
            for asset in theme.iterdir():
                self.assertEqual(hashlib.sha256(asset.read_bytes()).hexdigest(),
                                 files[str(asset.relative_to(output))])
            script = (theme / "simpleoffice-forky.script").read_text()
            self.assertIn('Image("forky-boot.png")', script)
            self.assertIn("SetDisplayPasswordFunction(show_password)", script)
            self.assertFalse((output / "etc/plymouth/plymouthd.conf").exists())
            self.assertFalse((output / "boot").exists())

    def test_plan_can_be_read_on_first_boot_and_reread_after_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            plan = root / "plan.json"
            plan.write_text('{"schema":1,"station_id":"lager-1","scanner":"usb-hid"}')
            model = root / "model"
            status = root / "status.json"
            cmd = [sys.executable, "-I", str(SOURCE / "station_health.py"),
                   "--model-path", str(model), "--plan", str(plan), "--status", str(status)]
            for _ in range(2):
                subprocess.run(cmd, check=True)
                result = json.loads(status.read_text())
                self.assertEqual("valid", result["setup_plan"])
                self.assertEqual("lager-1", result["station_id"])
                self.assertEqual("usb-hid", result["scanner_requested"])
                self.assertEqual("unpaired", result["state"])
                self.assertEqual("not_requested", result["network_join"])
            plan.unlink()
            subprocess.run(cmd, check=True)
            self.assertNotIn("station_id", json.loads(status.read_text()))

    def test_invalid_plan_never_surfaces_supplied_values(self):
        with tempfile.TemporaryDirectory() as temp:
            plan = Path(temp) / "plan"
            invalid = {"setup_plan": "invalid"}
            plan.symlink_to("missing")
            self.assertEqual(invalid, first_boot_plan(plan))
            plan.unlink()
            os.mkfifo(plan)
            self.assertEqual(invalid, first_boot_plan(plan))
            plan.unlink()
            for blob in (
                b"x" * 1025, b"\xff", b"null",
                b'{"schema":1,"station_id":"zimmer","scanner":"usb-hid","token":"synthetic"}',
                b'{"schema":1,"schema":1,"station_id":"zimmer","scanner":"none"}',
                b'{"schema":true,"station_id":"zimmer","scanner":"none"}',
                b'{"schema":1,"station_id":"umlaut?","scanner":"none"}',
                b'{"schema":1,"station_id":"zimmer","scanner":"camera"}',
            ):
                plan.write_bytes(blob)
                self.assertEqual(invalid, first_boot_plan(plan))
            plan.write_text('{"schema":1,"station_id":"zimmer","scanner":"none"}')
            plan.chmod(0o666)
            self.assertEqual(invalid, first_boot_plan(plan))

    def test_prepare_plan_command_creates_only_a_verified_new_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "download.json"
            target = root / "staged.json"
            source.write_bytes(b'{"scanner":"none","schema":1,"station_id":"lager-1"}')
            command = [sys.executable, str(SOURCE / "stage_plan.py"), str(source), str(target)]
            subprocess.run(command, check=True)
            self.assertEqual(
                {"setup_plan": "valid", "scanner_requested": "none", "station_id": "lager-1"},
                first_boot_plan(target),
            )
            prior = target.read_bytes()
            self.assertEqual(2, subprocess.run(command, capture_output=True).returncode)
            self.assertEqual(prior, target.read_bytes())
            source.write_text('{"schema":1,"station_id":"lager-1","scanner":"none","token":"synthetic"}')
            target.unlink()
            with self.assertRaises(ValueError):
                stage_plan(source, target)
            self.assertFalse(target.exists())

    def test_network_readout_distinguishes_link_address_and_unimplemented_pairing(self):
        with tempfile.TemporaryDirectory() as temp:
            fake = Path(temp)
            (fake / "wlan0" / "wireless").mkdir(parents=True)
            (fake / "enxabcdef" / "device").mkdir(parents=True)
            (fake / "bridge0").mkdir()
            def link(name, state, addresses=None):
                return {"ifname": name, "link_type": "ether", "operstate": state,
                        "addr_info": addresses, "address": "test-interface-id"}
            def addr(value, scope="global", **extra):
                return {"family": "inet6" if ":" in value else "inet", "scope": scope, "local": value, **extra}

            base = [link("bridge0", "UP", [addr("192.0.2.1")]), link("enxabcdef", "DOWN"),
                    link("../unexpected", "UP", [addr("192.0.2.2")])]
            absent = dict.fromkeys(("ip", "ipv4", "ipv6"), "none_observed")
            down = classify_network([*base, link("wlan0", "DOWN")], fake)
            self.assertEqual({"link": "down", **absent}, down["wifi"])
            self.assertEqual({"link": "down", **absent}, down["ethernet"])
            waiting = classify_network([*base, link("wlan0", "DORMANT", [
                addr("fe80::a", "link"), addr("2001:db8::1", tentative=True)])], fake)
            self.assertEqual({"link": "waiting", **absent}, waiting["wifi"])
            up = classify_network([*base, link("wlan0", "UP", [])], fake)
            self.assertEqual({"link": "up", **absent}, up["wifi"])
            ready = classify_network([*base, link("wlan0", "UP", [addr("192.0.2.25")])], fake)
            self.assertEqual({"link": "up", **absent, "ip": "present", "ipv4": "present"}, ready["wifi"])
            only_ipv6 = classify_network([*base, link("wlan0", "UP", [
                addr("2001:db8::35"), addr("192.0.2.25", family="inet6"),
                addr("169.254.45.12", "link"),
            ])], fake)
            self.assertEqual({"link": "up", **absent, "ip": "present", "ipv6": "present"}, only_ipv6["wifi"])
            self.assertNotIn("2001:db8::35", json.dumps(only_ipv6))
            self.assertEqual("not_implemented", ready["pairing"])
            for data in ("192.0.2.25", "test-interface-id", "wlan0"):
                self.assertNotIn(data, json.dumps(ready))
            self.assertEqual("not_detected", classify_network(base, fake)["wifi"]["link"])

    def test_network_inspection_uses_only_readonly_kernel_command_and_handles_tool_failure(self):
        with patch("station_health.shutil.which", return_value="/usr/bin/ip"), patch(
            "station_health.subprocess.run", side_effect=subprocess.TimeoutExpired("ip", 3)
        ) as command:
            status = local_network_status()
            self.assertEqual("unavailable", status["network_probe"])
            self.assertEqual("unknown", status["wifi"]["link"])
            self.assertEqual(["/usr/bin/ip", "-json", "address", "show"], command.call_args.args[0])
            self.assertEqual(3, command.call_args.kwargs["timeout"])
        with patch("station_health.shutil.which", return_value=None):
            self.assertEqual("unavailable", local_network_status()["network_probe"])

    def test_redacted_snapshot_keeps_wifi_interfaces_and_manager_evidence_separate(self):
        with tempfile.TemporaryDirectory() as temp:
            fake = Path(temp)
            addresses = []
            for name, bus, state, local in (
                ("wlan0", "sdio", "UP", "192.0.2.7"), ("wlan1", "usb", "DORMANT", ""),
                ("wlan2", "usb", "DOWN", ""), ("wlan3", "pci", "UP", "2001:db8::2"),
            ):
                (fake / name / "wireless").mkdir(parents=True)
                (fake / name / "device/subsystem").mkdir(parents=True)
                (fake / name / "device/subsystem").rmdir()
                (fake / bus).mkdir(exist_ok=True)
                (fake / name / "device/subsystem").symlink_to(fake / bus)
                family = "inet6" if ":" in local else "inet"
                addresses.append({"ifname": name, "link_type": "ether", "operstate": state,
                                  "addr_info": [{"family": family, "local": local, "scope": "global"}],
                                  "ssid": "private-synthetic", "address": "never-display"})
            def response(args, **kwargs):
                if args[0].endswith("/ip"):
                    return subprocess.CompletedProcess(args, 0, stdout=json.dumps(addresses).encode())
                destination = args[args.index("--dest") + 1]
                method = args[args.index("--method") + 1]
                if method.endswith(".GetNameOwner"):
                    self.assertEqual("org.freedesktop.DBus", destination)
                    return subprocess.CompletedProcess(args, 0, stdout=b"(':1.6',)")
                self.assertEqual(":1.6", destination)
                if method.endswith(".GetDeviceByIpIface"):
                    value = f"(objectpath '/org/freedesktop/NetworkManager/Devices/{args[-1][-1]}',)"
                else:
                    device = args[args.index("--object-path") + 1][-1]
                    if args[-1] == "StateReason":
                        state, reason = {"0": (100, 0), "1": (60, 7), "2": (120, 5), "3": (100, 0)}[device]
                        value = f"(<(uint32 {state}, uint32 {reason})>,)"
                    else:
                        path = "/org/freedesktop/NetworkManager/DHCP4Config/4" if device == "0" else "/"
                        value = f"(<objectpath '{path}'>,)"
                return subprocess.CompletedProcess(args, 0, stdout=value.encode())

            with patch("station_health.shutil.which", side_effect=lambda binary, **kwargs: "/usr/bin/" + binary), patch(
                "station_health.subprocess.run", side_effect=response,
            ) as calls:
                report = local_network_status(fake, details=True)
            radios = report["wifi_interfaces"]
            self.assertEqual(["internal", "usb", "usb", "internal"], [row["bus"] for row in radios])
            self.assertEqual(["connected", "authentication", "ip_failed", "connected"], [row["stage"] for row in radios])
            self.assertEqual(["observed", "unknown", "unknown", "unknown"], [row["dhcp4"] for row in radios])
            self.assertEqual("none_observed", radios[1]["ipv4"])
            self.assertEqual("present", radios[3]["ipv6"])
            self.assertRegex(report["observed_at"], r"^\d{4}-\d{2}-\d{2}T.*Z$")
            for private in ("192.0.2.7", "2001:db8::2", "wlan0", "private-synthetic", "never-display", "DHCP4Config"):
                self.assertNotIn(private, json.dumps(report))
            self.assertTrue(all(call.kwargs["timeout"] <= 3 for call in calls.call_args_list))
            with patch("station_health.shutil.which", side_effect=lambda name, **kwargs: "/usr/bin/ip" if name == "ip" else None), patch(
                "station_health.subprocess.run", side_effect=response,
            ):
                legacy_evidence = local_network_status(fake, details=True)["wifi_interfaces"]
            self.assertEqual(["unknown"] * 4, [row["stage"] for row in legacy_evidence])
            self.assertEqual("present", legacy_evidence[0]["ipv4"])

    def test_network_timer_is_separate_and_only_writes_a_protected_snapshot(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            overlay = root / "overlay"
            stage(SOURCE, overlay)
            units = overlay / "usr/lib/systemd/system"
            enabled = overlay / "etc/systemd/system/timers.target.wants/simpleoffice-scanstation-network.timer"
            self.assertEqual("/usr/lib/systemd/system/simpleoffice-scanstation-network.timer", os.readlink(enabled))
            self.assertIn("OnBootSec=70s", (units / "simpleoffice-scanstation-network.timer").read_text())
            self.assertIn("PrivateNetwork=yes", (units / "simpleoffice-scanstation-health.service").read_text())
            service = (units / "simpleoffice-scanstation-network.service").read_text()
            for directive in ("DynamicUser=yes", "RestrictAddressFamilies=AF_UNIX AF_NETLINK",
                              "CapabilityBoundingSet=", "--network-report"):
                self.assertIn(directive, service)
            self.assertNotIn("PrivateNetwork=yes", service)
            report = root / "network.json"
            expected = classify_network([], root)
            with patch("station_health.local_network_status", return_value=expected) as probe:
                self.assertEqual(0, main(["--network-report", str(report)]))
                probe.assert_called_once_with()
            self.assertEqual(expected, json.loads(report.read_text()))
            self.assertEqual(0o600, stat.S_IMODE(report.stat().st_mode))
            with patch("station_health.shutil.which", return_value=None):
                self.assertEqual(0, main(["--network-report", str(report)]))
            rewritten = json.loads(report.read_text())
            self.assertEqual("unavailable", rewritten["network_probe"])
            self.assertEqual("not_implemented", rewritten["pairing"])
            self.assertEqual({overlay, report}, set(root.iterdir()))

    def test_existing_output_and_incomplete_payload_are_non_destructive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "existing"
            output.mkdir()
            precious = output / "keep.txt"
            precious.write_text("keep")
            with self.assertRaises(ValueError):
                stage(SOURCE, output)
            self.assertEqual("keep", precious.read_text())
            with self.assertRaises(FileNotFoundError):
                stage(root, root / "new")
            self.assertFalse((root / "new").exists())
