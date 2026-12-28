"""Authenticated full-app ordinary staged document tests with temporary data."""
import hashlib
import json
import os
import threading
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from tests import test_finance_amazon_preview as fixture


class DocumentStagingHttpTests(unittest.TestCase):
    def setUp(self):
        fixture.AmazonPreviewHttpTests.setUp(self)
        from app.document_store import DocumentStore
        DocumentStore(self.root).initialize()
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.addCleanup(setattr, self.app, "instance_path", self.app.instance_path)
        self.app.instance_path = private.name
        config = patch.dict(self.app.config, UPLOAD_LIMIT_MIB=0, UPLOAD_STAGING_AVAILABLE=True,
                            MAX_CONTENT_LENGTH=512 * 1024 * 1024, WEBDAV_UPLOAD_SCAN=False)
        config.start()
        self.addCleanup(config.stop)
        self.base = "/documents/upload/staging"
        self.payload = b"example document\n" * 100
        self.filename = "Beispiel ä.txt"
        self.headers = {"X-CSRF-Token": "m" * 40, "Upload-Filename": quote(self.filename, safe="")}
        self.stage_dir = Path(private.name) / ".simpleoffice-upload-staging-v1"

    def initialize(self, payload=None, filename=None):
        data = self.payload if payload is None else payload
        return self.client.post(self.base, json={"purpose": "document-file", "total_bytes": len(data),
                                "sha256": hashlib.sha256(data).hexdigest(),
                                "filename": filename if filename is not None else self.filename},
                                headers=self.headers)

    def new(self, payload=None):
        response = self.initialize(payload)
        self.assertEqual(201, response.status_code, response.get_data(as_text=True))
        status = response.get_json()
        return self.base + "/" + status["upload_id"], status

    def put(self, path, data, offset=0, headers=None, digest=None):
        return self.client.put(path, data=data, content_type="application/octet-stream",
                               headers={**(self.headers if headers is None else headers),
                                        "Upload-Offset": str(offset),
                                        "Upload-Chunk-SHA256": digest or hashlib.sha256(data).hexdigest()})

    def test_multi_chunk_real_document_lost_ack_and_head(self):
        from app.document_store import DocumentStore
        data = b"x" * (9 * 1024**2)
        target, status = self.new(data)
        chunk = status["chunk_bytes"]
        self.assertEqual(8 * 1024**2, chunk)
        self.assertEqual(200, self.put(target, data[:chunk]).status_code)
        self.assertEqual(200, self.client.head(target, headers=self.headers).status_code)
        self.assertEqual(chunk, self.client.get(target, headers=self.headers).get_json()["offset"])
        self.assertEqual(chunk, self.put(target, data[:chunk]).get_json()["offset"])
        self.assertEqual("ready", self.put(target, data[chunk:], chunk).get_json()["state"])
        response = self.client.post(target + "/finalize", headers=self.headers)
        self.assertEqual(200, response.status_code, response.get_data(as_text=True))
        first = response.get_json()
        second = self.client.post(target + "/finalize", headers=self.headers).get_json()
        self.assertEqual(first["document_id"], second["document_id"])
        self.assertTrue(second["replayed"])
        store = DocumentStore(self.root)
        meta = store.get_document(first["document_id"])
        self.assertEqual(data, (self.root / meta["last_path"]).read_bytes())
        self.assertEqual(self.filename, meta["attributes"]["chunk_upload_origin"]["original_name"])
        self.assertFalse(any(self.stage_dir.glob("*.part")))
        self.assertEqual("committed", self.client.get(target, headers=self.headers).get_json()["state"])

    def test_bad_name_wrong_binding_csrf_and_cancel(self):
        self.assertEqual(400, self.initialize(filename="../other.txt").status_code)
        self.assertEqual(400, self.initialize(filename="\ud800").status_code)
        target, _ = self.new()
        self.assertEqual(400, self.put(target, self.payload, digest="0" * 64).status_code)
        wrong = {**self.headers, "Upload-Filename": "other.txt"}
        self.assertEqual(404, self.client.get(target, headers=wrong).status_code)
        self.assertEqual(404, self.put(target, self.payload, headers=wrong).status_code)
        self.assertEqual(403, self.put(target, self.payload, headers={}).status_code)
        self.assertEqual(204, self.client.delete(target, headers=self.headers).status_code)
        self.assertEqual(404, self.client.get(target, headers=self.headers).status_code)

    def test_denied_staging_envelopes_are_audited_without_form_parsing(self):
        from io import BytesIO
        from app.db import get_db
        from flask import request

        request_class = self.app.request_class
        original_load = request_class._load_form_data
        parsed = []

        def observe_form_load(value):
            if (request.endpoint or "").startswith("documents.document_staging_"):
                parsed.append(request.endpoint)
            return original_load(value)

        def audit_detail(endpoint, status):
            with self.app.app_context():
                row = get_db().execute(
                    "SELECT detail FROM security_event WHERE json_extract(detail,'$.endpoint')=? "
                    "ORDER BY id DESC LIMIT 1", (endpoint,),
                ).fetchone()
            self.assertIsNotNone(row)
            detail = json.loads(row["detail"])
            self.assertEqual(status, detail["status"])
            self.assertEqual([], detail["form_fields"])
            self.assertEqual([], detail["file_fields"])

        unused = self.base + "/" + "0" * 32
        with patch.object(request_class, "_load_form_data", observe_form_load):
            cases = (
                ("POST", self.base, {"fixture": "x"}, "application/x-www-form-urlencoded",
                 "documents.document_staging_initialize", 415),
                ("PUT", unused, {"file": (BytesIO(b"x"), "fixture.txt")}, "multipart/form-data",
                 "documents.document_staging_item", 415),
                ("POST", unused + "/finalize", {"fixture": "x"}, "application/x-www-form-urlencoded",
                 "documents.document_staging_finalize", 400),
            )
            for method, path, body, mime, endpoint, expected in cases:
                with self.subTest(method=method, endpoint=endpoint):
                    parsed.clear()
                    reply = self.client.open(path, method=method, data=body, content_type=mime,
                                             headers=self.headers)
                    self.assertEqual(expected, reply.status_code)
                    self.assertEqual([], parsed)
                    audit_detail(endpoint, expected)
        self.assertFalse(self.stage_dir.exists())

        # Valid staged requests still function and retain metadata-only audit.
        target, _ = self.new()
        audit_detail("documents.document_staging_initialize", 201)
        self.assertEqual(200, self.put(target, self.payload).status_code)
        audit_detail("documents.document_staging_item", 200)
        self.assertEqual(204, self.client.delete(target, headers=self.headers).status_code)
        audit_detail("documents.document_staging_item", 204)

    def test_feature_revoke_and_lowered_limit(self):
        from app.db import get_db
        data = b"x" * (1024**2 + 1)
        target, _ = self.new(data)
        with patch.dict(self.app.config, UPLOAD_LIMIT_MIB=1, MAX_CONTENT_LENGTH=1024**2):
            self.assertEqual(413, self.initialize(data).status_code)
            self.assertEqual(413, self.put(target, data[:512]).status_code)
        with self.app.app_context():
            db = get_db()
            user = db.execute("SELECT id FROM user WHERE username='amazon-test'").fetchone()["id"]
            db.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP)", (user, "documents"))
            db.commit()
        self.assertEqual(403, self.client.get(target, headers=self.headers).status_code)
        self.assertEqual(403, self.put(target, data).status_code)

    def test_vfs_acl_revocation_before_publish(self):
        from app.db import get_db
        from app.document_store import DocumentStore
        from app.password_security import hash_password
        with self.app.app_context():
            db = get_db()
            db.execute("INSERT INTO user(username,password,is_admin,created_at,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                       ("other", hash_password("test-only-password")))
            db.commit()
        target, _ = self.new()
        self.assertEqual(200, self.put(target, self.payload).status_code)
        store = DocumentStore(self.root)
        policy = store.ensure_folder_policy(self.root)
        existing = json.loads(policy.read_text())
        existing.update(access_enabled=True, grants=[])
        policy.write_text(json.dumps(existing))
        self.assertEqual(404, self.client.post(target + "/finalize", headers=self.headers).status_code)
        self.assertFalse((self.root / "inbox").exists())

    def _documents_permission(self, allowed):
        from app.db import get_db
        db=get_db()
        user=db.execute("SELECT id FROM user WHERE username='amazon-test'").fetchone()['id']
        db.execute("DELETE FROM user_permission WHERE user_id=? AND feature='documents'",(user,))
        if not allowed:
            db.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP)",
                       (user,'documents'))
        db.commit()

    def _assert_neutral_staging_denial(self,response,*private_values):
        self.assertEqual(404,response.status_code)
        self.assertEqual({'error':'not_found'},response.get_json())
        self.assertEqual('private, no-store',response.headers['Cache-Control'])
        self.assertEqual('no-referrer',response.headers['Referrer-Policy'])
        for value in private_values:
            self.assertNotIn(value.encode(),response.data)

    def test_late_initialize_revocation_releases_no_token(self):
        from app.upload_staging import ChunkStaging
        captured=[]
        real_start=ChunkStaging.start
        def start_then_revoke(stage,*args,**kwargs):
            value=real_start(stage,*args,**kwargs)
            captured.append(value)
            self._documents_permission(False)
            return value
        with patch.object(ChunkStaging,'start',start_then_revoke):
            response=self.initialize(payload=b'private synthetic upload')
        self.assertEqual(1,len(captured))
        token=captured[0]['upload_id']
        self._assert_neutral_staging_denial(response,token)
        with self.app.app_context(): self._documents_permission(True)
        # Only the test fixture knows the withheld token. The bounded stage
        # was not deleted or committed; explicit authorized cleanup still works.
        target=self.base+'/'+token
        self.assertEqual(0,self.client.get(target,headers=self.headers).get_json()['offset'])
        self.assertEqual(204,self.client.delete(target,headers=self.headers).status_code)
        self.assertFalse(any((self.root / "inbox").glob("*")))

    def test_late_status_revocation_and_post_vfs_auth_version_recheck(self):
        from app import documents_routes_staged_upload as route
        from app.db import get_db
        from app.virtual_filesystem import VirtualFileSystem
        target,_=self.new(b'synthetic progress')
        self.assertEqual(200,self.put(target,b'synthetic progress').status_code)
        for boundary in ('status','vfs','role','session','head'):
            with self.subTest(boundary=boundary):
                observed=[]
                if boundary=='role':
                    with self.app.app_context():
                        get_db().execute("UPDATE user SET is_admin=1 WHERE username='amazon-test'");get_db().commit()
                real_status=route.document_stage_status
                real_require=VirtualFileSystem.require
                def status_then_revoke(*args,**kwargs):
                    value=real_status(*args,**kwargs); observed.append('read')
                    if boundary=='session':
                        from flask import session
                        session['_csrf_token']='n'*40
                    elif boundary not in {'vfs','role'}: self._documents_permission(False)
                    return value
                def require_then_revoke(vfs,*args,**kwargs):
                    value=real_require(vfs,*args,**kwargs)
                    if boundary in {'vfs','role'} and observed==['read']:
                        statement=("UPDATE user SET auth_version=auth_version+1 WHERE username='amazon-test'" if boundary=='vfs' else
                                   "UPDATE user SET is_admin=0 WHERE username='amazon-test'")
                        get_db().execute(statement);get_db().commit()
                        observed.append('vfs')
                    return value
                with patch.object(route,'document_stage_status',side_effect=status_then_revoke), \
                     patch.object(VirtualFileSystem,'require',require_then_revoke):
                    response=(self.client.head if boundary=='head' else self.client.get)(target,headers=self.headers)
                with self.app.app_context():
                    if boundary=='vfs':
                        if 'vfs' in observed:
                            get_db().execute("UPDATE user SET auth_version=auth_version-1 WHERE username='amazon-test'");get_db().commit()
                    elif boundary=='role':
                        get_db().execute("UPDATE user SET is_admin=0 WHERE username='amazon-test'");get_db().commit()
                    elif boundary!='session': self._documents_permission(True)
                if boundary=='session':
                    with self.client.session_transaction() as state: state['_csrf_token']='m'*40
                self.assertEqual(['read','vfs'] if boundary in {'vfs','role'} else ['read'],observed)
                if boundary=='head':
                    self.assertEqual(404,response.status_code); self.assertEqual(b'',response.data)
                    self.assertEqual('private, no-store',response.headers['Cache-Control'])
                else:
                    self._assert_neutral_staging_denial(response,target.rsplit('/',1)[-1])
                self.assertEqual(len(b'synthetic progress'),self.client.get(target,headers=self.headers).get_json()['offset'])

    def test_late_status_target_acl_revocation_withholds_progress(self):
        from app import documents_routes_staged_upload as route
        from app.db import get_db
        from app.document_store import DocumentStore
        from app.password_security import hash_password
        with self.app.app_context():
            db=get_db();db.execute("INSERT INTO user(username,password,is_admin,created_at,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                                  ('other-synthetic-user',hash_password('test-only-password')));db.commit()
        policy=DocumentStore(self.root).ensure_folder_policy(self.root)
        previous=policy.read_bytes()
        target,_=self.new(b'known progress')
        self.assertEqual(200,self.put(target,b'known progress').status_code)
        real_status=route.document_stage_status
        observed=[]
        def status_then_revoke(*args,**kwargs):
            value=real_status(*args,**kwargs)
            self.assertEqual(len(b'known progress'),value['offset'])
            denied=json.loads(previous);denied.update(access_enabled=True,inherit=False,grants=[])
            policy.write_text(json.dumps(denied));observed.append(True)
            return value
        try:
            with patch.object(route,'document_stage_status',side_effect=status_then_revoke):
                response=self.client.get(target,headers=self.headers)
            self.assertEqual([True],observed)
            self._assert_neutral_staging_denial(response,target.rsplit('/',1)[-1])
        finally:
            policy.write_bytes(previous)
        self.assertEqual(len(b'known progress'),self.client.get(target,headers=self.headers).get_json()['offset'])

    def test_late_finalize_cleanup_and_replay_revocation_withhold_receipt_without_rollback(self):
        from app.document_store import DocumentStore
        from app.upload_document_finalize import verify_document
        from app.upload_staging import ChunkStaging
        target,_=self.new(b'known committed original')
        self.assertEqual(200,self.put(target,b'known committed original').status_code)
        token=target.rsplit('/',1)[-1]
        real_remove=ChunkStaging._remove
        observed=[]
        def cleanup_then_revoke(stage,db,upload_id):
            result=real_remove(stage,db,upload_id)
            self.assertEqual(token,upload_id)
            receipt=db.execute("SELECT phase,document_id FROM document_finalize WHERE id=?",(upload_id,)).fetchone()
            self.assertEqual('done',receipt['phase']);observed.append(receipt['document_id'])
            self._documents_permission(False)
            return result
        with patch.object(ChunkStaging,'_remove',cleanup_then_revoke):
            response=self.client.post(target+'/finalize',headers=self.headers)
        self.assertEqual(1,len(observed)); document_id=observed[0]
        with self.app.app_context(): self._documents_permission(True)
        with self.subTest(boundary='cleanup'):
            self._assert_neutral_staging_denial(response,document_id,token)
        original=DocumentStore(self.root).get_document(document_id)
        self.assertEqual(b'known committed original',(self.root/original['last_path']).read_bytes())
        self.assertFalse(any(self.stage_dir.glob('*.part')))
        self.assertEqual('committed',self.client.get(target,headers=self.headers).get_json()['state'])
        def receipt_then_revoke(*args,**kwargs):
            value=verify_document(*args,**kwargs)
            self.assertEqual(document_id,value['document_id']);self._documents_permission(False)
            return value
        with patch('app.upload_document_finalize.verify_document',side_effect=receipt_then_revoke):
            response=self.client.post(target+'/finalize',headers=self.headers)
        with self.app.app_context(): self._documents_permission(True)
        with self.subTest(boundary='receipt-readback'):
            self._assert_neutral_staging_denial(response,document_id,token)
        replay=self.client.post(target+'/finalize',headers=self.headers)
        self.assertEqual(200,replay.status_code)
        self.assertEqual({'document_id':document_id,'replayed':True},replay.get_json())
        self.assertEqual(1,len([d for d in DocumentStore(self.root).list_documents() if d['last_path']==original['last_path']]))
        self.assertEqual(b'known committed original',(self.root/original['last_path']).read_bytes())

    def test_initialize_releases_token_only_after_actual_target_authorization(self):
        from app.db import get_db
        from app.document_store import DocumentStore
        from app.password_security import hash_password
        from app.upload_staging import ChunkStaging
        from app.upload_document_finalize import document_target
        from app.virtual_filesystem import VirtualFileSystem
        with self.app.app_context():
            db=get_db();db.execute("INSERT INTO user(username,password,is_admin,created_at,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                                  ('other-init-synthetic-user',hash_password('test-only-password')));db.commit()
        policy=DocumentStore(self.root).ensure_folder_policy(self.root)
        previous=policy.read_bytes()
        real_start=ChunkStaging.start; real_require=VirtualFileSystem.require
        for denied in (False,True):
            with self.subTest(denied=denied):
                captured=[]; checked=[]
                def start(stage,account,*args,**kwargs):
                    value=real_start(stage,account,*args,**kwargs)
                    captured.append((account,value['upload_id']))
                    if denied:
                        policy_value=json.loads(previous);policy_value.update(access_enabled=True,inherit=False,grants=[])
                        policy.write_text(json.dumps(policy_value))
                    return value
                def require(vfs,actor,target,right='read'):
                    if captured: checked.append((target,right))
                    return real_require(vfs,actor,target,right)
                try:
                    with patch.object(ChunkStaging,'start',start), patch.object(VirtualFileSystem,'require',require):
                        response=self.initialize(b'actual target check')
                    account,token=captured[0]
                    if denied: self._assert_neutral_staging_denial(response,token)
                    else:
                        self.assertEqual(201,response.status_code)
                        self.assertEqual(token,response.get_json()['upload_id'])
                    self.assertEqual([(document_target(account,token,self.filename),'write')],checked)
                finally:
                    policy.write_bytes(previous)
                self.assertEqual(0,self.client.get(self.base+'/'+token,headers=self.headers).get_json()['offset'])
                self.assertEqual(204,self.client.delete(self.base+'/'+token,headers=self.headers).status_code)
                self.assertFalse(any((self.root/'inbox').glob('*')))

    def test_documents_page_advertises_only_available_ordinary_upload(self):
        page = self.client.get("/documents/")
        self.assertEqual(200, page.status_code)
        self.assertIn("data-document-stage-url", page.get_data(as_text=True))
        self.assertIn("Große Einzeldatei", page.get_data(as_text=True))
        self.assertIn("document-upload-form", page.get_data(as_text=True))
        self.assertFalse(self.stage_dir.exists())
        with patch.dict(self.app.config, UPLOAD_STAGING_AVAILABLE=False):
            self.assertNotIn("data-document-stage-url", self.client.get("/documents/").get_data(as_text=True))

    def test_waitress_exact_chunk_boundary_and_verified_document(self):
        from http.client import HTTPConnection
        from waitress import create_server, wasyncore
        data = b"x" * (9 * 1024**2)
        cookie = self.client.get_cookie(self.app.config.get("SESSION_COOKIE_NAME", "session"))
        headers = {**self.headers, "Cookie": f"{cookie.key}={cookie.value}", "Connection": "close"}
        socket_map = {}
        server = create_server(self.app, map=socket_map, host="127.0.0.1", port=0, threads=2,
                               max_request_body_size=16*1024**2, channel_timeout=5,
                               asyncore_loop_timeout=0.1)
        stop = threading.Event()
        def serve():
            while not stop.is_set():
                wasyncore.loop(timeout=0.1, count=1, map=socket_map)
        worker = threading.Thread(target=serve, daemon=True)
        worker.start()
        try:
            def call(method, path, body=None, extra=None):
                connection = HTTPConnection("127.0.0.1", server.effective_port, timeout=20)
                try:
                    connection.request(method, path, body=body, headers={**headers, **(extra or {})})
                    result = connection.getresponse()
                    return result.status, result.read()
                finally:
                    connection.close()
            init = json.dumps({"purpose": "document-file", "total_bytes": len(data),
                               "sha256": hashlib.sha256(data).hexdigest(), "filename": self.filename}).encode()
            code, body = call("POST", self.base, init, {"Content-Type": "application/json"})
            self.assertEqual(201, code, body[:300])
            stage = json.loads(body)
            target = self.base + "/" + stage["upload_id"]
            chunk = stage["chunk_bytes"]
            self.assertEqual(8 * 1024**2, chunk)
            def put(piece, offset=0, digest=None):
                return call("PUT", target, piece, {"Content-Type": "application/octet-stream",
                            "Upload-Offset": str(offset), "Upload-Chunk-SHA256": digest or hashlib.sha256(piece).hexdigest()})
            self.assertEqual(400, put(data[:chunk], digest="0" * 64)[0])
            self.assertEqual(413, put(data[:chunk] + b"x")[0])
            self.assertEqual(0, json.loads(call("GET", target)[1])["offset"])
            self.assertEqual(chunk, json.loads(put(data[:chunk])[1])["offset"])
            self.assertEqual(chunk, json.loads(put(data[:chunk])[1])["offset"])
            self.assertEqual("ready", json.loads(put(data[chunk:], chunk)[1])["state"])
            code, body = call("POST", target + "/finalize", b"")
            self.assertEqual(200, code, body[:300])
            result = json.loads(body)
            code, body = call("POST", target + "/finalize", b"")
            self.assertEqual(200, code, body[:300])
            self.assertEqual(result["document_id"], json.loads(body)["document_id"])
            self.assertTrue(json.loads(body)["replayed"])
        finally:
            stop.set()
            worker.join(timeout=5)
            server.close()
            server.task_dispatcher.shutdown()

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_DOCUMENT_STAGING_BROWSER") == "1", "prepared Chromium runner required")
    def test_browser_document_stage_lost_final_ack_de_en(self):
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server
        payload = b"example document" * 100
        cookie_name = self.app.config.get("SESSION_COOKIE_NAME", "session")
        with make_server("127.0.0.1", 0, self.app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(executable_path=os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None)
                    try:
                        for language, width, resume in (("de", 390, "Import fortsetzen"), ("en", 1280, "Resume import")):
                            with self.client.session_transaction() as state:
                                state["simpleoffice_language"] = language
                            cookie = self.client.get_cookie(cookie_name)
                            with browser.new_context(viewport={"width": width, "height": 844}) as ctx:
                                ctx.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                                page = ctx.new_page()
                                page.goto(origin + "/documents/")
                                form = page.locator("form[data-document-stage-url]")
                                expect(form).to_be_visible()
                                field = form.locator('input[type="file"]')
                                if language == "de":
                                    # The user's existing Documents picker automatically
                                    # hands a large ordinary file to the staged form.
                                    field = page.locator("#document-files")
                                    page.locator("#archive").uncheck()
                                    file_bytes = b"x" * (9 * 1024**2)
                                else:
                                    file_bytes = payload
                                field.set_input_files({"name": f"example-{language}.txt", "mimeType": "text/plain", "buffer": file_bytes})
                                lost = []
                                def lose_final(route):
                                    if not lost:
                                        response = route.fetch()
                                        self.assertEqual(200, response.status)
                                        lost.append(response.json()["document_id"])
                                        route.abort()
                                    else:
                                        route.continue_()
                                page.route("**/upload/staging/*/finalize", lose_final)
                                submit = form.locator('button[type="submit"]')
                                start = page.locator('#document-upload-form button[type="submit"]') if language == "de" else submit
                                expect(start).to_be_enabled()
                                start.focus()
                                page.keyboard.press("Enter")
                                expect(submit).to_have_text(resume, timeout=30000)
                                submit.focus()
                                page.keyboard.press("Enter")
                                link = form.locator("[data-stage-open]")
                                expect(link).to_be_visible(timeout=15000)
                                expect(link).to_be_focused()
                                self.assertIn(lost[0], link.get_attribute("href"))
                                if language == "de":
                                    expect(page.locator("#document-selection")).to_have_text("Datei importiert und geprüft.")
                                expect(form.locator("[data-stage-new]")).to_be_visible()
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                worker.join(timeout=5)

    def test_unauthenticated_and_disabled_runtime_never_create(self):
        self.assertEqual(403, self.app.test_client().post(self.base, json={}).status_code)
        with patch.dict(self.app.config, UPLOAD_STAGING_AVAILABLE=False):
            self.assertEqual(404, self.initialize().status_code)
        self.assertFalse(self.stage_dir.exists())
