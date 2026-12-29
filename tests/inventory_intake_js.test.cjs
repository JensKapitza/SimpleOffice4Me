const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const test = require('node:test');
const {runInNewContext} = require('node:vm');

const script = readFileSync('static/js/inventory_intake.js', 'utf8');

function harness({scope, initialChoice, recoverCards = false, language = "de"} = {}) {
  let request;
  const timers = new Map();
  let timerId = 0;
  function node(base = {}) {
    const handlers = {};
    return {handlers, addEventListener: (name, callback) => { handlers[name] = callback; }, ...base};
  }
  const status = node();
  const tabCount = node({hidden: true, dataset: {singular: '1 confirmed', plural: '{count} confirmed'}});
  const submit = node({textContent: 'Privaten Entwurf anlegen'});
  const scan = node();
  const barcode = node({value: ''});
  const codeLabel = node();
  const code = node({hidden: true, querySelector: () => codeLabel});
  const openSaved = node({hidden: true, focus() { this.focused = true; }});
  const captureToken = node({value: 'stable-token'});
  let dirty = false;
  let editedFields = [];
  const picture = node({hidden: true, children: [], replaceChildren(...children) { this.children = children; }});
  let choice = initialChoice ?? null;
  const batch = scope ? node({value: '', disabled: true, dataset: {intakeBatchScope: scope}, options: ['', 'one', 'two']
    .map(value => ({value, remove() {batch.options = batch.options.filter(row => row !== this);}})),
    dispatchEvent(event) { this.handlers[event.type]?.(); }}) : null;
  const form = node({action: '/inventory/capture/intake', dataset: {},
    querySelector: key => key === '#intake-barcode' ? barcode : key.includes('native-scan') ? scan
      : key.includes('capture_token') ? captureToken : submit,
    requestSubmit() {}});
  const input = node({files: [{size: 12, type: 'image/png'}]});
  const pending = node({hidden: true, querySelector: key => key.includes('pending-photo') ? picture
    : key.includes('pending-barcode') ? code : key.includes('open-saved') ? openSaved
      : key.includes('tab-count') ? tabCount : status});
  const map = {'#intake-batch-location': batch, '#intake-capture': form, '#intake-photo': input, '#intake-pending': pending};
  const location = {href: 'http://local.test/inventory/capture/intake', origin: 'http://local.test', reloads: 0, reload() { this.reloads++; }};
  const cards = new Map(), cardEvents = [];
  const cardList = recoverCards ? node({append(card) {
    card.parentElement = this;
    cards.set(card.id, card);
  }, dispatchEvent(event) {cardEvents.push(event.type);}}) : null;
  if (cardList) map['#intake-draft-cards'] = cardList;
  const calls = [];
  let decodedWidth = 640;
  let decodedHeight = 480;
  let decode = async () => ({width: decodedWidth, height: decodedHeight, close() {}});
  const window = node({
    location, sessionStorage: {getItem: () => choice, setItem: (_, value) => { choice = value; },
      removeItem: () => { choice = null; }}, createImageBitmap: photo => decode(photo), fetch: (path, options) => {
      calls.push([path, options]);
      return new Promise(resolve => { request = resolve; });
    },
  });
  const ctx = {window, AbortController, Event,
    setTimeout(callback, delay) { const id = ++timerId; timers.set(id, {callback, delay}); return id; },
    clearTimeout(id) { timers.delete(id); },
    FormData: class {
      constructor(actual) { assert.equal(actual, form); this.location = batch?.value; this.token = captureToken.value; }
      get(key) { return key === 'location_id' ? this.location : this.token; }
      set(key, value) { assert.equal(key, 'location_id'); this.location = value; }
    },
    document: {documentElement: {lang: language}, querySelector: key => key.includes('data-so-dirty') ? dirty : map[key], querySelectorAll: selector => selector.includes('input:not') ? editedFields : [], createElement: tag => {
      const context = {draws: [], drawImage(...args) { this.draws.push(args); }};
      return node({tag, context, attributes: {}, setAttribute(key, value) { this.attributes[key] = value; },
        getContext: () => context});
    }}};
  if (recoverCards) {
    ctx.URL = URL;
    ctx.document.getElementById = id => cards.get(id);
    ctx.document.importNode = card => card;
    ctx.DOMParser = class {
      parseFromString(id) {
        const heading = node({focus() {this.focused = true;}});
        const card = node({id: 'draft-' + id, tagName: 'ARTICLE', dataset: {intakeDraftState: 'in_review'},
          hasAttribute: attribute => attribute === 'data-intake-draft-state',
          querySelector: selector => selector === 'h3' ? heading : null,
          querySelectorAll: () => [], dispatchEvent(event) {cardEvents.push(event.type);}});
        return {body: {children: [card], firstElementChild: card}};
      }
    };
  }
  runInNewContext(script, ctx);
  return {cards, cardEvents, input, form, pending, picture, status, tabCount, calls, location, barcode, code, codeLabel, openSaved, scan, submit, timers,
    batch, getChoice: () => choice, setDirty(on = true) { dirty = on; }, setEditedFields(fields) { editedFields = fields; }, ack: data => request(data),
    setBitmapSize(width, height) { decodedWidth = width; decodedHeight = height; },
    setDecode(callback) { decode = callback; }};
}

