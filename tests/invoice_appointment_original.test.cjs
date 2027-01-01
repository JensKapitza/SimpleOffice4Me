const {test}=require('node:test');
const assert=require('node:assert/strict');
const {build}=require('../static/js/invoice_appointment_original.js');

class Element {
  constructor(tag){this.tagName=tag;this.children=[];this.style={};this.attributes={};}
  append(...elements){this.children.push(...elements);}
  setAttribute(name,value){this.attributes[name]=value;}
}
const document={createElement(tag){return new Element(tag);}};
test('original values are literal non-form details, missing and empty are distinct',()=>{
  const labels={summary:'Originaltermin',hint:'Nicht Teil der Rechnung',title:'Titel',description:'Beschreibung',location:'Ort',start:'Beginn',end:'Ende',missing:'Nicht geliefert',empty:'Leer'};
  assert.equal(build(document,null,labels),null);
  const original=build(document,{title:'Original',description:'<img onerror=synthetic>\nZeile',location:'',start:'2026-03-01T10:00',end:null},labels);
  assert.equal(original.tagName,'details');
  assert.equal(original.children[0].tagName,'summary');
  const list=original.children[2];
  const values=list.children.filter(child=>child.tagName==='dd');
  assert.deepEqual(values.map(v=>v.textContent),['Original','<img onerror=synthetic>\nZeile','Leer','2026-03-01T10:00','Nicht geliefert']);
  const tags=element=>[element.tagName,...element.children.flatMap(tags)];
  assert.ok(tags(original).every(tag=>!['input','textarea','select','button','form','img'].includes(tag)));
  assert.ok(values.every(v=>v.attributes.translate==='no' && v.innerHTML===undefined));
});

const {bindPicker}=require('../static/js/invoice_appointment_original.js');

function pickerFixture(withDraft = false) {
  let active=null;
  class PickerElement extends Element {
    constructor(tag){super(tag);this.listeners={};this.parent=null;this.hidden=false;this.textContent='';}
    append(...elements){super.append(...elements);for(const element of elements)element.parent=this;}
    replaceChildren(){for(const element of this.children)element.parent=null;this.children=[];}
    addEventListener(name,fn){this.listeners[name]=fn;}
    click(){return this.listeners.click?.();}
    focus(){active=this;}
    contains(element){return element===this||this.children.some(child=>child.contains(element));}
    remove(){if(this.parent){this.parent.children=this.parent.children.filter(child=>child!==this);this.parent=null;}}
  }
  const doc={get activeElement(){return active;},createElement(tag){return new PickerElement(tag);}};
  const trigger=doc.createElement('button'),panel=doc.createElement('div'),target=doc.createElement('div'),status=doc.createElement('p');
  panel.append(status,target);panel.hidden=true;
  const labels={reload:'Reload',loading:'Loading',denied:'Denied',changed:'Changed',error:'Error',none:'None',ready:'Ready',added:'Added',allSelected:'All selected',originalUnavailable:'Original unavailable',appointment:'Appointment',net:'net'};
  const originalLabels={summary:'Original',hint:'Read only',title:'Title',description:'Description',location:'Location',start:'Start',end:'End',missing:'Missing',empty:'Empty'};
  const pending=[],added=[],selected=new Set();
  const fetcher=(endpoint,options)=>new Promise((resolve,reject)=>pending.push({endpoint,options,resolve,reject}));
  const draftBody=withDraft?doc.createElement('tbody'):undefined;
  if(draftBody){draftBody.querySelectorAll=()=>draftBody.children;}
  bindPicker({document:doc,trigger,panel,target,status,labels,originalLabels,endpoint:'/appointment',fetcher,draftBody,
    isSelected:item=>selected.has(item.source_id),add:item=>{selected.add(item.source_id);added.push(item);}});
  const item=id=>({source_type:'calendar_event',source_id:id,event_start:'2026-03-01T10:00',description:'Invoice only',net_price:'75',currency:'EUR',original:{title:'Synthetic original'}});
  const reply=items=>({ok:true,status:200,json:async()=>({items})});
  return {doc,trigger,panel,target,status,pending,added,selected,item,reply,draftBody};
}

