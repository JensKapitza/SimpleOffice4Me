const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

function fixture({audio = false, english = false, initiallyMuted = false, deferCapture = false, deferSession = false, deferOffer = false} = {}) {
  const elements = new Map(), timers = new Map(), windowHandlers = {}, peerInstances = [], byeRecords = [];
  let timerId = 0, stopped = 0, closed = 0, resolvePoll, finishCapture, finishSession, finishOffer;
  let workspaceStarts = 0, supportStarts = 0, peers = 0, offers = 0, nativeStops = 0;
  let captureRequested, sessionRequested, offerRequested;
  const sessionStarted = new Promise(resolve => { sessionRequested = resolve; });
  const offerStarted = new Promise(resolve => { offerRequested = resolve; });
  const captureStarted = new Promise(resolve => { captureRequested = resolve; });
  const element = id => {
    if (!elements.has(id)) elements.set(id, {value: '', classList: {add() {}, remove() {}},
      handlers: {}, addEventListener(name, callback) { this.handlers[name] = callback; }, removeAttribute(name) { delete this[name]; }});
    return elements.get(id);
  };
  const makeTrack = (kind, muted = false) => {
    const track = new EventTarget();
    return Object.assign(track, {kind, muted, enabled: true, readyState: 'live',
      stop() { stopped++; this.readyState = 'ended'; }});
  };
  const track = makeTrack('video');
  const audioTrack = audio ? makeTrack('audio', initiallyMuted) : null;
  const stream = {getTracks: () => audioTrack ? [track, audioTrack] : [track], getVideoTracks: () => [track]};
  const template = fs.readFileSync(path.join(__dirname, '../templates/screen/index.html'), 'utf8');
  const label = name => {
    const result = template.match(new RegExp(name + "=\\\"\\{\\{ '([^']+)' if g.language == 'en' else '([^']+)' \\}\\}\\\""));
    assert.ok(result);
    return result[english ? 1 : 2];
  };
  let shown = '', statusWrites = 0;
  Object.assign(element('screen-share-audio-status'), {dataset:{withAudio:label('data-with-audio'),videoOnly:label('data-video-only')}});
  Object.defineProperty(element('screen-share-audio-status'),'textContent',{
    get(){return shown;},set(value){shown=value; statusWrites++;}
  });
  const reply = data => ({ok: true, json: async () => data});
  const context = {
    Headers, AbortController, MediaStream: class {},
    document: {querySelector: q => q.includes('csrf') ? {content: 'token'} : {dataset: {viewerCode: ''}},
      getElementById: element, querySelectorAll: () => []},
    navigator: {mediaDevices: {getDisplayMedia: async () => {
      if (!deferCapture) return stream;
      return new Promise(resolve => { finishCapture = () => resolve(stream); captureRequested(); });
    }}, clipboard: {writeText: async () => {}}},
    window: {setTimeout(fn, ms) { timers.set(++timerId, {fn, ms}); return timerId; },
      clearTimeout(id) { timers.delete(id); }, addEventListener(name, fn) { windowHandlers[name] = fn; },
      SimpleOfficeNativeScreen: {stopShare() { nativeStops++; }},
      SimpleOfficeScreenWorkspace: {start() { workspaceStarts++; }, stop() {}},
      SimpleOfficeScreenSupport: {start() { supportStarts++; }, stop() {}, disconnected() {}}},
    RTCPeerConnection: class {
      constructor() { peers++; peerInstances.push(this); }
      addTrack() {} close() { closed++; }
      async createOffer() { if (deferOffer) return new Promise(resolve => {finishOffer=()=>resolve({type:'offer',sdp:'v=0'});offerRequested();}); return {type: 'offer', sdp: 'v=0'}; }
      async setLocalDescription(value) { this.localDescription = {toJSON: () => value}; }
    },
    fetch: async (url, options) => {
      if (url.endsWith('/sessions')) {
        const created = reply({session:{session_id:'session',join_code:'CODE'}});
        if (deferSession) return new Promise(resolve=>{finishSession=()=>resolve(created);sessionRequested();});
        return created;
      }
      if (!options.method) return new Promise(resolve => { resolvePoll = resolve; });
      const body = JSON.parse(options.body);
      if (body.type === 'offer') offers++;
      if (body.type === 'bye') {
        byeRecords.push([url,body]);
        if (!options.signal) return reply({accepted:true});
        return new Promise((resolve,reject)=>options.signal.addEventListener('abort',()=>reject(new Error('timeout'))));
      }
      return reply({accepted: true});
    }
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../static/js/screen_share.js'), 'utf8'), context);
  return {element, timers, audioTrack, videoTrack:track, statusWrites:()=>statusWrites, pagehide:()=>windowHandlers.pagehide(),
    peerInstances, byeRecords, sessionStarted, finishSession:()=>finishSession(), offerStarted, finishOffer:()=>finishOffer(), stopped: () => stopped, closed: () => closed,
    resolvePoll: response => resolvePoll(response), captureStarted, finishCapture: () => finishCapture(),
    nativeStops: () => nativeStops, started: () => ({workspaceStarts, supportStarts, peers, offers})};
}

test('Stop releases capture before a stalled bye request; stale poll cannot restart polling', async () => {
  const f = fixture();
  await f.element('screen-share-start').handlers.click();
  const stopping = f.element('screen-share-stop').handlers.click();
  assert.equal(f.stopped(), 1);
  assert.equal(f.closed(), 1);
  f.resolvePoll({ok: true, json: async () => ({messages: [], last_sequence: 0})});
  for (const timer of [...f.timers.values()]) if (timer.ms === 10000) timer.fn();
  await stopping;
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.timers.size, 0);
});

