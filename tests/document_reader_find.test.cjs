const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const script = fs.readFileSync(path.join(__dirname, '../static/js/document_reader.js'), 'utf8');

function reader({highlight = false, inspection = false, pageCount = 5, saved = '{"page":1}'} = {}) {
  const requests = [];
  const dom = {};
  const events = new Map();
  const fireWindow = (name, event = {}) => { for (const listener of events.get(name) || []) listener(event); };
  const timers = new Map();
  let timer = 0;
  const element = () => ({children: [], dataset: {}, style: {}, value: '',
    setAttribute(name, val) { this[name] = val; }, classList: {add() {}, remove() {}}, append(...items) { this.children.push(...items); },
    replaceChildren() { this.children = []; }, focus() { dom.activeElement = this; }, addEventListener(name, fn) { this[name] = fn; }});
  const parts = Object.fromEntries(['query', 'start', 'next', 'status', 'results'].map(name => [name, element()]));
  if (highlight) {
    parts.preview = element();
    parts['preview-status'] = element();
    parts.preview.dataset = {button: 'Highlight', close: 'Close preview', loading: 'loading', unavailable: 'unavailable'};
  }
  const form = element(), frame = element();
  form.action = '/find';
  form.dataset = {pageLabel: 'Page', failed: 'failed', searching: 'searching', rangeLabel: 'range', hitsLabel: 'hits'};
  form.querySelector = selector => parts[selector.slice(18, -1)];
  if (inspection) parts.query.value = 'word';
  const root = {dataset: {format: 'pdf', documentVersion: 'v1', savedLocator: saved,
    documentSearchEntry: inspection ? 'true' : '', progressApi: '/progress',
    pageCount: String(pageCount), pdfUrl: '/book.pdf'}, querySelectorAll: () => [], dispatchEvent() {},
    querySelector: selector => ({'[data-reader-find]': form, '[data-reader-pdf-frame]': frame})[selector] || null};
  vm.runInNewContext(script, {
    document: Object.assign(dom, {getElementById: () => root, querySelector: () => null, createElement: element,
      createTextNode: value => ({textContent: value})}),
    window: {navigator: {}, location: new URL('http://localhost/reader'), addEventListener(name, fn) { if (!events.has(name)) events.set(name, []); events.get(name).push(fn); }},
    URL, Headers, setTimeout(fn) { const id = ++timer; timers.set(id, fn); return id; },
    clearTimeout(id) { timers.delete(id); }, CustomEvent: class {},
    fetch: (url, options) => new Promise(resolve => requests.push({url, data: JSON.parse(options.body), resolve})),
  });
  return {parts, frame, requests, dom, timers, fireWindow, start() {
    parts.query.value = 'word';
    form.submit({preventDefault() {}});
  }, async reply(index, body, status = 200) {
    requests[index].resolve(new Response(JSON.stringify(body), {status}));
    await new Promise(resolve => setImmediate(resolve));
  }};
}

const hit = page => ({page, before: '', match: 'word', after: ''});
const first = {first_page: 1, last_page: 3, total_pages: 5, next_page: 4, has_text: true, hits: [hit(2)]};
const second = {first_page: 4, last_page: 5, total_pages: 5, next_page: null, has_text: true, hits: [hit(4)]};

for (const [label, change] of [
  ['wrong start', {first_page: 2}],
  ['non-advancing cursor', {next_page: 1}],
  ['out-of-window hit', {hits: [hit(5)]}],
  ['duplicate page', {hits: [hit(2), hit(2)]}],
  ['partial invalid hit list', {hits: [hit(2), null]}],
  ['non-string excerpt', {hits: [{...hit(2), before: {}}]}],
  ['inconsistent text flag', {has_text: false}],
  ['missing hits', {hits: undefined}],
]) {
  test('invalid search window is not displayed: ' + label, async () => {
    const r = reader();
    r.start();
    await r.reply(0, {...first, ...change});
    assert.equal(r.parts.status.textContent, 'failed');
    assert.equal(r.parts.results.children.length, 0);
    assert.equal(r.parts.next.hidden, true);
    assert.equal(new URL(r.frame.src).hash, '#page=1');
    r.parts.next.click();
    assert.equal(r.requests.length, 1);
  });
}

test('invalid continuation keeps earlier hits and the same retry cursor', async () => {
  const r = reader();
  r.start();
  await r.reply(0, first);
  assert.equal(new URL(r.frame.src).hash, '#page=2');
  r.parts.next.click();
  await r.reply(1, {...second, hits: [hit(4), null]});
  assert.equal(r.parts.status.textContent, 'failed');
  assert.equal(r.parts.results.children.length, 1);
  assert.equal(r.parts.next.hidden, false);
  r.parts.next.click();
  assert.equal(r.requests[2].data.start_page, 4);
  await r.reply(2, second);
  assert.equal(r.parts.results.children.length, 2);
  assert.equal(r.parts.next.hidden, true);
  assert.equal(new URL(r.frame.src).hash, '#page=2');
});