test('appointment picker exposes loading, denied, changed, network and empty states with explicit reload',async()=>{
  const f=pickerFixture();f.trigger.focus();
  let action=f.trigger.click();assert.equal(f.panel.hidden,false);assert.equal(f.status.textContent,'Loading');
  assert.equal(f.target.attributes['aria-busy'],'true');assert.equal(f.trigger.attributes['aria-expanded'],'true');
  assert.equal(f.trigger.textContent,'Reload');
  assert.deepEqual(f.pending[0].options,{headers:{Accept:'application/json'},cache:'no-store'});
  f.pending[0].resolve({ok:false,status:403,json(){throw Error('must not inspect denial body')}});
  await action;assert.equal(f.status.textContent,'Denied');assert.equal(f.target.children.length,0);
  assert.equal(f.target.attributes['aria-busy'],'false');assert.equal(f.doc.activeElement,f.trigger);
  action=f.trigger.click();f.pending[1].resolve({ok:false,status:409});await action;assert.equal(f.status.textContent,'Changed');
  action=f.trigger.click();f.pending[2].reject(Error('private network detail'));await action;assert.equal(f.status.textContent,'Error');
  action=f.trigger.click();f.pending[3].resolve({ok:true,status:200,json:async()=>{throw Error('private JSON detail');}});await action;assert.equal(f.status.textContent,'Error');
  action=f.trigger.click();f.pending[4].resolve(f.reply([]));await action;assert.equal(f.status.textContent,'None');
  action=f.trigger.click();f.pending[5].resolve(f.reply([{source_id:'incomplete'}]));await action;assert.equal(f.status.textContent,'Error');
  assert.deepEqual(f.added,[]);assert.equal(f.target.children.length,0);
});

test('older responses and detached buttons cannot add stale appointments after reselect',async()=>{
  const f=pickerFixture();const first=f.trigger.click(),second=f.trigger.click();
  f.pending[1].resolve(f.reply([f.item('current')]));await second;
  const staleButton=f.target.children[0].children[0];assert.equal(f.status.textContent,'Ready');
  f.pending[0].resolve(f.reply([f.item('stale')]));await first;
  assert.equal(f.target.children[0].children[0],staleButton);
  const third=f.trigger.click();staleButton.click();assert.deepEqual(f.added,[]);assert.equal(f.target.children.length,0);
  f.pending[2].resolve({ok:false,status:409});await third;assert.equal(f.status.textContent,'Changed');
});

test('explicit add uses one current calendar identity, preserves original and focuses next or trigger',async()=>{
  const f=pickerFixture();f.selected.add('already');const action=f.trigger.click();
  f.pending[0].resolve(f.reply([f.item('already'),f.item('first'),f.item('first'),f.item('second')]));await action;
  assert.equal(f.target.children.length,2);
  const first=f.target.children[0].children[0],second=f.target.children[1].children[0];first.focus();first.click();first.click();
  assert.equal(f.added.length,1);assert.equal(f.added[0].original.title,'Synthetic original');assert.equal(f.doc.activeElement,second);
  second.click();assert.equal(f.added.length,2);assert.equal(f.doc.activeElement,f.trigger);assert.equal(f.status.textContent,'Added');
  const reload=f.trigger.click();f.pending[1].resolve(f.reply([f.item('first'),f.item('second'),f.item('already')]));await reload;
  assert.equal(f.target.children.length,0);assert.equal(f.status.textContent,'All selected');assert.equal(f.added.length,2);
  // An explicit removal in the invoice releases the identity for later selection.
  f.selected.delete('first');const reselect=f.trigger.click();f.pending[2].resolve(f.reply([f.item('first'),f.item('second')]));await reselect;
  assert.equal(f.target.children.length,1);f.target.children[0].children[0].click();assert.equal(f.added.length,3);
});

test('late response failure does not replace newer results and focus stays outside during reload',async()=>{
  const f=pickerFixture();const first=f.trigger.click(),second=f.trigger.click();
  f.pending[1].resolve(f.reply([f.item('one')]));await second;
  const elsewhere=f.doc.createElement('input');elsewhere.focus();
  f.pending[0].reject(Error('older'));await first;assert.equal(f.status.textContent,'Ready');assert.equal(f.doc.activeElement,elsewhere);
  f.target.children[0].children[0].focus();const reload=f.trigger.click();assert.equal(f.doc.activeElement,f.trigger);
  f.pending[2].resolve(f.reply([]));await reload;
});

test('billable item without original remains selectable and distinct from empty results',async()=>{
  const f=pickerFixture();const action=f.trigger.click();
  const item=f.item('billing-only');delete item.original;
  f.pending[0].resolve(f.reply([item]));await action;
  assert.equal(f.status.textContent,'Ready');
  assert.equal(f.target.children[0].children[1].textContent,'Original unavailable');
  f.target.children[0].children[0].click();
  assert.equal(f.added.length,1);assert.equal(f.added[0].original,undefined);
});