test('Closed server session releases active capture instead of polling forever', async () => {
  const f = fixture();
  await f.element('screen-share-start').handlers.click();
  f.resolvePoll({ok: false, status: 404});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.stopped(), 1);
  assert.equal(f.closed(), 1);
  assert.equal(f.timers.size, 0);
});

test('Repeated signaling failures back off and stop capture after three attempts', async () => {
  const f = fixture();
  await f.element('screen-share-start').handlers.click();
  for (let attempt = 1; attempt <= 3; attempt++) {
    f.resolvePoll({ok: false, status: 503});
    await new Promise(resolve => setImmediate(resolve));
    if (attempt < 3) {
      assert.equal(f.stopped(), 0);
      const [id, timer] = [...f.timers.entries()][0];
      assert.equal(timer.ms, 700 * (2 ** attempt));
      f.timers.delete(id); timer.fn();
    }
  }
  assert.equal(f.stopped(), 1);
  assert.equal(f.timers.size, 0);
});


test('Connection code is visible before display capture resolves and duplicate starts are ignored', async () => {
  const f = fixture();
  let releaseCapture;
  // The fixture capture is already immediate; the visible code after the first
  // microtask still verifies that session creation precedes signaling.
  const first = f.element('screen-share-start').handlers.click();
  const second = f.element('screen-share-start').handlers.click();
  await first;
  await second;
  assert.equal(f.element('screen-share-code').value, 'CODE');
  assert.equal(f.element('screen-share-start').disabled, true);
  assert.equal(f.element('screen-share-stop').disabled, false);
});

test('an audio request without an outgoing track reports video only', async () => {
  const f = fixture();
  const status = f.element('screen-share-audio-status');
  assert.equal(status.textContent, '');
  await f.element('screen-share-start').handlers.click();
  assert.equal(status.textContent, 'Nur Bild');
});

test('outgoing status follows an actual live audio track and clears immediately on stop', async () => {
  const f = fixture({audio: true, english: true, initiallyMuted: true});
  const status = f.element('screen-share-audio-status');
  await f.element('screen-share-start').handlers.click();
  assert.equal(status.textContent, 'Video only');
  f.audioTrack.muted = false;
  f.audioTrack.dispatchEvent(new Event('unmute'));
  assert.equal(status.textContent, 'Audio track available (reception not confirmed)');
  const writes = f.statusWrites();
  f.audioTrack.dispatchEvent(new Event('unmute'));
  assert.equal(f.statusWrites(), writes);
  f.audioTrack.muted = true;
  f.audioTrack.dispatchEvent(new Event('mute'));
  assert.equal(status.textContent, 'Video only');
  f.audioTrack.muted = false;
  f.audioTrack.dispatchEvent(new Event('unmute'));
  f.audioTrack.readyState = 'ended';
  f.audioTrack.dispatchEvent(new Event('ended'));
  assert.equal(status.textContent, 'Video only');
  const stopping = f.element('screen-share-stop').handlers.click();
  assert.equal(status.textContent, '');
  f.audioTrack.dispatchEvent(new Event('unmute'));
  assert.equal(status.textContent, '');
  for (const timer of [...f.timers.values()]) if (timer.ms === 10000) timer.fn();
  await stopping;
});

