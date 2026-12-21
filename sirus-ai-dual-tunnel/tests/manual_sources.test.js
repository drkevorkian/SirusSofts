'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const path=require('node:path');
const window={};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../ubuntu/web/manual_sources.js'),'utf8'),
                   {window});
const parse=window.SirusManualSources.parse;
const sha='f29ffa50ce28'+'e'.repeat(52);
const block='[[SIRUS_MANUAL_SOURCES_START]]\n'+
  '[M1] SSV 2027 DEFENDER_TRAXTER HD11 - Shop Manual_SM91Y027_en.pdf | PDF page 298 | SHA256 '+sha+'\n'+
  '[M2] SSV 2027 DEFENDER_TRAXTER HD11 - Shop Manual_SM91Y027_en.pdf | PDF page 289 | SHA256 '+sha+'\n'+
  '[[SIRUS_MANUAL_SOURCES_END]]\n\n'+
  'These pages exist, but the model did not produce a procedure.';
let out=parse(block);
assert.equal(out.sources.length,2);
assert.equal(out.sources[0].sha,sha);
assert.equal(out.sources[0].page,298);
assert.equal(out.sources[1].page,289);
assert(!out.prose.includes('[[SIRUS'));
assert(out.prose.includes('model did not produce'));
out=parse('* [M1] HD11 shop.pdf | PDF page 298 | SHA256 f29ffa50ce28\nOther text');
assert.equal(out.sources.length,1);
assert.equal(out.sources[0].sha,'f29ffa50ce28');
out=parse('Hello, no manual references here.');
assert.equal(out.sources.length,0);
out=parse('[[SIRUS_MANUAL_SOURCES_START]]\n'+
  '[M1] fake.pdf | PDF page 0 | SHA256 '+sha+'\n'+
  '[M2] bad.pdf | PDF page 20001 | SHA256 '+sha+'\n'+
  '[[SIRUS_MANUAL_SOURCES_END]]\nResult');
assert.equal(out.sources.length,0);
console.log('PASS: verified manual citation manifests, legacy refs and bounded pages');

const reviewed=block.replace('These pages exist, but the model did not produce a procedure.',
 'The instruction refers to [M1, p. 298].\n'+
 'Inline `[M2]`, escaped \\[M2], and an unknown reference [M99].\n'+
 '> A quoted example [M2].\n```text\n[M2]\n```\n    [M2]');
assert.equal(parse(reviewed).sources[0].reference,'referenced');
assert.equal(parse(reviewed).sources[1].reference,'retrieved');
assert.equal(parse(block).sources[0].reference,'retrieved');
assert.equal(parse('* [M1] Legacy.pdf | PDF page 298 | SHA256 '+sha+'\nAnswer [M1]').sources[0].reference,'unknown');
const samePage=block.replace('PDF page 289','PDF page 298');
const merged=parse(samePage);
assert.equal(merged.sources.length,1);
assert.equal(Array.from(merged.sources[0].numbers).join(','),'1,2');

const result=window.SirusManualSources.pageDraft({sha,page:298},'My existing question.');
assert.equal(result,'manual-page '+sha+' 298\nMy existing question.');
assert.equal(window.SirusManualSources.pageDraft({sha,page:289},result),
             'manual-page '+sha+' 289\nMy existing question.');
assert.equal(window.SirusManualSources.pageDraft({sha:'../private',page:298}),null);
assert.equal(window.SirusManualSources.pageDraft({sha,page:20001}),null);

// Run the actual page-card renderer and click callback against a minimal
// local DOM. The only fetch attempt can be the normal app bootstrap.
class TestNode{
 constructor(tag){this.tag=tag;this.children=[];this.value='';}
 append(...nodes){this.children.push(...nodes);}
 addEventListener(){}
 dispatchEvent(event){this.event=event.type;}
 focus(){this.focused=true;}
 setSelectionRange(a,b){this.selection=[a,b];}
}
const nodes=new Map();
const get=id=>{if(!nodes.has(id))nodes.set(id,new TestNode('field'));return nodes.get(id);};
let requests=0;
const sandbox=vm.createContext({
 window:{SirusManualSources:window.SirusManualSources,setInterval(){}},
 document:{createElement:tag=>new TestNode(tag),getElementById:get},
 fetch:async()=>{requests++;throw Error('offline test');},
 TextEncoder,Event:class{constructor(type){this.type=type;}}
});
vm.runInContext(fs.readFileSync(path.join(__dirname,'../ubuntu/web/app.js'),'utf8'),sandbox);
sandbox.article=new TestNode('article');sandbox.sourceBlock=block;
assert.equal(vm.runInContext('drawManualSources(article,sourceBlock)',sandbox),block);
assert.equal(sandbox.article.children.length,0);
vm.runInContext('s.role="admin";drawManualSources(article,sourceBlock)',sandbox);
assert.equal(sandbox.article.children[0].children[1].children[1].textContent,'PDF page 298 · Retrieved only');
assert.equal(sandbox.article.children[0].children[1].children[3].children[0].textContent,'View PDF page');
sandbox.article=new TestNode('article');sandbox.sourceBlock=reviewed;
vm.runInContext('drawManualSources(article,sourceBlock)',sandbox);
assert.equal(sandbox.article.children[0].children[1].children[1].textContent,'PDF page 298 · Referenced in answer');
assert.equal(sandbox.article.children[0].children[2].children[1].textContent,'PDF page 289 · Retrieved only');
const button=sandbox.article.children[0].children[1].children[3].children[2];
assert.equal(button.tag,'button');
assert.equal(button.textContent,'Ask about this page');
get('prompt').value='My existing question.';
const before=requests;
button.onclick();
assert.equal(requests,before);
assert.equal(get('prompt').value,result);
assert.equal(get('prompt').event,'input');
assert.equal(get('prompt').focused,true);
assert.equal(get('useManuals').checked,true);
assert.deepEqual(get('prompt').selection,[result.length,result.length]);
get('prompt').value='x'.repeat(16000);
button.onclick();
assert.equal(get('prompt').value.length,16000);
sandbox.article=new TestNode('article');sandbox.sourceBlock=samePage;
vm.runInContext('drawManualSources(article,sourceBlock)',sandbox);
assert(sandbox.article.children[0].children[1].children[0].textContent.startsWith('M1, M2 ·'));
sandbox.window.SirusManualSources={parse(raw){
 const old=parse(raw);old.sources.forEach(item=>delete item.numbers);return old;
}};
sandbox.article=new TestNode('article');
vm.runInContext('drawManualSources(article,sourceBlock)',sandbox);
assert(sandbox.article.children[0].children[1].children[0].textContent.startsWith('M1 ·'));
assert.equal(sandbox.article.children[0].children[1].children[3].children.length,2);
console.log('PASS: private citation action drafts the exact page and does not send');
