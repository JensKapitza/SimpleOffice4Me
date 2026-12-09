const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const test = require('node:test');
const {runInNewContext} = require('node:vm');

const src = readFileSync('static/js/v3_copy_notices.js', 'utf8');
const eventId = 'a'.repeat(64);
const row = {id: eventId, kind: 'job', at: '2026-11-27T17:00:00Z'};

function setup(initial = [], enableAudio = false) {
  const constructors = () => ({
    dataset: {}, textContent: '', items: [],
    append(...items) { this.items.push(...items); },
    querySelector(selector) {
      return selector === '[data-notice-read-label]'
        ? this.items.find(item => item?.dataset?.noticeReadLabel) || null
        : null;
    },
  });
  const list = {
    rows: [],
    get children() { return this.rows; },
    querySelectorAll() { return this.rows.filter(item => item.dataset.noticeId); },
    insertBefore(row, next) {
      this.rows = this.rows.filter(item => item !== row);
      const index = next ? this.rows.indexOf(next) : this.rows.length;
      this.rows.splice(index, 0, row);
      row.remove = () => { this.rows = this.rows.filter(item => item !== row); };
    },
  };
  for (const row of initial) list.insertBefore(row, null);
  const status = constructors();
  const readStatus = constructors();
  const feedStatus = constructors();
  const refreshButton = Object.assign(new EventTarget(), {hidden: true, disabled: true});
  const readButton = Object.assign(new EventTarget(), {hidden: true, disabled: true});
  const readToken = {value: 'synthetic-csrf-token'};
  const soundStatus = constructors();
  const soundButton = Object.assign(new EventTarget(), {
    attributes: {'aria-pressed': 'false'},
    setAttribute(key, value) { this.attributes[key] = value; },
  });
  const audioControls = {hidden: true};
  const sourceSelect = Object.assign(new EventTarget(), {value: 'peer'});
  const testSound = Object.assign(new EventTarget(), {disabled: true});
  const pane = {
    dataset: {endpoint: '/automation-v3/copy-notices', readEndpoint: '/automation-v3/copy-notices/read',
      readLabel: 'Read', unreadLabel: 'Unread', readOk: 'Visible notices marked as read.',
      readFailed: 'Could not mark notices as read.', readOffline: 'Reconnect to mark notices as read.',
      feedConnecting: 'Connecting', feedLive: 'Up to date', feedRetry: 'Retrying; list may be stale',
      feedOffline: 'Offline; list may be stale', feedStopped: 'Updates unavailable', jobLabel: 'Job complete', browserLabel: 'Document copied',
      peerLabel: 'Paired notice', emptyLabel: 'No notifications', newLabel: 'New notification',
      soundOnLabel: 'On', soundOffLabel: 'Off', soundUnavailableLabel: 'Unavailable', soundInterruptedLabel: 'Interrupted; turn sound back on.'},
    querySelector(sel) {
      return {'[data-copy-notice-list]': list, '[data-copy-notice-announcement]': status,
        '[data-copy-feed-status]': feedStatus, '[data-copy-refresh-button]': refreshButton,
        '[data-copy-read-button]': readButton, '[data-copy-read-status]': readStatus,
        '[data-copy-read-token]': readToken,
        '[data-copy-notice-audio]': audioControls, '[data-copy-notice-sound-source]': sourceSelect,
        '[data-copy-notice-test-sound]': testSound, '[data-copy-notice-sound]': soundButton, '[data-copy-notice-sound-status]': soundStatus}[sel];
    },
  };
  const document = Object.assign(new EventTarget(), {hidden: false, querySelector: () => pane, createElement: constructors});
  const window = new EventTarget();
  const sounds = [];
  let closed = 0;
  const contexts = [];
  if (enableAudio) {
    window.AudioContext = class extends EventTarget {
      constructor() { super(); contexts.push(this); }
      interrupt() {
        this.state = 'interrupted';
        this.dispatchEvent(new Event('statechange'));
      }
      currentTime = 0;
      destination = {};
      async resume() { this.state = 'running'; }
      async close() {
        this.state = 'closed';
        closed++;
        this.dispatchEvent(new Event('statechange'));
      }
      createGain() {
        return {gain: {setValueAtTime() {}, linearRampToValueAtTime() {}}, connect() {}, disconnect() {}};
      }
      createOscillator() {
        return {frequency: {}, connect() {}, disconnect() {}, start() { sounds.push(this.frequency.value); this.onended(); }, stop() {}};
      }
    };
  }
  const navigator = {onLine: true};
  const timers = new Map(), pending = [];
  let serial = 0, monotonic = 0;
  runInNewContext(src, {
    window, document, navigator, AbortController, performance: {now: () => monotonic},
    setTimeout(fn, delay) { timers.set(++serial, {fn, delay}); return serial; },
    clearTimeout(id) { timers.delete(id); },
    fetch(url, options) { return new Promise((resolve, reject) => pending.push({url, options, resolve, reject})); },
  });
  const tick = async (delay) => {
    const [id, task] = [...timers].find(([, t]) => t.delay === delay);
    timers.delete(id);
    return task.fn();
  };
  const start = delay => {
    const [id, task] = [...timers].find(([, t]) => t.delay === delay);
    timers.delete(id);
    return task.fn();
  };
  const answer = async (response, promise) => {
    pending.shift().resolve(response);
    await promise;
  };
  return {list, status, readStatus, readButton, feedStatus, refreshButton, timers, pending, document, window, navigator, tick, start, answer,
    sounds, contexts, soundButton, soundStatus, audioControls, sourceSelect, testSound, closeCount: () => closed,
    advance: ms => { monotonic += ms; }};
}

