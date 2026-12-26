"""Authenticated entry point and offline download for the independent archive."""
from contextlib import contextmanager
import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.phasegrid_codec import LIMIT, unpack
from tests.test_phasegrid_codec import wave


class PhaseGridZstdProfileTests(unittest.TestCase):
    def test_unverified_streams_are_not_ranked(self):
        from app.documents_routes_phasegrid import _zstd_profile

        module = "app.documents_routes_phasegrid"
        invalid = (b"wrong", subprocess.CalledProcessError(1, "zstd"),
                   subprocess.TimeoutExpired("zstd", 5))
        with patch(f"{module}.shutil.which", return_value="/mock/zstd"):
            for outcome in invalid:
                with self.subTest(outcome=outcome):
                    result = outcome if isinstance(outcome, Exception) else subprocess.CompletedProcess([], 0, outcome)
                    with patch(f"{module}.subprocess.run", side_effect=[
                        subprocess.CompletedProcess([], 0, b"packed"), result,
                    ]):
                        self.assertEqual(("Zstd · 9", None, None), _zstd_profile(b"source", 9))
            with patch(f"{module}.subprocess.run", return_value=subprocess.CompletedProcess([], 0, b"")) as run:
                self.assertEqual(("Zstd · 9", None, None), _zstd_profile(b"", 9))
                run.assert_called_once()

    def test_verification_does_not_count_towards_encoding_time(self):
        from app.documents_routes_phasegrid import _zstd_profile

        module = "app.documents_routes_phasegrid"
        with patch(f"{module}.shutil.which", return_value="/mock/zstd"), patch(
            f"{module}.perf_counter", side_effect=[10.0, 10.25]
        ), patch(f"{module}.subprocess.run", side_effect=[
            subprocess.CompletedProcess([], 0, b"packed"),
            subprocess.CompletedProcess([], 0, b"source"),
        ]) as run:
            self.assertEqual(("Zstd · 3", 6, 250.0), _zstd_profile(b"source", 3))
            self.assertEqual(2, run.call_count)
            self.assertEqual(b"packed", run.call_args.kwargs["input"])
            self.assertIn("-d", run.call_args.args[0])

    @unittest.skipUnless(shutil.which("zstd"), "requires zstd CLI")
    def test_real_zstd_roundtrip_profiles(self):
        from app.documents_routes_phasegrid import _zstd_profile

        for level in (3, 9, 19):
            for source in (b"", b"fixture\x00\xff" * 1024):
                with self.subTest(level=level, size=len(source)):
                    label, size, duration = _zstd_profile(source, level)
                    self.assertEqual(f"Zstd · {level}", label)
                    self.assertGreater(size, 0)
                    self.assertGreaterEqual(duration, 0)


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

    def test_measured_download_returns_only_the_compared_archive(self):
        source = b"fixture 1" * 50
        url = self.address("sensor.bin", source)
        html = self.client.get(url + "/compare").get_data(as_text=True)
        advertised = re.search(r'name="archive_sha256" value="([a-f0-9]{64})"', html)
        self.assertIsNotNone(advertised)
        with self.client.session_transaction() as session:
            token = session["_csrf_token"]
        endpoint = url + "/download-measured"
        fields = {"archive_sha256": advertised[1], "_csrf_token": token}
        packed = self.client.post(endpoint, data=fields)
        self.assertEqual(200, packed.status_code)
        self.assertEqual("private, no-store", packed.headers["Cache-Control"])
        self.assertEqual(source, unpack(packed.data))
        self.assertEqual(advertised[1], hashlib.sha256(packed.data).hexdigest())
        self.assertEqual(400, self.client.post(endpoint, data={**fields, "archive_sha256": "bad"}).status_code)
        from app import app
        with patch.dict(app.config, {"TEST_CSRF_PROTECTION": True}):
            self.assertEqual(403, self.client.post(endpoint, data={"archive_sha256": advertised[1]}).status_code)

        @contextmanager
        def replaced(_document_id):
            yield "sensor.bin", b"fixture 2" * 50

        with patch("app.documents_routes_phasegrid._phasepack_input", replaced):
            stale = self.client.post(endpoint, data=fields)
        self.assertEqual(409, stale.status_code)
        self.assertNotIn("Content-Disposition", stale.headers)
        self.assertEqual("private, no-store", stale.headers["Cache-Control"])
        self.assertIn(f'href="{url}/compare"', stale.get_data(as_text=True))
        with patch("app.documents_routes_transfer.VirtualFileSystem.allows", return_value=False):
            self.assertEqual(404, self.client.post(endpoint, data=fields).status_code)

    def test_legacy_comparison_redirects_five_mib_to_server_and_downloads_measured_bytes(self):
        from app.phase_archive import GRID, MAGIC

        source = b"x" * (5 * 1024 * 1024)
        url = self.address("five.bin", source)
        legacy_url = url.removesuffix("/phasegrid") + "/simpleoffice-file/compare"
        with patch("app.documents_routes_transfer.VirtualFileSystem.allows", return_value=False):
            self.assertEqual(404, self.client.get(legacy_url).status_code)
        comparison = self.client.get(legacy_url, follow_redirects=True)
        self.assertEqual(200, comparison.status_code)
        self.assertEqual(url + "/archive/compare", comparison.request.path)
        self.assertIn(b"5242880 Byte", comparison.data)
        self.assertIn(b"4 MiB", comparison.data)
        self.assertNotIn(b"Upload-Limit", comparison.data)
        digest = re.search(rb'name="archive_sha256" value="([a-f0-9]{64})"', comparison.data)
        self.assertIsNotNone(digest)
        with self.client.session_transaction() as session:
            token = session["_csrf_token"]
        packed = self.client.post(url + "/download-measured", data={
            "archive_sha256": digest[1].decode(), "format": "unified", "_csrf_token": token,
        })
        self.assertEqual(200, packed.status_code)
        self.assertEqual(MAGIC, packed.data[:4])
        self.assertEqual(GRID, packed.data[36])
        start = 38 + packed.data[37]
        self.assertEqual(source, unpack(b"SPG1" + packed.data[start:]))
        self.assertEqual(digest[1].decode(), hashlib.sha256(packed.data).hexdigest())

    def _large_download_fixture(self):
        import random

        source = random.Random(1701).randbytes(5 * 1024 * 1024 + 4096)
        url = self.address("synthetic-large.bin", source)
        return source, url, url.removesuffix("/phasegrid") + "/simpleoffice-file/compare"

    def test_incompressible_archive_above_five_mib_downloads_exactly(self):
        from time import perf_counter

        source, url, old_compare = self._large_download_fixture()
        with self.client.session_transaction() as session:
            session["simpleoffice_language"] = "de"
        started = perf_counter()
        comparison = self.client.get(old_compare, follow_redirects=True)
        compare_ms = (perf_counter() - started) * 1000
        self.assertEqual(200, comparison.status_code)
        self.assertEqual(url + "/archive/compare", comparison.request.path)
        digest = re.search(rb'name="archive_sha256" value="([a-f0-9]{64})"', comparison.data)[1].decode()
        with self.client.session_transaction() as session:
            token = session["_csrf_token"]
        started = perf_counter()
        packed = self.client.post(url + "/download-measured", data={
            "archive_sha256": digest, "format": "unified", "_csrf_token": token,
        })
        measured_ms = (perf_counter() - started) * 1000
        self.assertEqual(200, packed.status_code)
        self.assertGreater(len(packed.data), 5 * 1024 * 1024)
        overhead = len(packed.data) - len(source)
        self.assertGreater(overhead, 0)
        self.assertIn(f"Das Archiv ist größer um {overhead} Byte.".encode(), comparison.data)
        self.assertRegex(comparison.data, rb'btn-primary" href="[^"]+/transfer/download"')
        self.assertEqual(digest, hashlib.sha256(packed.data).hexdigest())
        self.assertEqual(source, unpack(b"SPG1" + packed.data[38 + packed.data[37]:]))
        self.assertEqual(source, self.client.get(url.removesuffix("/phasegrid") + "/transfer/download").data)
        print(f"large_phasegrid_http_bytes={len(packed.data)} compare_ms={compare_ms:.1f} post_ms={measured_ms:.1f}", flush=True)

    def test_archive_limit_reports_real_limit_and_never_opens_oversize_original(self):
        from app.phase_archive_stream import LARGE_RAW_LIMIT
        path = self.fixture.root / "over-limit.bin"
        with path.open("wb") as target:
            target.truncate(LARGE_RAW_LIMIT + 1)
        self.fixture.store._scan_file(path, force_hash=True)
        doc = self.fixture.store.get_document(path)
        url = f"/documents/{doc['document_id']}/phasegrid"
        legacy = url.removesuffix("/phasegrid") + "/simpleoffice-file"
        original_url = url.removesuffix("/phasegrid") + "/transfer/download"
        with patch("app.documents_routes_simpleoffice_file._read_original") as read, patch(
                "app.phase_archive_stream.prepare_verified_large_raw") as stage:
            for endpoint in (legacy + "/compare", legacy + "/download", url + "/archive", url + "/archive/compare"):
                result = self.client.get(endpoint)
                self.assertEqual(413, result.status_code)
                self.assertEqual("private, no-store", result.headers["Cache-Control"])
                self.assertIn(b"150 MiB", result.data)
                self.assertIn(original_url.encode(), result.data)
                self.assertNotIn(b"Upload-Limit", result.data)
            measured = self.client.post(url + "/download-measured", data={"format":"unified", "archive_sha256":"0"*64})
            self.assertEqual(413, measured.status_code)
            self.assertIn(b"150 MiB", measured.data)
            read.assert_not_called()
            stage.assert_not_called()

    def test_busy_packing_keeps_original_available_without_reading_it(self):
        from app.documents_routes_simpleoffice_file import _PHASEPACK_SLOT

        url = self.address("busy.bin", b"x" * (5 * 1024 * 1024))
        source = url.removesuffix("/phasegrid")
        self.assertTrue(_PHASEPACK_SLOT.acquire(blocking=False))
        try:
            with patch("app.documents_routes_simpleoffice_file._read_original") as read:
                for route in (source + "/simpleoffice-file/compare", url + "/archive"):
                    busy = self.client.get(route, follow_redirects=True)
                    self.assertEqual(503, busy.status_code)
                    self.assertEqual("private, no-store", busy.headers["Cache-Control"])
                    self.assertRegex(busy.get_data(as_text=True), r"Archivdienst ausgelastet|Archive service busy")
                    self.assertIn((source + "/transfer/download").encode(), busy.data)
                    self.assertNotIn(b"PhasePack ist ausgelastet", busy.data)
                read.assert_not_called()
        finally:
            _PHASEPACK_SLOT.release()
        self.assertEqual(200, self.client.get(source + "/transfer/download").status_code)

    def test_one_format_for_single_and_selected_documents(self):
        source = b"quarterly report;123\n" * 50
        first = self.address("report.txt", source)
        second = self.address("other.txt", b"second fixture")
        from app.phase_archive import MAGIC, MIME
        self.assertIn(b"SPG2", self.client.get(first + "/archive").data[:4])
        comparison = self.client.get(first + "/archive/compare")
        self.assertEqual(200, comparison.status_code)
        self.assertIn(b"PhasePack", comparison.data)
        self.assertIn(b"PhaseGrid", comparison.data)
        advertised = re.search(rb'name="archive_sha256" value="([a-f0-9]{64})"', comparison.data)
        self.assertIsNotNone(advertised)
        with self.client.session_transaction() as session:
            token = session["_csrf_token"]
        single = self.client.post(first + "/download-measured", data={
            "archive_sha256": advertised[1].decode(), "format": "unified", "_csrf_token": token,
        })
        self.assertEqual(200, single.status_code)
        self.assertTrue(single.data.startswith(MAGIC))
        self.assertEqual(advertised[1].decode(), hashlib.sha256(single.data).hexdigest())
        first_id = first.split("/")[-2]
        second_id = second.split("/")[-2]
        from bs4 import BeautifulSoup
        listing = self.client.get("/documents/", follow_redirects=True)
        self.assertEqual(200, listing.status_code)
        link = BeautifulSoup(listing.data, "html.parser").select_one(
            "[data-bulk-bar] [data-bulk-phasegrid-decoder]"
        )
        self.assertIsNotNone(link)
        self.assertEqual("/documents/phasegrid/download/unified-offline.html", link["href"])
        bundle = self.client.post("/documents/phasegrid/bundle/download",
                                  json={"ids": [first_id, second_id]},
                                  headers={"Accept": MIME, "X-CSRF-Token": token})
        self.assertEqual(200, bundle.status_code)
        self.assertEqual(MIME, bundle.mimetype)
        self.assertTrue(bundle.data.startswith(MAGIC))
        self.assertIn("simpleoffice.phasegrid", bundle.headers["Content-Disposition"])
        helper = self.client.get(link["href"])
        self.assertEqual(200, helper.status_code)
        self.assertIn(b"SimpleOfficeArchive", helper.data)
        self.assertIn(b".simpleoffice-phasepack", helper.data)

    def test_document_list_uses_the_same_unified_decoder_as_detail(self):
        from bs4 import BeautifulSoup

        source = self.address("sensor.txt", b"fixture" * 50)
        listing = self.client.get("/documents/", follow_redirects=True)
        detail = self.client.get(source.removesuffix("/phasegrid"), follow_redirects=True)
        self.assertEqual(200, listing.status_code)
        self.assertEqual(200, detail.status_code)
        listing_page = BeautifulSoup(listing.data, "html.parser")
        link = listing_page.select_one("div.container-xl.pt-2 > a")
        self.assertIsNotNone(link)
        href = "/documents/phasegrid/download/unified-offline.html"
        self.assertEqual(href, link["href"])
        self.assertIsNotNone(BeautifulSoup(detail.data, "html.parser").select_one(f'a[href="{href}"]'))
        helper = self.client.get(link["href"])
        self.assertIn(b"SimpleOfficeArchive", helper.data)
        self.assertIn(b".simpleoffice-phasepack", helper.data)
        legacy = self.client.get("/documents/simpleoffice-file/download/offline-decoder.html")
        self.assertEqual(200, legacy.status_code)

    def test_unified_comparison_ranks_by_bytes_and_labels_relative_sizes(self):
        from bs4 import BeautifulSoup

        url = self.address("sensor.bin", b"fixture" * 50) + "/archive/compare"
        with patch("app.documents_routes_phasegrid._rivals", return_value=[]):
            reply = self.client.get(url)
        self.assertEqual(200, reply.status_code)
        baseline = BeautifulSoup(reply.data, "html.parser")
        final_size = int(baseline.select_one("#phase-archive-size").get_text(strip=True).split()[0])
        self.assertGreater(final_size, 2)
        ignored = [("TAR", final_size + 10, 0.1), ("ZIP Store", final_size - 2, 0.1),
                   ("7-Zip", None, None)]
        for language, small, large, unit, smaller, larger, equal, unmeasured in (
            ("en", "Smallest measured competitor", "Largest measured competitor",
             "bytes relative to final archive", "smaller", "larger", "same size", "Not measured"),
            ("de", "Kleinster gemessener Konkurrent", "Größter gemessener Konkurrent",
             "Byte gegenüber Abschlussarchiv", "kleiner", "größer", "gleich groß", "Nicht gemessen"),
        ):
            with self.subTest(language=language):
                with self.client.session_transaction() as session:
                    session["simpleoffice_language"] = language
                for rivals, expected in (
                    ([("ZIP Deflate · 1", final_size + 1, 1.0), ("ZIP Bzip2 · 9", final_size - 1, 4.0)] + ignored,
                     (("ZIP Bzip2 · 9", "4.00 ms", "-1", smaller),
                      ("ZIP Deflate · 1", "1.00 ms", "+1", larger))),
                    ([("ZIP Deflate · 1", final_size, 1.0), ("ZIP Bzip2 · 9", final_size, 4.0)] + ignored,
                     (("ZIP Bzip2 · 9", "4.00 ms", "0", equal),
                      ("ZIP Deflate · 1", "1.00 ms", "0", equal))),
                    (ignored, (None, None)),
                ):
                    with patch("app.documents_routes_phasegrid._rivals", return_value=rivals.copy()):
                        reply = self.client.get(url)
                    self.assertEqual(200, reply.status_code)
                    page = BeautifulSoup(reply.data, "html.parser")
                    self.assertEqual(final_size, int(page.select_one("#phase-archive-size").get_text(strip=True).split()[0]))
                    for label, item in zip((small, large), expected):
                        term = page.find("dt", string=label)
                        self.assertIsNotNone(term)
                        row = term.find_next_sibling("dd")
                        if item is None:
                            self.assertEqual(unmeasured, row.get_text(strip=True))
                            self.assertIsNone(row.select_one("[data-phase-size-delta]"))
                            continue
                        competitor, duration, delta, direction = item
                        self.assertIn(competitor, row.get_text(" ", strip=True))
                        self.assertIn(duration, row.get_text(" ", strip=True))
                        self.assertEqual(f"{delta} {unit} · {direction}",
                                         row.select_one("[data-phase-size-delta]").get_text(strip=True))

    def test_quick_comparison_lists_only_measured_presets_in_both_languages(self):
        url = self.address("sensor.bin", b"fixture" * 50) + "/compare"
        rivals = [("ZIP Bzip2 · 9", 10, 4.0), ("ZIP Deflate · 1", 25, 1.0)]
        for language, best, worst, scope in (
            ("en", "Best measured competitor", "Worst measured competitor", "Measured presets"),
            ("de", "Bester gemessener Konkurrent", "Schlechtester gemessener Konkurrent", "Gemessene Profile"),
        ):
            with self.subTest(language=language):
                with self.client.session_transaction() as session:
                    session["simpleoffice_language"] = language
                with patch("app.documents_routes_phasegrid._rivals", return_value=rivals):
                    reply = self.client.get(url)
                self.assertEqual(200, reply.status_code)
                html = reply.get_data(as_text=True)
                self.assertIn(f">{best}</dt>", html)
                self.assertIn(f">{worst}</dt>", html)
                self.assertIn(f"<summary>{scope}</summary>", html)
                self.assertIn("<li>ZIP Bzip2 · 9 · 10 Byte · 4.00 ms</li>", html)
                self.assertIn("<li>ZIP Deflate · 1 · 25 Byte · 1.00 ms</li>", html)
                self.assertNotIn("<li>Zstd", html)

    def test_missing_packer_offer_only_lists_missing_tools_and_does_not_run_installer(self):
        url = self.address("sensor.bin", b"fixture" * 50) + "/compare"
        module = "app.documents_routes_phasegrid"
        with self.client.session_transaction() as session:
            session["simpleoffice_language"] = "de"
        with patch(f"{module}._rivals", return_value=[]), patch(f"{module}.subprocess") as process:
            with patch(f"{module}.shutil.which", side_effect=lambda exe: "/mock/zstd" if exe == "zstd" else None):
                with patch(f"{module}.is_admin", return_value=False):
                    html = self.client.get(url).get_data(as_text=True)
                    self.assertIn("Optionale Packer fehlen", html)
                    self.assertIn("nicht gefunden: 7-Zip", html)
                    self.assertNotIn("7-zip.org/download.html", html)
                with patch(f"{module}.is_admin", return_value=True), patch(f"{module}._packer_host", return_value="debian"):
                    html = self.client.get(url).get_data(as_text=True)
                    self.assertIn("sudo apt install 7zip", html)
                    self.assertNotIn("sudo apt install zstd", html)
                    self.assertIn("https://www.7-zip.org/download.html", html)
            with patch(f"{module}.shutil.which", return_value="/mock/installed"):
                self.assertNotIn(b'id="pg-packer-setup"', self.client.get(url).data)
            process.run.assert_not_called()

    def test_analysis_levels_are_explicit_and_unmeasured_profiles_do_not_rank(self):
        from app import app

        url = self.address("sensor.bin", b"fixture" * 50) + "/compare"
        with self.client.session_transaction() as session:
            token = session["_csrf_token"]
            session["simpleoffice_language"] = "de"
        self.assertIn(b'name="_csrf_token" id="pg-analysis-csrf"', self.client.get(url).data)
        with patch.dict(app.config, {"TEST_CSRF_PROTECTION": True}):
            self.assertEqual(403, self.client.post(url, data={"analysis_mode": "deep"}).status_code)
            self.assertEqual(400, self.client.post(url, data={"analysis_mode": "invalid", "_csrf_token": token}).status_code)
            with patch("app.documents_routes_transfer.VirtualFileSystem.allows", return_value=False):
                self.assertEqual(404, self.client.post(url, data={"analysis_mode": "deep", "_csrf_token": token}).status_code)
            with patch("app.documents_routes_phasegrid.shutil.which", return_value=None):
                standard = self.client.post(url, data={"analysis_mode": "standard", "_csrf_token": token})
                self.assertEqual(200, standard.status_code)
                self.assertIn("Zstd · 9", standard.get_data(as_text=True))
                self.assertNotIn(b"-mfb=273", standard.data)
                with patch("app.documents_routes_phasegrid.phasepack_compare", return_value=[
                    ("SimpleOffice PhasePack", 35, 2.0), ("ZIP Store", 1, 0.1),
                    ("ZIP Deflate · 9", 20, 1.0), ("7z LZMA2 · klein", None, None),
                ]):
                    deep = self.client.post(url, data={"analysis_mode": "deep", "_csrf_token": token})
        self.assertEqual(200, deep.status_code)
        self.assertEqual("private, no-store", deep.headers["Cache-Control"])
        html = deep.get_data(as_text=True)
        self.assertIn("Datenprofil und Phasenanalyse", html)
        self.assertIn("stimmt Byte für Byte mit dem Original überein", html)
        self.assertIn("-mfb=273", html)
        self.assertIn("7z LZMA2 · klein · Nicht gemessen", html)
        self.assertIn('Bester gemessener Konkurrent</dt><dd class="col-sm-8">ZIP Deflate · 9', html)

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

    def test_bundle_selected_documents_are_downloaded_without_storing_copy(self):
        from app import app
        from tools.phasegrid_canvas import unpack_bundle

        docs = [("Sensor ä.csv", b"alpha-012" * 51), ("Leer.txt", b""),
                ("Notizen.txt", b"notebook" * 23)]
        ids = [self.address(name, raw).split("/")[2] for name, raw in docs]
        page = self.client.get("/documents/")
        self.assertEqual(200, page.status_code)
        self.assertIn(b"data-bulk-phasegrid-url", page.data)
        self.assertIn(b"data-bulk-phasegrid-csrf", page.data)
        url = "/documents/phasegrid/bundle/download"
        with self.client.session_transaction() as session:
            token = session["_csrf_token"]
        with patch.dict(app.config, {"TEST_CSRF_PROTECTION": True}):
            bundle = self.client.post(url, json={"ids": ids}, headers={"X-CSRF-Token": token})
        with bundle:
            self.assertEqual(200, bundle.status_code)
            self.assertEqual("private, no-store", bundle.headers["Cache-Control"])
            self.assertIn("simpleoffice.phasegrid-bundle", bundle.headers["Content-Disposition"])
            self.assertEqual(str(sum(len(raw) for _, raw in docs)), bundle.headers["X-PhaseGrid-Original-Bytes"])
            self.assertIn(bundle.headers["X-PhaseGrid-Mode"], {"raw", "per-file", "clipped", "overlap", "chain"})
            self.assertEqual(len(bundle.data), int(bundle.headers["Content-Length"]))
            self.assertEqual([(n, raw, b"") for n, raw in docs], unpack_bundle(bundle.data))
            self.assertFalse(list(self.fixture.root.rglob("*.phasegrid-bundle")))
            self.assertEqual([raw for _, raw in docs], [(self.fixture.root / name).read_bytes() for name, _ in docs])

    def test_bundle_denials_do_not_copy_any_document_bytes(self):
        from app import app
        url = "/documents/phasegrid/bundle/download"
        good = self.address("OK.txt", b"visible").split("/")[2]
        bad = self.address("No.txt", b"denied").split("/")[2]
        with patch("app.documents_routes_transfer.VirtualFileSystem.allows",
                   side_effect=lambda user, logical, acl: "No.txt" not in logical):
            with patch("app.documents_routes_phasegrid._read_original") as copy:
                with self.client.post(url, json={"ids": [good, bad]}) as denied:
                    self.assertEqual(404, denied.status_code)
                    self.assertNotIn("X-PhaseGrid-Mode", denied.headers)
                    self.assertNotIn("X-PhaseGrid-Original-Bytes", denied.headers)
                    self.assertNotIn("Content-Disposition", denied.headers)
                copy.assert_not_called()
        for ids in ([good], [good, good], [good, "../path"], [good] * 9):
            self.assertEqual(400, self.client.post(url, json={"ids": ids}).status_code)
        self.assertNotEqual(200, app.test_client().post(url, json={"ids": [good, bad]}).status_code)
        large = self.address("Large.bin", b"x" * (4 * 1024 * 1024)).split("/")[2]
        with patch("app.documents_routes_phasegrid._read_original") as copy:
            self.assertEqual(413, self.client.post(url, json={"ids": [good, large]}).status_code)
            copy.assert_not_called()
        with patch.dict(app.config, {"TEST_CSRF_PROTECTION": True}):
            self.assertEqual(403, self.client.post(url, json={"ids": [good, bad]}).status_code)

    def test_duplicate_basenames_are_rejected_without_renaming(self):
        url = "/documents/phasegrid/bundle/download"
        a = self.address("Bericht.txt", b"a").split("/")[2]
        (self.fixture.root / "other").mkdir()
        b = self.address("other/bericht.txt", b"b").split("/")[2]
        with patch("app.documents_routes_phasegrid._read_original") as copy:
            resp = self.client.post(url, json={"ids": [a, b]})
            self.assertEqual(409, resp.status_code)
            self.assertEqual({"error": "file_names"}, resp.json)
            copy.assert_not_called()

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
                stored = [(f"export-{i}.bin", raw) for i, (_, raw, _) in enumerate(data)]
                ids = [self.address(name, raw).split("/")[2] for name, raw in stored]
                with self.client.post("/documents/phasegrid/bundle/download", json={"ids": ids}) as bundle:
                    self.assertEqual(200, bundle.status_code)
                    result = root / "export.phasegrid-bundle"
                    result.write_bytes(bundle.data)
                page.locator("#canvas-input").set_input_files(str(result))
                expect(rows).to_have_count(len(stored))
                for i, (name, raw) in enumerate(stored):
                    with page.expect_download() as downloaded:
                        rows.nth(i).locator(".canvas-file").click()
                    self.assertEqual(name, downloaded.value.suggested_filename)
                    self.assertEqual(raw, downloaded.value.path().read_bytes())
                    expect(rows.nth(i).locator(".canvas-meta")).to_have_count(0)
                self.assertEqual([], network)
        print("simpleoffice_phasegrid_bundle_offline_sha256=pass", flush=True)
        print("simpleoffice_phasegrid_bundle_export_offline_sha256=pass", flush=True)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_PHASEGRID_BROWSER") == "1", "requires Chromium")
    def test_unified_decoder_opens_current_and_legacy_downloads_offline(self):
        from playwright.sync_api import expect, sync_playwright
        from app.simpleoffice_file import pack as legacy_pack

        source = b"SimpleOffice offline fixture" * 140
        url = self.address("Original.txt", source)
        archive = self.client.get(url + "/archive")
        self.assertEqual(200, archive.status_code)
        self.assertEqual(b"SPG2", archive.data[:4])
        extra = self.address("Extra.txt", b"second archived file")
        bundle = self.client.post("/documents/phasegrid/bundle/download",
                                  json={"ids": [url.split("/")[-2], extra.split("/")[-2]]},
                                  headers={"Accept": "application/vnd.simpleoffice.phasegrid"})
        self.assertEqual(200, bundle.status_code)
        self.assertEqual(b"SPG2", bundle.data[:4])
        from bs4 import BeautifulSoup
        listing = self.client.get("/documents/", follow_redirects=True)
        self.assertEqual(200, listing.status_code)
        decoder_link = BeautifulSoup(listing.data, "html.parser").select_one("div.container-xl.pt-2 > a")
        self.assertIsNotNone(decoder_link)
        self.assertEqual("/documents/phasegrid/download/unified-offline.html", decoder_link["href"])
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = "en"
        helper = self.client.get(decoder_link["href"])
        self.assertEqual(200, helper.status_code)
        self.assertEqual("en", BeautifulSoup(helper.data, "html.parser").html["lang"])
        with tempfile.TemporaryDirectory() as work, sync_playwright() as pw:
            root = Path(work)
            (root / "helper.html").write_bytes(helper.data)
            (root / "renamed.phasegrid").write_bytes(archive.data)
            (root / "selected.phasegrid").write_bytes(bundle.data)
            (root / "old.simpleoffice-phasepack").write_bytes(legacy_pack(source, "Legacy.txt"))
            corrupt = bytearray(archive.data)
            corrupt[-1] ^= 1
            (root / "broken.phasegrid").write_bytes(corrupt)
            with pw.chromium.launch() as browser:
                page = browser.new_context(offline=True, accept_downloads=True).new_page()
                network = []
                page.on("request", lambda r: network.append(r.url) if r.url.startswith(("http://", "https://")) else None)
                page.goto((root / "helper.html").as_uri())
                picker = page.locator("#canvas-input")
                links = page.locator("#canvas-results .canvas-file")
                for archive_name, original in (("renamed.phasegrid", "Original.txt"),
                                               ("old.simpleoffice-phasepack", "Legacy.txt")):
                    picker.set_input_files(str(root / archive_name))
                    expect(links).to_have_count(1)
                    expect(links.first).to_have_text(original)
                    with page.expect_download() as downloaded:
                        links.first.click()
                    self.assertEqual(original, downloaded.value.suggested_filename)
                    self.assertEqual(source, downloaded.value.path().read_bytes())
                picker.set_input_files(str(root / "selected.phasegrid"))
                expect(links).to_have_count(2)
                for pos, (original, contents) in enumerate((
                        ("Original.txt", source), ("Extra.txt", b"second archived file"))):
                    link = links.nth(pos)
                    expect(link).to_have_text(original)
                    with page.expect_download() as downloaded:
                        link.click()
                    self.assertEqual(original, downloaded.value.suggested_filename)
                    self.assertEqual(contents, downloaded.value.path().read_bytes())
                picker.set_input_files(str(root / "broken.phasegrid"))
                expect(page.locator("#canvas-state")).to_have_text(
                    "Invalid or damaged archive. No files were exported."
                )
                expect(links).to_have_count(0)
                self.assertEqual([], network)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_PHASEGRID_BROWSER") == "1", "requires Chromium")
    def test_measured_size_comparison_is_readable_and_download_reachable_by_keyboard(self):
        from threading import Thread

        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server
        from app import app

        url = self.address("synthetic-comparison.bin", b"fixture" * 50) + "/archive/compare"
        rivals = [("ZIP Bzip2 · 9", 10, 4.0), ("ZIP Deflate · 1", 999999999, 1.0),
                  ("TAR", 1000000000, 0.1), ("7-Zip", None, None)]
        cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
        with patch("app.documents_routes_phasegrid._rivals", return_value=rivals), \
                make_server("127.0.0.1", 0, app, threaded=True) as server, sync_playwright() as pw:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with pw.chromium.launch() as browser:
                    for language, small, large, unit, original_label, measured_label in (
                        ("de", "Kleinster gemessener Konkurrent", "Größter gemessener Konkurrent",
                         "Byte gegenüber Abschlussarchiv", "Original herunterladen", "Gemessenes PhaseGrid-Archiv herunterladen"),
                        ("en", "Smallest measured competitor", "Largest measured competitor",
                         "bytes relative to final archive", "Download original", "Download measured PhaseGrid archive"),
                    ):
                        with self.client.session_transaction() as state:
                            state["simpleoffice_language"] = language
                        cookie = self.client.get_cookie(cookie_name)
                        for width in (390, 1280):
                            with self.subTest(width=width, language=language), browser.new_context(
                                viewport={"width": width, "height": 850}, accept_downloads=True,
                                service_workers="block",
                            ) as context:
                                context.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                                context.route("**/*", lambda route: route.continue_()
                                              if route.request.url.startswith(origin + "/") else route.abort())
                                page = context.new_page()
                                self.assertEqual(200, page.goto(origin + url).status)
                                expect(page.locator("html")).to_have_attribute("lang", language)
                                main = page.locator("#main-content")
                                size = int(main.locator("#phase-archive-size").inner_text().split()[0])
                                for label, amount in ((small, 10), (large, 999999999)):
                                    term = main.get_by_text(label, exact=True)
                                    expect(term).to_be_visible()
                                    delta = term.locator("xpath=following-sibling::dd[1]").locator("[data-phase-size-delta]")
                                    difference = amount - size
                                    direction = (("smaller" if language == "en" else "kleiner") if difference < 0
                                                 else ("larger" if language == "en" else "größer") if difference > 0
                                                 else ("same size" if language == "en" else "gleich groß"))
                                    signed = f"{difference:+d}" if difference else "0"
                                    expect(delta).to_have_text(f"{signed} {unit} · {direction}")
                                    self.assertTrue(delta.evaluate(
                                        "node => node.getBoundingClientRect().right <= document.documentElement.clientWidth"
                                    ))
                                original = main.get_by_role("link", name=original_label, exact=True)
                                button = main.get_by_role("button", name=measured_label, exact=True)
                                archive_sha256 = main.locator('input[name="archive_sha256"]').input_value()
                                original.focus()
                                original.press("Tab")
                                expect(button).to_be_focused()
                                with page.expect_download() as downloaded:
                                    button.press("Enter")
                                name = downloaded.value.suggested_filename
                                self.assertTrue(name.endswith(".phasegrid"), name)
                                payload = Path(downloaded.value.path()).read_bytes()
                                self.assertEqual(size, len(payload))
                                self.assertEqual(archive_sha256, hashlib.sha256(payload).hexdigest())
            finally:
                server.shutdown()
                thread.join(timeout=5)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_PHASEGRID_BROWSER") == "1", "requires Chromium")
    def test_large_measured_archive_downloads_in_browser_and_reopens_offline(self):
        from threading import Thread
        from time import perf_counter

        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server
        from app import app

        source, url, old_compare = self._large_download_fixture()
        cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
        cookie = self.client.get_cookie(cookie_name)
        self.assertIsNotNone(cookie)
        with tempfile.TemporaryDirectory() as work, sync_playwright() as pw, \
                make_server("127.0.0.1", 0, app, threaded=True) as server:
            root = Path(work)
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                with pw.chromium.launch() as browser, browser.new_context(accept_downloads=True) as context:
                    context.add_cookies([{"name": cookie_name, "value": cookie.value, "url": base}])
                    context.route("**/*", lambda route: route.continue_()
                                  if route.request.url.startswith(base + "/") else route.abort())
                    page = context.new_page()
                    posts = []
                    page.on("request", lambda request: posts.append(request)
                            if request.method == "POST" else None)
                    start = perf_counter()
                    response = page.goto(base + old_compare)
                    compare_ms = (perf_counter() - start) * 1000
                    self.assertEqual(200, response.status)
                    self.assertEqual(base + url + "/archive/compare", page.url)
                    form = page.locator('form[action$="/phasegrid/download-measured"]')
                    digest = form.locator('input[name="archive_sha256"]').input_value()
                    start = perf_counter()
                    with page.expect_download() as downloading:
                        form.get_by_role("button").click()
                    archive = root / "measured.phasegrid"
                    downloading.value.save_as(archive)
                    browser_download_ms = (perf_counter() - start) * 1000
                    self.assertGreater(archive.stat().st_size, 5 * 1024 * 1024)
                    self.assertEqual(digest, hashlib.sha256(archive.read_bytes()).hexdigest())
                    self.assertEqual([base + url + "/download-measured"], [r.url for r in posts])
                    self.assertNotIn("multipart/", posts[0].headers.get("content-type", ""))
                    original_route = url.removesuffix("/phasegrid") + "/transfer/download"
                    expect(page.locator(f'a[href="{original_route}"]')).to_be_visible()
                    original_response = context.request.get(base + original_route)
                    self.assertEqual(source, original_response.body())
                    helper = context.request.get(base + "/documents/phasegrid/download/unified-offline.html")
                    self.assertEqual(200, helper.status)
                    (root / "helper.html").write_bytes(helper.body())
                    with browser.new_context(offline=True, accept_downloads=True) as offline:
                        recovered = offline.new_page()
                        network = []
                        recovered.on("request", lambda req: network.append(req.url)
                                     if req.url.startswith(("http://", "https://")) else None)
                        recovered.goto((root / "helper.html").as_uri())
                        recovered.locator("#canvas-input").set_input_files(str(archive))
                        link = recovered.locator("#canvas-results .canvas-file")
                        expect(link).to_have_text("synthetic-large.bin", timeout=15000)
                        with recovered.expect_download() as restored:
                            link.click()
                        self.assertEqual(source, restored.value.path().read_bytes())
                        self.assertEqual([], network)
                    print(f"large_phasegrid_browser_bytes={archive.stat().st_size} "
                          f"compare_ms={compare_ms:.1f} post_and_download_ms={browser_download_ms:.1f}", flush=True)
            finally:
                server.shutdown()
                thread.join(timeout=3)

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
