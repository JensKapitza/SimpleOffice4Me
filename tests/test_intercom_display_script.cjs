const assert = require('node:assert/strict');
const vm = require('node:vm');
const {test} = require('node:test');
const source = require('node:fs').readFileSync(0, 'utf8');

function fixture() {
  const events = {}, timers = new Map(), revoked = [];
  let serial = 0, pending, requests = 0;
  const photo = {hidden: true, removeAttribute() { delete this.src; }};
  const status = {};
  const document = {hidden: false, getElementById: id => id === 'frame' ? photo : status,
    addEventListener: (name, callback) => { events[name] = callback; }};
  const context = vm.createContext({document, window: document, performance: {now: () => 0},
    AbortSignal, URL: {createObjectURL: () => `blob:${++serial}`, revokeObjectURL: url => revoked.push(url)},
    setTimeout: (callback, delay) => { const id = ++serial; timers.set(id, {callback, delay}); return id; },
    clearTimeout: id => timers.delete(id),
    fetch: () => { requests++; return new Promise(resolve => { pending = resolve; }); }});
  vm.runInContext(source, context);
  const flush = () => new Promise(resolve => setImmediate(resolve));
  return {photo, document, revoked, events, requests: () => requests, flush,
    async respond(lease, blob = async () => ({})) {
      pending({status: 200, headers: {get: () => lease}, blob}); await flush();
    },
    async poll() {
      const entry = [...timers].find(([, timer]) => timer.delay === 650);
      assert.ok(entry, 'poll scheduled'); timers.delete(entry[0]); entry[1].callback(); await flush();
    }};
}

test('invalid lease immediately removes the preceding image', async () => {
  const f = fixture(); await f.respond('1500'); assert.equal(f.photo.hidden, false);
  const previous = f.photo.src; await f.poll(); await f.respond('0');
  assert.equal(f.photo.hidden, true); assert.deepEqual(f.revoked, [previous]);
});

test('hide and show while decoding invalidates the pending frame', async () => {
  const f = fixture(); let finish;
  await f.respond('1500', () => new Promise(resolve => { finish = resolve; }));
  f.document.hidden = true; f.events.visibilitychange();
  f.document.hidden = false; f.events.visibilitychange();
  finish({}); await f.flush(); assert.equal(f.photo.hidden, true);
  await f.poll(); await f.respond('1500'); assert.equal(f.photo.hidden, false);
});

test('pagehide discards a pending response and suspends polling until pageshow', async () => {
  const f = fixture(); f.events.pagehide(); await f.respond('1500');
  assert.equal(f.photo.hidden, true); await f.poll(); assert.equal(f.requests(), 1);
  f.events.pageshow(); await f.poll(); assert.equal(f.requests(), 2);
  await f.respond('1500'); assert.equal(f.photo.hidden, false);
});
