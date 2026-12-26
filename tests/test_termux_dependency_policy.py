import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class TermuxDependencyPolicyTests(unittest.TestCase):
    def test_normal_termux_web_start_excludes_sftp_dependencies(self):
        script = (ROOT / "start.sh").read_text(encoding="utf-8")
        self.assertIn('printf \'%s\\n\' "python-cryptography python-pillow"', script)
        self.assertNotIn('printf \'%s\\n\' "tzdata python-cryptography python-pillow"', script)
        self.assertIn("'tzdata>=2024.1'", script)
        self.assertIn("--only-binary=:all: 'tzdata>=2024.1'", script)
        self.assertIn('ZoneInfo("Europe/Berlin")', script)
        self.assertNotIn("python-bcrypt", script)
        self.assertNotIn("python-pynacl", script)
        self.assertNotIn('"$ROOT[sftp]"', script)
        self.assertIn('PIP_ONLY_BINARY="cryptography"', script)
        self.assertIn("--only-binary=:all:", script)
        self.assertIn("termux_native_dependencies_ok", script)
        sftp_start = script.index("install_optional_sftp()")
        sftp_end = script.index("\ninstall_optional_sftp\ninstall_optional_ocr", sftp_start)
        sftp_install = script[sftp_start:sftp_end]
        self.assertIn('[ "$IS_TERMUX" -eq 0 ]', sftp_install)
        self.assertIn("paramiko>=3.5,<6", sftp_install)
        self.assertIn('"Pillow": (">=13.0.0,<14", "PIL")', script)
        self.assertIn("pip check", script)

    def test_optional_sftp_starter_uses_termux_pkg_for_native_crypto_and_is_standalone(self):
        script = (ROOT / "start-sftp.sh").read_text(encoding="utf-8")
        for package in (
            "python",
            "python-pip",
            "python-cryptography",
            "python-pillow",
            "python-bcrypt",
            "python-pynacl",
        ):
            self.assertIn(package, script)
        self.assertNotIn("pkg install -y python python-pip tzdata", script)
        self.assertIn("tzdata>=2024.1", script)
        self.assertIn('ZoneInfo("Europe/Berlin")', script)
        self.assertIn("--system-site-packages", script)
        self.assertIn('PIP_ONLY_BINARY="pynacl,bcrypt,cryptography"', script)
        self.assertIn("--only-binary=:all: 'invoke>=2.0'", script)
        self.assertIn("--only-binary=:all: --no-deps 'paramiko>=3.5,<6'", script)
        self.assertIn("termux_venv_has_local_native_packages", script)
        self.assertIn(".venv-android", script)
        self.assertIn("distribution(distribution_name).locate_file", script)
        self.assertIn("pip check", script)
        self.assertIn('"$ROOT[sftp]"', script)

    def test_termux_sftp_fresh_clone_installs_common_runtime_without_native_rebuilds(self):
        script = (ROOT / "start-sftp.sh").read_text(encoding="utf-8")
        self.assertIn("TERMUX_RUNTIME_REQUIREMENTS=", script)
        for requirement in (
            "Flask>=3.0,<4",
            "reportlab>=4.0,<6",
            "pypdf>=7.4.2,<8",
            "waitress>=3.0,<4",
            "watchdog>=6,<7",
            "tzdata>=2024.1",
        ):
            self.assertIn(requirement, script)
        self.assertIn("pkg install -y clang make pkg-config libffi openssl", script)
        self.assertIn("pip check", script)

    def test_secure_pdf_floor_matches_all_packaging_and_installation_paths(self):
        import ast
        import tomllib
        from packaging.requirements import Requirement

        project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
        floor = next(Requirement(item) for item in project["dependencies"]
                     if Requirement(item).name == "pypdf")
        self.assertFalse(floor.specifier.contains("7.0.1"))
        self.assertFalse(floor.specifier.contains("7.4.1"))
        self.assertTrue(floor.specifier.contains("7.4.2"))
        self.assertFalse(floor.specifier.contains("8.0"))
        legacy = ast.parse((ROOT / "setup.py").read_text())
        dependencies = next(ast.literal_eval(stmt.value) for stmt in legacy.body
                            if isinstance(stmt, ast.Assign) and any(
                                isinstance(target, ast.Name) and target.id == "RUNTIME_DEPENDENCIES"
                                for target in stmt.targets))
        self.assertIn("pypdf>=7.4.2,<8", dependencies)
        for path in ("start.sh", "start-sftp.sh", "android/setup-termux.sh"):
            script = (ROOT / path).read_text()
            with self.subTest(path=path):
                self.assertIn("pypdf>=7.4.2,<8", script)
                self.assertNotIn(">=6.21.4,<8", script)
        self.assertIn('"pypdf": ">=7.4.2,<8"', (ROOT / "start.sh").read_text())

    def test_android_setup_installs_complete_web_runtime_and_repairs_venv(self):
        script = (ROOT / "android" / "setup-termux.sh").read_text(encoding="utf-8")
        self.assertIn("pkg install -y python python-pip python-pillow python-cryptography git", script)
        self.assertNotIn("pkg install -y python python-pip tzdata", script)
        self.assertIn("'tzdata>=2024.1'", script)
        self.assertIn('ZoneInfo("Europe/Berlin")', script)
        self.assertIn("--system-site-packages", script)
        self.assertIn("venv_uses_system_site_packages", script)
        self.assertIn('PIP_ONLY_BINARY="cryptography"', script)
        self.assertIn("watchdog>=6,<7", script)
        self.assertIn("--only-binary=:all:", script)
        self.assertIn("--no-deps --editable", script)
        self.assertIn("android/install-termux-argon2.sh", script)
        self.assertIn("pip check", script)

    def test_android_apk_runtime_keeps_pillow_for_image_features(self):
        gradle = (ROOT / "android" / "apk" / "app" / "build.gradle").read_text(encoding="utf-8")
        self.assertIn("install 'Pillow==13.0.0'", gradle)
        self.assertEqual(gradle.count("install 'Pillow==13.0.0'"), 1)

    def test_project_declares_python_tzdata_fallback(self):
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('"tzdata>=2024.1"', pyproject)

    def test_termux_web_source_fallback_only_builds_web_runtime_packages(self):
        script = (ROOT / "start.sh").read_text(encoding="utf-8")
        self.assertIn("clang make pkg-config libffi openssl", script)
        self.assertNotIn("libsodium", script)

        # Help text may name optional SFTP dependencies. What matters is that the
        # normal web starter never installs or resolves them.
        command_lines = "\n".join(
            line for line in script.splitlines()
            if re.search(r"(^|[;&|])\s*(pkg|pip|python[^ ]*\s+-m\s+pip|\"\$VENV/bin/python\"\s+-m\s+pip)", line)
        )
        self.assertNotIn("PyNaCl", command_lines)
        self.assertNotIn("pynacl", command_lines)
        self.assertNotIn("bcrypt", command_lines)
        self.assertNotIn("paramiko", command_lines.lower())

    def test_all_user_facing_sftp_guidance_uses_safe_starter(self):
        template = (ROOT / "templates" / "documents" / "setup.html").read_text(encoding="utf-8")
        helper = (ROOT / "tools" / "sftp_setup.py").read_text(encoding="utf-8")
        server = (ROOT / "app" / "sftp_server.py").read_text(encoding="utf-8")
        docs = (ROOT / "docs" / "VIRTUELLES_DATEISYSTEM_SFTP.md").read_text(encoding="utf-8")

        self.assertIn("./start-sftp.sh init", template)
        self.assertIn("nicht</strong> <code>pip install '.[sftp]'", template)
        self.assertIn("Unter Termux nicht 'pip install .[sftp]' verwenden", helper)
        self.assertIn("./start-sftp.sh init", server)
        self.assertNotIn("SFTP requires: pip install '.[sftp]'", server)
        self.assertIn("./start-sftp.sh init", docs)
        self.assertIn("Nicht direkt `python -m pip install '.[sftp]'`", docs)


if __name__ == "__main__":
    unittest.main()
