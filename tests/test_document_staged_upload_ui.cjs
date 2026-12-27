const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function node() {
  const handlers = {};
  return {
    handlers, hidden: true, disabled: false, value: '', files: [],
    addEventListener(name, fn) {handlers[name] = fn;},
    setAttribute(name, val) {this[name] = val;},
    removeAttribute(name) {delete this[name];},
    focus() {this.focused = true;},
  };
}

test('standard picker handoff keeps file object, explicit resume, and new-import boundary', async () => {
  const field = node(), submit = node(), pause = node(), cancel = node(), meter = node();
  const status = node(), open = node(), selected = node(), next = node();
  const form = node();
  form.dataset = {documentStageUrl: '/documents/upload/staging', documentDetailUrl: '/documents/__id__',
                  documentStageOwner: '1', language: 'de'};
  form.querySelector = s => ({
    'input[type="file"]': field, 'button[type="submit"]': submit,
    '[data-stage-pause]': pause, '[data-stage-cancel]': cancel, '[data-stage-progress]': meter,
    '[data-stage-status]': status, '[data-stage-open]': open, '[data-stage-selected]': selected,
    '[data-stage-new]': next,
  })[s];
  const starts = [];
  let resolve, opts;
  const controller = {
    start(file, name, memory) {
      starts.push({file,name,memory});
      opts.report({phase:'hashing',loaded:0,total:file.size});
      return new Promise(r => {resolve = r;});
    },
    pause() {},
    async cancel() {opts.checkpoint(null);opts.report({phase:'cancelled'});return true;},
  };
  const window = {SimpleOfficeStagedUpload: {MAX_CHUNK:8*1024*1024,createStagedUpload(o) {opts=o;return controller;}},
    SimpleOfficeStreamHash: {},location: {origin:'https://test.invalid'}};
  const document = {querySelectorAll: () => [form],querySelector: () => ({content:'csrf'})};
  const sessionStorage={getItem:()=>null,setItem(){},removeItem(){}};
  vm.runInNewContext(fs.readFileSync(require.resolve('../static/js/document_staged_upload_ui.js'),'utf8'),
    {window,document,sessionStorage,Number,Math,JSON,encodeURIComponent});
  const large = {name:'large.zip',size:9*1024*1024}, other={name:'other.zip',size:10*1024*1024};
  let done=0;
  assert.equal(window.SimpleOfficeOrdinaryStage.offer({name:'small',size:1},()=>{}),false);
  assert.equal(window.SimpleOfficeOrdinaryStage.offer(large,()=>done++),true);
  assert.equal(starts[0].file,large);
  assert.equal(field.required,false);
  assert.equal(selected.textContent,'Ausgewählt: large.zip');
  assert.equal(window.SimpleOfficeOrdinaryStage.offer(other,()=>done++),true);
  assert.equal(starts.length,1);
  const receipt={filename:large.name,upload_id:'a'.repeat(32)};
  opts.checkpoint(receipt);
  opts.report({phase:'paused',code:'network',record:receipt});
  resolve({state:'paused'});await new Promise(r=>setImmediate(r));
  form.handlers.submit({preventDefault(){}});
  assert.equal(starts[1].file,large);
  assert.equal(starts[1].memory,receipt);
  opts.checkpoint(null);opts.report({phase:'complete',loaded:large.size,total:large.size});
  resolve({state:'complete',documentId:'c'.repeat(32)});await new Promise(r=>setImmediate(r));
  assert.equal(done,1);
  assert.equal(open.hidden,false);
  assert.ok(open.href.endsWith('c'.repeat(32)));
  assert.equal(next.hidden,false);
  assert.equal(window.SimpleOfficeOrdinaryStage.offer(other,()=>{}),true);
  assert.equal(starts.length,2);
  next.handlers.click();
  assert.equal(open.hidden,true);
  assert.equal(field.required,true);
  assert.equal(window.SimpleOfficeOrdinaryStage.offer(other,()=>{}),true);
  assert.equal(starts[2].file,other);
  opts.report({phase:'paused'});resolve({state:'paused'});
  await new Promise(r=>setImmediate(r));
});
