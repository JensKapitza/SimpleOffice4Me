const {test} = require('node:test');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const {Sha256} = require('../static/js/stream_sha256.js');
const {createStagedUpload, verifiedStatus, MAX_CHUNK} = require('../static/js/staged_upload_client.js');
const ORIGIN = 'https://simpleoffice.invalid';
const ROUTE = '/documents/business/bookkeeping/finances/amazon-preview/staging';
const BASE = ORIGIN + ROUTE;
const ID = 'a'.repeat(32);
const PROFILE = 'b'.repeat(32);
const hash = data => crypto.createHash('sha256').update(data).digest('hex');
const response = (status, data) => ({ok: status >= 200 && status < 300, status,
  json: async () => data, text: async () => String(data)});

function fakeFile(bytes) {
  const reads = [];
  return {size: bytes.length, reads, slice(start, end) {
    reads.push(end - start);
    return {arrayBuffer: async () => Uint8Array.from(bytes.subarray(start, end)).buffer};
  }, arrayBuffer() { throw Error('whole-file allocation forbidden'); }};
}

function server({size, chunk = 4, lose = false, foreign = false, badAck = false, finalFail = false, consumedError = false, missingReceipt = false}) {
  let offset = 0, calls = [], collected = [], lost = false, deleted = false, initDigest;
  const status = () => ({upload_id: ID, offset, total_bytes: size, chunk_bytes: chunk, state: offset === size ? 'ready' : 'open'});
  const api = async (url, opts) => {
    const path = new URL(url).pathname;
    calls.push({path, method: opts.method, offset, headers: opts.headers});
    assert.equal(opts.headers['X-CSRF-Token'], 'test-token');
    assert.equal(new URL(url).origin, ORIGIN);
    if (path === ROUTE && opts.method === 'POST') {
      const body = JSON.parse(opts.body);
      assert.equal(body.purpose, 'amazon-zip');
      assert.equal(body.source_profile_id, PROFILE);
      assert.equal(body.total_bytes, size);
      initDigest = body.sha256;
      return response(201, status());
    }
    assert.ok(path.startsWith(ROUTE + '/' + ID));
    assert.equal(opts.headers['Upload-Source-Profile'], PROFILE);
    if (foreign || deleted) return response(404, {});
    if (opts.method === 'GET') return response(200, status());
    if (opts.method === 'DELETE') {
      deleted = true;
      return response(204, '');
    }
    if (opts.method === 'PUT') {
      assert.equal(Number(opts.headers['Upload-Offset']), offset);
      assert.equal(opts.headers['Upload-Chunk-SHA256'], hash(opts.body));
      assert.ok(opts.body.length <= chunk);
      collected.push(Buffer.from(opts.body));
      offset += opts.body.length;
      if (lose && !lost) {lost = true; throw Error('lost ack');}
      return response(200, {...status(), ...(badAck ? {offset: status().offset - 1} : {})});
    }
    assert.equal(path, ROUTE + '/' + ID + '/finalize');
    assert.equal(offset, size);
    if (finalFail) return response(503, '');
    if (consumedError) {
      deleted = true;
      return {...response(400, '<main id="main-content">safe parser error</main>'),
        headers: {get: name => name === 'X-Upload-Consumed' ? '1' : null}};
    }
    if (initDigest) assert.equal(hash(Buffer.concat(collected)), initDigest);
    return {...response(200, '<main id="main-content">preview</main>'),
      headers: {get: name => !missingReceipt && name === 'X-Upload-Consumed' ? '1' : null}};
  };
  return {api, calls, collected, deleted: () => deleted};
}

function client(s, events = [], checkpoints = []) {
  return createStagedUpload({origin: ORIGIN, base: BASE, csrf: 'test-token',
    Sha256, fetch: s.api, report: value => events.push(value),
    checkpoint: value => checkpoints.push(value)});
}

test('stream SHA matches independent Node crypto for irregular chunks', () => {
  for (const data of [Buffer.alloc(0), Buffer.from('abc'), crypto.randomBytes(1024 * 1024 + 19)]) {
    const digest = new Sha256();
    for (let offset = 0; offset < data.length; offset += 127) digest.update(data.subarray(offset, offset + 127));
    assert.equal(Buffer.from(digest.digest()).toString('hex'), hash(data));
  }
});

