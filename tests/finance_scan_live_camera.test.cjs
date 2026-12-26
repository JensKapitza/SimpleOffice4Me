const {test} = require('node:test');
const assert = require('node:assert/strict');
const {createLiveStillCapture} = require('../static/js/finance_scan_live_camera');
function fixture(overrides = {}) {
  let stopped = 0, opened = 0, captured = 0;
  const photos = [], states = [];
  const stream = {getTracks: () => [{stop: () => stopped++}]};
  const video = {srcObject: null, play: async () => {}};
  const photo = new Blob(['fixture'], {type: 'image/jpeg'});
  const camera = {
    async openCameraStream() { opened++; return stream; },
    async captureJpegFrame(_video, options) { captured++; assert.equal(options.maxPixels, 24000000); assert.equal(options.maxBytes, 4000); return photo; },
    ...overrides,
  };
  return {controller: createLiveStillCapture({camera, mediaDevices: {}, video, maxPixels: 24000000, maxBytes: 4000,
    onState: (state, error) => states.push([state, error]), onPhoto: value => photos.push(value)}),
    photos, states, video, stream, photo, counts: () => [opened, captured, stopped]};
}
test('no camera or still until explicit action; take once and stop tracks', async () => {
  const f = fixture();
  await f.controller.take();
  assert.deepEqual(f.counts(), [0,0,0]);
  await f.controller.open();
  assert.deepEqual(f.counts(), [1,0,0]);
  assert.equal(f.video.srcObject, f.stream);
  await Promise.all([f.controller.take(), f.controller.take()]);
  assert.deepEqual(f.counts(), [1,1,1]);
  assert.deepEqual(f.photos, [f.photo]);
  assert.equal(f.video.srcObject, null);
  assert.deepEqual(f.states.map(x => x[0]), ['opening','ready','capturing','idle']);
});
test('cancel during permission request stops late stream and supplies no photo', async () => {
  let resolve;
  const f = fixture({openCameraStream: () => new Promise(r => { resolve = r; })});
  const pending = f.controller.open();
  f.controller.cancel();
  resolve(f.stream);
  await pending;
  assert.deepEqual(f.counts(), [0,0,1]);
  assert.equal(f.video.srcObject, null);
  assert.deepEqual(f.photos, []);
  assert.deepEqual(f.states.map(x => x[0]), ['opening','idle']);
});
test('permission denial shows an error without retry or implicit capture', async () => {
  const f = fixture({openCameraStream: async () => { throw Object.assign(new Error('denied'), {name:'NotAllowedError'}); }});
  await f.controller.open();
  assert.deepEqual(f.states, [['opening',null],['error','NotAllowedError']]);
  assert.deepEqual(f.photos, []);
  assert.equal(f.video.srcObject, null);
});
test('cancel during JPEG encode discards late still and stops previous stream', async () => {
  let resolve;
  const f = fixture({captureJpegFrame: () => new Promise(r => { resolve = r; })});
  await f.controller.open();
  const pending = f.controller.take();
  f.controller.cancel();
  resolve(f.photo);
  await pending;
  assert.deepEqual(f.counts(), [1,0,1]);
  assert.deepEqual(f.photos, []);
  assert.equal(f.video.srcObject, null);
});
test('capture bound error stops camera and preserves explicit retry', async () => {
  const f = fixture({captureJpegFrame: async () => { throw Object.assign(new Error('large'), {name:'QuotaExceededError'}); }});
  await f.controller.open();
  await f.controller.take();
  assert.deepEqual(f.counts(), [1,0,1]);
  assert.deepEqual(f.states.at(-1), ['error','QuotaExceededError']);
  await f.controller.open();
  assert.equal(f.video.srcObject, f.stream);
  f.controller.cancel();
  assert.deepEqual(f.counts(), [2,0,2]);
  assert.deepEqual(f.photos, []);
});
test('cancel during video.play cannot mark an inactive camera ready', async () => {
  let finish;
  const f = fixture();
  f.video.play = () => new Promise(resolve => { finish = resolve; });
  const pending = f.controller.open();
  await new Promise(resolve => setImmediate(resolve));
  f.controller.cancel();
  finish();
  await pending;
  assert.deepEqual(f.states.map(x => x[0]), ['opening','idle']);
  assert.deepEqual(f.counts(), [1,0,1]);
  assert.equal(f.video.srcObject,null);
});
test('a failed handoff reports an error after stopping the stream', async () => {
  const states = [];
  let stopped = 0;
  const video = {srcObject: null, play: async () => {}};
  const controller = createLiveStillCapture({camera: {
    openCameraStream: async () => ({getTracks: () => [{stop: () => stopped++}]}),
    captureJpegFrame: async () => new Blob(['fixture'], {type:'image/jpeg'}),
  }, mediaDevices:{}, video, maxPixels:1000, maxBytes:1000,
    onState: (state, error) => states.push([state,error]), onPhoto: () => { throw new Error('handoff'); }});
  await controller.open();
  await controller.take();
  assert.equal(stopped,1);
  assert.equal(video.srcObject,null);
  assert.deepEqual(states.at(-1),['error','Error']);
});
