"""Synthetic full application staged Amazon preview tests."""
import hashlib
import os
import threading
from pathlib import Path
import sqlite3
import tempfile
import unittest
import zipfile
from unittest.mock import patch
from tests import test_finance_amazon_preview as fixture

FIRST, FIXTURE, _zip_fixture = fixture.FIRST, fixture.FIXTURE, fixture._zip_fixture


class AmazonStagingHttpTests(unittest.TestCase):
    def setUp(self):
        fixture.AmazonPreviewHttpTests.setUp(self)
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.addCleanup(setattr, self.app, 'instance_path', self.app.instance_path)
        self.app.instance_path = private.name
        config = patch.dict(self.app.config, UPLOAD_LIMIT_MIB=0, UPLOAD_STAGING_AVAILABLE=True, MAX_CONTENT_LENGTH=512*1024*1024)
        config.start()
        self.addCleanup(config.stop)
        self.profile = fixture.AmazonPreviewHttpTests._zip_source(self)
        self.other = fixture.AmazonPreviewHttpTests._zip_source(self, 'business')
        self.base = self.url + '/staging'
        self.headers = {'X-CSRF-Token': 'm'*40, 'Upload-Source-Profile': self.profile}
        self.stage_dir = Path(private.name) / '.simpleoffice-upload-staging-v1'
        self.payload = _zip_fixture([('orders.csv', FIXTURE)]).getvalue()

    def init(self, payload=None, source=None):
        payload = self.payload if payload is None else payload
        return self.client.post(self.base, json={'purpose':'amazon-zip','total_bytes':len(payload),'sha256':hashlib.sha256(payload).hexdigest(),'source_profile_id':source or self.profile}, headers=self.headers)

    def new(self, payload=None):
        response = self.init(payload)
        self.assertEqual(201, response.status_code, response.get_data(as_text=True))
        status = response.get_json()
        return self.base + '/' + status['upload_id'], status

    def put(self, target, payload, offset=0, digest=None, headers=None):
        return self.client.put(target,data=payload,content_type='application/octet-stream',headers={**(self.headers if headers is None else headers),'Upload-Offset':str(offset),'Upload-Chunk-SHA256':digest or hashlib.sha256(payload).hexdigest()})

    def test_feature_flag_and_precreation_source(self):
        self.assertIn('data-amazon-staging-url',self.client.get(self.url+'?source='+self.profile).get_data(as_text=True))
        with patch.dict(self.app.config, UPLOAD_STAGING_AVAILABLE=False):
            self.assertNotIn('data-amazon-staging-url',self.client.get(self.url+'?source='+self.profile).get_data(as_text=True))
            self.assertEqual(404,self.init().status_code)
        self.assertEqual(404,self.init(source='0'*32).status_code)
        self.assertEqual(403,self.app.test_client().post(self.base,json={}).status_code)
        self.assertFalse(self.stage_dir.exists())

    def test_real_multi_chunk_lost_ack_and_preview_no_persistence(self):
        from app.finance_store import FinanceStore
        payload = _zip_fixture([('orders.csv',FIXTURE),('Unrelated/ignored.bin',b'x'*(9*1024**2))],compression=zipfile.ZIP_STORED).getvalue()
        target,status=self.new(payload)
        chunk=status['chunk_bytes']
        self.assertEqual(8*1024**2,chunk)
        self.assertEqual(200,self.put(target,payload[:chunk]).status_code)
        self.assertEqual(chunk,self.client.get(target,headers=self.headers).get_json()['offset'])
        self.assertEqual(chunk,self.put(target,payload[:chunk]).get_json()['offset'])
        self.assertEqual(409,self.put(target,b'Z'*chunk).status_code)
        self.assertEqual('ready',self.put(target,payload[chunk:],chunk).get_json()['state'])
        response=self.client.post(target+'/finalize',headers=self.headers)
        self.assertEqual(200,response.status_code)
        self.assertEqual('1',response.headers.get('X-Upload-Consumed'))
        body=response.get_data(as_text=True)
        self.assertIn(FIRST,body)
        self.assertIn('orders.csv',body)
        self.assertNotIn('Unrelated/ignored.bin',body)
        self.assertEqual(404,self.client.get(target,headers=self.headers).status_code)
        self.assertFalse(any(self.stage_dir.glob('*.part')))
        self.assertFalse(any(self.root.rglob('*.zip')))
        self.assertEqual([],FinanceStore(self.root).accounts('amazon-test'))

    def test_wrong_profile_csrf_hash_gap_cancel(self):
        target,_=self.new()
        self.assertEqual(400,self.put(target,self.payload,digest='0'*64).status_code)
        self.assertEqual(409,self.put(target,self.payload,1).status_code)
        wrong={**self.headers,'Upload-Source-Profile':self.other}
        self.assertEqual(404,self.client.get(target,headers=wrong).status_code)
        self.assertEqual(404,self.put(target,self.payload,headers=wrong).status_code)
        self.assertEqual(404,self.client.delete(target,headers=wrong).status_code)
        self.assertEqual(403,self.put(target,self.payload,headers={'Upload-Source-Profile':self.profile}).status_code)
        self.assertEqual(409,self.client.post(target+'/finalize',headers=self.headers).status_code)
        self.assertEqual(0,self.client.get(target,headers=self.headers).get_json()['offset'])
        self.assertEqual(204,self.client.delete(target,headers=self.headers).status_code)
        self.assertEqual(404,self.client.get(target,headers=self.headers).status_code)

    def test_positive_cap_and_reconfiguration(self):
        big=b'x'*(1024*1024+1)
        with patch.dict(self.app.config,UPLOAD_LIMIT_MIB=1):
            self.assertEqual(413,self.init(big).status_code)
            target,status=self.new()
            self.assertEqual(1024**2,status['chunk_bytes'])
            self.assertEqual(413,self.put(target,big).status_code)
        target,_=self.new(big)
        with patch.dict(self.app.config,UPLOAD_LIMIT_MIB=1):
            self.assertEqual(413,self.put(target,self.payload).status_code)
            self.assertEqual(413,self.client.post(target+'/finalize',headers=self.headers).status_code)
            self.assertEqual(204,self.client.delete(target,headers=self.headers).status_code)

    def test_terminal_rejection_and_revoked_profile(self):
        from app.db import get_db
        from app.finance_amazon_zip import preview_amazon_zip
        invalid=b'not a zip'
        target,_=self.new(invalid)
        self.assertEqual(200,self.put(target,invalid).status_code)
        response=self.client.post(target+'/finalize',headers=self.headers)
        self.assertEqual(400,response.status_code)
        self.assertEqual('1',response.headers.get('X-Upload-Consumed'))
        self.assertEqual(404,self.client.get(target,headers=self.headers).status_code)
        target,_=self.new()
        self.assertEqual(200,self.put(target,self.payload).status_code)
        def revoke(*args,**kwargs):
            result=preview_amazon_zip(*args,**kwargs)
            db=get_db(); db.execute('DELETE FROM finance_source_profile WHERE id=?',(self.profile,)); db.commit()
            return result
        with patch('app.finance_amazon_zip.preview_amazon_zip',side_effect=revoke):
            response=self.client.post(target+'/finalize',headers=self.headers)
        self.assertEqual(409,response.status_code)
        self.assertNotIn(FIRST,response.get_data(as_text=True))
        self.assertNotIn('X-Upload-Consumed',response.headers)
        self.assertTrue(any(self.stage_dir.glob('*.part')))
        self.assertEqual(404,self.client.get(target,headers=self.headers).status_code)

    def test_head_with_chunk_fields_is_read_only_without_csrf(self):
        target,_=self.new()
        path=self.stage_dir/'staging.sqlite3'
        before=path.stat().st_mtime_ns
        response=self.client.open(target,method='HEAD',data=self.payload,content_type='application/octet-stream',headers={
            'Upload-Source-Profile':self.profile, 'Upload-Offset':'0',
            'Upload-Chunk-SHA256':hashlib.sha256(self.payload).hexdigest(),
        })
        self.assertEqual(200,response.status_code)
        self.assertEqual(b'',response.data)
        self.assertEqual(0,self.client.get(target,headers=self.headers).get_json()['offset'])
        self.assertEqual(before,path.stat().st_mtime_ns)
        self.assertEqual(0,next(self.stage_dir.glob('*.part')).stat().st_size)

    def test_expiry_session_and_readonly_status(self):
        from app.upload_staging import TTL
        target,_=self.new()
        with self.client.session_transaction() as state:
            state['_csrf_token']='n'*40
        self.assertEqual(404,self.client.get(target,headers=self.headers).status_code)
        with self.client.session_transaction() as state:
            state['_csrf_token']='m'*40
        self.assertEqual(200,self.client.get(target,headers=self.headers).status_code)
        path=self.stage_dir/'staging.sqlite3'
        with sqlite3.connect(path) as db:
            db.execute('UPDATE staging SET updated=updated-?',(TTL+1,))
        before=path.stat().st_mtime_ns
        self.assertEqual(404,self.client.get(target,headers=self.headers).status_code)
        self.assertEqual(before,path.stat().st_mtime_ns)
        self.assertEqual(404,self.client.delete(target,headers=self.headers).status_code)
        self.assertTrue(any(self.stage_dir.glob('*.part')))

    def test_foreign_account_and_current_feature_denial(self):
        from app.db import get_db
        from app.finance_source_profiles import add_source_profile
        from werkzeug.security import generate_password_hash
        target, _ = self.new()
        with self.app.app_context():
            db = get_db()
            db.execute("INSERT INTO user(username,password,is_admin,created_at,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                       ('amazon-other',generate_password_hash('other-test-password')))
            db.commit()
            uid = db.execute("SELECT id FROM user WHERE username='amazon-other'").fetchone()[0]
            other_profile = add_source_profile(db,uid,'amazon','private','Other synthetic')
        other = self.app.test_client()
        with patch.dict(self.app.config,TEST_CSRF_PROTECTION=False):
            other.post('/auth/login',data={'username':'amazon-other','password':'other-test-password'})
        with other.session_transaction() as state:
            state['_csrf_token'] = 'z'*40
        headers = {'X-CSRF-Token':'z'*40,'Upload-Source-Profile':other_profile}
        self.assertEqual(404,other.get(target,headers=headers).status_code)
        self.assertEqual(404,other.delete(target,headers=headers).status_code)
        headers['Upload-Source-Profile'] = self.profile
        self.assertEqual(404,other.get(target,headers=headers).status_code)
        with self.app.app_context():
            db = get_db()
            uid = db.execute("SELECT id FROM user WHERE username='amazon-test'").fetchone()[0]
            db.execute("INSERT OR REPLACE INTO user_permission(user_id,feature,enabled,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP)",(uid,'contacts'))
            db.commit()
        self.assertEqual(403,self.client.get(target,headers=self.headers).status_code)
        self.assertEqual(403,self.client.post(target+'/finalize',headers=self.headers).status_code)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_AMAZON_PREVIEW_BROWSER") == "1", "prepared Chromium runner required")
    def test_browser_staged_zip_resume_de_en_keyboard(self):
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server
        payload = _zip_fixture([('orders.csv', FIXTURE), ('Invoices/invoice.pdf', fixture._invoice_fixture()),
                                ('Unrelated/ignored.bin', b'x'*(9*1024**2))], compression=zipfile.ZIP_STORED).getvalue()
        cookie_name = self.app.config.get('SESSION_COOKIE_NAME','session')
        with make_server('127.0.0.1',0,self.app,threaded=True) as server:
            origin = f'http://127.0.0.1:{server.server_port}'
            thread = threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(executable_path=os.environ.get('SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH') or None)
                    try:
                        for language,width,profile,submit,resume,match in (
                            ('de',390,self.profile,'Dateien abgleichen','Fortsetzen','Passende beschriftete Bestellreferenz'),
                            ('en',1280,self.other,'Compare files','Continue','Matching labeled order reference'),
                        ):
                            with self.subTest(language=language,width=width):
                                with self.client.session_transaction() as state:
                                    state['simpleoffice_language']=language
                                cookie=self.client.get_cookie(cookie_name)
                                with browser.new_context(viewport={'width':width,'height':844}) as ctx:
                                    ctx.add_cookies([{'name':cookie_name,'value':cookie.value,'url':origin}])
                                    page=ctx.new_page()
                                    url=origin+self.url+'?source='+profile
                                    page.goto(url)
                                    form=page.locator('form[data-amazon-staging-url]')
                                    field=form.locator('#amazon-order-csv')
                                    field.set_input_files({'name':'test.zip','mimeType':'application/zip','buffer':payload})
                                    button=form.get_by_role('button',name=submit,exact=True)
                                    field.focus()
                                    for _ in range(5):
                                        page.keyboard.press('Tab')
                                        if button.evaluate('(element) => element === document.activeElement'):
                                            break
                                    expect(button).to_be_focused()
                                    lost=[]
                                    def lose_first_ack(route):
                                        if route.request.method=='PUT' and not lost:
                                            real=route.fetch()
                                            self.assertEqual(200,real.status)
                                            lost.append(real.json()['offset'])
                                            route.abort()
                                        else:
                                            route.continue_()
                                    page.route('**/amazon-preview/staging/**',lose_first_ack)
                                    page.keyboard.press('Enter')
                                    resumed=form.get_by_role('button',name=resume,exact=True)
                                    expect(resumed).to_be_enabled(timeout=30000)
                                    self.assertEqual([8*1024**2],lost)
                                    expect(form.locator('[data-stage-cancel]')).to_be_visible()
                                    with page.expect_response(lambda response: response.request.method=='POST' and response.url.endswith('/finalize')) as final:
                                        resumed.press('Enter')
                                    self.assertEqual('1',final.value.headers.get('x-upload-consumed'))
                                    expect(page.get_by_text(match,exact=False)).to_contain_text(FIRST)
                                    expect(page.locator('#main-content')).to_contain_text('orders.csv')
                                    expect(page.locator('#main-content')).to_contain_text('Invoices/invoice.pdf')
                                    self.assertEqual(url,page.url)
                                    screenshots=os.environ.get('SIMPLEOFFICE_AMAZON_ZIP_SCREENSHOTS')
                                    if screenshots:
                                        Path(screenshots).mkdir(parents=True,exist_ok=True)
                                        page.screenshot(path=str(Path(screenshots)/f'amazon-zip-stage-{language}-{width}.png'),full_page=True)
                                    page.goto(url)
                                    form=page.locator('form[data-amazon-staging-url]')
                                    form.locator('#amazon-order-csv').set_input_files({'name':'test.zip','mimeType':'application/zip','buffer':payload})
                                    with patch.dict(self.app.config,UPLOAD_LIMIT_MIB=1):
                                        with page.expect_response(lambda response: response.url==origin+self.base and response.request.method=='POST') as rejected:
                                            form.get_by_role('button',name=submit,exact=True).press('Enter')
                                        self.assertEqual(413,rejected.value.status)
                                        expect(form.locator('[data-amazon-zip-status]')).to_contain_text('Upload-Limit' if language=='de' else 'upload limit')
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)
        self.assertFalse(any(self.stage_dir.glob('*.part')))

    def test_waitress_exact_chunk_boundary_and_verified_preview(self):
        """Use the production WSGI server framing, not Flask's test input stream."""
        import json
        from http.client import HTTPConnection
        from waitress import create_server, wasyncore
        mib = 1024 * 1024
        payload = _zip_fixture([('orders.csv', FIXTURE), ('Unrelated/padding.bin', b'x'*(9*mib))],
                               compression=zipfile.ZIP_STORED).getvalue()
        cookie = self.client.get_cookie(self.app.config.get('SESSION_COOKIE_NAME','session'))
        headers = {**self.headers, 'Cookie': f'{cookie.key}={cookie.value}', 'Connection': 'close'}
        socket_map = {}
        server = create_server(self.app, map=socket_map, host='127.0.0.1', port=0, threads=2,
                               max_request_body_size=16*mib, channel_timeout=5, asyncore_loop_timeout=0.1)
        stop = threading.Event()
        def serve_until_stopped():
            while not stop.is_set():
                wasyncore.loop(timeout=0.1, count=1, map=socket_map)
        worker = threading.Thread(target=serve_until_stopped, daemon=True)
        worker.start()
        try:
            def call(method, path, body=None, extra=None):
                conn = HTTPConnection('127.0.0.1', server.effective_port, timeout=20)
                try:
                    conn.request(method,path,body=body,headers={**headers, **(extra or {})})
                    result = conn.getresponse()
                    return result.status, result.getheader('X-Upload-Consumed'), result.read()
                finally:
                    conn.close()

            def put(target, chunk, offset=0, digest=None):
                return call('PUT', target, chunk, {'Content-Type':'application/octet-stream',
                    'Upload-Offset':str(offset),'Upload-Chunk-SHA256':digest or hashlib.sha256(chunk).hexdigest()})

            init = json.dumps({'purpose':'amazon-zip','total_bytes':len(payload),
                'sha256':hashlib.sha256(payload).hexdigest(),'source_profile_id':self.profile}).encode()
            status, _, body = call('POST',self.base,init,{'Content-Type':'application/json'})
            self.assertEqual(201,status,body[:300])
            stage = json.loads(body)
            target = self.base + '/' + stage['upload_id']
            chunk_size = stage['chunk_bytes']
            self.assertEqual(8*mib,chunk_size)
            first = payload[:chunk_size]
            # Exact 8 MiB hash mismatch, short frame, and oversized frame are
            # all refused, without advancing the ledger.
            self.assertEqual(400,put(target,first,digest='0'*64)[0])
            self.assertEqual(409,put(target,first[:-1])[0])
            self.assertEqual(413,put(target,first+b'x')[0])
            status,_,body = call('GET',target)
            self.assertEqual(200,status)
            self.assertEqual(0,json.loads(body)['offset'])
            status,_,body = put(target,first)
            self.assertEqual(200,status,body[:300])
            self.assertEqual(chunk_size,json.loads(body)['offset'])
            status,_,body = put(target,first)
            self.assertEqual(200,status,body[:300])
            self.assertEqual(chunk_size,json.loads(body)['offset'])
            status,_,body = put(target,payload[chunk_size:],chunk_size)
            self.assertEqual(200,status,body[:300])
            self.assertEqual('ready',json.loads(body)['state'])
            status,consumed,body = call('POST',target+'/finalize',b'')
            self.assertEqual(200,status,body[:300])
            self.assertEqual('1',consumed)
            self.assertIn(FIRST.encode(),body)
            self.assertIn(b'orders.csv',body)
            self.assertNotIn(b'Unrelated/padding.bin',body)
            self.assertEqual(404,call('GET',target)[0])
            self.assertFalse(any(self.stage_dir.glob('*.part')))
            self.assertFalse(any(self.root.rglob('*.zip')))
        finally:
            stop.set()
            worker.join(timeout=5)
            server.close()
            server.task_dispatcher.shutdown()
            self.assertFalse(worker.is_alive())
