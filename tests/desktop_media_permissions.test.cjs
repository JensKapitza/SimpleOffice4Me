'use strict';

const test = require('node:test');
const {EventEmitter} = require('node:events');
const assert = require('node:assert/strict');
const {installMediaPermissionPolicy} = require('../desktop/electron/media_permissions');

function fixture({platform = 'darwin', status = 'not-determined', ask = async () => true} = {}) {
  const local = 'http://127.0.0.1:8123';
  const calls = [];
  let url = local;
  let check, request;
  const contents = Object.assign(new EventEmitter(), {getURL: () => url, isDestroyed: () => false});
  const otherWindow = {getURL: () => local, isDestroyed: () => false};
  const details = {isMainFrame: true, requestingUrl: local, mediaTypes: ['audio']};
  installMediaPermissionPolicy({
    setPermissionCheckHandler: callback => { check = callback; },
    setPermissionRequestHandler: callback => { request = callback; },
  }, {
    platform,
    isAppWindowContents: candidate => candidate === contents,
    isLocalUrl: value => typeof value === 'string' && (value === local || value.startsWith(local + '/')),
    systemPreferences: {
      getMediaAccessStatus: () => status,
      askForMediaAccess: type => { calls.push(type); return ask(type); },
    },
  });
  return {contents, calls, navigate: value => { url = value; }, check: (permission, type, from = contents) =>
    check(from, permission, local, {...details, mediaType: type}),
  otherWindow,
  request: (permission = 'media', overrides = {}, from = contents) =>
    new Promise(resolve => request(from, permission, resolve, {...details, ...overrides}))};
}

test('first macOS microphone request reaches the OS without prompting at check time', async () => {
  const f = fixture();
  assert.equal(f.check('media', 'audio'), false);
  assert.deepEqual(f.calls, []);
  assert.equal(await f.request(), true);
  assert.deepEqual(f.calls, ['microphone']);
});

test('macOS camera and combined media request only the respective devices', async () => {
  const f = fixture();
  assert.equal(await f.request('media', {mediaTypes: ['video']}), true);
  assert.deepEqual(f.calls, ['camera']);
  const both = fixture();
  assert.equal(await both.request('media', {mediaTypes: ['audio', 'video', 'audio']}), true);
  assert.deepEqual(both.calls, ['microphone', 'camera']);
});

test('denied, restricted and rejected macOS requests do not grant media', async () => {
  for (const status of ['denied', 'restricted', 'unknown']) {
    const f = fixture({status});
    assert.equal(await f.request(), false);
    assert.deepEqual(f.calls, []);
  }
  assert.equal(await fixture({ask: async () => false}).request(), false);
  assert.equal(await fixture({ask: async () => { throw Error('OS API error'); }}).request(), false);
});

test('already authorized media needs no new prompt; display and other platforms keep separate paths', async () => {
  const granted = fixture({status: 'granted'});
  assert.equal(granted.check('media', 'audio'), true);
  assert.equal(await granted.request(), true);
  assert.deepEqual(granted.calls, []);
  const mac = fixture();
  assert.equal(await mac.request('display-capture'), true);
  assert.deepEqual(mac.calls, []);
  const linux = fixture({platform: 'linux'});
  assert.equal(await linux.request(), true);
  assert.deepEqual(linux.calls, []);
});

test('foreign frames, unsupported devices and unrelated permissions do not reach macOS', async () => {
  const f = fixture();
  assert.equal(await f.request('media', {requestingUrl: 'https://other.invalid'}), false);
  assert.equal(await f.request('media', {isMainFrame: false}), false);
  assert.equal(await f.request('media', {mediaTypes: ['unknown']}), false);
  assert.equal(await f.request('notifications'), false);
  assert.deepEqual(f.calls, []);
});

test('media is bound to the app main window; another local window is denied, display capture unchanged', async () => {
  const granted = fixture({status: 'granted'});
  assert.equal(granted.check('media', 'audio', granted.otherWindow), false);
  assert.equal(await granted.request('media', {}, granted.otherWindow), false);
  assert.equal(granted.check('media', 'audio'), true);
  assert.equal(await granted.request(), true);
  const mac = fixture();
  assert.equal(await mac.request('media', {mediaTypes: ['video']}, mac.otherWindow), false);
  assert.deepEqual(mac.calls, []);
  // The separate display-capture path is intentionally not window-bound.
  assert.equal(await mac.request('display-capture', {}, mac.otherWindow), true);
  assert.deepEqual(mac.calls, []);
});

