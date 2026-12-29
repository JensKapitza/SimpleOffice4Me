import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(process.env.ACOUSTIC_SAVE_SOURCE || new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const handler = source.match(/  let nativeSavePending = false;\n  save\.addEventListener\('click',[\s\S]*?\n  }\);/)[0];
const chunk = 16 * 1024;
function setup(result, {fail = '', streaming = true} = {}) {
  const calls = [], digest = createHash('sha256');
  let click, position = 0;
  const native = {save() { assert.fail('legacy save must not receive large data'); }};
  if (streaming) Object.assign(native, {
    beginStream(mime, size, hash) { calls.push(['begin', mime, size, hash]); return 'session'; },
    appendStream(id, offset, encoded) {
      assert.equal(id, 'session'); assert.equal(offset, position);
      const bytes = Buffer.from(encoded, 'base64');
      assert.ok(bytes.length > 0 && bytes.length <= chunk);
      position += bytes.length; digest.update(bytes); calls.push(['append', offset]);
      return fail !== 'append';
    },
    finishStream(id) { calls.push(['finish', id]); return fail !== 'finish'; },
    cancelStream(id) { calls.push(['cancel', id]); }
  });
  const context = vm.createContext({verified: result, status: {textContent: ''}, Uint8Array, btoa,
    msg: (_de, en) => en, window: {SimpleOfficeAcousticMedia: native},
    save: {addEventListener(_name, callback) { click = callback; }}});
  vm.runInContext(handler, context);
  return {context, calls, digest, click: () => click({preventDefault() {}})};
}
function media(bytes) {
  return {mime: 'image/png', blob: new Blob([bytes]), hash: createHash('sha256').update(bytes).digest()};
}

test('native stream sends original verified bytes and digest in bounded chunks', async () => {
  const bytes = Buffer.alloc(1024 * 1024 + 7, 37), result = media(bytes), h = setup(result);
  await h.click();
  assert.deepEqual(h.calls[0], ['begin', result.mime, bytes.length, result.hash.toString('hex')]);
  assert.deepEqual(h.calls.at(-1), ['finish', 'session']);
  assert.equal(h.calls.filter(c => c[0] === 'append').length, Math.ceil(bytes.length / chunk));
  assert.equal(h.digest.digest('hex'), result.hash.toString('hex'));
});

test('duplicate click and replacement during a chunk read cancel the old session', async () => {
  let resolve;
  const result = {mime: 'image/png', hash: Buffer.alloc(32), blob: {size: chunk + 1,
    slice() { return {arrayBuffer() { return new Promise(r => { resolve = r; }); }}; }}};
  const h = setup(result), pending = h.click();
  await h.click();
  h.context.verified = null;
  resolve(new ArrayBuffer(chunk)); await pending;
  assert.deepEqual(h.calls.map(c => c[0]), ['begin', 'cancel']);
});

for (const fail of ['append', 'finish']) test(`native ${fail} failure cancels without success`, async () => {
  const h = setup(media(Buffer.alloc(chunk + 1)), {fail});
  await h.click();
  assert.deepEqual(h.calls.at(-1), ['cancel', 'session']);
  assert.match(h.context.status.textContent, /could not be opened/);
});

test('old bridge, missing digest and oversized stream stay blocked', async () => {
  const result = media(Buffer.alloc(chunk + 1));
  for (const h of [setup(result, {streaming: false}), setup({...result, hash: undefined}),
    setup({...result, blob: {size: 100 * 1024 * 1024 + 1}})]) {
    await h.click(); assert.deepEqual(h.calls, []); assert.match(h.context.status.textContent, /16 KiB/);
  }
});
