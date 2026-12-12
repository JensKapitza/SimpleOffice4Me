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
