const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const script = fs.readFileSync(path.join(__dirname, '../static/js/quick_search_workspace.js'), 'utf8');

class Element {
  constructor() {
    this.children = [];
    this.listeners = new Map();
    this.nodes = new Map();
    this.dataset = {};
    this.attributes = {};
    this.value = '';
    this.textContent = '';
    this.hidden = true;
  }
  querySelector(selector) { return this.nodes.get(selector) || null; }
  querySelectorAll() { return []; }
  setAttribute(name, value) { this.attributes[name] = value; }
  addEventListener(kind, fn) { this.listeners.set(kind, fn); }
  fire(kind, event = {}) { return this.listeners.get(kind)?.({stopPropagation() {}, preventDefault() {}, ...event}); }
  dispatchEvent(event) { return this.fire(event.type, event); }
  getAttribute(name) { return this.attributes[name]; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren() { this.children = []; }
  byAttribute(name) {
    if (Object.hasOwn(this.attributes, name)) return this;
    return this.children.map(child => child.byAttribute(name)).find(Boolean);
  }
  focus() { this.focused = true; }
  select() { this.selected = true; }
}

function page({clipboard, desktop, lang = 'de', initialMatches = [], deferSearch = false} = {}) {
  const root = new Element();
  const input = new Element();
  const list = new Element();
  const preview = new Element();
  list.querySelectorAll = selector => selector === '[data-quick-match]' ? list.children : [];
  for (const match of initialMatches) {
    const row = new Element();
    row.dataset = {quickMatch: match.kind, quickRef: match.ref};
    const link = new Element();
    link.textContent = match.label;
    link.setAttribute('href', match.url);
    row.nodes.set('[data-quick-open]', link);
    row.nodes.set('a[data-quick-open]', link);
    const button = new Element();
    button.setAttribute('data-quick-preview-open', '');
    row.nodes.set('[data-quick-preview-open]', button);
    row.append(link, button);
    list.append(row);
  }
  if (initialMatches.length) {
    input.value = 'Test';
    list.hidden = false;
  }
  root.dataset = {quickApi: '/search', quickPreview: '/preview', quickLang: lang};
  root.nodes.set('[data-quick-list]', list);
  root.nodes.set('[data-quick-preview]', preview);
  for (const name of ['title', 'kind', 'rows', 'actions', 'manual', 'feedback', 'close']) {
    preview.nodes.set(`[data-quick-preview-${name}]`, new Element());
  }
  // The close button is looked up from the workspace, like a normal DOM descendant.
  const lookup = root.querySelector.bind(root);
  root.querySelector = selector => lookup(selector) || preview.querySelector(selector);
  const requests = new Map();
  const pendingSearch = [];
  const delayedSearches = [];
  const fetchCalls = [];
  let searchTimer;
  const fetch = (url, options) => {
    const parsed = new URL(url, 'https://office.example');
    fetchCalls.push({url: parsed, options});
    if (parsed.pathname === '/search') {
      if (deferSearch) return new Promise(resolve => delayedSearches.push({resolve, signal: options.signal}));
      return Promise.resolve({ok: true, json: async () => ({matches: pendingSearch})});
    }
    // Simulate an abort that cannot stop an already resolving response.
    return new Promise(resolve => requests.set(parsed.searchParams.get('id'), {resolve, signal: options.signal}));
  };
  vm.runInNewContext(script, {
    AbortController, Event, URL, URLSearchParams, fetch,
    navigator: {clipboard}, window: {simpleOfficeDesktop: desktop, location: {origin: 'https://office.example'},
      setTimeout: fn => { searchTimer = fn; return 1; }, clearTimeout() {}},
    document: {createElement: () => new Element(), querySelector: () => root,
      getElementById: id => id === 'quick-search-query' ? input : null},
  });
  const part = name => preview.querySelector(`[data-quick-preview-${name}]`);
  const tick = () => new Promise(resolve => setImmediate(resolve));
  return {
    preview, part, requests, input, list, delayedSearches, fetchCalls,
    edit(query) { input.value = query; input.fire('input'); },
    startSearch() { searchTimer(); },
    async finishSearch(matches) {
      delayedSearches[0].resolve({ok: true, json: async () => ({matches})});
      await tick();
    },
    async search(matches) {
      pendingSearch.splice(0, pendingSearch.length, ...matches);
      input.value = 'query';
      input.fire('input');
      searchTimer();
      await tick();
    },
    open(position) { return list.children[position].byAttribute('data-quick-preview-open').fire('click'); },
    finish(id, rows, ok = true, extra = {}) {
      requests.get(id).resolve({ok, json: async () => ({rows, url: `/record/${id}`, ...extra})});
      return tick();
    },
    action(label) { return part('actions').children.find(n => n.textContent === label); },
  };
}

const examples = [
  {kind: 'task', ref: 'first', label: 'Erster Treffer', url: '/record/first'},
  {kind: 'appointment', ref: 'second', label: 'Zweiter Treffer', url: '/record/second'},
];
const rows = [['Beschreibung', '<script>literal</script>'], ['Leer', ''], ['Termin', '2026-11-24']];
const formatted = 'Zweiter Treffer\nBeschreibung: <script>literal</script>\nTermin: 2026-11-24';

test('copies just the visible fields of the newest loaded preview, even if an older HTTP result arrives last', async () => {
  const copies = [];
  const p = page({clipboard: {writeText: async value => { copies.push(value); }}});
  await p.search(examples);
  p.open(0);
  p.open(1);
  assert.equal(p.requests.get('first').signal.aborted, true);
  assert.equal(p.action('Vorschau kopieren'), undefined);
  await p.finish('second', rows);
  await p.finish('first', [['Nicht mehr angezeigt', 'ignore me']]);
  assert.equal(p.part('title').textContent, 'Zweiter Treffer');
  assert.deepEqual(p.part('rows').children.map(n => n.textContent),
    ['Beschreibung', '<script>literal</script>', 'Termin', '2026-11-24']);
  await p.action('Vorschau kopieren').fire('click');
  assert.deepEqual(copies, [formatted]);
  assert.equal(p.part('feedback').textContent, 'Vorschau kopiert.');
  assert.equal(p.part('manual').hidden, true);
});

test('LAN fallback exposes selected plain text only on explicit click, clears it on close', async () => {
  const p = page({lang: 'en'});
  await p.search(examples);
  p.open(1);
  await p.finish('second', rows);
  assert.equal(p.part('manual').hidden, true);
  await p.action('Copy preview').fire('click');
  assert.equal(p.part('manual').value, formatted);
  assert.equal(p.part('manual').selected, true);
  assert.equal(p.part('manual').focused, true);
  assert.match(p.part('feedback').textContent, /select and copy the text in the field/);
  p.part('close').fire('click');
  assert.equal(p.preview.hidden, true);
  assert.equal(p.part('manual').hidden, true);
  assert.equal(p.part('manual').value, '');
});

test('clipboard denial falls back, but cannot publish old text after closing or switching previews', async () => {
  let reject;
  const p = page({clipboard: {writeText: () => new Promise((_, fail) => { reject = fail; })}});
  await p.search(examples);
  p.open(0);
  await p.finish('first', rows);
  const copy = p.action('Vorschau kopieren');
  const failed = copy.fire('click');
  reject(new Error('Denied'));
  await failed;
  assert.equal(p.part('manual').hidden, false);
  const superseded = copy.fire('click');
  p.open(1);
  reject(new Error('Denied'));
  await superseded;
  assert.equal(p.part('manual').hidden, true);
  assert.equal(p.part('manual').value, '');
  p.part('close').fire('click');
  await p.finish('second', rows);
  assert.equal(p.action('Vorschau kopieren'), undefined);
  assert.equal(p.part('rows').children.length, 0);
});

test('no preview-copy action for missing, inaccessible, or empty preview fields', async () => {
  const p = page();
  await p.search(examples);
  p.open(0);
  await p.finish('first', [], false);
  assert.match(p.part('rows').children[0].textContent, /nicht verfügbar/);
  assert.equal(p.action('Vorschau kopieren'), undefined);
  p.open(1);
  await p.finish('second', [['Leer', '']]);
  assert.equal(p.action('Vorschau kopieren'), undefined);
  assert.ok(p.action('Öffnen'));
});


test('document preview links only to its current same-origin Reader without exposing a page claim', async () => {
  const p = page({lang: 'en'});
  const docs = [
    {kind: 'document', ref: 'pdf', label: 'Scan', url: '/documents/pdf'},
    {kind: 'document', ref: 'second', label: 'Other', url: '/documents/second'},
    examples[1],
  ];
  await p.search(docs);
  p.open(0);
  p.open(1);
  await p.finish('second', [], true, {reader_url: '/documents/reader/second'});
  await p.finish('pdf', [], true, {reader_url: '/documents/reader/pdf'});
  assert.equal(p.action('Open').attributes.href, '/record/second');
  assert.equal(p.action('Open in Reader').attributes.href, 'https://office.example/documents/reader/second');
  p.open(0);
  await p.finish('pdf', [], true, {reader_url: '//different.example/reader'});
  assert.equal(p.action('Open in Reader'), undefined);
  p.open(2);
  await p.finish('second', [], true, {reader_url: '/documents/reader/second'});
  assert.equal(p.action('Open in Reader'), undefined);
});

const revealLabel = 'Show in file manager';
const localDocument = {kind: 'document', ref: 'aabbccdd-1111-2222-3333-abcdefabcdef',
  label: 'Stored PDF', url: '/documents/local'};
const secondDocument = {...localDocument, ref: 'bbbbbbbb-1111-2222-3333-abcdefabcdef', label: 'Second PDF'};

test('reveal is desktop-only and passes just the selected document ID', async () => {
  const calls = [];
  for (const desktop of [undefined, {desktop: false, revealDocument() {}},
    {desktop: true, revealDocument: async id => { calls.push(id); }}]) {
    const p = page({desktop, lang: 'en'});
    await p.search([localDocument, examples[0], {...localDocument, ref: '/etc/passwd'}]);
    p.open(0);
    await p.finish(localDocument.ref, [], true, {path: '/private/location'});
    assert.equal(Boolean(p.action(revealLabel)), desktop?.desktop === true);
    await p.action(revealLabel)?.fire('click');
    assert.ok(p.action('Open'));
    p.open(1);
    await p.finish('first', rows);
    assert.equal(p.action(revealLabel), undefined);
    p.open(2);
    await p.finish('/etc/passwd', []);
    assert.equal(p.action(revealLabel), undefined);
  }
  assert.deepEqual(calls, [localDocument.ref]);
});

test('missing local document gives feedback and retains normal Open', async () => {
  const desktop = {desktop: true, revealDocument: async () => { throw Error('/do/not/show'); }};
  const p = page({desktop, lang: 'en'});
  await p.search([localDocument]);
  p.open(0);
  await p.finish(localDocument.ref, []);
  const button = p.action(revealLabel);
  await button.fire('click');
  assert.equal(p.part('feedback').textContent, 'File is not available locally here.');
  assert.equal(button.disabled, false);
  assert.ok(p.action('Open'));
});

test('a replaced reveal button cannot act on an old selection or write late feedback', async () => {
  const calls = [];
  let reject;
  const desktop = {desktop: true, revealDocument: id => {
    calls.push(id);
    return id === localDocument.ref ? new Promise((_, no) => { reject = no; }) : Promise.resolve();
  }};
  const p = page({desktop, lang: 'en'});
  await p.search([localDocument, secondDocument]);
  p.open(0);
  await p.finish(localDocument.ref, []);
  const old = p.action(revealLabel);
  const pending = old.fire('click');
  await old.fire('click');
  p.open(1);
  await p.finish(secondDocument.ref, []);
  await old.fire('click');
  reject(Error('old document is not local'));
  await pending;
  assert.equal(p.part('feedback').textContent, '');
  await p.action(revealLabel).fire('click');
  assert.deepEqual(calls, [localDocument.ref, secondDocument.ref]);
});

const initialDocument = {kind: 'document', ref: 'a'.repeat(32), label: 'Test', url: '/documents/test'};

test('handled Escape owns the default action; first closes preview, next clears with focus retained', async () => {
  const p = page({lang: 'en'});
  await p.search(examples);
  p.input.value = 'Name:Test';
  p.open(0);
  await p.finish('first', rows);
  p.input.focus();
  const press = () => {
    let calls = 0;
    p.input.fire('keydown', {key: 'Escape', preventDefault() { calls += 1; }});
    return calls;
  };
  assert.equal(p.preview.hidden, false);
  assert.equal(press(), 1);
  assert.equal(p.preview.hidden, true);
  assert.equal(p.input.value, 'Name:Test');
  assert.equal(p.list.children.length, 2);
  assert.equal(p.input.focused, true);
  assert.equal(press(), 1);
  assert.equal(p.input.value, '');
  assert.equal(p.list.children.length, 0);
  assert.equal(p.input.focused, true);
});

test('composing, legacy IME and already-prevented Escape leave preview and input alone', async () => {
  const p = page();
  await p.search(examples);
  p.input.value = 'Name:Test';
  p.open(0);
  await p.finish('first', rows);
  p.input.focus();
  for (const flags of [{isComposing: true}, {keyCode: 229}, {defaultPrevented: true}]) {
    let calls = 0;
    p.input.fire('keydown', {key: 'Escape', ...flags, preventDefault() { calls += 1; }});
    assert.equal(calls, 0);
    assert.equal(p.preview.hidden, false);
    assert.equal(p.input.value, 'Name:Test');
    assert.equal(p.input.focused, true);
  }
  p.part('close').fire('click');
  for (const flags of [{isComposing: true}, {keyCode: 229}, {defaultPrevented: true}]) {
    let calls = 0;
    p.input.fire('keydown', {key: 'Escape', ...flags, preventDefault() { calls += 1; }});
    assert.equal(calls, 0);
    assert.equal(p.input.value, 'Name:Test');
    assert.equal(p.list.children.length, 2);
    assert.equal(p.input.focused, true);
  }
});

test('deep-link SSR rows expose the native preview without fetch, replacement or focus on entry', async () => {
  const p = page({initialMatches: [initialDocument, examples[1], {...initialDocument, ref: ''}]});
  const original = p.list.children.slice();
  // The actual template omits this button for empty refs; defend the binding too.
  assert.equal(original[2].byAttribute('data-quick-preview-open').hidden, true);
  const button = original[0].byAttribute('data-quick-preview-open');
  assert.equal(button.hidden, false);
  assert.equal(button.focused, undefined);
  assert.equal(p.input.focused, undefined);
  assert.equal(p.fetchCalls.length, 0);
  button.focus();
  p.open(0);
  assert.equal(p.fetchCalls.length, 1);
  const request = p.fetchCalls[0];
  assert.equal(request.url.origin, 'https://office.example');
  assert.equal(request.url.pathname, '/preview');
  assert.equal(request.url.searchParams.get('kind'), initialDocument.kind);
  assert.equal(request.url.searchParams.get('id'), initialDocument.ref);
  assert.equal(request.options.cache, 'no-store');
  assert.equal(button.focused, true);
  assert.equal(p.list.children[0], original[0]);
  assert.equal(p.list.children[1], original[1]);
  await p.finish(initialDocument.ref, rows);
  assert.equal(p.part('title').textContent, initialDocument.label);
  assert.ok(p.action('Vorschau kopieren'));
});

test('SSR preview denies revoked detail and late previews cannot reopen after edit or Escape', async () => {
  for (const cancel of ['edit', 'escape']) {
    const p = page({initialMatches: [initialDocument], lang: 'en'});
    p.open(0);
    await p.finish(initialDocument.ref, [], false);
    assert.equal(p.action('Copy preview'), undefined);
    assert.equal(p.part('rows').children[0].textContent, 'Preview unavailable.');
    p.open(0);
    const previous = p.requests.get(initialDocument.ref);
    if (cancel === 'edit') p.edit('Another query');
    else p.input.fire('keydown', {key: 'Escape'});
    assert.equal(previous.signal.aborted, true);
    assert.equal(p.preview.hidden, true);
    await p.finish(initialDocument.ref, rows);
    assert.equal(p.preview.hidden, true);
    assert.equal(p.part('rows').children.length, 0);
    assert.equal(p.action('Copy preview'), undefined);
  }
});

test('clearing an edited server query does not resurrect its previous document rows', () => {
  const p = page({initialMatches: [initialDocument]});
  p.edit('Other');
  p.input.fire('keydown', {key: 'Escape'});
  assert.equal(p.input.value, '');
  assert.equal(p.list.children.length, 0);
  assert.equal(p.list.hidden, true);
});

test('Enter after clearing or entering one character does not navigate but normal manual search remains available', () => {
  const p = page({initialMatches: [initialDocument]});
  p.edit('Other');
  p.input.fire('keydown', {key: 'Escape'});
  let prevented = 0;
  const enter = (isComposing = false) => p.input.fire('keydown', {
    key: 'Enter', isComposing, preventDefault() { prevented += 1; },
  });
  assert.equal(p.list.children.length, 0);
  enter();
  assert.equal(prevented, 1);
  p.edit('X');
  enter();
  assert.equal(prevented, 2);
  enter(true);
  assert.equal(prevented, 2);
  p.edit('Manual query');
  enter();
  assert.equal(prevented, 2);
});

test('a late live result is discarded after clearing the query', async () => {
  const p = page({initialMatches: [initialDocument], deferSearch: true});
  p.edit('Other');
  p.startSearch();
  p.edit('');
  assert.equal(p.delayedSearches[0].signal.aborted, true);
  await p.finishSearch([initialDocument, examples[1]]);
  assert.equal(p.list.children.length, 0);
  assert.equal(p.list.hidden, true);
});

test('a one-character query also clears server results rather than restoring them', () => {
  const p = page({initialMatches: [initialDocument]});
  p.edit('Other');
  p.edit('N');
  assert.equal(p.list.children.length, 0);
  assert.equal(p.list.hidden, true);
});

function collectionPage({scope, sessionValues = new Map(), legacy = new Map(), lang = 'de'} = {}) {
  const root = new Element(), input = new Element(), list = new Element();
  root.dataset = {quickApi: '/search', quickPreview: '/preview', quickCollection: '/collection',
    quickCollectionScope: scope, quickLang: lang};
  root.nodes.set('[data-quick-list]', list);
  root.nodes.set('[data-quick-preview-close]', new Element());
  const recents = new Element(), favorites = new Element();
  const recentSection = new Element(), favoriteSection = new Element();
  recents.closest = () => recentSection;
  favorites.closest = () => favoriteSection;
  root.nodes.set('[data-quick-recents-list]', recents);
  root.nodes.set('[data-quick-favorites-list]', favorites);
  const requests = [], windowEvents = new Map(), documentEvents = new Map(), legacyReads = [];
  let searchTimer, pendingSearch = [];
  const doc = {hidden: false, createElement: () => new Element(), querySelector: () => root,
    getElementById: id => id === 'quick-search-query' ? input : null,
    addEventListener: (event, fn) => documentEvents.set(event, fn)};
  const storage = values => ({getItem: key => values.get(key) || null, setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key)});
  const legacyStorage = storage(legacy);
  legacyStorage.getItem = key => {legacyReads.push(key); return legacy.get(key) || null;};
  const fetch = (value, options) => {
    const url = new URL(value, 'https://office.example');
    if (url.pathname === '/search') return Promise.resolve({ok: true, json: async () => ({matches: pendingSearch})});
    return new Promise(resolve => requests.push({url, options, resolve}));
  };
  vm.runInNewContext(script, {
    AbortController, URL, URLSearchParams, fetch, navigator: {},
    window: {location: {origin: 'https://office.example'}, localStorage: legacyStorage,
      sessionStorage: storage(sessionValues), setTimeout: fn => {searchTimer = fn; return 1;}, clearTimeout() {},
      addEventListener: (event, fn) => windowEvents.set(event, fn)}, document: doc,
  });
  const tick = () => new Promise(resolve => setImmediate(resolve));
  return {recents, favorites, recentSection, favoriteSection, requests, legacyReads, sessionValues, legacy, doc,
    event: name => windowEvents.get(name)?.(), visibility: () => documentEvents.get('visibilitychange')?.(),
    async finish(index, items, ok = true, returnedScope = scope) {
      requests[index].resolve({ok, json: async () => ({scope: returnedScope, items})});
      await tick();
    },
    async search(matches) {
      pendingSearch = matches;
      input.value = 'query';
      input.fire('input');
      searchTimer();
      await tick();
      return list.children[0];
    },
    blanks() { input.value = ''; input.fire('input'); },
  };
}

