const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const script = fs.readFileSync(path.join(__dirname, '../static/js/document_reader.js'), 'utf8');

function reader({highlight = false} = {}) {
  const requests = [];
  const dom = {};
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
  const root = {dataset: {format: 'pdf', documentVersion: 'v1', savedLocator: '{"page":1}',
    pageCount: '5', pdfUrl: '/book.pdf'}, querySelectorAll: () => [], dispatchEvent() {},
    querySelector: selector => ({'[data-reader-find]': form, '[data-reader-pdf-frame]': frame})[selector] || null};
  vm.runInNewContext(script, {
    document: Object.assign(dom, {getElementById: () => root, querySelector: () => null, createElement: element,
      createTextNode: value => ({textContent: value})}),
    window: {navigator: {}, location: new URL('http://localhost/reader'), addEventListener() {}},
    URL, Headers, setTimeout() {}, clearTimeout() {}, CustomEvent: class {},
    fetch: (url, options) => new Promise(resolve => requests.push({url, data: JSON.parse(options.body), resolve})),
  });
  return {parts, frame, requests, dom, start() {
    parts.query.value = 'word';
    form.submit({preventDefault() {}});
  }, async reply(index, body) {
    requests[index].resolve(new Response(JSON.stringify(body)));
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
