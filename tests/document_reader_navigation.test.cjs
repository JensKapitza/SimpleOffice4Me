const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const script = fs.readFileSync(path.join(__dirname, '../static/js/document_reader.js'), 'utf8');

class Element {
  constructor(dataset = {}) {
    this.dataset = dataset;
    this.listeners = new Map();
    this.classes = new Set(['d-none']);
    this.classList = this.classes;
    this.classList.remove = name => this.classes.delete(name);
    this.style = {};
    this.offsetTop = 400;
    this.value = '';
    this.innerHTML = '';
    this.children = [];
  }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = [...nodes]; }
  addEventListener(name, fn) { this.listeners.set(name, fn); }
  fire(name = 'click', event) { return this.listeners.get(name)?.(event); }
  dispatchEvent(event) { this.fire(event.type, event); }
}

function reader(saved = {}, {stale = false, format = 'epub', find = false, android = false, bridge, inspection = false} = {}) {
  const root = new Element({format, documentVersion: 'version-1',
    documentSearchEntry: inspection ? 'true' : '', savedLocator: JSON.stringify(saved), epubUrl: '/chapters', progressApi: '/progress',
    annotationApi: '/notes', pdfUrl: '/book.pdf', pageCount: '5'});
  const names = ['status', 'position', 'error', 'epub-body', 'pdf-frame', 'native-pdf', 'pdf-image', 'prev', 'next', 'note', 'note-kind', 'note-status', 'add-note', 'font-plus', 'font-minus'];
  if (stale) names.push('stale-progress', 'save-new-progress', 'save-new-status');
  const elements = Object.fromEntries(names.map(name => [name, new Element()]));
  elements['pdf-image'].decode = arguments[1]?.decode || (async () => {});
  if (stale) elements['save-new-progress'].disabled = true;
  const search = {};
  const findRequests = [];
  if (find) {
    for (const name of ['query', 'start', 'next', 'status', 'results']) search[name] = new Element();
    elements.find = new Element({pageLabel: 'Seite', rangeLabel: 'Durchsucht:',
      hitsLabel: 'Trefferseiten:', noText: 'Kein Text', failed: 'Fehler'});
    elements.find.action = '/find';
    elements.find.querySelector = selector => search[selector.slice(18, -1)] || null;
  }
  const chapters = ['a', 'b', 'c'].map((id, index) => new Element({
    readerChapter: String(index), readerChapterId: id,
  }));
  const listedIndexes = arguments[1]?.listedIndexes ?? [0, 1, 2];
  root.dataset.chapterCount = String(chapters.length);
  root.querySelector = selector => elements[selector.slice(13, -1)] || null;
  root.querySelectorAll = selector => selector === '[data-reader-chapter]' ? listedIndexes.map(i => chapters[i]) : [];
  const gets = [];
  const writes = [];
  const timers = new Map();
  const frames = [];
  const scrolls = [];
  const progressReplies = [];
  const noteReplies = [];
  let serial = 0;
  const tick = () => new Promise(resolve => setImmediate(resolve));
  const response = (body, ok = true) => ({ok, status: ok ? 200 : 503,
    json: async () => { if (body instanceof Error) throw body; return body; }});
  const fetch = (url, options) => {
    if (url === '/find') {
      return new Promise(resolve => findRequests.push({data: JSON.parse(options.body), resolve}));
    }
    if (options.method === 'POST') {
      writes.push({url, data: JSON.parse(options.body)});
      const next = url === '/progress' ? progressReplies.shift() : url === '/notes' ? noteReplies.shift() : undefined;
      if (next?.defer) return next.defer.then(() => response(next.body, next.ok));
      return Promise.resolve(next ? response(next.body, next.ok) : response({document_version: 'version-1', stale: false, ...(url === '/notes' ? {annotation_id: 'note-1'} : {})}));
    }
    return new Promise(resolve => gets.push({url, resolve}));
  };
  const win = new Element();
  const windowListeners = new Map();
  win.addEventListener = (name, fn) => { if (!windowListeners.has(name)) windowListeners.set(name, []); windowListeners.get(name).push(fn); };
  win.fire = (name, event = {}) => { let result; for (const listener of windowListeners.get(name) || []) result = listener(event); return result; };
  win.location = new URL('http://localhost/reader/book');
  win.scrollTo = opts => scrolls.push(opts.top);
  win.navigator = {userAgent: android ? 'Mobile SimpleOffice4Me-Android/1.0' : 'Desktop'};
  win.innerWidth = 400;
  win.devicePixelRatio = 2;
  win.SimpleOfficePdf = bridge;
  vm.runInNewContext(script, {
    document: {getElementById: id => id === 'reader-root' ? root : null, querySelector: () => null,
      createElement: name => Object.assign(new Element(), {tagName: name}),
      createTextNode: value => ({textContent: value})},
    window: win, Headers, URL, fetch, requestAnimationFrame: fn => frames.push(fn),
    setTimeout: (fn, delay) => { timers.set(++serial, {fn, delay}); return serial; },
    clearTimeout: id => timers.delete(id),
    CustomEvent: class {
      constructor(type, {detail} = {}) { this.type = type; this.detail = detail; }
    },
  });
  return {
    elements, chapters, gets, writes, frames, scrolls, win, progressReplies, noteReplies, search, findRequests, tick, response,
    async finish(index, id, ok = true) {
      const data = ok ? {id, html: '<p>' + id + '</p>'} : {error: id};
      gets[index].resolve(response(data, ok));
      await tick();
    },
    async runTimers(delay) {
      for (const [id, entry] of [...timers]) {
        if (entry.delay !== delay || !timers.has(id)) continue;
        timers.delete(id);
        await entry.fn();
      }
    },
  };
}

const locator = (chapter, chapter_index, offset = 0) =>
  ({chapter, chapter_index, anchor: '', cfi: '', offset});

