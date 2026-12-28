"""Synthetic multipart/staged interchange using real V1 publication and receipts."""
import hashlib
import io
import json
import sys
from pathlib import Path
import unittest
from unittest.mock import patch

from app.document_store import DocumentStore
from app.folder_import_batch_settings import FolderBatchSettings
from app.folder_import_staged_plan import FolderStagedPlan, PURPOSE
from app.upload_document_finalize import DocumentReceipt, finalize_document, document_stage_status, cancel_document_stage
from app.upload_staging import ChunkStaging, MIB, StagingError
from tests import test_document_staging_http as fixture


class FolderStagedFinalizeTests(unittest.TestCase):
    def setUp(self):
        fixture.DocumentStagingHttpTests.setUp(self)
        self.actor='amazon-test'
        self.client_id='c'*32
        self.source='d'*64
        self.message=b'folder original\n'*655360
        self.total=len(self.message)
        self.sha=hashlib.sha256(self.message).hexdigest()
        self.stage=ChunkStaging(self.root,self.app.instance_path,create=True)
        DocumentReceipt(self.stage).initialize()
        self.store=DocumentStore(self.root)
        self.account,self.owner,self.binding='a'*64,'b'*64,'e'*64

    def plan(self,path='root/nested/gross.txt', actor=None, source=None, modified=1700000000123):
        return FolderStagedPlan.from_client(secret=self.app.secret_key,actor=actor or self.actor,
            client_import_id=self.client_id,relative_path=path,filename=path.replace('\\','/').rsplit('/',1)[-1],
            source_identity=self.source if source is None else source,source_modified_ms=modified)

    def multipart(self,path, data, tags='first-tag', state='reviewed', modified=1700000000123):
        response=self.client.post('/documents/upload',data={'folder_import':'1','import_id':self.client_id,
            'relative_paths':json.dumps([path]),'source_ids':json.dumps([self.source]),
            'source_modified_ms':json.dumps([modified]),'preview_tags':tags,'preview_state':state,
            'files':[(io.BytesIO(data),path.rsplit('/',1)[-1])]},headers={'X-CSRF-Token':'m'*40})
        self.addCleanup(response.request.environ['wsgi.input'].close)
        return response

    def stage_file(self,plan):
        saved=plan.reserve(self.root,FolderBatchSettings(('staged-tag',),'new'))
        key=self.stage.start(self.account,self.owner,PURPOSE,self.binding,self.total,self.sha,chunk_bytes=8*MIB)['upload_id']
        for offset in range(0,self.total,8*MIB):
            chunk=self.message[offset:offset+8*MIB]
            self.stage.put(key,self.account,self.owner,PURPOSE,self.binding,offset,len(chunk),hashlib.sha256(chunk).hexdigest(),io.BytesIO(chunk))
        return key,saved

    def complete(self,key,plan,saved,auth=lambda right,path:None):
        return finalize_document(self.stage,upload_id=key,account=self.account,owner=self.owner,binding=self.binding,
            filename=plan.filename,actor=self.actor,config=self.app.config,defaults={'tags':list(saved.tags),'state':saved.state},
            authorize=auth,folder=plan)

    def test_existing_multipart_then_staged_then_multipart_same_batch(self):
        small=self.multipart('root/first.txt',b'small original')
        self.assertEqual(200,small.status_code,small.get_data(as_text=True))
        plan=self.plan()
        key,saved=self.stage_file(plan)
        self.assertEqual(FolderBatchSettings(('first-tag',),'reviewed'),saved)
        result=self.complete(key,plan,saved)
        self.assertFalse(result['replayed'])
        meta=self.store.get_document(result['document_id'])
        self.assertEqual(plan.target,meta['last_path'])
        self.assertEqual(self.message,(self.root/plan.target).read_bytes())
        self.assertEqual('reviewed',meta['state']); self.assertIn('first-tag',meta['tags'])
        origin=meta['attributes']['folder_import_origin']
        self.assertEqual(plan.origin,{k:origin[k] for k in plan.origin})
        self.assertIn('imported_at',origin)
        # Same stage and a new stage ID both reuse the existing document.
        self.assertEqual(result['document_id'],self.complete(key,plan,saved)['document_id'])
        key2,saved2=self.stage_file(plan)
        self.assertTrue(self.complete(key2,plan,saved2)['replayed'])
        self.assertEqual('committed',document_stage_status(self.stage,key2,self.account,self.owner,self.binding,purpose=PURPOSE)['state'])
        replay=self.multipart(plan.relative_path,self.message,tags='later-change',state='new')
        self.assertEqual(200,replay.status_code,replay.get_data(as_text=True))
        next_small=self.multipart('root/last.txt',b'last original',tags='later-change',state='new')
        self.assertEqual(200,next_small.status_code)
        last=self.store.get_document(plan.target.rsplit('/',2)[0]+'/last.txt')
        self.assertEqual('reviewed',last['state']); self.assertIn('first-tag',last['tags'])
        current=self.store.get_document(result['document_id'])
        self.assertEqual(origin,current['attributes']['folder_import_origin'])
        self.assertEqual(1,len(list((self.root/'imports').rglob('gross.txt'))))
        self.assertFalse(any(self.stage.root.glob('*.part')))

    @unittest.skipUnless(sys.platform == "linux", "real Linux renameat2 primitive")
    def test_staged_folder_uses_shared_android_no_replace_publication(self):
        from app import upload_document_publish as publication

        plan = self.plan()
        key, saved = self.stage_file(plan)
        with patch.object(publication, "_android_rename_available", return_value=True), \
                patch.object(publication, "_rename_noreplace", wraps=publication._rename_noreplace) as rename, \
                patch.object(publication.os, "link", side_effect=AssertionError("hardlink not selected")):
            result = self.complete(key, plan, saved)
            self.assertFalse(result["replayed"])
            self.assertEqual(1, rename.call_count)
            original = self.root / plan.target
            self.assertEqual(self.message, original.read_bytes())
            self.assertEqual(self.sha, self.store.get_document(result["document_id"])["sha256"])
            inode = original.stat().st_ino
            replay = self.complete(key, plan, saved)
            self.assertTrue(replay["replayed"])
            self.assertEqual(result["document_id"], replay["document_id"])
            key2, saved2 = self.stage_file(plan)
            adopted = self.complete(key2, plan, saved2)
            self.assertTrue(adopted["replayed"])
            self.assertEqual(result["document_id"], adopted["document_id"])
            self.assertEqual(1, rename.call_count)
            self.assertEqual(inode, original.stat().st_ino)
            self.assertEqual(self.message, original.read_bytes())
            self.assertEqual("committed", document_stage_status(
                self.stage, key2, self.account, self.owner, self.binding, purpose=PURPOSE)["state"])
        self.assertFalse(any(self.stage.root.glob("*.part")))
        self.assertFalse(any(self.stage.root.glob(".publish-*.tmp")))

    def test_existing_multipart_origin_readonly_receipt_then_new_stage(self):
        plan=self.plan()
        response=self.multipart(plan.relative_path,self.message)
        self.assertEqual(200,response.status_code)
        original=self.store.get_document(plan.target)
        key,saved=self.stage_file(plan)
        with patch.object(DocumentStore,'update_metadata',side_effect=AssertionError('no metadata rewrite')):
            result=self.complete(key,plan,saved)
        self.assertTrue(result['replayed'])
        self.assertEqual(original['document_id'],result['document_id'])
        current=self.store.get_document(original['document_id'])
        self.assertEqual(original['attributes'],current['attributes'])

    def test_source_path_conflict_and_unconfirmed_collision_fail_closed(self):
        plan=self.plan()
        key,saved=self.stage_file(plan)
        with self.assertRaises(StagingError) as error:
            self.plan('ROOT/nested/other.txt').reserve(self.root,saved)
        self.assertEqual('conflict',error.exception.code)
        with self.assertRaises(StagingError):
            self.plan('root/other.txt',source='f'*64).reserve(self.root,saved)
        # A foreign same-byte managed object with no folder provenance is never adopted.
        from app.v2.adapters.document_store import DocumentStoreStorageAdapter
        from app.v2.contracts import StorageLocation
        self.assertTrue(DocumentStoreStorageAdapter(self.root,self.actor).import_stream_at(
            StorageLocation(plan.target),io.BytesIO(self.message),max_bytes=self.total).ok)
        original=self.store.get_document(plan.target)
        with self.assertRaises(StagingError) as error:
            self.complete(key,plan,saved)
        self.assertEqual('ambiguous',error.exception.code)
        self.assertEqual(original['attributes'],self.store.get_document(plan.target)['attributes'])
        self.assertEqual(self.message,(self.root/plan.target).read_bytes())
        cancel_document_stage(self.stage,key,self.account,self.owner,self.binding,purpose=PURPOSE)

    def test_intent_after_lost_receipt_and_revoked_access(self):
        plan=self.plan(); key,saved=self.stage_file(plan)
        with patch.object(DocumentReceipt,'finish',side_effect=OSError('synthetic lost receipt')):
            with self.assertRaises(OSError): self.complete(key,plan,saved)
        self.assertEqual('confirmation_required',document_stage_status(self.stage,key,self.account,self.owner,self.binding,purpose=PURPOSE)['state'])
        with self.assertRaises(StagingError): cancel_document_stage(self.stage,key,self.account,self.owner,self.binding,purpose=PURPOSE)
        recovered=self.complete(key,plan,saved)
        self.assertTrue(recovered['replayed'])
        def deny(right,path): raise StagingError('not_found')
        with self.assertRaises(StagingError): self.complete(key,plan,saved,auth=deny)
        self.assertEqual(1,len(list((self.root/'imports').rglob('gross.txt'))))

    def test_invalid_identity_and_path_no_reservation(self):
        for path in ('../escape.txt','root/CON.txt','root/a\x7f.txt','root/../escape.txt'):
            with self.subTest(path=path),self.assertRaises(StagingError): self.plan(path)
        self.assertNotEqual(self.plan().import_id,self.plan(actor='other-synthetic').import_id)
        self.assertNotEqual(self.plan().binding_fields,self.plan(modified=None).binding_fields)
