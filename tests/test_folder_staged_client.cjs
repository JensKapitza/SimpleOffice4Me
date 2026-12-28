const {test}=require('node:test');
const assert=require('node:assert/strict');
const crypto=require('node:crypto');
const {Sha256}=require('../static/js/stream_sha256.js');
const {createStagedUpload}=require('../static/js/staged_upload_client.js');
global.SimpleOfficeDocumentUpload=require('../static/js/documents_import_progress.js');
const {contextFor,stageSelection,createFolderFileUpload}=require('../static/js/folder_staged_upload.js');
const MIB=1024**2, ORIGIN='http://simpleoffice.invalid', BASE=ORIGIN+'/documents/upload/folder-staging', ID='e'.repeat(32);
const hash=data=>crypto.createHash('sha256').update(data).digest('hex');
const checkpoint={importId:'a'.repeat(32),sourceIdentity:'b'.repeat(64),previewOverrides:{tags:'first',state:'reviewed'}};
const file={name:'groß.zip',webkitRelativePath:'root/nested/groß.zip',lastModified:1700000000123,size:9*MIB};
function memory() { const data=new Map(); return {getItem:k=>data.get(k)||null,setItem:(k,v)=>data.set(k,v),removeItem:k=>data.delete(k),data}; }
function selected(bytes) {
  const reads=[];
  return {...file,size:bytes.length,reads,slice(start,end){reads.push(end-start);return {arrayBuffer:async()=>Uint8Array.from(bytes.subarray(start,end)).buffer};},arrayBuffer(){throw Error('whole-file read forbidden');}};
}
function reply(status,data) { return {ok:status>=200&&status<300,status,json:async()=>data}; }

test('zero total cap is not old multipart cap; positives exact and small files remain multipart',()=>{
  const high={...file,size:513*MIB};
  const small={...file,size:10};
  assert.equal(SimpleOfficeDocumentUpload.uploadSelectionProblem([small,high],true,512*MIB,true,0),'');
  assert.equal(SimpleOfficeDocumentUpload.uploadSelectionProblem([small,high],true,512*MIB,true,512*MIB),'fileTooLarge');
  assert.equal(SimpleOfficeDocumentUpload.uploadSelectionProblem([small,high],false,512*MIB,true,0),'fileTooLarge');
  assert.equal(stageSelection(high,true,512*MIB,true),true);
  assert.equal(stageSelection(small,true,512*MIB,true),false);
  assert.equal(stageSelection(high,true,512*MIB,false),false);
  const {descriptor,context}=contextFor(file,checkpoint);
  assert.deepEqual(JSON.parse(Buffer.from(context,'base64url').toString('utf8')),descriptor);
  assert.equal(descriptor.relative_path,'root/nested/groß.zip');
  assert.equal(descriptor.source_modified_ms,file.lastModified);
});

test('zero permits browser folder metadata above 4 GiB; positive 4096 MiB remains exact',()=>{
  const maximum=4096*MIB;
  const exact={...file,size:maximum};
  const oversized={...file,size:maximum+1};
  const veryLarge={...file,size:8*1024*MIB+17};
  // Metadata only: no 4+ GiB allocation, hashing or transfer.
  assert.equal(SimpleOfficeDocumentUpload.uploadSelectionProblem([exact],true,maximum,true,maximum),'');
  assert.equal(SimpleOfficeDocumentUpload.uploadSelectionProblem([oversized],true,maximum,true,maximum),'fileTooLarge');
  assert.equal(SimpleOfficeDocumentUpload.uploadSelectionProblem([oversized,veryLarge],true,512*MIB,true,0),'');
  assert.equal(stageSelection(oversized,true,512*MIB,true),true);
  assert.equal(stageSelection(veryLarge,true,512*MIB,true),true);
  assert.equal(SimpleOfficeDocumentUpload.uploadSelectionProblem([oversized],true,512*MIB,false,0),'fileTooLarge');
  assert.equal(SimpleOfficeDocumentUpload.uploadSelectionProblem([veryLarge],false,512*MIB,true,0),'fileTooLarge');
});

test('same folder import ID and bytes resume verified offset, ZIP is opaque, no optimistic cursor',async()=>{
  const bytes=Buffer.alloc(file.size,0x33), input=selected(bytes), storage=memory(), calls=[], events=[];
  const {descriptor,context}=contextFor(input,checkpoint);
  let offset=0, lost=false, done=false;
  const accepted='f'.repeat(32);
  const status=()=>({upload_id:ID,total_bytes:bytes.length,chunk_bytes:8*MIB,offset,state:offset===bytes.length?'ready':'open'});
  const transport=async(url,request)=>{
    calls.push(request.method);
    if (url.href===BASE&&request.method==='POST'){
      const body=JSON.parse(request.body);
      assert.deepEqual(body.descriptor,descriptor); assert.equal(body.sha256,hash(bytes));
      assert.equal(body.preview_tags,'first'); assert.equal(body.preview_state,'reviewed');
      return reply(201,{...status(),retained_metadata:true});
    }
    assert.equal(request.headers['Upload-Folder-Context'],context);
    if(request.method==='GET') return reply(200,done?{upload_id:ID,total_bytes:bytes.length,offset:bytes.length,state:'committed'}:status());
    if(request.method==='PUT'){
      assert.equal(Number(request.headers['Upload-Offset']),offset);
      assert.equal(request.headers['Upload-Chunk-SHA256'],hash(request.body));
      assert.deepEqual(Buffer.from(request.body),bytes.subarray(offset,offset+request.body.length));
      offset+=request.body.length;
      if(!lost){lost=true;throw Error('ACK lost');}
      return reply(200,status());
    }
    assert.ok(url.href.endsWith('/finalize')); assert.equal(offset,bytes.length); done=true;
    return reply(200,{document_id:accepted,replayed:false});
  };
  const make=()=>createFolderFileUpload({file:input,checkpoint,index:1,base:BASE,origin:ORIGIN,csrf:'test',storage,
       createClient:options=>createStagedUpload({...options,Sha256,fetch:transport}),report:event=>events.push(event)});
  assert.equal((await make().start()).state,'paused');
  assert.equal(storage.data.size,1);
  assert.equal(JSON.parse([...storage.data.values()][0]).offset,0);
  const result=await make().start();
  assert.equal(result.state,'complete'); assert.equal(result.documentId,accepted); assert.equal(result.retainedMetadata,true);
  assert.deepEqual(calls,['POST','PUT','GET','PUT','POST']); assert.equal(storage.data.size,0);
  assert.ok(input.reads.every(size=>size<=8*MIB));
  assert.ok(events.some(e=>e.phase==='uploading'&&e.loaded===8*MIB));
  assert.equal(checkpoint.nextIndex,undefined); // transport does not own the folder cursor
});