test('rapid Next actions still request both chapters; the late result cannot replace the visible or saved chapter', async () => {
  const r = reader();
  await r.finish(0, 'a');
  r.win.scrollY = 570;
  r.win.fire('scroll');
  r.elements.next.fire();
  r.elements.next.fire();
  assert.deepEqual(r.gets.map(g => g.url), ['/chapters/0', '/chapters/1', '/chapters/2']);
  await r.finish(2, 'c');
  await r.finish(1, 'b');
  await r.runTimers(250);
  await r.runTimers(350);
  assert.equal(r.elements['epub-body'].innerHTML, '<p>c</p>');
  assert.equal(r.elements.position.value, '3');
  assert.equal(r.elements.status.textContent, 'Kapitel 3 / 3 · 100%');
  assert.deepEqual(r.writes, [{url: '/progress', data: {
    locator: locator('c', 2), percent: 100, document_version: 'version-1',
  }}]);
});

test('annotations and debounced progress use the displayed chapter during a pending request', async () => {
  const r = reader();
  assert.equal(r.elements['add-note'].disabled, true);
  r.win.fire('scroll');
  await r.runTimers(250);
  await r.runTimers(350);
  assert.deepEqual(r.writes, []);
  await r.finish(0, 'a');
  assert.equal(r.elements['add-note'].disabled, false);
  r.elements.next.fire();
  r.elements.note.value = 'visible chapter';
  await r.elements['add-note'].fire();
  await r.runTimers(350);
  assert.equal(r.writes.length, 2);
  assert.deepEqual(r.writes.map(x => [x.url, x.data.locator]), [
    ['/notes', locator('a', 0)],
    ['/progress', locator('a', 0)],
  ]);
});

test('old errors stay hidden; the latest failed selection returns controls to the displayed chapter', async () => {
  const r = reader();
  await r.finish(0, 'a');
  r.chapters[1].fire();
  r.chapters[2].fire();
  await r.finish(2, 'c');
  await r.finish(1, 'old failure', false);
  assert.equal(r.elements.error.classes.has('d-none'), true);
  r.elements.position.value = '1';
  r.elements.position.fire('change');
  await r.finish(3, 'latest failure', false);
  assert.equal(r.elements.error.textContent, 'latest failure');
  assert.equal(r.elements['epub-body'].innerHTML, '<p>c</p>');
  assert.equal(r.elements.position.value, '3');
  r.elements.prev.fire();
  assert.equal(r.gets[4].url, '/chapters/1');
  await r.finish(4, 'b');
  assert.equal(r.elements.error.classes.has('d-none'), true);
});

test('partial publisher tables of contents do not change the reading order or completed percentage', async () => {
  const r = reader({}, {listedIndexes: [0]});
  await r.finish(0, 'a');
  assert.equal(r.elements.status.textContent, 'Kapitel 1 / 3 · 33%');
  r.elements.next.fire();
  await r.finish(1, 'b');
  assert.equal(r.elements.status.textContent, 'Kapitel 2 / 3 · 67%');
  r.elements.next.fire();
  await r.finish(2, 'c');
  await r.runTimers(350);
  assert.equal(r.elements.status.textContent, 'Kapitel 3 / 3 · 100%');
  assert.deepEqual(r.gets.map(g => g.url), ['/chapters/0', '/chapters/1', '/chapters/2']);
  assert.deepEqual(r.writes[0].data.locator, locator('c', 2));

  const s = reader({chapter: 'b', chapter_index: 1, offset: 75}, {listedIndexes: [2]});
  assert.equal(s.gets[0].url, '/chapters/1');
  await s.finish(0, 'b');
  s.frames.shift()();
  assert.deepEqual(s.scrolls, [475]);
  s.chapters[2].fire();
  assert.equal(s.gets[1].url, '/chapters/2');
});

test('saved stable chapter ID restores its offset even after an index change; a stale frame cannot scroll a newer view', async () => {
  const r = reader({chapter: 'b', chapter_index: 0, offset: 75});
  assert.equal(r.gets[0].url, '/chapters/1');
  await r.finish(0, 'b');
  r.frames.shift()();
  assert.deepEqual(r.scrolls, [475]);
  const s = reader({chapter: 'a', chapter_index: 0, offset: 80});
  await s.finish(0, 'a');
  s.elements.next.fire();
  await s.finish(1, 'b');
  s.frames.shift()();
  assert.deepEqual(s.scrolls, [400]);
  assert.equal(s.elements.position.value, '2');
});

test('initial failed resume does not jump back to the stale saved chapter index', async () => {
  const r = reader({chapter: 'b', chapter_index: 0, offset: 75});
  await r.finish(0, 'unavailable', false);
  assert.equal(r.elements.position.value, '2');
  assert.equal(r.elements['add-note'].disabled, true);
  r.elements.next.fire();
  assert.equal(r.gets[1].url, '/chapters/2');
  await r.finish(1, 'c');
  assert.equal(r.elements['epub-body'].innerHTML, '<p>c</p>');
});

test('opening or browsing a replaced EPUB does not replace the old position without consent', async () => {
  const r = reader({}, {stale: true});
  await r.finish(0, 'a');
  r.elements.next.fire();
  await r.finish(1, 'b');
  r.win.scrollY = 487;
  r.win.fire('scroll');
  await r.runTimers(250);
  await r.runTimers(350);
  assert.deepEqual(r.writes, []);
  assert.equal(r.elements.position.value, '2');
  assert.equal(r.elements['stale-progress'].hidden, undefined);
  await r.elements['save-new-progress'].fire();
  await r.runTimers(350);
  assert.equal(r.elements['stale-progress'].hidden, true);
  assert.deepEqual(r.writes.map(x => x.data.locator), [locator('b', 1, 87)]);
  r.elements.next.fire();
  await r.finish(2, 'c');
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(x => x.data.locator), [locator('b', 1, 87), locator('c', 2)]);
});

test('replaced PDF navigation remains usable and writes only after explicit acceptance', async () => {
  const r = reader({}, {stale: true, format: 'pdf'});
  await r.runTimers(350);
  r.elements.next.fire();
  await r.runTimers(350);
  assert.equal(new URL(r.elements['pdf-frame'].src).hash, '#page=2');
  assert.deepEqual(r.writes, []);
  await r.elements['save-new-progress'].fire();
  await r.runTimers(350);
  assert.deepEqual(r.writes, [{url: '/progress', data: {
    locator: {page: 2}, percent: 40, document_version: 'version-1',
  }}]);
  r.elements.next.fire();
  await r.runTimers(350);
  assert.equal(r.writes[1].data.locator.page, 3);
});