test('saved invoice loader retains exact calendar identity independently of edited fields',()=>{
  const fs=require('node:fs'),vm=require('node:vm');
  const fields=['line_object_id','line_project_id','line_source_type','line_source_id','line_unit'];
  function row(){
    const nodes=new Map();const get=key=>{if(!nodes.has(key))nodes.set(key,{value:'',textContent:'',addEventListener(){}});return nodes.get(key);};
    return {querySelector:get,querySelectorAll(){return [];}};
  }
  const lines=[{source_type:'calendar_event',source_id:'event-a',description:'Edited A',quantity:'2',net_unit_price:'75',vat_rate:'19'},
    {source_type:'calendar_event',source_id:'event-b',description:'Edited B',quantity:'3',net_unit_price:'20',vat_rate:'19'},
    {project_id:'project',project_source_type:'time_group',project_source_id:'group',description:'Project',quantity:'1'},
    {description:'Manual',quantity:'1'}];
  for(const label of ['Termin','Appointment']) {
    const events=[];
    const body={children:[],append(value){this.children.push(value);},querySelectorAll(){return this.children;},dispatchEvent(event){events.push(event.type);}};
    const ids={'invoice-draft-lines':{textContent:JSON.stringify(lines)},
      'invoice-line-template':{dataset:{appointmentLabel:label},content:{firstElementChild:{cloneNode:row}}},
      'empty-lines':{},'sum-net':{},'sum-tax':{},'sum-gross':{}};
    const document={getElementById:id=>ids[id]||null,querySelector:()=>body};
    const context=vm.createContext({document,Event:class {constructor(type){this.type=type;}}});
    for (const script of ['invoice_amounts.js','invoice_draft_form.js']) {
      vm.runInContext(fs.readFileSync(require.resolve('../static/js/'+script),'utf8'),context);
    }
    const actual=body.children.map(el=>fields.slice(1,4).map(name=>el.querySelector(`[name="${name}"]`).value));
    assert.deepEqual(actual,[['','calendar_event','event-a'],['','calendar_event','event-b'],['project','time_group','group'],['','','']]);
    assert.deepEqual(body.children.map(el=>el.querySelector('.line-description').value),['Edited A','Edited B','Project','Manual']);
    assert.deepEqual(body.children.slice(0,2).map(el=>el.querySelector('.object-id').textContent),[label,label]);
    assert.deepEqual(events,['invoice-draft-restored']);
    assert.match(ids['sum-net'].textContent,/^210,00/);
    assert.match(ids['sum-tax'].textContent,/^39,90/);
    assert.match(ids['sum-gross'].textContent,/^249,90/);
  }
});


test('saved originals rehydrate by exact ID without changing editable lines; stale and revoked stay unavailable', async()=>{
  const f=pickerFixture(true);
  function row(id,description,type='calendar_event'){
    const result=f.doc.createElement('tr'), cell=f.doc.createElement('td'), field=f.doc.createElement('input');
    field.value=description;result.append(cell);result.firstElementChild=cell;
    result.querySelector=selector=>selector==='[name="line_source_type"]'?{value:type}:
      selector==='[name="line_source_id"]'?{value:id}:selector==='.line-description'?field:
      cell.children.find(child=>Object.hasOwn(child.attributes,'data-appointment-original'));
    f.draftBody.append(result);return {result,cell,field};
  }
  const a=row('a','Edited A'),b=row('b','Edited B'),manual=row('','Manual','');
  f.selected.add('a');f.selected.add('b');
  const response=[{...f.item('a'),original:{title:'Same title',description:'Original A'}},
    {...f.item('b'),original:{title:'Same title',description:'Original B'}}];
  const details=entry=>entry.cell.children[0];
  const values=entry=>details(entry).children[2].children.filter(x=>x.tagName==='dd').map(x=>x.textContent);
  const initial=f.draftBody.listeners['invoice-draft-restored']();
  assert.equal(f.panel.hidden,true);assert.equal(details(a).textContent,'Loading');
  f.pending[0].resolve(f.reply(response));await initial;
  assert.deepEqual(values(a).slice(0,2),['Same title','Original A']);
  assert.deepEqual(values(b).slice(0,2),['Same title','Original B']);
  assert.equal(manual.cell.children.length,0);assert.deepEqual(f.added,[]);
  assert.deepEqual([a.field.value,b.field.value],['Edited A','Edited B']);
  const old=f.trigger.click(), latest=f.trigger.click();
  f.pending[2].resolve({ok:false,status:403});await latest;
  f.pending[1].resolve(f.reply(response));await old;
  assert.equal(details(a).textContent,'Original unavailable');assert.equal(details(b).textContent,'Original unavailable');
  const next=f.trigger.click();f.pending[3].resolve(f.reply([response[0],response[0],response[1]]));await next;
  assert.equal(details(a).textContent,'Original unavailable');assert.deepEqual(values(b).slice(0,2),['Same title','Original B']);
  assert.deepEqual([a.field.value,b.field.value],['Edited A','Edited B']);assert.deepEqual(f.added,[]);
});