test('expired stage removes only its checkpoint; no automatic retry or new import ID',async()=>{
  const input=selected(Buffer.from('same bytes')), storage=memory();
  const context=contextFor(input,checkpoint).context;
  storage.setItem('simpleoffice.folder-stage.v1:'+checkpoint.importId+':2',JSON.stringify({upload_id:ID,total_bytes:input.size,offset:0,chunk_bytes:4,sha256:hash(Buffer.from('same bytes')),folder_context:context}));
  let called=0;
  const attempt=createFolderFileUpload({file:input,checkpoint,index:2,base:BASE,origin:ORIGIN,csrf:'test',storage,
      createClient:options=>createStagedUpload({...options,Sha256,fetch:async()=>{called++;return reply(404,{});}})});
  const result=await attempt.start();
  assert.equal(result.code,'http_404'); assert.equal(called,1); assert.equal(storage.data.size,0);
  assert.equal(checkpoint.importId,'a'.repeat(32));
});

// Run the actual inline refresh function with localized labels from the template.
// A native bridge fixture supplies authoritative status; this is not WebView evidence.
const vm=require('node:vm');
const template=require('node:fs').readFileSync(require('node:path').join(__dirname,'../templates/documents/index.html'),'utf8');
const refreshSource=template.match(/  const refreshFolderPicker = \(\) => \{[\s\S]*?\n  \};\n  refreshFolderPicker\(\);/)[0];
function refreshFixture(language,prepared,retryPending,running=false,queueCount=1) {
  const STR=Object.fromEntries([...template.matchAll(/^    (\w+): '\{\{ '([^']*)' if g.language == 'en' else '([^']*)' \}\}',/gm)]
    .map(([,key,en,de])=>[key,language==='en'?en:de]));
  const message=language==='en'?'Import interrupted. Resume only with the unchanged source.':'Import unterbrochen. Nur mit unveränderter Quelle fortsetzen.';
  const calls={start:0,cancel:0,preview:0};
  const bridge={count:()=>queueCount,prepared:()=>prepared,running:()=>running,retryPending:()=>retryPending,
    queueMessage:()=>message,preview:()=>{calls.preview++;return 'old preview';},
    start:()=>{calls.start++;},cancel:()=>{calls.cancel++;}};
  const folderButton={disabled:false,setAttribute(){},removeAttribute(){}};
  const state={window:{SimpleOfficeFolderImport:bridge},nativeFolderImport:null,androidWebView:true,
    previewButton:{},folderButton,folder:{},status:{},nativeFolderHint:{},
    startFolderImport:{hidden:true,disabled:true},cancelFolderImport:{hidden:true,disabled:true},STR};
  vm.runInNewContext(refreshSource,state);
  return {state,calls,message};
}
for(const lang of ['de','en']) for(const prepared of [false,true]) {
  test(`native ${lang} refresh restores explicit retry; prepared=${prepared}`,()=>{
    const {state,calls,message}=refreshFixture(lang,prepared,true);
    assert.equal(state.startFolderImport.textContent,state.STR.importResume);
    assert.equal(state.startFolderImport.hidden,false);
    assert.equal(state.startFolderImport.disabled,false);
    assert.equal(state.cancelFolderImport.hidden,false);
    assert.equal(state.cancelFolderImport.disabled,false);
    assert.equal(state.folderButton.disabled,true);
    assert.equal(state.status.textContent,message);
    assert.deepEqual(calls,{start:0,cancel:0,preview:0});
  });
}
test('native refresh does not offer resume while a worker is running',()=>{
  const {state,calls}=refreshFixture('en',true,true,true);
  assert.equal(state.startFolderImport.hidden,true);assert.equal(state.startFolderImport.disabled,true);
  assert.deepEqual(calls,{start:0,cancel:0,preview:0});
});
test('native prepared without retry still shows explicit confirmation',()=>{
  const {state,calls}=refreshFixture('en',true,false);
  assert.equal(state.startFolderImport.textContent,state.STR.importConfirm);
  assert.equal(state.status.textContent,'old preview');assert.deepEqual(calls,{start:0,cancel:0,preview:1});
});