test('a failed first EPUB chapter has not enabled starting a new saved position', async () => {
  const r = reader({}, {stale: true});
  await r.finish(0, 'missing', false);
  assert.equal(r.elements['save-new-progress'].disabled, true);
  await r.elements['save-new-progress'].fire();
  await r.runTimers(350);
  assert.deepEqual(r.writes, []);
});

test('an unconfirmed write keeps the warning and does not enable autosave', async () => {
  const r = reader({}, {stale: true, format: 'pdf'});
  r.progressReplies.push({ok: false, body: {error: 'Das Dokument wurde geändert.'}}, {ok: true, body: {}});
  await r.elements['save-new-progress'].fire();
  assert.match(r.elements['save-new-status'].textContent, /Dokument wurde geändert/);
  assert.equal(r.elements['stale-progress'].hidden, undefined);
  r.elements.next.fire();
  await r.runTimers(350);
  assert.equal(r.writes.length, 1);
  await r.elements['save-new-progress'].fire();
  assert.match(r.elements['save-new-status'].textContent, /nicht bestätigt/);
  assert.equal(r.elements['stale-progress'].hidden, undefined);
  r.elements.next.fire();
  await r.runTimers(350);
  assert.equal(r.writes.length, 2);
  await r.elements['save-new-progress'].fire();
  assert.equal(r.writes[2].data.locator.page, 3);
  assert.equal(r.elements['stale-progress'].hidden, true);
});

test('the acknowledged position is snapshotted before later navigation resumes autosave', async () => {
  const r = reader({}, {stale: true, format: 'pdf'});
  let complete;
  const defer = new Promise(resolve => { complete = resolve; });
  r.progressReplies.push({defer, ok: true, body: {document_version: 'version-1', stale: false}});
  const save = r.elements['save-new-progress'].fire();
  r.elements.next.fire();
  await r.elements['save-new-progress'].fire();
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(x => x.data.locator.page), [1]);
  complete();
  await save;
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(x => x.data.locator.page), [1, 2]);
});

test('PDF search opens the matching page, marks text safely and jumps to another hit', async () => {
  const r = reader({}, {format: 'pdf', find: true});
  r.search.query.value = 'literal';
  r.elements.find.fire('submit', {preventDefault() {}});
  assert.deepEqual(r.findRequests[0].data, {query: 'literal', start_page: 1, document_version: 'version-1'});
  r.findRequests[0].resolve(r.response({first_page: 1, last_page: 5, total_pages: 5, next_page: null, has_text: true,
    hits: [{page: 2, before: '<img src=x>', match: 'literal', after: '&'}, {page: 4, before: '', match: 'Literal', after: ''}]}));
  await r.tick();
  assert.equal(new URL(r.elements['pdf-frame'].src).hash, '#page=2');
  const [first, second] = r.search.results.children;
  assert.equal(first.children[1].children[0].textContent, '<img src=x>');
  assert.equal(first.children[1].children[1].tagName, 'mark');
  assert.equal(first.children[1].children[1].textContent, 'literal');
  second.children[0].fire();
  assert.equal(new URL(r.elements['pdf-frame'].src).hash, '#page=4');
});

test('PDF search ignores results for an edited term', async () => {
  const r = reader({}, {format: 'pdf', find: true});
  r.search.query.value = 'previous';
  r.elements.find.fire('submit', {preventDefault() {}});
  r.search.query.value = 'new query';
  r.search.query.fire('input');
  r.findRequests[0].resolve(r.response({hits: [{page: 3, match: 'previous'}]}));
  await r.tick();
  assert.equal(new URL(r.elements['pdf-frame'].src).hash, '#page=1');
  assert.equal(r.search.results.children.length, 0);
});

test('Android waits for the PDF bridge, ignores early readiness, and renders the selected page', async () => {
  const r = reader({}, {format: 'pdf', android: true});
  r.elements.next.fire();
  assert.equal(r.elements['pdf-frame'].src, undefined);
  r.win.fire('simpleoffice:native-ready');
  await r.runTimers(350);
  assert.deepEqual(r.writes, []);
  const calls = [];
  r.win.SimpleOfficePdf = {render: async (...args) => {
    calls.push(args);
    return {dataUrl: 'data:image/jpeg;base64,AAAA'};
  }};
  r.win.fire('simpleoffice:native-ready');
  r.win.fire('simpleoffice:native-ready');
  await r.tick();
  await r.runTimers(350);
  assert.deepEqual(calls, [['http://localhost/book.pdf', 1, 800]]);
  assert.equal(r.elements['pdf-image'].src, 'data:image/jpeg;base64,AAAA');
  assert.equal(r.elements['pdf-frame'].src, undefined);
  assert.deepEqual(r.writes.map(x => x.data.locator.page), [2]);
});

test('Android render rejection or invalid response never loads an iframe or saves unread progress', async () => {
  for (const render of [async () => { throw Error('rejected'); }, async () => ({})]) {
    const r = reader({}, {format: 'pdf', android: true, bridge: {render}, stale: true});
    await r.tick();
    await r.runTimers(350);
    assert.equal(r.elements['pdf-frame'].src, undefined);
    assert.equal(r.elements['native-pdf'].classes.has('d-none'), true);
    assert.equal(r.elements.error.classes.has('d-none'), false);
    assert.equal(r.elements['save-new-progress'].disabled, true);
    assert.deepEqual(r.writes, []);
  }
});

test('Android missing bridge reports a bounded wait without opening the raw PDF', async () => {
  const r = reader({}, {format: 'pdf', android: true});
  await r.runTimers(5000);
  assert.match(r.elements.error.textContent, /nicht bereit/);
  assert.equal(r.elements['pdf-frame'].src, undefined);
  await r.runTimers(350);
  assert.deepEqual(r.writes, []);
});

test('PDF reader template defers requests but starts decoding the hidden native page eagerly', () => {
  const markup = fs.readFileSync(path.join(__dirname, '../templates/reader/book.html'), 'utf8');
  const iframe = markup.match(/<iframe data-reader-pdf-frame[^>]*>/);
  const image = markup.match(/<img data-reader-pdf-image[^>]*>/);
  assert.ok(iframe);
  assert.ok(image);
  assert.doesNotMatch(iframe[0], /\bsrc\s*=/);
  assert.doesNotMatch(image[0], /\bsrc(?:set)?\s*=/);
  assert.match(image[0], /\bloading="eager"/);
  assert.match(image[0], /\bfetchpriority="high"/);
});

