import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/js/acoustic_media_share.js', import.meta.url), 'utf8');
const handlers = source.match(/  function showFastResult\([\s\S]*?\n  }\n\n  function showResult\([\s\S]*?\n  }/)[0];

function setup(fail) {
  const image = {hidden: true}, audio = {hidden: true}, save = {hidden: true};
  const ctx = vm.createContext({image, audio, save, Blob, verified: null, objectUrl: null,
    URL: {createObjectURL(blob) {
      assert.ok(blob instanceof Blob);
      if (fail) throw Error('url allocation failed');
      return 'blob:verified';
    }}});
  vm.runInContext(handlers, ctx);
  return ctx;
}

for (const kind of ['fast', 'slow']) {
  test(`${kind}: failed URL allocation publishes no verified state`, () => {
    const ctx = setup(true);
    const result = {bytes: Uint8Array.of(1), mime: 'image/png', name: 'test.png'};
    const sink = {kind: 'opfs'};
    assert.throws(() => kind === 'fast'
      ? ctx.showFastResult(new Blob([result.bytes]), result.mime, result.name, sink)
      : ctx.showResult(result), /url allocation failed/);
    assert.equal(ctx.verified, null);
    assert.equal(ctx.objectUrl, null);
    assert.equal(ctx.image.hidden, true);
    assert.equal(ctx.save.hidden, true);
  });

  test(`${kind}: successful URL allocation publishes checked result`, () => {
    const ctx = setup(false);
    const result = {bytes: Uint8Array.of(1), mime: 'image/png', name: 'test.png'};
    const sink = {kind: 'opfs'};
    if (kind === 'fast') ctx.showFastResult(new Blob([result.bytes]), result.mime, result.name, sink);
    else ctx.showResult(result);
    assert.equal(ctx.verified.mime, result.mime);
    assert.equal(ctx.verified.name, result.name);
    if (kind === 'fast') assert.equal(ctx.verified.sink, sink);
    else assert.equal(ctx.verified, result);
    assert.equal(ctx.objectUrl, 'blob:verified');
    assert.equal(ctx.image.src, 'blob:verified');
    assert.equal(ctx.image.hidden, false);
    assert.equal(ctx.save.href, 'blob:verified');
    assert.equal(ctx.save.hidden, false);
  });
}
