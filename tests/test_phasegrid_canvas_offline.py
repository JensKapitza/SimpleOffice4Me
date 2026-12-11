"""Cross-language compatibility for all CVB1 archive modes."""
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from tests.test_phasegrid_canvas import canvas_fixture
from tools.phasegrid_canvas import encode
from tools.phasegrid_logger import var


def fixture():
    raw = canvas_fixture()
    return [("Mäßchen.bin", raw[:18497], bytes([0, 1, 255])),
            ("leer.txt", b"", b""), ("Fortsetzung.bin", raw[18497:], b"meta\r\n")]


def forced_archive(files, mode):
    inner = encode([(name, raw) for name, raw, _ in files], mode)
    manifest = b"".join(var(len(meta)) + meta for _, _, meta in files)
    body = bytes((len(files),)) + manifest + inner
    return b"CVB1" + hashlib.sha256(body).digest() + body


class CanvasOfflineTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "requires Node for independent JS decoder")
    def test_javascript_archive_and_metadata_round_trip(self):
        files = fixture()
        js = Path(__file__).resolve().parents[1] / "static/js"
        script = """const fs=require('node:fs'),path=require('node:path'),a=require('node:assert/strict');
const [js,w]=process.argv.slice(1);
for(const s of ['phasegrid_logger.js','phasegrid_decoder.js','phasegrid_canvas.js'])require(path.join(js,s));
const read=name=>new Uint8Array(fs.readFileSync(path.join(w,name)));
(async()=>{for(const n of [0,1,2,3,4]){
 const archive=read('arc'+n), files=await SimpleOfficePhaseGridCanvas.unpack(archive);
 a.deepEqual(files.map(f=>f.name),['Mäßchen.bin','leer.txt','Fortsetzung.bin']);
 for(const [i,f] of files.entries()){
   a.deepEqual(f.content,read('content'+i));a.deepEqual(f.metadata,read('metadata'+i));
 }
 const damaged=archive.slice();damaged[40]^=1;
 await a.rejects(SimpleOfficePhaseGridCanvas.unpack(damaged));
 await a.rejects(SimpleOfficePhaseGridCanvas.unpack(archive.subarray(0,-1)));
}})().catch(e=>{console.error(e);process.exit(1);});"""
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            for i, mode in enumerate(("raw", "per-file", "clipped", "overlap", "chain")):
                (folder / f"arc{i}").write_bytes(forced_archive(files, mode))
            for i, (_, data, meta) in enumerate(files):
                (folder / f"content{i}").write_bytes(data)
                (folder / f"metadata{i}").write_bytes(meta)
            subprocess.run(["node", "-e", script, str(js), work], timeout=15, check=True)
