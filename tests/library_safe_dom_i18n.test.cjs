const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {test} = require("node:test");
const vm = require("node:vm");
function element(tag) {
  return {tag, children: [], textContent: "", attrs: {}, listeners: {}, append(...items) {this.children.push(...items);},
    replaceChildren(...items) {this.children = items;}, setAttribute(k,v) {this.attrs[k]=v;},
    addEventListener(k,v) {this.listeners[k]=v;}, focus() {this.focused=true;}};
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

for (const language of ["de", "en"]) {
  test(`pending copy card keeps text, explicit selection and uncertain retry separate (${language})`, () => {
    const dom = load(language), target = element("div"), selected = [];
    let cancels = 0;
    const one = "11111111-1111-4111-8111-111111111111";
    const two = "22222222-2222-4222-8222-222222222222";
    const pending = {code:"978…", time:"12:34", error:"Choose", choices:[
      {object_id:one, display_id:"1", name:"<img src=x>", location:"Regal B"},
      {object_id:two, display_id:"2", name:"Other", location:"Regal C"},
      {object_id:"javascript:bad", display_id:"3", name:"invalid"}]};
    const render = value => dom.renderCopyChoice(target, value, id => selected.push(id), () => cancels++, true);
    render(pending);
    let group=target.children[0];
    assert.equal(group.attrs.role,"group");
    assert.equal(group.children[0].focused,true);
    assert.equal(group.children[0].textContent,(language==="de"?"Offen: ":"Pending: ")+"978… · 12:34");
    assert.equal(group.children[2].type,"button");
    assert.equal(group.children[2].textContent,"#1 <img src=x> · Regal B");
    assert.equal(group.children[2].children.length,0);
    assert.equal(group.children.length,5);
    assert.deepEqual(selected,[]);
    group.children[3].listeners.click();
    assert.deepEqual(selected,[two]);
    group.children[4].listeners.click(); assert.equal(cancels,1);
    render({...pending, chosen:two, uncertain:true});
    group=target.children[0];
    assert.equal(group.children.length,3);
    assert.match(group.children[2].textContent,language==="de"?/Dieselbe Auswahl erneut versuchen/:/Retry same choice/);
    group.children[2].listeners.click(); assert.deepEqual(selected,[two,two]);
    render({...pending, chosen:two, stale:true});
    group=target.children[0]; assert.equal(group.children.length,3);
    assert.equal(group.children[2].textContent,language==="de"?"Offene Karte schließen":"Close pending entry");
    group.children[2].listeners.click(); assert.equal(cancels,2);
  });
}
