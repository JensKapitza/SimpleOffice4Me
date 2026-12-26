import io
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from app.software_distribution import (
    SoftwareDistributionStore,
    apply_release_archive,
    build_release_archive,
    clone_release_archive,
    inspect_release_archive,
    is_newer_release,
    local_release_info,
)


def _source(root: Path, *, revision: str, epoch: int, value: str = "v1") -> Path:
    source = root / "source"
    source.mkdir()
    (source / "app").mkdir()
    (source / "app" / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
    (source / "pyproject.toml").write_text('[project]\nname="simpleoffice4me"\nversion="1.2.3"\n', encoding="utf-8")
    (source / "app.txt").write_text(value + "\n", encoding="utf-8")
    (source / ".simpleoffice-release.json").write_text(
        json.dumps({"revision": revision, "branch": "main", "build_epoch": epoch, "commit_count": epoch}),
        encoding="utf-8",
    )
    return source


def _advance(source: Path, *, revision: str, epoch: int, value: str) -> None:
    (source / "app.txt").write_text(value + "\n", encoding="utf-8")
    (source / ".simpleoffice-release.json").write_text(
        json.dumps({"revision": revision, "branch": "main", "build_epoch": epoch, "commit_count": epoch}),
        encoding="utf-8",
    )


class SoftwareDistributionTests(unittest.TestCase):
    def test_release_order_prefers_version_then_build_identity(self):
        current = {"version": "1.2.3", "commit_count": 10, "build_epoch": 100, "revision": "a"}
        self.assertTrue(is_newer_release({"version": "1.2.4", "commit_count": 1, "build_epoch": 1}, current))
        self.assertTrue(is_newer_release({"version": "1.2.3", "commit_count": 11, "build_epoch": 90}, current))
        self.assertFalse(is_newer_release({"version": "1.2.3", "commit_count": 9, "build_epoch": 200}, current))
        self.assertTrue(is_newer_release({"version": "1.2.3", "commit_count": 10, "build_epoch": 100, "revision": "b"}, current))

    def test_project_version_reader_works_without_git(self):
        with tempfile.TemporaryDirectory() as temp:
            source = _source(Path(temp), revision="a" * 40, epoch=100)
            self.assertEqual("1.2.3", local_release_info(source)["version"])

    def test_build_clone_and_inspect_require_no_git_process(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = _source(root, revision="a" * 40, epoch=100)
            archive = root / "release.zip"
            with mock.patch("app.software_distribution_core.subprocess.run", side_effect=AssertionError("external process not expected")):
                built = build_release_archive(archive, root=source)
                checked = inspect_release_archive(archive)
                target = root / "target"
                result = clone_release_archive(archive, target)
            self.assertEqual(built["archive_sha256"], checked["archive_sha256"])
            self.assertEqual("file-payload-v2", built["repository"]["format"])
            self.assertEqual("v1\n", (target / "app.txt").read_text(encoding="utf-8"))
            self.assertEqual("1.2.3", result["release"]["version"])
            self.assertFalse((target / ".git").exists())

    def test_update_replaces_program_files_and_preserves_runtime_state(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = _source(root, revision="a" * 40, epoch=100)
            first = root / "first.zip"
            build_release_archive(first, root=source)
            target = root / "target"
            clone_release_archive(first, target)
            (target / "instance").mkdir()
            (target / "instance" / "settings.json").write_text("local", encoding="utf-8")
            (target / ".venv").mkdir()
            (target / ".venv" / "keep.txt").write_text("venv", encoding="utf-8")

            _advance(source, revision="b" * 40, epoch=200, value="v2")
            second = root / "second.zip"
            build_release_archive(second, root=source)
            result = apply_release_archive(second, root=target, install_dependencies=False)
            self.assertEqual("b" * 40, result["new_revision"])
            self.assertEqual("v2\n", (target / "app.txt").read_text(encoding="utf-8"))
            self.assertEqual("local", (target / "instance" / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual("venv", (target / ".venv" / "keep.txt").read_text(encoding="utf-8"))
            self.assertFalse((target / ".git").exists())

    def test_update_rejects_downgrade(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = _source(root, revision="a" * 40, epoch=100)
            old = root / "old.zip"
            build_release_archive(old, root=source)
            target = root / "target"
            clone_release_archive(old, target)
            _advance(source, revision="b" * 40, epoch=200, value="v2")
            new = root / "new.zip"
            build_release_archive(new, root=source)
            apply_release_archive(new, root=target, install_dependencies=False)
            with self.assertRaisesRegex(ValueError, "nicht neuer"):
                apply_release_archive(old, root=target, install_dependencies=False)

    def test_self_deploy_contains_only_program_helpers_and_preserves_local_database(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = _source(root, revision="a" * 40, epoch=100)
            (source / "database").mkdir()
            (source / "database" / "README").write_text("program helper v1")
            (source / "database" / "local.sqlite").write_bytes(b"synthetic sender state")
            first = root / "first.zip"
            built = build_release_archive(first, root=source)
            self.assertEqual(["database/README"], [item["path"] for item in built["payload"]["files"] if item["path"].startswith("database/")])
            store = SoftwareDistributionStore(root / "federation-documents")
            stored = store.releases / (built["archive_sha256"] + ".zip")
            stored.write_bytes(first.read_bytes())
            state = store._read()
            state["releases"] = [built]
            store._save(state)
            self.assertEqual(built["archive_sha256"], store.latest()["archive_sha256"])
            self.assertEqual(stored, store.release_path(built["archive_sha256"]))
            from flask import Flask
            from app.federation_software_http import bp
            api = Flask(__name__)
            api.config.update(TESTING=True, DOCUMENT_ROOT=str(store.document_root))
            api.register_blueprint(bp)
            client = api.test_client()
            base = "/federation/v1/software/releases/" + built["archive_sha256"]
            from app.software_artifacts import SoftwareArtifactStore
            sample = b"synthetic installer bytes"
            artifact = SoftwareArtifactStore(store.document_root).cache_stream(io.BytesIO(sample), "SimpleOffice4Me.apk")
            artifact_url = "/federation/v1/software/artifacts/" + artifact["sha256"]
            with mock.patch("app.federation_software_http._authorized", return_value=False):
                self.assertEqual(401, client.get(base + "/blob").status_code)
            with mock.patch("app.federation_software_http._authorized", return_value=True):
                self.assertEqual(200, client.get("/federation/v1/software/releases/current").status_code)
                self.assertEqual(first.read_bytes(), client.get(base + "/blob").data)
                self.assertEqual(200, client.head(base + "/blob").status_code)
                chunk = client.get(base + "/chunks/0")
                self.assertEqual(206, chunk.status_code)
                self.assertEqual(first.read_bytes(), chunk.data)
                self.assertEqual(404, client.get(base + "/chunks/999999").status_code)
                self.assertEqual(sample, client.get(artifact_url + "/blob").data)
                chunk = client.get(artifact_url + "/chunks/0")
                self.assertEqual(206, chunk.status_code)
                self.assertEqual(sample, chunk.data)
            target = root / "target"
            clone_release_archive(first, target)
            self.assertFalse((target / "database/local.sqlite").exists())
            stage = root / "installer"
            stage.mkdir()
            with zipfile.ZipFile(first) as package:
                for name in ("release.json", "release-package.zip", "INSTALL.py"):
                    (stage / name).write_bytes(package.read(name))
            installer_target = root / "installer-target"
            subprocess.run([sys.executable, str(stage / "INSTALL.py"), str(installer_target)],
                           check=True, capture_output=True, timeout=10)
            self.assertEqual("program helper v1", (installer_target / "database/README").read_text())
            self.assertFalse((installer_target / "database/local.sqlite").exists())
            (target / "database/local.sqlite").write_bytes(b"synthetic target state")
            (target / "database/documents").mkdir()
            (target / "database/documents/example.txt").write_bytes(b"original target document")
            _advance(source, revision="b" * 40, epoch=200, value="v2")
            (source / "database/README").write_text("program helper v2")
            second = root / "second.zip"
            build_release_archive(second, root=source)
            apply_release_archive(second, root=target, install_dependencies=False)
            self.assertEqual(b"synthetic target state", (target / "database/local.sqlite").read_bytes())
            self.assertEqual(b"original target document", (target / "database/documents/example.txt").read_bytes())
            self.assertEqual("program helper v2", (target / "database/README").read_text())

    def test_copy_failure_keeps_previous_program_tree(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = _source(root, revision="a" * 40, epoch=100)
            first = root / "first.zip"
            build_release_archive(first, root=source)
            target = root / "target"
            clone_release_archive(first, target)
            old_marker = (target / ".simpleoffice-release.json").read_bytes()
            _advance(source, revision="b" * 40, epoch=200, value="v2")
            second = root / "second.zip"
            build_release_archive(second, root=source)
            with mock.patch("app.software_distribution_core.shutil.copytree", side_effect=OSError("synthetic copy failure")):
                with self.assertRaises(OSError):
                    apply_release_archive(second, root=target, install_dependencies=False)
            self.assertEqual("VALUE = 1\n", (target / "app/module.py").read_text())
            self.assertEqual(old_marker, (target / ".simpleoffice-release.json").read_bytes())

    def test_old_payload_with_unmanaged_data_is_rejected_before_target_change(self):
        from app.software_distribution_core import _payload_sources

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = _source(root, revision="a" * 40, epoch=100)
            first = root / "first.zip"
            build_release_archive(first, root=source)
            target = root / "target"
            clone_release_archive(first, target)
            old_marker = (target / ".simpleoffice-release.json").read_bytes()
            _advance(source, revision="b" * 40, epoch=200, value="v2")
            (source / "database").mkdir()
            old_fixture = source / "database/local.sqlite"
            old_fixture.write_bytes(b"synthetic sender state")
            files = _payload_sources(source) + [old_fixture]
            legacy = root / "legacy.zip"
            # Model a previously produced payload, with synthetic-only content.
            with mock.patch("app.software_distribution_core._payload_sources", return_value=files), \
                    mock.patch("app.software_distribution_core._check_payload_data_boundary"):
                old_release = build_release_archive(legacy, root=source)
            with self.assertRaisesRegex(ValueError, "nicht verwaltete Dateien"):
                inspect_release_archive(legacy)
            with self.assertRaisesRegex(ValueError, "nicht verwaltete Dateien"):
                apply_release_archive(legacy, root=target, install_dependencies=False)
            self.assertEqual("v1\n", (target / "app.txt").read_text())
            self.assertEqual(old_marker, (target / ".simpleoffice-release.json").read_bytes())
            with zipfile.ZipFile(legacy) as package:
                stage = root / "stage"
                stage.mkdir()
                for name in ("release.json", "release-package.zip", "INSTALL.py"):
                    (stage / name).write_bytes(package.read(name))
            new_target = root / "installer-target"
            run = subprocess.run([sys.executable, str(stage / "INSTALL.py"), str(new_target)],
                                 capture_output=True, text=True, timeout=10)
            self.assertNotEqual(run.returncode, 0)
            self.assertFalse(new_target.exists())
            # Previously built software offers must remain non-distributable.
            store = SoftwareDistributionStore(root / "federation-documents")
            legacy_copy = store.releases / (old_release["archive_sha256"] + ".zip")
            legacy_copy.write_bytes(legacy.read_bytes())
            state = store._read()
            state["releases"] = [old_release]
            store._save(state)
            self.assertIsNone(store.latest())
            with self.assertRaisesRegex(ValueError, "nicht verwaltete Dateien"):
                store.release_path(old_release["archive_sha256"])
            from flask import Flask
            from app.federation_software_http import bp
            api = Flask(__name__)
            api.config.update(TESTING=True, DOCUMENT_ROOT=str(store.document_root))
            api.register_blueprint(bp)
            client = api.test_client()
            base = "/federation/v1/software/releases"
            with mock.patch("app.federation_software_http._authorized", return_value=True):
                self.assertEqual(404, client.get(base + "/current").status_code)
                for suffix in ("/blob", "/manifest", "/chunks/0"):
                    self.assertEqual(404, client.get(base + "/" + old_release["archive_sha256"] + suffix).status_code)

    def test_metadata_failure_restores_program_and_leaves_existing_data(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = _source(root, revision="a" * 40, epoch=100)
            first = root / "first.zip"
            build_release_archive(first, root=source)
            target = root / "target"
            clone_release_archive(first, target)
            (target / "database").mkdir()
            (target / "database/local.sqlite").write_bytes(b"synthetic data")
            marker = target / ".simpleoffice-release.json"
            old_marker = marker.read_bytes()
            _advance(source, revision="b" * 40, epoch=200, value="v2")
            second = root / "second.zip"
            build_release_archive(second, root=source)
            original = Path.replace
            def replace(path, new):
                if Path(new) == marker:
                    raise OSError("synthetic marker failure")
                return original(path, new)
            with mock.patch.object(Path, "replace", replace):
                with self.assertRaisesRegex(OSError, "marker failure"):
                    apply_release_archive(second, root=target, install_dependencies=False)
            self.assertEqual(old_marker, marker.read_bytes())
            self.assertEqual("v1\n", (target / "app.txt").read_text())
            self.assertEqual(b"synthetic data", (target / "database/local.sqlite").read_bytes())

    def test_incomplete_rollback_preserves_recovery_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = _source(root, revision="a" * 40, epoch=100)
            first = root / "first.zip"
            build_release_archive(first, root=source)
            target = root / "target"
            clone_release_archive(first, target)
            _advance(source, revision="b" * 40, epoch=200, value="v2")
            second = root / "second.zip"
            build_release_archive(second, root=source)
            with mock.patch("app.software_distribution_core.shutil.copytree", side_effect=OSError("synthetic copy failure")), \
                    mock.patch("app.software_distribution_core._restore", side_effect=OSError("synthetic restore failure")):
                with self.assertRaisesRegex(RuntimeError, "Sicherung erhalten"):
                    apply_release_archive(second, root=target, install_dependencies=False)
            work, = root.glob("simpleoffice-apply-*")
            self.assertEqual("VALUE = 1\n", (work / "backup/app/module.py").read_text())

    def test_outer_archive_rejects_unexpected_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = _source(root, revision="a" * 40, epoch=100)
            good = root / "good.zip"
            build_release_archive(good, root=source)
            bad = root / "bad.zip"
            with zipfile.ZipFile(good, "r") as source_zip, zipfile.ZipFile(bad, "w") as target_zip:
                for item in source_zip.infolist():
                    target_zip.writestr(item, source_zip.read(item))
                target_zip.writestr("../escape", "bad")
            with self.assertRaisesRegex(ValueError, "unsicheren Pfad|unerwarteten Eintrag"):
                inspect_release_archive(bad)

    def test_payload_tampering_is_detected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = _source(root, revision="a" * 40, epoch=100)
            good = root / "good.zip"
            build_release_archive(good, root=source)
            bad = root / "bad.zip"
            with zipfile.ZipFile(good, "r") as source_zip, zipfile.ZipFile(bad, "w") as target_zip:
                for item in source_zip.infolist():
                    data = source_zip.read(item)
                    if item.filename == "release-package.zip":
                        data += b"tampered"
                    target_zip.writestr(item, data)
            with self.assertRaisesRegex(ValueError, "Payload-Archiv-Hash"):
                inspect_release_archive(bad)

    def test_offer_state_marks_new_version_available(self):
        with tempfile.TemporaryDirectory() as temp:
            store = SoftwareDistributionStore(Path(temp) / "documents")
            offer = store.record_offer(
                "peer-a",
                {
                    "release": {"version": "999.0.0", "revision": "abc", "commit_count": 1, "build_epoch": 1},
                    "bundle": {"sha256": "a" * 64, "size": 123},
                },
            )
            self.assertEqual("available", offer["status"])
            self.assertEqual("peer-a", store.offers()[0]["peer_id"])

    def test_self_deploy_script_contains_no_git_rollback(self):
        script = (Path(__file__).resolve().parents[1] / "tools" / "self_deploy.py").read_text(encoding="utf-8")
        self.assertNotIn("git reset", script)
        self.assertNotIn("git clone", script)
        self.assertNotIn("git fetch", script)
        self.assertNotIn("git bundle", script)


if __name__ == "__main__":
    unittest.main()