const good = (...notices) => ({ok: true, status: 200, json: async () => ({enabled: true, notices})});
const goodWithSeen = (notices, seen = []) => ({ok: true, status: 200, json: async () => ({enabled: true, notices, seen})});

test('accepted read receipt updates visible rows immediately and survives a failed next feed', async () => {
  const c = setup();
  await c.answer(goodWithSeen([row]), c.start(5000));
  const visible = c.list.rows[0];
  assert.equal(visible.dataset.noticeRead, '0');
  assert.equal(visible.querySelector('[data-notice-read-label]').textContent, 'Unread');
  assert.equal(c.readButton.disabled, false);

  c.navigator.onLine = false;
  c.window.dispatchEvent(new Event('offline'));
  assert.equal(c.readButton.disabled, true);
  assert.equal(c.readStatus.textContent, 'Reconnect to mark notices as read.');
  c.navigator.onLine = true;
  c.window.dispatchEvent(new Event('online'));
  assert.equal(c.readStatus.textContent, '');
  assert.equal(c.readButton.disabled, false);

  c.readButton.dispatchEvent(new Event('click'));
  await new Promise(setImmediate);
  const request = c.pending.shift();
  assert.equal(request.url, '/automation-v3/copy-notices/read');
  assert.equal(request.options.method, 'POST');
  assert.equal(request.options.headers['X-CSRF-Token'], 'synthetic-csrf-token');
  assert.deepEqual(JSON.parse(request.options.body), {ids: [eventId]});
  request.resolve({status: 204});
  await new Promise(setImmediate);

  assert.equal(visible.dataset.noticeRead, '1');
  assert.equal(visible.querySelector('[data-notice-read-label]').textContent, 'Read');
  assert.equal(c.readButton.disabled, true);
  assert.equal(c.readStatus.textContent, 'Visible notices marked as read.');

  const failedRefresh = c.start(0);
  await c.answer({ok: false, status: 503}, failedRefresh);
  assert.equal(visible.dataset.noticeRead, '1');
  assert.equal(c.readStatus.textContent, 'Visible notices marked as read.');
});

test('refresh renders a new job locally and announces it once without overlapping requests', async () => {
  const c = setup();
  const first = c.start(5000);
  const request = c.pending[0];
  assert.equal(request.url, '/automation-v3/copy-notices');
  assert.equal(request.options.cache, 'no-store');
  assert.equal(request.options.credentials, 'same-origin');
  c.document.dispatchEvent(new Event('visibilitychange'));
  await c.tick(0);
  assert.equal(c.pending.length, 1);
  await c.answer(good(row), first);
  assert.equal(c.list.rows[0].dataset.noticeId, eventId);
  assert.equal(c.list.rows[0].items[0], 'Job complete');
  assert.equal(c.status.textContent, 'New notification');
  const previous = c.list.rows;
  const second = c.start(5000);
  await c.answer(good(row), second);
  assert.equal(c.list.rows, previous);
});

test('a returning copy notice does not announce again, while a new one does', async () => {
  const c = setup();
  await c.answer(good(row), c.start(5000));
  assert.equal(c.status.textContent, 'New notification');
  await c.answer(good(), c.start(5000));
  assert.equal(c.status.textContent, '');
  await c.answer(good(row), c.start(5000));
  assert.equal(c.list.rows[0].dataset.noticeId, eventId);
  assert.equal(c.status.textContent, '');
  await c.answer(good({...row, id: 'b'.repeat(64)}, row), c.start(5000));
  assert.equal(c.status.textContent, 'New notification');
});

