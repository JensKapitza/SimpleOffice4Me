import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from tools.release_updater import _extract, apply_archive


def _archive(path: Path, files: dict[str, str]) -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as package:
        for name, content in files.items():
            package.writestr(f"SimpleOffice4Me-test/{name}", content)


class ReleaseUpdaterTest(unittest.TestCase):
    def test_update_replaces_program_files_and_preserves_runtime_state(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "install"
            root.mkdir()
            (root / "app").mkdir()
            (root / "app" / "old.py").write_text("old", encoding="utf-8")
            (root / "instance").mkdir()
            (root / "instance" / "simpleoffice.json").write_text("private", encoding="utf-8")
            (root / ".venv").mkdir()
            (root / ".venv" / "marker").write_text("keep", encoding="utf-8")
            archive = Path(temp) / "update.zip"
            _archive(
                archive,
                {
                    "pyproject.toml": '[project]\nname="simpleoffice4me"\nversion="2.0.0"\n',
                    "app/new.py": "new",
                    "update.sh": "#!/bin/sh\n",
                },
            )

            release = apply_archive(root, archive, "a" * 40, "main", 1234)

            self.assertFalse((root / "app" / "old.py").exists())
            self.assertEqual("new", (root / "app" / "new.py").read_text(encoding="utf-8"))
            self.assertEqual("private", (root / "instance" / "simpleoffice.json").read_text(encoding="utf-8"))
            self.assertEqual("keep", (root / ".venv" / "marker").read_text(encoding="utf-8"))
            self.assertEqual("2.0.0", release["version"])
            saved = json.loads((root / ".simpleoffice-release.json").read_text(encoding="utf-8"))
            self.assertEqual("https-source-archive", saved["update_mode"])
            self.assertEqual("a" * 40, saved["revision"])

    def test_archive_path_traversal_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            archive_path = Path(temp) / "bad.zip"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("SimpleOffice4Me-test/pyproject.toml", "[project]\nversion='1.0.0'\n")
                archive.writestr("SimpleOffice4Me-test/app/x.py", "x")
                archive.writestr("SimpleOffice4Me-test/../escape.txt", "bad")
            destination = Path(temp) / "out"
            with self.assertRaisesRegex(ValueError, "unsicheren Pfad"):
                _extract(archive_path, destination)
            self.assertFalse((Path(temp) / "escape.txt").exists())

    def test_copy_failure_rolls_back_existing_program_tree(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "install"
            root.mkdir()
            (root / "app").mkdir()
            (root / "app" / "stable.py").write_text("stable", encoding="utf-8")
            (root / "pyproject.toml").write_text('[project]\nversion="1.0.0"\n', encoding="utf-8")
            archive = Path(temp) / "update.zip"
            _archive(
                archive,
                {
                    "pyproject.toml": '[project]\nversion="2.0.0"\n',
                    "app/new.py": "new",
                },
            )
            with patch("tools.release_updater.shutil.copytree", side_effect=OSError("copy failed")):
                with self.assertRaises(OSError):
                    apply_archive(root, archive, "b" * 40, "main", 1234)
            self.assertEqual("stable", (root / "app" / "stable.py").read_text(encoding="utf-8"))
            self.assertFalse((root / "app" / "new.py").exists())

    def test_metadata_finalization_failure_preserves_previous_installation(self):
        for failure in ("write", "replace"):
            for existing in (True, False):
                with self.subTest(failure=failure, existing=existing), tempfile.TemporaryDirectory() as temp:
                    root = Path(temp) / "install"
                    root.mkdir()
                    (root / "app").mkdir()
                    (root / "app" / "stable.py").write_text("stable", encoding="utf-8")
                    (root / "pyproject.toml").write_text('[project]\nversion="1.0.0"\n', encoding="utf-8")
                    (root / "instance").mkdir()
                    (root / "instance" / "private.txt").write_text("keep", encoding="utf-8")
                    marker = root / ".simpleoffice-release.json"
                    old_marker = b'{"revision":"old"}\n'
                    if existing:
                        marker.write_bytes(old_marker)
                    archive = Path(temp) / "update.zip"
                    _archive(archive, {"pyproject.toml": '[project]\nversion="2.0.0"\n',
                                       "app/new.py": "new", "new.sh": "new"})
                    original_write = Path.write_text
                    original_replace = Path.replace

                    def write(path, *args, **kwargs):
                        if failure == "write" and path.name == ".simpleoffice-release.json.tmp":
                            raise OSError("marker write failed")
                        return original_write(path, *args, **kwargs)

                    def replace(path, target):
                        if failure == "replace" and Path(target) == marker:
                            raise OSError("marker replace failed")
                        return original_replace(path, target)

                    with patch.object(Path, "write_text", write), patch.object(Path, "replace", replace):
                        with self.assertRaisesRegex(OSError, "marker .* failed"):
                            apply_archive(root, archive, "b" * 40, "main", 1234)
                    self.assertEqual("stable", (root / "app" / "stable.py").read_text())
                    self.assertIn('version="1.0.0"', (root / "pyproject.toml").read_text())
                    self.assertEqual("keep", (root / "instance" / "private.txt").read_text())
                    self.assertFalse((root / "app" / "new.py").exists())
                    self.assertFalse((root / "new.sh").exists())
                    self.assertEqual(existing, marker.exists())
                    if existing:
                        self.assertEqual(old_marker, marker.read_bytes())
                    self.assertFalse((root / ".simpleoffice-release.json.tmp").exists())

    def test_failed_rollback_retains_recovery_backup(self):
        for failure in ("copy", "marker"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temp:
                root = Path(temp) / "install"
                root.mkdir()
                (root / "app").mkdir()
                (root / "app" / "stable.py").write_text("stable", encoding="utf-8")
                (root / "pyproject.toml").write_text('[project]\nversion="1.0.0"\n', encoding="utf-8")
                marker = root / ".simpleoffice-release.json"
                marker.write_text("old", encoding="utf-8")
                archive = Path(temp) / "update.zip"
                _archive(archive, {"pyproject.toml": '[project]\nversion="2.0.0"\n', "app/new.py": "new"})
                import shutil
                original_rename = Path.rename
                original_replace = Path.replace
                original_copytree = shutil.copytree

                def rename(path, target):
                    if path.name == "app" and path.parent.name == "backup":
                        raise OSError("restore failed")
                    return original_rename(path, target)

                def replace(path, target):
                    if failure == "marker" and Path(target) == marker:
                        raise OSError("marker failed")
                    return original_replace(path, target)

                def copytree(source, target, *args, **kwargs):
                    if failure == "copy" and Path(target) == root / "app":
                        raise OSError("copy failed")
                    return original_copytree(source, target, *args, **kwargs)

                with patch.object(Path, "rename", rename), patch.object(Path, "replace", replace), \
                        patch("tools.release_updater.shutil.copytree", side_effect=copytree):
                    with self.assertRaisesRegex(RuntimeError, "Wiederherstellung"):
                        apply_archive(root, archive, "b" * 40, "main", 1234)
                preserved = list(Path(temp).glob("simpleoffice-update-*/backup/app/stable.py"))
                self.assertEqual(1, len(preserved))
                self.assertEqual("stable", preserved[0].read_text())
                self.assertEqual("old", marker.read_text())

    def test_portable_update_preserves_database_and_only_refreshes_known_assets(self):
        for fail_marker in (False, True):
            with self.subTest(fail_marker=fail_marker), tempfile.TemporaryDirectory() as temp:
                root = Path(temp) / "install"
                root.mkdir()
                (root / "app").mkdir()
                (root / "app" / "old.py").write_text("old")
                (root / "pyproject.toml").write_text('[project]\nversion="1"\n')
                existing = {"database/my.sqlite": b"private sqlite", "database/translation.sqlite": b"translations",
                            "database/documents/invoice.pdf": b"original", "database/documents/.simpleoffice-meta/index.json": b"metadata",
                            "database/files/private.bin": b"file", "database/unknown.txt": b"user",
                            "database/no-dict.cfg": b"old config"}
                for name, value in existing.items():
                    target = root / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(value)
                archive = Path(temp) / "update.zip"
                _archive(archive, {"pyproject.toml": '[project]\nversion="2"\n', "app/new.py": "new",
                                   "database/my.sqlite": "not a user database",
                                   "database/documents/.simpleoffice-meta/index.json": "not metadata",
                                   "database/no-dict.cfg": "new config", "database/textcleaner": "new helper",
                                   "database/unknown.txt": "not user data", "database/extra.file": "not a managed helper"})
                original_replace = Path.replace
                def replace(path, target):
                    if fail_marker and Path(target) == root / ".simpleoffice-release.json":
                        raise OSError("marker failed")
                    return original_replace(path, target)
                with patch.object(Path, "replace", replace):
                    if fail_marker:
                        with self.assertRaises(OSError):
                            apply_archive(root, archive, "b" * 40, "main", 1234)
                    else:
                        apply_archive(root, archive, "b" * 40, "main", 1234)
                for name, value in existing.items():
                    if name == "database/no-dict.cfg" and not fail_marker:
                        value = b"new config"
                    self.assertEqual(value, (root / name).read_bytes(), name)
                self.assertEqual(not fail_marker, (root / "database/textcleaner").exists())
                self.assertFalse((root / "database/extra.file").exists())

    def test_portable_update_rejects_non_directory_database_target(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "install"
            root.mkdir()
            (root / "app").mkdir()
            (root / "app" / "old.py").write_text("old")
            (root / "pyproject.toml").write_text('[project]\nversion="1"\n')
            (root / "database").write_text("must not replace")
            archive = Path(temp) / "update.zip"
            _archive(archive, {"pyproject.toml": '[project]\nversion="2"\n', "app/new.py": "new",
                               "database/no-dict.cfg": "new config"})
            with self.assertRaises(ValueError):
                apply_archive(root, archive, "b" * 40, "main", 1234)
            self.assertEqual("must not replace", (root / "database").read_text())
            self.assertEqual("old", (root / "app" / "old.py").read_text())

    def test_portable_update_initializes_only_known_database_helpers(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "install"
            root.mkdir()
            archive = Path(temp) / "update.zip"
            _archive(archive, {"pyproject.toml": '[project]\nversion="2"\n', "app/new.py": "new",
                               "database/no-dict.cfg": "config", "database/my.sqlite": "not runtime data",
                               "database/documents/example.pdf": "not a runtime document"})
            apply_archive(root, archive, "b" * 40, "main", 1234)
            self.assertEqual(["no-dict.cfg"], sorted(item.name for item in (root / "database").iterdir()))

    def test_portable_update_refuses_nonregular_helper_target(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "install"
            root.mkdir()
            (root / "app").mkdir()
            (root / "app/old.py").write_text("old")
            (root / "database/no-dict.cfg").mkdir(parents=True)
            (root / "database/no-dict.cfg/local.txt").write_text("keep")
            archive = Path(temp) / "update.zip"
            _archive(archive, {"pyproject.toml": '[project]\nversion="2"\n', "app/new.py": "new",
                               "database/no-dict.cfg": "config"})
            with self.assertRaises(ValueError):
                apply_archive(root, archive, "b" * 40, "main", 1234)
            self.assertEqual("keep", (root / "database/no-dict.cfg/local.txt").read_text())
            self.assertEqual("old", (root / "app/old.py").read_text())


if __name__ == "__main__":
    unittest.main()
