import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const clearStart = source.indexOf('  function clearOutgoing()');
const clearEnd = source.indexOf("  prepare.addEventListener('click'", clearStart);
const changeStart = source.indexOf("  profileSelect?.addEventListener('change'");
const changeEnd = source.indexOf("  modeSelect?.addEventListener('change'", changeStart);
assert.ok(clearStart >= 0 && clearEnd > clearStart && changeStart >= 0 && changeEnd > changeStart);

function fixture(prepared = true, german = false) {
  const original = {size: 90000}, copy = {size: 8000};
  const revoked = [], selections = [];
  let change;
  const box = {
    outgoing: {hidden: !prepared, src: prepared ? 'blob:copy' : 'empty'}, emptyOutgoing: 'empty',
    previewUrl: prepared ? 'blob:copy' : null, previewFile: prepared ? copy : null,
    previewDimensions: prepared ? '160 x 80' : '', status: {textContent: prepared ? 'Prepared' : 'Existing status'},
    preparationRevision: 0, preparing: false,
    URL: {revokeObjectURL: url => revoked.push(url)},
    profileSelect: {addEventListener: (_event, handler) => { change = handler; }},
    msg: (de, en) => german ? de : en,
    update: () => selections.push(box.previewFile || original),
  };
  vm.runInNewContext(source.slice(clearStart, clearEnd) + source.slice(changeStart, changeEnd), box);
  return {box, change, revoked, selections, original};
}

test('changing profile releases the prepared preview before selecting the original', () => {
  const f = fixture(); f.change();
  assert.equal(f.box.outgoing.hidden, true);
  assert.equal(f.box.outgoing.src, 'empty');
  assert.equal(f.box.previewUrl, null);
  assert.equal(f.box.previewFile, null);
  assert.equal(f.box.previewDimensions, '');
  assert.deepEqual(f.revoked, ['blob:copy']);
  assert.deepEqual(f.selections, [f.original]);
  assert.match(f.box.status.textContent, /original/i);
});

test('repeated switches do not revoke twice and leave the original selected', () => {
  const f = fixture(true, true); f.change(); f.change();
  assert.deepEqual(f.revoked, ['blob:copy']);
  assert.deepEqual(f.selections, [f.original, f.original]);
  assert.match(f.box.status.textContent, /Original/);
});

test('switching without a prepared preview preserves unrelated status', () => {
  const f = fixture(false); f.change();
  assert.deepEqual(f.revoked, []);
  assert.deepEqual(f.selections, [f.original]);
  assert.equal(f.box.status.textContent, 'Existing status');
});
