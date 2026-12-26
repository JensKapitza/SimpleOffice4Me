"""Guard the blocking stable CI check and the separate experimental runtime."""
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PullRequestRuntimeMatrixTests(unittest.TestCase):
    def setUp(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.job = self.workflow_job(workflow, "pr-regression")
        self.full_job = self.workflow_job(workflow, "tests")
        self.experimental_job = self.workflow_job(workflow, "python315-pr")

    def workflow_job(self, workflow, name):
        match = re.search(rf"(?ms)^  {name}:\n(.*?)(?=^  \w[\w-]*:|\Z)", workflow)
        self.assertIsNotNone(match, f"{name} job is missing")
        return match.group(1)

    def test_python_314_is_the_only_blocking_pull_request_runtime(self):
        self.assertIn("if: github.event_name == 'pull_request'", self.job)
        self.assertRegex(self.job, r"(?m)^      fail-fast: false$")
        self.assertRegex(self.job, r"(?m)^        python-version: \['3\.14'\]$")
        self.assertNotIn("continue-on-error:", self.job)
        self.assertIn("name: PR regression (Python ${{ matrix.python-version }})", self.job)
        self.assertIn("python-version: ${{ matrix.python-version }}", self.job)

    def test_pr_regression_time_budget_keeps_all_blocking_checks(self):
        # The old 15-minute limit cancelled two healthy hosted runs at 904s
        # while executing the unchanged regression steps. Keep the same gate.
        self.assertRegex(self.job, r"(?m)^    timeout-minutes: 25$")
        self.assertNotIn("continue-on-error:", self.job)
        self.assertIn("Verify PhasePack, archive benchmarks and exact 7-Zip extraction", self.job)
        self.assertIn("Run launcher, packaging, Android workflow and runtime regression tests", self.job)
        self.assertIn("Check physical stock confirmations", self.job)

    def test_full_ci_keeps_314_blocking_and_315_experimental(self):
        self.assertIn("if: github.event_name != 'pull_request'", self.full_job)
        self.assertIn("name: Python ${{ matrix.python-version }} (${{ matrix.runtime }})", self.full_job)
        self.assertIn("continue-on-error: ${{ matrix.runtime == 'experimental' }}", self.full_job)
        self.assertEqual(
            re.findall(
                r'(?m)^          - \{python-version: "([^"]+)", os: ubuntu-24\.04, runtime: ([^}]+)\}$',
                self.full_job,
            ),
            [("3.14", "stable"), ("3.15", "experimental")],
        )
        self.assertIn("python -m unittest discover -s tests -v", self.full_job)

    def test_experimental_pr_smoke_keeps_named_optional_runtime_dependency_and_security_checks(self):
        job = self.experimental_job
        self.assertIn("name: Python 3.15 experimental (non-blocking)", job)
        self.assertIn("if: github.event_name == 'pull_request'", job)
        self.assertIn("continue-on-error: true", job)
        self.assertIn("python-version: '3.15'", job)
        self.assertIn("python simpleoffice_runtime_support.py", job)
        self.assertIn('python -m pip install --editable ".[security,sbom,test]"', job)
        self.assertIn("python -m pip check", job)
        self.assertIn("python -m pip_audit", job)
        self.assertIn("python tools/pip_audit_pillow_exception.py", job)
        self.assertIn("python tools/check_project_policy.py .", job)
        self.assertIn("python -m compileall -q app tools", job)
        for module in (
            "test_ci_pr_runtime_matrix", "test_project_policy",
            "test_python_runtime_support", "test_start_script",
            "test_ci_dependency_locks", "test_desktop_ocr_dependencies",
            "test_pillow_audit_exception", "test_password_security",
            "test_v2_crypto", "test_auth_bootstrap_security",
        ):
            with self.subTest(module=module):
                self.assertIn(f"tests.{module}", job)
        self.assertNotIn("python -m unittest discover -s tests", job)
        self.assertIn("python -m unittest discover -s tests -v", self.full_job)

    def test_datalogger_regressions_remain_enabled(self):
        step = re.search(r"(?m)^      - name: Run data logger regressions\n(.*)$", self.job)
        self.assertIsNotNone(step, "Sensor regression step is missing")
        self.assertIn("run: python -m unittest -v tests.test_datalogger "
                      "tests.test_android_motion_fixture_http tests.test_android_sensor_contract", step.group(1))
        self.assertNotIn("if:", step.group(1))
        self.assertIn("python -m unittest -v tests.test_ci_pr_runtime_matrix", self.job)

    def test_existing_regression_checks_remain_enabled(self):
        for module in ("test_pico_gateway_startup", "test_pico_sensor_gateway", "test_python_runtime_support.py",
                       "test_start_script.py", "test_android_apk_build_matrix.py", "test_finance_fints_sync_http",
                       "test_lot_mass_balance", "test_lot_movements", "test_lot_movements_http",
                       "test_lot_recycling_http", "test_frontend_route_contract", "test_library_presence_transitions",
                       "test_library_presence_http"):
            with self.subTest(module=module):
                self.assertIn(module, self.job)
        self.assertIn("python tools/check_project_policy.py .", self.job)
        self.assertIn("python -m compileall -q app tools", self.job)

    def test_onvif_regressions_remain_enabled(self):
        step = re.search(
            r"(?ms)^      - name: Verify offline ONVIF setup export and camera TLS handling\n"
            r"(.*?)(?=^      - |\Z)", self.job)
        self.assertIsNotNone(step, "ONVIF regression step is missing")
        self.assertEqual(step.group(1).split(), [
            "run:", ">-", "python", "-m", "unittest", "-v",
            "tests.test_onvif_setup_http", "tests.test_onvif_setup_plan", "tests.test_onvif_media_probe",
        ])

    def test_osm_download_regressions_remain_enabled(self):
        step = re.search(
            r"(?ms)^      - name: Verify Geofabrik download and resumption\n"
            r"(.*?)(?=^      - |\Z)", self.job)
        self.assertIsNotNone(step, "Geofabrik download regression step is missing")
        self.assertEqual(step.group(1).split(), [
            "run:", ">-", "python", "-m", "unittest", "-v",
            "tests.test_osm_redirect_vendor", "tests.test_osm_resume_range", "tests.test_osm_resume_identity",
        ])

    def test_library_catalog_import_regressions_remain_enabled(self):
        step = re.search(
            r"(?ms)^      - name: Verify library catalog import identity and confirmation\n"
            r"(.*?)(?=^      - |\Z)", self.job)
        self.assertIsNotNone(step, "Library catalog import regression step is missing")
        self.assertEqual(step.group(1).split(), [
            "run:", ">-", "python", "-m", "unittest", "-v",
            "tests.test_library_catalog_json_preview",
            "tests.test_library_catalog_json_preview_http",
            "tests.test_library_catalog_json_preview_page",
            "tests.test_library_metadata_filters_http",
            "tests.test_library_catalog_json_confirm_service",
            "tests.test_library_catalog_json_confirm_http",
            "tests.test_library_import_identity_domains",
            "tests.test_library_migration_csv",
        ])