test('local raster canvas preview is bounded; stored state only after server acknowledgment', async () => {
  const ui = harness();
  ui.setBitmapSize(4000, 2000);
  await ui.input.handlers.change();
  assert.equal(ui.pending.hidden, false);
  assert.equal(ui.picture.children.length, 1);
  assert.equal(ui.picture.children[0].tag, 'canvas');
  assert.equal(ui.picture.children[0].attributes['aria-label'], 'Vorschau des neuen Fotos');
  assert.equal(ui.picture.children[0].width, 1200);
  assert.equal(ui.picture.children[0].height, 600);
  assert.equal(ui.picture.children[0].context.draws.length, 1);
  assert.match(ui.status.textContent, /Noch nicht gespeichert/);
  assert.equal(ui.calls.length, 0);
  const saving = ui.form.handlers.submit({preventDefault() {}});
  assert.equal(ui.calls[0][0], '/inventory/capture/intake');
  assert.equal(ui.calls[0][1].credentials, 'same-origin');
  assert.equal(ui.form.dataset.soAsyncSave, '1');
  assert.equal(ui.location.reloads, 0);
  await ui.form.handlers.submit({preventDefault() {}});
  assert.equal(ui.calls.length, 1);
  ui.ack({ok: true, json: async () => ({ok: true, draft: {id: 'a'.repeat(32)}})});
  await saving;
  assert.equal(ui.location.hash, 'draft-' + 'a'.repeat(32));
  assert.equal(ui.form.dataset.soAsyncSave, undefined);
  assert.equal(ui.location.reloads, 1);
});

test('late decode from a previous selection cannot replace the latest preview', async () => {
  const ui = harness();
  let finishFirst;
  ui.setDecode(photo => photo.id === 'first'
    ? new Promise(resolve => { finishFirst = resolve; })
    : Promise.resolve({width: 320, height: 240, close() {}}));
  ui.input.files = [{id: 'first', size: 20 * 1024 * 1024, type: 'image/png'}];
  const first = ui.input.handlers.change();
  ui.input.files = [{id: 'second', size: 20 * 1024 * 1024, type: 'image/png'}];
  await ui.input.handlers.change();
  finishFirst({width: 900, height: 900, close() {}});
  await first;
  assert.equal(ui.picture.children.length, 1);
  assert.equal(ui.picture.children[0].width, 320);
  assert.equal(ui.picture.children[0].height, 240);
});

test('unconfirmed upload leaves photo selected and can be retried', async () => {
  const ui = harness();
  await ui.input.handlers.change();
  const attempt = ui.form.handlers.submit({preventDefault() {}});
  ui.ack({ok: false, json: async () => ({ok: false})});
  await attempt;
  assert.match(ui.status.textContent, /nicht bestätigt/);
  assert.equal(ui.input.disabled, false);
  assert.equal(ui.input.files.length, 1);
  assert.equal(ui.location.reloads, 0);
});

