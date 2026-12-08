import tempfile
import unittest
from unittest.mock import patch

from app.osm_address_storage import LocalAddressIndex, SettingsStore
from tests import test_osm_resume_range as fixtures
from tests.test_osm_resume_range import TAG, URL, _seed_partial


class OsmResumeIdentityTests(unittest.TestCase):
    def invoke(self, index, reply):
        cfg = SettingsStore(index.root).settings()
        cfg["integrations"]["osm_download_retries"] = 1
        with patch.object(index, "region_info", return_value={"bytes":2048, "last_modified":"new-date"}), patch.object(
            SettingsStore, "settings", return_value=cfg
        ), patch("app.osm_address_storage._open_geofabrik", return_value=reply) as transport:
            try:
                return index.download_region("germany")
            finally:
                self.headers = transport.call_args.args[0]

    def test_interruption_then_new_daily_snapshot_restarts_same_length(self):
        with tempfile.TemporaryDirectory() as root:
            index = LocalAddressIndex(root)
            first = fixtures.OsmResumeRangeTests._response(200, {"Content-Length":"2048"}, b"a" * 1024)
            with self.assertRaises(TimeoutError):
                self.invoke(index, first)
            index = LocalAddressIndex(root)
            second = fixtures.OsmResumeRangeTests._response(200, {"Content-Length":"2048", "ETag":'"new"'}, b"b" * 2048)
            second.geturl.return_value = URL.replace("261206", "261207")
            self.assertEqual(self.invoke(index, second).read_bytes(), b"b" * 2048)
            self.assertEqual(TAG, self.headers.get_header("If-range"))
            self.assertFalse((index.data_dir / "germany-latest.osm.pbf.snapshot.json").exists())

    def test_partial_without_reliable_snapshot_requests_full_response(self):
        for invalid in (None, "not json", '{"version": 1, "etag": "weak"}'):
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as root:
                index = LocalAddressIndex(root)
                index.data_dir.mkdir(parents=True)
                part = index.data_dir / "germany-latest.osm.pbf.part"
                part.write_bytes(b"a" * 1024)
                if invalid:
                    part.with_suffix(".snapshot.json").write_text(invalid)
                full = fixtures.OsmResumeRangeTests._response(200, {"Content-Length":"2048"}, b"b" * 2048)
                self.assertEqual(self.invoke(index, full).read_bytes(), b"b" * 2048)
                self.assertFalse(self.headers.has_header("Range"))

    def test_mismatched_valid_ranges_never_append_or_replace(self):
        for url, tag in ((URL, '"new"'), (URL.replace("261206", "261207"), TAG), (URL, 'W/"weak"')):
            with self.subTest(url=url, tag=tag), tempfile.TemporaryDirectory() as root:
                index = LocalAddressIndex(root)
                index.data_dir.mkdir(parents=True)
                target = index.data_dir / "germany-latest.osm.pbf"
                target.write_bytes(b"published")
                part = target.with_suffix(".pbf.part")
                _seed_partial(part)
                reply = fixtures.OsmResumeRangeTests._response(206, {"Content-Length":"1024", "Content-Range":"bytes 1024-2047/2048", "ETag":tag}, b"b" * 1024)
                reply.geturl.return_value = url
                with self.assertRaisesRegex(ValueError, "changed snapshot"):
                    self.invoke(index, reply)
                reply.read.assert_not_called()
                self.assertEqual(b"a" * 1024, part.read_bytes())
                self.assertEqual(b"published", target.read_bytes())
