"""OSM space estimation without modifying partial or published files."""
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from app.osm_download_space import check_download_space


class OsmDownloadSpaceTests(unittest.TestCase):
    def test_restart_rejects_growth_that_cannot_fit_even_after_truncation(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            partial = directory / "extract.part"
            partial.write_bytes(b"a" * 1024)
            info = SimpleNamespace(st_size=1024, st_blocks=8)
            with patch.object(Path, "stat", return_value=info), patch(
                "app.osm_download_space.shutil.disk_usage", return_value=SimpleNamespace(free=1023)
            ):
                with self.assertRaisesRegex(ValueError, "1024 bytes needed, 1023 bytes free"):
                    check_download_space(directory, 5120, 0, partial)
            self.assertEqual(b"a" * 1024, partial.read_bytes())

    def test_restart_at_boundary_and_smaller_replacement_are_allowed(self):
        info = SimpleNamespace(st_size=1024, st_blocks=8)
        partial = Path("extract.part")
        with patch.object(Path, "stat", return_value=info), patch(
            "app.osm_download_space.shutil.disk_usage", return_value=SimpleNamespace(free=1024)
        ):
            check_download_space(Path("."), 5120, 0, partial)
        with patch.object(Path, "stat", return_value=info), patch(
            "app.osm_download_space.shutil.disk_usage", return_value=SimpleNamespace(free=0)
        ):
            check_download_space(Path("."), 2048, 0, partial)

    def test_restart_counts_allocated_blocks_not_sparse_logical_length(self):
        partial = Path("extract.part")
        info = SimpleNamespace(st_size=8192, st_blocks=2)
        with patch.object(Path, "stat", return_value=info), patch(
            "app.osm_download_space.shutil.disk_usage", return_value=SimpleNamespace(free=1024)
        ):
            with self.assertRaisesRegex(ValueError, "3072 bytes needed, 1024 bytes free"):
                check_download_space(Path("."), 4096, 0, partial)
            check_download_space(Path("."), 2048, 0, partial)

    def test_resume_and_new_download_still_require_remaining_bytes(self):
        with tempfile.TemporaryDirectory() as root, patch(
            "app.osm_download_space.shutil.disk_usage", return_value=SimpleNamespace(free=1023)
        ):
            partial = Path(root) / "extract.part"
            for resume in (1024, 0):
                with self.subTest(resume=resume), self.assertRaises(ValueError):
                    check_download_space(Path(root), 2048, resume, partial)

    def test_unknown_size_or_allocation_remains_advisory(self):
        partial = Path("extract.part")
        with patch.object(Path, "stat", return_value=SimpleNamespace(st_size=1024)) as stat, patch(
            "app.osm_download_space.shutil.disk_usage", side_effect=OSError
        ) as disk:
            check_download_space(Path("."), 0, 0, partial)
            stat.assert_not_called()
            check_download_space(Path("."), 2048, 0, partial)
            disk.assert_not_called()
        with patch.object(Path, "stat", side_effect=FileNotFoundError), patch(
            "app.osm_download_space.shutil.disk_usage", side_effect=OSError
        ) as disk:
            check_download_space(Path("."), 2048, 0, partial)
            disk.assert_called_once()
