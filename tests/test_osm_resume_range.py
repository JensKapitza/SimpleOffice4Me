"""Regression coverage for validating OSM resumed downloads before publication."""
import errno
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from app import osm_address_storage
from app.osm_address_storage import LocalAddressIndex, _resume_range


URL = "https://download.geofabrik.de/europe/germany/germany-261206.osm.pbf"
TAG = '"version-a"'


def _seed_partial(path):
    path.write_bytes(b"a" * 1024)
    path.with_suffix(".snapshot.json").write_text(json.dumps({"version": 1, "url": URL, "etag": TAG}))


def _patch_retry_clock():
    # Patch the module's clock reference, not the shared stdlib time.sleep.
    return patch("app.osm_address_storage.time", wraps=time, sleep=MagicMock())


class OsmResumeRangeTests(unittest.TestCase):
    def test_retry_clock_mock_is_local_to_osm_storage(self):
        original_sleep = time.sleep
        with _patch_retry_clock() as clock:
            self.assertIs(time.sleep, original_sleep)
            self.assertIs(osm_address_storage.time, clock)
            time.sleep(0)
            clock.sleep.assert_not_called()
            osm_address_storage.time.sleep(1)
            clock.sleep.assert_called_once_with(1)
        self.assertIs(osm_address_storage.time, time)

    def test_valid_ranges(self):
        for headers in (
            {"Content-Range": "bytes 1024-2047/2048", "Content-Length": "1024"},
            {"Content-Range": "bytes 1024-2047/2048"},
        ):
            with self.subTest(headers=headers):
                self.assertEqual((2048, 2048), _resume_range(headers, 1024))
        self.assertEqual((1536, 2048), _resume_range({"Content-Range": "bytes 1024-1535/2048"}, 1024))

    def test_invalid_ranges(self):
        for headers, offset in (
            ({}, 1024),
            ({"Content-Range": "bytes 0-1023/2048"}, 1024),
            ({"Content-Range": "bytes 1025-2047/2048"}, 1024),
            ({"Content-Range": "bytes 1024-2048/2048"}, 1024),
            ({"Content-Range": "bytes 1024-1023/2048"}, 1024),
            ({"Content-Range": "bytes 1024-2047/*"}, 1024),
            ({"Content-Range": "bytes 1024-2047/2048", "Content-Length": "2048"}, 1024),
            ({"Content-Range": "bytes 0-2047/2048"}, 0),
        ):
            with self.subTest(headers=headers, offset=offset), self.assertRaises(ValueError):
                _resume_range(headers, offset)

    @staticmethod
    def _response(status, headers, body):
        response = MagicMock()
        response.__enter__.return_value = response
        response.__exit__.return_value = False
        response.status = status
        response.getcode.return_value = status
        response.headers = {"ETag": TAG, **headers}
        response.geturl.return_value = URL
        response.read.side_effect = [body, b""]
        return response

    def test_rejects_wrong_range_before_touching_partial_or_published_file(self):
        for headers in (
            {"Content-Range": "bytes 0-1023/2048", "Content-Length": "1024"},
            {"Content-Length": "1024"},
            {"Content-Range": "bytes 1024-2048/2048", "Content-Length": "1024"},
        ):
            with self.subTest(headers=headers), tempfile.TemporaryDirectory() as root:
                index = LocalAddressIndex(root)
                index.data_dir.mkdir(parents=True)
                target = index.data_dir / "germany-latest.osm.pbf"
                partial = index.data_dir / "germany-latest.osm.pbf.part"
                target.write_bytes(b"published")
                _seed_partial(partial)
                response = self._response(206, headers, b"b" * 1024)
                with patch.object(index, "region_info", return_value={"bytes": 2048}), patch(
                    "app.osm_address_storage._open_geofabrik", return_value=response
                ):
                    with self.assertRaisesRegex(ValueError, "OSM download returned"):
                        index.download_region("germany")
                response.read.assert_not_called()
                self.assertEqual(b"published", target.read_bytes())
                self.assertEqual(b"a" * 1024, partial.read_bytes())
                self.assertEqual("error", index._stored_status()["state"])

    def test_valid_resume_and_full_response_fallback_publish_expected_bytes(self):
        for status, headers, body, expected in (
            (206, {"Content-Range": "bytes 1024-2047/2048", "Content-Length": "1024"}, b"b" * 1024,
             b"a" * 1024 + b"b" * 1024),
            (200, {"Content-Length": "2048"}, b"c" * 2048, b"c" * 2048),
        ):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as root:
                index = LocalAddressIndex(root)
                index.data_dir.mkdir(parents=True)
                partial = index.data_dir / "germany-latest.osm.pbf.part"
                _seed_partial(partial)
                response = self._response(status, headers, body)
                with patch.object(index, "region_info", return_value={"bytes": 2048}), patch(
                    "app.osm_address_storage._open_geofabrik", return_value=response
                ) as open_source:
                    target = index.download_region("germany")
                self.assertEqual("bytes=1024-", open_source.call_args.args[0].get_header("Range"))
                self.assertEqual(expected, target.read_bytes())
                self.assertFalse(partial.exists())

    def test_validated_resume_stops_before_body_when_remaining_bytes_do_not_fit(self):
        for free in (1023, 1024):
            with self.subTest(free=free), tempfile.TemporaryDirectory() as root:
                index = LocalAddressIndex(root)
                index.data_dir.mkdir(parents=True)
                target = index.data_dir / "germany-latest.osm.pbf"
                target.write_bytes(b"published")
                partial = index.data_dir / "germany-latest.osm.pbf.part"
                _seed_partial(partial)
                response = self._response(206, {"Content-Range": "bytes 1024-2047/2048"}, b"b" * 1024)
                with patch.object(index, "region_info", return_value={"bytes": 4096}), patch(
                    "app.osm_address_storage._open_geofabrik", return_value=response
                ) as open_source, patch("app.osm_download_space.shutil.disk_usage",
                                        return_value=SimpleNamespace(free=free)) as disk:
                    if free == 1023:
                        with self.assertRaisesRegex(ValueError, "1024 bytes needed, 1023 bytes free"):
                            index.download_region("germany")
                        response.read.assert_not_called()
                        self.assertEqual(b"published", target.read_bytes())
                        self.assertEqual(b"a" * 1024, partial.read_bytes())
                        self.assertTrue(partial.with_suffix(".snapshot.json").exists())
                        self.assertEqual("error", index._stored_status()["state"])
                    else:
                        self.assertEqual(target, index.download_region("germany"))
                        self.assertEqual(b"a" * 1024 + b"b" * 1024, target.read_bytes())
                    disk.assert_called_once_with(index.data_dir)
                    open_source.assert_called_once()

    def test_unknown_size_skips_preflight_but_full_disk_does_not_retry(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(root)
            index.data_dir.mkdir(parents=True)
            target = index.data_dir / "germany-latest.osm.pbf"
            target.write_bytes(b"published")
            partial = index.data_dir / "germany-latest.osm.pbf.part"
            response = self._response(200, {}, b"b" * 2048)
            real_open = Path.open

            def disk_full(path, mode="r", *args, **kwargs):
                if path == partial and mode == "wb":
                    raise OSError(errno.ENOSPC, "simulated full volume")
                return real_open(path, mode, *args, **kwargs)

            with patch.object(index, "region_info", return_value={"bytes": 0}), patch(
                "app.osm_address_storage._open_geofabrik", return_value=response
            ) as open_source, patch("app.osm_download_space.shutil.disk_usage") as disk, patch(
                "app.osm_address_storage.Path.open", new=disk_full
            ):
                with self.assertRaisesRegex(ValueError, "Not enough disk space"):
                    index.download_region("germany")
            open_source.assert_called_once()
            disk.assert_not_called()
            self.assertEqual(b"published", target.read_bytes())
            self.assertEqual("error", index._stored_status()["state"])

    def test_full_destination_does_not_mask_download_error_when_progress_cannot_be_written(self):
        for error_number in {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}:
            with self.subTest(errno=error_number), tempfile.TemporaryDirectory() as root:
                index = LocalAddressIndex(root)
                index.data_dir.mkdir(parents=True)
                target = index.data_dir / "germany-latest.osm.pbf"
                target.write_bytes(b"published")
                response = self._response(200, {}, b"b" * 2048)
                response.read.side_effect = OSError(error_number, "download destination exhausted")
                actual_status = index._write_status

                def fail_error_status(**kwargs):
                    if kwargs["state"] in {"error", "retrying"}:
                        raise OSError(error_number, "status path exhausted")
                    return actual_status(**kwargs)

                with patch.object(index, "region_info", return_value={"bytes": 0}), patch(
                    "app.osm_address_storage._open_geofabrik", return_value=response
                ) as open_source, patch.object(index, "_write_status", side_effect=fail_error_status):
                    with self.assertRaisesRegex(ValueError, "Not enough disk space"):
                        index.download_region("germany")
                open_source.assert_called_once()
                self.assertEqual(b"published", target.read_bytes())

    def test_published_download_survives_full_completion_status_volume(self):
        for number in {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}:
            with self.subTest(errno=number), tempfile.TemporaryDirectory() as root:
                index = LocalAddressIndex(root)
                index.data_dir.mkdir(parents=True)
                target = index.data_dir / "germany-latest.osm.pbf"
                target.write_bytes(b"published")
                partial = index.data_dir / "germany-latest.osm.pbf.part"
                _seed_partial(partial)
                response = self._response(206, {"Content-Range": "bytes 1024-2047/2048"}, b"b" * 1024)
                actual_status = index._write_status

                def fail_completed(**fields):
                    if fields["state"] == "downloaded":
                        raise OSError(number, "status volume exhausted")
                    return actual_status(**fields)

                with patch.object(index, "region_info", return_value={"bytes": 2048}), patch(
                    "app.osm_address_storage._open_geofabrik", return_value=response
                ) as open_source, patch.object(index, "_write_status", side_effect=fail_completed), self.assertLogs(
                    "app.osm_download_space", "WARNING"
                ) as logs:
                    self.assertEqual(target, index.download_region("germany"))
                open_source.assert_called_once()
                self.assertIn("Kein neuer Download", " ".join(logs.output))
                self.assertEqual(b"a" * 1024 + b"b" * 1024, target.read_bytes())
                self.assertFalse(partial.exists())
                self.assertFalse(partial.with_suffix(".snapshot.json").exists())

    def test_published_download_survives_full_snapshot_cleanup(self):
        for number in {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}:
            with self.subTest(errno=number), tempfile.TemporaryDirectory() as root:
                index = LocalAddressIndex(root)
                index.data_dir.mkdir(parents=True)
                target = index.data_dir / "germany-latest.osm.pbf"
                target.write_bytes(b"published")
                partial = index.data_dir / "germany-latest.osm.pbf.part"
                _seed_partial(partial)
                identity = partial.with_suffix(".snapshot.json")
                saved_identity = identity.read_bytes()
                response = self._response(206, {"Content-Range": "bytes 1024-2047/2048"}, b"b" * 1024)
                real_unlink = Path.unlink

                def fail_completed_marker(path, *args, **kwargs):
                    if path == identity and not partial.exists():
                        raise OSError(number, "snapshot cleanup volume exhausted")
                    return real_unlink(path, *args, **kwargs)

                with patch.object(index, "region_info", return_value={"bytes": 2048}), patch(
                    "app.osm_address_storage._open_geofabrik", return_value=response
                ) as open_source, patch.object(Path, "unlink", new=fail_completed_marker), self.assertLogs(
                    "app.osm_download_space", "WARNING"
                ) as logs:
                    self.assertEqual(target, index.download_region("germany"))
                open_source.assert_called_once()
                self.assertIn("Snapshot-Marker", " ".join(logs.output))
                self.assertEqual(b"a" * 1024 + b"b" * 1024, target.read_bytes())
                self.assertFalse(partial.exists())
                self.assertEqual(saved_identity, identity.read_bytes())
                self.assertEqual("downloaded", index._stored_status()["state"])

                # A subsequent explicitly requested download must not resume
                # from the orphaned marker when its partial file is absent.
                response = self._response(200, {"Content-Length": "2048"}, b"c" * 2048)
                with patch.object(index, "region_info", return_value={"bytes": 2048}), patch(
                    "app.osm_address_storage._open_geofabrik", return_value=response
                ) as open_source:
                    self.assertEqual(target, index.download_region("germany"))
                self.assertIsNone(open_source.call_args.args[0].get_header("Range"))
                self.assertEqual(b"c" * 2048, target.read_bytes())
                self.assertFalse(identity.exists())

    def test_postpublication_permission_error_does_not_repeat_download(self):
        for stage in ("snapshot", "status"):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as root:
                index = LocalAddressIndex(root)
                index.data_dir.mkdir(parents=True)
                target = index.data_dir / "germany-latest.osm.pbf"
                target.write_bytes(b"published")
                identity = (index.data_dir / "germany-latest.osm.pbf.part").with_suffix(".snapshot.json")
                response = self._response(200, {"Content-Length": "2048"}, b"a" * 2048)
                real_unlink = Path.unlink
                actual_status = index._write_status

                def fail_completed_marker(path, *args, **kwargs):
                    if stage == "snapshot" and path == identity and target.read_bytes() == b"a" * 2048:
                        raise PermissionError(errno.EACCES, "snapshot cleanup denied")
                    return real_unlink(path, *args, **kwargs)

                def fail_completed_status(**fields):
                    if stage == "status" and fields["state"] == "downloaded":
                        raise PermissionError(errno.EACCES, "completion status denied")
                    return actual_status(**fields)

                with patch.object(index, "region_info", return_value={"bytes": 2048}), patch(
                    "app.osm_address_storage._open_geofabrik", return_value=response
                ) as open_source, patch.object(Path, "unlink", new=fail_completed_marker), patch.object(
                    index, "_write_status", side_effect=fail_completed_status
                ), _patch_retry_clock() as clock:
                    with self.assertRaises(PermissionError):
                        index.download_region("germany")
                open_source.assert_called_once()
                clock.sleep.assert_not_called()
                self.assertEqual(b"a" * 2048, target.read_bytes())
                status = index._stored_status()
                self.assertEqual("error", status["state"])
                self.assertEqual(2048, status["downloaded_bytes"])


    def test_oversized_full_body_is_not_published_or_retained(self):
        for size in (2048, 1024 * 1024):
            with self.subTest(size=size), tempfile.TemporaryDirectory() as root:
                index = LocalAddressIndex(root)
                index.data_dir.mkdir(parents=True)
                target = index.data_dir / "germany-latest.osm.pbf"
                partial = index.data_dir / "germany-latest.osm.pbf.part"
                target.write_bytes(b"published")
                response = self._response(200, {"Content-Length": str(size)}, b"")
                response.read.side_effect = [b"a" * size, b"!", b""]
                with patch.object(index, "region_info", return_value={"bytes": size}), patch(
                    "app.osm_address_storage._open_geofabrik", return_value=response
                ) as transport, _patch_retry_clock() as clock:
                    with self.assertRaisesRegex(ValueError, "exceeded its Content-Length"):
                        index.download_region("germany")
                transport.assert_called_once()
                clock.sleep.assert_not_called()
                self.assertEqual(b"published", target.read_bytes())
                self.assertEqual(b"", partial.read_bytes())
                status = index._stored_status()
                self.assertEqual("error", status["state"])
                self.assertEqual(0, status["downloaded_bytes"])

    def test_unknown_full_body_length_remains_supported(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(root)
            response = self._response(200, {}, b"a" * 2048)
            with patch.object(index, "region_info", return_value={"bytes": 0}), patch(
                "app.osm_address_storage._open_geofabrik", return_value=response
            ), patch("app.osm_download_space.shutil.disk_usage") as disk:
                target = index.download_region("germany")
            disk.assert_not_called()
            self.assertEqual(b"a" * 2048, target.read_bytes())
            self.assertEqual("downloaded", index._stored_status()["state"])

    def test_oversized_range_body_is_not_published_or_appended(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(root)
            index.data_dir.mkdir(parents=True)
            target = index.data_dir / "germany-latest.osm.pbf"
            partial = index.data_dir / "germany-latest.osm.pbf.part"
            target.write_bytes(b"published")
            _seed_partial(partial)
            response = self._response(206, {"Content-Range": "bytes 1024-2047/2048"}, b"b" * 1025)
            with patch.object(index, "region_info", return_value={"bytes": 2048}), patch(
                "app.osm_address_storage._open_geofabrik", return_value=response
            ):
                with self.assertRaisesRegex(ValueError, "exceeded its Content-Range"):
                    index.download_region("germany")
            self.assertEqual(b"published", target.read_bytes())
            self.assertEqual(b"a" * 1024, partial.read_bytes())

    def test_oversized_later_block_rolls_back_entire_response(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(root)
            index.data_dir.mkdir(parents=True)
            target = index.data_dir / "germany-latest.osm.pbf"
            partial = index.data_dir / "germany-latest.osm.pbf.part"
            target.write_bytes(b"published")
            _seed_partial(partial)
            end = 1024 + 1024 * 1024
            response = self._response(206, {"Content-Range": f"bytes 1024-{end - 1}/{end}"}, b"")
            response.read.side_effect = [b"b" * (1024 * 1024), b"!"]
            with patch.object(index, "region_info", return_value={"bytes": end}), patch(
                "app.osm_address_storage._open_geofabrik", return_value=response
            ):
                with self.assertRaisesRegex(ValueError, "exceeded its Content-Range"):
                    index.download_region("germany")
            self.assertEqual(b"published", target.read_bytes())
            self.assertEqual(b"a" * 1024, partial.read_bytes())
            status = index._stored_status()
            self.assertEqual("error", status["state"])
            self.assertEqual(1024, status["downloaded_bytes"])

    def test_full_destination_does_not_mask_download_error_when_partial_stat_fails(self):
        for number in {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}:
            with self.subTest(errno=number), tempfile.TemporaryDirectory() as root:
                index = LocalAddressIndex(root)
                index.data_dir.mkdir(parents=True)
                target = index.data_dir / "germany-latest.osm.pbf"
                target.write_bytes(b"published")
                partial = index.data_dir / "germany-latest.osm.pbf.part"
                _seed_partial(partial)
                response = self._response(206, {"Content-Range": "bytes 1024-2047/2048"}, b"")
                real_stat = Path.stat
                failed = False

                def fail_read(*args):
                    nonlocal failed
                    failed = True
                    raise OSError(number, "download destination exhausted")

                def fail_partial_stat(path, *args, **kwargs):
                    if failed and path == partial:
                        raise OSError(number, "partial metadata unavailable")
                    return real_stat(path, *args, **kwargs)

                response.read.side_effect = fail_read
                with patch.object(index, "region_info", return_value={"bytes": 2048}), patch(
                    "app.osm_address_storage._open_geofabrik", return_value=response
                ) as open_source, patch.object(Path, "stat", new=fail_partial_stat), self.assertLogs(
                    "app.osm_download_space", "WARNING"
                ):
                    with self.assertRaisesRegex(ValueError, "Not enough disk space"):
                        index.download_region("germany")
                open_source.assert_called_once()
                self.assertEqual(b"published", target.read_bytes())
                self.assertEqual(b"a" * 1024, partial.read_bytes())
                status = index._stored_status()
                self.assertEqual("error", status["state"])
                self.assertIsNone(status["downloaded_bytes"])
                self.assertIsNone(status["progress_percent"])

    def test_timeout_does_not_retry_when_failure_status_storage_is_full(self):
        for number in {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}:
            with self.subTest(errno=number), tempfile.TemporaryDirectory() as root:
                index = LocalAddressIndex(root)
                index.data_dir.mkdir(parents=True)
                target = index.data_dir / "germany-latest.osm.pbf"
                partial = index.data_dir / "germany-latest.osm.pbf.part"
                target.write_bytes(b"published")
                _seed_partial(partial)
                response = self._response(206, {"Content-Range": "bytes 1024-2047/2048"}, b"")
                failure = TimeoutError("network interrupted")
                response.read.side_effect = failure
                actual_status = index._write_status

                def fail_retry_status(**fields):
                    if fields["state"] in {"retrying", "error"}:
                        raise OSError(number, "status volume exhausted")
                    return actual_status(**fields)

                with patch.object(index, "region_info", return_value={"bytes": 2048}), patch(
                    "app.osm_address_storage._open_geofabrik", return_value=response
                ) as open_source, patch.object(index, "_write_status", side_effect=fail_retry_status), _patch_retry_clock() as clock, self.assertLogs("app.osm_download_space", "WARNING"):
                    with self.assertRaises(TimeoutError) as caught:
                        index.download_region("germany")
                self.assertIs(failure, caught.exception)
                open_source.assert_called_once()
                clock.sleep.assert_not_called()
                self.assertEqual(b"published", target.read_bytes())
                self.assertEqual(b"a" * 1024, partial.read_bytes())