test('native PDF save acknowledgement cannot save an unrendered next page', async () => {
  for (const ok of [true, false]) {
    const renders = [];
    const r = reader({}, {format: 'pdf', android: true, stale: true, bridge: {
      render: () => new Promise(resolve => renders.push(resolve)),
    }});
    renders[0]({dataUrl: 'data:image/jpeg;base64,AAAA'});
    await r.tick();
    let complete;
    const defer = new Promise(resolve => { complete = resolve; });
    r.progressReplies.push({defer, ok, body: ok
      ? {document_version: 'version-1', stale: false} : {error: 'write failed'}});
    const save = r.elements['save-new-progress'].fire();
    r.elements.next.fire();
    complete();
    await save;
    await r.runTimers(350);
    assert.deepEqual(r.writes.map(x => x.data.locator.page), [1]);
    assert.equal(r.elements['save-new-progress'].disabled, true);
    renders[1]({dataUrl: 'data:image/jpeg;base64,BBBB'});
    await r.tick();
    await r.runTimers(350);
    assert.deepEqual(r.writes.map(x => x.data.locator.page), ok ? [1, 2] : [1]);
    if (!ok) assert.equal(r.elements['save-new-progress'].disabled, false);
  }
});

test('native PDF notes require a successfully rendered current page', async () => {
  const renders = [];
  const r = reader({}, {format: 'pdf', android: true, bridge: {
    render: () => new Promise(resolve => renders.push(resolve)),
  }});
  r.win.location.reload = () => {};
  r.elements.note.value = 'Synthetic note';
  assert.equal(r.elements['add-note'].disabled, true);
  await r.elements['add-note'].fire();
  assert.deepEqual(r.writes, []);
  renders[0]({dataUrl: 'data:image/jpeg;base64,AAAA'});
  await r.tick();
  assert.equal(r.elements['add-note'].disabled, false);
  r.elements.next.fire();
  assert.equal(r.elements['add-note'].disabled, true);
  await r.elements['add-note'].fire();
  renders[1]({});
  await r.tick();
  await r.elements['add-note'].fire();
  assert.deepEqual(r.writes, []);
  r.elements.next.fire();
  renders[2]({dataUrl: 'data:image/jpeg;base64,CCCC'});
  await r.tick();
  assert.equal(r.elements['add-note'].disabled, false);
  await r.elements['add-note'].fire();
  assert.deepEqual(r.writes.map(x => [x.url, x.data.locator.page]), [['/notes', 3]]);
});

test('native PDF writes and display wait for image decoding, including failure and retry', async () => {
  const decodes = [];
  const r = reader({}, {format: 'pdf', android: true, bridge: {
    render: async () => ({dataUrl: 'data:image/jpeg;base64,AAAA'}),
  }, decode: () => new Promise((resolve, reject) => decodes.push({resolve, reject}))});
  await r.tick();
  assert.equal(r.elements['native-pdf'].classes.has('d-none'), true);
  assert.equal(r.elements['add-note'].disabled, true);
  await r.runTimers(350);
  assert.deepEqual(r.writes, []);
  decodes[0].reject(new Error('decode failed'));
  await r.tick();
  assert.equal(r.elements.error.classes.has('d-none'), false);
  assert.equal(r.elements['native-pdf'].classes.has('d-none'), true);
  assert.equal(r.elements['pdf-frame'].src, undefined);
  assert.equal(r.elements['add-note'].disabled, true);
  await r.runTimers(350);
  assert.deepEqual(r.writes, []);
  r.elements.next.fire();
  await r.tick();
  decodes[1].resolve();
  await r.tick();
  await r.runTimers(350);
  assert.equal(r.elements['native-pdf'].classes.has('d-none'), false);
  assert.equal(r.elements['add-note'].disabled, false);
  assert.deepEqual(r.writes.map(x => x.data.locator.page), [2]);
});

test('obsolete native image decode completions cannot expose or save the newer pending page', async () => {
  const decodes = [];
  const r = reader({}, {format: 'pdf', android: true, bridge: {
    render: async () => ({dataUrl: 'data:image/jpeg;base64,AAAA'}),
  }, decode: () => new Promise((resolve, reject) => decodes.push({resolve, reject}))});
  await r.tick();
  r.elements.next.fire();
  await r.tick();
  r.elements.next.fire();
  await r.tick();
  decodes[0].resolve();
  decodes[1].reject(new Error('obsolete failure'));
  await r.tick();
  await r.runTimers(350);
  assert.equal(r.elements['native-pdf'].classes.has('d-none'), true);
  assert.equal(r.elements.error.classes.has('d-none'), true);
  assert.equal(r.elements['add-note'].disabled, true);
  assert.deepEqual(r.writes, []);
  decodes[2].resolve();
  await r.tick();
  await r.runTimers(350);
  assert.equal(r.elements['native-pdf'].classes.has('d-none'), false);
  assert.deepEqual(r.writes.map(x => x.data.locator.page), [3]);
});

test('Android late PDF bridge readiness recovers the selected page without an implicit download', async () => {
  const r = reader({}, {format: 'pdf', android: true});
  r.elements.next.fire();
  await r.runTimers(5000);
  assert.match(r.elements.error.textContent, /nicht bereit/);
  await r.runTimers(350);
  assert.deepEqual(r.writes, []);
  const calls = [];
  r.win.SimpleOfficePdf = {render: async (...args) => {
    calls.push(args);
    return {dataUrl: 'data:image/jpeg;base64,AAAA'};
  }};
  r.win.fire('simpleoffice:native-ready');
  r.win.fire('simpleoffice:native-ready');
  await r.tick();
  await r.runTimers(350);
  assert.deepEqual(calls, [['http://localhost/book.pdf', 1, 800]]);
  assert.equal(r.elements.error.classes.has('d-none'), true);
  assert.equal(r.elements['native-pdf'].classes.has('d-none'), false);
  assert.equal(r.elements['pdf-frame'].src, undefined);
  assert.deepEqual(r.writes.map(x => x.data.locator.page), [2]);
});