test('only an explicit highlight click requests a preview and stale results cannot replace it', async () => {
  const r = reader({highlight:true});
  r.start();
  await r.reply(0, {...first, hits:[hit(2),hit(3)]});
  assert.equal(r.requests.length,1);
  const links = r.parts.results.children.map(li => li.children[2]);
  links[0].click();
  links[1].focus();
  links[1].click();
  assert.equal(r.requests[1].data.highlight_page,2);
  assert.equal(r.requests[2].data.start_page,3);
  assert.equal(r.requests[2].data.highlight_preview,true);
  const geometry = {boxes:[[.1,.2,.3,.4]]};
  const response = page => ({...first, first_page:page,
    hits:[{...hit(page), geometry, preview_png:'iVBORw0KGgoAAAAA'}]});
  await r.reply(2,response(3));
  assert.equal(r.parts.preview.hidden,false);
  assert.equal(r.parts.preview.children[0].textContent,'Page 3');
  assert.equal(r.parts.results.children[1].children.at(-1), r.parts.preview);
  assert.equal(r.dom.activeElement, r.parts.preview.children[0]);
  assert.match(r.parts.preview.children[2].children[0].src,/^data:image\/png;base64,/);
  assert.equal(r.parts.preview.children[2].children[1].style.left,'10%');
  await r.reply(1,response(2));
  assert.equal(r.parts.preview.children[0].textContent,'Page 3');
  r.parts.preview.children[0].keydown({key:'Escape', preventDefault() {}});
  assert.equal(r.dom.activeElement, links[1]);
  assert.equal(r.parts.preview.hidden,true);
  links[1].click();
  r.parts.query.focus();
  r.parts.query.input();
  await r.reply(3,response(3));
  assert.equal(r.dom.activeElement, r.parts.query);
  assert.equal(r.parts.preview.hidden,true);
  assert.equal(r.parts.preview.children.length,0);
});


test('visible close button dismisses the highlight without another request and restores focus', async () => {
  const r = reader({highlight: true});
  r.start();
  await r.reply(0, first);
  const trigger = r.parts.results.children[0].children[2];
  const response = {...first, first_page: 2, hits: [{...hit(2),
    geometry: {boxes: [[.1, .2, .3, .4]]}, preview_png: 'iVBORw0KGgoAAAAA'}]};
  trigger.focus();
  trigger.click();
  await r.reply(1, response);
  const close = r.parts.preview.children[1];
  assert.equal(close.type, 'button');
  assert.equal(close.textContent, 'Close preview');
  assert.equal(close.style.minHeight, '44px');
  close.focus();
  close.click();
  assert.equal(r.parts.preview.hidden, true);
  assert.equal(r.parts.preview.children.length, 0);
  assert.equal(r.parts['preview-status'].textContent, '');
  assert.equal(r.dom.activeElement, trigger);
  assert.equal(r.requests.length, 2);
  trigger.click();
  await r.reply(2, response);
  const reopened = r.parts.preview.children[1];
  reopened.focus();
  reopened.keydown({key: 'Tab', preventDefault() { assert.fail('Tab must not be intercepted'); }});
  assert.equal(r.parts.preview.hidden, false);
  reopened.keydown({key: 'Escape', preventDefault() {}});
  assert.equal(r.parts.preview.hidden, true);
  assert.equal(r.dom.activeElement, trigger);
});


const complete = (window, hits = window.hits) => ({...window, hits, all_pages_have_text: true});
const pageHash = r => new URL(r.frame.src).hash;

test('global search waits for the last text window, preserves position and marks the only hit', async () => {
  const r = reader({inspection: true, highlight: true});
  r.parts.query.focus();
  assert.equal(pageHash(r), '#page=1');
  assert.equal(r.requests[0].url, '/find');
  assert.equal(r.requests[0].data.query, 'word');
  await r.reply(0, complete(first));
  assert.equal(pageHash(r), '#page=1');
  assert.equal(r.requests[1].data.start_page, 4);
  await r.reply(1, complete(second, []));
  assert.equal(pageHash(r), '#page=2');
  assert.equal(r.requests[2].data.highlight_page, 2);
  assert.equal(r.requests[2].data.document_version, 'v1');
  await r.reply(2, {...first, first_page: 2, hits: [{...hit(2),
    geometry: {boxes: [[.1, .2, .3, .4]]}, preview_png: 'iVBORw0KGgoAAAAA'}]});
  assert.equal(r.parts.preview.hidden, false);
  assert.equal(r.dom.activeElement, r.parts.query);
  assert.equal(r.parts.results.children[0].children[1].children[1].textContent, 'word');
  assert.equal(r.timers.size, 0);
});

test('a later match gives a page choice, never the first hit or a progress write', async () => {
  const r = reader({inspection: true});
  await r.reply(0, complete(first));
  await r.reply(1, complete(second));
  assert.deepEqual(r.parts.results.children.map(li => li.children[0].textContent), ['Page 2', 'Page 4']);
  assert.equal(pageHash(r), '#page=1');
  r.parts.results.children[1].children[0].click();
  assert.equal(pageHash(r), '#page=4');
  assert.equal(r.timers.size, 0);
});

