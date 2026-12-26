"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const bundle = fs.readFileSync(path.join(__dirname, "../static/js/mobile_viewport.js"), "utf8");

function measureViewport({height, scale, offsetTop = 0, focused = true, layoutHeight = 800, hasViewport = true}) {
  const values = {};
  const root = {clientHeight: layoutHeight, dataset: {}, style: {setProperty(name, value) { values[name] = value; }}};
  class Editable { matches() { return focused; } }
  const document = {documentElement: root, activeElement: new Editable(), addEventListener() {}};
  const window = {innerHeight: layoutHeight, addEventListener() {},
    visualViewport: hasViewport ? {height, scale, offsetTop, addEventListener() {}} : undefined};
  vm.runInNewContext(bundle, {document, window, HTMLElement: Editable});
  return [values["--so-keyboard-inset"], root.dataset.soKeyboardOpen ?? null,
    values["--so-visual-viewport-height"]];
}

test("pinch zoom and panning alone do not open the keyboard state", () => {
  assert.deepEqual(measureViewport({height: 400, scale: 2, offsetTop: 90}), ["0px", null, "400px"]);
});

test("a real viewport loss with a focused field still reserves keyboard space", () => {
  assert.deepEqual(measureViewport({height: 540, scale: 1, offsetTop: 10}), ["250px", "1", "540px"]);
  assert.deepEqual(measureViewport({height: 270, scale: 2, offsetTop: 60}), ["260px", "1", "270px"]);
});

test("unchanged height with a keyboard accessory and height loss without an editor do not set keyboard state", () => {
  assert.deepEqual(measureViewport({height: 800, scale: 1}), ["0px", null, "800px"]);
  assert.deepEqual(measureViewport({height: 500, scale: 1, focused: false}), ["0px", null, "500px"]);
});

test('page-zoom viewport proxy, zoom out and panning do not mark a keyboard', () => {
  assert.deepEqual(measureViewport({layoutHeight: 400, height: 400, scale: 1}), ['0px', null, '400px']);
  assert.deepEqual(measureViewport({height: 1600, scale: 0.5}), ['0px', null, '1600px']);
});
test('threshold, invalid-scale fallback and unavailable visual viewport preserve old IME behavior', () => {
  assert.deepEqual(measureViewport({height: 721, scale: 1}), ['0px', null, '721px']);
  assert.deepEqual(measureViewport({height: 720, scale: 1}), ['80px', '1', '720px']);
  for (const scale of [NaN, 0, undefined]) {
    assert.deepEqual(measureViewport({height: 540, scale, offsetTop: 10}), ['250px', '1', '540px']);
  }
  assert.deepEqual(measureViewport({height: 540, scale: 2, hasViewport: false}), ['0px', null, '800px']);
});
test('resize, focusout and focusin clear and restore only real normalized IME loss', () => {
  const values = {}, handlers = {}, frames = [], timers = [];
  let focused = true;
  const root = {clientHeight: 800, dataset: {}, style: {setProperty(k, v) { values[k] = v; }}};
  class Editable {
    matches() { return focused; }
    getBoundingClientRect() { return {top: 20, bottom: 40}; }
    scrollIntoView() {}
  }
  const viewport = {height: 400, scale: 2, offsetTop: 90,
    addEventListener(name, fn) { handlers['viewport:' + name] = fn; }};
  const document = {documentElement: root, activeElement: new Editable(),
    addEventListener(name, fn) { handlers['document:' + name] = fn; }};
  const window = {innerHeight: 800, visualViewport: viewport, addEventListener(name, fn) { handlers[name] = fn; },
    requestAnimationFrame(fn) { frames.push(fn); return frames.length; },
    setTimeout(fn) { timers.push(fn); return timers.length; }};
  vm.runInNewContext(bundle, {document, window, HTMLElement: Editable});
  const flush = () => { while (timers.length) timers.shift()(); while (frames.length) frames.shift()(); };
  const state = () => [values['--so-keyboard-inset'], root.dataset.soKeyboardOpen ?? null];
  assert.deepEqual(state(), ['0px', null]);
  Object.assign(viewport, {height: 270, offsetTop: 60}); handlers['viewport:resize'](); flush();
  assert.deepEqual(state(), ['260px', '1']);
  focused = false; handlers['document:focusout'](); flush(); assert.deepEqual(state(), ['0px', null]);
  focused = true; handlers['document:focusin'](); flush(); assert.deepEqual(state(), ['260px', '1']);
  Object.assign(viewport, {height: 400, offsetTop: 90}); handlers['viewport:resize'](); flush();
  assert.deepEqual(state(), ['0px', null]);
});