test('Android navigation after a bridge timeout supersedes the older selected page', async () => {
  const r = reader({}, {format: 'pdf', android: true});
  await r.runTimers(5000);
  r.elements.next.fire();
  r.elements.next.fire();
  await r.runTimers(5000);
  r.win.fire('simpleoffice:native-ready');
  await r.runTimers(350);
  assert.deepEqual(r.writes, []);
  const calls = [];
  let finish;
  r.win.SimpleOfficePdf = {render: (...args) => {
    calls.push(args);
    return new Promise(resolve => { finish = resolve; });
  }};
  r.win.fire('simpleoffice:native-ready');
  r.win.fire('simpleoffice:native-ready');
  await r.tick();
  assert.deepEqual(calls, [['http://localhost/book.pdf', 2, 800]]);
  assert.equal(r.elements['add-note'].disabled, true);
  await r.runTimers(350);
  assert.deepEqual(r.writes, []);
  finish({dataUrl: 'data:image/jpeg;base64,AAAA'});
  await r.tick();
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(x => x.data.locator.page), [3]);
  assert.equal(r.elements['pdf-frame'].src, undefined);
});

test('invalid PDF page input preserves a pending native render and its integral locator', async () => {
  const calls = [], renders = [];
  const r = reader({}, {format: 'pdf', android: true, bridge: {
    render: (_, page) => new Promise(resolve => { calls.push(page); renders.push(resolve); }),
  }});
  renders[0]({dataUrl: 'data:image/jpeg;base64,AAAA'});
  await r.tick();
  await r.runTimers(350);
  r.elements.next.fire();
  for (const value of ['2.5', '', 'Infinity', 'NaN', '9007199254740992']) {
    r.elements.position.value = value;
    r.elements.position.fire('change');
    assert.equal(r.elements.position.value, '2');
  }
  assert.deepEqual(calls, [0, 1]);
  assert.equal(r.elements['add-note'].disabled, true);
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(x => x.data.locator.page), [1]);
  renders[1]({dataUrl: 'data:image/jpeg;base64,BBBB'});
  await r.tick();
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(x => x.data.locator.page), [1, 2]);
  assert.equal(r.elements['pdf-frame'].src, undefined);
});

test('invalid desktop PDF page input preserves the selected page and saves only integral pages', async () => {
  const r = reader({page: 3}, {format: 'pdf'});
  await r.runTimers(350);
  for (const value of ['3.5', '', 'Infinity']) {
    r.elements.position.value = value;
    r.elements.position.fire('change');
    assert.equal(r.elements.position.value, '3');
    assert.equal(new URL(r.elements['pdf-frame'].src).hash, '#page=3');
  }
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(x => x.data.locator.page), []);
  r.elements.position.value = '99';
  r.elements.position.fire('change');
  await r.runTimers(350);
  assert.equal(r.elements.position.value, '5');
  assert.deepEqual(r.writes.map(x => x.data.locator.page), [5]);
});

test('invalid saved PDF page opens page one; a valid saved integer still resumes', async () => {
  for (const [page, expected] of [[2.5, 1], ['NaN', 1], ['Infinity', 1], [9007199254740992, 1], [4, 4]]) {
    const calls = [];
    const r = reader({page}, {format: 'pdf', android: true, bridge: {
      render: async (_, index) => {
        calls.push(index);
        return {dataUrl: 'data:image/jpeg;base64,AAAA'};
      },
    }});
    await r.tick();
    await r.runTimers(350);
    assert.deepEqual(calls, [expected - 1]);
    assert.deepEqual(r.writes.map(x => x.data.locator.page), page === 4 ? [] : [expected]);
    assert.equal(r.elements.position.value, String(expected));
  }
});

const startPdfSearch = (r, query) => {
  r.search.query.value = query;
  r.elements.find.fire('submit', {preventDefault() {}});
};
const answerPdfSearch = async (r, request, first, last, next, pages) => {
  r.findRequests[request].resolve(r.response({first_page: first, last_page: last, total_pages: 5,
    next_page: next, has_text: true,
    hits: pages.map(page => ({page, before: '', match: 'word', after: ''}))}));
  await r.tick();
};
const visiblePdfPage = r => new URL(r.elements['pdf-frame'].src).hash;

test('PDF Find does not override an explicit page entered while the result is pending', async () => {
  const r = reader({}, {format: 'pdf', find: true});
  await r.runTimers(350);
  startPdfSearch(r, 'word');
  r.elements.position.value = '5';
  r.elements.position.fire('change');
  await answerPdfSearch(r, 0, 1, 3, 4, [2]);
  assert.equal(visiblePdfPage(r), '#page=5');
  assert.equal(r.search.results.children.length, 1);
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(x => x.data.locator.page), [1, 5]);
});

test('PDF Find appends later hits without auto-opening a second page', async () => {
  const r = reader({}, {format: 'pdf', find: true});
  startPdfSearch(r, 'word');
  await answerPdfSearch(r, 0, 1, 3, 4, [2]);
  assert.equal(visiblePdfPage(r), '#page=2');
  await r.runTimers(350);
  r.search.next.fire();
  assert.equal(r.findRequests[1].data.start_page, 4);
  await answerPdfSearch(r, 1, 4, 5, null, [4]);
  assert.equal(visiblePdfPage(r), '#page=2');
  assert.equal(r.search.results.children.length, 2);
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(x => x.data.locator.page), [2]);
  r.search.results.children[1].children[0].fire();
  assert.equal(visiblePdfPage(r), '#page=4');
});

test('PDF Find still opens the first hit in a later range and resets for a new query', async () => {
  const r = reader({}, {format: 'pdf', find: true});
  startPdfSearch(r, 'word');
  await answerPdfSearch(r, 0, 1, 3, 4, []);
  assert.equal(visiblePdfPage(r), '#page=1');
  r.search.next.fire();
  await answerPdfSearch(r, 1, 4, 5, null, [4]);
  assert.equal(visiblePdfPage(r), '#page=4');
  startPdfSearch(r, 'next word');
  r.elements.position.value = '2.5';
  r.elements.position.fire('change');
  await answerPdfSearch(r, 2, 1, 5, null, [2]);
  assert.equal(visiblePdfPage(r), '#page=2');
});

