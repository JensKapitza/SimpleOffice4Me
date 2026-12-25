const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {test} = require("node:test");
const vm = require("node:vm");
function element(tag) {
  return {tag, children: [], textContent: "", append(...items) {this.children.push(...items);},
    replaceChildren(...items) {this.children = items;}};
}
function load(language) {
  const window = {location: new URL("https://fixture.invalid/library/"),
    SimpleOfficeI18n: {text: (de, en) => language === "en" ? en : de}};
  const document = {documentElement: {lang:language}, createElement: element,
    createTextNode: text => ({textContent:text})};
  vm.runInContext(readFileSync(join(__dirname, "../static/js/library_safe_dom.js"), "utf8"),
    vm.createContext({window, document, URL}));
  return window.SimpleOfficeLibrarySafeDom;
}
for (const language of ["de", "en"]) {
  const tr = (de, en) => language === "de" ? de : en;
  test(`search rows and unknown book recovery follow ${language}`, () => {
    const dom = load(language), target = element("div");
    dom.renderFindRows(target, [{display_id:"A", name:"Regal A", detail_url:"/inventory/A"},
      {display_id:"B", name:"Fixture B", location_path:"Regal Süd", location_code:"R-2", detail_url:"/inventory/B"}]);
    assert.equal(target.children[0].children[1].textContent, tr("Standort: nicht zugeordnet", "Location: not assigned"));
    assert.equal(target.children[1].children[1].textContent, tr("Standort:", "Location:") + " Regal Süd · R-2");
    assert.equal(target.children[1].href, "https://fixture.invalid/inventory/B");
    dom.renderFindRows(target, [{display_id:"C", name:"No assigned detail"}]);
    assert.equal(target.children.length, 0);
    assert.equal(dom.sameOriginHttpUrl(" "), null);
    dom.renderCaptureLink(target, {capture_url:"/inventory/capture"});
    assert.equal(target.children[0].children[0].textContent, tr("Noch nicht im Inventar. ", "Not yet in inventory. "));
    const link = target.children[0].children[1];
    assert.equal(link.textContent, tr("Jetzt Buch erfassen und danach hier weitermachen", "Capture the book now and continue here afterwards"));
    assert.equal(link.href, "https://fixture.invalid/inventory/capture");
    dom.renderCaptureLink(target, {});
    assert.equal(target.children[0].children[1].tag, undefined);
    assert.equal(target.children[0].children[1].textContent,
      tr("Erfassungslink wurde aus Sicherheitsgründen verworfen.", "The capture link was rejected for safety reasons."));
  });
}
