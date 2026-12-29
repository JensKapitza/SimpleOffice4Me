import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
function section(start, end) {
  const a = source.indexOf(start), b = source.indexOf(end, a);
  assert.ok(a >= 0 && b > a, start);
  return source.slice(a, b);
}
const code = [section('  function openFastAudioContext(', '  function supported('),
  section('  async function startReceiving(', '  resume.addEventListener('),
  section('  if (probeListen) probeListen.addEventListener', '\n  save.addEventListener')].join('\n');
const flush = () => new Promise(resolve => setImmediate(resolve));
function fixture(action) {
  let rejectResume, resolveMic, clickReceive, clickProbe;
  const resumed = new Promise((_resolve, reject) => { rejectResume = reject; });
  const microphone = new Promise(resolve => { resolveMic = resolve; });
  const calls = {closes: 0, stops: 0, listeners: 0, receives: 0, partials: 0};
  const track = {readyState: 'live', stop() { calls.stops++; },
    addEventListener() { calls.listeners++; }, removeEventListener() {}};
  const stream = {getTracks: () => [track]};
  class AudioContext {
    sampleRate = 48000;
    resume() { return resumed; }
    async close() { calls.closes++; }
    createMediaStreamSource() { calls.receives++; throw Error('unexpected audio setup'); }
  }
  const status = {};
  const box = {active: null, preparing: false, status, contextType: AudioContext,
    partial: {parts: new Map([[0, {}]])}, band: {value: 'audible'}, fast: {},
    codec: {Assembly: class {}}, isFast: () => action !== 'reliable', supported: () => true,
    receive: {addEventListener(_name, fn) { clickReceive = fn; }},
    probeListen: {addEventListener(_name, fn) { clickProbe = fn; }},
    navigator: {mediaDevices: {getUserMedia: () => microphone}}, msg: (_de, en) => en,
    clearResult() {}, forgetPartial() { box.partial = null; }, storePartial(assembly) { box.partial = assembly; calls.partials++; },
    setTimeout() { return 1; }, clearTimeout() {},
    begin() { const op = {}; box.active = op; return op; },
    finish(op, result, keepPartial) {
      if (box.active !== op) return;
      box.active = null;
      op.stream?.getTracks().forEach(t => t.stop());
      op.ctx?.close();
      if (keepPartial) box.storePartial(op.assembly);
      status.textContent = result;
    }, listen() { calls.receives++; }, listenFast() { calls.receives++; }};
  const resumeReliable = vm.runInNewContext(code + '\nstartReceiving;', box);
  return {calls, status, active: () => box.active, partial: () => box.partial,
    start: () => action === 'probe' ? clickProbe() : action === 'reliable' ? resumeReliable(true) : clickReceive(),
    reject: () => rejectResume(Error('audio context unavailable')), grant: () => resolveMic(stream)};
}

for (const action of ['reliable', 'fast', 'probe']) {
  test(action + ' aborts on audio resume rejection while microphone permission is pending', async () => {
    const f = fixture(action), previousPartial = f.partial();
    const pending = f.start();
    f.reject();
    await flush();
    const activeBeforeGrant = f.active(), closesBeforeGrant = f.calls.closes;
    f.grant();
    await pending;
    assert.equal(activeBeforeGrant, null);
    assert.equal(closesBeforeGrant, 1);
    assert.equal(f.calls.closes, 1);
    assert.equal(f.calls.stops, 1);
    assert.equal(f.calls.listeners, 0);
    assert.equal(f.calls.receives, 0);
    assert.match(f.status.textContent, /Transfer failed/);
    if (action === 'reliable') {
      assert.equal(f.partial(), previousPartial);
      assert.equal(f.calls.partials, 1);
    }
  });
}