test('barcode-only capture waits with text, never fabricates image', async () => {
  const ui = harness();
  ui.input.files = [];
  ui.barcode.value = '9780140328721';
  const saving = ui.form.handlers.submit({preventDefault() {}});
  assert.equal(ui.pending.hidden, false);
  assert.equal(ui.picture.hidden, true);
  assert.equal(ui.picture.children.length, 0);
  assert.equal(ui.code.hidden, false);
  assert.equal(ui.codeLabel.textContent, '9780140328721');
  assert.equal(ui.calls.length, 1);
  ui.ack({ok: true, json: async () => ({ok: true, draft: {id: 'b'.repeat(32)}})});
  await saving;
  assert.equal(ui.location.hash, 'draft-' + 'b'.repeat(32));
});

test('capture preserves an early edit even without a dirty-event marker', async () => {
  for (const field of [
    {tagName: 'INPUT', type: 'text', value: 'early edit', defaultValue: ''},
    {tagName: 'SELECT', value: 'book', options: [{value: ''}, {value: 'book'}]},
  ]) {
    const ui = harness();
    ui.input.files = [];
    ui.barcode.value = '9780140328721';
    ui.setEditedFields([field]);
    const saving = ui.form.handlers.submit({preventDefault() {}});
    ui.ack({ok: true, json: async () => ({ok: true, draft: {id: 'c'.repeat(32)}, next_capture_token: 'a'.repeat(32)})});
    await saving;
    assert.equal(ui.location.reloads, 0);
    assert.equal(ui.scan.disabled, false);
    assert.match(ui.status.textContent, /ungespeicherte Änderungen/);
  }
});

test('native capture submits once and does not reload away another draft edit', async () => {
  const ui = harness();
  ui.input.files = [];
  ui.barcode.value = '9780140328721';
  ui.setDirty();
  let attempt;
  ui.form.requestSubmit = () => { attempt = ui.form.handlers.submit({preventDefault() {}}); };
  ui.form.handlers['intake:native-scan']();
  assert.equal(ui.calls.length, 1);
  assert.equal(ui.barcode.readOnly, true);
  ui.form.handlers['intake:native-scan']();
  assert.equal(ui.calls.length, 1);
  ui.ack({ok: true, json: async () => ({ok: true, draft: {id: 'c'.repeat(32)}})});
  await attempt;
  assert.equal(ui.location.reloads, 0);
  assert.equal(ui.openSaved.hidden, false);
  ui.openSaved.handlers.click();
  assert.equal(ui.location.reloads, 0);
  assert.match(ui.status.textContent, /zuerst speichern/);
  ui.setDirty(false);
  ui.openSaved.handlers.click();
  assert.equal(ui.location.reloads, 1);
});

test('clearing a selected photo removes the previous canvas', async () => {
  const ui = harness();
  await ui.input.handlers.change();
  assert.equal(ui.picture.children.length, 1);
  ui.input.files = [];
  await ui.input.handlers.change();
  assert.equal(ui.pending.hidden, true);
  assert.equal(ui.picture.children.length, 0);
});

test('a stalled native save stops waiting and can only retry the original payload', async () => {
  const ui = harness();
  ui.input.files = [];
  ui.barcode.value = '036000291452';
  let attempt;
  ui.form.requestSubmit = () => { attempt = ui.form.handlers.submit({preventDefault() {}}); };
  ui.form.handlers['intake:native-scan']();
  const sent = ui.calls[0][1];
  ui.ack({ok: true, json: () => new Promise(() => {})}); // Headers arrived, body did not.
  await Promise.resolve();
  const [{callback, delay}] = ui.timers.values();
  assert.equal(delay, 8000);
  assert.equal(ui.submit.disabled, true);
  callback();
  await attempt;
  assert.equal(sent.signal.aborted, true);
  assert.equal(ui.timers.size, 0);
  assert.match(ui.status.textContent, /denselben Scan/);
  assert.equal(ui.scan.disabled, true);
  assert.equal(ui.input.disabled, true);
  assert.equal(ui.barcode.readOnly, true);
  assert.equal(ui.submit.disabled, false);
  assert.equal(ui.submit.textContent, 'Scan erneut speichern');
  ui.form.handlers['intake:native-scan']();
  assert.equal(ui.calls.length, 1);
  const retry = ui.form.handlers.submit({preventDefault() {}});
  assert.equal(ui.calls[1][1].body, sent.body);
  ui.ack({ok: true, json: async () => ({ok: true, draft: {id: 'd'.repeat(32)}})});
  await retry;
  assert.equal(ui.location.hash, 'draft-' + 'd'.repeat(32));
  assert.equal(ui.timers.size, 0);
});