test('server acknowledgement is sole progress; file never reads whole buffer', async () => {
  const bytes = Buffer.alloc(MAX_CHUNK + 13, 37), f = fakeFile(bytes), events = [], checkpoints = [];
  const s = server({size: bytes.length, chunk: MAX_CHUNK});
  const result = await client(s, events, checkpoints).start(f, PROFILE);
  assert.equal(result.state, 'complete');
  assert.equal(Buffer.concat(s.collected).equals(bytes), true);
  assert.ok(f.reads.every(n => n <= MAX_CHUNK));
  assert.deepEqual(events.filter(e => e.phase === 'uploading').map(e => e.loaded), [0, MAX_CHUNK, bytes.length]);
  assert.equal(checkpoints.at(-1), null);
  assert.deepEqual(s.calls.map(c => c.method), ['POST', 'PUT', 'PUT', 'POST']);
});

test('lost committed acknowledgement pauses; resume GET prevents duplicate append', async () => {
  const bytes = Buffer.from('abcdefghij'), f = fakeFile(bytes), events = [];
  const s = server({size: bytes.length, lose: true}), c = client(s, events);
  const first = await c.start(f, PROFILE);
  assert.equal(first.state, 'paused');
  assert.equal(first.record.offset, 0); // unacknowledged, not optimistic
  const result = await c.start(f, PROFILE);
  assert.equal(result.state, 'complete');
  assert.deepEqual(s.calls.map(c => c.method), ['POST', 'PUT', 'GET', 'PUT', 'PUT', 'POST']);
  assert.equal(Buffer.concat(s.collected).equals(bytes), true);
});

test('reselection must hash-identically and profile match before resume', async () => {
  const bytes = Buffer.from('abcd'), s = server({size: bytes.length});
  const previous = {upload_id: ID, sha256: hash(bytes), total_bytes: bytes.length, source_profile_id: PROFILE};
  const c = client(s);
  assert.equal((await c.start(fakeFile(Buffer.from('wxyz')), PROFILE, previous)).code, 'resume_mismatch');
  assert.equal((await c.start(fakeFile(bytes), 'c'.repeat(32), previous)).code, 'resume_mismatch');
  assert.equal(s.calls.length, 0);
});

test('pause during hashing sends no init; deliberate cancel clears checkpoint', async () => {
  const bytes = Buffer.from('abcd'), s = server({size: bytes.length}), checkpoints = [];
  let c;
  c = createStagedUpload({origin: ORIGIN, base: BASE, csrf: 'test-token', Sha256, fetch: s.api,
    checkpoint: value => checkpoints.push(value), report: event => { if (event.phase === 'hashing' && event.loaded) c.pause(); }});
  assert.equal((await c.start(fakeFile(bytes), PROFILE)).state, 'paused');
  assert.equal(s.calls.length, 0);
  assert.equal(await c.cancel(), true);
  assert.equal(checkpoints.at(-1), null);
});

test('cancel after loss removes only owned stage; no import/finalize', async () => {
  const bytes = Buffer.from('abcd'), s = server({size: bytes.length, lose: true}), c = client(s);
  await c.start(fakeFile(bytes), PROFILE);
  assert.equal(await c.cancel(), true);
  assert.deepEqual(s.calls.map(c => c.method), ['POST', 'PUT', 'DELETE']);
  assert.equal(s.deleted(), true);
});

test('invalid acknowledgement cannot advance or finalize; foreign resume is neutral', async () => {
  const bytes = Buffer.from('abcdef'), s = server({size: bytes.length, badAck: true});
  const result = await client(s).start(fakeFile(bytes), PROFILE);
  assert.equal(result.code, 'invalid_status');
  assert.deepEqual(s.calls.map(c => c.method), ['POST', 'PUT']);
  const foreignServer = server({size: bytes.length, foreign: true});
  const foreign = await client(foreignServer).start(fakeFile(bytes), PROFILE,
    {upload_id: ID, total_bytes: bytes.length, sha256: hash(bytes), source_profile_id: PROFILE});
  assert.equal(foreign.code, 'http_404');
  assert.deepEqual(foreignServer.calls.map(c => c.method), ['GET']);
});