test('PDF Find does not jump from a result the reader opens while scanning more pages', async () => {
  const r = reader({}, {format: 'pdf', find: true});
  startPdfSearch(r, 'word');
  await answerPdfSearch(r, 0, 1, 3, 4, [2,3]);
  r.search.next.fire();
  r.search.results.children[1].children[0].fire();
  await answerPdfSearch(r, 1, 4, 5, null, [4]);
  assert.equal(visiblePdfPage(r), '#page=3');
  assert.equal(r.search.results.children.length, 3);
});

test('native PDF zoom changes the displayed width independently of the bounded raster width', async () => {
  const calls = [];
  const r = reader({}, {format: 'pdf', android: true, bridge: {
    render: async (...args) => {
      calls.push(args);
      return {dataUrl: 'data:image/jpeg;base64,AAAA'};
    },
  }});
  await r.tick();
  const image = r.elements['pdf-image'];
  assert.equal(image.style.width, '100%');
  r.win.innerWidth = 2000;
  for (let i = 0; i < 12; i++) r.elements['font-plus'].fire();
  await r.tick();
  assert.equal(image.style.width, '180%');
  assert.equal(calls.at(-1)[2], 2048);
  r.elements.next.fire();
  await r.tick();
  assert.equal(image.style.width, '180%');
  assert.equal(calls.at(-1)[1], 1);
  for (let i = 0; i < 20; i++) r.elements['font-minus'].fire();
  await r.tick();
  assert.equal(image.style.width, '70%');
  assert.equal(r.elements['pdf-frame'].src, undefined);
});

test('obsolete native zoom decodes cannot display a pending newer image', async () => {
  const decodes = [];
  const r = reader({}, {format: 'pdf', android: true, bridge: {
    render: async () => ({dataUrl: 'data:image/jpeg;base64,AAAA'}),
  }, decode: () => new Promise(resolve => decodes.push(resolve))});
  await r.tick();
  decodes[0]();
  await r.tick();
  assert.equal(r.elements['pdf-image'].style.width, '100%');
  r.elements['font-plus'].fire();
  await r.tick();
  r.elements['font-plus'].fire();
  await r.tick();
  decodes[1]();
  await r.tick();
  assert.equal(r.elements['native-pdf'].classes.has('d-none'), true);
  assert.equal(r.elements['pdf-image'].style.width, '100%');
  decodes[2]();
  await r.tick();
  assert.equal(r.elements['pdf-image'].style.width, '120%');
  assert.equal(r.elements['native-pdf'].classes.has('d-none'), false);
});

test('desktop PDF zoom controls preserve the iframe and leave native image sizing untouched', async () => {
  const r = reader({}, {format: 'pdf'});
  await r.tick();
  r.elements['font-plus'].fire();
  await r.tick();
  assert.equal(new URL(r.elements['pdf-frame'].src).hash, '#page=1');
  assert.equal(r.elements['pdf-image'].style.width, undefined);
});

test('native PDF zoom has a keyboard-focusable scrolling region with an unconstrained image', () => {
  const markup = fs.readFileSync(path.join(__dirname, '../templates/reader/book.html'), 'utf8');
  const box = markup.match(/<div data-reader-native-pdf[^>]*>/);
  const image = markup.match(/<img data-reader-pdf-image[^>]*>/);
  assert.ok(box);
  assert.ok(image);
  assert.match(box[0], /\boverflow-auto\b/);
  assert.match(box[0], /\btabindex="0"/);
  assert.match(image[0], /max-width:none/);
  assert.doesNotMatch(image[0], /\bimg-fluid\b/);
});

test('overlapping PDF autosaves are serialized and intermediate pages coalesced', async () => {
  const r = reader({}, {format: 'pdf'});
  let complete;
  const defer = new Promise(resolve => { complete = resolve; });
  r.progressReplies.push({defer, ok: true, body: {document_version: 'version-1', stale: false}});
  const first = r.runTimers(350);
  r.elements.next.fire();
  await r.runTimers(350);
  r.elements.next.fire();
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(x => x.data.locator.page), [1]);
  complete();
  await first;
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(x => x.data.locator.page), [1, 3]);
});

test('a failed autosave does not prevent the latest EPUB position being saved', async () => {
  const r = reader();
  await r.finish(0, 'a');
  let complete;
  const defer = new Promise(resolve => { complete = resolve; });
  r.progressReplies.push({defer, ok: false, body: {error: 'offline'}});
  const first = r.runTimers(350);
  r.elements.next.fire();
  await r.finish(1, 'b');
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(x => x.data.locator), [locator('a', 0)]);
  complete();
  await first;
  assert.equal(r.elements.error.textContent, 'offline');
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(x => x.data.locator), [locator('a', 0), locator('b', 1)]);
});

test('completion of an old autosave never saves an unfinished native PDF page', async () => {
  const renders = [];
  const r = reader({}, {format: 'pdf', android: true, bridge: {
    render: () => new Promise(resolve => renders.push(resolve)),
  }});
  renders[0]({dataUrl: 'data:image/jpeg;base64,AAAA'});
  await r.tick();
  let complete;
  const defer = new Promise(resolve => { complete = resolve; });
  r.progressReplies.push({defer, ok: true, body: {document_version: 'version-1', stale: false}});
  const first = r.runTimers(350);
  r.elements.next.fire();
  renders[1]({dataUrl: 'data:image/jpeg;base64,BBBB'});
  await r.tick();
  await r.runTimers(350);
  r.elements.next.fire();
  assert.deepEqual(r.writes.map(x => x.data.locator.page), [1]);
  complete();
  await first;
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(x => x.data.locator.page), [1]);
  assert.equal(r.elements['add-note'].disabled, true);
  renders[2]({dataUrl: 'data:image/jpeg;base64,CCCC'});
  await r.tick();
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(x => x.data.locator.page), [1, 3]);
  assert.equal(r.elements['pdf-frame'].src, undefined);
});

