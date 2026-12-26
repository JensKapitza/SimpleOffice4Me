'use strict';

const assert = require('node:assert/strict');
const {EventEmitter} = require('node:events');
const {test} = require('node:test');
const {chooseDisplayMedia, createDisplayMediaHandler} = require('../desktop/electron/display_capture');

function fixture({source = 'screen:0:0', replies = [0, 0], platform = 'win32', locale = 'de-DE'} = {}) {
  const frame = {};
  const url = 'http://127.0.0.1:8123';
  const webContents = Object.assign(new EventEmitter(), {
    mainFrame: frame, getURL: () => url, isDestroyed: () => false
  });
  const window = {webContents, isDestroyed: () => false};
  const video = {id: source, name: 'Synthetische Quelle'};
  const modals = [];
  const context = {
    getWindow: () => window, isLocalUrl: origin => origin === url, platform, locale,
    desktopCapturer: {getSources: async () => [video]},
    dialog: {showMessageBox: async (_window, settings) => {
      modals.push(settings);
      const response = replies.shift();
      return {response: typeof response === 'function' ? response(webContents) : response};
    }}
  };
  return {request: {frame, securityOrigin: url, userGesture: true, videoRequested: true, audioRequested: true},
    context, video, modals, webContents};
}

test('Windows system sound requires affirmative consent after choosing a screen', async () => {
  const {request, context, video, modals} = fixture({replies: [0, 1]});
  assert.deepEqual(await chooseDisplayMedia(request, context), {video, audio: 'loopback'});
  assert.equal(modals.length, 2);
  assert.equal(modals[0].defaultId, modals[0].cancelId);
  assert.equal(modals[1].defaultId, 0);
  assert.equal(modals[1].cancelId, 2);
  assert.match(modals[1].detail, /Benachrichtigungen/);
});

test('default native source action cancels without opening system audio consent', async () => {
  for (const locale of ['de-DE', 'en-US']) {
    const f = fixture({locale});
    f.context.desktopCapturer.getSources = async () => [f.video, {id: 'window:1:0', name: 'Window'}];
    f.context.dialog.showMessageBox = async (_window, settings) => {
      f.modals.push(settings);
      return {response: settings.defaultId};
    };
    assert.equal(await chooseDisplayMedia(f.request, f.context), null);
    assert.equal(f.modals.length, 1);
    assert.equal(f.modals[0].defaultId, 2);
    assert.equal(f.modals[0].cancelId, 2);
  }
});

test('default or declined sound returns video only; cancel grants neither', async () => {
  const frame = fixture();
  assert.deepEqual(await chooseDisplayMedia(frame.request, frame.context), {video: frame.video});
  for (const replies of [[0, 2], [1]]) {
    const {request, context} = fixture({replies});
    assert.deepEqual(await chooseDisplayMedia(request, context), null);
  }
});

test('a window, non-Windows, and a video-only request never get system audio', async () => {
  for (const settings of [{source: 'window:1:0'}, {platform: 'darwin'}, {platform: 'linux'}, {audio: false}]) {
    const {request, context, video, modals} = fixture({...settings, replies: [0, 1]});
    if (settings.audio === false) request.audioRequested = false;
    assert.deepEqual(await chooseDisplayMedia(request, context), {video});
    assert.equal(modals.length, 1);
  }
});

test('rejects a foreign frame/origin and never prompts without a user gesture', async () => {
  for (const changes of [{frame: {}}, {securityOrigin: 'https://other.invalid'}, {userGesture: false}, {videoRequested: false}]) {
    const {request, context, modals} = fixture();
    assert.deepEqual(await chooseDisplayMedia({...request, ...changes}, context), null);
    assert.equal(modals.length, 0);
  }
});

test('navigation or renderer failure while the consent dialog is open invalidates the grant', async () => {
  for (const event of ['did-start-navigation', 'render-process-gone']) {
    const {request, context, modals, webContents} = fixture({replies: [0, contents => {
      contents.emit(event);
      return 1;
    }]});
    assert.deepEqual(await chooseDisplayMedia(request, context), null);
    assert.equal(modals.length, 2);
    assert.equal(webContents.listenerCount(event), 0);
  }
});

test('Electron English locale localizes native consent without changing its safe default', async () => {
  const {request, context, video, modals} = fixture({locale: 'en-US'});
  assert.deepEqual(await chooseDisplayMedia(request, context), {video});
  assert.equal(modals[0].buttons.at(-1), 'Cancel');
  assert.equal(modals[0].defaultId, modals[0].buttons.length - 1);
  assert.deepEqual(modals[1].buttons, ['Video only', 'Share video and all system audio', 'Cancel']);
  assert.match(modals[1].detail, /notifications/);
  assert.equal(modals[1].defaultId, 0);
});

test('malformed picker responses or invalid source types never grant media', async () => {
  for (const replies of [['0', 1], [0, '1']]) {
    const f = fixture({replies});
    assert.equal(await chooseDisplayMedia(f.request, f.context), null);
    assert.equal(f.webContents.listenerCount('did-start-navigation'), 0);
    assert.equal(f.webContents.listenerCount('render-process-gone'), 0);
  }
  const f = fixture();
  f.context.desktopCapturer.getSources = async () => [{id:'audio:1', name:'Not a display'}];
  assert.equal(await chooseDisplayMedia(f.request, f.context), null);
  assert.equal(f.modals.length, 0);
});

test('current webContents URL and renderer lifetime are checked before grant', async () => {
  const away = fixture();
  away.webContents.getURL = () => 'https://other.invalid';
  assert.equal(await chooseDisplayMedia(away.request, away.context), null);
  assert.equal(away.modals.length, 0);
  const destroyed = fixture({replies:[0, contents => { contents.isDestroyed = () => true; return 1; }]});
  assert.equal(await chooseDisplayMedia(destroyed.request, destroyed.context), null);
  assert.equal(destroyed.webContents.listenerCount('did-start-navigation'), 0);
});

test('native wrapper denies concurrent request and invokes each callback at most once', async () => {
  const f=fixture();
  let resolveFirst;
  f.context.desktopCapturer.getSources=()=>new Promise(resolve=>{resolveFirst=resolve;});
  let first=[],second=[],later=[];
  const handler=createDisplayMediaHandler(f.context);
  const pending=handler(f.request,value=>first.push(value));
  await handler(f.request,value=>second.push(value));
  assert.deepEqual(second,[null]);
  assert.deepEqual(first,[]);
  resolveFirst([f.video]);
  await pending;
  assert.deepEqual(first,[{video:f.video}]);
  f.context.desktopCapturer.getSources=async()=>[f.video];
  await handler({...f.request,userGesture:false},value=>{later.push(value);throw Error('destroyed callback');});
  assert.deepEqual(later,[null]);
});