test('processing failure remains explicit; no automatic retry/finalize', async () => {
  const bytes = Buffer.from('abcd'), s = server({size: bytes.length, finalFail: true}), c = client(s);
  const result = await c.start(fakeFile(bytes), PROFILE);
  assert.equal(result.state, 'processing_failed');
  assert.equal(result.code, 'http_503');
  assert.deepEqual(s.calls.map(c => c.method), ['POST', 'PUT', 'POST']);
});

test('invalid status sizes, offset and cross-origin fail closed', () => {
  for (const value of [
    {upload_id: '../../x', total_bytes: 10, offset: 0, chunk_bytes: 4, state: 'open'},
    {upload_id: ID, total_bytes: 10, offset: 1, chunk_bytes: 4, state: 'open'},
    {upload_id: ID, total_bytes: 10, offset: 0, chunk_bytes: MAX_CHUNK + 1, state: 'open'},
  ]) assert.throws(() => verifiedStatus(value, ID, 10), /invalid_status/);
  assert.throws(() => createStagedUpload({base: 'https://other.invalid/uploads/staging', origin: ORIGIN}), /invalid_origin/);
});

test('terminal authenticated parser error is rendered and clears stage checkpoint', async () => {
  const bytes = Buffer.from('abcd'), s = server({size: bytes.length, consumedError: true}), cp = [];
  const result = await client(s, [], cp).start(fakeFile(bytes), PROFILE);
  assert.equal(result.state, 'preview_rejected');
  assert.match(result.html, /safe parser error/);
  assert.equal(cp.at(-1), null);
  assert.equal(s.deleted(), true);
});

test('reload checkpoint can be explicitly cancelled without reading file; wrong profile cannot', async () => {
  const bytes = Buffer.from('abcd'), s = server({size: bytes.length}), c = client(s);
  const old = {upload_id: ID, total_bytes: bytes.length, sha256: hash(bytes), source_profile_id: PROFILE};
  assert.equal(await c.cancel(old, 'c'.repeat(32)), false);
  assert.equal(s.calls.length, 0);
  assert.equal(await c.cancel(old, PROFILE), true);
  assert.deepEqual(s.calls.map(c => c.method), ['DELETE']);
});


test('success lacking consumed acknowledgement does not discard checkpoint', async () => {
  const bytes = Buffer.from('abcd'), s = server({size: bytes.length, missingReceipt: true}), checkpoints = [];
  const result = await client(s, [], checkpoints).start(fakeFile(bytes), PROFILE);
  assert.equal(result.state, 'processing_failed');
  assert.equal(result.code, 'invalid_finalize');
  assert.equal(checkpoints.at(-1).upload_id, ID);
});

test('ordinary document transport resumes a lost final response and requires a real receipt', async () => {
  const name = 'Beispiel ä.txt';
  const file = {...fakeFile(Buffer.from('abcdefghij')), name};
  const calls = [];
  let offset = 0, committed = false, lost = false;
  const documentId = 'c'.repeat(32);
  const api = async (url, opts) => {
    const path = new URL(url).pathname;
    calls.push(opts.method);
    assert.equal(opts.headers['X-CSRF-Token'], 'test-token');
    if (path === '/documents/upload/staging') {
      const body = JSON.parse(opts.body);
      assert.equal(body.filename, name);
      assert.equal(body.purpose, 'document-file');
      assert.equal(body.sha256, hash(Buffer.from('abcdefghij')));
      return response(201, {upload_id: ID, total_bytes: 10, offset: 0, chunk_bytes: 4, state: 'open'});
    }
    assert.equal(opts.headers['Upload-Filename'], encodeURIComponent(name));
    if (opts.method === 'PUT') {
      assert.equal(Number(opts.headers['Upload-Offset']), offset);
      offset += opts.body.length;
      return response(200, {upload_id: ID, total_bytes: 10, offset, chunk_bytes: 4, state: offset === 10 ? 'ready' : 'open'});
    }
    if (opts.method === 'GET') {
      assert.ok(committed);
      return response(200, {upload_id: ID, total_bytes: 10, offset: 10, state: 'committed'});
    }
    assert.equal(offset, 10);
    committed = true;
    if (!lost) {lost = true; throw Error('lost final response');}
    return response(200, {document_id: documentId, replayed: true});
  };
  const checkpoints = [];
  const c = createStagedUpload({origin: ORIGIN, base: '/documents/upload/staging', csrf: 'test-token',
    purpose: 'document-file', Sha256, fetch: api, checkpoint: r => checkpoints.push(r)});
  const first = await c.start(file, name);
  assert.equal(first.state, 'processing_failed');
  assert.equal(first.record.filename, name);
  const resumed = await c.start(file, name);
  assert.deepEqual(resumed, {state: 'complete', documentId, replayed: true});
  assert.deepEqual(calls, ['POST','PUT','PUT','PUT','POST','GET','POST']);
  assert.equal(checkpoints.at(-1), null);
});

