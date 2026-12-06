const assert = require("node:assert/strict");
const {test} = require("node:test");
const {install, safePeerUrl} = require("../static/js/federation_browser_diagnostics.js");

function harness({fetchImpl, confirmResult = true, setTimeoutImpl = setTimeout, clearTimeoutImpl = clearTimeout, origin = "https://peer.example", userAgent = "Browser", assignImpl, openImpl} = {}) {
  const listeners = new Map();
  const status = {dataset: {peerBrowserStatus: "peer-a"}, textContent: "Client: ungeprüft"};
  const manualStatus = {dataset: {peerManualStatus: "peer-a"}, textContent: "Manuell: ungeprüft"};
  const buttons = [
    {dataset: {peerOpen: "peer-a", peerUrl: "https://peer.example/base"}},
    {dataset: {peerBrowserCheck: "peer-a", peerUrl: "https://peer.example/base"}},
    {dataset: {peerManualConfirm: "peer-a", peerManualOutcome: "reachable", peerConfirmUrl: "/admin/federation/peers/peer-a/diagnostics/manual", peerConfirmCsrf: "csrf-token"}},
    {dataset: {peerManualConfirm: "peer-a", peerManualOutcome: "unreachable", peerConfirmUrl: "/admin/federation/peers/peer-a/diagnostics/manual", peerConfirmCsrf: "csrf-token"}},
  ].map(button => {
    const element = {...button};
    element.addEventListener = (event, listener) => listeners.set(element, listener);
    return element;
  });
  const document = {
    querySelectorAll(selector) {
      if (selector === "[data-peer-browser-status]") return [status];
      if (selector === "[data-peer-manual-status]") return [manualStatus];
      if (selector === "[data-peer-open]") return [buttons[0]];
      if (selector === "[data-peer-browser-check]") return [buttons[1]];
      if (selector === "[data-peer-manual-confirm]") return [buttons[2], buttons[3]];
      return [];
    },
  };
  const opened = [];
  const confirms = [];
  const navigations = [];
  const window = {
    URL,
    URLSearchParams,
    Date,
    AbortController,
    setTimeout: setTimeoutImpl,
    clearTimeout: clearTimeoutImpl,
    fetch: fetchImpl || (async () => ({ok: true, async json() { return {status: "recorded", outcome: "reachable", actor: "admin", confirmed_at: 1_800_000_000, technical_verification: false}; }})),
    location: {origin, assign: assignImpl || (url => navigations.push(url))},
    navigator: {userAgent},
    open: openImpl || ((...args) => opened.push(args)),
    confirm: message => { confirms.push(message); return confirmResult; },
  };
  install(document, window);
  return {buttons, listeners, status, manualStatus, opened, confirms, navigations};
}

test("only credential-free HTTP(S) peer URLs are eligible for browser actions", () => {
  assert.equal(safePeerUrl("javascript:alert(1)", URL), null);
  assert.equal(safePeerUrl("https://user:secret@peer.example", URL), null);
  assert.equal(safePeerUrl("https://peer.example/?token=secret", URL), null);
  assert.equal(safePeerUrl("https://peer.example/#secret", URL), null);
  assert.equal(safePeerUrl("https://peer.example/base", URL).href, "https://peer.example/base");
});

test("opening a peer requires a user click and opens without credentials/referrer", () => {
  const page = harness();
  page.listeners.get(page.buttons[0])();
  assert.deepEqual(page.opened, [["https://peer.example/base", "_blank", "noopener,noreferrer"]]);
  assert.match(page.status.textContent, /bitte selbst prüfen/);
});

test("browser probe omits credentials and never calls an opaque response verified success", async () => {
  const requests = [];
  const page = harness({fetchImpl: async (...args) => { requests.push(args); return {type: "opaque", status: 0}; }});
  await page.listeners.get(page.buttons[1])();
  assert.equal(requests.length, 1);
  assert.equal(requests[0][0], "https://peer.example/base/auth/login");
  assert.equal(requests[0][1].method, "GET");
  assert.equal(requests[0][1].mode, "no-cors");
  assert.equal(requests[0][1].credentials, "omit");
  assert.equal(requests[0][1].cache, "no-store");
  assert.equal(requests[0][1].signal instanceof AbortSignal, true);
  assert.match(page.status.textContent, /Antwort nicht verifizierbar/);
  assert.doesNotMatch(page.status.textContent, /erfolgreich|erreichbar/);
});

test("network errors are indeterminate, not an offline verdict", async () => {
  const page = harness({fetchImpl: async () => { throw new Error("blocked"); }});
  await page.listeners.get(page.buttons[1])();
  assert.match(page.status.textContent, /nicht auswertbar/);
  assert.match(page.status.textContent, /nicht zwingend offline/);
});

test("probe timeout is bounded and remains an indeterminate result", async () => {
  const scheduled = [];
  const page = harness({
    setTimeoutImpl: (callback, delay) => { scheduled.push({callback, delay}); return 1; },
    clearTimeoutImpl: () => {},
    fetchImpl: (_url, options) => new Promise((resolve, reject) => {
      options.signal.addEventListener("abort", () => reject(new Error("aborted")), {once: true});
    }),
  });
  const pending = page.listeners.get(page.buttons[1])();
  assert.equal(scheduled[0].delay, 5000);
  scheduled[0].callback();
  await pending;
  assert.match(page.status.textContent, /Timeout/);
  assert.match(page.status.textContent, /Peer nicht zwingend offline/);
});

