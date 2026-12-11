"""Prove the page-group model with SQLite-produced data and the offline decoder."""
from contextlib import closing
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

from app.simpleoffice_file import _pack_with_profile
from app.simpleoffice_file_sqlite import MAGIC, variants
from app.simpleoffice_file_structures import identify


def fixture(path, page=4096, count=15000):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(f"PRAGMA page_size={page}")
        conn.execute("CREATE TABLE samples (id INTEGER PRIMARY KEY, stamp INTEGER, channel TEXT, value REAL, note TEXT)")
        conn.execute("CREATE INDEX sample_channel ON samples (channel, stamp)")
        conn.executemany("INSERT INTO samples VALUES(?,?,?,?,?)", (
            (i, 1700000000 + i * 5, "sensor-%02d" % (i % 19), (i * 11703 % 500000) / 197,
             "-- example object %05d -- batch %d" % (i, i % 47)) for i in range(count)
        ))
    return path.read_bytes()


class SQLitePhaseTests(unittest.TestCase):
    def test_header_and_incomplete_pages(self):
        with tempfile.TemporaryDirectory() as work:
            for size in (512, 4096, 65536):
                raw = fixture(Path(work) / f"{size}.db", size, 5000)
                self.assertEqual(identify(raw), ("SQLite", None))
                with self.subTest(page=size):
                    self.assertEqual(len(list(variants(raw))), 3)
                    self.assertEqual(list(variants(raw[:-1])), [])
                    self.assertEqual(list(variants(MAGIC + b"\0" * 2000)), [])
                    self.assertEqual(list(variants(b"not sqlite" + raw[10:])), [])

    @unittest.skipUnless(shutil.which("node"), "requires Node for real offline decoder")
    def test_sqlite_round_trip_and_bad_group_table(self):
        decoder = Path(__file__).resolve().parents[1] / "static/js/simpleoffice_file_decoder.js"
        js = """const fs=require('node:fs'), assert=require('node:assert/strict'); require(process.argv[1]);
(async () => {
 const unpack=path=>SimpleOfficeFile.unpack(new Uint8Array(fs.readFileSync(path)));
 const {data}=await unpack(process.argv[2]);
 fs.writeFileSync(process.argv[3],data);
 await assert.rejects(unpack(process.argv[4]), /invalid archive/);
})().catch(err=>{console.error(err);process.exitCode=1})"""
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            raw = fixture(root / "source.db")
            archive, stats = _pack_with_profile(raw, "source.db")
            self.assertIn("SQLite · Seitengruppen", stats["mode"])
            self.assertLess(len(archive), stats["sizes"]["Deflate ohne Strukturmodell · stark"])
            at = 16 + len("source.db")
            layout = bytearray(zlib.decompress(archive[at:]))
            self.assertEqual(layout[:4], b"SQL1")
            layout[10 + 4096] = 9
            (root / "archive").write_bytes(archive)
            (root / "bad").write_bytes(archive[:at] + zlib.compress(layout))
            restore = root / "restored.db"
            subprocess.run(["node", "-e", js, str(decoder), str(root / "archive"), str(restore), str(root / "bad")],
                           check=True)
            self.assertEqual(restore.read_bytes(), raw)
            with closing(sqlite3.connect(restore.as_uri() + "?immutable=1", uri=True)) as db:
                self.assertEqual(db.execute("PRAGMA quick_check").fetchone(), ("ok",))
                self.assertEqual(db.execute("SELECT COUNT(*) FROM samples").fetchone(), (15000,))
