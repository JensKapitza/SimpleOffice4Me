const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const root = path.join(__dirname, "..", "static", "js");
const global = readFileSync(path.join(root, "global_ui.js"), "utf8");
const palette = readFileSync(path.join(root, "v3_command_palette.js"), "utf8");
const keyHandler = global.match(/  document\.addEventListener\("keydown", \(event\) => \{[\s\S]+?\n  \}\);/)[0];

function setup({withPalette = false, modalAvailable = true, withFallback = true} = {}) {
  const calls = [];
  let active;
  let overlay = false;
  class Element extends EventTarget {
    constructor(name) { super(); this.name = name; this.isConnected = true; }
    focus() { active = this; calls.push("focus:" + this.name); }
    select() { calls.push("select:" + this.name); }
    replaceChildren() {}
    contains(item) { return item === input; }
  }
  const doc = new EventTarget();
  doc.body = new Element("body");
  const opener = new Element("opener");
  const input = new Element("palette");
  const fallback = new Element("fallback");
  const modal = new Element("modal");
  const status = new Element("status");
  const list = new Element("list");
  active = opener;
  Object.defineProperty(doc, "activeElement", {get() { return active; }});
  doc.getElementById = () => withPalette ? modal : null;
  doc.querySelectorAll = () => [];
  doc.querySelector = () => overlay ? modal : null;
  modal.querySelector = q => q.includes("input") ? input : q.includes("status") ? status : list;
  const bootstrap = {Modal: class {
    show() {
      calls.push("show");
      overlay = true;
      modal.dispatchEvent(new Event("shown.bs.modal"));
    }
  }};
  const context = {
    document: doc, CustomEvent: Event, HTMLElement: Element, HTMLInputElement: Element,
    window: {bootstrap: modalAvailable ? bootstrap : null, clearTimeout, setTimeout}, bootstrap,
    isEditable: el => !!el?.editable, searchInputs: () => withFallback ? [fallback] : [],
  };
  vm.runInNewContext(keyHandler, context);
  if (withPalette) vm.runInNewContext(palette, context);
  function press(key, mods = {}, target = opener) {
    const event = new Event("keydown", {cancelable: true});
    Object.assign(event, {key, ...mods});
    Object.defineProperty(event, "composedPath", {value: () => [target]});
    doc.dispatchEvent(event);
    return event.defaultPrevented;
  }
  return {calls, press, input, modal, opener, fallback, editable: new Element("editor"),
    get active() { return active; }, otherModal(open) {overlay = open;},
    close() { active = doc.body; overlay = false; modal.dispatchEvent(new Event("hidden.bs.modal")); }};
}

test("global search claims the shortcut once; closing restores the invoking focus", () => {
  const f = setup({withPalette:true});
  assert.equal(f.press("k", {ctrlKey:true}), true);
  assert.deepEqual(f.calls, ["show", "focus:palette"]);
  assert.equal(f.press("/", {repeat:true}), false);
  f.close();
  assert.equal(f.active, f.opener);
  assert.equal(f.press("/", {shiftKey:true}), true);
  assert.equal(f.calls.filter(x => x === "show").length, 2);
});

test("local search takes over only if the global palette is unavailable", () => {
  for (const opts of [{}, {withPalette:true, modalAvailable:false}]) {
    const f = setup(opts);
    assert.equal(f.press("/", {shiftKey:true}), true);
    assert.equal(f.active, f.fallback);
    assert.deepEqual(f.calls, ["focus:fallback", "select:fallback"]);
  }
  assert.equal(setup({withFallback:false}).press("k", {metaKey:true}), false);
});

test("editors, open dialogs, reserved modifiers and composing keys are left alone", () => {
  const f = setup({withPalette:true});
  f.editable.editable = true;
  assert.equal(f.press("/", {}, f.editable), false);
  f.editable.focus();
  assert.equal(f.press("k", {ctrlKey:true}), false);
  f.opener.focus();
  assert.equal(f.press("k", {ctrlKey:true, shiftKey:true}), false);
  assert.equal(f.press("/", {altKey:true}), false);
  assert.equal(f.press("/", {getModifierState: () => true}), false);
  assert.equal(f.press("/", {isComposing:true}), false);
  assert.equal(f.press("/", {keyCode:229}), false);
  f.otherModal(true);
  assert.equal(f.press("k", {metaKey:true}), false);
  assert.equal(f.calls.includes("show"), false);
});
