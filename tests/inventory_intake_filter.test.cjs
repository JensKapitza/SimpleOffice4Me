const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const test = require("node:test");
const {runInNewContext} = require("node:vm");

function fixture(initialState = "", initialQuery = "", hash = "") {
  const e = (fields = {}) => Object.assign(new EventTarget(), fields);
  const state = e({value: initialState}), query = e({value: initialQuery, focus() { this.focused = true; }}), reset = e();
  const status = {};
  const controls = {hidden: true, querySelector: selector => selector.includes("reset") ? reset : status};
  function item(id, kind, title, barcode) {
    return {
      id, hidden: false, dataset: {intakeDraftState: kind}, unsaved: "manual field stays untouched",
      querySelector: selector => ({textContent: selector.includes("title") ? title : barcode}),
      scrollIntoView() { this.scrolled = true; },
    };
  }
  const one = item("draft-a", "in_review", "Leeres Regal", "9780140328721");
  const two = item("draft-b", "question", "Grüne Kiste", "ABCD");
  const three = item("draft-c", "confirmed", "Testbuch Abgelegt", "9780804429573");
  const cards = [one, two, three];
  const list = e({querySelectorAll: () => cards});
  const window = e({location: {hash}});
  const document = {getElementById: id => ({
    "intake-draft-filter": controls, "intake-draft-cards": list,
    "intake-draft-search": query, "intake-draft-state": state,
  })[id]};
  runInNewContext(readFileSync("static/js/inventory_intake_filter.js", "utf8"), {document, window});
  const search = value => { query.value = value; query.dispatchEvent(new Event("input")); };
  const select = value => { state.value = value; state.dispatchEvent(new Event("change")); };
  const visible = () => cards.filter(row => !row.hidden).map(row => row.id);
  const append = (...fields) => { cards.push(item(...fields)); list.dispatchEvent(new Event("intake:cards-changed")); };
  return {controls, one, three, window, query, state, reset, status, search, select, visible, append};
}

test("draft filters stay local, preserve editors, and reveal an explicit draft anchor", () => {
  const {controls, one, three, window, query, reset, status, search, select, visible} = fixture();
  assert.equal(controls.hidden, false);
  assert.deepEqual(visible(), ["draft-a", "draft-b", "draft-c"]);
  select("open");
  assert.deepEqual(visible(), ["draft-a", "draft-b"]);
  select("question");
  assert.deepEqual(visible(), ["draft-b"]);
  search("GRÜNE kiste");
  assert.deepEqual(visible(), ["draft-b"]);
  search("978-0-14-032872-1");
  assert.match(status.textContent, /Keine Entwürfe/);
  select("open");
  assert.deepEqual(visible(), ["draft-a"]);
  search("0-14-032872-6");
  assert.deepEqual(visible(), ["draft-a"]);
  search("0-14-032872-7");
  assert.deepEqual(visible(), []);
  search("14-032872");
  assert.deepEqual(visible(), ["draft-a"]);
  window.location.hash = "#draft-c";
  window.dispatchEvent(new Event("hashchange"));
  assert.deepEqual(visible(), ["draft-a", "draft-b", "draft-c"]);
  assert.equal(three.scrolled, true);
  search("0-8044-2957-X");
  assert.deepEqual(visible(), ["draft-c"]);
  search("TestBuch");
  assert.deepEqual(visible(), ["draft-c"]);
  reset.dispatchEvent(new Event("click"));
  assert.equal(query.focused, true);
  assert.equal(one.unsaved, "manual field stays untouched");
  assert.match(status.textContent, /3 von 3/);
});

test("a saved draft link overrides a restored filter only when it would hide the target", () => {
  const {window, query, state, one, three, select, visible} = fixture("confirmed", "", "#draft-a");
  assert.deepEqual(visible(), ["draft-a", "draft-b", "draft-c"]);
  assert.equal(one.scrolled, true);
  assert.equal(query.focused, undefined);
  // The user may still hide the anchored draft by changing the filter.
  select("confirmed");
  assert.deepEqual(visible(), ["draft-c"]);
  // History restoration can restore input properties without user input events.
  window.dispatchEvent(new Event("pageshow"));
  assert.deepEqual(visible(), ["draft-a", "draft-b", "draft-c"]);
  window.location.hash = "#draft-c";
  select("confirmed");
  window.dispatchEvent(new Event("pageshow"));
  assert.deepEqual(visible(), ["draft-c"]);
  assert.equal(state.value, "confirmed");
  assert.equal(three.scrolled, undefined);
  window.location.hash = "#draft-not-on-this-page";
  window.dispatchEvent(new Event("pageshow"));
  assert.deepEqual(visible(), ["draft-c"]);
  assert.equal(state.value, "confirmed");
});

test("new confirmed captures join the current filter without replacing the open editor", () => {
  const {one, query, search, select, visible, status, append} = fixture();
  select("open");
  search("Messregal");
  append("draft-d", "in_review", "Messregal", "12340001");
  append("draft-e", "in_review", "Anderes Regal", "12340001");
  assert.deepEqual(visible(), ["draft-d"]);
  assert.match(status.textContent, /1 von 5/);
  assert.equal(query.value, "Messregal");
  assert.equal(query.focused, undefined);
  assert.equal(one.unsaved, "manual field stays untouched");
  search("12340001");
  assert.deepEqual(visible(), ["draft-d", "draft-e"]);
});
