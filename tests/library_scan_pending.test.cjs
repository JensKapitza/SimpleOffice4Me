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

function scanner(language = "de") {
  const requests = [];
  const statusReads = [];
  const actions = [];
  let serverSession = active;
  let id = 0;
  let nextAction, nextRead;
  const bookInput = element(), bulkScanButton = element(), selected = element();
  const recoveryButton = element(), cameraButton = element();
  const status = element(), sessionStatus = element(), history = element();
  let pendingView;
  selected.value = "shelf-1";
  selected.options = [{value: "shelf-1"}];
  bookInput.value = "book-a";
  const buttons = Object.fromEntries(["start", "pause", "resume", "finish"].map(key => [key, element()]));
  const document = {activeElement: null, createElement: element, getElementById(key) {
    return {"bulk-status": status, "bulk-history": history, "bulk-scan-book": bulkScanButton}[key];
  }};
  for (const control of [bookInput, selected, recoveryButton, sessionStatus, ...Object.values(buttons)]) {
    control.focus = () => { document.activeElement = control; };
  }
  const fetch = (url, options) => {
    if (url === "/assign") return new Promise((resolve, reject) => requests.push({options, resolve, reject}));
    if (url === "/session" && (!options.method || options.method === "GET")) {
      statusReads.push({session: serverSession, options});
      if (nextRead) { const result = nextRead; nextRead = null; return result; }
      return Promise.resolve(json({session: serverSession}));
    }
    const action = options.body.get("action");
    actions.push(action);
    if (nextAction) { const result = nextAction; nextAction = null; return result; }
    return Promise.resolve(json({session: action === "finish" ? null : {...active, status: action === "pause" ? "paused" : "active"}}));
  };
  const window = {confirm: () => true, crypto: {randomUUID: () => "scan-" + ++id},
    SimpleOfficeI18n: {text: (de, en) => language === "en" ? en : de}};
  const FormData = class extends Map { append(key, value) { this.set(key, value); } };
  const context = vm.createContext({window, fetch, FormData, document, csrf: "fixture", bookInput,
    selected, bulkScanButton, safeDom: {
      alertNode: message => message,
      renderAssignedBook: (target, _history, data) => target.replaceChildren(data.label),
      renderCaptureLink: target => target.replaceChildren("capture"),
      renderCopyChoice: (target, pending, choose, cancel) => {
        pendingView = {pending: {...pending}, choose, cancel}; target.replaceChildren("pending-choice");
      },
    }});
  vm.runInContext(readFileSync(join(__dirname, "../static/js/library_scan_session.js"), "utf8"), context);
  context.scanController = window.SimpleOfficeLibraryScanSession.create({url: "/session", csrf: "fixture",
    location: selected, input: bookInput, scanButton: bulkScanButton, status: sessionStatus, history, buttons, recoveryButton, cameraButton});
  context.scanController.accept(active);
  const template = readFileSync(join(__dirname, "../templates/library/index.html"), "utf8");
  const block = template.slice(template.indexOf("  let pendingCopy = null;"), template.indexOf("  let stream = null, scanTimer"));
  const source = block.replace("{{ url_for('library.assign_book')|tojson }}", "'/assign'");
  vm.runInContext(source + "\n globalThis.cameraAssign = assignBook;", context);
  return {requests, statusReads, actions, bookInput, bulkScanButton, buttons, status, sessionStatus, history,
    recoveryButton, cameraButton, selected, focused: () => document.activeElement,
    setServerSession: value => { serverSession = value; },
    enter: () => bookInput.event("keydown", {key: "Enter"}),
    camera: () => context.cameraAssign(),
    pendingView: () => pendingView,
    replaceSession: value => context.scanController.accept(value),
    delayAction: promise => { nextAction = promise; },
    delayRead: promise => { nextRead = promise; }};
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


function deferred() {
  let resolve, reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return {promise, resolve, reject};
}

const confirmedA = {...active, assigned: 1, total: 1,
  recent: [{outcome: "assigned", display_id: "A", name: "Synthetic book A"}]};

for (const action of ["pause", "finish"]) {
  for (const timing of ["assignment-first", "action-first"]) {
    for (const failure of ["http-503", "network-ack-lost"]) {
      test(`lifecycle ${action} ${failure}, ${timing}: no silent stale session after confirmed A`, async t => {
        const ui = scanner();
        const assign = ui.camera();
        const lifecycle = deferred();
        ui.delayAction(lifecycle.promise);
        const pending = ui.buttons[action].event("click");
        ui.bookInput.value = "book-b";
        // The server already recorded A exactly once. Failure 503 leaves a
        // running session. In the network case, the server completed pause/
        // finish but the browser receives no acknowledgement.
        const authoritative = failure === "http-503" ? confirmedA
          : action === "pause" ? {...confirmedA, status: "paused"} : null;
        ui.setServerSession(authoritative);
        const acknowledgeA = () => ui.requests[0].resolve(json({...success, scan_session: confirmedA}));
        const failLifecycle = () => {
          if (failure === "http-503") {
            lifecycle.resolve({ok: false, status: 503,
              json: async () => { throw new SyntaxError("Service unavailable is not JSON"); }});
          } else {
            lifecycle.reject(new TypeError("Failed to fetch"));
          }
        };
        if (timing === "assignment-first") {
          acknowledgeA(); await assign;
          assert.equal(ui.bulkScanButton.disabled, true);
          failLifecycle(); await pending;
        } else {
          failLifecycle(); await pending;
          assert.equal(ui.statusReads.length, 0, "GET started before the assignment settled");
          assert.equal(ui.bookInput.disabled, true);
          assert.equal(ui.cameraButton.disabled, true);
          assert.equal(Object.values(ui.buttons).every(button => button.disabled), true);
          // While A is still pending, B cannot be sent by any input path.
          await ui.camera();
          assert.equal(ui.requests.length, 1);
          acknowledgeA(); await assign;
        }
        // Neither A nor lifecycle mutation may be automatically replayed.
        assert.equal(ui.requests.length, 1);
        assert.deepEqual(ui.actions, [action]);
        assert.equal(ui.requests[0].options.body.get("book_code"), "book-a");
        assert.equal(ui.bookInput.value, "book-b");
        const observation = {
          sessionStatus: ui.sessionStatus.textContent,
          history: ui.history.children.map(row => row.textContent),
          scanStatus: ui.status.children,
          inputDisabled: ui.bookInput.disabled,
          scanDisabled: ui.bulkScanButton.disabled,
          statusReads: ui.statusReads.length,
        };
        t.diagnostic(JSON.stringify(observation));
        const locked = observation.inputDisabled && observation.scanDisabled;
        assert.equal(ui.statusReads.length, 1, "exactly one authoritative read after both answers");
        assert.equal(ui.statusReads[0].options.method, "GET");
        assert.equal(ui.statusReads[0].options.cache, "no-store");
        const recovered = ui.statusReads.length > 0;
        // A genuine status read can reveal either active A=1, paused A=1,
        // or a completed session, depending on the authoritative response.
        // Without a read, it is only safe to leave scanning explicitly
        // locked with a visible way to recover/check the unknown state.
        if (recovered) {
          if (authoritative === null) {
            assert.match(observation.sessionStatus, /Keine Scan-Sitzung aktiv/);
            assert.equal(locked, true);
          } else {
            assert.match(observation.sessionStatus, /1 Scans/);
            assert.match(observation.history.join(" "), /Synthetic book A/);
            assert.equal(locked, authoritative.status !== "active");
          }
        } else {
          assert.equal(locked, true, "No authoritative reread: scanning reopened with unknown/stale session");
          assert.match([observation.sessionStatus, ...observation.scanStatus].join(" "),
            /[Ss]tatus.*[Pp]rüf|[Nn]euladen|[Ee]rneut|[Uu]nklar|[Uu]nbekannt/);
          await ui.camera();
          assert.equal(ui.requests.length, 1);
        }
      });
    }
  }
}


const tick = () => new Promise(resolve => setImmediate(resolve));
for (const language of ["de", "en"]) {
  for (const getFailure of ["503", "network", "malformed"]) {
    test(`unavailable status read locks all controls and supports a read-only retry (${language}, ${getFailure})`, async () => {
      const ui = scanner(language);
      const assignment = ui.camera();
      const lifecycle = deferred();
      const read = deferred();
      ui.delayAction(lifecycle.promise);
      ui.delayRead(read.promise);
      const pausing = ui.buttons.pause.event("click");
      ui.bookInput.value = "book-b";
      lifecycle.reject(new TypeError("lost lifecycle acknowledgement"));
      await pausing;
      assert.equal(ui.statusReads.length, 0);
      assert.equal(ui.recoveryButton.hidden, true);
      assert.equal(ui.bulkScanButton.disabled, true);
      assert.equal(ui.cameraButton.disabled, true);
      assert.equal(Object.values(ui.buttons).every(button => button.disabled), true);
      ui.requests[0].resolve(json({...success, scan_session: confirmedA}));
      await tick();
      assert.equal(ui.statusReads.length, 1);
      assert.equal(ui.recoveryButton.hidden, true);
      assert.equal(ui.bookInput.disabled, true);
      assert.equal(ui.selected.disabled, true);
      await ui.recoveryButton.event("click");
      await ui.buttons.resume.event("click");
      await ui.camera();
      assert.equal(ui.statusReads.length, 1);
      assert.deepEqual(ui.actions, ["pause"]);
      assert.equal(ui.requests.length, 1);
      if (getFailure === "503") read.resolve({ok:false, status:503, json:async () => ({})});
      else if (getFailure === "network") read.reject(new TypeError("no response"));
      else read.resolve(json({session: {status:"active"}})); // Missing session identity: not authoritative.
      await assignment;
      assert.equal(ui.bookInput.value, "book-b");
      assert.equal(ui.recoveryButton.hidden, false);
      assert.equal(ui.recoveryButton.disabled, false);
      assert.equal(ui.bulkScanButton.disabled, true);
      assert.equal(ui.cameraButton.disabled, true);
      assert.equal(Object.values(ui.buttons).every(button => button.disabled), true);
      assert.match(ui.sessionStatus.textContent, language === "de"
        ? /Sitzungsstatus unklar.*Scannen gesperrt.*Status erneut prüfen/
        : /Session status unknown.*Scanning is locked.*check the status again/);

      // Explicit GET only; double retry cannot duplicate the read or mutate.
      const retry = deferred();
      ui.delayRead(retry.promise);
      const recovering = ui.recoveryButton.event("click");
      await ui.recoveryButton.event("click");
      assert.equal(ui.statusReads.length, 2);
      assert.equal(ui.recoveryButton.hidden, true);
      assert.equal(ui.cameraButton.disabled, true);
      retry.resolve(json({session: {...confirmedA, status: "paused"}}));
      await recovering;
      assert.equal(ui.recoveryButton.hidden, true);
      assert.equal(ui.bookInput.disabled, true);
      assert.equal(ui.bulkScanButton.disabled, true);
      assert.equal(ui.buttons.resume.hidden, false);
      assert.equal(ui.buttons.resume.disabled, false);
      assert.match(ui.history.children.map(row => row.textContent).join(" "), /Synthetic book A/);
      assert.equal(ui.bookInput.value, "book-b");
      assert.equal(ui.requests.length, 1);
      assert.deepEqual(ui.actions, ["pause"]);
      assert.ok(ui.statusReads.every(read => read.options.method === "GET" && !read.options.body));
    });
  }
}

test("denied status read cannot unlock or accept a stale body; later explicit authorized retry preserves B and uses current identity", async () => {
  const ui = scanner("en");
  const assignment = ui.camera();
  const lifecycle = deferred();
  ui.delayAction(lifecycle.promise);
  const pausing = ui.buttons.pause.event("click");
  ui.bookInput.value = "book-b";
  // A denial carrying stale session-shaped JSON is not authoritative.
  const denied = {ok: false, status: 403, json: async () => ({session: confirmedA, error: "Synthetic denial details"})};
  ui.delayRead(Promise.resolve(denied));
  lifecycle.reject(new TypeError("lost lifecycle acknowledgement"));
  await pausing;
  ui.requests[0].resolve(json({...success, scan_session: confirmedA}));
  await assignment;
  assert.equal(ui.statusReads.length, 1);
  assert.match(ui.sessionStatus.textContent, /Session status unknown.*Scanning is locked/);
  assert.doesNotMatch(ui.sessionStatus.textContent, /Synthetic denial details/);
  assert.equal(ui.bookInput.value, "book-b");
  assert.equal(ui.bookInput.disabled, true);
  assert.equal(ui.cameraButton.disabled, true);
  assert.equal(ui.recoveryButton.hidden, false);
  for (const button of Object.values(ui.buttons)) await button.event("click");
  await ui.camera();
  await ui.enter();
  assert.equal(ui.requests.length, 1);
  assert.deepEqual(ui.actions, ["pause"]);
  // A repeated authorization denial does not loop or replay any POST.
  ui.delayRead(Promise.resolve(denied));
  await ui.recoveryButton.event("click");
  assert.equal(ui.statusReads.length, 2);
  assert.equal(ui.recoveryButton.hidden, false);
  assert.equal(ui.bulkScanButton.disabled, true);
  assert.equal(ui.bookInput.value, "book-b");
  assert.deepEqual(ui.actions, ["pause"]);
  // Once access is restored, the server may have started a different
  // session at the same shelf. Only the next explicit B scan can assign.
  ui.setServerSession({...active, session_id:"fixture-current", assigned:0,total:0});
  await ui.recoveryButton.event("click");
  assert.equal(ui.statusReads.length, 3);
  assert.ok(ui.statusReads.every(read => read.options.method === "GET" && !read.options.body
    && read.options.credentials === "same-origin" && read.options.redirect === "error"));
  assert.equal(ui.recoveryButton.hidden, true);
  assert.equal(ui.bulkScanButton.disabled, false);
  assert.match(ui.sessionStatus.textContent, /0 scans/);
  assert.equal(ui.requests.length, 1);
  assert.equal(ui.bookInput.value, "book-b");
  const b = ui.camera();
  assert.equal(ui.requests.length, 2);
  assert.equal(ui.requests[1].options.body.get("scan_session_id"), "fixture-current");
  assert.equal(ui.requests[1].options.body.get("book_code"), "book-b");
  assert.notEqual(ui.requests[0].options.body.get("scan_id"), ui.requests[1].options.body.get("scan_id"));
  ui.requests[1].resolve(json({...success, scan_session:{...active,session_id:"fixture-current",assigned:1,total:1}}));
  await b;
  assert.equal(ui.bookInput.value, "");
});

for (const language of ["de", "en"]) {
  test(`explicit keyboard recovery returns focus to retry after 503 then active scan (${language})`, async () => {
    const ui = scanner(language);
    ui.delayAction(Promise.resolve({ok:false, status:503, json:async () => ({})}));
    ui.delayRead(Promise.resolve({ok:false, status:503, json:async () => ({})}));
    await ui.buttons.pause.event("click");
    ui.bookInput.value = "book-b";
    ui.recoveryButton.focus();
    const read = deferred();
    ui.delayRead(read.promise);
    const recovering = ui.recoveryButton.event("click");
    assert.equal(ui.focused(), ui.sessionStatus, "keep focus on visible status while recovery button is hidden");
    read.resolve({ok:false, status:503, json:async () => ({})});
    await recovering;
    assert.equal(ui.focused(), ui.recoveryButton);
    await ui.recoveryButton.event("click");
    assert.equal(ui.focused(), ui.bookInput);
    assert.equal(ui.bookInput.value, "book-b");
    assert.deepEqual(ui.actions, ["pause"]);
    assert.equal(ui.requests.length, 0);
  });
}

test("explicit recovery focuses resume or start without replay; deliberate focus change is respected", async () => {
  for (const state of [null, {...active, status:"paused"}, active]) {
    const ui = scanner();
    ui.delayAction(Promise.resolve({ok:false, status:503, json:async () => ({})}));
    ui.delayRead(Promise.resolve({ok:false, status:503, json:async () => ({})}));
    await ui.buttons.pause.event("click");
    ui.recoveryButton.focus();
    const read = deferred();
    ui.delayRead(read.promise);
    const recovering = ui.recoveryButton.event("click");
    if (state === active) ui.selected.focus(); // explicit user navigation during GET
    read.resolve(json({session:state}));
    await recovering;
    assert.equal(ui.focused(), state === active ? ui.selected : state === null ? ui.buttons.start : ui.buttons.resume);
    assert.deepEqual(ui.actions, ["pause"]);
    assert.equal(ui.requests.length, 0);
  }
});


const ownCopies = [{object_id: "11111111-1111-4111-8111-111111111111", display_id: "1", name: "A", location: "B"},
  {object_id: "22222222-2222-4222-8222-222222222222", display_id: "2", name: "A", location: "C"}];
const ambiguous = {status: 409, ok: false, json: async () => ({ok:false, ambiguous:true, choices:ownCopies, error:"Bitte wählen"})};

test("shared code remains pending until explicit choice, using original scan ID and preserving next input", async () => {
  const ui = scanner();
  const first = ui.camera();
  assert.match(ui.status.children[0], /Offen: book-a/);
  ui.requests[0].resolve(ambiguous);
  await first;
  ui.bookInput.value = "book-b";
  await ui.enter();
  assert.equal(ui.requests.length, 1);
  assert.equal(ui.pendingView().pending.code, "book-a");
  const choose = ui.pendingView().choose(ownCopies[1].object_id);
  assert.equal(ui.requests.length, 2);
  assert.equal(ui.requests[1].options.body.get("book_code"), "book-a");
  assert.equal(ui.requests[1].options.body.get("selected_copy_id"), ownCopies[1].object_id);
  assert.equal(ui.requests[0].options.body.get("scan_id"), ui.requests[1].options.body.get("scan_id"));
  ui.requests[1].resolve(json(success));
  await choose;
  assert.equal(ui.bookInput.value, "book-b");
});

test("lost selected-copy acknowledgement only allows explicit retry of original choice and scan identity", async () => {
  const ui = scanner("en");
  const first = ui.camera(); ui.requests[0].resolve(ambiguous); await first;
  const choice = ui.pendingView().choose(ownCopies[1].object_id);
  ui.requests[1].reject(new Error("ack lost")); await choice;
  assert.equal(ui.pendingView().pending.uncertain, true);
  assert.equal(ui.pendingView().pending.chosen, ownCopies[1].object_id);
  assert.equal(ui.requests.length, 2);
  await ui.pendingView().choose(ownCopies[0].object_id);
  assert.equal(ui.requests.length, 2);
  ui.bookInput.value = "book-b";
  const retry = ui.pendingView().choose(ownCopies[1].object_id);
  assert.equal(ui.requests.length, 3);
  assert.equal(ui.requests[2].options.body.get("scan_id"), ui.requests[0].options.body.get("scan_id"));
  ui.requests[2].resolve(json({ok:true, replayed:true, scan_session:success.scan_session})); await retry;
  assert.equal(ui.bookInput.value, "book-b");
});

test("pending choice cannot cross into a new session and can be cancelled without POST", async () => {
  const ui = scanner();
  const first = ui.camera(); ui.requests[0].resolve(ambiguous); await first;
  ui.replaceSession({...active, session_id:"fixture-new"});
  await ui.pendingView().choose(ownCopies[0].object_id);
  assert.equal(ui.requests.length, 1);
  assert.equal(ui.pendingView().pending.stale, true);
  ui.pendingView().cancel();
  assert.equal(ui.requests.length, 1);
  ui.bookInput.value = "book-b";
  const next = ui.camera();
  assert.equal(ui.requests[1].options.body.get("scan_session_id"), "fixture-new");
  assert.equal(ui.requests[1].options.body.get("book_code"), "book-b");
  ui.requests[1].resolve(json(success)); await next;
});

test("missing replay restores capture link and preserves later input", async () => {
  const ui = scanner("en");
  const a = ui.camera();
  ui.bookInput.value = "book-b";
  ui.requests[0].resolve({status:404,ok:false,json:async()=>({ok:false,replayed:true,not_found:true,capture_url:"/inventory",scan_session:success.scan_session})});
  await a;
  assert.equal(ui.status.children[0],"capture");
  assert.equal(ui.bookInput.value,"book-b");
});
test("unknown selected-copy replay does not claim success or resubmit", async () => {
  const ui = scanner("en");
  const first = ui.camera(); ui.requests[0].resolve(ambiguous); await first;
  const choice = ui.pendingView().choose(ownCopies[1].object_id);
  ui.requests[1].reject(new Error("ack lost")); await choice;
  ui.bookInput.value = "book-b";
  const retry = ui.pendingView().choose(ownCopies[1].object_id);
  ui.requests[2].resolve({status:409,ok:false,json:async()=>({ok:false,replay_unknown:true,error:"Unknown",scan_session:success.scan_session})});
  await retry;
  assert.equal(ui.pendingView().pending.stale,true);
  assert.equal(ui.bookInput.value,"book-b");
  await ui.enter();
  await ui.pendingView().choose(ownCopies[1].object_id);
  assert.equal(ui.requests.length,3);
  ui.pendingView().cancel();
  assert.equal(ui.requests.length,3);
});
