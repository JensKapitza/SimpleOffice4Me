"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const bundle = fs.readFileSync(path.join(__dirname, "../static/js/interface_language.js"), "utf8");

function exercise(script, {withFetch = true, status = 204} = {}) {
  let handler;
  let reloads = 0;
  let posts = [];
  let dirty = [];
  const pending = {hidden: true}, error = {hidden: true}, attributes = new Map();
  class Form {
    action = "/documents/settings/language";
    matches(selector) { return selector === "[data-interface-language-change]"; }
    querySelector(selector) { return selector.includes("pending") ? pending : error; }
    getAttribute(key) { return attributes.get(key); }
    setAttribute(key, value) { attributes.set(key, value); }
    removeAttribute(key) { attributes.delete(key); }
  }
  const form = new Form();
  const document = {
    addEventListener(event, callback) { if (event === "submit") handler = callback; },
    querySelectorAll(selector) {
      assert.equal(selector, 'form[data-so-dirty="1"]');
      return dirty;
    },
  };
  const window = {location: {reload() { reloads += 1; }}};
  if (withFetch) window.fetch = async (target, options) => { posts.push([target, options]); return {status}; };
  const FormData = function(candidate) {
    assert.equal(candidate, form);
    return [["language", "en"], ["_csrf_token", "synthetic"]];
  };
  vm.runInNewContext(script, {document, window, HTMLFormElement: Form, FormData, URLSearchParams});
  return {
    form, pending, error, posts,
    get reloads() { return reloads; },
    async submit(forms) {
      dirty = forms;
      let prevented = false;
      await handler({target: form, preventDefault() { prevented = true; }});
      return prevented;
    },
  };
}

test("an unfinished receipt stops the preference POST and leaves the form alone", async () => {
  const view = exercise(bundle);
  const draft = {amount: "24.90", file: "synthetic.pdf"};
  assert.equal(await view.submit([draft, view.form]), true);
  assert.equal(view.pending.hidden, false);
  assert.equal(view.posts.length, 0);
  assert.equal(view.reloads, 0);
  assert.deepEqual(draft, {amount: "24.90", file: "synthetic.pdf"});
  assert.equal(await view.submit([view.form]), true);
  assert.equal(view.pending.hidden, true);
  assert.equal(view.posts.length, 1);
  assert.equal(view.posts[0][0], "/documents/settings/language");
  assert.equal(view.posts[0][1].body.toString(), "language=en&_csrf_token=synthetic");
  assert.equal(view.posts[0][1].mode, "same-origin");
  assert.equal(view.reloads, 1);
});

test("older clients stop with a dirty form but keep native submit when clean", async () => {
  const view = exercise(bundle, {withFetch: false});
  assert.equal(await view.submit([{}]), true);
  assert.equal(view.pending.hidden, false);
  assert.equal(await view.submit([]), false);
  assert.equal(view.pending.hidden, true);
  assert.equal(view.reloads, 0);
});

test("a failed clean save shows the existing error and does not reload", async () => {
  const view = exercise(bundle, {status: 403});
  assert.equal(await view.submit([]), true);
  assert.equal(view.pending.hidden, true);
  assert.equal(view.error.hidden, false);
  assert.equal(view.posts.length, 1);
  assert.equal(view.reloads, 0);
});
