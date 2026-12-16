"""Portfolio selection and offline compatibility of the one PhaseGrid container."""
import hashlib
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

from app import phase_archive, simpleoffice_file
from tools import phasegrid_codec
from tools.phasegrid_canvas import encode as legacy_canvas
from tools.phasegrid_canvas import pack_bundle as old_bundle


class UnifiedPhaseArchiveTests(unittest.TestCase):
    def setUp(self):
        self.plain = hashlib.shake_256(b"repeat a nonperiodic 2 KiB block").digest(2048) * 8

    def test_selects_phasepack_when_it_produces_the_smaller_complete_archive(self):
        archive, report = phase_archive.pack(self.plain, "repeat.bin")
        self.assertEqual(archive[:4], b"SPG2")
        self.assertEqual(archive[36], phase_archive.PHASEPACK)
        self.assertLess(report["sizes"]["phasepack"], report["sizes"]["phasegrid"])
        self.assertEqual(len(archive), min(report["sizes"].values()))

    def test_rejects_duplicate_bundle_names_and_out_of_scope_input(self):
        with self.assertRaises(ValueError):
            phase_archive.pack_bundle([("a.txt", b"a", b""), ("A.txt", b"b", b"")])
        with self.assertRaises(ValueError):
            phase_archive.pack(b"x" * (phase_archive.SINGLE_LIMIT + 1), "large.dat")

    @unittest.skipUnless(shutil.which("node"), "requires Node for real offline decoder")
    def test_single_bundle_and_legacy_formats_roundtrip_without_network(self):
        pairs = [("repeat.bin", self.plain, b""), ("second.txt", b"A" * 800, b"")]
        grid_raw, _ = phasegrid_codec.pack(b"A" * 800)
        new, _ = phase_archive.pack(self.plain, "repeat.bin")
        batch, _ = phase_archive.pack_bundle(pairs)
        metadata = b"fixture only"
        canvas_batch, _ = phase_archive.pack_bundle([(*row[:2], metadata) for row in pairs])
        self.assertEqual(canvas_batch[36], phase_archive.CANVAS)
        # Exercise the other canonical tags independently of which wins on a
        # platform with a different optional Zstd installation.
        grid = phase_archive._grid_frame(grid_raw, "second.txt")
        group = phase_archive._frame(phase_archive.GROUP, b"\x02" + len(new).to_bytes(4, "big") + new
                                     + len(grid).to_bytes(4, "big") + grid)
        # Repeated, non-periodic data strongly favors the mixed candidate.
        # A decomposed member name must instead select the exact-name canvas.
        mixed_entries = [("Cafe.txt", self.plain, b""), ("copy.bin", self.plain, b"")]
        mixed_batch, _ = phase_archive.pack_bundle(mixed_entries)
        self.assertEqual(mixed_batch[36], phase_archive.GROUP)
        unicode_batch, _ = phase_archive.pack_bundle([
            ("Cafe\u0301.txt", self.plain, b""), mixed_entries[1],
        ])
        self.assertEqual(unicode_batch[36], phase_archive.CANVAS)
        legacy_batch, _ = old_bundle(pairs)
        # A regular legacy canvas above the new web limit must keep opening.
        large_files = [("large.bin", b"A" * phase_archive.LIMIT), ("tail.txt", b"Z")]
        large_body = b"\x02\x00\x00" + legacy_canvas(large_files, "raw")
        large_legacy = b"CVB1" + hashlib.sha256(large_body).digest() + large_body
        large_canonical = phase_archive._frame(phase_archive.CANVAS, large_legacy[4:])
        large_single, large_report = phase_archive.pack(b"A" * (5 * 1024 * 1024), "large.bin")
        self.assertEqual(large_single[36], phase_archive.GRID)
        self.assertNotIn("phasepack", large_report["sizes"])
        fixtures = {
            "large-single": large_single,
            "new": new, "grid": grid, "batch": batch, "canvas": canvas_batch, "group": group,
            "mixed-real": mixed_batch, "unicode": unicode_batch,
            "large-legacy": large_legacy, "large-canonical": large_canonical,
            "old-spp": simpleoffice_file.pack(self.plain, "repeat.bin"),
            "old-grid": grid_raw, "old-bundle": legacy_batch, "source": self.plain,
        }
        js_dir = Path(__file__).resolve().parents[1] / "static/js"
        with TemporaryDirectory() as work:
            for name, value in fixtures.items():
                (Path(work) / name).write_bytes(value)
            script = """
                const assert = require('node:assert/strict');
                const fs = require('node:fs');
                const path = require('node:path');
                const [js, root] = process.argv.slice(1);
                globalThis.crypto = require('node:crypto').webcrypto;
                globalThis.fzstd = require(path.join(js, 'vendor/fzstd-0.1.1.js'));
                for (const script of ['phasegrid_logger.js', 'phasegrid_decoder.js',
                     'simpleoffice_file_decoder.js', 'phasegrid_canvas.js', 'phase_archive.js'])
                    require(path.join(js, script));
                const read = name => fs.readFileSync(path.join(root, name));
                const decode = (name, fallback) => SimpleOfficeArchive.unpack(read(name), fallback);
                const expected = {'repeat.bin': read('source'), 'second.txt': Buffer.alloc(800, 65)};
                const match = (entries, names) => {
                    assert.deepEqual(entries.map(row => row.name), names);
                    for (const row of entries) assert.deepEqual(Buffer.from(row.content), expected[row.name]);
                };
                (async () => {
                    for (const name of ['new', 'old-spp']) match(await decode(name), ['repeat.bin']);
                    for (const name of ['grid', 'old-grid']) match(await decode(name, 'second.txt.phasegrid'), ['second.txt']);
                    for (const name of ['batch', 'group', 'canvas', 'old-bundle'])
                        match(await decode(name), ['repeat.bin', 'second.txt']);
                    for (const [fixture, names] of [['mixed-real', ['Cafe.txt', 'copy.bin']],
                        ['unicode', ['Cafe\u0301.txt', 'copy.bin']]]) {
                        const entries = await decode(fixture);
                        assert.deepEqual(entries.map(row => row.name), names);
                        for (const row of entries) assert.deepEqual(Buffer.from(row.content), read('source'));
                    }
                    assert.equal(Buffer.from((await decode('canvas'))[0].metadata).toString(), 'fixture only');
                    const large = await decode('large-legacy');
                    assert.deepEqual(large.map(row => row.name), ['large.bin', 'tail.txt']);
                    assert.deepEqual(Buffer.from(large[0].content), Buffer.alloc(4194304, 65));
                    assert.deepEqual(Buffer.from(large[1].content), Buffer.from('Z'));
                    await assert.rejects(decode('large-canonical'));
                    const [single] = await decode('large-single');
                    assert.equal(single.name, 'large.bin');
                    assert.deepEqual(Buffer.from(single.content), Buffer.alloc(5242880, 65));
                    for (const name of ['new', 'grid', 'batch', 'group', 'canvas']) {
                        const broken = read(name);
                        broken[broken.length - 1] ^= 1;
                        await assert.rejects(SimpleOfficeArchive.unpack(broken));
                        await assert.rejects(SimpleOfficeArchive.unpack(read(name).subarray(0, -1)));
                    }
                })().catch(error => { console.error(error); process.exitCode = 1; });
            """
            subprocess.run(["node", "-e", script, str(js_dir), work], check=True, timeout=30)