const collectionKey = 'quicksearch.collection.v2';
const refA = 'a'.repeat(32), refGone = 'b'.repeat(32), scopeA = '1'.repeat(64), scopeB = '2'.repeat(64);
const aRef = {kind: 'document', ref: refA};
const goneRef = {kind: 'document', ref: refGone};
const fresh = {...aRef, label: 'Fresh authorized fixture', url: '/documents/' + refA};

test('legacy raw metadata purged without read; same-login references require fresh permission-checked metadata', async () => {
  const legacy = new Map([
    ['quicksearch.recent.v1', JSON.stringify([{kind: 'document', label: 'Previous fixture title', url: '/previous'}])],
    ['quicksearch.fav.v1', JSON.stringify([{kind: 'document', label: 'Previous fixture favorite', url: '/previous-fav'}])],
  ]);
  const sessionValues = new Map([[collectionKey, JSON.stringify({scope: scopeA,
    recents: [{...aRef, label: 'Stale fixture title', url: '/stale'}, goneRef],
    favorites: [aRef, {kind: 'link', ref: 'bookmark_fixture'}]})]]);
  const p = collectionPage({scope: scopeA, sessionValues, legacy});
  assert.equal(legacy.size, 0);
  assert.deepEqual(p.legacyReads, []);
  assert.equal(p.recents.children.length, 0);
  assert.equal(p.favoriteSection.hidden, true);
  assert.equal(p.requests.length, 1);
  assert.equal(p.requests[0].options.headers['X-Quick-Search-Scope'], scopeA);
  assert.equal(p.requests[0].options.credentials, 'same-origin');
  assert.equal(p.requests[0].options.redirect, 'error');
  assert.equal(p.requests[0].options.cache, 'no-store');
  assert.deepEqual(p.requests[0].url.searchParams.getAll('entry'), ['document:' + refA, 'document:' + refGone, 'link:bookmark_fixture']);
  await p.finish(0, [fresh, {kind: 'document', ref: 'c'.repeat(32), label: 'Unrequested', url: '/wrong'},
    {kind: 'link', ref: 'bookmark_fixture', label: 'Invalid link', url: 'javascript:fixture'}]);
  assert.equal(p.recents.children.length, 1);
  assert.equal(p.recents.children[0].children[0].textContent, fresh.label);
  assert.equal(p.recents.children[0].attributes.href, fresh.url);
  assert.equal(p.favorites.children.length, 1);
  const stored = sessionValues.get(collectionKey);
  for (const value of ['Previous fixture', 'Stale fixture', 'Fresh authorized fixture', '/stale', '/documents/']) {
    assert.equal(stored.includes(value), false);
  }
  assert.deepEqual(JSON.parse(stored).recents, [aRef, goneRef]);
});

