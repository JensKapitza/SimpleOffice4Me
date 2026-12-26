'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {Inspector} = require('../desktop/ci/inspector.cjs');

class FakeSocket extends EventTarget {
  send() {}
  close() { this.dispatchEvent(new Event('close')); }
  message(message) { this.dispatchEvent(new MessageEvent('message', {data: JSON.stringify(message)})); }
}

test('disconnect rejects both pending requests and event waits and releases timers', async () => {
  const socket = new FakeSocket();
  const inspector = new Inspector(socket);
  const request = assert.rejects(inspector.send('Runtime.evaluate', {}, 50), /Inspector disconnected/);
  const event = assert.rejects(inspector.waitFor('Debugger.paused', 50), /Inspector disconnected/);
  socket.close();
  await Promise.all([request, event]);
  assert.equal(inspector.pending.size, 0);
  assert.equal(inspector.listeners.size, 0);
  await assert.rejects(inspector.send('Runtime.enable', {}, 50), /Inspector disconnected/);
  await assert.rejects(inspector.waitFor('Debugger.paused', 50), /Inspector disconnected/);
});

test('synchronous send failure removes its pending request immediately', async () => {
  const socket = new FakeSocket();
  const inspector = new Inspector(socket);
  socket.send = () => { throw new Error('socket send failed'); };
  await assert.rejects(inspector.send('Runtime.evaluate', {}, 50), /socket send failed/);
  assert.equal(inspector.pending.size, 0);
  socket.send = () => socket.message({id: 2, result: {ok: true}});
  assert.deepEqual(await inspector.send('Runtime.enable'), {ok: true});
});

test('explicit close cancels waits before the asynchronous socket close event', async () => {
  const socket = new FakeSocket();
  socket.close = () => {};
  const inspector = new Inspector(socket);
  const request = assert.rejects(inspector.send('Runtime.enable', {}, 50), /Inspector disconnected/);
  const event = assert.rejects(inspector.waitFor('Debugger.paused', 50), /Inspector disconnected/);
  inspector.close();
  await Promise.all([request, event]);
  socket.message({method: 'Debugger.paused', params: {late: true}});
  assert.equal(inspector.events.length, 0);
  socket.dispatchEvent(new Event('close'));
});

test('connected event delivery and normal request and event timeouts are preserved', async () => {
  const socket = new FakeSocket();
  const inspector = new Inspector(socket);
  const event = inspector.waitFor('Debugger.paused');
  socket.message({method: 'Debugger.paused', params: {frame: 1}});
  assert.deepEqual(await event, {frame: 1});
  socket.message({method: 'Debugger.paused', params: {frame: 2}});
  assert.deepEqual(await inspector.waitFor('Debugger.paused'), {frame: 2});
  await assert.rejects(inspector.send('Runtime.evaluate', {}, 5), /Inspector timeout: Runtime.evaluate/);
  await assert.rejects(inspector.waitFor('Debugger.paused', 5), /Inspector event timeout: Debugger.paused/);
  assert.equal(inspector.pending.size, 0);
  assert.equal(inspector.listeners.size, 0);
  inspector.close();
});

function handshakeSocket(t) {
  const socket = new FakeSocket();
  t.mock.method(globalThis, 'WebSocket', function () { return socket; });
  return socket;
}

function assertHandshakeClean(socket, connected = false) {
  const {getEventListeners} = require('node:events');
  assert.equal(getEventListeners(socket, 'open').length, 0);
  assert.equal(getEventListeners(socket, 'error').length, connected ? 1 : 0);
  assert.equal(getEventListeners(socket, 'close').length, connected ? 1 : 0);
}

test('connect rejects a socket closed before opening without waiting for the timeout', async t => {
  const socket = handshakeSocket(t);
  const rejected = assert.rejects(Inspector.connect('ws://127.0.0.1:1', 20), /Inspector disconnected before connection/);
  socket.close();
  await rejected;
  assertHandshakeClean(socket);
});

test('connect removes handshake listeners on error and timeout', async t => {
  const socket = handshakeSocket(t);
  const failed = assert.rejects(Inspector.connect('ws://127.0.0.1:1', 50), /Inspector connection failed/);
  socket.dispatchEvent(new Event('error'));
  await failed;
  assertHandshakeClean(socket);
  let closed = 0;
  socket.close = () => { closed++; socket.dispatchEvent(new Event('close')); };
  await assert.rejects(Inspector.connect('ws://127.0.0.1:1', 5), /Inspector connection timeout/);
  assert.equal(closed, 1);
  assertHandshakeClean(socket);
});

test('connect removes handshake listeners on success but still observes disconnect', async t => {
  const socket = handshakeSocket(t);
  const connecting = Inspector.connect('ws://127.0.0.1:1', 50);
  socket.dispatchEvent(new Event('open'));
  const inspector = await connecting;
  assertHandshakeClean(socket, true);
  const request = assert.rejects(inspector.send('Runtime.enable'), /Inspector disconnected/);
  socket.close();
  await request;
});

test('connected transport errors cancel requests and event waits before close', async () => {
  const socket = new FakeSocket();
  let closes = 0;
  socket.close = () => { closes++; };
  const inspector = new Inspector(socket);
  const request = assert.rejects(inspector.send('Runtime.evaluate', {}, 50), /Inspector transport error/);
  const event = assert.rejects(inspector.waitFor('Debugger.paused', 50), /Inspector transport error/);
  socket.dispatchEvent(new Event('error'));
  await Promise.all([request, event]);
  assert.equal(inspector.pending.size, 0);
  assert.equal(inspector.listeners.size, 0);
  socket.message({method: 'Debugger.paused', params: {late: true}});
  socket.dispatchEvent(new Event('error'));
  socket.dispatchEvent(new Event('close'));
  inspector.close();
  assert.equal(inspector.events.length, 0);
  assert.equal(closes, 1);
  await assert.rejects(inspector.send('Runtime.enable'), /Inspector disconnected/);
});

test('evaluation honors its own timeout and ignores a late reply on the next query', async () => {
  const socket = new FakeSocket();
  const inspector = new Inspector(socket);
  await assert.rejects(inspector.evaluate('true', undefined, 5), /Inspector timeout: Runtime.evaluate/);
  const next = inspector.evaluate('false', undefined, 500);
  socket.message({id: 1, result: {result: {value: true}}});
  socket.message({id: 2, result: {result: {value: false}}});
  assert.equal(await next, false);
  assert.equal(inspector.pending.size, 0);
  inspector.close();
});
