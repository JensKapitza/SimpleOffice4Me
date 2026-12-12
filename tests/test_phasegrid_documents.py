"""Authenticated entry point and offline download for the independent archive."""
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.phasegrid_codec import LIMIT, unpack
from tests.test_phasegrid_codec import wave


class PhaseGridDocumentsTests(unittest.TestCase):
    def setUp(self):
        from tests.test_simpleoffice_file import SimpleOfficeFileRouteTests
        self.fixture = SimpleOfficeFileRouteTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.client = self.fixture.client

    def address(self, name, data):
        return self.fixture.address(name, data).removesuffix("/simpleoffice-file") + "/phasegrid"

    def test_summary_download_authorization_and_independent_helper(self):
        source = wave((257,), 18433)
        url = self.address("sensor.bin", source)
        cmp = self.client.get(url + "/compare")
        self.assertEqual(200, cmp.status_code)
        self.assertRegex(cmp.get_data(as_text=True), r"(?:Period|Periode) 257")
        self.assertIn(b'id="pg-round">1</dd>', cmp.data)
        packed = self.client.get(url + "/download")
        self.assertEqual(200, packed.status_code)
        self.assertEqual("private, no-store", packed.headers["Cache-Control"])
        self.assertIn("sensor.bin.phasegrid", packed.headers["Content-Disposition"])
        self.assertEqual(source, unpack(packed.data))
        helper = self.client.get("/documents/phasegrid/download/offline-decoder.html")
        self.assertEqual(200, helper.status_code)
        self.assertIn(b"sha256-", helper.data)
        self.assertNotIn(source[:128], helper.data)
        with patch("app.documents_routes_transfer.VirtualFileSystem.allows", return_value=False):
            for op in ("compare", "download"):
                self.assertEqual(404, self.client.get(url + "/" + op).status_code)
        from app import app
        self.assertNotEqual(200, app.test_client().get(url + "/download").status_code)
        large = self.address("large.bin", b"x" * (4 * 1024 * 1024 + 1))
        self.assertGreater(LIMIT, 4 * 1024 * 1024)  # App uses the existing lower document ceiling.
        self.assertEqual(413, self.client.get(large + "/download").status_code)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_PHASEGRID_BROWSER") == "1", "requires Chromium")
    def test_real_download_restores_offline_with_checksum_gate(self):
        from playwright.sync_api import expect, sync_playwright
        source = wave((67, 97), 98305)
        url = self.address("sensor.bin", source)
        bundle = self.client.get(url + "/download")
        self.assertEqual(200, bundle.status_code)
        html = self.client.get("/documents/phasegrid/download/offline-decoder.html").data
        self._verify_offline("sensor.bin", source, bundle.data, html, expect, sync_playwright)
        from tools.benchmark_simpleoffice_datalogger_archives import datalogger_fixture
        raw = datalogger_fixture('Mini-Station, "Innenraum"\r\nAnbau')
        url = self.address("logger.csv", raw)
        compared = self.client.get(url + "/compare").get_data(as_text=True)
        self.assertRegex(compared, r"(?:Logger: time grid|Datenlogger: Zeitraster)")
        logger = self.client.get(url + "/download")
        self.assertEqual(200, logger.status_code)
        self.assertEqual(3, logger.data[40])
        self._verify_offline("logger.csv", raw, logger.data, html, expect, sync_playwright)
        from tests.test_phasegrid_logger import hourly_fixture
        from tools.phasegrid_logger import HOW
        raw = hourly_fixture()
        logger = self.client.get(self.address("logger-gaps.csv", raw) + "/download")
        self.assertEqual(200, logger.status_code)
        self.assertEqual(3, logger.data[40])
        self.assertEqual(3_600_000_000, HOW.unpack_from(logger.data, 41)[4])
        self._verify_offline("logger-gaps.csv", raw, logger.data, html, expect, sync_playwright)
        print("simpleoffice_phasegrid_logger_offline_sha256=pass", flush=True)
        from tests.test_phasegrid_logger import precise_fixture
        raw = precise_fixture()
        url = self.address("logger-precision.csv", raw)
        compared = self.client.get(url + "/compare").get_data(as_text=True)
        self.assertRegex(compared, r"(?:exact decimal spellings|exakte Dezimalspuren)")
        logger = self.client.get(url + "/download")
        self.assertEqual(200, logger.status_code)
        self.assertEqual(b"PGC1", logger.data[41:45])
        self._verify_offline("logger-precision.csv", raw, logger.data, html, expect, sync_playwright)
        print("simpleoffice_phasegrid_precision_offline_sha256=pass", flush=True)

    def test_bundle_decoder_is_authenticated_self_contained_download(self):
        from app import app

        path = "/documents/phasegrid/download/offline-bundle.html"
        self.assertNotEqual(200, app.test_client().get(path).status_code)
        with self.client.get(path) as reply:
            self.assertEqual(200, reply.status_code)
            self.assertIn("simpleoffice-phasegrid-bundle-offline.html", reply.headers["Content-Disposition"])
            self.assertEqual("private, no-store", reply.headers["Cache-Control"])
            self.assertIn(b"sha256-", reply.data)
            self.assertIn(b"SimpleOfficePhaseGridCanvas", reply.data)
            self.assertNotIn(b"<script src=", reply.data)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_PHASEGRID_BROWSER") == "1", "requires Chromium")
    def test_bundle_decoder_restores_files_and_metadata_offline(self):
        from playwright.sync_api import expect, sync_playwright
        from tests.test_phasegrid_canvas_offline import fixture, forced_archive

        data = fixture()
        archive = forced_archive(data, "chain")
        broken = archive[:40] + bytes((archive[40] ^ 1,)) + archive[41:]
        url = "/documents/phasegrid/download/offline-bundle.html"
        with tempfile.TemporaryDirectory() as work, sync_playwright() as pw:
            root = Path(work)
            helper, good, bad = (root / n for n in ("helper.html", "valid.cvb", "invalid.cvb"))
            helper.write_bytes(self.client.get(url).data)
            good.write_bytes(archive)
            bad.write_bytes(broken)
            with pw.chromium.launch() as browser:
                ctx = browser.new_context(offline=True, accept_downloads=True)
                page = ctx.new_page()
                network = []
                page.on("request", lambda r: network.append(r.url) if r.url.startswith(("http://", "https://")) else None)
                page.goto(helper.as_uri())
                page.locator("#canvas-input").set_input_files(str(good))
                expect(page.locator("#canvas-state")).to_contain_text("3 Dateien erfolgreich geprüft")
                rows = page.locator("#canvas-results li")
                expect(rows).to_have_count(3)
                for i, (name, original, meta) in enumerate(data):
                    with page.expect_download() as downloaded:
                        rows.nth(i).locator(".canvas-file").click()
                    self.assertEqual(name, downloaded.value.suggested_filename)
                    self.assertEqual(original, downloaded.value.path().read_bytes())
                    if meta:
                        with page.expect_download() as downloaded:
                            rows.nth(i).locator(".canvas-meta").click()
                        self.assertEqual(meta, downloaded.value.path().read_bytes())
                    else:
                        expect(rows.nth(i).locator(".canvas-meta")).to_have_count(0)
                page.locator("#canvas-input").set_input_files(str(bad))
                expect(page.locator("#canvas-state")).to_contain_text("beschädigtes Archiv")
                expect(rows).to_have_count(0)
                self.assertEqual([], network)
        print("simpleoffice_phasegrid_bundle_offline_sha256=pass", flush=True)

    def _verify_offline(self, name, source, archive, html, expect, sync_playwright):
        with tempfile.TemporaryDirectory() as work, sync_playwright() as pw:
            p = Path(work)
            (p / "helper.html").write_bytes(html)
            packed = p / (name + ".phasegrid")
            packed.write_bytes(archive)
            corrupted = bytearray(archive)
            corrupted[8] ^= 1
            (p / "broken.phasegrid").write_bytes(corrupted)
            browser = pw.chromium.launch()
            try:
                ctx = browser.new_context(offline=True, accept_downloads=True)
                page = ctx.new_page()
                network = []
                page.on("request", lambda r: network.append(r.url) if r.url.startswith(("http://", "https://")) else None)
                page.goto((p / "helper.html").as_uri())
                page.locator("#phasegrid-file").set_input_files(str(p / "broken.phasegrid"))
                expect(page.locator("#phasegrid-state")).to_contain_text("nichts gespeichert")
                expect(page.locator("#phasegrid-save")).to_be_hidden()
                page.locator("#phasegrid-file").set_input_files(str(packed))
                expect(page.locator("#phasegrid-state")).to_contain_text("Original erfolgreich geprüft")
                with page.expect_download() as downloading:
                    page.locator("#phasegrid-save").click()
                original = downloading.value
                self.assertEqual(name, original.suggested_filename)
                self.assertEqual(hashlib.sha256(source).digest(), hashlib.sha256(original.path().read_bytes()).digest())
                self.assertEqual([], network)
                print("simpleoffice_phasegrid_offline_sha256=pass", flush=True)
            finally:
                browser.close()
