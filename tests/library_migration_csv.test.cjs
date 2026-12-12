'use strict';
const {readFileSync} = require('node:fs');
const {runInNewContext} = require('node:vm');
const {test} = require('node:test');
const assert = require('node:assert/strict');

const source = readFileSync('static/js/library_migration_csv.js', 'utf8');
const flush = () => new Promise(setImmediate);

function element() {
  return Object.assign(new EventTarget(), {
    dataset: {}, children: [], textContent: '', value: '', disabled: false, hidden: false, checked: false,
    setAttribute() {},
    append(item) { this.children.push(item); },
    replaceChildren(...items) { this.children = items; },
    reportValidity() { return !this.required || !!this.value; },
    click() { this.dispatchEvent(new Event('click')); },
    change() { this.dispatchEvent(new Event('change')); },
  });
}

function setup() {
  const items = new Map();
  const find = name => {
    if (!items.has(name)) items.set(name, element());
    return items.get(name);
  };
  const form = element();
  const field = (name, aliases) => Object.assign(element(), {dataset: {csvField: name, csvAliases: aliases}});
  const title = Object.assign(field('title', 'Titel|printed_title'), {required: true});
  const id = field('copy_key', 'ID');
  const pageCount = field('page_count', 'Page count|Seitenzahl|page_count');
  const file = {size: 65, name: 'books.csv'};
  form.dataset = {endpoint: '/library/import/books.csv', maxBytes: 1024};
  form.elements = {file: Object.assign(element(), {files: [file]}), delimiter: Object.assign(element(), {value: 'comma'}),
    source: Object.assign(element(), {value: 'books'}), _csrf_token: {value: 'authorized-test-session'}};
  form.querySelector = selector => find(selector.slice(10, -1));
  find('mapping').querySelectorAll = () => [title, id, pageCount];
  const pending = [];
  runInNewContext(source, {
    document: {querySelector: () => form, createElement: element},
    FormData: Map,
    fetch(url, options) { return new Promise(resolve => pending.push({url, options, resolve})); },
  });
  async function reply(json, ok = true) {
    const current = pending.shift();
    assert.equal(current.url, '/library/import/books.csv');
    assert.equal(current.options.credentials, 'same-origin');
    assert.equal(current.options.body.get('file'), file);
    current.resolve({ok, json: async () => json});
    await flush();
    return current.options.body;
  }
  async function headings() {
    find('headers').click();
    assert.equal((await reply({headers: ['printed_title', 'ID']})).get('action'), 'headers');
    assert.equal(title.value, 'printed_title');
    assert.equal(id.value, 'ID');
  }
  return {form, find, title, id, pageCount, pending, reply, headings};
}

const book = {line: 5, state: 'new', values: {title: '<b>Buch</b>'}};
const sample = (requires = false) => ({token: 'signed-preview-test', summary: {new: 1, invalid: requires ? 1 : 0},
  rows: [book], requires_valid_only: requires});

test('one file selection carries through mapping, read-only preview and explicit confirmation', async () => {
  const c = setup();
  await c.headings();
  c.find('preview').click();
  const preview = await c.reply(sample());
  assert.equal(preview.get('action'), 'preview');
  assert.deepEqual(JSON.parse(preview.get('mapping')), {title: 'printed_title', copy_key: 'ID'});
  assert.equal(preview.has('confirm'), false);
  assert.equal(c.find('rows').children[0].children[1].textContent, '<b>Buch</b>');
  assert.equal(c.find('commit').disabled, false);
  c.find('commit').click();
  c.find('commit').click();
  assert.equal(c.pending.length, 1);
  const confirmed = await c.reply({summary: {created: 1}});
  assert.equal(confirmed.get('confirm'), '1');
  assert.equal(confirmed.get('preview_token'), 'signed-preview-test');
  assert.equal(c.find('status').textContent, '1 angelegt');
  assert.equal(c.find('review').hidden, true);
});

test('conflicting input requires explicit choice and mapping changes invalidate preview', async () => {
  const c = setup();
  await c.headings();
  c.find('preview').click();
  await c.reply(sample(true));
  assert.equal(c.find('valid-box').hidden, false);
  assert.equal(c.find('commit').disabled, true);
  c.find('commit').click();
  assert.equal(c.pending.length, 0);
  c.find('valid-only').checked = true;
  c.find('valid-only').change();
  assert.equal(c.find('commit').disabled, false);
  c.title.change();
  assert.equal(c.find('review').hidden, true);
  c.find('commit').click();
  assert.equal(c.pending.length, 0);

  c.find('preview').click();
  await c.reply(sample(true));
  c.find('valid-only').checked = true;
  c.find('valid-only').change();
  c.find('commit').click();
  assert.equal((await c.reply({error: 'preview_required'}, false)).get('valid_only'), '1');
  assert.match(c.find('status').textContent, /Vorschau.*abgelaufen/);
  assert.equal(c.find('review').hidden, true);
});

test('page count is mapped and shown as text in the preview', async () => {
  const c = setup();
  c.find('headers').click();
  await c.reply({headers: ['printed_title', 'ID', 'Page count']});
  assert.equal(c.pageCount.value, 'Page count');
  c.find('preview').click();
  const response = sample();
  response.rows = [{...book, values: {...book.values, page_count: '<245>'}}];
  const body = await c.reply(response);
  assert.equal(JSON.parse(body.get('mapping')).page_count, 'Page count');
  assert.equal(c.find('rows').children[0].children[4].textContent, '<245>');
});
