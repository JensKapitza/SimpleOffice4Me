"""Regression tests for immutable GitHub Action references."""

from __future__ import annotations

from pathlib import Path
import re
import tempfile
import unittest

from tools.check_workflow_action_pins import unpinned_action_references


class WorkflowActionPinTests(unittest.TestCase):
    def test_repository_workflow_actions_are_sha_pinned(self):
        workflow_root = Path(__file__).resolve().parents[1] / ".github" / "workflows"
        self.assertEqual([], unpinned_action_references(workflow_root))

    def test_mutable_external_refs_are_reported_but_local_reusable_workflows_are_allowed(self):
        with tempfile.TemporaryDirectory() as temporary:
            workflow_root = Path(temporary)
            (workflow_root / "sample.yml").write_text(
                "steps:\n"
                "  - uses: vendor/action@v1\n"
                "  - uses: ./.github/workflows/reusable.yml\n"
                "  - uses: vendor/pinned@0123456789abcdef0123456789abcdef01234567\n",
                encoding="utf-8",
            )
            self.assertEqual(
                [f"{workflow_root / 'sample.yml'}:2: vendor/action@v1"],
                unpinned_action_references(workflow_root),
            )

    def test_scorecard_docker_base_images_are_digest_pinned(self):
        root = Path(__file__).resolve().parents[1]
        image_reference = re.compile(r"@sha256:[0-9a-f]{64}$")
        for relative_path in (Path("Dockerfile"), Path(".oss-scanner/Dockerfile")):
            with self.subTest(path=relative_path):
                lines = (root / relative_path).read_text(encoding="utf-8").splitlines()
                bases = [line.split()[1] for line in lines if line.strip().startswith("FROM ")]
                self.assertTrue(bases, f"No base image found in {relative_path}")
                self.assertTrue(all(image_reference.search(base) for base in bases), bases)

    def test_ci_build_helpers_use_shared_sha256_lock(self):
        root = Path(__file__).resolve().parents[1]
        lock_text = (root / "requirements-ci-tools.txt").read_text(encoding="utf-8")
        android_lock_text = (root / "requirements-ci-android-wheels.txt").read_text(encoding="utf-8")
        self.assertIn("packaging==26.4", lock_text)
        self.assertIn("packaging==26.4", android_lock_text)
        self.assertIn("defusedxml==0.7.1", lock_text)
        packaging_hashes = {
            "81383611a09c1bc0b08b76e0fd5829d7c6824c65b27a6aee339da133f4233ea2",
            "c4b671c41ddb9bf26e543c37723610d28fb6bf7affc4da17cf048d419d2c062a",
        }
        android_lines = android_lock_text.splitlines()
        packaging_entry = next(i for i, line in enumerate(android_lines) if line.startswith("packaging=="))
        self.assertEqual(packaging_hashes, set(re.findall(r"--hash=sha256:([0-9a-f]{64})", "\n".join(android_lines[packaging_entry:packaging_entry + 3]))))
        self.assertEqual(
            {
                *packaging_hashes,
                "a352e7e428770286cc899e2542b6cdaedb2b4953ff269a210103ec58f6198a61",
                "1bb3032db185915b62d7c6209c5a8792be6a32ab2fedacc84e01b52c51aa3e69",
            },
            set(re.findall(r"--hash=sha256:([0-9a-f]{64})", lock_text)),
        )
        workflow_root = root / ".github" / "workflows"
        lock_references = 0
        for path in workflow_root.glob("*.yml"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("packaging==26.3", text, path.name)
            self.assertNotIn("defusedxml==0.7.1", text, path.name)
            for line in text.splitlines():
                if "requirements-ci-tools.txt" in line and "install" in line:
                    lock_references += 1
                    self.assertIn("--require-hashes", line, f"{path}:{line}")
        self.assertGreater(lock_references, 0)

    def test_ubuntu_compatibility_full_suite_keeps_the_main_python_time_budget(self):
        workflows = Path(__file__).resolve().parents[1] / ".github" / "workflows"
        jobs = (("ubuntu-26-compat.yml", "python"), ("ci.yml", "tests"))
        budgets = []
        for filename, job in jobs:
            text = (workflows / filename).read_text(encoding="utf-8")
            match = re.search(rf"(?m)^  {job}:\n((?:^ {{4,}}[^\n]*\n|^\n)*)", text)
            self.assertIsNotNone(match, filename)
            block = match.group(1)
            self.assertIn("python -m unittest discover -s tests -v", block)
            budget = re.search(r"(?m)^    timeout-minutes: (\d+)$", block)
            self.assertIsNotNone(budget, filename)
            budgets.append(int(budget.group(1)))

        self.assertEqual(budgets[1], budgets[0])

    def test_ci_pip_bootstrap_is_hash_locked_in_consuming_workflows(self):
        root = Path(__file__).resolve().parents[1]
        lock_text = (root / "requirements-ci-pip.txt").read_text(encoding="utf-8")
        self.assertIn("pip==26.3.1", lock_text)
        self.assertEqual(
            {
                "5a08f47025d7d2502ca1434017098ba9ad26ab253cbfde8065aa4accc0d22afb",
                "ee241985dd691cdaad474d27452e5014a546fb24b174c8b6419f8b77792c6a79",
            },
            set(re.findall(r"--hash=sha256:([0-9a-f]{64})", lock_text)),
        )

        workflow_root = root / ".github" / "workflows"
        scanner_ignore = (root / ".oss-scanner" / "Dockerfile.dockerignore").read_text(
            encoding="utf-8",
        )
        consumers = (
            "ci.yml",
            "manual-browser-screenshots.yml",
            "project-release.yml",
            "ubuntu-26-compat.yml",
        )
        for name in consumers:
            workflow = (workflow_root / name).read_text(encoding="utf-8")
            with self.subTest(workflow=name):
                self.assertIn(f"!.github/workflows/{name}", scanner_ignore)
                self.assertIn("requirements-ci-pip.txt", workflow)
                self.assertNotIn("pip install --upgrade pip", workflow)
                for line in workflow.splitlines():
                    if "requirements-ci-pip.txt" in line and "pip install" in line:
                        self.assertIn("--require-hashes", line)

        for name in ("manual-browser-screenshots.yml", "ubuntu-26-compat.yml"):
            workflow = (workflow_root / name).read_text(encoding="utf-8")
            pull_request_paths = workflow.split("  pull_request:", 1)[1].split(
                "  workflow_dispatch:", 1,
            )[0]
            with self.subTest(path_filter=name):
                self.assertIn("requirements-ci-pip.in", pull_request_paths)
                self.assertIn("requirements-ci-pip.txt", pull_request_paths)

    def test_ruff_static_analyzer_is_installed_from_hash_lock(self):
        root = Path(__file__).resolve().parents[1]
        lock_text = (root / "requirements-ci-ruff.txt").read_text(encoding="utf-8")
        self.assertIn("ruff==0.17.8", lock_text)
        self.assertEqual(
            {
                "2d0b10cb54b8b27767f1d1e4380be7073e35782706b8558b647f06d81769182b",
                "32e7799f9786c9247209890d60192fb13a79dba6fbf3563b4fa36e045e46ec4e",
                "4df43606bfb61b83e832f78b561b77b9906e4204699ed55e56b0c5ad1fa7fb4b",
                "50575bffb2dca4d030675804713f9530aa96d5051af66311d42e5d791c80fdbe",
                "587f1062e2ad0edcee1531ec91658b4fc2380c3773c7ea94db4a4d9348002efe",
                "5f911a0f292b81f9c22c5f1631e8aae7eca27a504297a49215af2eb42282bfbd",
                "6dc7334818f4479f68919e4e18ecc4c17915738c738b7d3124724b64356213f0",
                "7e7c2dfccb55165da4030be2bef959aaf5e5d80aa8b4e47c6d37089ef3fcf909",
                "8113402adfdac5d658656755bc8c56f457d28a9396aa6668c97d14df7f6a46d2",
                "8e95a0096bebf3ac5d6eb70e10ec8c72be80d33591d6edd1c5c6bc999650f248",
                "905fbc444636ab1625d9344b7a73053224a1012d18341d589cdce69b8f924c04",
                "94fd372d8e90cb23893354cc2225efcc36620659b7ecbb3c993d16c1ef1c0dae",
                "9c84f91cdd882f8ac036c1fb18f9db3dd22f4dd7c8bb3cb293269a2c11aca71c",
                "a075991ca59c12f20d78c89e4e461449ef91e5eb723d62aa8a471caaa753c35c",
                "c7bd5ecaa7d7546b337e0219be60a935b1bb9ef390fa337c7879b691bc022824",
                "c868910abb6414d441e2fd2107c26ab535f54989c9801db3779b15a4a35f92df",
                "e38042321446dd24bd5204cab6aac498f01565ee4710d84c0ffaa1bc092a8a24",
                "fa99ad7d33d49ef792889959f9916ca37cf4ad87f5b796a36ab0dbd3c31c1e40",
            },
            set(re.findall(r"--hash=sha256:([0-9a-f]{64})", lock_text)),
        )

        workflow = (root / ".github/workflows/extended-quality.yml").read_text(
            encoding="utf-8",
        )
        self.assertIn("--require-hashes -r requirements-ci-ruff.txt", workflow)
        self.assertNotIn("ruff==", workflow)
        scanner_ignore = (root / ".oss-scanner/Dockerfile.dockerignore").read_text(
            encoding="utf-8",
        )
        self.assertIn("!.github/workflows/extended-quality.yml", scanner_ignore)

    def test_security_scanners_are_installed_from_hash_lock(self):
        root = Path(__file__).resolve().parents[1]
        source_text = (root / "requirements-ci-security-tools.in").read_text(
            encoding="utf-8",
        )
        self.assertEqual(
            {
                "bandit==1.9.4",
                "pip-audit==2.10.1",
                "typing-extensions==4.16.0",
            },
            {line.strip() for line in source_text.splitlines() if line.strip()},
        )

        lock_text = (root / "requirements-ci-security-tools.txt").read_text(
            encoding="utf-8",
        )
        self.assertIn("bandit==1.9.4", lock_text)
        self.assertIn("pip-audit==2.10.1", lock_text)
        package_stanza = []
        package_count = 0
        for line in lock_text.splitlines():
            if line and not line.startswith(("#", " ")) and "==" in line:
                if package_stanza:
                    self.assertTrue(
                        any("--hash=sha256:" in entry for entry in package_stanza),
                        package_stanza[0],
                    )
                package_stanza = [line]
                package_count += 1
            elif package_stanza:
                package_stanza.append(line)
        self.assertGreater(package_count, 2)
        self.assertTrue(
            any("--hash=sha256:" in entry for entry in package_stanza),
            package_stanza[0],
        )

        workflow = (root / ".github/workflows/security-quickwins.yml").read_text(
            encoding="utf-8",
        )
        self.assertIn("--require-hashes --only-binary=:all:", workflow)
        self.assertIn("requirements-ci-security-tools.txt", workflow)
        install_step = workflow.split("- name: Install security scanners", 1)[1].split(
            "- name: Audit Python dependencies", 1,
        )[0]
        self.assertIn("run: >-\n", install_step)
        self.assertNotIn(
            "pip install --disable-pip-version-check pip-audit bandit",
            workflow,
        )
        scanner_ignore = (root / ".oss-scanner/Dockerfile.dockerignore").read_text(
            encoding="utf-8",
        )
        self.assertIn("!.github/workflows/security-quickwins.yml", scanner_ignore)

    def test_electron_desktop_dependencies_are_audited_in_ci(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/desktop-build.yml").read_text(
            encoding="utf-8",
        )
        self.assertIn("desktop/electron/package-lock.json", workflow)
        audit_step = workflow.split(
            "- name: Audit Electron npm dependencies", 1,
        )[1].split("- name:", 1)[0]
        self.assertIn("if: matrix.os == 'ubuntu-24.04'", audit_step)
        self.assertIn("python ../../tools/electron_npm_audit.py", audit_step)
        audit_helper = (root / "tools/electron_npm_audit.py").read_text(
            encoding="utf-8",
        )
        self.assertIn('["npm", "audit", "--json"]', audit_helper)

    def test_browser_test_tools_are_hash_locked_in_consuming_workflows(self):
        root = Path(__file__).resolve().parents[1]
        source_text = (root / "requirements-ci-browser.in").read_text(encoding="utf-8")
        lock_text = (root / "requirements-ci-browser.txt").read_text(encoding="utf-8")
        packages = {
            "greenlet==3.5.6",
            "jinja2==3.1.6",
            "markupsafe==3.0.4",
            "playwright==1.66.1",
            "pyee==13.0.1",
            "typing-extensions==4.16.0",
        }
        self.assertEqual(
            packages,
            {
                line.strip()
                for line in source_text.splitlines()
                if line.strip() and not line.lstrip().startswith("#")
            },
        )
        source_versions = {
            name.casefold().replace("_", "-"): version
            for name, version in (line.split("==", 1) for line in packages)
        }
        lock_stanzas = {}
        current_package = None
        for line in lock_text.splitlines():
            match = re.match(r"^([A-Za-z0-9_.-]+)==([0-9][A-Za-z0-9.+!_-]*)", line)
            if match:
                current_package = match.group(1).casefold().replace("_", "-")
                lock_stanzas[current_package] = {
                    "version": match.group(2),
                    "hashes": [],
                }
            elif current_package:
                lock_stanzas[current_package]["hashes"].extend(
                    re.findall(r"--hash=sha256:([0-9a-f]{64})", line),
                )
                if line and not line.startswith((" ", "#")):
                    current_package = None
        self.assertEqual(set(source_versions), set(lock_stanzas))
        for name, version in source_versions.items():
            with self.subTest(package=name):
                self.assertEqual(version, lock_stanzas[name]["version"])
                self.assertTrue(lock_stanzas[name]["hashes"])

        workflow_root = root / ".github" / "workflows"
        consumers = ("manual-browser-screenshots.yml", "ubuntu-26-compat.yml")
        scanner_ignore = (root / ".oss-scanner" / "Dockerfile.dockerignore").read_text(
            encoding="utf-8",
        )
        for name in consumers:
            workflow = (workflow_root / name).read_text(encoding="utf-8")
            with self.subTest(workflow=name):
                self.assertIn("requirements-ci-browser.txt", workflow)
                self.assertNotIn("playwright==", workflow)
                self.assertNotIn("Jinja2>=3.1.2,<4", workflow)
                self.assertIn("--require-hashes --only-binary=:all:", workflow)
                self.assertIn(f"!.github/workflows/{name}", scanner_ignore)
                pull_request_paths = workflow.split("  pull_request:", 1)[1].split(
                    "  workflow_dispatch:", 1,
                )[0]
                self.assertIn("requirements-ci-browser.in", pull_request_paths)
                self.assertIn("requirements-ci-browser.txt", pull_request_paths)

    def test_desktop_smoke_uses_browser_client_pin(self):
        root = Path(__file__).resolve().parents[1]
        pins = (root / "requirements-ci-browser.in").read_text(encoding="utf-8")
        expected = re.findall(r"(?m)^playwright==[^\s#]+$", pins)
        self.assertEqual(1, len(expected))
        workflow = (root / ".github/workflows/desktop-build.yml").read_text(encoding="utf-8")
        smoke = workflow.split("- name: Verify packaged Linux Quick Search reveals an actual stored file", 1)[1].split("- name:", 1)[0]
        self.assertEqual(expected, re.findall(r'python -m pip install "(playwright==[^"\s]+)"', smoke))
        trigger = workflow.split("  pull_request:", 1)[1].split("\npermissions:", 1)[0]
        self.assertIn("'requirements-ci-browser.in'", trigger)
        self.assertIn("'tests/test_workflow_action_pins.py'", trigger)

    def test_aws_cli_s3_smoke_uses_hash_locked_patched_version(self):
        root = Path(__file__).resolve().parents[1]
        source_text = (root / "requirements-ci-awscli.in").read_text(encoding="utf-8")
        lock_text = (root / "requirements-ci-awscli.txt").read_text(encoding="utf-8")
        self.assertIn("awscli==1.46.3", source_text)
        self.assertIn("awscli==1.46.3", lock_text)
        self.assertNotIn("awscli==1.42.59", lock_text)
        package_stanza = []
        package_count = 0
        for line in lock_text.splitlines():
            if line and not line.startswith(("#", " ")) and "==" in line:
                if package_stanza:
                    self.assertTrue(
                        any("--hash=sha256:" in stanza_line for stanza_line in package_stanza),
                        package_stanza[0],
                    )
                package_stanza = [line]
                package_count += 1
            elif package_stanza:
                package_stanza.append(line)
        self.assertGreater(package_count, 1)
        self.assertTrue(
            any("--hash=sha256:" in stanza_line for stanza_line in package_stanza),
            package_stanza[0],
        )

        workflow = (
            root / ".github" / "workflows" / "manual-browser-screenshots.yml"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "python -m pip install --require-hashes --only-binary=:all: "
            "-r requirements-ci-awscli.txt",
            workflow,
        )
        install_step = workflow.split(
            "- name: Install hash-locked AWS CLI S3 test tool", 1,
        )[1].split("\n      - name:", 1)[0]
        self.assertIn("aws --version", install_step)
        self.assertIn("if: github.event_name == 'pull_request'", workflow)
        self.assertNotIn("awscli==1.42.59", workflow)
        pull_request_paths = workflow.split("  pull_request:", 1)[1].split(
            "  workflow_dispatch:", 1,
        )[0]
        self.assertIn("requirements-ci-awscli.in", pull_request_paths)
        self.assertIn("requirements-ci-awscli.txt", pull_request_paths)

    def test_android_build_tools_are_hash_locked_and_lock_changes_trigger_ci(self):
        root = Path(__file__).resolve().parents[1]
        wheel_lock = (root / "requirements-ci-android-wheels.txt").read_text(
            encoding="utf-8",
        )
        apk_lock = (root / "requirements-ci-android-apk.txt").read_text(
            encoding="utf-8",
        )
        self.assertIn("pip==26.3.1", wheel_lock)
        self.assertNotIn("pip==26.1.2", wheel_lock)
        for package in ("pip==26.3.1", "cibuildwheel==4.4.0", "wheel==0.48.0"):
            with self.subTest(package=package):
                lines = wheel_lock.splitlines()
                start = next(
                    (index for index, line in enumerate(lines)
                     if line.startswith(f"{package} \\")),
                    None,
                )
                self.assertIsNotNone(start, package)
                hashes = []
                for line in lines[start + 1:]:
                    if not line.startswith("    --hash=sha256:"):
                        break
                    hashes.extend(re.findall(r"sha256:([0-9a-f]{64})", line))
                self.assertTrue(hashes, package)
        self.assertIn("pillow==13.1.0", apk_lock)
        self.assertRegex(apk_lock, r"--hash=sha256:[0-9a-f]{64}")

        native_workflow = (root / ".github/workflows/android-native-wheels.yml").read_text(
            encoding="utf-8",
        )
        apk_workflow = (root / ".github/workflows/android-apk-build.yml").read_text(
            encoding="utf-8",
        )
        self.assertIn("--require-hashes", native_workflow)
        self.assertIn("requirements-ci-android-wheels.txt", native_workflow)
        self.assertIn(
            "auditwheel repair --ldpaths '{ldpaths}:$source_dir/build/deps/android_arm64_v8a/prefix/lib' "
            "-w '{dest_dir}' '{wheel}'",
            native_workflow,
        )
        self.assertNotIn("pip install --upgrade pip", native_workflow)
        self.assertNotRegex(native_workflow, r"""pip install\s+['"]?cibuildwheel==""")
        self.assertIn("requirements-ci-android-apk.txt", apk_workflow)
        self.assertNotIn("pip install 'Pillow==13.1.0'", apk_workflow)
        self.assertNotIn("pip install 'wheel==0.48.0'", native_workflow)

        path_filtered_workflows = (
            "android-apk-build.yml", "desktop-build.yml", "docker-build.yml",
            "ubuntu-26-compat.yml", "tauri-build.yml",
            "tauri-desktop-crossplatform.yml",
        )
        for name in path_filtered_workflows:
            text = (root / ".github/workflows" / name).read_text(encoding="utf-8")
            pull_request = text.split("  pull_request:", 1)[1]
            pull_request_paths = re.split(
                r"(?m)^(?:  [A-Za-z_-]+:|[A-Za-z_-]+:)", pull_request, maxsplit=1,
            )[0]
            with self.subTest(workflow=name):
                self.assertIn("requirements-ci-tools.txt", pull_request_paths)
        for lock_name in (
            "requirements-ci-android-apk.in", "requirements-ci-android-apk.txt",
            "requirements-ci-android-wheels.in", "requirements-ci-android-wheels.txt",
        ):
            with self.subTest(lock=lock_name):
                pull_request = apk_workflow.split("  pull_request:", 1)[1]
                pull_request_paths = re.split(
                    r"(?m)^(?:  [A-Za-z_-]+:|[A-Za-z_-]+:)",
                    pull_request, maxsplit=1,
                )[0]
                self.assertIn(lock_name, pull_request_paths)

    def test_scorecard_upload_workflow_has_only_step_scoped_environment(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (
            root
            / ".github"
            / "workflows"
            / "scorecard.yml"
        ).read_text(encoding="utf-8")
        scanner_ignore = (root / ".oss-scanner" / "Dockerfile.dockerignore").read_text(
            encoding="utf-8"
        )
        self.assertIn("!.github/workflows/scorecard.yml", scanner_ignore)
        self.assertNotRegex(workflow, r"(?m)^(?:env|defaults):")
        self.assertNotRegex(workflow, r"(?m)^  (?:env|defaults):")
        lines = workflow.splitlines()
        runtime_settings = [
            line for line in lines if "FORCE_JAVASCRIPT_ACTIONS_TO_NODE24:" in line
        ]
        action_steps = [line for line in lines if re.match(r"^\s+uses:", line)]
        self.assertTrue(action_steps)
        self.assertEqual(len(action_steps), len(runtime_settings))
        self.assertTrue(all(len(line) - len(line.lstrip()) >= 10 for line in runtime_settings))


if __name__ == "__main__":
    unittest.main()