test('native PDF annotation stays locked across clicks and a completed page change until reload', async () => {
  const r = reader({}, {format: 'pdf', android: true, bridge: {
    render: async () => ({dataUrl: 'data:image/jpeg;base64,AAAA'}),
  }});
  await r.tick();
  let reloads = 0, complete;
  r.win.location.reload = () => { reloads++; };
  r.elements.note.value = 'Synthetic note';
  const defer = new Promise(resolve => { complete = resolve; });
  r.noteReplies.push({defer, ok: true, body: {annotation_id: 'note-1', document_version: 'version-1', stale: false}});
  const first = r.elements['add-note'].fire();
  r.elements['add-note'].fire();
  r.elements.next.fire();
  await r.tick();
  r.elements['add-note'].fire();
  assert.equal(r.writes.length, 1);
  assert.equal(r.elements['add-note'].disabled, true);
  assert.equal(r.writes[0].data.locator.page, 1);
  complete();
  await first;
  assert.equal(reloads, 1);
  assert.equal(r.elements['add-note'].disabled, true);
});

test('failed annotation releases the guard only when the current native PDF page is ready', async () => {
  const renders = [];
  const r = reader({}, {format: 'pdf', android: true, bridge: {
    render: () => new Promise(resolve => renders.push(resolve)),
  }});
  r.win.location.reload = () => {};
  renders[0]({dataUrl: 'data:image/jpeg;base64,AAAA'});
  await r.tick();
  r.elements.note.value = 'Synthetic note';
  let complete;
  const defer = new Promise(resolve => { complete = resolve; });
  r.noteReplies.push({defer, ok: false, body: {error: 'offline'}});
  const first = r.elements['add-note'].fire();
  r.elements.next.fire();
  complete();
  await first;
  assert.equal(r.elements.error.textContent, 'offline');
  assert.equal(r.elements['add-note'].disabled, true);
  await r.elements['add-note'].fire();
  assert.equal(r.writes.length, 1);
  renders[1]({dataUrl: 'data:image/jpeg;base64,BBBB'});
  await r.tick();
  assert.equal(r.elements['add-note'].disabled, false);
  assert.equal(r.elements.note.value, 'Synthetic note');
  await r.elements['add-note'].fire();
  assert.equal(r.writes[1].data.locator.page, 2);
  assert.equal(r.elements['add-note'].disabled, true);
});

for (const reply of [{ok: false, body: {error: 'offline'}}, {ok: true, body: new SyntaxError('HTML')}, {ok: true, body: null},
  {ok: true, body: {}}, {ok: true, body: {annotation_id: ' ', document_version: 'version-1', stale: false}}, {ok: true, body: {annotation_id: 1, document_version: 'version-1', stale: false}},
  {ok: true, body: {annotation_id: 'note-1', document_version: 'version-2', stale: false}}, {ok: true, body: {annotation_id: 'note-1', document_version: 'version-1', stale: true}}, {ok: true, body: {annotation_id: 'note-1', document_version: 'version-1'}}])
test('failed EPUB annotation restores the save control and preserves the draft: ' + JSON.stringify(reply), async () => {
  const r = reader();
  await r.finish(0, 'a');
  r.win.location.reload = () => {};
  r.elements.note.value = 'Synthetic note';
  let complete;
  const defer = new Promise(resolve => { complete = resolve; });
  r.noteReplies.push({...reply, defer});
  const first = r.elements['add-note'].fire();
  assert.equal(r.elements['add-note'].disabled, true);
  complete();
  await first;
  assert.equal(r.elements['add-note'].disabled, false);
  assert.equal(r.elements.note.value, 'Synthetic note');
  await r.elements['add-note'].fire();
  assert.equal(r.writes.length, 2);
  assert.deepEqual(r.writes[1].data.locator, locator('a', 0));
});

test('resuming or zooming a saved native page cannot overwrite another view', async () => {
  const bridge = {render: async () => ({dataUrl: 'data:image/jpeg;base64,AAAA'})};
  let finishOpening;
  const opening = new Promise(resolve => { finishOpening = resolve; });
  let first = true;
  const a = reader({page: 2}, {format: 'pdf', android: true, bridge, decode: () => {
    if (!first) return Promise.resolve();
    first = false;
    return opening;
  }});
  const b = reader({page: 2}, {format: 'pdf', android: true, bridge});
  await b.tick();
  b.elements.position.value = '5';
  b.elements.position.fire('change');
  await b.tick();
  await b.runTimers(350);
  assert.deepEqual(b.writes.map(w => w.data.locator.page), [5]);
  finishOpening();
  await a.tick();
  await a.runTimers(350);
  assert.equal(a.elements['add-note'].disabled, false);
  assert.deepEqual(a.writes, []);
  a.elements['font-plus'].fire();
  await a.tick();
  await a.runTimers(350);
  assert.equal(a.elements['pdf-image'].style.width, '110%');
  assert.deepEqual(a.writes, []);
});

test('native zoom during navigation preserves the write, and returning to the resume page still saves', async () => {
  const bridge = {render: async () => ({dataUrl: 'data:image/jpeg;base64,AAAA'})};
  const r = reader({page: 2}, {format:'pdf', android:true, bridge});
  await r.tick();
  let release;
  r.progressReplies.push({defer: new Promise(resolve => { release = resolve; }), body: {document_version: 'version-1', stale: false}});
  r.elements.next.fire();
  r.elements['font-plus'].fire();
  await r.tick();
  const write = r.runTimers(350);
  await r.tick();
  assert.deepEqual(r.writes.map(w => w.data.locator.page), [3]);
  r.elements.prev.fire();
  await r.tick();
  await r.runTimers(350);
  release();
  await write;
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(w => w.data.locator.page), [3, 2]);
});

test('zooming a settled resume page does not trigger a new progress request', async () => {
  const bridge = {render: async () => ({dataUrl: 'data:image/jpeg;base64,AAAA'})};
  const r = reader({page:2}, {format:'pdf', android:true, bridge});
  await r.tick();
  await r.runTimers(350);
  r.writes.length = 0;
  r.elements['font-plus'].fire();
  await r.tick();
  await r.runTimers(350);
  assert.equal(r.elements['add-note'].disabled, false);
  assert.deepEqual(r.writes, []);
});

for (const reply of [{ok: false, body: {error: 'offline'}}, {ok: true, body: new SyntaxError('HTML')},
  ...[null, {}, {document_version: 'version-2', stale: false}, {document_version: 'version-1', stale: true},
    {document_version: 'version-1'}, {document_version: 'version-1', stale: 0}].map(body => ({ok: true, body}))])