for (const [label, body, status] of [
  ['some pages have no native text', {...complete(second, []), all_pages_have_text: false}, 200],
  ['mismatched total', {...complete(second, []), total_pages: 4}, 200],
  ['changed source', {error: 'document_changed'}, 409],
  ['revoked access', {error: 'document_unavailable'}, 404],
]) {
  test('global search never guesses when ' + label, async () => {
    const r = reader({inspection: true, saved: '{}'});
    await r.reply(0, complete(first));
    await r.reply(1, body, status);
    assert.equal(pageHash(r), '#page=1');
    assert.equal(r.timers.size, 0);
    if (status !== 200) assert.equal(r.parts.results.children.length, 0);
  });
}

test('global search caps automatic windows and does not jump until remaining pages are checked', async () => {
  const r = reader({inspection: true, pageCount: 6});
  const reply = (page, hits) => r.reply(page - 1, {
    first_page: page, last_page: page, total_pages: 6, next_page: page < 6 ? page + 1 : null,
    has_text: true, all_pages_have_text: true, hits,
  });
  for (let i = 1; i <= 4; i++) await reply(i, i === 3 ? [hit(3)] : []);
  assert.equal(r.requests.length, 4);
  assert.equal(pageHash(r), '#page=1');
  assert.equal(r.parts.next.hidden, false);
  r.parts.next.click();
  await reply(5, []);
  await reply(6, []);
  assert.equal(pageHash(r), '#page=3');
  assert.equal(r.timers.size, 0);
});

test('editing the visible query cancels the pending automatic jump', async () => {
  const r = reader({inspection: true});
  await r.reply(0, complete(first));
  r.parts.query.value = 'other';
  r.parts.query.input();
  await r.reply(1, complete(second, []));
  assert.equal(pageHash(r), '#page=1');
  assert.equal(r.parts.results.children.length, 0);
});

test('choosing a hit cancels later automatic preview while keeping transient navigation', async () => {
  const r = reader({inspection: true, highlight: true});
  await r.reply(0, complete(first));
  r.parts.results.children[0].children[0].click();
  assert.equal(pageHash(r), '#page=2');
  await r.reply(1, complete(second, []));
  assert.equal(r.requests.length, 2);
  assert.equal(r.timers.size, 0);
});

test('inspection retries failed continuation only on explicit request', async () => {
  const r = reader({inspection: true});
  await r.reply(0, complete(first));
  await r.reply(1, {error: 'temporary'}, 503);
  assert.equal(pageHash(r), '#page=1');
  assert.equal(r.parts.results.children.length, 1);
  assert.equal(r.parts.next.hidden, false);
  assert.equal(r.parts.next.disabled, false);
  assert.equal(r.requests.length, 2);
  r.parts.next.click();
  assert.equal(r.requests[2].data.start_page, 4);
  await r.reply(2, complete(second, []));
  assert.equal(pageHash(r), '#page=2');
  assert.equal(r.parts.results.children.length, 1);
  assert.equal(r.timers.size, 0);
});

test('leaving inspection invalidates pending result, and bfcache return needs explicit Find', async () => {
  const r = reader({inspection: true, highlight: true});
  await r.reply(0, complete(first));
  r.fireWindow('pagehide');
  await r.reply(1, complete(second, []));
  assert.equal(pageHash(r), '#page=1');
  assert.equal(r.parts.results.children.length, 0);
  assert.equal(r.parts.preview.hidden, true);
  assert.equal(r.requests.length, 2);
  assert.equal(r.timers.size, 0);
  assert.equal(r.parts.start.disabled, false);
  assert.equal(r.parts.next.hidden, true);
  r.fireWindow('pageshow', {persisted: true});
  assert.equal(r.requests.length, 2);
  r.start();
  assert.equal(r.requests.length, 3);
  assert.equal(r.requests[2].data.start_page, 1);
  await r.reply(2, complete(first));
  assert.equal(r.requests[3].data.start_page, 4);
  await r.reply(3, complete(second, []));
  assert.equal(pageHash(r), '#page=2');
  assert.equal(r.requests[4].data.highlight_page, 2);
  await r.reply(4, {...first, first_page:2, hits:[{...hit(2), geometry:{boxes:[[.1,.2,.3,.4]]}, preview_png:'iVBORw0KGgoAAAAA'}]});
  assert.equal(r.parts.preview.hidden, false);
  assert.equal(r.timers.size, 0);
});

test('explicit preview suppresses automatic second preview, then leaving ignores late highlight', async () => {
  const r = reader({inspection:true, highlight:true});
  await r.reply(0, complete(first));
  r.parts.results.children[0].children[2].click();
  assert.equal(r.requests[2].data.highlight_page, 2);
  await r.reply(1, complete(second, []));
  assert.equal(r.requests.length, 3);
  assert.equal(pageHash(r), '#page=1');
  r.fireWindow('pagehide');
  await r.reply(2, {...first, first_page:2, hits:[{...hit(2), geometry:{boxes:[[.1,.2,.3,.4]]}, preview_png:'iVBORw0KGgoAAAAA'}]});
  assert.equal(r.parts.preview.hidden, true);
  assert.equal(r.timers.size, 0);
});
