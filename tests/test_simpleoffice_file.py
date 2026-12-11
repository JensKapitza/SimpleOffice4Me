"""Document archives: byte integrity, comparison measurements and access control."""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app
from app.db import ensure_auth_database
from app.document_store import DocumentStore
from app.simpleoffice_file import LIMIT, compare, pack, safe_filename


class SimpleOfficeFileCodecTests(unittest.TestCase):
    def test_comparison_regression_prints_actual_sizes_at_1_mib(self):
        motif = hashlib.shake_256(b"phase test").digest(509)
        source = (motif * (1048576 // len(motif) + 1))[:1048576]
        profile = {}
        rows = compare(source, "source.bin", phase_profile=profile)
        self.assertIn(profile["mode"], profile["sizes"])
        self.assertEqual(len(pack(source, "source.bin")), profile["sizes"][profile["mode"]])
        self.assertEqual(profile["sizes"]["Deflate ohne Phase"] -
                         min(size for label, size in profile["sizes"].items() if label.startswith("Phase ")),
                         profile["phase_gain"])
        if os.environ.get("SIMPLEOFFICE_REQUIRE_7Z") == "1":
            size_by_label = {label: size for label, size, _ in rows}
            for label in ("7z LZMA2 · schnell", "7z LZMA2 · klein"):
                self.assertIsNotNone(size_by_label[label], "7-Zip pack and byte-identical extraction required")
        measured = [(name, size, ms) for name, size, ms in rows if size is not None]
        self.assertEqual(sorted(size for _, size, _ in measured), [size for _, size, _ in measured])
        by_name = {name: size for name, size, _ in measured}
        self.assertEqual(len(pack(source, "source.bin")), by_name["SimpleOffice PhasePack"])
        self.assertGreater(by_name["TAR"], len(source))
        self.assertLess(by_name["ZIP Deflate · 9"], len(source))
        self.assertLess(by_name["SimpleOffice PhasePack"], len(source))
        print("SimpleOffice PhasePack benchmark (1 MiB motif):", rows, flush=True)

    @unittest.skipUnless(shutil.which("node"), "Node is required for JavaScript decoder regression")
    def test_python_archives_decode_byte_for_byte_in_offline_js(self):
        rng = hashlib.shake_256(b"phase test random")
        motif = rng.digest(489)
        periodic = bytearray((motif * 150)[:70000])
        for i in range(31, len(periodic), 223):
            periodic[i] ^= 251
        local_phases = b"".join(
            (hashlib.shake_256(f"phase-{index}".encode()).digest(137) * 30)[:4096]
            for index in range(16)
        )
        self.assertIn(pack(local_phases, "Prüfdatei.bin")[4], (4, 5))
        decoder = Path(__file__).resolve().parents[1] / "static/js/simpleoffice_file_decoder.js"
        js = r"""
const fs = require('node:fs');
const assert = require('node:assert/strict');
require(process.argv[1]);
(async () => {
  const packed = new Uint8Array(fs.readFileSync(process.argv[2]));
  const {name, data} = await globalThis.SimpleOfficeFile.unpack(packed);
  assert.equal(name, 'Prüfdatei.bin');
  assert.deepEqual(Buffer.from(data), fs.readFileSync(process.argv[3]));
  const badCrc = packed.slice(); badCrc[12] ^= 1;
  await assert.rejects(() => SimpleOfficeFile.unpack(badCrc));
  const tooLarge = packed.slice(); tooLarge[8] = 127;
  await assert.rejects(() => SimpleOfficeFile.unpack(tooLarge));
  await assert.rejects(() => SimpleOfficeFile.unpack(packed.slice(0, 15)));
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        with tempfile.TemporaryDirectory() as work:
            for data in (b"", b"hello", b"letter " * 2048, bytes(periodic), local_phases, rng.digest(1048576)):
                with self.subTest(length=len(data)):
                    original, archive = Path(work) / "in.bin", Path(work) / "out.sof"
                    original.write_bytes(data)
                    archive.write_bytes(pack(data, "Prüfdatei.bin"))
                    subprocess.run(
                        ["node", "-e", js, str(decoder), str(archive), str(original)],
                        timeout=20, check=True,
                    )

    def test_config_name_is_preserved_and_paths_are_not(self):
        self.assertEqual('.env', safe_filename('.env'))
        self.assertEqual('_CON.txt', safe_filename('CON.txt'))
        self.assertNotIn('/', safe_filename('../secrets.txt'))

    def test_size_cap_is_checked_before_encoding(self):
        with self.assertRaises(ValueError):
            pack(b"x" * (LIMIT + 1), "large.bin")


class SimpleOfficeFileRouteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.root = base / "documents"
        old = {key: app.config.get(key) for key in ("DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION")}
        self.addCleanup(app.config.update, old)
        app.config.update(TESTING=True, TEST_CSRF_PROTECTION=False,
                          DATABASE=str(base / "users.sqlite"), DOCUMENT_ROOT=str(self.root))
        with app.app_context():
            ensure_auth_database()
        self.client = app.test_client()
        self.client.post("/auth/register", data={"username": "packer", "password": "secure-password-123"})
        self.client.post("/auth/login", data={"username": "packer", "password": "secure-password-123"})
        self.store = DocumentStore(self.root)
        self.store.initialize()

    def address(self, name, data):
        path = self.root / name
        path.write_bytes(data)
        self.store._scan_file(path, force_hash=True)
        doc = self.store.get_document(path)
        return f"/documents/{doc['document_id']}/simpleoffice-file"

    def test_download_comparison_and_independent_offline_decoder(self):
        source = b"sample phrase; other phrase; " * 66
        address = self.address("document.txt", source)
        with self.client.get(address + "/download") as download:
            self.assertEqual(200, download.status_code)
            self.assertEqual("private, no-store", download.headers["Cache-Control"])
            self.assertIn("document.txt.simpleoffice-phasepack", download.headers["Content-Disposition"])
            self.assertEqual(pack(source, "document.txt"), download.data)
        page = self.client.get(address + "/compare")
        self.assertEqual(200, page.status_code)
        self.assertIn("ZIP Deflate", page.get_data(as_text=True))
        self.assertIn("TAR.XZ", page.get_data(as_text=True))
        with self.client.get("/documents/simpleoffice-file/download/offline-decoder.html") as decoder:
            self.assertIn("attachment;", decoder.headers["Content-Disposition"])
            self.assertIn(b"sha256-", decoder.data)
            self.assertNotIn(source, decoder.data)

    def test_permission_and_size_limits_apply_to_both_views(self):
        address = self.address("small.bin", b"small")
        with patch("app.documents_routes_transfer.VirtualFileSystem.allows", return_value=False):
            for endpoint in ("download", "compare"):
                self.assertEqual(404, self.client.get(address + "/" + endpoint).status_code)
        self.assertNotEqual(200, app.test_client().get(address + "/download").status_code)
        address = self.address("large.bin", b"x" * (LIMIT + 1))
        for endpoint in ("download", "compare"):
            self.assertEqual(413, self.client.get(address + "/" + endpoint).status_code)


    def test_busy_phasepack_rejects_both_routes_before_storage_copy(self):
        from app.documents_routes_simpleoffice_file import _PHASEPACK_SLOT

        address = self.address("busy.bin", b"sample")
        large = self.address("large-busy.bin", b"x" * (LIMIT + 1))
        self.assertTrue(_PHASEPACK_SLOT.acquire(blocking=False))
        try:
            with patch("app.documents_routes_simpleoffice_file._read_original") as read:
                for endpoint in ("download", "compare"):
                    self.assertEqual(503, self.client.get(address + "/" + endpoint).status_code)
                    self.assertEqual(413, self.client.get(large + "/" + endpoint).status_code)
                    with patch("app.documents_routes_transfer.VirtualFileSystem.allows", return_value=False):
                        self.assertEqual(404, self.client.get(address + "/" + endpoint).status_code)
                read.assert_not_called()
        finally:
            _PHASEPACK_SLOT.release()
        self.assertEqual(200, self.client.get(address + "/download").status_code)
        self.assertEqual(200, self.client.get(address + "/compare").status_code)

    def test_phasepack_releases_slot_after_encoder_or_storage_error(self):
        address = self.address("retry.bin", b"sample")
        for path, endpoint in (("pack", "download"), ("compare", "compare"), ("_read_original", "download")):
            with self.subTest(path=path):
                with patch.dict(app.config, {"PROPAGATE_EXCEPTIONS": True}):
                    with patch("app.documents_routes_simpleoffice_file." + path, side_effect=RuntimeError("test")):
                        with self.assertRaises(RuntimeError):
                            self.client.get(address + "/" + endpoint)
                self.assertEqual(200, self.client.get(address + "/download").status_code)


    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_PHASEPACK_BROWSER") == "1", "requires Chromium")
    def test_downloaded_tool_reconstructs_original_offline(self):
        from playwright.sync_api import expect, sync_playwright

        raw = b"".join((hashlib.shake_256(f"phase-{index}".encode()).digest(137) * 30)[:4096]
                       for index in range(256))
        address = self.address("document.bin", raw)
        bundle = self.client.get(address + "/download")
        decoder = self.client.get("/documents/simpleoffice-file/download/offline-decoder.html")
        self.assertEqual(200, bundle.status_code)
        self.assertIn(bundle.data[4], (4, 5))
        self.assertEqual(200, decoder.status_code)
        with tempfile.TemporaryDirectory() as work, sync_playwright() as pw:
            root = Path(work)
            helper = root / "offline.html"
            helper.write_bytes(decoder.data)
            archive = root / "source.simpleoffice-phasepack"
            archive.write_bytes(bundle.data)
            damaged = bytearray(bundle.data)
            damaged[12] ^= 1  # CRC, not a document write.
            bad = root / "broken.simpleoffice-phasepack"
            bad.write_bytes(damaged)
            browser = pw.chromium.launch()
            context = browser.new_context(accept_downloads=True, offline=True)
            page = context.new_page()
            web_requests = []
            page.on("request", lambda r: web_requests.append(r.url) if r.url.startswith(("http://", "https://")) else None)
            try:
                page.goto(helper.as_uri())
                page.locator("#sof-archive").set_input_files(str(bad))
                expect(page.locator("#sof-status")).to_contain_text("beschädigtes Archiv")
                expect(page.locator("#sof-result")).to_be_hidden()
                page.locator("#sof-archive").set_input_files(str(archive))
                expect(page.locator("#sof-status")).to_contain_text("erfolgreich geprüft")
                with page.expect_download() as downloading:
                    page.locator("#sof-result").click()
                original = downloading.value
                self.assertEqual("document.bin", original.suggested_filename)
                self.assertEqual(hashlib.sha256(raw).digest(), hashlib.sha256(original.path().read_bytes()).digest())
                self.assertEqual([], web_requests)
                print("simpleoffice_phasepack_offline_sha256=pass", flush=True)
            finally:
                browser.close()