test('failed PDF progress remains dirty and is saved on later zoom: ' + JSON.stringify(reply), async () => {
  const bridge = {render: async () => ({dataUrl: 'data:image/jpeg;base64,AAAA'})};
  const r = reader({page: 2}, {format: 'pdf', android: true, bridge});
  await r.tick();
  r.elements.next.fire();
  await r.tick();
  r.progressReplies.push(reply);
  await r.runTimers(350);
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(w => w.data.locator.page), [3]);
  assert.equal(r.elements.error.textContent, !reply.ok ? 'offline' : reply.body instanceof Error ? 'Ungültige Reader-Antwort. Bitte prüfe die Anmeldung und versuche es erneut.' : 'Speichern konnte nicht bestätigt werden. Bitte lade den Reader neu.');
  r.elements['font-plus'].fire();
  await r.tick();
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(w => w.data.locator.page), [3, 3]);
  assert.equal(r.elements.error.classes.has('d-none'), true);
  r.elements['font-plus'].fire();
  await r.tick();
  await r.runTimers(350);
  assert.equal(r.writes.length, 2);
});

test('failed PDF progress does not save an unfinished page and clears its error after recovery', async () => {
  const renders = [];
  const r = reader({}, {format: 'pdf', android: true, bridge: {
    render: () => new Promise(resolve => renders.push(resolve)),
  }});
  renders[0]({dataUrl: 'data:image/jpeg;base64,AAAA'});
  await r.tick();
  let complete;
  r.progressReplies.push({defer: new Promise(resolve => { complete = resolve; }), ok: false, body: {error: 'offline'}});
  const first = r.runTimers(350);
  r.elements.next.fire();
  complete();
  await first;
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(w => w.data.locator.page), [1]);
  renders[1]({dataUrl: 'data:image/jpeg;base64,BBBB'});
  await r.tick();
  await r.runTimers(350);
  assert.deepEqual(r.writes.map(w => w.data.locator.page), [1, 2]);
  assert.equal(r.elements.error.classes.has('d-none'), true);
});

for (const field of ['note', 'note-kind']) {
  test('confirmed PDF annotation preserves an edit made during its request: ' + field, async () => {
    const r = reader({page: 1}, {format: 'pdf'});
    let reloads = 0, complete;
    r.win.location.reload = () => { reloads++; };
    r.elements.note.value = 'First annotation';
    r.elements['note-kind'].value = 'note';
    const defer = new Promise(resolve => { complete = resolve; });
    r.noteReplies.push({defer, ok: true, body: {annotation_id: 'note-1', document_version: 'version-1', stale: false}});
    const first = r.elements['add-note'].fire();
    r.elements[field].value = field === 'note' ? 'Second annotation' : 'question';
    await r.elements['add-note'].fire();
    assert.equal(r.writes.filter(x => x.url === '/notes').length, 1);
    complete();
    await first;
    assert.equal(reloads, 0);
    assert.equal(r.elements['add-note'].disabled, false);
    assert.equal(r.elements[field].value, field === 'note' ? 'Second annotation' : 'question');
    assert.match(r.elements['note-status'].textContent, /noch nicht gespeichert/);
    await r.elements['add-note'].fire();
    const notes = r.writes.filter(x => x.url === '/notes');
    assert.equal(notes.length, 2);
    assert.equal(notes[1].data.text, field === 'note' ? 'Second annotation' : 'First annotation');
    assert.equal(notes[1].data.kind, field === 'note-kind' ? 'question' : 'note');
    assert.equal(reloads, 1);
  });
}

for (const unrelated of [false, true]) {
  test('confirmed note retry clears only its own previous error: ' + unrelated, async () => {
    const r = reader({}, {format: 'pdf'});
    let reloads = 0, complete;
    r.win.location.reload = () => { reloads++; };
    r.elements.note.value = 'First annotation';
    r.noteReplies.push({ok: false, body: {error: 'note failed'}});
    await r.elements['add-note'].fire();
    assert.equal(r.elements.error.textContent, 'note failed');
    assert.equal(r.elements.error.classes.has('d-none'), false);
    const defer = new Promise(resolve => { complete = resolve; });
    r.noteReplies.push({defer, ok: true, body: {annotation_id: 'note-1', document_version: 'version-1', stale: false}});
    const retry = r.elements['add-note'].fire();
    r.elements.note.value = 'New unsaved draft';
    if (unrelated) {
      r.progressReplies.push({ok: false, body: {error: 'progress failed'}});
      await r.runTimers(350);
      assert.equal(r.elements.error.textContent, 'progress failed');
    }
    complete();
    await retry;
    assert.equal(reloads, 0);
    assert.equal(r.elements.note.value, 'New unsaved draft');
    assert.equal(r.elements['add-note'].disabled, false);
    assert.equal(r.elements.error.classes.has('d-none'), !unrelated);
    if (unrelated) assert.equal(r.elements.error.textContent, 'progress failed');
    assert.match(r.elements['note-status'].textContent, /noch nicht gespeichert/);
    assert.equal(r.writes.filter(x => x.url === '/notes').length, 2);
  });
}

test('late native PDF raster after leaving inspection cannot publish reading progress; normal resume starts on saved page', async () => {
  const renders = [];
  const r = reader({page:2}, {format:'pdf', android:true, inspection:true, bridge:{render:(...args)=>new Promise(resolve=>renders.push({resolve,args}))}});
  assert.equal(renders[0].args[1],1);
  r.elements.next.fire();
  assert.equal(renders[1].args[1],2);
  r.win.fire('pagehide');
  renders[0].resolve({dataUrl:'data:image/jpeg;base64,AAAA'});
  renders[1].resolve({dataUrl:'data:image/jpeg;base64,BBBB'});
  await r.tick(); await r.runTimers(350);
  assert.equal(r.elements['native-pdf'].classes.has('d-none'),true);
  assert.equal(r.elements['pdf-image'].src,undefined);
  assert.deepEqual(r.writes,[]);
  const normal = reader({page:2}, {format:'pdf'});
  assert.equal(new URL(normal.elements['pdf-frame'].src).hash,'#page=2');
  await normal.runTimers(350); assert.deepEqual(normal.writes,[]);
});
