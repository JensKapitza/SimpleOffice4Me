import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import codec from '../static/js/acoustic_media_codec.js';

function image(length) {
  const data = Uint8Array.from({length}, (_, i) => i * 71 % 251);
  data.set([255, 216, 255]);
  return data;
}

function simulate(profile, frames, assembly) {
  const decoder = new codec.Decoder(profile);
  const a = new Float32Array(371 + frames.length * profile.packetSamples + 1301);
  let seed = 193, offset = 371;
  for (const frame of frames) {
    const pcm = codec.wave(frame, profile);
    for (let j = 0; j < pcm.length; j++) {
      seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
      a[offset + j] = pcm[j] * .33 + (seed / 2**32 - .5) * .002;
    }
    offset += pcm.length;
  }
  for (let i = 0; i < a.length; i += 2048) decoder.push(a.subarray(i, i + 2048), f => assembly.add(f));
}

test('reconstructs the exact image bytes for both bands and common sample rates', async () => {
  const data = image(307), frames = await codec.frames(data);
  for (const rate of [44100, 48000]) for (const band of ['audible', 'high']) {
    const assembly = new codec.Assembly();
    simulate(codec.profile(rate, band), frames, assembly);
    const received = await assembly.finish();
    assert.equal(received.mime, 'image/jpeg');
    assert.deepEqual(received.bytes, data);
  }
});

test('accepts duplicated and reordered blocks without confusing a different transfer', async () => {
  const bytes = Uint8Array.from([79, 103, 103, 83, ...image(173)]);
  const frames = await codec.frames(bytes), unrelated = await codec.frames(image(270));
  const assembly = new codec.Assembly();
  simulate(codec.profile(48000, 'audible'), [
    frames.at(-1), unrelated[0], frames.at(-1), ...frames.slice(0, -1).reverse(),
  ], assembly);
  const result = await assembly.finish();
  assert.equal(result.mime, 'audio/ogg');
  assert.deepEqual(result.bytes, bytes);
});

test('does not expose missing or tampered data and enforces the explicit size limit', async () => {
  const frames = await codec.frames(image(90)), p = codec.profile(48000, 'high');
  const assembly = new codec.Assembly();
  const corrupt = frames.at(-1).slice();
  corrupt[17] ^= 0x20;
  simulate(p, [...frames.slice(0, -1), corrupt], assembly);
  await assert.rejects(assembly.finish(), /incomplete/);
  await assert.rejects(codec.frames(image(16 * 1024 + 1)), /format/);
  await assert.rejects(codec.frames(new Uint8Array([0, 0, 0])), /format/);
  assert.throws(() => codec.profile(32000, 'high'), /rate/);
});