test('concurrent requests share one native dialog and navigation cannot receive a stale grant', async () => {
  let allow;
  const f = fixture({ask: () => new Promise(resolve => { allow = resolve; })});
  const first = f.request();
  const second = f.request();
  await Promise.resolve();
  assert.deepEqual(f.calls, ['microphone']);
  f.navigate('https://other.invalid');
  allow(true);
  assert.deepEqual(await Promise.all([first, second]), [false, false]);
});

test('reload invalidates pending grants even when the local URL is unchanged', async () => {
  let allow;
  const f = fixture({ask: () => new Promise(resolve => { allow = resolve; })});
  const old = f.request();
  const second = f.request('media', {mediaTypes: ['audio', 'video']});
  await Promise.resolve();
  assert.deepEqual(f.calls, ['microphone']);
  f.contents.emit('did-start-navigation', {isMainFrame: true, isSameDocument: false});
  allow(true);
  // A stale combined request must not open another dialog.
  const result = await Promise.race([Promise.all([old, second]), new Promise(resolve => setImmediate(() => resolve('pending')))]);
  assert.deepEqual(result, [false, false]);
  assert.deepEqual(f.calls, ['microphone']);
  const fresh = f.request();
  await Promise.resolve();
  allow(true);
  assert.equal(await fresh, true);
  assert.equal(f.contents.listenerCount('did-start-navigation'), 1);
});

test('same-document and subframe navigation do not invalidate a main document request', async () => {
  let allow;
  const f = fixture({ask: () => new Promise(resolve => { allow = resolve; })});
  const pending = f.request();
  await Promise.resolve();
  f.contents.emit('did-start-navigation', {isMainFrame: true, isSameDocument: true});
  f.contents.emit('did-start-navigation', {isMainFrame: false, isSameDocument: false});
  allow(true);
  assert.equal(await pending, true);
});

test('renderer exit invalidates pending grants even when the URL is unchanged', async () => {
  let allow;
  const f = fixture({ask: () => new Promise(resolve => { allow = resolve; })});
  const pending = f.request();
  await Promise.resolve();
  f.contents.emit('render-process-gone', {}, {reason: 'crashed'});
  allow(true);
  assert.equal(await pending, false);
});

test('macOS packaging names both devices and preserves the Electron signing baseline', () => {
  const fs = require('node:fs');
  const path = require('node:path');
  const base = path.join(__dirname, '../desktop/electron');
  const pkg = require(path.join(base, 'package.json'));
  for (const key of ['NSMicrophoneUsageDescription', 'NSCameraUsageDescription']) {
    assert.ok(pkg.build.mac.extendInfo[key].trim());
  }
  const entitlements = fs.readFileSync(path.join(base, pkg.build.mac.entitlements), 'utf8');
  assert.deepEqual([...entitlements.matchAll(/<key>([^<]+)<\/key>\s*<true\/>/g)].map(match => match[1]), [
    'com.apple.security.cs.allow-jit', 'com.apple.security.cs.allow-unsigned-executable-memory',
    'com.apple.security.cs.disable-library-validation', 'com.apple.security.device.audio-input',
    'com.apple.security.device.camera',
  ]);
});

const {createRendererRecovery} = require('../desktop/electron/renderer_recovery');

test('renderer recovery makes one explicit offer and never automatically reloads', async () => {
  let prompts = 0, reloads = 0;
  let answer;
  const recover = createRendererRecovery({
    available: () => true,
    prompt: () => { prompts++; return new Promise(resolve => { answer = resolve; }); },
    reload: async () => { reloads++; },
  });
  assert.equal(await recover('clean-exit'), false);
  assert.equal(prompts, 0);
  const first = recover('crashed');
  assert.equal(await recover('oom'), false);
  assert.equal(reloads, 0);
  answer(true);
  assert.equal(await first, true);
  assert.equal(await recover('crashed'), false);
  assert.deepEqual([prompts, reloads], [1, 1]);
});

test('declining, a closed window, and a failed reload do not cause retries', async () => {
  for (const kind of ['decline', 'closed', 'failed']) {
    let open = true;
    let attempts = 0;
    const recover = createRendererRecovery({
      available: () => open,
      prompt: async () => { if (kind === 'closed') open = false; return kind !== 'decline'; },
      reload: async () => { attempts++; throw Error('load failed'); },
    });
    assert.equal(await recover('crashed'), false);
    assert.equal(await recover('crashed'), false);
    assert.equal(attempts, kind === 'failed' ? 1 : 0);
  }
});
