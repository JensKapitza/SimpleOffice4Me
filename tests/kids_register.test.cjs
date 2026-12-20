"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const script = fs.readFileSync(path.join(__dirname, "../static/js/kids_register.js"), "utf8");

function element(dataset = {}) {
  const handlers = {}, attrs = {};
  return {
    dataset, attrs, hidden: false, disabled: false, textContent: "", focused: false,
    addEventListener(type, fn) { handlers[type] = fn; },
    fire(type, details = {}) {
      if (type === "click" && this.disabled) return;
      handlers[type]?.({ target: this, preventDefault() {}, ...details });
    },
    setAttribute(name, value) { attrs[name] = value; },
    removeAttribute(name) { delete attrs[name]; },
    focus() { this.focused = true; },
    matches() { return false; }
  };
}

function fixture(language = "de") {
  const root = element({ language }), controls = element(), finish = element(), clear = element();
  const next = element(), status = element(), number = element(), total = element(), shortcuts = element();
  const touch = element(), keyboard = element();
  touch.value = "touch";
  keyboard.value = "keyboard";
  touch.checked = true;
  const products = ["1", "2", "3", "1", "2", "3", "4", "2", "3"].map((registerAdd, i) => {
    const button = element({ registerAdd, registerKeyCode: String(i + 1) });
    button.key = element();
    button.querySelector = () => button.key;
    return button;
  });
  const rows = products.map(() => {
    const row = element();
    row.quantity = element();
    row.lineTotal = element();
    row.querySelector = selector => selector === "[data-register-quantity]" ? row.quantity : row.lineTotal;
    return row;
  });
  const targets = { controls, finish, clear, next, status, number, total, shortcuts };
  root.querySelector = selector => selector === '[data-register-mode][value="keyboard"]' ? keyboard :
    targets[selector.slice("[data-register-".length, -1)];
  root.querySelectorAll = selector => ({
    "[data-register-add]": products, "[data-register-row]": rows, "[data-register-mode]": [touch, keyboard],
  })[selector];
  vm.runInNewContext(script, { document: { querySelector(selector) {
    assert.equal(selector, "[data-kids-register]");
    return root;
  }}});
  return { controls, finish, clear, next, status, number, total, shortcuts, touch, keyboard, products, rows };
}

const qty = f => f.rows.slice(0, 3).map(row => row.quantity.textContent);
test("shared mode state, integer totals and isolated receipts", () => {
  const f = fixture();
  assert.equal(f.number.textContent, "1");
  assert.equal(f.finish.disabled, true);
  assert.equal(f.next.disabled, true);
  assert.equal(f.shortcuts.hidden, true);
  f.products[0].fire("click");
  f.controls.fire("keydown", { key: "2" });
  assert.deepEqual(qty(f), ["1", "0", "0"]);
  f.keyboard.checked = true;
  f.keyboard.fire("change");
  assert.equal(f.shortcuts.hidden, false);
  assert.equal(f.products[1].attrs["aria-keyshortcuts"], "2");
  f.controls.fire("keydown", { key: "2", target: f.keyboard });
  f.controls.fire("keydown", { key: "3" });
  assert.deepEqual(qty(f), ["1", "1", "1"]);
  assert.equal(f.total.textContent, "6\u00a0€");
  f.finish.fire("click");
  f.products[0].fire("click");
  f.controls.fire("keydown", { key: "1" });
  f.clear.fire("click");
  assert.deepEqual(qty(f), ["1", "1", "1"]);
  assert.equal(f.next.focused, true);
  f.next.fire("click");
  assert.equal(f.number.textContent, "2");
  assert.deepEqual(qty(f), ["0", "0", "0"]);
  assert.equal(f.products[0].focused, true);
});

test("clearing keeps the receipt, and shortcuts ignore repeats or modifiers", () => {
  const f = fixture("en");
  f.keyboard.checked = true;
  f.keyboard.fire("change");
  for (const flags of [{ repeat: true }, { ctrlKey: true }, { isComposing: true },
                        { target: { matches: () => true } }]) {
    f.controls.fire("keydown", { key: "3", ...flags });
  }
  assert.equal(f.total.textContent, "€0");
  for (let i = 0; i < 13; i++) f.products[2].fire("click");
  assert.deepEqual(qty(f), ["0", "0", "12"]);
  assert.equal(f.total.textContent, "€36");
  assert.equal(f.products[2].attrs["aria-disabled"], "true");
  f.clear.fire("click");
  assert.equal(f.number.textContent, "1");
  assert.equal(f.total.textContent, "€0");
  assert.equal(f.products[2].attrs["aria-disabled"], "false");
  assert(f.rows.every(row => row.hidden));
});

test("shortcuts and hints reach produce, fries and all nine articles", () => {
  const f = fixture();
  assert.equal(f.products.length, 9);
  assert(f.products.every(button => button.key.hidden));
  f.keyboard.checked = true;
  f.keyboard.fire("change");
  for (const key of ["4", "7", "9", "0"]) f.controls.fire("keydown", { key });
  assert.equal(f.total.textContent, "8\u00a0€");
  assert.deepEqual(f.rows.slice(3).map(row => row.quantity.textContent), ["1", "0", "0", "1", "0", "1"]);
  assert.equal(f.products[8].attrs["aria-keyshortcuts"], "9");
  assert.equal(f.products[6].key.hidden, false);
  f.touch.checked = true;
  f.touch.fire("change");
  f.controls.fire("keydown", { key: "9" });
  assert.equal(f.total.textContent, "8\u00a0€");
  assert(f.products.every(button => button.key.hidden));
});
