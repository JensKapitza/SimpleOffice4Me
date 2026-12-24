import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import tools.git_worktree_updater as updater

from tools.git_worktree_updater import update_git
from tools.release_updater import PROTECTED_NAMES, apply_archive

TOOLS = Path(__file__).resolve().parents[1] / "tools"


@unittest.skipUnless(shutil.which("git"), "requires Git")
class GitWorktreeUpdaterTests(unittest.TestCase):
    def git(self, where, *args, check=True):
        return subprocess.run(
            ["git", "-C", str(where), *args], check=check, capture_output=True, text=True,
        )

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.remote = self.root / "upstream"
        self.local = self.root / "worktree"
        self.remote.mkdir()
        self.git(self.remote, "init", "-b", "main")
        self.git(self.remote, "config", "user.email", "test@example.invalid")
        self.git(self.remote, "config", "user.name", "Update test")
        (self.remote / "tracked.txt").write_text("initial")
        (self.remote / ".gitignore").write_text("instance/\nignored.txt\n")
        self.git(self.remote, "add", ".")
        self.git(self.remote, "commit", "-m", "initial")
        self.git(self.root, "clone", "--no-local", "upstream", "worktree")
        self.git(self.local, "config", "user.email", "test@example.invalid")
        self.git(self.local, "config", "user.name", "Update test")
        (self.local / "instance").mkdir()
        (self.local / "instance" / "data.sqlite").write_bytes(b"untouched")

    def change_remote(self, name, data):
        path = self.remote / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        self.git(self.remote, "add", "-f", "--", name)
        self.git(self.remote, "commit", "-m", "upstream file")

    def backups(self):
        return list(self.root.glob("worktree-update-backup-*"))

    def test_real_pull_fails_but_cli_preserves_conflicting_files_and_updates(self):
        self.change_remote("MANIFEST.in", b"upstream manifest")
        self.change_remote("ignored.txt", b"upstream ignored path")
        self.change_remote("android/test.java", b"upstream android source")
        (self.local / "MANIFEST.in").write_bytes(b"local manifest")
        (self.local / "ignored.txt").write_bytes(b"old ignored")
        (self.local / "android").mkdir()
        (self.local / "android/test.java").write_bytes(b"old Android copy")
        (self.local / "notes.txt").write_bytes(b"keep untracked")
        self.assertNotEqual(self.git(self.local, "pull", "--ff-only", check=False).returncode, 0)
        command = [sys.executable, str(TOOLS / "release_updater.py"), "--root", str(self.local)]
        if sys.platform != "win32" and shutil.which("bash"):
            shutil.copy2(TOOLS.parent / "update.sh", self.local / "update.sh")
            fixture_tools = self.local / "tools"
            fixture_tools.mkdir()
            for name in ("release_updater.py", "git_worktree_updater.py"):
                shutil.copy2(TOOLS / name, fixture_tools / name)
            # Isolated fixture: the managed service is confirmed stopped. Any other
            # request would be an unexpected lifecycle action, not a valid status.
            (fixture_tools / "service_control.py").write_text(
                "import sys\nraise SystemExit(3 if sys.argv[1:] == ['status', '--strict'] else 1)\n",
                encoding="utf-8",
            )
            command = ["bash", str(self.local / "update.sh")]
        run = subprocess.run(
            command, check=True, capture_output=True, text=True,
            env={**os.environ, "PYTHON": sys.executable},
        )
        backup, = self.backups()
        if command[0] == "bash":
            self.assertIn("war vorher gestoppt und bleibt gestoppt", run.stdout)
        self.assertIn(str(backup), run.stdout)
        for name, old, new in (
            ("MANIFEST.in", b"local manifest", b"upstream manifest"),
            ("ignored.txt", b"old ignored", b"upstream ignored path"),
            ("android/test.java", b"old Android copy", b"upstream android source"),
        ):
            self.assertEqual((backup / name).read_bytes(), old)
            self.assertEqual((self.local / name).read_bytes(), new)
        self.assertEqual((self.local / "notes.txt").read_bytes(), b"keep untracked")
        self.assertEqual((self.local / "instance/data.sqlite").read_bytes(), b"untouched")
        self.assertEqual(self.git(self.local, "rev-parse", "HEAD").stdout,
                         self.git(self.remote, "rev-parse", "HEAD").stdout)
        update_git(self.local, PROTECTED_NAMES)
        self.assertEqual(self.backups(), [backup])

    def test_recover_stuck_clone_using_updater_from_clean_separate_checkout(self):
        old_launcher = b"old tracked launcher must not be used by bootstrap\n"
        self.change_remote("update.sh", old_launcher)
        self.change_remote("tools/release_updater.py", b"raise SystemExit('old updater must not run')\n")
        self.git(self.local, "pull", "--ff-only")
        self.change_remote("MANIFEST.in", b"updated manifest")
        (self.local / "MANIFEST.in").write_bytes(b"old collision")
        self.assertNotEqual(self.git(self.local, "pull", "--ff-only", check=False).returncode, 0)
        self.assertEqual((self.local / "update.sh").read_bytes(), old_launcher)
        separate = self.root / "reviewed" / "tools"
        separate.mkdir(parents=True)
        for name in ("release_updater.py", "git_worktree_updater.py"):
            shutil.copy2(TOOLS / name, separate / name)
        subprocess.run(
            [sys.executable, str(separate / "release_updater.py"), "--root", str(self.local)],
            check=True, capture_output=True, text=True,
        )
        self.assertEqual((self.local / "update.sh").read_bytes(), old_launcher)
        self.assertEqual((self.local / "instance/data.sqlite").read_bytes(), b"untouched")
        self.assertEqual((self.local / "MANIFEST.in").read_bytes(), b"updated manifest")
        self.assertEqual((self.backups()[0] / "MANIFEST.in").read_bytes(), b"old collision")
        self.assertEqual(self.git(self.local, "rev-parse", "HEAD").stdout,
                         self.git(self.remote, "rev-parse", "HEAD").stdout)

    def test_dirty_tracked_worktree_stops_before_moving_local_files(self):
        self.change_remote("MANIFEST.in", b"upstream")
        (self.local / "tracked.txt").write_bytes(b"local edit")
        (self.local / "MANIFEST.in").write_bytes(b"keep")
        with self.assertRaisesRegex(ValueError, "versionierten"):
            update_git(self.local, PROTECTED_NAMES)
        self.assertEqual((self.local / "MANIFEST.in").read_bytes(), b"keep")
        self.assertFalse(self.backups())

    def test_divergence_and_protected_paths_stop_without_backup(self):
        self.change_remote("instance/data.sqlite", b"upstream data")
        with self.assertRaisesRegex(ValueError, "geschützten Pfad"):
            update_git(self.local, PROTECTED_NAMES)
        self.assertEqual((self.local / "instance/data.sqlite").read_bytes(), b"untouched")
        (self.local / "tracked.txt").write_text("different branch history")
        self.git(self.local, "add", "tracked.txt")
        self.git(self.local, "commit", "-m", "local commit")
        with self.assertRaisesRegex(ValueError, "Fast-Forward"):
            update_git(self.local, PROTECTED_NAMES)
        self.assertFalse(self.backups())

    def test_directory_conflict_is_never_moved(self):
        self.change_remote("MANIFEST.in", b"file")
        directory = self.local / "MANIFEST.in"
        directory.mkdir()
        (directory / "keep").write_text("nested data")
        with self.assertRaisesRegex(ValueError, "Dateitypkonflikt"):
            update_git(self.local, PROTECTED_NAMES)
        self.assertEqual((directory / "keep").read_text(), "nested data")
        self.assertFalse(self.backups())

    def test_failed_merge_restores_conflict_if_the_old_head_is_unchanged(self):
        self.change_remote("MANIFEST.in", b"upstream")
        (self.local / "MANIFEST.in").write_bytes(b"restore me")
        old = self.git(self.local, "rev-parse", "HEAD").stdout
        real_git = updater._git

        def fail_only_at_merge(root, *args, **kwargs):
            if args[0] == "merge":
                raise subprocess.CalledProcessError(1, ["git", "merge"])
            return real_git(root, *args, **kwargs)

        with patch.object(updater, "_git", side_effect=fail_only_at_merge):
            with self.assertRaises(subprocess.CalledProcessError):
                update_git(self.local, PROTECTED_NAMES)
        self.assertEqual(self.git(self.local, "rev-parse", "HEAD").stdout, old)
        self.assertEqual((self.local / "MANIFEST.in").read_bytes(), b"restore me")

    def test_changed_branch_or_upstream_is_rejected_at_the_same_commit(self):
        head = self.git(self.local, "rev-parse", "HEAD").stdout.strip()
        refs = ("refs/heads/main", "refs/remotes/origin/main")
        for changed in (("refs/heads/another", refs[1]), (refs[0], "refs/remotes/origin/other")):
            with self.subTest(changed=changed), patch.object(updater, "_tracking_refs", return_value=changed):
                with self.assertRaisesRegex(ValueError, "zwischenzeitlich geändert"):
                    updater._check_update_context(self.local, refs, head)
        self.assertEqual(self.git(self.local, "rev-parse", "HEAD").stdout.strip(), head)
        self.assertEqual([], self.backups())

    def test_update_stops_before_backup_when_tracking_context_changes_after_fetch(self):
        self.change_remote("MANIFEST.in", b"upstream manifest")
        untracked = self.local / "MANIFEST.in"
        untracked.write_bytes(b"keep this local file")
        refs = updater._tracking_refs(self.local)
        with patch.object(updater, "_tracking_refs", side_effect=[refs, refs, (refs[0], "refs/remotes/origin/other")]):
            with self.assertRaisesRegex(ValueError, "zwischenzeitlich geändert"):
                update_git(self.local, PROTECTED_NAMES)
        self.assertEqual(b"keep this local file", untracked.read_bytes())
        self.assertEqual([], self.backups())

    def test_source_archive_cannot_overlay_a_git_worktree(self):
        with self.assertRaisesRegex(ValueError, "Git-Klon"):
            apply_archive(self.local, self.root / "absent.zip", "test", "main", 0)

if __name__ == "__main__":
    unittest.main()

