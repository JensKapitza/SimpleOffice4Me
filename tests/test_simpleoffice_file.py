"""Document archives: byte integrity, comparison measurements and access control."""
from __future__ import annotations

import base64
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from app import app
from app.db import ensure_auth_database
from app.document_store import DocumentStore
from app.simpleoffice_file import LIMIT, _pack_with_profile, compare, pack, safe_filename
from app.simpleoffice_file_generators import GeneratorHint, predict
from tools.benchmark_simpleoffice_file import continuous_fixture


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

    def test_generator_known_vectors_and_falls_back_to_original(self):
        self.assertEqual(predict(1, 1, 12).hex(), "010000002120040001060804")
        self.assertEqual(predict(2, 0, 12).hex(), "000000005ff36e3c32295047")
        unknown = hashlib.shake_256(b"unrecognized generator").digest(65536)
        archive, profile = _pack_with_profile(unknown, "unknown.bin")
        self.assertEqual((archive[4], profile["generator_blocks"], profile["generator_gain"]), (0, 0, None))
        self.assertEqual(archive, _pack_with_profile(unknown, "unknown.bin", use_generators=False)[0])

    @unittest.skipUnless(shutil.which("node"), "Node is required for JavaScript decoder regression")
    def test_generator_and_wave_round_trip_in_offline_js(self):
        decoder = Path(__file__).resolve().parents[1] / "static/js/simpleoffice_file_decoder.js"
        js = r"""
const fs = require('node:fs');
const assert = require('node:assert/strict');
require(process.argv[1]);
(async () => {
  const packed = new Uint8Array(fs.readFileSync(process.argv[2]));
  const {data} = await SimpleOfficeFile.unpack(packed);
  assert.deepEqual(Buffer.from(data), fs.readFileSync(process.argv[3]));
  for (const bad of [process.argv[4], process.argv[5], process.argv[6], process.argv[7]]) {
    await assert.rejects(() => SimpleOfficeFile.unpack(new Uint8Array(fs.readFileSync(bad))));
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        basis = bytearray(predict(1, 0x9FE5A025, 65539))
        layered = bytearray((v + (30 if i % 47 == 0 else 0)) & 255 for i, v in enumerate(basis))
        for index in (0, 2, 11419, 65538):
            layered[index] ^= 7
        alternating = b"".join(predict(2, 1000 + i * 70123, 4096) for i in range(16))
        with tempfile.TemporaryDirectory() as work:
            for data, frame in ((predict(2, 0, 4097), 3), (bytes(basis), 3),
                                (bytes(layered), 4), (alternating, 2)):
                with self.subTest(length=len(data), frame=frame):
                    original, archive = Path(work) / "in.bin", Path(work) / "out.spp"
                    original.write_bytes(data)
                    packed, stats = _pack_with_profile(data, "x.bin")
                    self.assertIn(packed[4], (6, 7))
                    self.assertLess(len(packed), len(data) // 20)
                    self.assertGreater(stats["generator_gain"], 0)
                    self.assertGreater(stats["generator_blocks"], 0)
                    archive.write_bytes(packed)
                    head, body = bytearray(packed[:21]), packed[21:]
                    if packed[4] == 7:
                        body = zlib.decompress(body)
                    self.assertEqual(body[0], frame)
                    generator_pos = 10 if frame == 2 else 5
                    invalid = []
                    for bad_type in ("family", "length", "short_seed", "legacy_mode"):
                        bad_head, bad_body = head.copy(), bytearray(body)
                        bad_head[4] = 6
                        if bad_type == "family":
                            bad_body[generator_pos] = 255
                        elif bad_type == "length":
                            bad_body[1:5] = struct.pack(">I", len(bad_body))
                        elif bad_type == "short_seed":
                            del bad_body[generator_pos + 3:]
                        else:
                            bad_head[4] = 4
                        bad = Path(work) / bad_type
                        bad.write_bytes(bad_head + bad_body)
                        invalid.append(str(bad))
                    subprocess.run(["node", "-e", js, str(decoder), str(archive), str(original), *invalid],
                                   timeout=20, check=True)

    def test_producer_hints_are_allowlisted_and_do_not_overwrite(self):
        for family, state in ((3, 7), (1, 0), (1, -1), (2, 1 << 32), (True, 7), (2, False)):
            with self.subTest(family=family, state=state), self.assertRaises(ValueError):
                GeneratorHint(family, state)
        with tempfile.TemporaryDirectory() as work:
            source = Path(work) / "sample"
            archive = Path(work) / "existing.simpleoffice-phasepack"
            source.write_bytes(b"input")
            archive.write_bytes(b"do not replace")
            cli = [sys.executable, "-m", "tools.pack_phasepack", str(source), str(archive)]
            result = subprocess.run(cli, capture_output=True, timeout=10)
            self.assertNotEqual(0, result.returncode)
            self.assertEqual(b"do not replace", archive.read_bytes())
            result = subprocess.run(cli[:3] + [str(source), str(Path(work) / "uncreated"), "--generator",
                                              "xorshift32"], capture_output=True, timeout=10)
            self.assertNotEqual(0, result.returncode)
            self.assertFalse((Path(work) / "uncreated").exists())


    def test_cli_write_failures_remove_only_new_archive(self):
        from contextlib import contextmanager
        from tools.pack_phasepack import _write_new_archive

        with tempfile.TemporaryDirectory() as work:
            real_open = Path.open
            for failure in ("write", "short", "close"):
                with self.subTest(failure=failure):
                    archive = Path(work) / (failure + ".simpleoffice-phasepack")

                    def faulty_open(path, *args, **kwargs):
                        target = real_open(path, *args, **kwargs)

                        @contextmanager
                        def opened():
                            with target:
                                write = target.write

                                def faulty_write(data):
                                    count = write(data[:2])
                                    if failure == "write":
                                        raise OSError("simulated write failure")
                                    return count

                                if failure == "close":
                                    yield target
                                else:
                                    with patch.object(target, "write", faulty_write):
                                        yield target
                            if failure == "close":
                                raise OSError("simulated close failure")

                        class Output:
                            def __enter__(self):
                                self.context = opened()
                                self.context.__enter__()
                                return target

                            def __exit__(self, *exc):
                                return self.context.__exit__(*exc)

                            def write(self, data):
                                return target.write(data)

                        return Output()

                    with patch.object(Path, "open", faulty_open), self.assertRaises(OSError):
                        _write_new_archive(archive, b"complete archive")
                    self.assertFalse(archive.exists())

            archive = Path(work) / "existing.simpleoffice-phasepack"
            archive.write_bytes(b"preserve")
            with self.assertRaises(FileExistsError):
                _write_new_archive(archive, b"replacement")
            self.assertEqual(b"preserve", archive.read_bytes())
            created = Path(work) / "success.simpleoffice-phasepack"
            _write_new_archive(created, b"complete archive")
            self.assertEqual(b"complete archive", created.read_bytes())

    @unittest.skipUnless(shutil.which("node"), "Node is required for JavaScript decoder regression")
    def test_cli_seed_recreates_continuous_wave_offline_and_wrong_seed_falls_back(self):
        source, hint = continuous_fixture()
        baseline = pack(source, "source.bin")
        self.assertEqual(0, baseline[4])
        self.assertEqual(baseline, pack(source, "source.bin", generator_hint=GeneratorHint(1, 17)))
        decoder = Path(__file__).resolve().parents[1] / "static/js/simpleoffice_file_decoder.js"
        js = r"""
