const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const vm = require('node:vm');
const {createLiveStillCapture} = require('../static/js/finance_scan_live_camera');
const script = readFileSync(require.resolve('../static/js/finance_scan_camera.js'), 'utf8');
const photo = new File([new Uint8Array([255,216,255,217])], 'fixture.jpg', {type:'image/jpeg'});
function fixture(cameraOverrides = {}) {
  const nodes = {}, events = new Map(), formEvents = new Map();
  let requests = 0, stopped = 0, opened = 0, focused = null;
  const form = {addEventListener: (key, fn) => formEvents.set(key,fn)};
  function element() {
    const handlers = new Map();
    const node = {hidden:true, disabled:false, name:'', files:[], dataset:{}, textContent:'', clicks:0,
      addEventListener:(key,fn)=>handlers.set(key,fn), event:(key)=>handlers.get(key)?.(),
      focus(){focused=this}, click(){this.clicks++}, closest(){return form}, setAttribute(){},
      removeAttribute(key){if(key==='name')this.name=''}, getContext(){return {drawImage(){}}}, play:async()=>{}};
    Object.defineProperty(node,'value',{set(v){if(v==='') this.files=[]}});
    return node;
  }
  for(const key of ['photo','open','image','preview','status','file','choose','live','live-panel','video','take','cancel','label']) nodes['scan-camera-'+key]=element();
  nodes['scan-camera-photo'].name='photo';
  Object.assign(nodes['scan-camera-status'].dataset,{maxBytes:'100',maxPixels:'1000',unreadable:'bad',tooLarge:'large',opening:'opening',ready:'ready',capturing:'capturing',denied:'denied',cameraError:'camera error'});
  class Transfer { constructor(){this.files=[];this.items={add:v=>this.files.push(v)}} }
  const window={createImageBitmap:async()=>({width:10,height:10,close(){}}),addEventListener:(key,fn)=>events.set(key,fn),
    SimpleOfficeCamera:{openCameraStream:async()=>{opened++;return {getTracks:()=>[{stop(){stopped++}}]}},captureJpegFrame:async()=>photo,...cameraOverrides},SimpleOfficeFinanceLiveCamera:{createLiveStillCapture}};
  vm.runInNewContext(script,{window,document:{getElementById:id=>nodes[id],get activeElement(){return focused},body:null},navigator:{mediaDevices:{getUserMedia(){}}},File,DataTransfer:Transfer,Uint8Array});
  return {nodes, formEvents, events, focused:()=>focused, counts:()=>[opened,stopped,requests],
    submit(){let prevented=false;formEvents.get('submit')({preventDefault(){prevented=true}});if(!prevented)requests++;return !prevented;}};
}
const tick=()=>new Promise(resolve=>setImmediate(resolve));
test('native capture and gallery retain a single named JPEG upload and never auto-submit',async()=>{
  const f=fixture(), n=f.nodes, submit=n['scan-camera-preview'];
  assert.equal(submit.disabled,true);
  n['scan-camera-open'].event('click');
  assert.equal(n['scan-camera-photo'].clicks,1);
  n['scan-camera-photo'].files=[photo];n['scan-camera-photo'].event('change');await tick();
  assert.equal(submit.disabled,false);assert.equal(n['scan-camera-photo'].name,'photo');
  n['scan-camera-choose'].event('click');assert.equal(n['scan-camera-file'].clicks,1);
  n['scan-camera-file'].files=[photo];n['scan-camera-file'].event('change');await tick();
  assert.equal(n['scan-camera-photo'].name,'');assert.equal(n['scan-camera-file'].name,'photo');assert.equal(submit.disabled,false);
  assert.deepEqual(f.counts(),[0,0,0]);assert.equal(f.submit(),true);assert.deepEqual(f.counts(),[0,0,1]);
});
test('live capture is explicit and produces a still for the existing validation only',async()=>{
  const f=fixture(),n=f.nodes;
  n['scan-camera-live'].event('click');await tick();assert.deepEqual(f.counts(),[1,0,0]);
  assert.equal(n['scan-camera-live-panel'].hidden,false);assert.equal(f.focused(),n['scan-camera-take']);assert.equal(f.submit(),false);
  n['scan-camera-take'].event('click');await tick();
  assert.deepEqual(f.counts(),[1,1,0]);assert.equal(n['scan-camera-live-panel'].hidden,true);
  assert.equal(n['scan-camera-image'].hidden,false);assert.equal(n['scan-camera-preview'].disabled,false);assert.equal(f.focused(),n['scan-camera-preview']);
  assert.equal(n['scan-camera-photo'].files[0].name,'statement-photo.jpg');assert.equal(n['scan-camera-photo'].name,'photo');
  assert.equal(f.submit(),true);
});
test('closing or leaving the page stops the stream and no stale upload remains',async()=>{
  const f=fixture(),n=f.nodes;
  n['scan-camera-live'].event('click');await tick();n['scan-camera-cancel'].event('click');
  assert.deepEqual(f.counts(),[1,1,0]);assert.equal(f.submit(),false);
  n['scan-camera-live'].event('click');await tick();f.events.get('pagehide')({persisted:true});
  assert.deepEqual(f.counts(),[2,2,0]);assert.equal(f.submit(),false);assert.equal(n['scan-camera-image'].hidden,true);
});
test('denied live permission leaves gallery fallback usable and never retries automatically',async()=>{
  let attempts=0;
  const f=fixture({openCameraStream:async()=>{attempts++;throw Object.assign(new Error('denied'),{name:'NotAllowedError'})}}),n=f.nodes;
  n['scan-camera-live'].event('click');await tick();
  assert.equal(attempts,1);assert.equal(n['scan-camera-status'].textContent,'denied');assert.equal(f.submit(),false);
  n['scan-camera-choose'].event('click');n['scan-camera-file'].files=[photo];n['scan-camera-file'].event('change');await tick();
  assert.equal(n['scan-camera-preview'].disabled,false);
  assert.equal(n['scan-camera-photo'].name,'');assert.equal(n['scan-camera-file'].name,'photo');
  assert.equal(attempts,1);assert.deepEqual(f.counts(),[0,0,0]);
});
