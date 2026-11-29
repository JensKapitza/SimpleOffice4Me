const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const test = require("node:test");
const {runInNewContext} = require("node:vm");

test("draft filters stay local, preserve editors, and reveal an explicit draft anchor", () => {
  const e = (fields = {}) => Object.assign(new EventTarget(), fields);
  const state = e({value: ""}), query = e({value: "", focus() { this.focused = true; }}), reset = e();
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
  const list = {querySelectorAll: () => [one, two, three]};
  const window = e({location: {hash: ""}});
  const document = {getElementById: id => ({
    "intake-draft-filter": controls, "intake-draft-cards": list,
    "intake-draft-search": query, "intake-draft-state": state,
  })[id]};
  runInNewContext(readFileSync("static/js/inventory_intake_filter.js", "utf8"), {document, window});
  const search = value => { query.value = value; query.dispatchEvent(new Event("input")); };
  const select = value => { state.value = value; state.dispatchEvent(new Event("change")); };
  const visible = () => [one, two, three].filter(row => !row.hidden).map(row => row.id);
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