test('batch destination is restored only in the same session and uses existing options', () => {
  const ui = harness({scope: 'session-a'});
  assert.equal(ui.batch.disabled, false);
  ui.batch.value = 'one';
  ui.batch.handlers.change();
  const initialChoice = ui.getChoice();
  assert.equal(harness({scope: 'session-a', initialChoice}).batch.value, 'one');
  assert.equal(harness({scope: 'session-b', initialChoice}).batch.value, '');
  assert.equal(harness({scope: 'session-a', initialChoice: '{"scope":"session-a","location":"missing"}'}).batch.value, '');
  ui.batch.value = '';
  ui.batch.handlers.change();
  assert.equal(ui.getChoice(), null);
});

test('a definitely rejected native destination can be changed with the same scan and token', async () => {
  const ui = harness({scope: 'session-a'});
  ui.batch.value = 'one';
  ui.input.files = [];
  ui.barcode.value = '9780140328721';
  let attempt;
  ui.form.requestSubmit = () => { attempt = ui.form.handlers.submit({preventDefault() {}}); };
  ui.form.handlers['intake:native-scan']();
  const first = ui.calls[0][1].body;
  assert.equal(first.get('location_id'), 'one');
  assert.equal(ui.batch.disabled, true);
  ui.ack({status: 400, ok: false, json: async () => ({ok: false, error_kind: 'location_unavailable', error: 'Regal fehlt'})});
  await attempt;
  assert.equal(ui.batch.value, '');
  assert.equal(ui.batch.options.some(row => row.value === 'one'), false);
  assert.equal(ui.batch.disabled, false);
  assert.equal(ui.barcode.readOnly, true);
  ui.batch.value = 'two';
  ui.batch.handlers.change();
  const retry = ui.form.handlers.submit({preventDefault() {}});
  const second = ui.calls[1][1].body;
  assert.equal(second, first);
  assert.equal(second.get('location_id'), 'two');
  assert.equal(second.get('capture_token'), 'stable-token');
  ui.ack({status: 201, ok: true, json: async () => ({ok: true, draft: {id: 'f'.repeat(32)}})});
  await retry;
  assert.equal(ui.location.reloads, 1);
});

test('after acknowledged native draft B, another scan C uses a fresh key without reloading edits', async () => {
  const ui = harness();
  ui.input.files = [];
  ui.setDirty();
  let save;
  ui.form.requestSubmit = () => { save = ui.form.handlers.submit({preventDefault() {}}); };
  ui.barcode.value = '9780140328721';
  ui.form.handlers['intake:native-scan']();
  assert.equal(ui.calls[0][1].body.get('capture_token'), 'stable-token');
  assert.equal(ui.tabCount.hidden, true);
  assert.equal(ui.scan.disabled, true);
  ui.ack({ok: true, json: async () => ({ok: true, draft: {id: 'b'.repeat(32)}, next_capture_token: 'a'.repeat(32)})});
  await save;
  assert.equal(ui.scan.disabled, false);
  assert.equal(ui.tabCount.textContent, '1 confirmed');
  assert.equal(ui.location.reloads, 0);
  assert.equal(ui.barcode.value, '');
  ui.barcode.value = '9783161484100';
  ui.form.handlers['intake:native-scan']();
  assert.equal(ui.calls.length, 2);
  assert.equal(ui.calls[1][1].body.get('capture_token'), 'a'.repeat(32));
  ui.openSaved.handlers.click();
  assert.equal(ui.location.reloads, 0);
  ui.ack({ok: true, json: async () => ({ok: true, draft: {id: 'c'.repeat(32)}, next_capture_token: 'd'.repeat(32)})});
  await save;
  ui.openSaved.handlers.click();
  assert.equal(ui.location.reloads, 0);
  ui.setDirty(false);
  ui.openSaved.handlers.click();
  assert.equal(ui.location.reloads, 1);
  assert.equal(ui.location.hash, 'draft-' + 'c'.repeat(32));
});



