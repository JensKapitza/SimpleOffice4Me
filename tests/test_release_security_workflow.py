"""Guard release-security workflow concurrency against cross-trigger cancellation."""

from pathlib import Path
import unittest


class ReleaseSecurityWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1]
        cls.workflow = (root / ".github/workflows/release-security-protocol-performance.yml").read_text(
            encoding="utf-8",
        )
        cls.concurrency = cls.workflow.split("\nconcurrency:\n", 1)[1].split("\njobs:", 1)[0]

    def test_push_schedule_and_manual_runs_have_distinct_concurrency_groups(self):
        group = next(line.strip().removeprefix("group: ") for line in self.concurrency.splitlines()
                     if line.strip().startswith("group: "))
        events = ("push", "schedule", "workflow_dispatch", "pull_request")
        groups = {
            group.replace("${{ github.event_name }}", event).replace("${{ github.ref }}", "refs/heads/main")
            for event in events
        }
        self.assertEqual(len(events), len(groups), group)
        self.assertIn("${{ github.ref }}", group)

    def test_newer_runs_within_the_same_trigger_can_still_cancel(self):
        self.assertIn("  cancel-in-progress: true", self.concurrency.splitlines())

    def test_regression_is_executed_when_its_file_changes(self):
        paths = self.workflow.split("  pull_request:\n", 1)[1].split("  workflow_dispatch:", 1)[0]
        self.assertIn("'tests/test_release_security_workflow.py'", paths)
        self.assertIn("python -m unittest discover -s tests -p 'test_release_security_workflow.py' -v", self.workflow)


if __name__ == "__main__":
    unittest.main()
