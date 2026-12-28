const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const root = path.join(__dirname, "..", "static", "js");
const global = readFileSync(path.join(root, "global_ui.js"), "utf8");
const palette = readFileSync(path.join(root, "v3_command_palette.js"), "utf8");
const keyHandler = global.match(/  document\.addEventListener\("keydown", \(event\) => \{[\s\S]+?\n  \}\);/)[0];

function setup({withPalette = false, modalAvailable = true, withFallback = true, searchFetch, searchTimers = {clearTimeout, setTimeout}} = {}) {
  const calls = [];
  let active;
  let overlay = false;
  class Element extends EventTarget {
    constructor(name) { super(); this.name = name; this.isConnected = true; }
    focus() { active = this; calls.push("focus:" + this.name); }
    select() { calls.push("select:" + this.name); }
    matches() { return this.name === "fallback"; }
    blur() { active = doc.body; calls.push("blur:" + this.name); }
    children = [];
    dataset = {};
    replaceChildren() { this.children = []; }
    append(...children) { this.children.push(...children); }
    appendChild(child) { this.append(child); }
    querySelector() { return this.children[0]?.children[0] ?? null; }
    contains(item) { return item === input; }
  }
  const doc = new EventTarget();
  doc.createElement = name => new Element(name);
  doc.createDocumentFragment = () => new Element('fragment');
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
    window: {bootstrap: modalAvailable ? bootstrap : null, ...searchTimers,
      location: {origin: 'http://example.test', assign: url => calls.push('go:' + url)}},
    bootstrap, URL, AbortController, fetch: searchFetch,
    searchSelector: global.match(/const searchSelector = '([^']+)';/)[1],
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
  return {calls, press, input, modal, opener, fallback, list, status, editable: new Element("editor"),
    get active() { return active; }, otherModal(open) {overlay = open;},
    close(keepFocus = false) { if (!keepFocus) active = doc.body; overlay = false; modal.dispatchEvent(new Event("hidden.bs.modal")); }};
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

test("clearing or replacing a query removes old links and ignores late results", async () => {
  for (const replacement of ["", "anderer Text"]) {
    let timer;
    const queued = [];
    const f = setup({withPalette: true,
      searchTimers: {
        clearTimeout: () => { timer = undefined; },
        setTimeout: fn => { timer = fn; return 1; },
      },
      searchFetch: (_url, {signal}) => Promise.resolve({ok: true,
        json: () => new Promise(resolve => queued.push({resolve, signal})),
      }),
    });
    const setValue = value => {
      f.input.value = value;
      f.input.dispatchEvent(new Event("input"));
    };
    const enter = () => {
      const event = Object.assign(new Event("keydown", {cancelable: true}), {key: "Enter"});
      f.input.dispatchEvent(event);
      return event.defaultPrevented;
    };
    const row = {title: "Synthetische Rechnung", url: "/documents/example"};
    setValue("Rechnung");
    const first = timer();
    await new Promise(resolve => setImmediate(resolve));
    queued[0].resolve({results: [row]});
    await first;
    assert.equal(f.list.children.length, 1);
    setValue("neue Suche");
    const old = timer();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(queued.length, 2);
    setValue(replacement);
    assert.equal(queued[1].signal.aborted, true);
    assert.equal(f.list.children.length, 0);
    assert.equal(enter(), false);
    assert.equal(Boolean(timer), Boolean(replacement));
    queued[1].resolve({results: [row]});
    await old;
    assert.equal(f.list.children.length, 0);
    assert.equal(f.status.textContent, "");
  }
});

test("closing does not steal focus or target a detached launcher", () => {
  const detached = setup({withPalette:true});
  detached.press("k", {ctrlKey:true});
  detached.opener.isConnected = false;
  detached.close();
  assert.equal(detached.active.name, "body");
  assert.equal(detached.calls.includes("focus:opener"), false);
  assert.equal(detached.press("k", {metaKey:true}), true);
  assert.equal(detached.calls.filter(x => x === "show").length, 2);

  const moved = setup({withPalette:true});
  moved.press("k", {ctrlKey:true});
  moved.editable.focus();
  moved.close(true);
  assert.equal(moved.active, moved.editable);
  assert.equal(moved.calls.includes("focus:opener"), false);
});

test("Escape keeps ordinary local search focus without claiming native browser behavior", () => {
  for (const opts of [{}, {withPalette:true, modalAvailable:false}]) {
    const f = setup(opts);
    for (const fromShortcut of [false, true]) {
      f.opener.focus();
      if (fromShortcut) assert.equal(f.press("k", {ctrlKey:true}), true);
      else f.fallback.focus();
      f.fallback.value = "synthetic query";
      assert.equal(f.press("Escape", {}, f.fallback), false);
      assert.equal(f.active, f.fallback);
      assert.equal(f.fallback.value, "synthetic query");
      assert.equal(f.calls.includes("blur:fallback"), false);
    }
  }
});


// Run the actual deferred feature-help script, not a copy of the focus rule.
function featureHelpEntry({hash = "#feature-keyboard-help", search = "?help=keyboard", open = true,
  active = "body", modalOpen = false, navType = "navigate", summaryFirst = true} = {}) {
  const calls = [];
  const body = {}, html = {}, panel = {open}, editor = {}, other = {};
  const summary = {parentElement: panel, focus: options => {
    calls.push(["summary", options.preventScroll]); doc.activeElement = summary;
  }};
  panel.firstElementChild = summaryFirst ? summary : other;
  const hint = {append: () => {}};
  const help = {parentElement: panel, cloneNode: () => ({})};
  const doc = {
    body, documentElement: html, activeElement: {body, html, panel, summary, editor, other, none: null}[active],
    getElementById: id => ({"feature-keyboard-alt-hint": hint, "feature-keyboard-help": summary}[id]),
    querySelector: selector => selector === "#feature-keyboard-help-panel dl" ? help : (modalOpen ? {} : null),
    addEventListener: () => {},
  };
  const window = {location: {hash, search}, performance: {getEntriesByType: () => [{type: navType}]}, matchMedia: () => ({matches: true}), addEventListener: () => {},
    setTimeout: () => { throw Error("No delayed focus permitted"); }};
  vm.runInNewContext(readFileSync(path.join(root, "feature_keyboard_hint.js"), "utf8"),
    {document: doc, window, URLSearchParams, HTMLElement: class {}});
  return {calls, doc, summary};
}

test("explicit open keyboard-help initial entry focuses its native summary once", () => {
  for (const active of ["body", "html", "none"]) {
    const result = featureHelpEntry({active});
    assert.deepEqual(result.calls, [["summary", true]]);
    assert.equal(result.doc.activeElement, result.summary);
  }
});

test("ordinary, closed or differently anchored help and meaningful existing focus are untouched", () => {
  for (const options of [{hash: ""}, {hash: "#main-content"}, {search: ""}, {search: "?help=other"},
    {open: false}, {active: "editor"}, {active: "other"}, {active: "summary"}, {active: "panel"},
    {modalOpen: true}, {summaryFirst: false}, {search: "?help=keyboard&help=other"},
    {search: "?help=keyboard&help=keyboard"}, {navType: "reload"}, {navType: "back_forward"}]) {
    assert.deepEqual(featureHelpEntry(options).calls, []);
  }
});
