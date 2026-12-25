"""Live Flask route handoff of large synthetic RAW SPG2 files, no eager body read."""
import base64
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup
from werkzeug.security import generate_password_hash

from app import app, db, phase_archive_stream as stream
from app.document_store import DocumentStore
from tests.http_api_fixture import PublicHttpTestCase
from tests.test_phase_archive_stream import fixture


class LargePhaseArchiveHttpTests(PublicHttpTestCase):
    def make_source(self, size, name="synthetic.bin"):
        root = Path(app.config["DOCUMENT_ROOT"])
        store = DocumentStore(root)
        with TemporaryFile() as original:
            digest = fixture(original, size)
            saved = store.import_upload(original, name, "owner", max_bytes=size)
        self.assertEqual(digest, saved["sha256"])
        path = f"/documents/{saved['document_id']}/phasegrid"
        return store, saved, path, digest

    def digest_response(self, response, target=None):
        checksum = hashlib.sha256()
        total = 0
        with response:
            for chunk in response.response:
                self.assertLessEqual(len(chunk), stream.CHUNK_BYTES)
                checksum.update(chunk)
                total += len(chunk)
                if target is not None:
                    target.write(chunk)
        return checksum.hexdigest(), total

    def compare(self, url):
        response = self.client.get(url + "/archive/compare")
        self.assertEqual(200, response.status_code)
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        self.assertEqual("nosniff", response.headers["X-Content-Type-Options"])
        parsed = BeautifulSoup(response.data, "html.parser")
        self.assertIn("RAW", parsed.get_text())
        self.assertNotIn("ZIP Deflate", parsed.get_text())
        expected = parsed.select_one('input[name="archive_sha256"]')["value"]
        csrf = parsed.select_one('input[name="_csrf_token"]')["value"]
        return expected, csrf

    def test_exact_64_mib_example_compare_measured_download_and_cross_language_decoder(self):
        size = 64_178_446
        _, doc, url, original = self.make_source(size)
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = "de"
        with patch("app.documents_routes_simpleoffice_file._read_original", side_effect=AssertionError("large in-memory read")):
            expected, token = self.compare(url)
            fields = {"archive_sha256": expected, "format": "unified", "_csrf_token": token}
            with TemporaryDirectory() as work:
                archive_path = Path(work) / "fixture.phasegrid"
                measured = self.client.post(url + "/download-measured", data=fields, buffered=False)
                self.assertEqual(200, measured.status_code)
                self.assertEqual("private, no-store", measured.headers["Cache-Control"])
                self.assertEqual("nosniff", measured.headers["X-Content-Type-Options"])
                self.assertIn("synthetic.bin.phasegrid", measured.headers["Content-Disposition"])
                self.assertEqual(size + 76 + len("synthetic.bin"), int(measured.headers["Content-Length"]))
                with archive_path.open("wb") as file:
                    archive_hash, length = self.digest_response(measured, file)
                self.assertEqual(expected, archive_hash)
                with archive_path.open("rb") as file:
                    info = stream.inspect_large_raw(file)
                self.assertEqual((size, original, expected, length), (
                    info.original_size, info.original_sha256, info.archive_sha256, info.archive_size))
                direct = self.client.get(url + "/archive", buffered=False)
                self.assertEqual((expected, length), self.digest_response(direct))
                changed = self.client.post(url + "/download-measured", data={**fields, "archive_sha256": "0"*64})
                self.assertEqual(409, changed.status_code)
                self.assertNotIn("Content-Disposition", changed.headers)
                self.assertEqual("private, no-store", changed.headers["Cache-Control"])
                self.assertEqual(400, self.client.post(url + "/download-measured", data={**fields, "archive_sha256": "bad"}).status_code)
                self.assertEqual(403, self.client.post(url + "/download-measured", data={"format":"unified", "archive_sha256":expected}).status_code)

                # Actual server-generated standalone helper, verified CSP.
                helper = self.client.get("/documents/phasegrid/download/unified-offline.html")
                script = helper.data.split(b"<script>", 1)[1].split(b"</script>", 1)[0]
                self.assertIn(b"sha256-" + base64.b64encode(hashlib.sha256(script).digest()), helper.data)
                script_path = Path(work) / "embedded-decoder.js"
                script_path.write_bytes(script)
                if shutil.which("node"):
                    self.run_decoder(script_path, archive_path, original, size)
            original_url = url.removesuffix("/phasegrid") + "/transfer/download"
            transfer = self.client.get(original_url, buffered=False)
            self.assertEqual(200, transfer.status_code)
            self.assertEqual((original, size), self.digest_response(transfer))
            legacy = url.removesuffix("/phasegrid") + "/simpleoffice-file"
            self.assertEqual(url + "/archive/compare", self.client.get(legacy + "/compare").headers["Location"])
            self.assertEqual(url + "/archive", self.client.get(legacy + "/download").headers["Location"])

    def run_decoder(self, script_path, archive_path, original, size):
        # File-backed Blob with bounded verification slices. The mock DOM is
        # only for loading the embedded script, not a browser claim.
        js = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {createHash,webcrypto}=require('node:crypto');