test('media panel sends no uploads or network requests and APK save remains explicit', () => {
  const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
  assert.doesNotMatch(source, /fetch\(|XMLHttpRequest|sendBeacon|WebSocket/);
  assert.match(source, /save.addEventListener\('click'/);
  assert.match(source, /getUserMedia\(/);
});

test('retains the first transfer when receiving resumes with duplicates and unrelated blocks', async () => {
  const bytes = image(355), frames = await codec.frames(bytes);
  const unrelated = await codec.frames(image(450));
  const p = codec.profile(48000, 'audible'), saved = new codec.Assembly();
  simulate(p, frames.slice(0, 3), saved);
  assert.equal(saved.parts.size, 3);
  assert.equal(saved.matches({key: unrelated[2].slice(3, 11), count: unrelated.length}), false);
  simulate(p, [unrelated[2], frames[1], ...frames.slice(3)], saved);
  assert.deepEqual((await saved.finish()).bytes, bytes);
});

test('near-ultrasound survives sample-rate conversion and small simulated clock differences', async () => {
  const bytes = image(511), frames = await codec.frames(bytes);
  for (const [tx, rx] of [[44100, 48000], [48000, 44100], [48000, 48000]]) {
    for (const ppm of [-200, 200]) {
      const sender = codec.profile(tx, 'high'), receiver = codec.profile(rx, 'high');
      const decoder = new codec.Decoder(receiver), assembly = new codec.Assembly();
      const pcm = new Float32Array(712 + frames.length * sender.packetSamples);
      frames.forEach((f, i) => pcm.set(codec.wave(f, sender), 350 + i * sender.packetSamples));
      const ratio = (tx / rx) * (1 + ppm / 1e6);
      const converted = new Float32Array(Math.floor((pcm.length - 2) / ratio));
      for (let i = 0; i < converted.length; i++) {
        const at = i * ratio, j = Math.floor(at), fraction = at - j;
        converted[i] = (pcm[j] * (1 - fraction) + pcm[j + 1] * fraction) * .4;
      }
      for (let i = 0; i < converted.length; i += 2048) {
        decoder.push(converted.subarray(i, i + 2048), frame => assembly.add(frame));
      }
      assert.equal(assembly.parts.size, frames.length, `${tx} -> ${rx}, ${ppm} ppm`);
      assert.deepEqual((await assembly.finish()).bytes, bytes);
    }
  }
});

test('photo duration presets respect packet boundaries and repetition', () => {
  for (const [seconds, repeat, max] of [[30, 1, 1502], [60, 1, 3038], [30, 2, 734], [60, 2, 1502]]) {
    assert.equal(codec.sizeForSeconds(seconds, repeat), max);
    assert.ok(codec.duration(max, repeat) <= seconds);
    assert.ok(codec.duration(max + 1, repeat) > seconds);
  }
  assert.equal(codec.sizeForSeconds(0), 0);
  assert.equal(codec.sizeForSeconds(99999), codec.LIMIT);
});

// Inject a late Web Audio failure after two packets have already been scheduled.
for (const fault of ['create', 'start']) {
  test(`cleans up after a later audio scheduling ${fault} failure`, async () => {
    const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
    const controls = new Map(), intervals = new Map(), timeouts = new Map();
    let context, id = 0, calls = 0;
    const sources = [];
    function control(name) {
      if (!controls.has(name)) controls.set(name, {
        addEventListener(event, callback) { this[event] = callback; },
        removeAttribute() {},
      });
      return controls.get(name);
    }
    control('file').files = [{size: 3, type: 'image/png', arrayBuffer: async () => new ArrayBuffer(3)}];
    control('band').value = 'audible';
    control('repeat').value = '1';
    const panel = {querySelector: selector => control(selector.slice(12, -1)), querySelectorAll: () => []};
    const document = {
      querySelector: selector => selector === '[data-acoustic-media]' ? panel : null,
      documentElement: {lang: 'en'},
    };
    class AudioContext {
      constructor() { context = this; this.currentTime = 0; this.sampleRate = 48000; this.state = 'running'; }
      async resume() {}
      async close() { this.state = 'closed'; }
      createBuffer() { return {getChannelData: () => new Float32Array(1)}; }
      createBufferSource() {
        const index = ++calls;
        if (index === 3 && fault === 'create') throw Error('audio device lost');
        const source = {
          connect() {},
          start() { if (index === 3 && fault === 'start') throw Error('audio device lost'); },
          stop() { this.stopped = true; },
          disconnect() { this.disconnected = true; },
        };
        sources.push(source);
        return source;
      }
    }
    const window = {
      AudioContext, crypto: {subtle: {}}, addEventListener() {},
      AcousticMediaCodec: {
        LIMIT: 16384, duration: () => 4,
        profile: () => ({packetSamples: 48000, rate: 48000}),
        frames: async () => [1, 2, 3, 4], wave: () => new Float32Array(1),
      },
    };
    function register(timers, callback) { timers.set(++id, callback); return id; }
    new Function('document', 'window', 'setInterval', 'clearInterval', 'setTimeout', 'clearTimeout', source)(
      document, window, callback => register(intervals, callback), key => intervals.delete(key),
      callback => register(timeouts, callback), key => timeouts.delete(key),
    );
    await control('send').click();
    assert.equal(sources.length, 2);
    assert.equal(intervals.size, 1);
    assert.equal(timeouts.size, 1);
    context.currentTime = 1;
    assert.doesNotThrow(() => [...intervals.values()][0]());
    assert.equal(calls, 3);
    assert.match(control('status').textContent, /Transfer failed/);
    assert.equal(context.state, 'closed');
    assert.equal(intervals.size, 0);
    assert.equal(timeouts.size, 0);
    assert.ok(sources.every(item => item.stopped && item.disconnected));
    assert.equal(control('send').disabled, false);
    assert.equal(control('stop').disabled, true);
  });
}

function microphoneFixture(source, initialState = 'live', failAt = 0) {
  const controls = new Map(), timeouts = new Map(), listeners = new Map();
  let context, processor, id = 0;
  function control(name) {
    if (!controls.has(name)) controls.set(name, {
      addEventListener(event, callback) { this[event] = callback; },
      removeAttribute() {},
    });
    return controls.get(name);
  }
  control('file').files = [];
  control('band').value = 'audible';
  control('repeat').value = '1';
  const panel = {querySelector: selector => control(selector.slice(12, -1)), querySelectorAll: () => []};
  const document = {
    querySelector: selector => selector === '[data-acoustic-media]' ? panel : null,
    documentElement: {lang: 'en'},
  };
  const track = {
    readyState: initialState,
    addEventListener(event, callback) { listeners.set(event, callback); },
    removeEventListener(event, callback) {
      if (listeners.get(event) === callback) listeners.delete(event);
    },
    stop() { this.readyState = 'ended'; },
    end() { this.readyState = 'ended'; listeners.get('ended')?.(); },
  };
  const navigator = {mediaDevices: {getUserMedia: async () => ({getTracks: () => [track]})}};
  const node = () => ({connect() {}, disconnect() {}, gain: {}});
  class AudioContext {
    constructor() { context = this; this.sampleRate = 48000; this.state = 'running'; }
    async resume() {}
    async close() { this.state = 'closed'; }
    createMediaStreamSource() { return node(); }
    createScriptProcessor() { processor = node(); return processor; }
    createGain() { return node(); }
  }
  class Assembly {
    parts = new Map();
    matches() { return true; }
    add(frame) { this.first = frame; this.parts.set(0, frame); }
  }
  class Decoder {
    calls = 0;
    push(_data, callback) {
      if (++this.calls === failAt) throw Error('decoder failure');
      callback({count: 2});
    }
  }
  const window = {
    AudioContext, crypto: {subtle: {}}, addEventListener() {},
    AcousticMediaCodec: {LIMIT: 16384, Assembly, Decoder, profile: () => ({packetSamples: 48000, rate: 48000})},
  };
  new Function('document', 'window', 'navigator', 'setTimeout', 'clearTimeout', 'clearInterval', source)(
    document, window, navigator, callback => { timeouts.set(++id, callback); return id; },
    key => timeouts.delete(key), () => {},
  );
  return {control, track, listeners, timeouts, context: () => context, processor: () => processor};
}

for (const state of ['live', 'ended']) {
  test(`releases receiver after microphone interruption (${state})`, async () => {
    const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
    const f = microphoneFixture(source, state);
    f.control('receive').click();
    // Flush asynchronous permission and context-resume continuations.
    await Promise.resolve();
    await Promise.resolve();
    if (state === 'live') {
      assert.equal(f.control('stop').disabled, false);
      f.processor().onaudioprocess({inputBuffer: {getChannelData: () => new Float32Array(1)}});
      assert.equal(f.control('progress').value, 1);
      f.track.end();
    }
    assert.equal(f.context().state, 'closed');
    assert.equal(f.track.readyState, 'ended');
    assert.equal(f.listeners.size, 0);
    assert.equal(f.control('receive').disabled, false);
    assert.equal(f.control('stop').disabled, true);
    assert.equal(f.control('resume').hidden, state === 'ended');
    assert.equal(f.timeouts.size, state === 'live' ? 1 : 0);
    assert.match(f.control('status').textContent, /Microphone disconnected/);
    if (state === 'live') {
      assert.equal(f.processor().onaudioprocess, null);
      assert.match(f.control('retained').textContent, /1 \/ 2 blocks/);
      f.control('discard').click();
      assert.equal(f.timeouts.size, 0);
    }
  });
}

test('explicit stop removes the track listener and retains its own status', async () => {
  const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
  const f = microphoneFixture(source);
  f.control('receive').click();
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(f.listeners.size, 1);
  const stale = f.listeners.get('ended');
  f.control('stop').click();
  stale();
  assert.equal(f.listeners.size, 0);
  assert.equal(f.timeouts.size, 0);
  assert.equal(f.context().state, 'closed');
  assert.equal(f.control('status').textContent, 'Stopped.');
});

for (const failAt of [1, 2]) {
  test(`decoder failure retains only existing incomplete media blocks (packet ${failAt})`, async () => {
    const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
    const f = microphoneFixture(source, 'live', failAt);
    f.control('receive').click();
    await Promise.resolve();
    await Promise.resolve();
    const event = {inputBuffer: {getChannelData: () => new Float32Array(1)}};
    for (let i = 0; i < failAt; i++) f.processor().onaudioprocess(event);
    assert.equal(f.context().state, 'closed');
    assert.equal(f.track.readyState, 'ended');
    assert.equal(f.listeners.size, 0);
    assert.equal(f.processor().onaudioprocess, null);
    assert.equal(f.control('stop').disabled, true);
    assert.equal(f.control('receive').disabled, false);
    assert.equal(f.control('save').hidden, true);
    assert.match(f.control('status').textContent, /Transfer failed/);
    assert.equal(f.control('resume').hidden, failAt === 1);
    assert.equal(f.timeouts.size, failAt === 1 ? 0 : 1);
    if (failAt === 2) {
      assert.match(f.control('retained').textContent, /1 \/ 2 blocks/);
      f.control('discard').click();
      assert.equal(f.timeouts.size, 0);
    }
  });
}

for (const outcome of ['success', 'failure']) {
  test(`pagehide invalidates an in-flight image preparation (${outcome})`, async () => {
    const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
    const controls = new Map(), events = new Map(), pending = [], urls = [], revoked = [];
    let closed = 0;
    function control(name) {
      if (!controls.has(name)) controls.set(name, {
        addEventListener(event, callback) { this[event] = callback; },
        removeAttribute(name) { delete this[name]; },
      });
      return controls.get(name);
    }
    const original = {size: 100, type: 'image/png'};
    control('file').files = [original];
    control('band').value = 'audible';
    control('repeat').value = '1';
    control('target').value = 'quality';
    const panel = {querySelector: selector => control(selector.slice(12, -1)), querySelectorAll: () => []};
    const candidate = {size: 3, type: 'image/webp', arrayBuffer: async () => new ArrayBuffer(3)};
    const document = {
      querySelector: selector => selector === '[data-acoustic-media]' ? panel : null,
      documentElement: {lang: 'en'},
      createElement: () => ({
        getContext: () => ({fillRect() {}, drawImage() {}}),
        toBlob: callback => callback(candidate),
      }),
    };
    const window = {
      addEventListener: (event, callback) => events.set(event, callback),
      AcousticMediaCodec: {LIMIT: 16384, duration: () => 1, mediaType: () => ['image/webp']},
    };
    const urlApi = {
      createObjectURL() { const url = 'blob:' + urls.length; urls.push(url); return url; },
      revokeObjectURL(url) { revoked.push(url); },
    };
    const bitmap = () => ({width: 100, height: 100, close() { closed++; }});
    const decode = () => new Promise((resolve, reject) => pending.push({resolve, reject}));
    new Function('document', 'window', 'URL', 'createImageBitmap', 'clearTimeout', source)(
      document, window, urlApi, decode, () => {},
    );
    const first = control('prepare').click();
    assert.equal(pending.length, 1);
    events.get('pagehide')();
    assert.equal(control('prepare').disabled, false);
    assert.equal(control('outgoing').hidden, true);
    const second = control('prepare').click();
    assert.equal(pending.length, 2);
    if (outcome === 'success') pending[0].resolve(bitmap());
    else pending[0].reject(Error('decode failed'));
    await first;
    assert.equal(urls.length, 0);
    assert.equal(control('outgoing').hidden, true);
    assert.equal(control('prepare').disabled, true);
    assert.equal(control('status').textContent ?? '', '');
    pending[1].resolve(bitmap());
    await second;
    assert.equal(urls.length, 1);
    assert.equal(control('outgoing').hidden, false);
    assert.equal(control('prepare').disabled, false);
    assert.equal(closed, outcome === 'success' ? 2 : 1);
    events.get('pagehide')();
    assert.equal(control('outgoing').hidden, true);
    assert.deepEqual(revoked, urls);
  });
}

for (const action of ['selection', 'pagehide']) {
  test(`keeps inactive media markup valid after ${action}`, () => {
    const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
    const controls = new Map(), events = new Map();
    function control(name) {
      if (!controls.has(name)) controls.set(name, {
        addEventListener(event, callback) { this[event] = callback; },
        removeAttribute(name) { delete this[name]; },
      });
      return controls.get(name);
    }
    const placeholder = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7';
    control('preview').src = control('outgoing').src = placeholder;
    control('file').files = [];
    control('repeat').value = '1';
    const panel = {querySelector: selector => control(selector.slice(12, -1)), querySelectorAll: () => []};
    const document = {
      querySelector: selector => selector === '[data-acoustic-media]' ? panel : null,
      documentElement: {lang: 'en'},
    };
    const window = {
      addEventListener: (event, callback) => events.set(event, callback),
      AcousticMediaCodec: {LIMIT: 16384, duration: () => 1},
    };
    new Function('document', 'window', 'clearTimeout', source)(document, window, () => {});
    control('outgoing').src = 'blob:prepared';
    if (action === 'selection') {
      control('file').change();
    } else {
      control('preview').src = 'blob:received';
      control('audio').src = 'blob:received';
      control('save').href = 'blob:received';
      control('save').download = 'received.png';
      events.get('pagehide')();
      assert.equal(control('preview').hidden, true);
      assert.equal(control('preview').src, placeholder);
      assert.equal(control('audio').src, undefined);
      assert.equal(control('save').hidden, true);
      assert.equal(control('save').href, undefined);
      assert.equal(control('save').download, undefined);
    }
    assert.equal(control('outgoing').hidden, true);
    assert.equal(control('outgoing').src, placeholder);
  });
}
