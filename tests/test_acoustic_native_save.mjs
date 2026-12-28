import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(process.env.ACOUSTIC_SAVE_SOURCE || new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const handler = source.match(/(?:  let nativeSavePending = false;\n)?  save\.addEventListener\('click',[\s\S]*?\n  }\);/)[0];

function setup(result, {native = true, german = false} = {}) {
  let click, prevented = 0;
  const calls = [];
  const context = vm.createContext({verified: result, status: {textContent: ''}, Uint8Array,
    btoa, msg: (de, en) => german ? de : en,
    window: native ? {SimpleOfficeAcousticMedia: {save: (...args) => calls.push(args)}} : {},
    save: {addEventListener(name, callback) { assert.equal(name, 'click'); click = callback; }}});
  vm.runInContext(handler, context);
  return {context, calls, prevented: () => prevented,
    click: () => click({preventDefault() { prevented++; }})};
}
const result = bytes => ({mime: 'image/png', blob: new Blob([bytes])});

test('Android saves verified fast blobs at the existing native size limit', async () => {
  const bytes = new Uint8Array(16 * 1024).fill(42), h = setup(result(bytes));
  await h.click();
  assert.equal(h.prevented(), 1);
  assert.deepEqual(h.calls, [['image/png', Buffer.from(bytes).toString('base64')]]);
});

test('reliable bytes still use the existing bridge without a blob read', async () => {
  const h = setup({mime: 'image/png', bytes: Uint8Array.of(1, 2, 3)});
  await h.click();
  assert.deepEqual(h.calls, [['image/png', 'AQID']]);
  assert.equal(h.prevented(), 1);
});

test('ordinary browser keeps the normal download behavior', async () => {
  const h = setup(result(Uint8Array.of(1)), {native: false});
  await h.click();
  assert.equal(h.prevented(), 0);
  assert.equal(h.calls.length, 0);
});

for (const german of [false, true]) {
  test(`oversized native result is not read or sent (${german ? 'DE' : 'EN'})`, async () => {
    const h = setup({mime: 'image/png', blob: {size: 16385, arrayBuffer() { assert.fail('must not read'); }}}, {german});
    await h.click();
    assert.equal(h.prevented(), 1);
    assert.equal(h.calls.length, 0);
    assert.match(h.context.status.textContent, /16 KiB/);
    assert.match(h.context.status.textContent, german ? /Browser/ : /browser/);
  });
}

test('duplicate click during read is ignored and a discarded result cannot be saved', async () => {
  let finish, reads = 0;
  const h = setup({mime: 'image/png', blob: {size: 1, arrayBuffer() {
    reads++; return new Promise(resolve => { finish = resolve; });
  }}});
  const pending = h.click();
  await h.click();
  assert.equal(reads, 1);
  h.context.verified = result(Uint8Array.of(2));
  finish(Uint8Array.of(1).buffer);
  await pending;
  assert.equal(h.calls.length, 0);
  await h.click();
  assert.deepEqual(h.calls, [['image/png', 'Ag==']]);
});

test('failed blob read keeps the result and permits a retry', async () => {
  let reads = 0;
  const original = {mime: 'image/png', blob: {size: 1, async arrayBuffer() {
    if (++reads === 1) throw Error('read failed');
    return Uint8Array.of(3).buffer;
  }}};
  const h = setup(original);
  await h.click();
  assert.match(h.context.status.textContent, /could not be opened/);
  assert.equal(h.context.verified, original);
  assert.equal(h.calls.length, 0);
  await h.click();
  assert.deepEqual(h.calls, [['image/png', 'Aw==']]);
});

test('unexpected blob length is rejected before the native call', async () => {
  const h = setup({mime: 'image/png', blob: {size: 1, async arrayBuffer() { return new ArrayBuffer(2); }}});
  await h.click();
  assert.equal(h.calls.length, 0);
  assert.match(h.context.status.textContent, /could not be opened/);
});
