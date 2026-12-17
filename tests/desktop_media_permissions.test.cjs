'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {installMediaPermissionPolicy} = require('../desktop/electron/media_permissions');

function fixture({platform = 'darwin', status = 'not-determined', ask = async () => true} = {}) {
  const local = 'http://127.0.0.1:8123';
  const calls = [];
  let url = local;
  let check, request;
  const contents = {getURL: () => url, isDestroyed: () => false};
  const auxiliary = {getURL: () => local, isDestroyed: () => false};
  const recreated = {getURL: () => local, isDestroyed: () => false};
  const windowFor = webContents => ({webContents, isDestroyed: () => false});
  let appWindow = windowFor(contents);
  const details = {isMainFrame: true, requestingUrl: local, mediaTypes: ['audio']};
  installMediaPermissionPolicy({
    setPermissionCheckHandler: callback => { check = callback; },
    setPermissionRequestHandler: callback => { request = callback; },
  }, {
    platform,
    getAppWindow: () => appWindow,
    isLocalUrl: value => typeof value === 'string' && (value === local || value.startsWith(local + '/')),
    systemPreferences: {
      getMediaAccessStatus: () => status,
      askForMediaAccess: type => { calls.push(type); return ask(type); },
    },
  });
  return {
    calls,
    closeMainWindow: () => { appWindow = null; },
    reopenMainWindow: () => { appWindow = windowFor(recreated); return recreated; },
    navigate: value => { url = value; },
    check: (permission, type, context = contents) =>
      check(context, permission, local, {...details, mediaType: type}),
    request: (permission = 'media', overrides = {}, context = contents) =>
      new Promise(resolve => request(context, permission, resolve, {...details, ...overrides})),
    auxiliary,
  };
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

test('macOS devices belong to the app window, independently from display capture', async () => {
  const f = fixture({status: 'granted'});
  assert.equal(f.check('media', 'audio'), true);
  assert.equal(f.check('media', 'audio', f.auxiliary), false);
  assert.equal(await f.request('media', {mediaTypes: ['video']}, f.auxiliary), false);
  assert.equal(await f.request('display-capture', {}, f.auxiliary), true);
  const fresh = fixture();
  assert.equal(await fresh.request('media', {}, fresh.auxiliary), false);
  assert.deepEqual(fresh.calls, []);
});

test('a recreated macOS main window receives its own device permission', async () => {
  const f = fixture({status: 'granted'});
  f.closeMainWindow();
  assert.equal(await f.request(), false);
  const reopened = f.reopenMainWindow();
  assert.equal(await f.request(), false);
  assert.equal(f.check('media', 'audio', reopened), true);
  assert.equal(await f.request('media', {}, reopened), true);
  assert.equal(await f.request('media', {}, f.auxiliary), false);
});

test('closing the app window while the OS dialog is pending denies stale media permission', async () => {
  let allow;
  const f = fixture({ask: () => new Promise(resolve => { allow = resolve; })});
  const audio = f.request('media', {mediaTypes: ['audio', 'video']});
  await Promise.resolve();
  f.closeMainWindow();
  allow(true);
  assert.equal(await audio, false);
  assert.deepEqual(f.calls, ['microphone']);
});

test('foreign frames, unsupported devices and unrelated permissions do not reach macOS', async () => {
  const f = fixture();
  assert.equal(await f.request('media', {requestingUrl: 'https://other.invalid'}), false);
  assert.equal(await f.request('media', {isMainFrame: false}), false);
  assert.equal(await f.request('media', {mediaTypes: ['unknown']}), false);
  assert.equal(await f.request('notifications'), false);
  assert.deepEqual(f.calls, []);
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
