const {readFileSync} = require('node:fs');
const {runInNewContext} = require('node:vm');
const assert = require('node:assert/strict');
const test = require('node:test');
const src = readFileSync('static/service-worker.js', 'utf8');

function worker({online = false, missing = false} = {}) {
  const events = {}, network = [], matched = [];
  runInNewContext(src, {URL, Response: {error: () => 'error'},
    self: {location: {origin: 'https://simpleoffice.test'}, addEventListener(name, fn) { events[name] = fn; }},
    caches: {async match(path) {
      matched.push(path);
      return missing && path.endsWith('offline-clock.html') ? undefined : path;
    }},
    async fetch(request) { network.push(request); if (!online) throw new Error('offline'); return 'server'; }
  });
  const navigate = (path, method = 'GET') => {
    let result;
    events.fetch({request: {url: 'https://simpleoffice.test'+path, method, mode: 'navigate', headers: new Map()},
      respondWith(value) { result = value; }});
    return result;
  };
  return {navigate, network, matched};
}
test('only focused clock GET uses a clock-specific offline notice', async () => {
  const w = worker();
  assert.equal(await w.navigate('/personnel?pwa=clock'), '/static/offline-clock.html');
  assert.equal(await w.navigate('/personnel?pwa=clock&pwa=other'), '/static/offline.html');
  assert.equal(await w.navigate('/personnel'), '/static/offline.html');
  assert.equal(await w.navigate('/documents'), '/static/offline.html');
  assert.equal(w.navigate('/personnel/punch/clock_in?pwa=clock', 'POST'), undefined);
  assert.equal(w.network.length, 4);
  const html = readFileSync('static/offline-clock.html', 'utf8');
  assert.match(html, /bestätigt keine Buchung/);
  assert.match(html, /zuerst die letzte Buchung/);
  assert.match(html, /<p lang="en">.*does not confirm a clock entry/);
  assert.match(html, /<span lang="en">Try again<\/span>/);
  assert.doesNotMatch(html, /<form|\/personnel\/punch\//);
});
test('online navigation and missing fallback preserve existing behavior', async () => {
  const online = worker({online: true});
  assert.equal(await online.navigate('/personnel?pwa=clock'), 'server');
  assert.deepEqual(online.matched, []);
  const missing = worker({missing: true});
  assert.equal(await missing.navigate('/personnel?pwa=clock'), '/static/offline.html');
});
test('a failed clock shell install keeps the previous cache; activation only purges obsolete shells', async () => {
  const events = {}, names = new Set(['simpleoffice-shell-v3', 'unrelated-cache']);
  const loaded = [];
  let fail = true, claims = 0;
  runInNewContext(src, {
    Request: class { constructor(url) { this.url = url; } },
    self: {
      addEventListener(name, fn) { events[name] = fn; },
      registration: {}, clients: { async claim() { claims++; } }
    },
    caches: {
      async open(name) { names.add(name); return { async add(request) {
        loaded.push(request.url);
        if (fail && request.url === '/static/offline-clock.html') throw new Error('incomplete shell');
      }}; },
      async keys() { return [...names]; },
      async delete(name) { names.delete(name); }
    }
  });
  const fire = name => {
    let pending;
    events[name]({waitUntil(work) { pending = work; }});
    return pending;
  };
  await assert.rejects(fire('install'), /incomplete shell/);
  assert(names.has('simpleoffice-shell-v3'));
  assert.equal(claims, 0);
  assert(loaded.every(path => path.startsWith('/static/')));
  fail = false;
  await fire('install');
  assert(names.has('simpleoffice-shell-v3'));
  assert.equal(claims, 0);
  await fire('activate');
  assert.deepEqual([...names].sort(), ['simpleoffice-shell-v4', 'unrelated-cache']);
  assert.equal(claims, 1);
});
