const {test} = require('node:test');
const assert = require('node:assert/strict');
const {load, soundFixture, tick} = require('./kids_audio_fixture.cjs');

function fixture(options) {
  const f = soundFixture(options);
  load(f.context, 'kids_shared.js');
  return {...f, api:f.window.KidsShared};
}
const clip = key => ({key, fallback: 'Text ' + key});

test('recorded clips play in order, awaiting a local POST fallback before loading the next clip', async () => {
  const f = fixture();
  const done = f.api.playClips('/base', 'v1', 'de', [clip('one'), clip('two')], 'de-DE');
  assert.equal(f.players[0].url, '/base/de/one.mp3?v=v1');
  f.players[0].fail();
  await tick();
  assert.deepEqual(f.players.map(x => x.url), ['/base/de/one.mp3?v=v1','blob:fixture-1']);
  assert.deepEqual(f.requests[0].payload, {text:'Text one',lang:'de-DE',purpose:''});
  f.players[1].end();
  await tick();
  assert.equal(f.players[2].url, '/base/de/two.mp3?v=v1');
  f.players[2].end();
  assert.equal(await done, true);
});

test('stop resolves immediately with no tail; late error and rejected play cannot synthesize', async () => {
  const f = fixture({delayedPlay:true});
  const p = f.api.playClips('/base', '', 'de', [clip('one'), clip('two')], 'de-DE');
  f.api.stopAudio();
  assert.equal(await p, false);
  f.players[0].fail();
  f.players[0].rejectPlay(new Error('Late failure'));
  await tick();
  assert.equal(f.players.length, 1);
  assert.equal(f.requests.length, 0);
});

test('reject foreign recorded URLs or audio returned as HTML; retain visible failure state', async () => {
  const f = fixture({transport: async () => ({ok:true,headers:{get:() => 'text/html'}})});
  const status = {textContent:''};
  assert.equal(await f.api.playClips('https://elsewhere.invalid', '', 'de', [clip('x')], 'de-DE', status), false);
  assert.equal(f.requests.length, 0);
  assert.equal(f.players.length, 0);
  assert.equal(await f.api.speak('Lokaler Text','de-DE',status), false);
  assert.equal(f.players.length, 0);
  assert.match(status.textContent, /Lies die Aufgabe/);
});

test('shuffle still spreads items', () => {
  const f = fixture();
  const seen = new Set(Array.from({length: 20}, () => f.api.shuffle([1, 2, 3, 4]).join(',')));
  assert.ok(seen.size > 1);
});

test('known local speech failures provide specific adult guidance without exposing server text', async () => {
  for (const [code, language, expected] of [
    ['piper_unavailable', 'de-DE', /Optionale Komponenten/],
    ['android_speech_unavailable', 'en-US', /offline voice/],
    ['speech_disabled', 'de-DE', /ausgeschaltet/],
    ['private fixture detail', 'de-DE', /Lies die Aufgabe/],
  ]) {
    const f = fixture({transport: async () => ({ok:false, json:async () => ({error: code})})});
    const status = {textContent:''};
    assert.equal(await f.api.speak('Local prompt',language,status), false);
    assert.match(status.textContent, expected);
    assert.ok(!status.textContent.includes('private fixture detail'));
    assert.equal(f.requests.length, 1);
    assert.equal(f.players.length, 0);
  }
});

function retryStatus() {
  const button = {hidden:true, onclick:null};
  const stop = {focused:0, focus(){this.focused++;}};
  const status = {textContent:'', parentElement:{querySelector: selector =>
    selector === '[data-kids-retry-audio]' ? button : selector === '[data-kids-stop-audio]' ? stop : null}};
  return {button,status,stop};
}
function blocked() { return Object.assign(new Error('fixture private error'), {name:'NotAllowedError'}); }

test('a blocked synthesized WAV waits for a deliberate local Play, without another request', async () => {
  const f = fixture({delayedPlay:true});
  const {status,button,stop} = retryStatus();
  const done = f.api.speak('Local prompt','de-DE',status);
  await tick();
  f.players[0].rejectPlay(blocked());
  await tick();
  assert.equal(button.hidden,false);
  assert.match(status.textContent,/bereit/);
  assert.equal(f.requests.length,1);
  assert.equal(f.revoked.length,0);
  assert.equal(f.events.filter(value => value.startsWith('play:')).length,1);
  f.document.activeElement = button;
  assert.equal(stop.focused,0);
  button.onclick();
  assert.equal(stop.focused,1);
  assert.equal(button.hidden,true);
  assert.equal(f.events.filter(value => value.startsWith('play:')).length,2);
  assert.equal(f.players.length,1);
  f.players[0].emit('playing');
  f.players[0].end();
  assert.equal(await done,true);
  assert.deepEqual(f.revoked,['blob:fixture-1']);
  assert.equal(f.requests.length,1);
  assert.equal(status.textContent,'');
  assert.equal(button.onclick,null);
});

test('blocked retry is cleared on stop, pagehide and replacement; decode error is not blocked', async () => {
  for (const action of ['stop','pagehide','replacement','decode']) {
    const f = fixture({delayedPlay:true});
    const {status,button} = retryStatus();
    const done = f.api.speak('Local prompt','en-US',status);
    await tick();
    f.players[0].rejectPlay(action === 'decode' ? new Error('Decode') : blocked());
    await tick();
    if (action !== 'decode') {
      assert.equal(button.hidden,false);
      assert.match(status.textContent,/ready/i);
      const stale = button.onclick;
      if (action === 'stop') f.api.stopAudio();
      if (action === 'pagehide') f.pageEvents.pagehide();
      if (action === 'replacement') {
        const next = f.api.speak('New prompt','de-DE',status);
        await tick();
        f.api.stopAudio();
        await next;
      }
      stale();
    }
    assert.equal(await done,false);
    assert.equal(button.hidden,true);
    assert.equal(button.onclick,null);
    assert.ok(f.revoked.includes('blob:fixture-1'));
    if (action === 'decode') assert.match(status.textContent,/unavailable/);
    else assert.equal(status.textContent,'');
    assert.equal(f.events.filter(value => value === 'play:blob:fixture-1').length,1);
  }
});

test('a second blocked playback stays distinguishable and does not retry or resynthesize', async () => {
  const f = fixture({delayedPlay:true});
  const {status,button} = retryStatus();
  const done = f.api.speak('Local prompt','en-US',status);
  await tick();
  f.players[0].rejectPlay(blocked());
  await tick();
  button.onclick();
  f.players[0].rejectPlay(blocked());
  assert.equal(await done,false);
  assert.match(status.textContent,/Playback was blocked/);
  assert.equal(button.hidden,true);
  assert.equal(f.requests.length,1);
  assert.deepEqual(f.revoked,['blob:fixture-1']);
});
