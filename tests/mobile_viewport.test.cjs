"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const bundle = fs.readFileSync(path.join(__dirname, "../static/js/mobile_viewport.js"), "utf8");

function measureViewport({height, scale, offsetTop = 0, focused = true}) {
  const values = {};
  const root = {clientHeight: 800, dataset: {}, style: {setProperty(name, value) { values[name] = value; }}};
  class Editable { matches() { return focused; } }
  const document = {documentElement: root, activeElement: new Editable(), addEventListener() {}};
  const window = {innerHeight: 800, addEventListener() {},
    visualViewport: {height, scale, offsetTop, addEventListener() {}}};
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