test('hidden tabs cancel, ignore late responses, and resume when visible', async () => {
  const c = setup();
  const first = c.start(5000);
  c.document.hidden = true;
  c.document.dispatchEvent(new Event('visibilitychange'));
  assert.equal(c.pending[0].options.signal.aborted, true);
  await c.answer(good(row), first);
  assert.equal(c.list.rows.length, 0);
  assert.equal(c.timers.size, 0);
  c.document.hidden = false;
  c.document.dispatchEvent(new Event('visibilitychange'));
  await c.answer(good(row), c.start(0));
  assert.equal(c.list.rows.length, 1);
});

test('temporary failure keeps the last notice; revoked access clears it and stops', async () => {
  const old = {dataset: {noticeId: eventId}};
  const c = setup([old]);
  await c.answer({ok: false, status: 503}, c.start(5000));
  assert.equal(c.list.rows[0], old);
  await c.answer({ok: false, status: 0, type: 'opaqueredirect'}, c.start(30000));
  assert.equal(c.list.rows[0].textContent, 'No notifications');
  assert.equal(c.timers.size, 0);
});

test('permission loss or disabled notices cancels a pending read without a late success message', async () => {
  for (const denied of [{ok: false, status: 403},
    {ok: true, status: 200, json: async () => ({enabled: false})}]) {
    const c = setup();
    await c.answer(good(row), c.start(5000));
    c.readButton.dispatchEvent(new Event('click'));
    const receipt = c.pending.shift();
    await c.answer(denied, c.start(5000));
    assert.equal(receipt.options.signal.aborted, true);
    assert.equal(c.readButton.hidden, true);
    assert.equal(c.readStatus.textContent, '');
    assert.equal(c.list.rows[0].textContent, 'No notifications');
    receipt.resolve({status: 204});
    await new Promise(setImmediate);
    assert.equal(c.readStatus.textContent, '');
    assert.equal(c.timers.size, 0);
  }
});

test('leaving the page cancels the read; after history restore only a new receipt updates it', async () => {
  const c = setup();
  await c.answer(good(row), c.start(5000));
  c.readButton.dispatchEvent(new Event('click'));
  const previous = c.pending.shift();
  c.window.dispatchEvent(new Event('pagehide'));
  assert.equal(previous.options.signal.aborted, true);
  assert.equal(c.timers.size, 0);
  c.window.dispatchEvent(Object.assign(new Event('pageshow'), {persisted: true}));
  await c.answer(good(row), c.start(0));
  assert.equal(c.readButton.disabled, false);
  c.readButton.dispatchEvent(new Event('click'));
  const current = c.pending.shift();
  previous.resolve({status: 204});
  await new Promise(setImmediate);
  assert.equal(c.readStatus.textContent, '');
  assert.equal(c.list.rows[0].dataset.noticeRead, '0');
  assert.equal(current.options.signal.aborted, false);
  assert.equal(c.readButton.disabled, true);
  current.resolve({status: 204});
  await new Promise(setImmediate);
  assert.equal(c.list.rows[0].dataset.noticeRead, '1');
  assert.equal(c.readStatus.textContent, 'Visible notices marked as read.');
});

test('stalled feed is aborted and retried with a backoff', async () => {
  const c = setup();
  const request = c.start(5000);
  await c.tick(10000);
  assert.equal(c.pending[0].options.signal.aborted, true);
  c.pending.shift().reject(new Error('Aborted'));
  await request;
  assert.equal([...c.timers.values()][0].delay, 30000);
});

test('disabling the capability clears the old list without trying again', async () => {
  const c = setup([{dataset: {noticeId: eventId}}]);
  await c.answer({ok: true, status: 200, json: async () => ({enabled: false, notices: []})}, c.start(5000));
  assert.equal(c.list.rows[0].textContent, 'No notifications');
  assert.equal(c.timers.size, 0);
});

const peer = (letter, time = new Date()) => ({id: letter.repeat(64), kind: 'peer', at: time.toISOString(), alert_for_ms: 20_000});