for (const language of ['de', 'en']) {
  test(`an acknowledged B card can be reopened after its GET failed, preserving A and the next C token (${language})`, async () => {
    const ui = harness({recoverCards: true, language});
    const a = {tagName: 'INPUT', type: 'text', value: 'A manual input', defaultValue: 'A stored'};
    ui.setEditedFields([a]);
    ui.input.files = [];
    let save;
    ui.form.requestSubmit = () => { save = ui.form.handlers.submit({preventDefault() {}}); };
    const b = 'b'.repeat(32), c = 'c'.repeat(32), next = 'a'.repeat(32);
    const fragment = id => ({ok: true, headers: {get: () => 'text/html'}, text: async () => id});
    const waitFor = async count => {
      for (let i = 0; i < 10 && ui.calls.length < count; i++) await new Promise(setImmediate);
      assert.equal(ui.calls.length, count);
    };
    ui.barcode.value = '9780140328721';
    ui.form.handlers['intake:native-scan']();
    ui.ack({ok: true, json: async () => ({ok: true, draft: {id: b}, next_capture_token: next})});
    await waitFor(2);
    assert.equal(ui.calls[1][1].method, 'GET');
    ui.ack({ok: false, status: 404});
    await save;
    assert.equal(ui.cards.size, 0);
    assert.equal(ui.scan.disabled, false);
    assert.equal(ui.location.reloads, 0);

    const denied = ui.openSaved.handlers.click();
    assert.equal(ui.calls.length, 3);
    assert.equal(ui.calls[2][0], 'http://local.test/inventory/capture/intake/' + b + '/card');
    assert.equal(ui.calls[2][1].method, 'GET');
    assert.equal(ui.calls[2][1].credentials, 'same-origin');
    assert.equal(ui.calls[2][1].redirect, 'error');
    assert.equal('body' in ui.calls[2][1], false);
    assert.equal(ui.scan.disabled, true);
    await ui.openSaved.handlers.click();
    ui.form.handlers['intake:native-scan']();
    await ui.form.handlers.submit({preventDefault() {}});
    assert.equal(ui.calls.length, 3);
    // Mismatched fragment is not admitted, just like a refused/read error.
    ui.ack(fragment(c));
    await denied;
    assert.equal(ui.cards.size, 0);
    assert.equal(ui.openSaved.disabled, false);
    assert.equal(ui.openSaved.focused, true);
    assert.match(ui.status.textContent, language === 'en' ? /Try opening again/ : /Öffnen erneut versuchen/);
    assert.equal(a.value, 'A manual input');

    const recovered = ui.openSaved.handlers.click();
    assert.equal(ui.calls.length, 4);
    ui.ack(fragment(b));
    await recovered;
    assert.deepEqual([...ui.cards.keys()], ['draft-' + b]);
    assert.equal(ui.cards.get('draft-' + b).querySelector('h3').focused, true);
    assert.ok(ui.cardEvents.includes('intake:open-card'));
    assert.equal(ui.scan.disabled, false);
    assert.equal(ui.tabCount.textContent, '1 confirmed');
    await ui.openSaved.handlers.click();
    assert.equal(ui.calls.length, 4);

    ui.barcode.value = '9783161484100';
    ui.form.handlers['intake:native-scan']();
    assert.equal(ui.calls[4][1].method, 'POST');
    assert.equal(ui.calls[4][1].body.get('capture_token'), next);
    ui.ack({ok: true, json: async () => ({ok: true, draft: {id: c}, next_capture_token: 'd'.repeat(32)})});
    await waitFor(6);
    ui.ack(fragment(c));
    await save;
    assert.deepEqual([...ui.cards.keys()], ['draft-' + b, 'draft-' + c]);
    assert.equal(ui.tabCount.textContent, '2 confirmed');
    assert.equal(a.value, 'A manual input');
    assert.equal(ui.location.reloads, 0);
    assert.equal(ui.scan.disabled, false);
    assert.deepEqual(ui.calls.map(([, options]) => options.method), ['POST', 'GET', 'GET', 'GET', 'POST', 'GET']);
  });
}

