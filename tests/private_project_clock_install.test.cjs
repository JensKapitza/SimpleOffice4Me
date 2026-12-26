"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const script = fs.readFileSync(path.join(__dirname, "../static/js/private-project-clock-install.js"), "utf8");

function fixture(onClock = true) {
  const page = {};
  const actions = {};
  const document = {getElementById: () => onClock ? button : null};
  const summary = {focus() { document.activeElement = summary; }};
  const button = {
    hidden: true,
    addEventListener(name, callback) { actions[name] = callback; },
    closest: () => ({querySelector: () => summary}),
  };
  vm.runInNewContext(script, {
    document, window: {addEventListener(name, callback) { page[name] = callback; }},
    console: {warn() {}},
  });
  return {page, actions, document, button, summary};
}

test("unrelated and stop-only pages bind no install controls", () => {
  const {page, actions} = fixture(false);
  assert.deepEqual(Object.keys(page), []);
  assert.deepEqual(Object.keys(actions), []);
});

test("installation needs one explicit click and returns focus to the guide", async () => {
  const {page, actions, document, button, summary} = fixture();
  let asked = 0;
  let prevented = false;
  assert.equal(button.hidden, true);
  page.beforeinstallprompt({
    preventDefault() { prevented = true; },
    async prompt() { asked += 1; },
  });
  assert.equal(prevented, true);
  assert.equal(button.hidden, false);
  assert.equal(asked, 0);
  document.activeElement = button;
  await actions.click();
  await actions.click();
  assert.equal(asked, 1);
  assert.equal(button.hidden, true);
  assert.equal(document.activeElement, summary);
});

test("an installed or rejected prompt is never reused", async () => {
  const {page, actions, button} = fixture();
  page.beforeinstallprompt({preventDefault() {}, async prompt() { throw new Error("disabled"); }});
  await actions.click();
  assert.equal(button.hidden, true);
  let asked = 0;
  page.beforeinstallprompt({preventDefault() {}, async prompt() { asked += 1; }});
  assert.equal(button.hidden, false);
  page.appinstalled();
  await actions.click();
  assert.equal(asked, 0);
  assert.equal(button.hidden, true);
});
