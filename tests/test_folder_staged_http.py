"""Authenticated staged-folder routes interleave with existing multipart import."""
import base64
import hashlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from app.document_store import DocumentStore
from app.folder_import_staged_plan import FolderStagedPlan
from tests import test_document_staging_http as fixture


class FolderStagedHttpTests(unittest.TestCase):
    def setUp(self):
        fixture.DocumentStagingHttpTests.setUp(self)
        self.base='/documents/upload/folder-staging'
        self.descriptor={'client_import_id':'a'*32,'relative_path':'root/nested/groß.txt','filename':'groß.txt',
                         'source_identity':'b'*64,'source_modified_ms':1700000000123}
        self.headers=self.header(self.descriptor)
        self.payload=b'x'*(9*1024**2)

    def header(self,descriptor):
        encoded=base64.urlsafe_b64encode(json.dumps(descriptor,ensure_ascii=False,separators=(',',':')).encode()).decode('ascii')
        return {'X-CSRF-Token':'m'*40,'Upload-Folder-Context':encoded}

    def init(self,descriptor=None,payload=None):
        descriptor=self.descriptor if descriptor is None else descriptor
        payload=self.payload if payload is None else payload
        return self.client.post(self.base,json={'purpose':'folder-file','total_bytes':len(payload),'sha256':hashlib.sha256(payload).hexdigest(),
            'descriptor':descriptor,'preview_tags':'staged-tag','preview_state':'new'},headers=self.header(descriptor))

    def multipart(self,path,body,tags='first-tag',state='reviewed'):
        response=self.client.post('/documents/upload',data={'folder_import':'1','import_id':self.descriptor['client_import_id'],
              'relative_paths':json.dumps([path]),'source_ids':json.dumps([self.descriptor['source_identity']]),
              'source_modified_ms':json.dumps([self.descriptor['source_modified_ms']]),'preview_tags':tags,'preview_state':state,
              'files':[(io.BytesIO(body),path.rsplit('/',1)[-1])]},headers=self.headers)
        self.addCleanup(response.request.environ['wsgi.input'].close)
        return response

    def new(self,payload=None):
        response=self.init(payload=payload)
        self.assertEqual(201,response.status_code,response.get_data(as_text=True))
        status=response.get_json()
        return self.base+'/'+status['upload_id'],status

    def put(self,target,body,offset=0,headers=None):
        return self.client.put(target,data=body,content_type='application/octet-stream',headers={**(self.headers if headers is None else headers),
              'Upload-Offset':str(offset),'Upload-Chunk-SHA256':hashlib.sha256(body).hexdigest()})

    def test_existing_multipart_and_staged_same_batch_and_retry(self):
        self.assertEqual(200,self.multipart('root/first.txt',b'first').status_code)
        target,status=self.new()
        self.assertTrue(status['retained_metadata'])
        chunk=status['chunk_bytes']; self.assertEqual(8*1024**2,chunk)
        self.assertEqual(200,self.put(target,self.payload[:chunk]).status_code)
        self.assertEqual(chunk,self.client.get(target,headers=self.headers).get_json()['offset'])
        self.assertEqual(chunk,self.put(target,self.payload[:chunk]).get_json()['offset'])
        self.assertEqual('ready',self.put(target,self.payload[chunk:],chunk).get_json()['state'])
        response=self.client.post(target+'/finalize',headers=self.headers)
        self.assertEqual(200,response.status_code,response.get_data(as_text=True))
        first=response.get_json()
        replay=self.client.post(target+'/finalize',headers=self.headers).get_json()
        self.assertEqual(first['document_id'],replay['document_id']); self.assertTrue(replay['replayed'])
        self.assertEqual(200,self.multipart(self.descriptor['relative_path'],self.payload,'changed','new').status_code)
        self.assertEqual(200,self.multipart('root/last.txt',b'last','changed','new').status_code)
        plan=FolderStagedPlan.from_client(secret=self.app.secret_key,actor='amazon-test',**self.descriptor)
        store=DocumentStore(self.root); meta=store.get_document(first['document_id'])
        self.assertEqual(plan.target,meta['last_path']); self.assertEqual('reviewed',meta['state']); self.assertIn('first-tag',meta['tags'])
        origin=meta['attributes']['folder_import_origin']; self.assertEqual(plan.origin,{k:origin[k] for k in plan.origin})
        self.assertEqual(self.payload,(self.root/plan.target).read_bytes())
        self.assertEqual(1,len(list((self.root/'imports').rglob('groß.txt'))))
        self.assertFalse(any(self.stage_dir.glob('*.part')))

    def test_invalid_path_context_snapshot_and_cancellation(self):
        malformed={**self.descriptor,'relative_path':'root/../groß.txt'}
        self.assertEqual(400,self.init(malformed).status_code)
        target,status=self.new(b'known')
        wrong=self.header({**self.descriptor,'source_modified_ms':None})
        self.assertEqual(404,self.client.get(target,headers=wrong).status_code)
        self.assertEqual(404,self.put(target,b'known',headers=wrong).status_code)
        self.assertEqual(403,self.put(target,b'known',headers={}).status_code)
        self.assertEqual(204,self.client.delete(target,headers=self.headers).status_code)
        self.assertEqual(404,self.client.get(target,headers=self.headers).status_code)
        target,status=self.new(b'known')
        plan=FolderStagedPlan.from_client(secret=self.app.secret_key,actor='amazon-test',**self.descriptor)
        snapshot=self.root/'.simpleoffice-meta'/'folder-import-batch-settings'/(plan.import_id+'.json')
        before=snapshot.read_bytes(); snapshot.write_text(json.dumps({'version':1,'tags':['tampered'],'state':'other'}))
        self.assertEqual(404,self.client.get(target,headers=self.headers).status_code)
        snapshot.write_bytes(before)
        self.assertEqual(200,self.client.get(target,headers=self.headers).status_code)
        self.assertEqual(204,self.client.delete(target,headers=self.headers).status_code)

    def test_positive_cap_no_stage_and_feature_revoked(self):
        with patch.dict(self.app.config,UPLOAD_LIMIT_MIB=1,MAX_CONTENT_LENGTH=1024**2):
            self.assertEqual(413,self.init().status_code)
        self.assertFalse(self.stage_dir.exists())
        target,status=self.new(b'known')
        self.assertEqual(200,self.put(target,b'known').status_code)
        from app.db import get_db
        with self.app.app_context():
            db=get_db(); user=db.execute("SELECT id FROM user WHERE username='amazon-test'").fetchone()['id']
            db.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP)",(user,'documents')); db.commit()
        self.assertEqual(403,self.client.post(target+'/finalize',headers=self.headers).status_code)
        self.assertFalse(any(Path(self.root).rglob('groß.txt')))

    def _documents_permission(self, allowed):
        from app.db import get_db
        db=get_db()
        user=db.execute("SELECT id FROM user WHERE username='amazon-test'").fetchone()['id']
        db.execute("DELETE FROM user_permission WHERE user_id=? AND feature='documents'",(user,))
        if not allowed:
            db.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP)",
                       (user,'documents'))
        db.commit()

    def _assert_neutral_folder_denial(self,response,*private_values):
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
            response=self.init(payload=b'private synthetic upload')
        self.assertEqual(1,len(captured))
        token=captured[0]['upload_id']
        self._assert_neutral_folder_denial(response,token)
        with self.app.app_context(): self._documents_permission(True)
        # Only the test fixture knows the withheld token. The bounded stage
        # was not deleted or committed; explicit authorized cleanup still works.
        target=self.base+'/'+token
        self.assertEqual(0,self.client.get(target,headers=self.headers).get_json()['offset'])
        self.assertEqual(204,self.client.delete(target,headers=self.headers).status_code)
        self.assertFalse(any(self.root.rglob('groß.txt')))

    def test_late_status_revocation_and_post_vfs_auth_version_recheck(self):
        from app import documents_routes_folder_staged_upload as route
        from app.db import get_db
        from app.virtual_filesystem import VirtualFileSystem
        target,_=self.new(b'synthetic progress')
        self.assertEqual(200,self.put(target,b'synthetic progress').status_code)
        for boundary in ('status','vfs','role','head'):
            with self.subTest(boundary=boundary):
                observed=[]
                if boundary=='role':
                    with self.app.app_context():
                        get_db().execute("UPDATE user SET is_admin=1 WHERE username='amazon-test'");get_db().commit()
                real_status=route.document_stage_status
                real_require=VirtualFileSystem.require
                def status_then_revoke(*args,**kwargs):
                    value=real_status(*args,**kwargs); observed.append('read')
                    if boundary not in {'vfs','role'}: self._documents_permission(False)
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
                    else: self._documents_permission(True)
                self.assertEqual(['read','vfs'] if boundary in {'vfs','role'} else ['read'],observed)
                if boundary=='head':
                    self.assertEqual(404,response.status_code); self.assertEqual(b'',response.data)
                    self.assertEqual('private, no-store',response.headers['Cache-Control'])
                else:
                    self._assert_neutral_folder_denial(response,target.rsplit('/',1)[-1])
                self.assertEqual(len(b'synthetic progress'),self.client.get(target,headers=self.headers).get_json()['offset'])

    def test_late_status_ancestor_acl_revocation_withholds_progress(self):
        from app import documents_routes_folder_staged_upload as route
        from app.db import get_db
        from app.password_security import hash_password
        with self.app.app_context():
            db=get_db();db.execute("INSERT INTO user(username,password,is_admin,created_at,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                                  ('other-synthetic-user',hash_password('test-only-password')));db.commit()
        plan=FolderStagedPlan.from_client(secret=self.app.secret_key,actor='amazon-test',**self.descriptor)
        folder=self.root/'imports'/plan.import_id/'root'
        folder.mkdir(parents=True)
        policy=DocumentStore(self.root).ensure_folder_policy(folder)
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
            self._assert_neutral_folder_denial(response,target.rsplit('/',1)[-1])
        finally:
            policy.write_bytes(previous)
        self.assertEqual(len(b'known progress'),self.client.get(target,headers=self.headers).get_json()['offset'])

    def test_late_finalize_cleanup_and_replay_revocation_withhold_receipt_without_rollback(self):
        from app.upload_staging import ChunkStaging
        target,_=self.new(b'known committed original')
        self.assertEqual(200,self.put(target,b'known committed original').status_code)
        token=target.rsplit('/',1)[-1]
        plan=FolderStagedPlan.from_client(secret=self.app.secret_key,actor='amazon-test',**self.descriptor)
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
            self._assert_neutral_folder_denial(response,document_id,token)
        self.assertEqual(b'known committed original',(self.root/plan.target).read_bytes())
        self.assertFalse(any(self.stage_dir.glob('*.part')))
        self.assertEqual('committed',self.client.get(target,headers=self.headers).get_json()['state'])
        real_check=FolderStagedPlan.check_receipt
        def receipt_then_revoke(folder,*args,**kwargs):
            value=real_check(folder,*args,**kwargs)
            self.assertEqual(document_id,value['document_id']);self._documents_permission(False)
            return value
        with patch.object(FolderStagedPlan,'check_receipt',receipt_then_revoke):
            response=self.client.post(target+'/finalize',headers=self.headers)
        with self.app.app_context(): self._documents_permission(True)
        with self.subTest(boundary='receipt-readback'):
            self._assert_neutral_folder_denial(response,document_id,token)
        replay=self.client.post(target+'/finalize',headers=self.headers)
        self.assertEqual(200,replay.status_code)
        self.assertEqual({'document_id':document_id,'replayed':True},replay.get_json())
        self.assertEqual(1,len([d for d in DocumentStore(self.root).list_documents() if d['last_path']==plan.target]))
        self.assertEqual(b'known committed original',(self.root/plan.target).read_bytes())

    def test_browser_advertisement_and_real_waitress_opaque_zip(self):
        import threading
        import zipfile
        from http.client import HTTPConnection
        from waitress import create_server, wasyncore
        mib=1024**2
        page=self.client.get('/documents/')
        self.assertEqual(200,page.status_code)
        body=page.get_data(as_text=True)
        self.assertIn('data-folder-stage-url="/documents/upload/folder-staging"',body)
        self.assertIn('data-folder-stage-total-limit="0"',body)
        with patch.dict(self.app.config,UPLOAD_STAGING_AVAILABLE=False):
            self.assertNotIn('data-folder-stage-url',self.client.get('/documents/').get_data(as_text=True))
        self.descriptor.update(relative_path='root/nested/original.zip',filename='original.zip')
        self.headers=self.header(self.descriptor)
        archive=io.BytesIO()
        with zipfile.ZipFile(archive,'w',compression=zipfile.ZIP_STORED) as zipped:
            zipped.writestr('folder/unpack-must-not-exist.txt',b'x'*(9*mib))
        data=archive.getvalue()
        cookie=self.client.get_cookie(self.app.config.get('SESSION_COOKIE_NAME','session'))
        headers={**self.headers,'Cookie':f'{cookie.key}={cookie.value}','Connection':'close'}
        socket_map={}
        server=create_server(self.app,map=socket_map,host='127.0.0.1',port=0,threads=2,max_request_body_size=16*mib,
                            channel_timeout=5,asyncore_loop_timeout=0.1)
        stop=threading.Event()
        def serve():
            while not stop.is_set(): wasyncore.loop(timeout=0.1,count=1,map=socket_map)
        worker=threading.Thread(target=serve,daemon=True); worker.start()
        try:
            def call(method,path,body=None,extra=None):
                conn=HTTPConnection('127.0.0.1',server.effective_port,timeout=20)
                try:
                    conn.request(method,path,body=body,headers={**headers,**(extra or {})})
                    answer=conn.getresponse(); return answer.status,answer.read()
                finally: conn.close()
            init=json.dumps({'purpose':'folder-file','total_bytes':len(data),'sha256':hashlib.sha256(data).hexdigest(),
                             'descriptor':self.descriptor,'preview_tags':'zip-tag','preview_state':'reviewed'}).encode()
            status,body=call('POST',self.base,init,{'Content-Type':'application/json'})
            self.assertEqual(201,status,body[:300]); initial=json.loads(body); target=self.base+'/'+initial['upload_id']
            chunk=initial['chunk_bytes']; self.assertEqual(8*mib,chunk)
            for offset in range(0,len(data),chunk):
                block=data[offset:offset+chunk]
                info={'Content-Type':'application/octet-stream','Upload-Offset':str(offset),'Upload-Chunk-SHA256':hashlib.sha256(block).hexdigest()}
                status,body=call('PUT',target,block,info)
                self.assertEqual(200,status,body[:300]); self.assertEqual(offset+len(block),json.loads(body)['offset'])
                if offset==0:
                    status,body=call('GET',target); self.assertEqual(chunk,json.loads(body)['offset'])
                    status,body=call('PUT',target,block,info); self.assertEqual(chunk,json.loads(body)['offset'])
            status,body=call('POST',target+'/finalize',b'')
            self.assertEqual(200,status,body[:300]); document=json.loads(body)['document_id']
            status,body=call('POST',target+'/finalize',b'')
            self.assertEqual(200,status); self.assertEqual(document,json.loads(body)['document_id']); self.assertTrue(json.loads(body)['replayed'])
            meta=DocumentStore(self.root).get_document(document)
            self.assertEqual(data,(self.root/meta['last_path']).read_bytes())
            self.assertFalse(any(self.root.rglob('unpack-must-not-exist.txt')))
            self.assertFalse(any(self.stage_dir.glob('*.part')))
        finally:
            stop.set(); worker.join(timeout=5); server.close(); server.task_dispatcher.shutdown()
            self.assertFalse(worker.is_alive())

    @unittest.skipUnless(__import__('os').environ.get('SIMPLEOFFICE_FOLDER_STAGED_BROWSER') == '1', 'prepared Chromium runner required')
    def test_browser_mixed_folder_lost_chunk_ack_keyboard(self):
        import os
        import threading
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server
        cookie_name=self.app.config.get('SESSION_COOKIE_NAME','session')
        with make_server('127.0.0.1',0,self.app,threaded=True) as server:
            origin=f'http://127.0.0.1:{server.server_port}'
            thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
            try:
                with sync_playwright() as pw:
                    browser=pw.chromium.launch(executable_path=os.environ.get('SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH') or None)
                    try:
                        for language,width in (('de',390),('en',1280)):
                            with self.subTest(language=language,width=width):
                                with self.client.session_transaction() as state:
                                    state['simpleoffice_language']=language
                                cookie=self.client.get_cookie(cookie_name)
                                with browser.new_context(viewport={'width':width,'height':844}) as ctx:
                                    ctx.add_cookies([{'name':cookie_name,'value':cookie.value,'url':origin}])
                                    page=ctx.new_page(); page.goto(origin+'/documents/')
                                    expect(page.locator('#document-upload-form')).to_have_attribute('data-folder-stage-url','/documents/upload/folder-staging')
                                    # Existing folder-browser fixture style; local synthetic file selection,
                                    # not a physical SAF/native-picker claim.
                                    page.locator('#document-folder').evaluate('''(input,root) => {
                                      const transfer=new DataTransfer();
                                      const entries=[['first.txt','first'],['large.zip',new Uint8Array(9*1024*1024)],['last.txt','last']];
                                      for(const [name,data] of entries){
                                        const f=new File([data],name,{lastModified:1700000000123});
                                        Object.defineProperty(f,'webkitRelativePath',{value:root+'/nested/'+name});
                                        transfer.items.add(f);
                                      }
                                      input.files=transfer.files; input.dispatchEvent(new Event('change',{bubbles:true}));
                                    }''', 'folder-'+language)
                                    lost=[]; paths=[]
                                    def lose_first_ack(route):
                                        if route.request.method=='PUT' and not lost:
                                            real=route.fetch(); self.assertEqual(200,real.status); lost.append(real.json()['offset']); route.abort()
                                        else: route.continue_()
                                    page.route('**/documents/upload/folder-staging/**',lose_first_ack)
                                    page.on('response',lambda r: paths.append((r.request.method,r.url,r.status)))
                                    submit=page.locator('#document-upload-form button[type="submit"]')
                                    submit.focus(); expect(submit).to_be_focused(); submit.press('Enter')
                                    expect(page.locator('#document-selection')).to_contain_text('1',timeout=30000)
                                    expect(submit).to_be_enabled(timeout=30000)
                                    self.assertEqual([8*1024**2],lost)
                                    expect(page.locator('[data-import-confirmed]')).to_contain_text('1 / 3')
                                    expect(page.locator('#document-selection')).to_contain_text('noch nicht bestätigt' if language=='de' else 'not confirmed')
                                    screenshots=os.environ.get('SIMPLEOFFICE_FOLDER_STAGED_SCREENSHOTS')
                                    if screenshots:
                                        Path(screenshots).mkdir(parents=True,exist_ok=True)
                                        page.screenshot(path=str(Path(screenshots)/f'folder-staged-{language}-{width}-paused.png'),full_page=True)
                                    submit.focus(); expect(submit).to_be_focused(); submit.press('Enter')
                                    expect(page.locator('[data-import-confirmed]')).to_contain_text('3 / 3',timeout=30000)
                                    expect(page.locator('#document-selection')).to_contain_text('abgeschlossen' if language=='de' else 'completed')
                                    self.assertEqual(2,sum(method=='POST' and url.endswith('/documents/upload') and status==200 for method,url,status in paths))
                                    self.assertEqual(1,sum(method=='POST' and url.endswith('/finalize') and status==200 for method,url,status in paths))
                                    self.assertTrue(any(method=='GET' and '/folder-staging/' in url and status==200 for method,url,status in paths))
                                    saved=DocumentStore(self.root).list_documents()
                                    relevant=[d for d in saved if '/folder-'+language+'/' in d['last_path']]
                                    self.assertEqual(3,len(relevant))
                                    origins=[d['attributes']['folder_import_origin'] for d in relevant]
                                    self.assertEqual(1,len({o['import_id'] for o in origins}))
                                    self.assertEqual(1,len({o['source_path'] for o in origins}))
                                    if screenshots:
                                        page.screenshot(path=str(Path(screenshots)/f'folder-staged-{language}-{width}.png'),full_page=True)
                    finally: browser.close()
            finally: server.shutdown(); thread.join(timeout=5)

    def test_existing_folder_adoption_without_inbox_receipt_is_readonly(self):
        """Activating optional Inbox later cannot invent receipt provenance."""
        import sqlite3
        from app.settings_store import SettingsStore
        from app.v3_inbox import InboxStore, read_existing_inbox_item
        tiny=b'existing original'
        self.assertEqual(200,self.multipart(self.descriptor['relative_path'],tiny).status_code)
        plan=FolderStagedPlan.from_client(secret=self.app.secret_key,actor='amazon-test',**self.descriptor)
        original=DocumentStore(self.root).get_document(plan.target)
        settings=SettingsStore(self.root); data=settings.settings(); data['v3']['v3.inbox']=True
        settings.save(data,'amazon-test')
        db_path=self.root/'.simpleoffice-meta'/'v3-inbox.sqlite3'
        self.assertFalse(db_path.exists())
        key,_=self.new(tiny); self.assertEqual(200,self.put(key,tiny).status_code)
        denied=self.client.post(key+'/finalize',headers=self.headers)
        self.assertEqual(409,denied.status_code,denied.get_data(as_text=True))
        self.assertFalse(db_path.exists())
        self.assertIsNone(read_existing_inbox_item(self.root,'web',plan.source_key,'amazon-test'))
        self.assertFalse(db_path.exists())
        # If a database exists for an unrelated item, the lookup may read it
        # but must never add a received placeholder for this folder source.
        unrelated=InboxStore(self.root).begin('web','synthetic-unrelated','other.txt','amazon-test')
        self.assertIsNone(read_existing_inbox_item(self.root,'web','synthetic-unrelated','foreign-synthetic'))
        self.assertEqual(unrelated.item_id,read_existing_inbox_item(self.root,'web','synthetic-unrelated','amazon-test').item_id)
        denied=self.client.post(key+'/finalize',headers=self.headers)
        self.assertEqual(409,denied.status_code)
        with sqlite3.connect(db_path) as db:
            self.assertEqual([('synthetic-unrelated',)],db.execute('SELECT source_key FROM v3_inbox_item').fetchall())
        current=DocumentStore(self.root).get_document(plan.target)
        self.assertEqual(original['document_id'],current['document_id'])
        self.assertEqual(original['attributes'],current['attributes'])
        self.assertEqual(tiny,(self.root/plan.target).read_bytes())
        self.assertEqual(1,len(list((self.root/'imports').rglob('groß.txt'))))
        self.assertEqual(204,self.client.delete(key,headers=self.headers).status_code)

    def test_revocation_during_private_folder_publish_and_before_atomic_link(self):
        """Revoke a real current VFS ACL at both publication boundaries."""
        from app.db import get_db
        from app.document_store_core import POLICY_FILE
        from app.password_security import hash_password
        from app.upload_document_finalize import VerifiedSource
        from app.upload_document_publish import publish_verified_stream

        # Disable the single-account implicit administrator shortcut, so the
        # actual target directory ACL is used for every publication check.
        with self.app.app_context():
            db=get_db()
            db.execute("INSERT INTO user(username,password,is_admin,created_at,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                       ('other-synthetic',hash_password('test-only-password')))
            db.commit()

        for boundary in ('read','atomic-link'):
            with self.subTest(boundary=boundary):
                self.descriptor.update(relative_path=f'root/nested/{boundary}.bin', filename=f'{boundary}.bin')
                self.headers=self.header(self.descriptor)
                data=b'guard'*(1024**2)
                key,_=self.new(data)
                self.assertEqual(200,self.put(key,data).status_code)
                plan=FolderStagedPlan.from_client(secret=self.app.secret_key,actor='amazon-test',**self.descriptor)
                destination=self.root/plan.target
                injected=[]
                saved_policy=[]
                def revoke():
                    policy=destination.parent / POLICY_FILE
                    self.assertTrue(policy.is_file())
                    original=policy.read_bytes(); saved_policy.append((policy,original))
                    denied=json.loads(original); denied.update(access_enabled=True,inherit=False,grants=[])
                    policy.write_text(json.dumps(denied))
                real_read=VerifiedSource.read
                def revoke_after_read(source,size):
                    result=real_read(source,size)
                    if result and not injected:
                        self.assertTrue(any(self.stage_dir.glob('.publish-*.tmp')))
                        self.assertFalse(destination.exists()); revoke(); injected.append(boundary)
                    return result
                def revoke_before_link(*args,before_publish=None,**kwargs):
                    def guard():
                        self.assertTrue(any(self.stage_dir.glob('.publish-*.tmp')))
                        self.assertFalse(destination.exists()); revoke(); injected.append(boundary)
                        before_publish()
                    return publish_verified_stream(*args,before_publish=guard,**kwargs)
                injection=(patch.object(VerifiedSource,'read',revoke_after_read) if boundary=='read' else
                           patch('app.upload_document_publish.publish_verified_stream',side_effect=revoke_before_link))
                with injection:
                    response=self.client.post(key+'/finalize',headers=self.headers)
                self.assertEqual([boundary],injected)
                self.assertEqual(409,response.status_code,response.get_data(as_text=True))
                self.assertFalse(destination.exists())
                self.assertFalse(any(self.stage_dir.glob('.publish-*.tmp')))
                self.assertFalse(any(d['last_path']==plan.target for d in DocumentStore(self.root).list_documents()))
                self.assertEqual(404,self.client.get(key,headers=self.headers).status_code)
                self.assertEqual(1,len(saved_policy))
                policy,original=saved_policy[0]; policy.write_bytes(original)
                self.assertEqual('confirmation_required',self.client.get(key,headers=self.headers).get_json()['state'])
                retry=self.client.post(key+'/finalize',headers=self.headers)
                self.assertEqual(409,retry.status_code)
                self.assertFalse(destination.exists())
                self.assertFalse(any(d['last_path']==plan.target for d in DocumentStore(self.root).list_documents()))

    def test_nonadmin_new_deep_path_and_existing_ancestor_acl(self):
        from app.db import get_db
        from app.password_security import hash_password
        with self.app.app_context():
            db=get_db(); db.execute("INSERT INTO user(username,password,is_admin,created_at,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                                    ('other-user',hash_password('test-only-password'))); db.commit()
        plan=FolderStagedPlan.from_client(secret=self.app.secret_key,actor='amazon-test',**self.descriptor)
        folder=self.root/'imports'/plan.import_id/'root'
        self.assertFalse(folder.exists())
        folder.mkdir(parents=True)
        policy=DocumentStore(self.root).ensure_folder_policy(folder)
        original=policy.read_bytes()
        denied=json.loads(original); denied.update(access_enabled=True,inherit=False,grants=[])
        policy.write_text(json.dumps(denied))
        self.assertEqual(404,self.init(payload=b'allowed later').status_code)
        self.assertFalse(self.stage_dir.exists())
        policy.write_bytes(original)
        target,_=self.new(b'allowed later')
        self.assertEqual(200,self.put(target,b'allowed later').status_code)
        response=self.client.post(target+'/finalize',headers=self.headers)
        self.assertEqual(200,response.status_code,response.get_data(as_text=True))
        self.assertEqual(b'allowed later',(self.root/plan.target).read_bytes())
        self.assertEqual(1,len(list((self.root/'imports').rglob('groß.txt'))))
        self.assertTrue(response.get_json()['document_id'])

    def test_existing_accepted_inbox_folder_source_replayed_without_begin(self):
        from app.settings_store import SettingsStore
        from app.v3_inbox import InboxStore, read_existing_inbox_item
        settings=SettingsStore(self.root); data=settings.settings(); data['v3']['v3.inbox']=True
        settings.save(data,'amazon-test')
        tiny=b'accepted existing original'
        self.assertEqual(200,self.multipart(self.descriptor['relative_path'],tiny).status_code)
        plan=FolderStagedPlan.from_client(secret=self.app.secret_key,actor='amazon-test',**self.descriptor)
        original=read_existing_inbox_item(self.root,'web',plan.source_key,'amazon-test')
        self.assertEqual('accepted',original.status)
        target,_=self.new(tiny); self.assertEqual(200,self.put(target,tiny).status_code)
        with patch.object(InboxStore,'begin',side_effect=AssertionError('replay must be read-only')):
            response=self.client.post(target+'/finalize',headers=self.headers)
        self.assertEqual(200,response.status_code,response.get_data(as_text=True))
        self.assertTrue(response.get_json()['replayed'])
        self.assertEqual(original.document_id,response.get_json()['document_id'])
        self.assertEqual(original,read_existing_inbox_item(self.root,'web',plan.source_key,'amazon-test'))
