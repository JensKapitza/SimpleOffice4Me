"""Exercise the actual batch starter with a valid venv and a rejected launcher."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sys.platform == "win32", "requires cmd.exe and a Windows venv")
class WindowsRuntimeStartTests(unittest.TestCase):
    def run_starter(self, reject_venv=False, check_system=False, prepared=False, broken_dependencies=False,
                    dependency_version="2.1"):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copyfile(ROOT / "start.bat", root / "start.bat")
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(root / ".venv")],
                           check=True, capture_output=True, timeout=30)
            (root / "py.bat").write_text('@echo launcher-used> "%~dp0launcher-used"\n@exit /b 1\n')
            (root / "simpleoffice_runtime_support.py").write_text(
                "import os, sys\nfrom pathlib import Path\n"
                "Path('checked-runtime').write_text(sys.prefix)\n"
                "sys.exit(1 if os.environ.get('REJECT_TEST_VENV') == '1' else 0)\n")
            (root / "pip.py").write_text(
                "import os, sys\nfrom pathlib import Path\n"
                "checking = sys.argv[1:] == ['check']\n"
                "Path('pip-checked' if checking else 'pip-used').touch()\n"
                "sys.exit(int(checking and os.environ.get('BROKEN_TEST_DEPS') == '1'))\n")
            (root / "pyproject.toml").write_text(
                '[project]\nname = "simpleoffice4me"\nversion = "0.1"\n'
                'dependencies = ["fixture-web>=2,<3"]\n'
                '[project.optional-dependencies]\nsftp = ["paramiko>=3.5,<6"]\n', encoding="utf-8")
            # The fixture venv intentionally has no pip; supply the parser from the test runtime.
            # The checkout's packaging/ directory can resolve as a namespace package.
            from pip._vendor.packaging import requirements as requirement_parser

            shutil.copytree(Path(requirement_parser.__file__).parent, root / "packaging",
                            ignore=shutil.ignore_patterns("__pycache__"))
            if prepared:
                distributions = {"simpleoffice4me": "0.1", "paramiko": "5.1"}
                if dependency_version is not None:
                    distributions["fixture-web"] = dependency_version
                for name, installed in distributions.items():
                    metadata = root / f"{name.replace('-', '_')}-{installed}.dist-info"
                    metadata.mkdir()
                    (metadata / "METADATA").write_text(f"Name: {name}\nVersion: {installed}\n", encoding="utf-8")
                for name in ("paramiko", "invoke"):
                    (root / f"{name}.py").touch()
            tools = root / "tools"
            tools.mkdir()
            shutil.copyfile(ROOT / "tools/check_start_requirements.py", tools / "check_start_requirements.py")
            (tools / "__init__.py").touch()
            for filename in ("install_invoice_validator.py", "install_xrechnung_validator.py", "launcher.py", "system_requirements.py"):
                (tools / filename).write_text("pass\n")
            result = subprocess.run(["cmd.exe", "/d", "/c", "start.bat", *(["--check-system"] if check_system else [])], cwd=root,
                                    env={**os.environ, "PATH": str(root) + os.pathsep + os.environ["PATH"],
                                         "PYTHONPATH": str(root), "REJECT_TEST_VENV": str(int(reject_venv)),
                                         "BROKEN_TEST_DEPS": str(int(broken_dependencies)),
                                         "SIMPLEOFFICE_OCR_INSTALL": "0", "SIMPLEOFFICE_PIPER_INSTALL": "0"},
                                    capture_output=True, text=True, timeout=30)
            self.assertFalse((root / "launcher-used").exists(), result.stdout + result.stderr)
            self.assertEqual(root / ".venv", Path((root / "checked-runtime").read_text()))
            expect_check = prepared and dependency_version == "2.1" and not reject_venv and not check_system
            self.assertEqual(expect_check, (root / "pip-checked").exists())
            expect_install = not reject_venv and not check_system and (
                not prepared or dependency_version != "2.1" or broken_dependencies)
            self.assertEqual(expect_install, (root / "pip-used").exists())
            return result

    def test_valid_existing_venv_precedes_newest_launcher_runtime(self):
        result = self.run_starter()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_prepared_venv_skips_pip_install(self):
        result = self.run_starter(prepared=True)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_prepared_venv_with_broken_dependencies_uses_repair(self):
        result = self.run_starter(prepared=True, broken_dependencies=True)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_new_checkout_requirement_uses_repair_despite_old_metadata(self):
        for version in ("1.9", None):
            with self.subTest(version=version):
                result = self.run_starter(prepared=True, dependency_version=version)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_invalid_existing_venv_stops_before_installation(self):
        self.assertEqual(1, self.run_starter(reject_venv=True).returncode)

    def test_system_check_uses_existing_venv_without_installing(self):
        result = self.run_starter(check_system=True)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