const [scriptPath,path,expected,sizeText]=process.argv.slice(1);
const size=Number(sizeText), M=1024*1024;
(async()=>{
 const blob=await fs.openAsBlob(path);
 let reads=0, readBytes=0, exported=0, change;
 const file={size:blob.size,name:'fixture.phasegrid',
  arrayBuffer(){assert.fail('whole archive read');},
  slice(a,b,type){
   const part=blob.slice(a,b,type);
   if(type!==undefined){assert.ok(readBytes>=size);exported++;return part;}
   return {async arrayBuffer(){assert.ok(b-a<=M);reads++;readBytes+=b-a;return part.arrayBuffer();}};
  }};
 const input={files:[file],addEventListener(type,fn){if(type==='change')change=fn;}};
 const results={children:[],replaceChildren(){this.children=[]},append(child){this.children.push(child);}};
 const status={}, cancel={hidden:true,addEventListener(){}}; let exportedBlob;
 const dom={documentElement:{lang:'de'},querySelector(id){return {'#canvas-input':input,'#canvas-results':results,'#canvas-state':status,'#canvas-cancel':cancel}[id]},
   createElement(){return {append(){}}}};
 const context={Uint8Array,Uint32Array,DataView,TextDecoder,TextEncoder,Blob,crypto:webcrypto,
  document:dom, URL:{createObjectURL(value){assert.equal(value.size,size);exportedBlob=value;return 'blob:verified';},revokeObjectURL(){}},
  console, setTimeout};
 context.window=context;context.addEventListener=()=>{};
 vm.runInNewContext(fs.readFileSync(scriptPath,'utf8'),context);
 await change();
 assert.equal(exported,1);
 assert.equal(reads,1+Math.ceil(size/M));
 assert.equal(results.children.length,1);
 assert.ok(status.textContent.includes('erfolgreich geprüft'));
 assert.equal(input.disabled,false);
 const digest=createHash('sha256');for await(const chunk of exportedBlob.stream())digest.update(chunk);
 assert.equal(digest.digest('hex'),expected);
 console.log('standalone Node decoder verified bounded '+size+' bytes');
})().catch(err=>{console.error(err);process.exit(1)});
"""
        subprocess.run(["node", "-e", js, str(script_path), str(archive_path), original, str(size)], check=True, timeout=30)

    def test_150_mib_boundary_and_early_downstream_close_release_slot(self):
        size = 157_286_400
        _, _, url, original = self.make_source(size, "boundary.bin")
        with patch("app.documents_routes_simpleoffice_file._read_original", side_effect=AssertionError("large in-memory read")):
            expected, _ = self.compare(url)
            partial = self.client.get(url + "/archive", buffered=False)
            self.assertEqual(200, partial.status_code)
            first = next(iter(partial.response))
            self.assertLessEqual(len(first), stream.CHUNK_BYTES)
            self.assertEqual(503, self.client.get(url + "/archive/compare").status_code)
            partial.close()  # WSGI early disconnect/close
            retry = self.client.get(url + "/archive", buffered=False)
            self.assertEqual(200, retry.status_code)
            self.assertEqual((expected, size + 76 + len("boundary.bin")), self.digest_response(retry))
            head = self.client.head(url + "/archive", buffered=False)
            self.assertEqual(200, head.status_code)
            head.close()
            self.assertEqual(expected, self.compare(url)[0])

    def test_recheck_revoked_feature_and_exact_revision_after_packing(self):
        store, doc, url, _ = self.make_source(16*1024*1024+1)
        with app.app_context():
            con = db.get_db()
            con.execute("INSERT INTO user(username,password,is_admin,created_at,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                        ("scanner", generate_password_hash("test-only-api-password")))
            con.commit()
        scanner = app.test_client()
        self._login(scanner, "scanner")
        original_encode = stream.encode_large_raw

        def revoke(*args, **kwargs):
            result = original_encode(*args, **kwargs)
            con = db.get_db()
            con.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) SELECT id,'documents',0,CURRENT_TIMESTAMP FROM user WHERE username='scanner'")
            con.commit()
            return result
        with patch("app.phase_archive_stream.encode_large_raw", side_effect=revoke):
            denied = scanner.get(url + "/archive", buffered=False)
            self.assertEqual(403, denied.status_code)
            self.assertNotIn("Content-Disposition", denied.headers)
            denied.close()

        # Slot released even after revalidation aborts. Change only synthetic
        # source bytes while the old verified artifact is being prepared.
        def replace(*args, **kwargs):
            result = original_encode(*args, **kwargs)
            path = Path(app.config["DOCUMENT_ROOT"]) / doc["last_path"]
            with path.open("r+b") as target:
                target.write(b"changed")
            store._scan_file(path, force_hash=True)
            return result
        with patch("app.phase_archive_stream.encode_large_raw", side_effect=replace):
            changed = self.client.get(url + "/archive", buffered=False)
            self.assertIn(changed.status_code, (409, 404))
            self.assertNotIn("Content-Disposition", changed.headers)
            changed.close()
        restored = self.client.get(url + "/archive", buffered=False)
        self.assertEqual(200, restored.status_code)
        restored.close()


    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_PHASEGRID_BROWSER") == "1", "requires actual Chromium")
    def test_large_measured_raw_archive_downloads_and_reopens_in_actual_offline_browser(self):
        from threading import Thread
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        def file_digest(path):
            h = hashlib.sha256()
            with Path(path).open("rb") as source:
                while chunk := source.read(stream.CHUNK_BYTES):
                    h.update(chunk)
            return h.hexdigest(), Path(path).stat().st_size

        cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
        with sync_playwright() as pw, make_server("127.0.0.1", 0, app, threaded=True) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                with pw.chromium.launch() as browser:
                    for size, width in ((64_178_446, 390), (157_286_400, 1280)):
                        with self.subTest(size=size, width=width), TemporaryDirectory() as work:
                            language = "de" if width == 390 else "en"
                            with self.client.session_transaction() as state:
                                state["simpleoffice_language"] = language
                            cookie = self.client.get_cookie(cookie_name)
                            store, doc, url, original = self.make_source(size, f"fixture-{size}.bin")
                            root = Path(work)
                            with browser.new_context(viewport={"width":width,"height":850}, accept_downloads=True) as context:
                                context.add_cookies([{"name": cookie_name, "value":cookie.value, "url":base}])
                                context.route("**/*", lambda route: route.continue_()
                                              if route.request.url.startswith(base + "/") else route.abort())
                                page = context.new_page()
                                canonical = base + url + "/archive/compare"
                                legacy = base + url.removesuffix("/phasegrid") + "/simpleoffice-file/compare"
                                # Exercise the user-reported download-format link
                                # in the smaller fixture and the direct route at the limit.
                                reply = page.goto(legacy if width == 390 else canonical)
                                self.assertEqual(200, reply.status)
                                expect(page).to_have_url(canonical)
                                if width == 390:
                                    self.assertIsNotNone(reply.request.redirected_from)
                                    self.assertEqual(legacy, reply.request.redirected_from.url)
                                else:
                                    self.assertIsNone(reply.request.redirected_from)
                                expect(page.locator("main")).to_contain_text("RAW")
                                form = page.locator('form[action$="/phasegrid/download-measured"]')
                                advertised = form.locator('input[name="archive_sha256"]').input_value()
                                with page.expect_download() as downloading:
                                    form.get_by_role("button").click()
                                archive = root / "measured.phasegrid"
                                downloading.value.save_as(archive)
                                self.assertEqual((advertised, size + 76 + len(f"fixture-{size}.bin")), file_digest(archive))
                                helper = context.request.get(base + "/documents/phasegrid/download/unified-offline.html")
                                self.assertEqual(200, helper.status)
                                (root / "helper.html").write_bytes(helper.body())
                            with browser.new_context(offline=True, accept_downloads=True, viewport={"width":width,"height":850}) as offline:
                                recovered = offline.new_page()
                                network = []
                                recovered.on("request", lambda req: network.append(req.url)
                                             if req.url.startswith(("http://", "https://")) else None)
                                recovered.goto((root / "helper.html").as_uri())
                                recovered.locator("#canvas-input").set_input_files(str(archive))
                                link = recovered.locator("#canvas-results .canvas-file")
                                state = recovered.locator("#canvas-state")
                                cancel = recovered.locator("#canvas-cancel")
                                expect(cancel).to_be_visible(timeout=10000)
                                expect(state).to_contain_text(re.compile(r"\b[1-9]?\d\s?%"), timeout=10000)
                                expect(link).to_have_count(0)
                                # Native keyboard activation, without triggering a
                                # new file read or granting permissions.
                                expect(cancel).to_have_text("Prüfung abbrechen" if language == "de" else "Cancel verification")
                                cancel.focus()
                                recovered.keyboard.press("Enter")
                                expect(state).to_contain_text("Prüfung abgebrochen" if language == "de" else "Verification cancelled")
                                expect(link).to_have_count(0)
                                expect(recovered.locator("#canvas-input")).to_be_focused()
                                expect(cancel).to_be_hidden()
                                recovered.locator("#canvas-input").set_input_files(str(archive))
                                expect(link).to_have_text(f"fixture-{size}.bin", timeout=60000)
                                expect(state).to_contain_text("100")
                                expect(cancel).to_be_hidden()
                                with recovered.expect_download(timeout=60000) as restoring:
                                    link.click()
                                self.assertEqual((original, size), file_digest(restoring.value.path()))
                                self.assertEqual([], network)
                            # Each fixture is isolated and can be discarded after both checks.
            finally:
                server.shutdown()
                thread.join(timeout=3)
