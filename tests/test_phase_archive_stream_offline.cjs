const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {runInNewContext} = require('node:vm');
const {createHash, webcrypto} = require('node:crypto');

const source = readFileSync(join(__dirname, '../static/js/phase_archive.js'), 'utf8');
const gridSource = readFileSync(join(__dirname, '../static/js/phasegrid_decoder.js'), 'utf8');
const pickerSource = readFileSync(join(__dirname, '../static/js/phasegrid_canvas_offline.js'), 'utf8');
// Test the internal primitive without extending the production API.
const ctx = {Uint8Array, Uint32Array, DataView, TextEncoder, TextDecoder, Blob, crypto:webcrypto, setTimeout};
runInNewContext(gridSource, ctx);
runInNewContext(source.replace('Object.freeze({unpack, unpackFile, MAX})',
  'Object.freeze({unpack, unpackFile, MAX, Sha256})'), ctx);
const archive = ctx.SimpleOfficeArchive;
const MiB = 1024 * 1024;
const hash = data => createHash('sha256').update(data).digest();

test('incremental SHA-256 matches known vectors and independently chunked Node crypto', () => {
  const cases = [
    ['', 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'],
    ['abc', 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'],
    ['abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq',
      '248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1'],
  ];
  for (const [text, expected] of cases) {
    const h = new archive.Sha256();
    for (const byte of Buffer.from(text)) h.update(Uint8Array.of(byte));
    assert.equal(Buffer.from(h.digest()).toString('hex'), expected);
  }
  for (const size of [0,1,55,56,57,63,64,65,127,128,129,1000000,MiB+3]) {
    const data = Buffer.alloc(size);
    for (let i=0;i<size;i++) data[i] = (i*37 + (i>>>5)) & 255;
    for (const step of [63,64,65,1024,262145]) {
      const h = new archive.Sha256();
      for (let i=0;i<size;i+=step) h.update(data.subarray(i,i+step));
      assert.deepEqual(Buffer.from(h.digest()), hash(data), `${size}/${step}`);
    }
  }
});

// In-memory Blob consists of immutable references to a single reusable 1 MiB
// synthetic chunk. Neither fixture generation nor verification copies the full file.
const block = Buffer.alloc(MiB);
for (let i=0;i<block.length;i++) block[i] = (i*53 + (i>>>7)) & 255;
const blockBlob = new Blob([block]);
function fixture(size, {filename='Messgröße.bin', change=()=>{}, outerCorrupt=false} = {}) {
  const name = Buffer.from(filename);
  const objectHash = createHash('sha256');
  const chunks = [];
  for (let at=0;at<size;at+=MiB) {
    const count = Math.min(MiB,size-at);
    chunks.push(blockBlob.slice(0,count));
    objectHash.update(block.subarray(0,count));
  }
  const digest = objectHash.digest();
  const header = Buffer.alloc(40+name.length);
  header[0] = 0; header[1] = name.length;
  name.copy(header,2);
  const start = 2+name.length;
  header.writeUInt32BE(size,start);
  digest.copy(header,start+4);
  // Zero tables, RAW symbol tag.
  change(header,start);
  const outer = createHash('sha256').update(header);
  for (let at=0;at<size;at+=MiB) outer.update(block.subarray(0,Math.min(MiB,size-at)));
  const outerDigest = outer.digest();
  if (outerCorrupt) outerDigest[0] ^= 1;
  return {blob:new Blob([Buffer.from('SPG2'),outerDigest,header,...chunks]),digest,filename,payload:36+header.length};
}
function tracked(blob, {beforeRead=()=>{}}={}) {
  const reads=[], slices=[];
  const file = {
    size:blob.size, name:'fixture.phasegrid',
    arrayBuffer() { assert.fail('large file arrayBuffer() must never be called'); },
    slice(start,end,type) {
      slices.push([start,end,type]);
      const part = blob.slice(start,end,type);
      if (type !== undefined) return part;
      return {async arrayBuffer() {
        reads.push(end-start);
        assert.ok(end-start <= MiB, 'bounded 1 MiB read');
        beforeRead(reads.length);
        return part.arrayBuffer();
      }};
    },
  };
  return {file,reads,slices};
}

for (const size of [16*MiB+1, 64178446, 157286400]) {
  test(`SPG2 RAW ${size} bytes verified with bounded slices, exported without eager full read`, async () => {
    // Match server safe_filename's ordinary NFC normalization of decomposed input.
    const inputName='Messgröße.bin';
    const {blob,digest,filename,payload} = fixture(size,{filename:inputName.normalize('NFC')});
    assert.notEqual(inputName,filename);
    assert.equal(filename,'Messgröße.bin');
    const {file,reads,slices} = tracked(blob);
    let timerTicks=0, midReadTicks=0;
    const timer=setInterval(()=>{timerTicks++;if(reads.length>1 && reads.length<1+Math.ceil(size/MiB)) midReadTicks++;},16);
    let entries;
    try { entries=await archive.unpackFile(file); }
    finally { clearInterval(timer); }
    assert.ok(timerTicks>0 && midReadTicks>0,'timer task executes during actual Blob verification');
    assert.equal(entries.length,1);
    assert.equal(entries[0].name,filename);
    assert.equal(entries[0].metadata.length,0);
    assert.ok(entries[0].content instanceof Blob);
    assert.equal(entries[0].content.size,size);
    assert.equal(entries[0].content.type,'application/octet-stream');
    assert.deepEqual(slices.at(-1),[payload,blob.size,'application/octet-stream']);
    assert.equal(reads.length,1+Math.ceil(size/MiB));
    assert.equal(reads.reduce((a,b)=>a+b,0),size+331);
    const H = createHash('sha256');
    for (const part of slices.slice(1,-1)) assert.ok(part[1]-part[0] <= MiB);
    // Compare the delivered Blob independently, without a whole-file buffer.
    for await (const chunk of entries[0].content.stream()) H.update(chunk);
    assert.deepEqual(H.digest(),digest);
  });
}

test('oversize, incorrect nested counts/lengths and unsafe names fail before any large payload read', async () => {
  const size=16*MiB+1;
  const valid=fixture(size);
  const over={size:150*MiB+332, slice(){assert.fail('read oversize');}, arrayBuffer(){assert.fail('read oversize');}};
  await assert.rejects(archive.unpackFile(over), e=>e.code==='archive-size-unsupported');
  const tooLarge=fixture(size,{change:(header,start)=>header.writeUInt32BE(150*MiB+1,start)});
  for (const blob of [
    tooLarge.blob,
    fixture(150*MiB+1).blob, // A physically exact RAW frame one byte over the new limit.
    fixture(size,{change:(header,start)=>header[start+36]=1}).blob,
    fixture(size,{change:(header,start)=>header[start+37]=2}).blob,
    fixture(size,{filename:'../unsafe.txt'}).blob,
    fixture(size,{filename:'CON.txt'}).blob,
    fixture(size,{change:header=>header[2]=0xff}).blob,
    new Blob([valid.blob,Buffer.of(1)]),
    valid.blob.slice(0,valid.blob.size-1),
  ]) {
    const {file,reads,slices}=tracked(blob);
    await assert.rejects(archive.unpackFile(file));
    assert.equal(reads.length,1);
    assert.ok(slices.every(part=>part[2]===undefined),'no export slice on failure');
  }
  // Existing limits for noncanonical containers must not be widened.
  const legacy=new Blob([Buffer.from('SPG1'),valid.blob.slice(4),blockBlob]);
  const {file,reads}=tracked(legacy);
  await assert.rejects(archive.unpackFile(file),e=>e.code==='archive-size-unsupported' || /large/.test(e.message));
  assert.equal(reads.length,1);
});

test('both checksums independently verified, cancellation stops reading before output', async () => {
  const size=16*MiB+1;
  for (const invalid of [
    fixture(size,{outerCorrupt:true}), // correct inner, bad outer
    fixture(size,{change:(header,start)=>header[start+4]^=1}), // correct outer, bad inner
  ]) {
    const {file,slices}=tracked(invalid.blob);
    await assert.rejects(archive.unpackFile(file),/invalid archive/);
    assert.ok(slices.every(part=>part[2]===undefined));
  }
  let current=true;
  const {file,reads,slices}=tracked(fixture(size).blob,{beforeRead:n=>{if(n===2) current=false;}});
  await assert.rejects(archive.unpackFile(file,'ignored',()=>current),/invalid archive/);
  assert.equal(reads.length,2);
  assert.ok(slices.every(part=>part[2]===undefined));
});

test('small normal SPG2 and legacy SPG1 continue via existing decoder',async()=>{
  const {blob,digest,filename}=fixture(73);
  const [unified]=await archive.unpackFile(blob);
  assert.equal(unified.name,filename);
  assert.deepEqual(hash(unified.content),digest);
  const header=Buffer.alloc(42);
  header.write('SPG1',0); header.writeUInt32BE(73,4); digest.copy(header,8);
  const legacy=new Blob([header,blockBlob.slice(0,73)]);
  const [entry]=await archive.unpackFile(legacy,'legacy.phasegrid');
  assert.equal(entry.name,'legacy');
  assert.deepEqual(hash(entry.content),digest);
});

function picker(language, unpackFile=archive.unpackFile) {
  const handlers={}, links=[], revoked=[];
  const input={files:[], disabled:false, value:'selected', focusCount:0, focus(){this.focusCount++;}, addEventListener:(name,fn)=>{handlers[name]=fn;}};
  const element=()=>({children:[],append(...items){this.children.push(...items);},replaceChildren(){this.children=[];}});
  const results=element(), status={textContent:''};
  const cancel={hidden:true,disabled:true,addEventListener:(name,fn)=>{handlers['cancel-'+name]=fn;}};
  const elements={'#canvas-input':input,'#canvas-results':results,'#canvas-state':status,'#canvas-cancel':cancel};
  runInNewContext(pickerSource,{
    document:{documentElement:{lang:language},querySelector:id=>elements[id],createElement:element},
    window:{addEventListener:(name,fn)=>{handlers[name]=fn;}},Blob,Uint8Array,
    URL:{createObjectURL:blob=>{links.push(blob);return 'blob:'+links.length;},revokeObjectURL:url=>revoked.push(url)},
    SimpleOfficeArchive:{unpackFile},
  });
  return {input,results,status,links,revoked,cancel,cancelClick:handlers['cancel-click'],hide:handlers.pagehide,select(file){input.files=[file];return handlers.change();}};
}
test('picker exports only once verification is complete; late navigation leaves no link',async()=>{
  const {blob,payload}=fixture(16*MiB+1);
  const {file}=tracked(blob);
  const originalSlice=file.slice;
  let resolve, entered;
  const waiting=new Promise(ok=>{resolve=ok;});
  const started=new Promise(ok=>{entered=ok;});
  file.slice=(start,end,type)=>{
    const part=originalSlice(start,end,type);
    if(start===payload && !type) return {async arrayBuffer(){entered();await waiting;return part.arrayBuffer();}};
    return part;
  };
  const h=picker('de');
  const pending=h.select(file);
  await started;
  assert.equal(h.input.disabled,true);
  assert.equal(h.results.children.length,0);
  assert.equal(h.links.length,0);
  h.hide();
  resolve();
  await pending;
  assert.equal(h.input.disabled,false);
  assert.equal(h.links.length,0);
  assert.equal(h.status.textContent,'');
  const good=picker('en');
  const fresh=tracked(blob);
  await good.select(fresh.file);
  assert.equal(good.status.textContent,'100% · 1 file verified.');
  assert.equal(good.links.length,1);
  assert.equal(good.links[0].size,blob.size-payload);
  assert.equal(good.results.children[0].children[0].download,'Messgröße.bin');
  good.hide();
  assert.equal(good.revoked.length,1);
  assert.equal(good.results.children.length,0);
});
test('picker reports unsupported large method in both languages and creates no object URL',async()=>{
  for (const [language,message] of [['de','bis 150 MiB'],['en','up to 150 MiB']]) {
    const h=picker(language), over={size:150*MiB+332, name:'fixture.phasegrid'};
    await h.select(over);
    assert.ok(h.status.textContent.includes(message));
    assert.equal(h.links.length,0);
    assert.equal(h.input.disabled,false);
  }
});


// UX contract: pause the actual long RAW streaming reader after a known
// nonzero number of completed chunks; the operation must not export data
// early, and the user should have a visible way to stop it without navigation.
for (const language of ['de','en']) {
  test(`long RAW read presents progress and a cancel action (${language})`, async () => {
    const {blob,payload}=fixture(64178446);
    const {file,reads}=tracked(blob);
    const originalSlice=file.slice;
    let entered,release;
    const secondChunkPending=new Promise(ok=>{entered=ok;});
    const waiting=new Promise(ok=>{release=ok;});
    file.slice=(start,end,type)=>{
      const part=originalSlice(start,end,type);
      if(start===payload+MiB && !type) return {async arrayBuffer(){entered();await waiting;return part.arrayBuffer();}};
      return part;
    };
    const h=picker(language);
    const verifying=h.select(file);
    const initial=h.status.textContent;
    await secondChunkPending;
    const observed={initial, intermediate:h.status.textContent,
      inputDisabled:h.input.disabled, cancelVisible:!h.cancel.hidden,
      cancelEnabled:!h.cancel.disabled, cancelHandler:typeof h.cancelClick==='function',
      priorLinks:h.links.length, resultRows:h.results.children.length, reads:[...reads]};
    // Always settle the synthetic task even when the candidate lacks cancel.
    if(h.cancelClick) h.cancelClick(); else h.hide();
    release();
    await verifying;
    assert.equal(h.links.length,0);
    assert.equal(h.results.children.length,0);
    assert.equal(h.input.disabled,false);
    assert.equal(h.input.focusCount,1);
    assert.equal(h.input.value,'');
    assert.equal(h.cancel.hidden,true);
    assert.equal(h.cancel.disabled,true);
    assert.match(h.status.textContent,language==='de' ? /abgebrochen/ : /cancelled/);
    assert.equal(observed.priorLinks,0);
    assert.equal(observed.resultRows,0);
    assert.notEqual(observed.initial,observed.intermediate,JSON.stringify(observed));
    assert.match(observed.intermediate, /(?:[1-9]\d*(?:[.,]\d+)?\s*(?:%|MiB|MB|bytes|Byte))/i);
    assert.equal(observed.cancelVisible,true,JSON.stringify(observed));
    assert.equal(observed.cancelEnabled,true);
    assert.equal(observed.cancelHandler,true);
  });
}

test('cancel after final bytes, before digest completion, never exposes 100% or an export',async()=>{
  const size=16*MiB+1, {blob}=fixture(size), {file}=tracked(blob);
  let h, atFinal;
  h=picker('en',(file,fallback,current,progress)=>archive.unpackFile(file,fallback,current,(processed,total)=>{
    progress(processed,total);
    if(processed===total) {
      atFinal=h.status.textContent;
      // This native click task queues before the decoder's final task yield.
      setTimeout(()=>h.cancelClick(),0);
    }
  }));
  await h.select(file);
  assert.match(atFinal,/99%/);
  assert.doesNotMatch(atFinal,/100%/);
  assert.equal(h.links.length,0);
  assert.equal(h.results.children.length,0);
  assert.equal(h.input.focusCount,1);
  assert.equal(h.input.disabled,false);
  assert.equal(h.cancel.disabled,true);
  assert.equal(h.status.textContent,'Verification cancelled. No files were exported.');
});

test('bad checksum after full hashing cannot display completion or a download',async()=>{
  const {blob}=fixture(16*MiB+1,{change:(header,start)=>header[start+4]^=1});
  let h, atFinal;
  h=picker('de',(file,fallback,current,progress)=>archive.unpackFile(file,fallback,current,(processed,total)=>{
    progress(processed,total);
    if(processed===total) atFinal=h.status.textContent;
  }));
  await h.select(tracked(blob).file);
  assert.match(atFinal,/99 %/);
  assert.doesNotMatch(atFinal,/100 %/);
  assert.equal(h.links.length,0);
  assert.equal(h.cancel.hidden,true);
  assert.match(h.status.textContent,/beschädigtes Archiv/);
});

test('cancel and immediately select new file; old in-flight read cannot override new result',async()=>{
  const {blob,payload}=fixture(16*MiB+1), {file}=tracked(blob);
  const originalSlice=file.slice;
  let enter,release;
  const entered=new Promise(ok=>{enter=ok;}), waiting=new Promise(ok=>{release=ok;});
  file.slice=(start,end,type)=>{
    const part=originalSlice(start,end,type);
    if (start===payload && !type) return {async arrayBuffer(){enter();await waiting;return part.arrayBuffer();}};
    return part;
  };
  const h=picker('en');
  const old=h.select(file);
  await entered;
  h.cancelClick();
  await h.select(fixture(73,{filename:'New.bin'}).blob);
  assert.equal(h.links.length,1);
  assert.equal(h.status.textContent,'1 file verified.');
  release();
  await old;
  assert.equal(h.links.length,1,'no stale export or revocation');
  assert.equal(h.results.children[0].children[0].download,'New.bin');
  assert.equal(h.status.textContent,'1 file verified.');
  assert.equal(h.cancel.hidden,true);
});
