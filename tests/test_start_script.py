import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class StartScriptTests(unittest.TestCase):
    def test_python_dependency_checks_compile(self):
        script = (Path(__file__).resolve().parents[1] / "start.sh").read_text()
        checks = re.findall(r"<<'PY'\n(.*?)^PY$", script, re.MULTILINE | re.DOTALL)
        self.assertTrue(checks)
        for check in checks:
            compile(check, "start.sh embedded Python", "exec")

    def test_help_lists_google_oauth_options_without_starting_the_server(self):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(["bash", str(root / "start.sh"), "--help"], cwd=root, text=True, capture_output=True, check=False)

        self.assertEqual(0, result.returncode)
        self.assertIn("--google-json", result.stdout)
        self.assertIn("--public-url", result.stdout)
        self.assertIn("--secret-key-file", result.stdout)
        self.assertIn("--threads", result.stdout)
        self.assertIn("--channel-timeout", result.stdout)
        self.assertIn("--check-system", result.stdout)
        self.assertIn("--reindex-osm", result.stdout)
        self.assertIn("apt", result.stdout)
        self.assertIn("pkg", result.stdout)
        self.assertIn("pip", result.stdout)
        self.assertIn("Versionsanforderungen", result.stdout)
        self.assertIn("SIMPLEOFFICE_PIPER_INSTALL=0", result.stdout)

    def test_linux_script_rejects_invalid_server_limits_before_starting(self):
        root = Path(__file__).resolve().parents[1]
        invalid_port = subprocess.run(["bash", str(root / "start.sh"), "--port", "70000"], cwd=root, text=True, capture_output=True, check=False)
        invalid_threads = subprocess.run(["bash", str(root / "start.sh"), "--threads", "0"], cwd=root, text=True, capture_output=True, check=False)

        self.assertEqual(2, invalid_port.returncode)
        self.assertIn("zwischen 1 und 65535", invalid_port.stderr)
        self.assertEqual(2, invalid_threads.returncode)
        self.assertIn("zwischen 1 und 64", invalid_threads.stderr)

    def test_linux_start_prefers_native_packages_before_pip(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / "start.sh").read_text(encoding="utf-8")

        for manager in ("pkg", "apt-get", "dnf", "yum", "pacman", "apk", "zypper"):
            self.assertIn(manager, script)
        self.assertIn("/etc/os-release", script)
        self.assertIn("native_package_available", script)
        self.assertIn("prepare_native_python_packages", script)
        self.assertIn("native_dependency_versions_ok", script)
        self.assertIn("python_is_compatible", script)
        self.assertIn("--system-site-packages", script)
        self.assertIn("SIMPLEOFFICE_NATIVE_PACKAGES", script)

        native_prepare = script.index("\nprepare_native_python_packages\n")
        dependency_check = script.index("native_dependency_versions_ok", native_prepare)
        pip_install = script.index('"$VENV/bin/python" -m pip install', native_prepare)
        self.assertLess(native_prepare, pip_install)
        self.assertLess(dependency_check, script.rindex('"$VENV/bin/python" -m pip install'))
        self.assertIn("--no-deps --editable", script)

    def test_check_system_stays_non_mutating(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / "start.sh").read_text(encoding="utf-8")

        check_mode = script.index('if [ "$CHECK_SYSTEM" -eq 1 ]')
        runtime_install = script.index("if ! ensure_python_runtime;", check_mode)
        native_install = script.index("prepare_native_python_packages", runtime_install)
        self.assertLess(check_mode, runtime_install)
        self.assertLess(runtime_install, native_install)
        self.assertIn("--check-system verändert das System nicht", script)

    def test_linux_native_package_map_covers_web_dependencies(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / "start.sh").read_text(encoding="utf-8")

        for package_hint in (
            "python3-venv",
            "python3-cryptography",
            "python3-pil",
            "python-cryptography",
            "python-pillow",
            "py3-cryptography",
            "python3-Pillow",
        ):
            self.assertIn(package_hint, script)

        for requirement in (
            '"Flask": ">=3.0,<4"',
            '"argon2-cffi": ">=23.1,<26"',
            '"defusedxml": ">=0.7,<1"',
            '"Pillow": ">=13.0.0,<14"',
            '"reportlab": ">=4.0,<6"',
            '"pypdf": ">=6.21.4,<8"',
            '"waitress": ">=3.0,<4"',
            '"cryptography": ">=50.0.2,<51"',
            '"watchdog": ">=6,<7"',
            '"tzdata": ">=2024.1"',
        ):
            self.assertIn(requirement, script)

        # Linux setup installs optional SFTP wheels; Termux still uses
        # start-sftp.sh with native pkg libraries.
        self.assertNotIn("python3-paramiko", script)
        self.assertIn("paramiko>=3.5,<6", script)
        self.assertIn('SIMPLEOFFICE_SFTP_INSTALL:-1', script)
        sftp_install = script.index("install_optional_sftp()")
        sftp_activation = script.index("install_optional_sftp\ninstall_optional_ocr", sftp_install)
        web_launch = script.index('exec "$VENV/bin/python" -m tools.launcher start', sftp_activation)
        self.assertIn("'invoke>=2.0'", script[sftp_install:sftp_activation])
        self.assertIn("--only-binary=:all:", script[sftp_install:sftp_activation])
        self.assertIn("import invoke, paramiko", script[sftp_install:sftp_activation])
        self.assertLess(sftp_activation, web_launch)

    def test_playwright_version_matches_project_optional_dependency(self):
        import re
        try:
            import tomllib
        except ModuleNotFoundError:
            import tomli as tomllib

        root = Path(__file__).resolve().parents[1]
        script = (root / "start.sh").read_text(encoding="utf-8")
        docs = (root / "docs" / "WEBSEITENEXPORT.md").read_text(encoding="utf-8")
        configured = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        requirement = configured["project"]["optional-dependencies"]["web-export"][0]
        version = re.fullmatch(r"playwright==([0-9]+(?:\.[0-9]+)+)", requirement).group(1)

        self.assertIn(f"'playwright=={version}'", script)
        self.assertIn(f"playwright=={version}", docs)

    def test_linux_setup_installs_optional_piper_and_ocr_wheels(self):
        import tomllib
        root = Path(__file__).resolve().parents[1]
        script = (root / "start.sh").read_text(encoding="utf-8")
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))

        self.assertIn('PIPER_TTS_VERSION="1.8.0"', script)
        self.assertIn('"piper-tts==$PIPER_TTS_VERSION"', script)
        self.assertIn('"rapidocr==$RAPIDOCR_VERSION"', script)
        self.assertIn('"onnxruntime==$ONNXRUNTIME_VERSION"', script)
        self.assertIn('RAPIDOCR_VERSION="3.10.0"', script)
        self.assertIn('ONNXRUNTIME_VERSION="1.32.0"', script)
        self.assertEqual(["rapidocr==3.10.0", "onnxruntime==1.32.0"], project["project"]["optional-dependencies"]["ocr"])
        self.assertIn("--only-binary=:all:", script)
        self.assertIn("SIMPLEOFFICE_PIPER_INSTALL:-1", script)
        self.assertIn("SIMPLEOFFICE_OCR_INSTALL:-1", script)
        self.assertIn("SIMPLEOFFICE_SFTP_INSTALL:-1", script)
        self.assertIn('[ "$IS_TERMUX" -eq 0 ]', script)
        self.assertIn('export PATH="$PATH:$VENV/bin"', script)
        self.assertIn('if piper_available; then', script)
        self.assertIn("Stimmdateien werden separat konfiguriert", script)
        self.assertIn('echo "WARNUNG: Piper konnte nicht installiert werden;', script)
        self.assertIn('echo "WARNUNG: RapidOCR/ONNX Runtime konnten nicht installiert werden;', script)

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bash"), "Linux Bash launcher")
    def test_prepared_venv_starts_offline_without_optional_packages(self):
        source = Path(__file__).resolve().parents[1] / "start.sh"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "start.sh"
            shutil.copyfile(source, script)
            python = root / "venv" / "bin" / "python"
            python.parent.mkdir(parents=True)
            python.write_text("""#!/bin/sh
printf '%s\n' "$*" >> "$CALLS"
case "$*" in
    *"resolve_command"*|*"import rapidocr, onnxruntime"*|*"import invoke, paramiko"*) exit 1;;
    *"--only-binary=:all:"*) exit 1;;
esac
exit 0
""", encoding="utf-8")
            python.chmod(0o755)
            calls = root / "calls"
            env = {"PATH": "/usr/bin:/bin", "HOME": tmp, "CALLS": str(calls),
                   "PYTHON": str(python), "SIMPLEOFFICE_VENV": str(python.parents[1]),
                   "SIMPLEOFFICE_NATIVE_PACKAGES": "0", "SIMPLEOFFICE_WEB_EXPORT_INSTALL": "0"}

            def start(*args):
                calls.unlink(missing_ok=True)
                result = subprocess.run(
                    ["bash", str(script), *args], env=env, text=True, capture_output=True, timeout=10,
                )
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                return calls.read_text(encoding="utf-8").splitlines()

            for args in ((), (), ("run",)):
                with self.subTest(args=args):
                    recorded = start(*args)
                    self.assertIn("-m tools.launcher start", recorded)
                    self.assertFalse(any("-m pip install" in call for call in recorded))
            setup = start("setup")
            self.assertEqual(3, sum("--only-binary=:all:" in call for call in setup))
            self.assertFalse(any("tools.launcher start" in call for call in setup))

    def test_windows_start_installs_missing_optional_ocr_and_piper_wheels(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / "start.bat").read_text(encoding="utf-8")
        self.assertIn('"rapidocr==3.10.0" "onnxruntime==1.32.0"', script)
        self.assertIn('"piper-tts==1.8.0"', script)
        self.assertIn("import rapidocr, onnxruntime", script)
        self.assertIn("SIMPLEOFFICE_OCR_INSTALL%\"==\"0", script)
        self.assertIn("SIMPLEOFFICE_PIPER_INSTALL%\"==\"0", script)
        self.assertIn("--only-binary=:all:", script)

    def test_windows_start_installs_sftp_extra_into_project_venv(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / "start.bat").read_text(encoding="utf-8")
        self.assertIn('activate.bat', script)
        self.assertIn('--editable "%ROOT%[sftp]"', script)
        self.assertIn('python -m pip install', script)

    def test_windows_script_supports_the_same_google_oauth_options(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / "start.bat").read_text(encoding="utf-8")

        for option in ("--google-json", "--public-url", "--google-redirect-uri", "--secret-key-file", "--trusted-proxy-hops", "--host", "--port", "--threads", "--channel-timeout", "--reindex-osm"):
            self.assertIn(option, script)

    def test_platform_starters_launch_the_tools_package_as_a_module(self):
        root = Path(__file__).resolve().parents[1]
        linux = (root / "start.sh").read_text(encoding="utf-8")
        windows = (root / "start.bat").read_text(encoding="utf-8")

        self.assertIn("-m tools.launcher start", linux)
        self.assertIn("-m tools.launcher start", windows)
        self.assertNotIn('"$ROOT/tools/launcher.py" start', linux)
        self.assertNotIn('tools\\launcher.py" start', windows)

    def test_stop_and_update_scripts_manage_the_existing_service(self):
        root = Path(__file__).resolve().parents[1]
        linux_stop = (root / "stop.sh").read_text(encoding="utf-8")
        linux_update = (root / "update.sh").read_text(encoding="utf-8")
        windows_stop = (root / "stop.bat").read_text(encoding="utf-8")
        windows_update = (root / "update.bat").read_text(encoding="utf-8")

        self.assertIn("service_control.py\" stop", linux_stop)
        self.assertIn("service_control.py\" status", linux_update)
        self.assertIn("stop.sh", linux_update)
        self.assertIn("service_control.py\" stop", windows_stop)
        self.assertIn("service_control.py\" status", windows_update)
        self.assertIn("stop.bat", windows_update)

    def test_restart_script_restarts_only_previously_active_services(self):
        root = Path(__file__).resolve().parents[1]
        script_path = root / "restart.sh"
        script = script_path.read_text(encoding="utf-8")

        self.assertTrue(script_path.stat().st_mode & 0o111)
        self.assertIn("running_roles", script)
        self.assertIn("service_control.py\" stop", script)
        self.assertIn('if [ "$WEB_ACTIVE" -eq 1 ]', script)
        self.assertIn('if [ "$SFTP_ACTIVE" -eq 1 ]', script)
        self.assertIn("start-sftp.sh\" run", script)

    def test_system_check_has_platform_specific_native_tool_help(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / "tools" / "system_requirements.py").read_text(encoding="utf-8")
        for family in ("debian", "fedora", "macos", "windows"):
            self.assertIn(f'family == "{family}"', script)
        for tool in ("clamdscan", "freshclam", "magick", "pdftoppm", "ffmpeg", "libreoffice"):
            self.assertIn(tool, script)

    def test_help_lists_global_bind_options(self):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(["bash", str(root / "start.sh"), "--help"], cwd=root, text=True, capture_output=True, check=False)

        self.assertEqual(0, result.returncode)
        self.assertIn("--global", result.stdout)
        self.assertIn("--proxy-bind", result.stdout)
        self.assertIn("--proxy-port", result.stdout)
        self.assertIn("--proxy-public-host", result.stdout)
        self.assertIn("--proxy-public-port", result.stdout)
        self.assertIn("sudo-start.sh", result.stdout)

    def test_proxy_port_is_validated_before_starting(self):
        root = Path(__file__).resolve().parents[1]
        too_small = subprocess.run(["bash", str(root / "start.sh"), "--proxy-port", "80"], cwd=root, text=True, capture_output=True, check=False)
        not_numeric = subprocess.run(["bash", str(root / "start.sh"), "--proxy-port", "abc"], cwd=root, text=True, capture_output=True, check=False)

        self.assertEqual(2, too_small.returncode)
        self.assertIn("zwischen 1024 und 65535", too_small.stderr)
        self.assertEqual(2, not_numeric.returncode)
        self.assertIn("ganze Zahl", not_numeric.stderr)

    def test_proxy_public_port_is_validated_before_starting(self):
        root = Path(__file__).resolve().parents[1]
        too_big = subprocess.run(["bash", str(root / "start.sh"), "--proxy-public-port", "70000"], cwd=root, text=True, capture_output=True, check=False)
        not_numeric = subprocess.run(["bash", str(root / "start.sh"), "--proxy-public-port", "abc"], cwd=root, text=True, capture_output=True, check=False)

        self.assertEqual(2, too_big.returncode)
        self.assertIn("zwischen 1 und 65535", too_big.stderr)
        self.assertEqual(2, not_numeric.returncode)
        self.assertIn("ganze Zahl", not_numeric.stderr)

    def test_global_flag_exports_bind_settings(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / "start.sh").read_text(encoding="utf-8")

        flag = script.index("--global)")
        self.assertIn('SIMPLEOFFICE_HOST="0.0.0.0"', script[flag:flag + 600])
        self.assertIn('SIMPLEOFFICE_LAN_PROXY_GLOBAL="1"', script[flag:flag + 600])
        self.assertIn('SIMPLEOFFICE_LAN_PROXY_BIND_HOST="0.0.0.0"', script[flag:flag + 600])