test('same-browser logout/back and stale response never restore cached collection labels; new scope starts empty', async () => {
  const sessionValues = new Map([[collectionKey, JSON.stringify({scope: scopeA, recents: [aRef], favorites: []})]]);
  const p = collectionPage({scope: scopeA, sessionValues});
  await p.finish(0, [fresh]);
  assert.equal(p.recents.children.length, 1);
  p.event('focus');
  assert.equal(p.recents.children.length, 0);
  p.event('pagehide');
  assert.equal(p.requests[1].options.signal.aborted, true);
  await p.finish(1, [fresh]);
  assert.equal(p.recents.children.length, 0);
  p.event('pageshow');
  await p.finish(2, [], false, scopeB);
  assert.equal(p.recentSection.hidden, true);
  p.doc.hidden = true;
  p.visibility();
  p.doc.hidden = false;
  p.visibility();
  await p.finish(3, [], true, scopeA); // permission now revoked
  assert.equal(p.recents.children.length, 0);
  const newLogin = collectionPage({scope: scopeB, sessionValues});
  assert.equal(newLogin.requests.length, 0);
  assert.equal(newLogin.recents.children.length, 0);
  assert.deepEqual(JSON.parse(sessionValues.get(collectionKey)), {scope: scopeB, recents: [], favorites: []});
  const oldCard = await p.search([fresh]);
  oldCard.byAttribute('data-quick-open').fire('click');
  assert.deepEqual(JSON.parse(sessionValues.get(collectionKey)), {scope: scopeB, recents: [], favorites: []});
  const newTab = collectionPage({scope: scopeA});
  assert.equal(newTab.requests.length, 0);
});

