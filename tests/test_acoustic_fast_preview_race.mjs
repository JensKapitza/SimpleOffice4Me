import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const start = source.indexOf('  function clearOutgoing()');
const marker = "  modeSelect?.addEventListener('change', update);";
const end = source.indexOf(marker, start);
assert.ok(start >= 0 && end > start);
const section = source.slice(start, end + marker.length);

function fixture() {
  const original = {size: 90000}, replacement = {size: 91000};
  const events = {}, pending = [], urls = [], revoked = [];
  const element = name => ({addEventListener: (_event, handler) => { events[name] = handler; }});
  const box = {
    outgoing: {hidden: true, src: 'empty'}, emptyOutgoing: 'empty',
    previewUrl: null, previewFile: null, previewDimensions: '', status: {textContent: 'initial'},
    preparationRevision: 0, preparing: false,
    prepare: {...element('prepare'), disabled: false},
    file: {...element('file'), files: [original]},
    profileSelect: {...element('profile'), value: 'slow'}, repeat: element('repeat'), modeSelect: element('mode'),
    budgetTarget: {value: 'quality'}, codec: {LIMIT: 16384},
    reduceImage: input => new Promise((resolve, reject) => pending.push({input, resolve, reject})),
    URL: {
      createObjectURL: file => { urls.push(file); return `blob:${urls.length}`; },
      revokeObjectURL: url => revoked.push(url),
    },
    msg: (_de, en) => en,
    isFast: () => box.profileSelect.value === 'fast',
    update: () => { box.prepare.disabled = box.preparing || box.isFast(); },
  };
  vm.runInNewContext(section, box);
  const result = file => ({file, dimensions: '80 x 40'});
  return {box, events, pending, urls, revoked, original, replacement, result};
}

test('changing selected file cancels an outstanding copy; old completion cannot replace newer work', async () => {
  const f = fixture();
  const old = f.events.prepare();
  f.box.file.files = [f.replacement];
  f.events.file();
  assert.equal(f.box.preparing, false);
  const current = f.events.prepare();
  assert.equal(f.pending.length, 2);
  assert.equal(f.pending[1].input, f.replacement);
  f.pending[0].resolve(f.result({size: 4000}));
  await old;
  assert.equal(f.box.preparing, true);
  assert.equal(f.box.previewFile, null);
  assert.deepEqual(f.urls, []);
  const next = {size: 5000};
  f.pending[1].resolve(f.result(next));
  await current;
  assert.equal(f.box.previewFile, next);
  assert.equal(f.box.outgoing.src, 'blob:1');
  assert.equal(f.box.preparing, false);
  assert.deepEqual(f.urls, [next]);
});

test('switching profiles twice invalidates the earlier preparation even with the same original', async () => {
  const f = fixture();
  const old = f.events.prepare();
  f.box.profileSelect.value = 'fast'; f.events.profile();
  f.box.profileSelect.value = 'slow'; f.events.profile();
  f.pending[0].resolve(f.result({size: 4000}));
  await old;
  assert.equal(f.box.previewFile, null);
  assert.equal(f.box.outgoing.hidden, true);
  assert.deepEqual(f.urls, []);
  assert.equal(f.box.preparing, false);
});

test('file changed before change event is dispatched cannot publish a stale copy', async () => {
  const f = fixture();
  const old = f.events.prepare();
  f.box.file.files = [f.replacement];
  f.pending[0].resolve(f.result({size: 4000}));
  await old;
  assert.equal(f.box.previewFile, null);
  assert.deepEqual(f.urls, []);
  assert.equal(f.box.preparing, false);
});

test('late rejection cannot overwrite status or release a newer preparation', async () => {
  const f = fixture();
  const old = f.events.prepare();
  f.box.file.files = [f.replacement]; f.events.file();
  const current = f.events.prepare();
  f.box.status.textContent = 'new status';
  f.pending[0].reject(Error('decode'));
  await old;
  assert.equal(f.box.status.textContent, 'new status');
  assert.equal(f.box.preparing, true);
  const next = {size: 5000};
  f.pending[1].resolve(f.result(next)); await current;
  assert.equal(f.box.previewFile, next);
  assert.equal(f.box.preparing, false);
});

test('fast profile selected before change event cannot publish a slow copy', async () => {
  const f = fixture();
  const old = f.events.prepare();
  f.box.profileSelect.value = 'fast';
  f.pending[0].resolve(f.result({size: 4000}));
  await old;
  assert.equal(f.box.previewFile, null);
  assert.deepEqual(f.urls, []);
  assert.equal(f.box.prepare.disabled, true);
});