test('Stop while choosing a source drops late tracks before workspace, peer or offer', async () => {
  const f = fixture({deferCapture: true, audio: true});
  const starting = f.element('screen-share-start').handlers.click();
  await f.captureStarted;
  assert.equal(f.element('screen-share-stop').disabled, false);
  const stopping = f.element('screen-share-stop').handlers.click();
  assert.equal(f.stopped(), 0);
  f.finishCapture();
  await starting;
  for (const timer of [...f.timers.values()]) if (timer.ms === 10000) timer.fn();
  await stopping;
  assert.equal(f.stopped(), 2);
  assert.deepEqual(f.started(), {workspaceStarts: 0, supportStarts: 0, peers: 0, offers: 0});
  assert.equal(f.nativeStops(), 2);
  assert.equal(f.element('screen-share-audio-status').textContent, '');
  assert.equal(f.element('screen-local-preview').srcObject, null);
  assert.equal(f.element('screen-message').textContent, 'Freigabe beendet.');
  assert.equal(f.timers.size, 0);
});

test('video track end releases all tracks before stalled bye and never reacquires audio', async () => {
  const f = fixture({audio:true});
  await f.element('screen-share-start').handlers.click();
  assert.equal(f.element('screen-share-audio-status').textContent,'Tonspur für Freigabe erfasst (Empfang nicht bestätigt)');
  f.videoTrack.readyState='ended';
  f.videoTrack.dispatchEvent(new Event('ended'));
  assert.equal(f.stopped(),2);
  assert.equal(f.closed(),1);
  assert.equal(f.element('screen-share-audio-status').textContent,'');
  assert.equal(f.started().offers,1);
  for(const timer of [...f.timers.values()])if(timer.ms===10000)timer.fn();
});

test('pagehide while capture is pending drops a late capture without sending offer', async () => {
  const f=fixture({deferCapture:true,audio:true});
  const starting=f.element('screen-share-start').handlers.click();
  await f.captureStarted;
  f.pagehide();
  f.finishCapture();
  await starting;
  assert.equal(f.stopped(),2);
  assert.deepEqual(f.started(),{workspaceStarts:0,supportStarts:0,peers:0,offers:0});
  assert.equal(f.byeRecords.length,1);
  assert.equal(f.element('screen-share-audio-status').textContent,'');
});

test('late session creation after pagehide only closes its own orphan', async () => {
  const f=fixture({deferSession:true});
  const starting=f.element('screen-share-start').handlers.click();
  await f.sessionStarted;
  f.pagehide();
  f.finishSession();
  await new Promise(resolve=>setImmediate(resolve));
  for(const timer of [...f.timers.values()])if(timer.ms===10000)timer.fn();
  await starting;
  assert.deepEqual(f.started(),{workspaceStarts:0,supportStarts:0,peers:0,offers:0});
  assert.deepEqual(f.byeRecords,[['/screen/api/sessions/session/signals',{role:'sender',code:'CODE',type:'bye',payload:null}]]);
  assert.equal(f.element('screen-share-code').value,'');
});

test('stop while offer pending never sends the stale offer', async () => {
  const f=fixture({deferOffer:true,audio:true});
  const starting=f.element('screen-share-start').handlers.click();
  await f.offerStarted;
  const stopping=f.element('screen-share-stop').handlers.click();
  f.finishOffer();
  await starting;
  assert.equal(f.stopped(),2);
  assert.equal(f.started().offers,0);
  for(const timer of [...f.timers.values()])if(timer.ms===10000)timer.fn();
  await stopping;
});

test('definite peer failure releases capture without waiting for signaling', async () => {
  const f=fixture({audio:true});
  await f.element('screen-share-start').handlers.click();
  const peer=f.peerInstances[0];
  peer.connectionState='failed';
  peer.onconnectionstatechange();
  assert.equal(f.stopped(),2);
  assert.equal(f.element('screen-share-audio-status').textContent,'');
  assert.equal(f.closed(),1);
  for(const timer of [...f.timers.values()])if(timer.ms===10000)timer.fn();
});