test('live result open and favorite store only validated references, not private labels or URLs', async () => {
  const p = collectionPage({scope: scopeA});
  const card = await p.search([fresh]);
  card.byAttribute('data-quick-open').fire('click');
  card.byAttribute('data-quick-fav').fire('click');
  assert.deepEqual(JSON.parse(p.sessionValues.get(collectionKey)),
    {scope: scopeA, recents: [aRef], favorites: [aRef]});
  const unsupported = await p.search([{kind: 'invoice', ref: refA, label: 'Invoice fixture', url: '/invoice/fixture'}]);
  unsupported.byAttribute('data-quick-open').fire('click');
  assert.equal(unsupported.byAttribute('data-quick-fav'), undefined);
  assert.deepEqual(JSON.parse(p.sessionValues.get(collectionKey)).recents, [aRef]);
});


const initialCase = {kind: 'case', ref: 'case1', label: 'Test', url: '/case-files/case1'};

test('clearing an edited server query does not resurrect its private case rows', () => {
  const p = page({initialMatches: [initialCase]});
  p.edit('Name:Other');
  p.input.fire('keydown', {key: 'Escape'});
  assert.equal(p.input.value, '');
  assert.equal(p.list.children.length, 0);
  assert.equal(p.list.hidden, true);
});

test('a late case result is discarded after clearing the query', async () => {
  const p = page({initialMatches: [initialCase], deferSearch: true});
  p.edit('Name:Other');
  p.startSearch();
  p.edit('');
  assert.equal(p.delayedSearches[0].signal.aborted, true);
  await p.finishSearch([initialCase, examples[1]]);
  assert.equal(p.list.children.length, 0);
  assert.equal(p.list.hidden, true);
});

test('a one-character query also clears case results rather than restoring them', () => {
  const p = page({initialMatches: [initialCase]});
  p.edit('Name:Other');
  p.edit('N');
  assert.equal(p.list.children.length, 0);
  assert.equal(p.list.hidden, true);
});
