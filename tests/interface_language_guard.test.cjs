"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const bundle = fs.readFileSync(path.join(__dirname, "../static/js/interface_language.js"), "utf8");

function exercise(script, {withFetch = true, status = 204, response = null} = {}) {
  let handler, beforeSubmit;
  let reloads = 0;
  let posts = [];
  let dirty = [];
  const inFlight = [];
  const pending = {hidden: true}, savingHint = {hidden: true}, error = {hidden: true}, saved = {hidden: true}, attributes = new Map();
  class Form {
    constructor(language = true) { this.language = language; }
    dataset = {};
    action = "/documents/settings/language";
    matches(selector) { return this.language && selector === "[data-interface-language-change]"; }
    querySelector(selector) { return selector.includes("saved-with-edits") ? saved : selector.includes("pending") ? pending : selector.includes("saving") ? savingHint : error; }
    getAttribute(key) { return attributes.get(key); }
    setAttribute(key, value) { attributes.set(key, value); }
    removeAttribute(key) { attributes.delete(key); }
  }
  const form = new Form();
  const document = {
    addEventListener(event, callback, capture) {
      if (event === "submit" && capture) beforeSubmit = callback;
      if (event === "submit" && !capture) handler = callback;
    },
    querySelectorAll(selector) {
      assert.match(selector, /data-so-dirty|data-so-async-save/);
      return [...(selector.includes('data-so-dirty') ? dirty : []), ...(selector.includes('data-so-async-save') ? inFlight : [])];
    },
  };
  const window = {location: {reload() { reloads += 1; }}};
  if (withFetch) window.fetch = async (target, options) => {
    posts.push([target, options]);
    return typeof response === "function" ? response() : (response ?? {status});
  };
  const FormData = function(candidate) {
    assert.equal(candidate, form);
    return [["language", "en"], ["_csrf_token", "synthetic"]];
  };
  vm.runInNewContext(script, {document, window, HTMLFormElement: Form, FormData, URLSearchParams});
  return {
    form, pending, savingHint, error, saved, posts,
    setDirty(forms) { dirty = forms; },
    setIntakeSaving(active) { inFlight.length = 0; if (active) inFlight.push(new Form(false)); },
    submitEditedOtherForm() {
      const other = new Form(false);
      other.dataset.soDirty = "1";
      beforeSubmit?.({target: other});
      delete other.dataset.soDirty;
      dirty = [];
    },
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

test("a saved language never reloads over edits made while waiting", async () => {
  let finish;
  const response = new Promise(resolve => { finish = resolve; });
  const view = exercise(bundle, {response});
  const attempt = view.submit([]);
  assert.equal(view.posts.length, 1);
  const draft = {amount: "24.90", file: "synthetic.pdf"};
  view.setDirty([draft]);
  finish({status: 204});
  assert.equal(await attempt, true);
  assert.equal(view.reloads, 0);
  assert.equal(view.saved.hidden, false);
  assert.deepEqual(draft, {amount: "24.90", file: "synthetic.pdf"});
  assert.equal(await view.submit([draft]), true);
  assert.equal(view.posts.length, 1);
  assert.equal(view.pending.hidden, true);
  assert.equal(view.saved.hidden, false);
});

test("a late language confirmation never reloads over a parallel unconfirmed submission", async () => {
  let finish;
  const response = new Promise(resolve => { finish = resolve; });
  const view = exercise(bundle, {response});
  const attempt = view.submit([]);
  view.submitEditedOtherForm(); // The generic guard clears it before persistence is known.
  finish({status: 204});
  assert.equal(await attempt, true);
  assert.equal(view.posts.length, 1);
  assert.equal(view.reloads, 0);
  assert.equal(view.saved.hidden, false);
});

test("language choice waits for an already active inventory save", async () => {
  const view = exercise(bundle);
  view.setIntakeSaving(true); // The document-level dirty flag is already cleared.
  assert.equal(await view.submit([]), true);
  assert.equal(view.pending.hidden, true);
  assert.equal(view.savingHint.hidden, false);
  assert.equal(view.posts.length, 0);
  assert.equal(view.reloads, 0);
  view.setIntakeSaving(false);
  assert.equal(await view.submit([{}]), true);
  assert.equal(view.savingHint.hidden, true);
  assert.equal(view.pending.hidden, false);
  assert.equal(view.posts.length, 0);
  assert.equal(await view.submit([]), true);
  assert.equal(view.posts.length, 1);
  assert.equal(view.reloads, 1);
});

test("a late failed language change preserves edits and offers a retry without a reload", async () => {
  const template = fs.readFileSync(path.join(__dirname, "../templates/documents/nav.html"), "utf8");
  const hint = template.split("\n").find(line => line.includes("data-interface-language-error"));
  assert.ok(hint);
  assert.match(hint, /Finish any unsaved edits, then try changing the language again/);
  assert.match(hint, /Schließe erst offene Änderungen ab und versuche dann erneut/);
  assert.doesNotMatch(hint, /reload|lade die seite neu/i);
  const blockedHint = template.split("\n").find(line => line.includes("data-interface-language-pending"));
  assert.ok(blockedHint);
  // A new dirty retry may follow an earlier unconfirmed POST. Do not claim
  // that the server-side preference definitely stayed unchanged.
  assert.doesNotMatch(blockedHint, /language was not changed|sprache wurde nicht geändert/i);

  let finish;
  const response = new Promise(resolve => { finish = resolve; });
  const view = exercise(bundle, {response});
  const attempt = view.submit([]);
  assert.equal(view.posts.length, 1);
  const draft = {amount: "24.90", file: "synthetic.pdf"};
  view.setDirty([draft]);
  finish({status: 503});

  assert.equal(await attempt, true);
  assert.equal(view.reloads, 0);
  assert.equal(view.error.hidden, false);
  assert.equal(view.saved.hidden, true);
  assert.deepEqual(draft, {amount: "24.90", file: "synthetic.pdf"});
  assert.equal(view.form.getAttribute("aria-busy"), undefined);
  assert.equal(await view.submit([draft]), true);
  assert.equal(view.posts.length, 1);
  assert.equal(view.pending.hidden, false);
});


test("an interrupted language response cannot discard a new draft and a clean explicit retry still works", async () => {
  let reject, requests = 0;
  const interrupted = new Promise((resolve, refuse) => { reject = refuse; });
  const view = exercise(bundle, {response: () => (++requests === 1 ? interrupted : {status: 204})});
  const attempted = view.submit([]);
  const draft = {amount: "73.91", attachment: "synthetic.txt", comment: "open draft"};
  view.setDirty([draft]);
  reject(new Error("synthetic response interrupted"));
  assert.equal(await attempted, true);
  assert.equal(view.error.hidden, false);
  assert.equal(view.reloads, 0);
  assert.equal(view.form.getAttribute("aria-busy"), undefined);
  assert.equal(await view.submit([draft]), true);
  assert.equal(view.posts.length, 1);
  assert.equal(view.pending.hidden, false);
  assert.equal(view.error.hidden, false);
  assert.deepEqual(draft, {amount: "73.91", attachment: "synthetic.txt", comment: "open draft"});
  assert.equal(await view.submit([]), true);
  assert.equal(view.posts.length, 2);
  assert.equal(view.posts[1][1].body.toString(), "language=en&_csrf_token=synthetic");
  assert.equal(view.error.hidden, true);
  assert.equal(view.pending.hidden, true);
  assert.equal(view.reloads, 1);
});
