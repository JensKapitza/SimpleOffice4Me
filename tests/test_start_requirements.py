"""Regression checks for the current-checkout dependency gate."""

from importlib.metadata import PackageNotFoundError
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import check_start_requirements as startup


class StartRequirementsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.project = Path(directory.name) / "pyproject.toml"
        self.project.write_text(
            '[project]\nname = "simpleoffice4me"\nversion = "3.0.0"\n'
            'dependencies = ["fixture-web>=2,<3", "fixture-foreign; python_version < \'3.11\'"]\n'
            '[project.optional-dependencies]\nsftp = ["paramiko>=3.5,<6"]\n', encoding="utf-8")
        self.installed = {"simpleoffice4me": "3.0.0", "fixture-web": "2.1", "paramiko": "5.1"}
        replacement = patch.object(startup, "version", side_effect=self.installed_version)
        replacement.start()
        self.addCleanup(replacement.stop)

    def installed_version(self, name):
        if name not in self.installed:
            raise PackageNotFoundError(name)
        return self.installed[name]

    def test_prepared_environment_is_ready_without_foreign_platform_dependency(self):
        self.assertTrue(startup.requirements_ready(self.project))

    def test_new_checkout_requirement_cannot_be_hidden_by_old_project_metadata(self):
        for version in ("1.9", "3.0", "invalid"):
            with self.subTest(version=version):
                self.installed["fixture-web"] = version
                self.assertFalse(startup.requirements_ready(self.project))
        del self.installed["fixture-web"]
        self.assertFalse(startup.requirements_ready(self.project))

    def test_selected_sftp_extra_and_project_version_are_checked(self):
        self.installed["paramiko"] = "3.4"
        self.assertFalse(startup.requirements_ready(self.project))
        self.installed["paramiko"] = "5.1"
        self.installed["simpleoffice4me"] = "2.9.9"
        self.assertFalse(startup.requirements_ready(self.project))

    def test_unreadable_or_invalid_project_cannot_skip_repair(self):
        self.project.unlink()
        self.assertFalse(startup.requirements_ready(self.project))
        for content in ('[project', '[project]\nname = "simpleoffice4me"\n',
                        '[project]\nname = "simpleoffice4me"\nversion = "3.0.0"\ndependencies = ""\n'
                        '[project.optional-dependencies]\nsftp = []\n'):
            self.project.write_text(content, encoding="utf-8")
            self.assertFalse(startup.requirements_ready(self.project))

    def test_direct_reference_or_nested_extra_needs_package_resolver(self):
        text = self.project.read_text(encoding="utf-8")
        for requirement in ("fixture-web @ https://fixture.invalid/pkg.whl", "fixture-web[other]>=2"):
            self.project.write_text(text.replace("fixture-web>=2,<3", requirement), encoding="utf-8")
            self.assertFalse(startup.requirements_ready(self.project))
