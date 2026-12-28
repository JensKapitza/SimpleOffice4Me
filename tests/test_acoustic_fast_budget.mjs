import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const start = source.indexOf('  function formatDuration(');
const end = source.indexOf('  function clearResult(', start);
assert.ok(start >= 0 && end > start);
const LIMIT = 100 * 1024 * 1024;

function fixture(size, german, fastProfile = true, mode = 'qam16') {
  const box = Object.fromEntries(['hintFast', 'hintSlow', 'send', 'receive', 'stop', 'resume',
    'discard', 'retained', 'budgetTarget', 'band', 'repeat', 'profileSelect', 'modeSelect',
    'probeSend', 'probeListen', 'prepare', 'budget'].map(key => [key, {}]));
  const calls = [];
  Object.assign(box, {
    file: {files: [{size, type: 'image/png'}]}, previewFile: null, previewDimensions: '',
    active: null, preparing: false, partial: null, isFast: () => fastProfile,
    envComplete: () => true, fastMode: () => mode, msg: (de, en) => german ? de : en,
    fast: {LIMIT_FAST: LIMIT, duration: (...args) => { calls.push(args); return 16000; }},
    codec: {LIMIT: 16 * 1024, duration: () => 30},
  });
  box.repeat.value = '1';
  vm.runInNewContext(source.slice(start, end) + '\nupdate();', box);
  return {box, calls};
}

for (const german of [true, false]) {
  test(`fast preflight distinguishes calculated duration and rate (${german ? 'DE' : 'EN'})`, () => {
    for (const mode of ['qam16', 'qpsk']) {
      const {box, calls} = fixture(LIMIT, german, true, mode);
      assert.equal(box.send.disabled, false);
      assert.deepEqual(calls, [[LIMIT, mode]]);
      assert.match(box.budget.textContent, german ? /Berechnete Signalzeit.*rechnerisch/ : /Calculated sound time.*theoretical/);
      assert.match(box.budget.textContent, mode === 'qam16' ? /QAM-16/ : /QPSK/);
    }
  });
  test(`fast byte limit is expressed in MiB (${german ? 'DE' : 'EN'})`, () => {
    for (const size of [0, LIMIT + 1]) {
      const {box, calls} = fixture(size, german);
      assert.equal(box.send.disabled, true);
      assert.deepEqual(calls, []);
      assert.match(box.budget.textContent, /100 MiB/);
    }
  });
  test(`reliable timing stays unchanged (${german ? 'DE' : 'EN'})`, () => {
    const {box, calls} = fixture(1024, german, false);
    assert.equal(box.send.disabled, false);
    assert.deepEqual(calls, []);
    assert.equal(box.budget.textContent, german ? '1024 Byte · ca. 30 Sekunden Signal' : '1024 bytes · about 30 seconds of sound');
  });
}

const template = readFileSync(new URL('../templates/quick_share/_acoustic_media.html', import.meta.url), 'utf8');
test('fast profile describes an estimate rather than measured throughput in both languages', () => {
  const option = template.match(/<option value="fast">[^\n]+/)[0];
  const hint = template.match(/<p class="small" data-media-hint-fast hidden>[^\n]+/)[0];
  assert.match(option, /100 MiB.*100 MiB/);
  assert.match(hint, /100 MiB.*calculated.*not measured.*100 MiB.*berechnet.*nicht gemessen/);
  assert.match(hint, /no resume.*Keine Fortsetzung/);
});