const fs = require('node:fs');
const assert = require('node:assert/strict');
require(process.argv[1]);
(async () => {
  const packed = new Uint8Array(fs.readFileSync(process.argv[2]));
  const {name, data} = await SimpleOfficeFile.unpack(packed);
  assert.equal(name, 'source.bin');
  assert.deepEqual(Buffer.from(data), fs.readFileSync(process.argv[3]));
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        with tempfile.TemporaryDirectory() as work:
            original, archive = Path(work) / "source.bin", Path(work) / "output.simpleoffice-phasepack"
            original.write_bytes(source)
            subprocess.run([sys.executable, "-m", "tools.pack_phasepack", str(original), str(archive),
                            "--generator", "xorshift32", "--first-word", hex(hint.state)],
                           check=True, timeout=20)
            packed = archive.read_bytes()
            self.assertIn(packed[4], (6, 7))
            self.assertLess(len(packed), 400)
            self.assertEqual(packed, pack(source, "source.bin", generator_hint=hint))
            subprocess.run(["node", "-e", js, str(decoder), str(archive), str(original)],
                           check=True, timeout=20)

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
            script = Path(__file__).resolve().parents[1] / "static/js/simpleoffice_file_decoder.js"
            self.assertEqual(1, decoder.data.count(b"<script>"))
            self.assertEqual(1, decoder.data.count(b"</script>"))
            embedded = decoder.data.split(b"<script>", 1)[1].split(b"</script>", 1)[0]
            self.assertTrue(embedded.endswith(script.read_text(encoding="utf-8").encode("utf-8")))
            self.assertIn((script.parent / "vendor/fzstd-0.1.1.js").read_bytes(), embedded)
            script_hash = hashlib.sha256(embedded)
            self.assertIn(b"sha256-" + base64.b64encode(script_hash.digest()), decoder.data)
            revision = script_hash.hexdigest()[:12]
            self.assertIn(f"simpleoffice-phasepack-offline-{revision}.html", decoder.headers["Content-Disposition"])
            self.assertIn(f'id="sof-revision">{revision}</code>'.encode(), decoder.data)
            self.assertEqual("private, no-store", decoder.headers["Cache-Control"])

    def test_multi_pass_is_explicit_and_remains_within_document_permissions(self):
        from tests.test_simpleoffice_file_passes import fixture

        address = self.address("logger.csv", fixture())
        standard = self.client.get(address + "/download")
        combined = self.client.get(address + "/download?passes=1")
        self.assertEqual(standard.status_code, 200)
        self.assertEqual(combined.status_code, 200)
        self.assertNotEqual(standard.data[4], 12)
        self.assertEqual(combined.data[4], 12)
        self.assertLess(len(combined.data), len(standard.data))
        self.assertEqual("private, no-store", combined.headers["Cache-Control"])
        compared = self.client.get(address + "/compare?passes=1").get_data(as_text=True)
        self.assertIn('id="phasepack-passes-active"', compared)
        self.assertIn("Mehrfachkompression · 4 Durchläufe", compared)
        self.assertIn('id="phasepack-winner-phase">CSV · Feld-Spuren</dd>', compared)
        self.assertIn('id="phasepack-winner-round">2</dd>', compared)
        self.assertIn("Deflate (Z_FILTERED)", compared)
        self.assertIn(f'id="phasepack-winner-final">{len(combined.data)} Byte', compared)
        with patch("app.documents_routes_transfer.VirtualFileSystem.allows", return_value=False):
            self.assertEqual(404, self.client.get(address + "/download?passes=1").status_code)
            self.assertEqual(404, self.client.get(address + "/compare?passes=1").status_code)

    def test_zstd_option_uses_existing_permissions_and_embeds_current_offline_helper(self):
        from app.simpleoffice_file_zstd import encoder
        from tests.test_simpleoffice_file_passes import fixture

        if not encoder():
            if os.environ.get("SIMPLEOFFICE_REQUIRE_PHASEPACK_ZSTD") == "1":
                self.fail("zstd missing on required route coverage")
            self.skipTest("requires native zstd")
        name, raw = "logger-zstd.csv", fixture()
        address = self.address(name, raw)
        ordinary = self.client.get(address + "/download?passes=1")
        self.assertNotEqual(13, ordinary.data[4])
        enabled = self.client.get(address + "/download?passes=1&codec=zstd")
        self.assertEqual(200, enabled.status_code)
        self.assertEqual(13, enabled.data[4])
        self.assertLess(len(enabled.data), len(ordinary.data))
        self.assertEqual("private, no-store", enabled.headers["Cache-Control"])
        compared = self.client.get(address + "/compare?passes=1&codec=zstd").get_data(as_text=True)
        self.assertIn('id="phasepack-winner-phase">CSV · Feld-Spuren</dd>', compared)
        self.assertIn('id="phasepack-winner-round">1</dd>', compared)
        self.assertIn(f'id="phasepack-winner-final">{len(enabled.data)} Byte', compared)
        helper = self.client.get("/documents/simpleoffice-file/download/offline-decoder.html").data
        self.assertIn(b"Arjun Barrett", helper)
        self.assertIn(b"Decompress", helper)
        self.assertNotIn(raw[:120], helper)
        with patch("app.documents_routes_transfer.VirtualFileSystem.allows", return_value=False):
            self.assertEqual(404, self.client.get(address + "/download?codec=zstd").status_code)

    def test_comparison_extremes_omit_unavailable_encoders_and_store_references(self):
        address = self.address("tiny.bin", b"xyz")
        rows = [("ZIP Store", 700, 1.0), ("A with same size", 85, 1.0),
                ("B with same size", 85, 2.0), ("Slow codec", 95, 4.0),
                ("TAR", 990, 1.0), ("Unavailable", None, None),
                ("SimpleOffice PhasePack", 27, 0.1)]

        def measured(*args, phase_profile, **kwargs):
            phase_profile.update(selection={"phase": None, "round": 0, "packer": None, "steps": ()},
                                 sizes={}, mode="Originalbytes")
            return rows

        with patch("app.documents_routes_simpleoffice_file.compare", side_effect=measured):
            compared = self.client.get(address + "/compare").get_data(as_text=True)
        self.assertIn('id="phasepack-winner-phase">No phase</dd>', compared)
        self.assertIn('id="phasepack-winner-round">0 (stored original bytes)</dd>', compared)
        self.assertIn('id="phasepack-rival-best">A with same size · 85 Byte', compared)
        self.assertIn('id="phasepack-rival-worst">Slow codec · 95 Byte', compared)
        self.assertIn("original is no larger", compared)

    def test_sqlite_comparison_warns_about_live_database_even_without_a_sqlite_phase(self):
        from contextlib import closing
        import sqlite3

        from tests.test_simpleoffice_file_sqlite import fixture as sqlite_fixture

        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            small = root / "small.db"
            with closing(sqlite3.connect(small)) as db, db:
                db.execute("PRAGMA page_size=512")
                db.execute("CREATE TABLE example (data BLOB)")
                db.execute("INSERT INTO example VALUES (?)", (hashlib.shake_256(b"opaque").digest(300),))
            cases = (
                ("snapshot.db", sqlite_fixture(root / "snapshot.db"), True, "de", "konsistenten Backup-Snapshot"),
                ("small.db", small.read_bytes(), False, "en", "consistent backup snapshot"),
                ("small.csv", b"a,b,c\n1,2,3\n2,3,4\n3,4,5\n", False, "de", None),
            )
        for name, raw, uses_sqlite_phase, language, warning in cases:
            with self.subTest(name=name):
                self.client.post("/auth/language", data={"language": language})
                address = self.address(name, raw)
                response = self.client.get(address + "/compare")
                self.assertEqual(200, response.status_code)
                page = response.get_data(as_text=True)
                if warning:
                    self.assertIn('id="phasepack-sqlite-snapshot-note"', page)
                    self.assertIn(warning, page)
                    self.assertIn("WAL", page)
                    archive = self.client.get(address + "/download")
                    self.assertEqual(200, archive.status_code)
                    self.assertEqual(uses_sqlite_phase, archive.data[4] == 10)
                else:
                    self.assertNotIn('id="phasepack-sqlite-snapshot-note"', page)

    def test_permission_and_size_limits_apply_to_both_views(self):
        address = self.address("small.bin", b"small")
        with patch("app.documents_routes_transfer.VirtualFileSystem.allows", return_value=False):
            for endpoint in ("download", "compare"):
                self.assertEqual(404, self.client.get(address + "/" + endpoint).status_code)
        self.assertNotEqual(200, app.test_client().get(address + "/download").status_code)
        address = self.address("large.bin", b"x" * (LIMIT + 1))
        for endpoint in ("download", "compare"):
            redirected = self.client.get(address + "/" + endpoint)
            self.assertEqual(302, redirected.status_code)
            self.assertIn("/phasegrid/archive", redirected.headers["Location"])


    def test_busy_phasepack_rejects_both_routes_before_storage_copy(self):
        from app.documents_routes_simpleoffice_file import _PHASEPACK_SLOT

        address = self.address("busy.bin", b"sample")
        large = self.address("large-busy.bin", b"x" * (LIMIT + 1))
        self.assertTrue(_PHASEPACK_SLOT.acquire(blocking=False))
        try:
            with patch("app.documents_routes_simpleoffice_file._read_original") as read:
                for endpoint in ("download", "compare"):
                    self.assertEqual(503, self.client.get(address + "/" + endpoint).status_code)
                    self.assertEqual(302, self.client.get(large + "/" + endpoint).status_code)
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

        adaptive = b"".join((hashlib.shake_256(f"phase-{index}".encode()).digest(137) * 30)[:4096]
                            for index in range(256))
        rng = predict(1, 0x9FE5A025, 65536)
        layered = bytes((value + (30 if i % 47 == 0 else 0)) & 255 for i, value in enumerate(rng))
        decoder = self.client.get("/documents/simpleoffice-file/download/offline-decoder.html")
        self.assertEqual(200, decoder.status_code)
        from tests.test_simpleoffice_file_npy import raster_fixture
        from tests.test_simpleoffice_file_hybrid import fixture as hybrid_fixture
        from tests.test_simpleoffice_file_pcm import fixture as pcm_fixture
        from tests.test_simpleoffice_file_ply import fixture as ply_fixture
        from tests.test_simpleoffice_file_quantized import fixture as quantized_fixture
        from tests.test_simpleoffice_file_quantized import three_bit_fixture
        from tests.test_simpleoffice_file_sqlite import fixture as sqlite_fixture
        from tests.test_simpleoffice_file_stl import fixture as stl_fixture
        from tests.test_simpleoffice_file_structures import _audio
        from tests.test_simpleoffice_file_tiff import fixture as tiff_fixture
        from tools.benchmark_simpleoffice_datalogger_archives import SAMPLES, datalogger_fixture

        wav, _ = _audio()
        pdf = (Path(__file__).resolve().parents[1] / "libs/jbig2enc/fcd14492.pdf").read_bytes()
        with tempfile.TemporaryDirectory() as work:
            sqlite_bytes = sqlite_fixture(Path(work) / "snapshot.db")
        cases = (
            ("adaptive.bin", adaptive, (4, 5), "simpleoffice_phasepack_offline_sha256=pass"),
            ("generator.bin", layered, (6, 7), "simpleoffice_phasepack_generator_offline_sha256=pass"),
            ("array.npy", raster_fixture(), (10,), "simpleoffice_phasepack_npy_offline_sha256=pass"),
            ("pdf-layout.pdf", pdf, (8, 9), "simpleoffice_phasepack_pdf_layout_offline_sha256=pass"),
            ("structure.wav", wav, (10,), "simpleoffice_phasepack_structures_offline_sha256=pass"),
            ("datalogger.csv", datalogger_fixture(SAMPLES[-1][1]), (10, 11), "simpleoffice_phasepack_csv_offline_sha256=pass"),
            ("pcm-predictor.wav", pcm_fixture(), (10,), "simpleoffice_phasepack_pcm_offline_sha256=pass"),
            ("quantized.bin", quantized_fixture(65536), (10,), "simpleoffice_phasepack_quantized_offline_sha256=pass"),
            ("quantized3.bin", three_bit_fixture(65539), (10,), "simpleoffice_phasepack_quantized_three_bit_offline_sha256=pass"),
            ("snapshot.db", sqlite_bytes, (10,), "simpleoffice_phasepack_sqlite_offline_sha256=pass"),
            ("tiff-rgb.tif", tiff_fixture(), (10,), "simpleoffice_phasepack_tiff_offline_sha256=pass"),
            ("mesh.stl", stl_fixture(), (10,), "simpleoffice_phasepack_stl_offline_sha256=pass"),
            ("mesh.ply", ply_fixture(), (10,), "simpleoffice_phasepack_ply_offline_sha256=pass"),
            ("hybrid.csv", hybrid_fixture(), (11,), "simpleoffice_phasepack_hybrid_offline_sha256=pass"),
        )
        for name, data, modes, marker in cases:
            with self.subTest(mode=name):
                self._verify_offline_download(name, data, modes, marker, decoder.data, expect, sync_playwright)

        from tests.test_simpleoffice_file_passes import fixture as passes_fixture
        self._verify_offline_download(
            "logger.csv", passes_fixture(), (12,), "simpleoffice_phasepack_multipass_offline_sha256=pass",
            decoder.data, expect, sync_playwright, passes=True,
        )

        from app.simpleoffice_file_zstd import encoder as zstd_encoder
        if zstd_encoder():
            address = self.address("zstd-logger.csv", passes_fixture())
            archive = self.client.get(address + "/download?passes=1&codec=zstd")
            self.assertEqual(200, archive.status_code)
            self.assertEqual(13, archive.data[4])
            self._verify_offline_archive(
                "zstd-logger.csv", passes_fixture(), archive.data,
                "simpleoffice_phasepack_zstd_offline_sha256=pass", decoder.data, expect, sync_playwright,
            )
        elif os.environ.get("SIMPLEOFFICE_REQUIRE_PHASEPACK_ZSTD") == "1":
            self.fail("zstd missing on required browser coverage")

        from app.simpleoffice_file_passes import candidates
        from tests.test_simpleoffice_file_passes import rounded_archive, rounded_fixture

        for bits, transform in ((2, 2), (4, 3)):
            raw, inner = rounded_fixture(bits)
            frame = dict(candidates(2, inner))[2]
            self.assertEqual(transform, frame[2])
            name = f"rounded-{bits}.bin"
            self._verify_offline_archive(
                name, raw, rounded_archive(raw, frame, name.encode()),
                f"simpleoffice_phasepack_round{bits}_offline_sha256=pass", decoder.data, expect, sync_playwright,
            )

    def _verify_offline_download(self, name, raw, modes, marker, decoder, expect, sync_playwright, passes=False):
        address = self.address(name, raw)
        bundle = self.client.get(address + "/download", query_string={"passes": 1} if passes else None)
        self.assertEqual(200, bundle.status_code)
        self.assertIn(bundle.data[4], modes)
        if name in ("generator.bin", "pdf-layout.pdf", "structure.wav", "datalogger.csv", "pcm-predictor.wav", "snapshot.db",
                    "tiff-rgb.tif", "mesh.stl", "mesh.ply", "hybrid.csv"):
            compare_page = self.client.get(address + "/compare")
            self.assertEqual(200, compare_page.status_code)
            labels = {"generator.bin": r"Generator(vorteil| advantage)",
                      "pdf-layout.pdf": r"Vorteil der PDF-Vorstufe|PDF transform advantage",
                      "structure.wav": r"Erkannte Struktur|Detected structure",
                      "datalogger.csv": r"CSV · Feld-Spuren \+ Deflate",
                      "pcm-predictor.wav": r"WAV · PCM-Vorhersage",
                      "snapshot.db": r"SQLite · Seitengruppen",
                      "tiff-rgb.tif": r"TIFF · ",
                      "mesh.stl": r"STL · Eckpunkttabelle",
                      "mesh.ply": r"PLY · ",
                      "hybrid.csv": r"CSV · Feld-Spuren \+ Phase adaptiv 4/64 KiB \+ Deflate"}
            self.assertRegex(compare_page.get_data(as_text=True), labels[name])
        self._verify_offline_archive(name, raw, bundle.data, marker, decoder, expect, sync_playwright)

    def _verify_offline_archive(self, name, raw, archive_bytes, marker, decoder, expect, sync_playwright):
        with tempfile.TemporaryDirectory() as work, sync_playwright() as pw:
            root = Path(work)
            helper = root / "offline.html"
            helper.write_bytes(decoder)
            archive = root / "source.simpleoffice-phasepack"
            archive.write_bytes(archive_bytes)
            damaged = bytearray(archive_bytes)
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
                self.assertIsNone(page.locator("#sof-result").get_attribute("href"))
                page.locator("#sof-archive").set_input_files(str(archive))
                expect(page.locator("#sof-status")).to_contain_text("erfolgreich geprüft")
                with page.expect_download() as downloading:
                    page.locator("#sof-result").click()
                original = downloading.value
                self.assertEqual(name, original.suggested_filename)
                self.assertEqual(hashlib.sha256(raw).digest(), hashlib.sha256(original.path().read_bytes()).digest())
                self.assertEqual([], web_requests)
                if name == "pcm-predictor.wav":
                    self._verify_offline_format_errors(page, root, archive_bytes, expect)
                    self.assertEqual([], web_requests)
                print(marker, flush=True)
            finally:
                browser.close()


    def _verify_offline_format_errors(self, page, root, archive, expect):
        offset = 16 + int.from_bytes(archive[6:8], "big")
        layout = zlib.decompress(archive[offset:])
        self.assertEqual(b"PCM1", layout[:4])
        unknown_tag = archive[:offset] + zlib.compress(b"PCM9" + layout[4:])
        unknown_mode = archive[:4] + bytes([127]) + archive[5:]
        invalid_header = unknown_mode[:6] + b"\0\0" + unknown_mode[8:]
        for index, (candidate, label) in enumerate((
            (unknown_tag, "Archivformat nicht erkannt"),
            (unknown_mode, "Archivformat nicht erkannt"),
            (invalid_header, "beschädigtes Archiv"),
            (archive[:offset] + zlib.compress(layout[:14]), "beschädigtes Archiv"),
        )):
            path = root / f"case-{index}.simpleoffice-phasepack"
            path.write_bytes(candidate)
            page.locator("#sof-archive").set_input_files(str(path))
            expect(page.locator("#sof-status")).to_contain_text(label)
            expect(page.locator("#sof-result")).to_be_hidden()
            self.assertIsNone(page.locator("#sof-result").get_attribute("href"))
        print("simpleoffice_phasepack_versioned_helper_errors=pass", flush=True)