test('fresh paired notice sounds once after explicit opt-in and not for old or local results', async () => {
  const c = setup([], true);
  const old = peer('b', new Date(Date.now() - 60_000));
  await c.answer(good(old), c.start(5000));
  assert.deepEqual(c.sounds, []);
  c.soundButton.dispatchEvent(new Event('click'));
  await new Promise(setImmediate);
  assert.equal(c.soundButton.attributes['aria-pressed'], 'true');
  const recent = peer('c');
  await c.answer(good(recent, peer('d'), {...row, at: new Date().toISOString()}, old), c.start(5000));
  assert.deepEqual(c.sounds, [660]);
  await c.answer(good(recent, peer('d'), {...row, at: new Date().toISOString()}, old), c.start(5000));
  assert.deepEqual(c.sounds, [660]);
  await c.answer(good({...row, id: 'e'.repeat(64)}, peer('f', new Date(Date.now() - 30_000)), recent), c.start(5000));
  assert.deepEqual(c.sounds, [660]);
  c.soundButton.dispatchEvent(new Event('click'));
  assert.equal(c.closeCount(), 1);
  assert.equal(c.soundStatus.textContent, 'Off');
});

test('a fresh notice remains visible without a second tone after disappearing from the feed', async () => {
  const c = setup([], true);
  c.soundButton.dispatchEvent(new Event('click'));
  await new Promise(setImmediate);
  const recent = peer('c');
  await c.answer(good(recent), c.start(5000));
  assert.deepEqual(c.sounds, [660]);
  await c.answer(good(), c.start(5000));
  await c.answer(good(recent), c.start(5000));
  assert.equal(c.list.rows[0].dataset.noticeId, recent.id);
  assert.deepEqual(c.sounds, [660]);
  await c.answer(good(peer('d'), recent), c.start(5000));
  assert.deepEqual(c.sounds, [660, 660]);
});

test('switching tabs or revoking access closes audio and never plays catch-up automatically', async () => {
  const c = setup([], true);
  c.soundButton.dispatchEvent(new Event('click'));
  await new Promise(setImmediate);
  const pending = c.start(5000);
  c.document.hidden = true;
  c.document.dispatchEvent(new Event('visibilitychange'));
  assert.equal(c.closeCount(), 1);
  assert.equal(c.soundButton.attributes['aria-pressed'], 'false');
  await c.answer(good(peer('b')), pending);
  c.document.hidden = false;
  c.document.dispatchEvent(new Event('visibilitychange'));
  await c.answer(good(peer('c')), c.start(0));
  assert.deepEqual(c.sounds, []);
  c.soundButton.dispatchEvent(new Event('click'));
  await new Promise(setImmediate);
  await c.answer({ok: false, status: 403}, c.start(5000));
  assert.equal(c.closeCount(), 2);
  assert.equal(c.audioControls.hidden, true);
});

test('local and combined selection only sound for unread matching events after a fresh opt-in', async () => {
  const c = setup([], true);
  assert.equal(c.audioControls.hidden, false);
  c.sourceSelect.value = 'local';
  c.sourceSelect.dispatchEvent(new Event('change'));
  c.soundButton.dispatchEvent(new Event('click'));
  await new Promise(setImmediate);
  assert.equal(c.testSound.disabled, false);
  c.testSound.dispatchEvent(new Event('click'));
  const stale = {...row, at: new Date(Date.now() - 5000).toISOString()};
  await c.answer(good(stale, peer('b')), c.start(5000));
  assert.deepEqual(c.sounds, [660]); // the intentional test tone only
  const local = {...row, id: 'c'.repeat(64), at: new Date().toISOString()};
  await c.answer(good(stale, peer('b'), local), c.start(5000));
  assert.deepEqual(c.sounds, [660, 660]);
  c.sourceSelect.value = 'all';
  c.sourceSelect.dispatchEvent(new Event('change'));
  assert.equal(c.testSound.disabled, true);
  await c.answer(good(local, peer('d')), c.start(5000));
  assert.deepEqual(c.sounds, [660, 660]);
  c.soundButton.dispatchEvent(new Event('click'));
  await new Promise(setImmediate);
  await c.answer(good(local, peer('d'), peer('e')), c.start(5000));
  assert.deepEqual(c.sounds, [660, 660, 660]);
});

test('expired, legacy and slow paired notices remain visible but silent', async () => {
  const c = setup([], true);
  c.soundButton.dispatchEvent(new Event('click'));
  await new Promise(setImmediate);
  const legacy = {...peer('b'), alert_for_ms: undefined};
  const late = {...peer('c'), alert_for_ms: 1000};
  const first = c.start(5000);
  c.advance(900); // Not enough time remains to play the full tone.
  await c.answer(good(legacy, late), first);
  assert.deepEqual(c.list.rows.map(row => row.dataset.noticeId), [legacy.id, late.id]);
  assert.deepEqual(c.sounds, []);
  await c.answer(good(legacy, late, peer('d')), c.start(5000));
  assert.deepEqual(c.sounds, [660]);
});

