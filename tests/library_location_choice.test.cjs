const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {test} = require("node:test");
const vm = require("node:vm");

function element() {
  const events = {};
  return {value: "", hidden: true, disabled: false, children: [],
    addEventListener(name, callback) { events[name] = callback; },
    fire(name, detail = {}) { return events[name]?.({preventDefault() {}, ...detail}); },
    replaceChildren() { this.children = []; },
    append(item) { this.children.push(item); }};
}
function setup(lang) {
  const input = element(), select = element(), choices = element(), status = element();
  const ids = {"location-scan-code": input, "bulk-location": select,
    "bulk-location-choices": choices, "bulk-status": status};
  input.dataset = {resolveUrl: "/resolve"};
  select.options = [{value: "shelf-1"}, {value: "shelf-2"}];
  const storage = new Map(), requests = [];
  let result, failures = false;
  const window = {location: new URL("https://fixture.invalid/library/"),
    SimpleOfficeI18n: {text: (de, en) => lang === "en" ? en : de}};
  const ctx = vm.createContext({window, URL, AbortController,
    document: {documentElement: {lang}, getElementById: name => ids[name], createElement: element},
    localStorage: {setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k)},
    fetch: async (url, opts) => {
      requests.push({url, opts});
      if (failures) throw new Error("offline");
      return result;
    }});
  vm.runInContext(readFileSync(join(__dirname, "../static/js/library-location-choice.js"), "utf8"), ctx);
  return {input, select, choices, status, storage, requests,
    respond(code, payload) {result = {ok: code === 200, status: code, json: async () => payload}; failures = false;},
    offline() {failures = true;},
    type(code) {input.value = code; input.fire("input");},
    enter() {input.fire("keydown", {key: "Enter"}); return new Promise(resolve => setImmediate(resolve));}};
}
for (const lang of ["de", "en"]) {
  const tr = (de, en) => lang === "de" ? de : en;
  test(`shelf lookup status follows ${lang}, preserving identity and no POST`, async () => {
    const ui = setup(lang);
    ui.type("A");
    assert.equal(ui.status.textContent, tr("Regalcode eingeben oder scannen und mit Enter bestätigen.",
      "Enter or scan a shelf code and confirm with Enter."));
    ui.respond(409, {status: "shared", choices: [
      {location_id: "shelf-1", path: "Regal A"}, {location_id: "shelf-2", path: "Regal B"}]});
    const pending = ui.enter();
    assert.equal(ui.status.textContent, tr("Regalcode wird geprüft …", "Checking shelf code …"));
    await pending;
    assert.equal(ui.status.textContent, tr("Dieser Code gehört zu mehreren Lagerorten. Bitte einen Lagerort wählen.",
      "This code belongs to multiple locations. Please choose one."));
    assert.equal(ui.choices.children[1].textContent, "Regal B");
    ui.choices.children[1].fire("click");
    assert.equal(ui.select.value, "shelf-2");
    assert.equal(ui.storage.get("simpleoffice-library-location"), "shelf-2");
    assert.equal(ui.status.textContent, tr("Aktiver Lagerort: ", "Active location: ") + "Regal B");
    ui.select.disabled = true;
    await ui.enter();
    assert.match(ui.status.textContent, tr(/laufende Scan-Sitzung/, /current scan session/));
    assert.equal(ui.requests.length, 1);
    assert.equal(ui.requests[0].opts.method, undefined);
    assert.equal(ui.requests[0].opts.cache, "no-store");
  });
  test(`inactive, missing and offline shelf statuses follow ${lang}`, async () => {
    const ui = setup(lang);
    ui.type("B");
    ui.respond(409, {status: "inactive"});
    await ui.enter();
    assert.equal(ui.status.textContent, tr("Dieser Code ist inaktiv. Bitte einen aktiven Lagerort wählen.",
      "This code is inactive. Please choose an active location."));
    ui.type("C"); ui.respond(404, {}); await ui.enter();
    assert.equal(ui.status.textContent, tr("Regalcode nicht gefunden.", "Shelf code not found."));
    ui.type("D"); ui.offline(); await ui.enter();
    assert.equal(ui.status.textContent, tr("Regalcode konnte nicht geprüft werden.", "Could not check the shelf code."));
    assert.equal(ui.select.value, "");
    assert.equal(ui.storage.size, 0);
    ui.respond(200, {found: true, location: {location_id: "shelf-1"}, path: "Regal A"});
    await ui.enter();
    assert.equal(ui.select.value, "shelf-1");
    assert.equal(ui.status.textContent, tr("Aktiver Lagerort: ", "Active location: ") + "Regal A");
  });
}
