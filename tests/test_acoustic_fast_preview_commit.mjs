import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const start = source.indexOf('  function clearOutgoing()');
const end = source.indexOf("  file.addEventListener('change'", start);
assert.ok(start >= 0);
const section = source.slice(start, end < 0 ? undefined : end);

function fixture(existing, fail) {
  const original = {size: 90000}, old = {size: 8000}, next = {size: 4000};
  const revoked = [], selected = [];
  let click;
  const box = {
    outgoing: {hidden: !existing, src: existing ? 'blob:old' : 'empty'}, emptyOutgoing: 'empty',
    previewUrl: existing ? 'blob:old' : null, previewFile: existing ? old : null,
    previewDimensions: existing ? '160 x 80' : '', status: {textContent: ''},
    preparationRevision: 0, preparing: false,
    prepare: {disabled: false, addEventListener: (_event, handler) => { click = handler; }},
    file: {files: [original]}, budgetTarget: {value: 'quality'}, codec: {LIMIT: 16384},
    reduceImage: async () => ({file: next, dimensions: '80 x 40'}),
    URL: {
      createObjectURL: () => { if (fail) throw Error('allocation'); return 'blob:next'; },
      revokeObjectURL: url => revoked.push(url),
    },
    msg: (_de, en) => en,
    isFast: () => false,
    update: () => selected.push(box.previewFile || original),
  };
  vm.runInNewContext(section, box);
  return {box, click, revoked, selected, original, old, next};
}

test('failed preview URL retains the previous visible and selected copy', async () => {
  const f = fixture(true, true);
  await f.click();
  assert.equal(f.box.previewFile, f.old);
  assert.equal(f.box.previewUrl, 'blob:old');
  assert.equal(f.box.outgoing.src, 'blob:old');
  assert.equal(f.box.outgoing.hidden, false);
  assert.equal(f.box.previewDimensions, '160 x 80');
  assert.deepEqual(f.revoked, []);
  assert.equal(f.selected.at(-1), f.old);
  assert.equal(f.box.preparing, false);
  assert.match(f.box.status.textContent, /previous copy stays selected/i);
});

test('failed first preview URL leaves original selected and no hidden replacement', async () => {
  const f = fixture(false, true);
  await f.click();
  assert.equal(f.box.previewFile, null);
  assert.equal(f.box.previewUrl, null);
  assert.equal(f.box.outgoing.src, 'empty');
  assert.equal(f.box.outgoing.hidden, true);
  assert.equal(f.box.previewDimensions, '');
  assert.deepEqual(f.revoked, []);
  assert.equal(f.selected.at(-1), f.original);
  assert.equal(f.box.preparing, false);
  assert.match(f.box.status.textContent, /original stays selected/i);
});

test('successful replacement revokes only the old URL and selects visible new copy', async () => {
  const f = fixture(true, false);
  await f.click();
  assert.equal(f.box.previewFile, f.next);
  assert.equal(f.box.previewUrl, 'blob:next');
  assert.equal(f.box.outgoing.src, 'blob:next');
  assert.equal(f.box.outgoing.hidden, false);
  assert.equal(f.box.previewDimensions, '80 x 40');
  assert.deepEqual(f.revoked, ['blob:old']);
  assert.equal(f.selected.at(-1), f.next);
  assert.equal(f.box.preparing, false);
});
