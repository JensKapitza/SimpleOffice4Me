const assert = require('node:assert/strict');
const test = require('node:test');
const {execFileSync, spawnSync} = require('node:child_process');
const path = require('node:path');
const {createDetector, frameFeatures, isPeriodic} = require('../static/js/kids_syllable_signal.js');
const {createSampler} = require('../static/js/kids_syllable_mic.js');

function render(mode, rate, sounds, end = 2600) {
  let seed = 822478;
  const random = () => (seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 0x80000000 - 1;
  const max = Math.ceil(rate * end / 1000);
  const sound = new Float32Array(max);
  for (let i = 0; i < max; i += 1) {
    const t = i * 1000 / rate;
    let value = random() * .001;
    for (const [begin, length, kind, hz = 180, amplitude = kind === 'clap' ? .8 : .22] of sounds) {
      const elapsed = t - begin;
      if (elapsed < 0 || elapsed >= length) continue;
      if (kind === 'clap') value += random() * amplitude * Math.exp(-elapsed / 9);
      if (kind === 'voice') {
        const phase = elapsed * 2 * Math.PI * hz / 1000;
        value += amplitude * Math.min(1, elapsed / 12, (length - elapsed) / 12) *
          (.78 * Math.sin(phase) + .18 * Math.sin(phase * 2) + .1 * Math.sin(phase * 3));
      }
      if (kind === 'noise') value += random() * .23;
    }
    sound[i] = value;
  }
  const hits = [], states = [];
  const detector = createDetector(mode, rate);
  const frameSize = 2 ** Math.round(Math.log2(rate * .032));
  for (let now = 0; now < end - 20; now += 16) {
    const to = Math.floor(now * rate / 1000), from = Math.max(0, to - frameSize);
    const outcome = detector.process(sound.subarray(from, to), now);
    if (outcome.hit) hits.push(now);
    states.push(outcome.state);
  }
  return {hits, states};
}

test('generated broad impulses: one per clap, refractory rejects echo, sustained noise not a clap', () => {
  for (const rate of [16000, 44100, 48000]) {
    const result = render('clap', rate, [[450, 52, 'clap'], [540, 42, 'clap'], [860, 57, 'clap'],
      [1220, 520, 'noise'], [2100, 54, 'clap']]);
    assert.equal(result.hits.length, 3, `rate ${rate}: ${result.hits}`);
    assert.ok(result.hits.every(t => t < 1200 || t > 2000));
  }
  const boundaryEcho = render('clap', 48000, [[450, 52, 'clap'], [625, 61, 'clap']]);
  assert.equal(boundaryEcho.hits.length, 1, 'echo starting in refractory stays rejected if it ends later');
  const loud = render('clap', 48000, [[0, 2600, 'noise']]);
  assert.equal(loud.hits.length, 0);
  assert.ok(loud.states.includes('noisy'));
});

test('pitched generated blocks and short pauses: three; unbroken pitch counts once, unvoiced noise never', () => {
  for (const rate of [16000, 44100, 48000]) {
    const result = render('voice', rate, [[450, 225, 'voice', 210], [850, 260, 'voice', 290],
      [1290, 290, 'voice', 380], [1850, 42, 'voice'], [2040, 225, 'noise']]);
    assert.equal(result.hits.length, 3, `rate ${rate}: ${result.hits}`);
    assert.ok(result.hits.every(t => t > 675 && t < 1840));
  }
  assert.equal(render('voice', 48000, [[450, 930, 'voice']]).hits.length, 1);
  assert.equal(render('voice', 48000, [[450, 55, 'clap'], [810, 900, 'noise']]).hits.length, 0);
  assert.equal(render('voice', 48000, [[450, 120, 'voice'], [570, 202, 'noise'], [772, 120, 'voice']]).hits.length, 1);
  assert.equal(render('clap', 48000, [[450, 170, 'voice']]).hits.length, 0);
});

test('attenuated periodic syllables and transient claps still count without counting noise or echo', () => {
  for (const rate of [16000, 44100, 48000]) {
    const voice = render('voice', rate, [[450, 250, 'voice', 240, .009], [920, 260, 'voice', 320, .009],
      [1500, 400, 'noise']]);
    assert.equal(voice.hits.length, 2, `quiet voice rate ${rate}: ${voice.hits}`);
    const claps = render('clap', rate, [[450, 52, 'clap', 180, .07], [540, 42, 'clap', 180, .056],
      [920, 52, 'clap', 180, .07], [1500, 400, 'noise']]);
    assert.equal(claps.hits.length, 2, `quiet claps rate ${rate}: ${claps.hits}`);
  }
});

test('a loud startup transient does not poison the subsequent quiet calibration', () => {
  for (const rate of [16000, 44100, 48000]) {
    const voice = render('voice', rate, [[0, 180, 'noise'],
      [650, 250, 'voice', 240, .009], [1120, 260, 'voice', 320, .009]]);
    assert.equal(voice.hits.length, 2, `startup noise rate ${rate}: ${voice.hits}`);
    assert.ok(voice.states.includes('listening'));
    const claps = render('clap', rate, [[0, 180, 'noise'],
      [650, 52, 'clap', 180, .07], [1120, 52, 'clap', 180, .07]]);
    assert.equal(claps.hits.length, 2, `startup noise clap rate ${rate}: ${claps.hits}`);
  }
});

test('existing synthetic Ba–na–ne game clips count as three separated voiced blocks', {
  skip: spawnSync('ffmpeg', ['-version'], {stdio: 'ignore'}).status !== 0 && 'Optional existing ffmpeg needed to read MP3',
}, () => {
  // These checked-in Thorsten/Piper game clips are synthetic, not recordings
  // of children; source and attribution: static/audio/kids/games/README.md.
  const rate = 48000;
  const startSilence = new Float32Array(rate / 2);
  const gap = new Float32Array(rate / 5);
  const chunks = [startSilence];
  for (const syllable of ['ba', 'na', 'ne']) {
    const file = path.join(__dirname, '..', 'static', 'audio', 'kids', 'games', 'syllables', 'de', `p_${syllable}.mp3`);
    const pcm = execFileSync('ffmpeg', ['-nostdin', '-hide_banner', '-loglevel', 'error',
      '-i', file, '-ac', '1', '-ar', String(rate), '-f', 'f32le', 'pipe:1']);
    chunks.push(new Float32Array(pcm.buffer, pcm.byteOffset, pcm.length / 4), gap);
  }
  const sound = new Float32Array(chunks.reduce((size, chunk) => size + chunk.length, 0));
  let offset = 0;
  for (const chunk of chunks) { sound.set(chunk, offset); offset += chunk.length; }
  const detector = createDetector('voice', rate);
  const hits = [];
  for (let now = 0; now * rate / 1000 <= sound.length; now += 16) {
    const end = Math.floor(now * rate / 1000);
    const result = detector.process(sound.subarray(Math.max(0, end - 2048), end), now);
    if (result.hit) hits.push(now);
  }
  assert.equal(hits.length, 3);
});

test('periodicity ignores DC and unknown frames; finite typed scratch only', () => {
  const frame = Float32Array.from({length: 2048}, (_, i) => .21 + Math.sin(i * 2 * Math.PI * 240 / 48000) * .1);
  const {rms, mean} = frameFeatures(frame);
  assert.ok(rms > .05 && rms < .09);
  assert.equal(isPeriodic(frame, 48000, mean), true);
  assert.equal(isPeriodic(new Float32Array(2048), 48000, 0), false);
});

const pending = () => {
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  return {resolve, promise};
};
function audioStream() {
  const calls = [];
  const track = {
    readyState: 'live',
    stop() { this.readyState = 'ended'; calls.push('stop'); },
    addEventListener(type, f) { this.onEnd = f; },
  };
  return {calls, track, getTracks: () => [track], getAudioTracks: () => [track], getVideoTracks: () => []};
}
function samplerFixture(opts = {}, fillSamples = samples => samples.fill(.1)) {
  let scheduled, clock = 0;
  const events = [];
  const source = {connect: (node) => { assert.equal(node, analyser); events.push('connect'); },
    disconnect: () => events.push('source.off')};
  const destination = {};
  const silence = {gain: {value: 1}, connect: (node) => {
    assert.equal(node, destination);
    assert.equal(silence.gain.value, 0, 'must be silent before connecting to output');
    events.push('silence.connect');
  }, disconnect: () => events.push('silence.off')};
  const analyser = {fftSize: 0, getFloatTimeDomainData: fillSamples,
    connect: (node) => { assert.equal(node, silence); events.push('analyser.connect'); },
    disconnect: () => events.push('analyser.off')};
  const context = {state: 'running', sampleRate: 48000, createAnalyser: () => analyser,
    createGain: () => silence, destination,
    createMediaStreamSource: () => source, resume: async () => {}};
  const sampler = createSampler({
    openStream: async (constraints) => {
      assert.equal(constraints.video, false);
      assert.equal(constraints.audio.autoGainControl, false);
      return audioStream();
    },
    makeContext: () => ({...context, close: async () => { events.push('context.off'); }}),
    schedule: cb => { scheduled = cb; return 0; }, cancel: () => { scheduled = null; events.push('cancel'); },
    clock: () => clock, active: () => true,
    onState: s => events.push(s), onHit: () => events.push('hit'),
    detector: () => ({process: () => ({state:'listening',hit:true})}),
    ...opts,
  });
  return {sampler, events, drive: (now) => { clock = now; scheduled?.(now); }};
}

test('explicit audio-only stream, silent graph, stop before playback and discard old grant', async () => {
  const oldPermission = pending(), old = audioStream(), latest = audioStream();
  let asks = 0;
  const f = samplerFixture({
    openStream: (caps) => {
      assert.equal(caps.video, false);
      return ++asks === 1 ? oldPermission.promise : Promise.resolve(latest);
    },
  });
  assert.deepEqual(f.events, []);
  const p = f.sampler.start('clap');
  assert.deepEqual(f.events, ['permission']);
  f.sampler.stop('audio');
  await f.sampler.start('voice');
  oldPermission.resolve(old);
  await p;
  assert.equal(old.track.readyState, 'ended');
  assert.equal(latest.track.readyState, 'live');
  f.drive(16);
  assert.ok(f.events.includes('hit'));
  assert.equal(f.sampler.stop('audio'), true);
  assert.equal(latest.track.readyState, 'ended');
  const oldCount = f.events.filter(x => x === 'hit').length;
  f.drive(100);
  assert.equal(f.events.filter(x => x === 'hit').length, oldCount);
  assert.ok(f.events.includes('context.off') && f.events.includes('analyser.off') && f.events.includes('silence.off'));
  assert.ok(f.events.includes('silence.connect'));
});

test('denial, inactive old panel, track disconnect and idle all release resources', async () => {
  const denial = samplerFixture({openStream: async () => { throw Object.assign(Error(), {name:'NotAllowedError'}); }});
  await denial.sampler.start('voice');
  assert.equal(denial.events.at(-1), 'denied');
  assert.ok(!denial.sampler.running());

  let active = true;
  const track = audioStream();
  const running = samplerFixture({active: () => active, openStream: async () => track});
  await running.sampler.start('clap');
  active = false;
  running.drive(16);
  assert.equal(track.track.readyState, 'ended');
  assert.equal(running.events.at(-1), 'paused');

  const disconnected = audioStream();
  const device = samplerFixture({openStream: async () => disconnected});
  await device.sampler.start('clap');
  disconnected.track.onEnd();
  assert.ok(!device.sampler.running());
  assert.equal(device.events.at(-1), 'unavailable');

  const idleTrack = audioStream();
  const idle = samplerFixture({openStream: async () => idleTrack});
  await idle.sampler.start('clap');
  idle.drive(30000);
  assert.equal(idleTrack.track.readyState, 'ended');
  assert.equal(idle.events.at(-1), 'idle');
});

function renderQuietVoice(mode, rate, amplitude, kind, background = .001) {
  const detector = createDetector(mode, rate);
  let seed = 822478;
  const noise = () => (seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 0x80000000 - 1;
  const sound = Float32Array.from({length: rate * 2}, (_, i) => {
    const t = i * 1000 / rate;
    const active = (t >= 450 && t < 700) || (t >= 1050 && t < 1300);
    return noise() * background + (active ? amplitude * (kind === 'voice' ? Math.sin(i * 2 * Math.PI * 230 / rate) : noise()) : 0);
  });
  const frameSize = 2 ** Math.round(Math.log2(rate * .032));
  let hits = 0;
  for (let now = 16; now < 2000; now += 16) {
    const end = Math.floor(now * rate / 1000);
    if (detector.process(sound.subarray(Math.max(0, end - frameSize), end), now).hit) hits++;
  }
  return hits;
}

test('quiet periodic syllables count twice at common sample rates', () => {
  for (const rate of [16000, 44100, 48000]) assert.equal(renderQuietVoice('voice', rate, .014, 'voice'), 2, `rate ${rate}`);
});

test('weak random noise, signal below the noise floor, and quiet voice in clap mode are not hits', () => {
  for (const rate of [16000, 44100, 48000]) {
    assert.equal(renderQuietVoice('voice', rate, .014, 'noise'), 0);
    assert.equal(renderQuietVoice('voice', rate, .014, 'voice', .018), 0);
    assert.equal(renderQuietVoice('clap', rate, .014, 'voice'), 0);
    assert.equal(renderQuietVoice('clap', rate, .014, 'noise'), 0);
    assert.equal(renderQuietVoice('voice', rate, .22, 'voice'), 2);
  }
});


test('level reports weak input without a hit, decays, ignores DC and resets on stop', async () => {
  const levels = [];
  let amplitude = 0, offset = .4;
  const f = samplerFixture({
    measure: frameFeatures, onLevel: level => levels.push(level),
    detector: () => ({process: () => ({state: 'listening', hit: false})}),
  }, samples => {
    for (let i = 0; i < samples.length; i++) samples[i] = offset + amplitude * Math.sin(i / 8);
  });
  await f.sampler.start('voice');
  f.drive(16);
  assert.deepEqual(levels, []);
  offset = 0; amplitude = .014;
  f.drive(32);
  assert.ok(levels.at(-1) > 0 && levels.at(-1) < 100);
  assert.ok(!f.events.includes('hit'));
  amplitude = .2; f.drive(48);
  assert.ok(levels.at(-1) > 50);
  amplitude = 0; f.drive(64);
  assert.ok(levels.at(-1) > 0);
  for (let now = 80; now < 600; now += 16) f.drive(now);
  assert.equal(levels.at(-1), 0);
  amplitude = .05; f.drive(608);
  assert.ok(levels.at(-1) > 0);
  f.sampler.stop();
  assert.equal(levels.at(-1), 0);
  const count = levels.length;
  f.drive(700);
  assert.equal(levels.length, count);
});

test('granted microphone is released when AudioContext resume hangs', async () => {
  const grant = pending(), resume = pending(), stream = audioStream();
  const timers = new Map(), events = [];
  const f = samplerFixture({
    openStream: () => grant.promise,
    makeContext: () => ({state: 'suspended', resume: () => resume.promise,
      close: async () => events.push('closed')}),
    scheduleTimeout: (callback, delay) => {
      assert.equal(delay, 5000);
      timers.set(0, callback);
      return 0;
    },
    cancelTimeout: id => timers.delete(id),
  });
  const starting = f.sampler.start('voice');
  assert.equal(timers.size, 0, 'permission prompt is not timed out');
  grant.resolve(stream);
  await Promise.resolve();
  assert.equal(timers.size, 1, 'granted stream has a bounded startup wait');
  timers.get(0)();
  await starting;
  assert.deepEqual(stream.calls, ['stop']);
  assert.deepEqual(events, ['closed']);
  assert.equal(timers.size, 0);
  assert.equal(f.sampler.running(), false);
  assert.equal(f.events.at(-1), 'unavailable');
  resume.resolve();
  await Promise.resolve();
  assert.ok(!f.events.includes('calibrating'));
});

test('stop settles a pending resume and cancels its timeout', async () => {
  const resume = pending(), stream = audioStream(), timers = new Map();
  const f = samplerFixture({
    openStream: () => Promise.resolve(stream),
    makeContext: () => ({state: 'suspended', resume: () => resume.promise, close: async () => {}}),
    scheduleTimeout: callback => { timers.set(0, callback); return 0; },
    cancelTimeout: id => timers.delete(id),
  });
  const starting = f.sampler.start('voice');
  await Promise.resolve();
  assert.equal(timers.size, 1);
  const staleTimeout = timers.get(0);
  assert.equal(f.sampler.stop('audio'), true);
  await starting;
  assert.deepEqual(stream.calls, ['stop']);
  assert.equal(timers.size, 0);
  staleTimeout();
  resume.resolve();
  await Promise.resolve();
  assert.equal(f.events.at(-1), 'audio');
  assert.equal(f.sampler.running(), false);
});

test('successful resume cancels startup timeout and preserves sampling', async () => {
  const timers = new Map();
  let scheduled = 0;
  const f = samplerFixture({
    scheduleTimeout: callback => { scheduled++; timers.set(0, callback); return 0; },
    cancelTimeout: id => timers.delete(id),
  });
  await f.sampler.start('voice');
  assert.equal(scheduled, 1);
  assert.equal(timers.size, 0);
  assert.equal(f.sampler.running(), true);
  f.drive(16);
  assert.ok(f.events.includes('hit'));
  f.sampler.stop();
});

for (const failure of ['ended', 'missing', 'video', 'disconnect', 'silent-end']) {
  test('invalid or lost microphone during startup: ' + failure, async () => {
    const resume = pending(), stream = audioStream(), timers = new Map(), closed = [];
    if (failure === 'ended') stream.track.readyState = 'ended';
    if (failure === 'missing') stream.getAudioTracks = () => [];
    if (failure === 'video') stream.getVideoTracks = () => [stream.track];
    const context = {state: 'running', resume: () => resume.promise, close: async () => closed.push(true)};
    const f = samplerFixture({openStream: () => Promise.resolve(stream), makeContext: () => context,
      scheduleTimeout: callback => { timers.set(0, callback); return 0; },
      cancelTimeout: id => timers.delete(id)});
    const starting = f.sampler.start('voice');
    try {
      await Promise.resolve();
      if (failure === 'disconnect' || failure === 'silent-end') {
        assert.equal(timers.size, 1);
        stream.track.readyState = 'ended';
        if (failure === 'disconnect') stream.track.onEnd?.();
        else { resume.resolve(); await starting; }
      }
      assert.equal(f.sampler.running(), false);
      await starting;
      assert.deepEqual(stream.calls, ['stop']);
      assert.deepEqual(closed, [true]);
      assert.equal(timers.size, 0);
      assert.equal(f.events.at(-1), 'unavailable');
      resume.resolve();
      await Promise.resolve();
      assert.ok(!f.events.includes('calibrating'));
    } finally { f.sampler.stop(); await starting; }
  });
}

test('valid stream still starts and samples', async () => {
  const f = samplerFixture();
  await f.sampler.start('voice');
  assert.equal(f.sampler.running(), true);
  f.drive(16);
  assert.ok(f.events.includes('hit'));
  f.sampler.stop();
});


test('voice hint is only for sustained audible uncounted input and clears on hit or stop', async () => {
  const hints = [];
  let amplitude = .004, state = 'calibrating', hit = false;
  const f = samplerFixture({measure: frameFeatures, onVoiceHint: shown => hints.push(shown),
    detector: () => ({process: () => ({state, hit})})},
  samples => { for (let i = 0; i < samples.length; i++) samples[i] = amplitude * Math.sin(i / 8); });
  await f.sampler.start('voice');
  for (let now = 16; now <= 1600; now += 16) f.drive(now);
  assert.deepEqual(hints, []);
  state = 'listening'; amplitude = 0;
  for (let now = 1616; now <= 3200; now += 16) f.drive(now);
  assert.deepEqual(hints, []);
  amplitude = .004;
  for (let now = 3216; now <= 4400; now += 16) f.drive(now);
  assert.deepEqual(hints, []);
  f.drive(4416);
  assert.deepEqual(hints, [true]);
  for (let now = 4432; now <= 5000; now += 16) f.drive(now);
  assert.deepEqual(hints, [true]);
  assert.ok(!f.events.includes('hit'));
  amplitude = 0;
  for (let now = 5016; now <= 6224; now += 16) f.drive(now);
  assert.deepEqual(hints, [true, false]);
  amplitude = .004;
  for (let now = 6240; now <= 7440; now += 16) f.drive(now);
  assert.deepEqual(hints, [true, false, true]);
  hit = true; f.drive(7456);
  assert.deepEqual(hints, [true, false, true, false]);
  assert.equal(f.events.filter(event => event === 'hit').length, 1);
  hit = false;
  for (let now = 7472; now <= 8672; now += 16) f.drive(now);
  assert.deepEqual(hints, [true, false, true, false, true]);
  f.sampler.stop('audio'); f.drive(9000);
  assert.deepEqual(hints, [true, false, true, false, true, false]);
  await f.sampler.start('clap');
  for (let now = 9016; now <= 11000; now += 16) f.drive(now);
  assert.deepEqual(hints, [true, false, true, false, true, false]);
  f.sampler.stop();
});

test('real detector leaves a weak audible tone uncounted, then counts one voiced pulse', async () => {
  const rate = 48000, pcm = new Float32Array(Math.ceil(rate * 4300 / 1000));
  let seed = 700821, current = 0;
  const noise = () => (seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 0x80000000 - 1;
  for (let i = 0; i < pcm.length; i++) {
    const t = i * 1000 / rate;
    let value = noise() * .0008;
    for (const [start, duration, hz, amplitude] of [[220, 3000, 200, .004], [3510, 320, 210, .25]]) {
      const n = t - start;
      if (n < 0 || n >= duration) continue;
      const phase = n * 2 * Math.PI * hz / 1000;
      value += amplitude * Math.min(1, n / 12, (duration - n) / 12) *
        (.78 * Math.sin(phase) + .18 * Math.sin(phase * 2) + .1 * Math.sin(phase * 3));
    }
    pcm[i] = value;
  }
  const hints = [], hits = [];
  const f = samplerFixture({detector: createDetector, measure: frameFeatures,
    onVoiceHint: shown => hints.push([current, shown]), onHit: () => hits.push(current)}, samples => {
      const end = Math.floor(current * rate / 1000);
      for (let i = 0; i < samples.length; i++) samples[i] = pcm[end - samples.length + i] || 0;
    });
  await f.sampler.start('voice');
  for (current = 16; current <= 4300; current += 16) f.drive(current);
  assert.deepEqual(hints.map(row => row[1]), [true, false]);
  assert.equal(hits.length, 1);
  assert.ok(hints[0][0] < hits[0] && hits[0] >= 3500);
  assert.equal(hints[1][0], hits[0]);
  f.sampler.stop();
});

test('sustained level guidance arbitrates with voice guidance and clears on hit or stop', async () => {
  const hints = [], voiceHints = [];
  let amplitude = 0, hit = false;
  const f = samplerFixture({measure: frameFeatures, onHint: hint => hints.push(hint),
    onVoiceHint: shown => voiceHints.push(shown),
    detector: () => ({process: () => ({state: 'listening', hit})}),
  }, samples => { for (let i = 0; i < samples.length; i++) samples[i] = amplitude * Math.sin(i / 8); });
  await f.sampler.start('voice');
  let now = 16;
  f.drive(now);
  const advance = ms => { for (const end = now + ms; now + 16 <= end;) f.drive(now += 16); };
  advance(4992);
  assert.deepEqual(hints, []);
  advance(16);
  assert.deepEqual(hints, ['quiet']);
  amplitude = .004;
  advance(16);
  assert.deepEqual(hints, ['quiet', null]);
  advance(1216);
  assert.deepEqual(hints, ['quiet', null, 'voice']);
  amplitude = .3;
  advance(16);
  advance(4992);
  assert.deepEqual(hints, ['quiet', null, 'voice']);
  advance(16);
  assert.deepEqual(hints, ['quiet', null, 'voice', 'loud']);
  hit = true;
  advance(16);
  assert.deepEqual(hints, ['quiet', null, 'voice', 'loud', null]);
  hit = false;
  amplitude = 0;
  advance(4800);
  f.drive(now += 500);
  assert.deepEqual(hints, ['quiet', null, 'voice', 'loud', null], 'unobserved gap is not sustained silence');
  advance(5008);
  assert.deepEqual(hints, ['quiet', null, 'voice', 'loud', null, 'quiet']);
  f.sampler.stop();
  assert.deepEqual(hints, ['quiet', null, 'voice', 'loud', null, 'quiet', null]);
  assert.deepEqual(voiceHints, [true, false], 'voice-only classifier remains independent');
  f.drive(now + 16);
  assert.deepEqual(hints, ['quiet', null, 'voice', 'loud', null, 'quiet', null]);
});

test('level guidance tolerates bounded slow-WebView frame cadence but clears after an unobserved gap', async () => {
  const hints = [];
  const f = samplerFixture({measure: frameFeatures, onHint: hint => hints.push(hint),
    detector: () => ({process: () => ({state: 'listening', hit: false})}),
  }, samples => {
    for (let i = 0; i < samples.length; i++) samples[i] = .3 * Math.sin(i / 8);
  });
  await f.sampler.start('clap');
  let now = 16;
  f.drive(now);
  // A 15–16 fps render loop still supplies actual observations. Do not lose
  // a clear continuous-level hint merely because one paint is over 48 ms.
  while (now < 5100) f.drive(now += 64);
  assert.deepEqual(hints, ['loud']);
  f.drive(now += 150);
  assert.deepEqual(hints, ['loud', null], 'unobserved gap is not continuous sound');
  f.sampler.stop();
});

test('level guidance works in clap, not calibration, and clears on a brief sound', async () => {
  const hints = [], voiceHints = [];
  let amplitude = 0, state = 'calibrating';
  const f = samplerFixture({measure: frameFeatures, onHint: hint => hints.push(hint),
    onVoiceHint: shown => voiceHints.push(shown),
    detector: () => ({process: () => ({state, hit: false})}),
  }, samples => { for (let i = 0; i < samples.length; i++) samples[i] = amplitude * Math.sin(i / 8); });
  await f.sampler.start('clap');
  let now = 16;
  f.drive(now);
  const advance = ms => { for (const end = now + ms; now + 16 <= end;) f.drive(now += 16); };
  advance(6000);
  assert.deepEqual(hints, []);
  state = 'listening';
  advance(16);
  advance(4992);
  assert.deepEqual(hints, []);
  advance(16);
  assert.deepEqual(hints, ['quiet']);
  amplitude = .05;
  advance(16);
  assert.deepEqual(hints, ['quiet', null]);
  amplitude = 0;
  advance(16);
  advance(4992);
  assert.deepEqual(hints, ['quiet', null]);
  advance(16);
  assert.deepEqual(hints, ['quiet', null, 'quiet']);
  amplitude = .3;
  advance(16);
  advance(5008);
  assert.deepEqual(hints, ['quiet', null, 'quiet', null, 'loud']);
  amplitude = 0;
  advance(16);
  assert.deepEqual(hints, ['quiet', null, 'quiet', null, 'loud', null]);
  f.sampler.stop();
  assert.deepEqual(hints, ['quiet', null, 'quiet', null, 'loud', null]);
  assert.deepEqual(voiceHints, []);
});
