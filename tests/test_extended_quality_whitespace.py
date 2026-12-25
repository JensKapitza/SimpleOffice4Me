"""Run the workflow's whitespace check against local synthetic Git histories."""
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/extended-quality.yml"


class ExtendedQualityWhitespaceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repo = self.root / "source"
        self.repo.mkdir()
        self.env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        self.git("init", "--quiet", "-b", "base")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.commit("README.md", "root\n")
        self.git("branch", "topic")
        self.commit("existing.txt", "old whitespace   \n")
        self.git("switch", "--quiet", "topic")

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            env=self.env, check=True, capture_output=True, text=True, timeout=15,
        )

    def commit(self, file, content):
        (self.repo / file).write_text(content, encoding="utf-8")
        self.git("add", file)
        self.git("commit", "--quiet", "-m", file)

    def merge_checkout(self, content):
        self.commit("candidate.txt", content)
        self.git("switch", "--quiet", "base")
        self.git("merge", "--quiet", "--no-ff", "-m", "synthetic PR", "topic")
        checkout = self.root / "checkout"
        self.git("clone", "--quiet", "--depth=2", self.repo.as_uri(), str(checkout))
        return checkout

    def gate(self, checkout, event):
        source = WORKFLOW.read_text(encoding="utf-8")
        step = source.split("- name: Reject conflict markers and whitespace errors", 1)[1]
        script = textwrap.dedent(step.split("run: |\n", 1)[1].split("\n      - name:", 1)[0])
        return subprocess.run(
            ["bash", "-c", script], cwd=checkout,
            env={**self.env, "GITHUB_EVENT_NAME": event},
            capture_output=True, text=True, timeout=10,
        )

    def test_pull_request_rejects_trailing_whitespace_from_the_candidate(self):
        result = self.gate(self.merge_checkout("new whitespace   \n"), "pull_request")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("candidate.txt:1: trailing whitespace", result.stdout + result.stderr)
        self.assertNotIn("existing.txt:", result.stdout + result.stderr)

    def test_clean_pull_request_does_not_report_existing_base_whitespace(self):
        result = self.gate(self.merge_checkout("clean\n"), "pull_request")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_push_still_reports_whitespace_in_an_ordinary_commit(self):
        self.commit("candidate.txt", "new whitespace   \n")
        result = self.gate(self.repo, "push")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("candidate.txt:1: trailing whitespace", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