test('ordinary document resume refuses different filename, digest or unverified receipt', async () => {
  const name = 'original.txt';
  let calls = 0;
  const f = {...fakeFile(Buffer.from('test')), name};
  const c = createStagedUpload({origin: ORIGIN, base: '/documents/upload/staging', csrf: 'test-token',
    purpose: 'document-file', Sha256, fetch: async () => {
      calls++;
      return response(200, {upload_id: ID, total_bytes: 4, offset: 4, state: 'committed'});
    }});
  const saved = {upload_id: ID,total_bytes: 4,sha256:hash(Buffer.from('test')),filename:'different.txt',chunk_bytes:4};
  assert.equal((await c.start(f,name,saved)).code,'resume_mismatch');
  assert.equal(calls,0);
  const failed = await c.start(f,name,{...saved,filename:name});
  assert.equal(failed.state,'processing_failed');
  assert.equal(failed.code,'invalid_finalize');
  assert.ok(failed.record);
});

test('ordinary provider access loss preserves verified offset, same reselected file resumes', async () => {
  const name = 'provider-file.bin', data=Buffer.from('abcdefghijkl');
  const route='/documents/upload/staging';
  let offset=0, init=0, puts=0, gets=0, finals=0, collected=[];
  const file={...fakeFile(data),name};
  let reads=0;
  file.slice=(start,end)=>{
    reads++;
    return {arrayBuffer:async()=>{
      if (reads===3) throw new DOMException('provider revoked','NotReadableError');
      return Uint8Array.from(data.subarray(start,end)).buffer;
    }};
  };
  const status=()=>({upload_id:ID,total_bytes:12,offset,chunk_bytes:4,state:offset===12?'ready':'open'});
  const api=async(url,opts)=>{
    const path=new URL(url).pathname;
    if(path===route){init++;return response(201,status());}
    assert.equal(opts.headers['Upload-Filename'],encodeURIComponent(name));
    if(opts.method==='PUT'){
      puts++;assert.equal(+opts.headers['Upload-Offset'],offset);collected.push(Buffer.from(opts.body));
      offset+=opts.body.length;return response(200,status());
    }
    if(opts.method==='GET'){gets++;return response(200,status());}
    finals++;return response(200,{document_id:'c'.repeat(32),replayed:false});
  };
  const c=createStagedUpload({origin:ORIGIN,base:route,csrf:'test-token',purpose:'document-file',Sha256,fetch:api});
  const first=await c.start(file,name);
  assert.equal(first.code,'file_unreadable');
  assert.equal(first.record.offset,4);
  assert.equal(finals,0);
  const second=await c.start({...fakeFile(data),name},name);
  assert.equal(second.state,'complete');
  assert.equal(init,1);assert.equal(puts,3);assert.equal(gets,1);assert.equal(finals,1);
  assert.equal(Buffer.concat(collected).equals(data),true);
});

test('unreadable ordinary input and unknown size never initialize upload',async()=>{
  let calls=0;
  const c=createStagedUpload({origin:ORIGIN,base:'/documents/upload/staging',csrf:'test-token',purpose:'document-file',Sha256,
    fetch:async()=>{calls++;throw Error('must not fetch');}});
  const unreadable={name:'provider.bin',size:5,slice(){return {arrayBuffer:async()=>{throw new DOMException('gone','NotReadableError');}};}};
  assert.equal((await c.start(unreadable,unreadable.name)).code,'file_unreadable');
  assert.equal((await c.start({...unreadable,size:0},unreadable.name)).code,'invalid_selection');
  assert.equal(calls,0);
});