test('confirmed draft count does not duplicate an id on repeated acknowledgments', async () => {
  const ui = harness();
  ui.input.files = [];
  ui.setDirty();
  const submit = async token => {
    ui.barcode.value = '9780140328721';
    const saving = ui.form.handlers.submit({preventDefault() {}});
    ui.ack({ok: true, json: async () => ({ok: true, draft: {id: 'b'.repeat(32)}, next_capture_token: token})});
    await saving;
  };
  await submit('a'.repeat(32));
  await submit('c'.repeat(32));
  assert.equal(ui.tabCount.textContent, '1 confirmed');
});

const confirmDraftId = 'b'.repeat(32);
function confirmationFixture({postOk=true, reads=[true]}={}) {
  const handlers = {}, calls=[], untouched = {value:'user edit'}, status={}, heading={focus(){this.focused=true;}};
  let replacement;
  const list = {addEventListener(n,f){handlers[n]=f;},dispatchEvent(e){calls.push(e.type);}};
  const card = {id:'draft-'+confirmDraftId,parentElement:list,querySelector(selector){return selector === '[data-intake-editor]' ? editor : status;},replaceWith(other){replacement=other;}};
  const field = {disabled:false};
  const editor = {matches:()=>true, closest:()=>card, elements:[field],dataset:{},dispatchEvent(e){calls.push(e.type);}};
  const button = {dataset:{},hasAttribute:()=>true, formAction:'http://local.test/inventory/capture/intake/'+confirmDraftId+'/confirm'};
  const rendered = {id:card.id,tagName:'ARTICLE',hasAttribute:()=>true,dataset:{},querySelector:()=>heading,querySelectorAll:()=>[]};
  const capture = {action:'http://local.test/inventory/capture/intake',querySelector:()=>button,addEventListener(){}};
  const event={target:editor,submitter:button,preventDefault(){this.defaultPrevented=true;},stopPropagation(){}};
  const pending={querySelector:()=>({addEventListener(){}})};
  const document={querySelector:s=>({'#intake-capture':capture,'#intake-photo':{addEventListener(){}},'#intake-pending':pending,'#intake-draft-cards':list}[s]),getElementById:()=>card,querySelectorAll:()=>[],importNode:c=>c};
  class DOMParser {parseFromString(){rendered.dataset.intakeDraftState=reads.shift()?'confirmed':'in_review';return {body:{firstElementChild:rendered,children:[rendered]}};}}
  const window={location:{href:capture.action,origin:"http://local.test"},fetch:async(url,opt)=>{
    calls.push(opt.method);
    if(opt.method==='POST'){
      assert.equal(opt.credentials,'same-origin');
      if(!postOk)throw Error('connection lost');
      return {ok:true,json:async()=>({ok:true,draft:{id:confirmDraftId,confirmed:{object_id:'known'}}})};
    }
    return {ok:true,headers:{get:()=> 'text/html'},text:async()=>'<article></article>'};
  }};
  runInNewContext(script,{document,window,URL,AbortController,DOMParser,FormData:class{get(){return "1"}},Event,setTimeout,clearTimeout});
  return {calls,event,status,untouched,heading,field,editor,replace:()=>replacement,send:()=>handlers.submit({...event})};
}
test('confirmed B replaces only B and restores focus',async()=>{
  const f=confirmationFixture();
  await f.send();
  assert.deepEqual(f.calls,['POST','GET','simpleoffice:form-saved','intake:cards-changed']);
  assert.ok(f.replace());
  assert.equal(f.heading.focused,true);
  assert.equal(f.untouched.value,'user edit');
  assert.equal(f.field.disabled,false);
});
test('lost response can resolve the saved B using only GET',async()=>{
  const f=confirmationFixture({postOk:false});
  await f.send();
  assert.deepEqual(f.calls,['POST','GET','simpleoffice:form-saved','intake:cards-changed']);
  assert.ok(f.replace());
});
test('unclear state preserves B, next click only performs read',async()=>{
  const f=confirmationFixture({postOk:false,reads:[false,true]});
  await f.send();
  assert.equal(f.replace(),undefined);
  assert.match(f.status.textContent,/unklar/);
  await f.send();
  assert.ok(f.replace());
  assert.deepEqual(f.calls,['POST','GET','GET','simpleoffice:form-saved','intake:cards-changed']);
});
