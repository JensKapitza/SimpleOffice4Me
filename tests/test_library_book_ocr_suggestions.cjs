const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const fs=require('node:fs');
const path=require('node:path');
const template=fs.readFileSync(path.join(__dirname,'../templates/library/index.html'),'utf8');
const start=template.indexOf('  let ocrRevision');
const end=template.indexOf("  document.getElementById('library-ocr-optimize-form')?.addEventListener('submit'",start);
assert.ok(start>=0&&end>start);
const exact=template.slice(start,end);
function app(fetch, lang="de") {
 const nodes={};
 for(const id of ['library-ocr-optimize-form','library-ocr-analyze','library-ocr-mode','library-ocr-page','library-ocr-page-number','ocr-straighten','ocr-brighten','library-ocr-text','library-ocr-tags','library-ocr-result','library-ocr-preview','library-ocr-download','library-ocr-book-suggestions']){
  nodes[id]={value:'',textContent:'',dataset:{},on:{},addEventListener(e,fn){this.on[e]=fn;},removeAttribute(){}};
 }
 nodes['library-ocr-optimize-form'].elements={straighten:{checked:true},brighten:{checked:true}};
 const context={document:{documentElement:{lang},getElementById:id=>nodes[id]}, fetch, URL:{revokeObjectURL(){}}, FormData:class{set(){}}};
 vm.runInNewContext(exact,context);
 return {nodes,click:()=>nodes['library-ocr-analyze'].on.click(),result:nodes['library-ocr-book-suggestions']};
}
const response=(body,ok=true)=>({ok,json:async()=>body});
test('recognized fields appear as literal plain text and original OCR stays readable',async()=>{
 const x=app(async()=>response({book_suggestions:{title:['Wasser & Licht'],isbn:['9780306406157'],authors:['Ada Beispiel']},text:'Originaltext'}));
 await x.click();
 assert.equal(x.result.value,'ISBN: 9780306406157\nTitel: Wasser & Licht\nAutor/in: Ada Beispiel');
 assert.equal(x.nodes['library-ocr-text'].value,'Originaltext');
});
test('late result is discarded after changing the selected page',async()=>{
 let released;
 const x=app(()=>new Promise(r=>{released=r;}));
 const old=x.click();
 x.nodes['library-ocr-page-number'].on.change();
 released(response({book_suggestions:{title:['Alte Seite']},text:'Alt'}));
 await old;
 assert.equal(x.result.value,'');
 assert.equal(x.nodes['library-ocr-text'].value,'');
});
test('failed new attempt does not keep book suggestions from a prior attempt',async()=>{
 let n=0;
 const x=app(async()=>++n===1?response({book_suggestions:{title:['Erster Titel']}}):response({error:'OCR nicht verfügbar'},false));
 await x.click();
 assert.match(x.result.value,/Erster Titel/);
 await x.click();
 assert.equal(x.result.value,'');
 assert.equal(x.nodes['library-ocr-result'].textContent,'OCR nicht verfügbar');
});

test('English suggests no invented book metadata and keeps the original text',async()=>{
 const x=app(async()=>response({book_suggestions:{isbn:[]},text:'An unlabelled line'}),'en');
 await x.click();
 assert.match(x.result.value,/No clear book details recognized/);
 assert.equal(x.nodes['library-ocr-text'].value,'An unlabelled line');
});