test('the copy inbox reports stale data and lets the user recover without overlapping requests', async () => {
  const c = setup();
  assert.equal(c.feedStatus.textContent, 'Connecting');
  assert.equal(c.refreshButton.hidden, false);
  await c.answer(good(row), c.start(5000));
  assert.equal(c.feedStatus.textContent, 'Up to date');

  await c.answer({ok: false, status: 503}, c.start(5000));
  assert.equal(c.feedStatus.textContent, 'Retrying; list may be stale');
  assert.equal(c.list.rows[0].dataset.noticeId, eventId);
  c.refreshButton.dispatchEvent(new Event('click'));
  const recovery = c.start(0);
  assert.equal(c.refreshButton.disabled, true);
  c.refreshButton.dispatchEvent(new Event('click'));
  assert.equal(c.pending.length, 1);
  await c.answer(good(row), recovery);
  assert.equal(c.feedStatus.textContent, 'Up to date');
  assert.equal(c.refreshButton.disabled, false);
  assert.ok([...c.timers.values()].some(timer => timer.delay === 5000));
});

test('offline notices remain visible and polling resumes only when connected and visible', async () => {
  const initial = {dataset: {noticeId: eventId}};
  const c = setup([initial]);
  const waiting = c.start(5000);
  c.navigator.onLine = false;
  c.window.dispatchEvent(new Event('offline'));
  assert.equal(c.pending[0].options.signal.aborted, true);
  assert.equal(c.feedStatus.textContent, 'Offline; list may be stale');
  assert.equal(c.refreshButton.disabled, true);
  c.refreshButton.dispatchEvent(new Event('click'));
  await c.answer(good(), waiting);
  assert.equal(c.list.rows[0], initial);
  assert.equal(c.timers.size, 0);

  c.navigator.onLine = true;
  c.window.dispatchEvent(new Event('online'));
  assert.equal(c.feedStatus.textContent, 'Connecting');
  await c.answer({ok: false, status: 403}, c.start(0));
  assert.equal(c.feedStatus.textContent, 'Updates unavailable');
  assert.equal(c.refreshButton.hidden, true);
  c.refreshButton.dispatchEvent(new Event('click'));
  assert.equal(c.timers.size, 0);
});

test('new notices and read receipts preserve existing task rows; duplicate ids fail closed', async () => {
  const c = setup();
  await c.answer(good(row), c.start(5000));
  const existing = c.list.rows[0];
  const newer = {...row, id: 'b'.repeat(64)};
  await c.answer(goodWithSeen([newer, row], [eventId]), c.start(5000));
  assert.equal(c.list.rows[1], existing);
  assert.equal(existing.dataset.noticeRead, '1');
  assert.equal(existing.querySelector('[data-notice-read-label]').textContent, 'Read');
  await c.answer(good(newer, newer), c.start(5000));
  assert.equal(c.feedStatus.textContent, 'Retrying; list may be stale');
  assert.equal(c.list.rows[1], existing);
  await c.answer(good(newer), c.start(30000));
  assert.equal(c.list.rows.length, 1);
  assert.equal(c.list.rows[0].dataset.noticeId, newer.id);
});

test('audio interruption resets opt-in without stopping notices or replaying silent arrivals', async () => {
  const c = setup([], true);
  c.soundButton.dispatchEvent(new Event('click'));
  await new Promise(setImmediate);
  const original = c.contexts[0];
  original.interrupt();
  assert.equal(c.closeCount(), 1);
  assert.equal(c.soundButton.attributes['aria-pressed'], 'false');
  assert.equal(c.testSound.disabled, true);
  assert.equal(c.soundStatus.textContent, 'Interrupted; turn sound back on.');

  const missed = peer('b');
  await c.answer(good(missed), c.start(5000));
  assert.equal(c.list.rows[0].dataset.noticeId, missed.id);
  assert.deepEqual(c.sounds, []);
  c.soundButton.dispatchEvent(new Event('click'));
  await new Promise(setImmediate);
  original.dispatchEvent(new Event('statechange'));
  assert.equal(c.soundButton.attributes['aria-pressed'], 'true');
  await c.answer(good(missed), c.start(5000));
  assert.deepEqual(c.sounds, []);
  await c.answer(good(peer('c'), missed), c.start(5000));
  assert.deepEqual(c.sounds, [660]);
});