test("manual confirmation is persisted with same-origin credentials and remains unverified", async () => {
  const requests = [];
  const page = harness({fetchImpl: async (...args) => {
    requests.push(args);
    return {ok: true, async json() { return {status: "recorded", outcome: "reachable", actor: "admin", confirmed_at: 1_800_000_000, technical_verification: false}; }};
  }});
  await page.listeners.get(page.buttons[2])();
  assert.equal(page.confirms.length, 1);
  assert.match(page.manualStatus.textContent, /manuell bestätigt/);
  assert.match(page.manualStatus.textContent, /nicht technisch verifiziert/);
  assert.equal(requests[0][0], "/admin/federation/peers/peer-a/diagnostics/manual");
  assert.equal(requests[0][1].method, "POST");
  assert.equal(requests[0][1].credentials, "same-origin");
  assert.match(requests[0][1].body, /_csrf_token=csrf-token/);
  assert.match(requests[0][1].body, /outcome=reachable/);
});

test("manual non-reachability is recorded as a user assertion, not technical evidence", async () => {
  const requests = [];
  const page = harness({fetchImpl: async (...args) => {
    requests.push(args);
    return {ok: true, async json() { return {status: "recorded", outcome: "unreachable", actor: "admin", confirmed_at: 1_800_000_000, technical_verification: false}; }};
  }});
  await page.listeners.get(page.buttons[3])();
  assert.match(page.manualStatus.textContent, /nicht erreichbar/);
  assert.match(requests[0][1].body, /outcome=unreachable/);
  assert.match(page.manualStatus.textContent, /nicht technisch verifiziert/);
});

test("declining manual confirmation leaves the state unchanged", async () => {
  const requests = [];
  const page = harness({confirmResult: false, fetchImpl: async (...args) => { requests.push(args); }});
  await page.listeners.get(page.buttons[2])();
  assert.equal(page.manualStatus.textContent, "Manuell: ungeprüft");
  assert.equal(requests.length, 0);
});

test("browser diagnostics use English messages for an English page", () => {
  const originalDocument = global.document;
  const modulePath = require.resolve("../static/js/federation_browser_diagnostics.js");
  global.document = {documentElement: {lang: "en"}};
  delete require.cache[modulePath];
  const englishApi = require(modulePath);
  if (originalDocument === undefined) delete global.document;
  else global.document = originalDocument;

  const status = {dataset: {peerBrowserStatus: "peer-a"}, textContent: ""};
  const listeners = new Map();
  const button = {dataset: {peerOpen: "peer-a", peerUrl: "javascript:alert(1)"},
    addEventListener: (_event, listener) => listeners.set("open", listener)};
  englishApi.install({querySelectorAll: selector => selector === "[data-peer-browser-status]" ? [status]
    : selector === "[data-peer-open]" ? [button] : []}, {URL, open() {}});
  listeners.get("open")();
  assert.equal(status.textContent, "Client: cannot assess (invalid peer address); no connection evidence");
});

test("cross-origin browser check explains CSP without trying to contact the peer", async () => {
  const requests = [];
  const page = harness({origin: "http://127.0.0.1:8765", fetchImpl: async (...args) => requests.push(args)});
  await page.listeners.get(page.buttons[1])();
  assert.equal(requests.length, 0);
  assert.match(page.status.textContent, /Sicherheitsrichtlinie gesperrt/);
  assert.match(page.status.textContent, /ausgehend signiert prüfen/);
  assert.match(page.status.textContent, /kein Offline-Nachweis/);
});

test("Android opens a validated external peer through top-level navigation, not a popup", () => {
  const page = harness({origin: "http://127.0.0.1:8765", userAgent: "WebView SimpleOffice4Me-Android/test"});
  page.listeners.get(page.buttons[0])();
  assert.deepEqual(page.navigations, ["https://peer.example/base"]);
  assert.deepEqual(page.opened, []);
  assert.match(page.status.textContent, /Öffnen angefordert/);
  assert.doesNotMatch(page.status.textContent, /Seite geöffnet/);
  page.buttons[0].dataset.peerUrl = "javascript:alert(1)";
  page.listeners.get(page.buttons[0])();
  assert.equal(page.navigations.length, 1);
  assert.match(page.status.textContent, /ungültige Peer-Adresse/);
});

test("a failed navigation request is not displayed as an opened peer", () => {
  const page = harness({origin: "http://127.0.0.1:8765", userAgent: "SimpleOffice4Me-Android/test", assignImpl: () => { throw new Error("blocked"); }});
  page.listeners.get(page.buttons[0])();
  assert.match(page.status.textContent, /konnte nicht angefordert werden/);
});

test("manual confirmation and delayed browser results keep separate evidence", async () => {
  let finishProbe;
  const page = harness({fetchImpl: (_url, options) => options.method === "GET"
    ? new Promise(resolve => { finishProbe = resolve; })
    : Promise.resolve({ok: true, async json() { return {status: "recorded", outcome: "unreachable", actor: "admin", confirmed_at: 1_800_000_000, technical_verification: false}; }})});
  const pending = page.listeners.get(page.buttons[1])();
  await page.listeners.get(page.buttons[3])();
  assert.match(page.manualStatus.textContent, /nicht erreichbar/);
  assert.match(page.status.textContent, /Prüfung läuft/);
  finishProbe({type: "opaque", status: 0});
  await pending;
  assert.match(page.status.textContent, /Antwort nicht verifizierbar/);
  assert.match(page.manualStatus.textContent, /nicht technisch verifiziert/);
});
