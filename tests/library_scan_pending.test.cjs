const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {test} = require("node:test");
const vm = require("node:vm");

function element() {
  const handlers = new Map();
  return {value: "", disabled: false, hidden: false, options: [], children: [],
    focus() {}, addEventListener(name, callback) { handlers.set(name, callback); },
    event(name, detail = {}) { return handlers.get(name)?.({preventDefault() {}, ...detail}); },
    replaceChildren(...children) { this.children = children; },
    append(...children) { this.children.push(...children); },
  };
}

const active = {session_id: "fixture-a", status: "active", location_id: "shelf-1", recent: []};
const json = payload => ({ok: true, json: async () => payload});

function scanner() {
  const requests = [];
  let id = 0;
  let nextAction;
  const bookInput = element(), bulkScanButton = element(), selected = element();
  const status = element(), sessionStatus = element(), history = element();
  selected.value = "shelf-1";
  selected.options = [{value: "shelf-1"}];
  bookInput.value = "book-a";
  const buttons = Object.fromEntries(["start", "pause", "resume", "finish"].map(key => [key, element()]));
  const document = {createElement: element, getElementById(key) {
    return {"bulk-status": status, "bulk-history": history, "bulk-scan-book": bulkScanButton}[key];
  }};
  const fetch = (url, options) => {
    if (url === "/assign") return new Promise((resolve, reject) => requests.push({options, resolve, reject}));
    const action = options.body.get("action");
    if (nextAction) { const result = nextAction; nextAction = null; return result; }
    return Promise.resolve(json({session: action === "finish" ? null : {...active, status: action === "pause" ? "paused" : "active"}}));
  };
  const window = {confirm: () => true, crypto: {randomUUID: () => "scan-" + ++id}};
  const FormData = class extends Map { append(key, value) { this.set(key, value); } };
  const context = vm.createContext({window, fetch, FormData, document, csrf: "fixture", bookInput,
    selected, bulkScanButton, safeDom: {
      alertNode: message => message,
      renderAssignedBook: (target, _history, data) => target.replaceChildren(data.label),
      renderCaptureLink: target => target.replaceChildren("capture"),
    }});
  vm.runInContext(readFileSync(join(__dirname, "../static/js/library_scan_session.js"), "utf8"), context);
  context.scanController = window.SimpleOfficeLibraryScanSession.create({url: "/session", csrf: "fixture",
    location: selected, input: bookInput, scanButton: bulkScanButton, status: sessionStatus, history, buttons});
  context.scanController.accept(active);
  const template = readFileSync(join(__dirname, "../templates/library/index.html"), "utf8");
  const block = template.slice(template.indexOf("  const assignBook = async"), template.indexOf("  let stream = null, scanTimer"));
  const source = block.replace("{{ url_for('library.assign_book')|tojson }}", "'/assign'");
  vm.runInContext(source + "\n globalThis.cameraAssign = assignBook;", context);
  return {requests, bookInput, bulkScanButton, buttons, status, sessionStatus,
    enter: () => bookInput.event("keydown", {key: "Enter"}),
    camera: () => context.cameraAssign(),
    delayAction: promise => { nextAction = promise; }};
}
const success = {ok: true, label: "assigned-a", scan_session: {...active, assigned: 1, total: 1}};

test("two Enter presses and camera callback cannot submit the same pending assignment", async () => {
  const ui = scanner();
  const a = ui.enter();
  const duplicate = ui.enter();
  const camera = ui.camera();
  const count = ui.requests.length;
  for (const request of ui.requests) request.resolve(json(success));
  await Promise.all([a, duplicate, camera]);
  assert.equal(count, 1);
});

test("a later input survives the acknowledgement and receives its own scan identity", async () => {
  const ui = scanner();
  const a = ui.camera();
  ui.bookInput.value = "book-b";
  ui.requests[0].resolve(json(success));
  await a;
  assert.equal(ui.bookInput.value, "book-b");
  const b = ui.camera();
  assert.equal(ui.requests.length, 2);
  assert.equal(ui.requests[0].options.body.get("book_code"), "book-a");
  assert.equal(ui.requests[1].options.body.get("book_code"), "book-b");
  assert.notEqual(ui.requests[0].options.body.get("scan_id"), ui.requests[1].options.body.get("scan_id"));
  ui.requests[1].resolve(json({...success, label: "assigned-b"}));
  await b;
  assert.equal(ui.bookInput.value, "");
});

test("an uncertain network result releases the lock but keeps the entered code", async () => {
  const ui = scanner();
  const a = ui.camera();
  ui.requests[0].reject(new Error("network"));
  await a;
  assert.equal(ui.bookInput.value, "book-a");
  assert.equal(ui.bulkScanButton.disabled, false);
  assert.match(ui.status.children[0], /Netzwerkfehler/);
});

for (const action of ["pause", "finish"]) {
  test("late assignment acknowledgement cannot undo confirmed " + action, async () => {
    const ui = scanner();
    const a = ui.camera();
    await ui.buttons[action].event("click");
    ui.requests[0].resolve(json(success));
    await a;
    assert.equal(ui.bookInput.disabled, true);
    assert.equal(ui.bulkScanButton.disabled, true);
    assert.equal(ui.buttons.resume.hidden, action !== "pause");
    assert.equal(ui.buttons.start.hidden, action !== "finish");
  });
}

test("a regular current acknowledgement updates the session and clears its own code", async () => {
  const ui = scanner();
  const a = ui.camera();
  ui.requests[0].resolve(json(success));
  await a;
  assert.match(ui.sessionStatus.textContent, /1 Scans/);
  assert.equal(ui.bookInput.value, "");
  assert.equal(ui.bulkScanButton.disabled, false);
});

test("assignment lock does not reopen scanning while a lifecycle response is pending", async () => {
  const ui = scanner();
  const a = ui.camera();
  let confirmPause;
  ui.delayAction(new Promise(resolve => { confirmPause = resolve; }));
  const pausing = ui.buttons.pause.event("click");
  ui.requests[0].resolve(json(success));
  await a;
  assert.equal(ui.bulkScanButton.disabled, true);
  ui.bookInput.value = "book-b";
  await ui.camera();
  assert.equal(ui.requests.length, 1);
  confirmPause(json({session: {...active, status: "paused"}}));
  await pausing;
  assert.equal(ui.bookInput.disabled, true);
  await ui.buttons.resume.event("click");
  assert.equal(ui.bulkScanButton.disabled, false);
  assert.equal(ui.bookInput.value, "book-b");
});
