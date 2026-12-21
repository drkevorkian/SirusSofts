'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const src=fs.readFileSync(path.join(__dirname,'../ubuntu/web/app.js'),'utf8');
const conv='a'.repeat(32),job='b'.repeat(32);
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const coder='sirussofts-coder',alternate='alternate-local',amd='amd-local';
const models={windows:[coder],mac:[alternate],nvidia:[alternate],amd:[amd]};

class Option{
 constructor(label,value){this.label=label;this.value=value;}
}
class TestNode{
 constructor(){this.children=[];this.value='';this.disabled=false;this.listeners={};this.style={};}
 replaceChildren(...items){this.children=items;this.value=items[0]?.value??'';}
 add(option){this.children.push(option);if(this.children.length===1)this.value=option.value;}
 querySelector(){return this.button??(this.button={});}
 addEventListener(event,fn){this.listeners[event]=fn;}
 change(value){this.value=value;this.listeners.change();}
}

(async()=>{
 const nodes=new Map();
 const field=id=>{if(!nodes.has(id))nodes.set(id,new TestNode());return nodes.get(id);};
 const scope=vm.createContext({
  window:{setInterval(){}},document:{getElementById:field},Option,
  fetch:async()=>{throw Error('offline bootstrap');}
 });
 vm.runInContext(src,scope);await tick();
 const run=code=>vm.runInContext(code,scope);
 scope.fixtureModels=models;
 run(`s.role='admin';s.username='operator';s.id='${conv}';s.models=fixtureModels;
  nav=()=>{};draw=()=>{};renderAttachments=()=>{};refreshConversations=async()=>{};`);
 field('worker').value='auto';
 run('inventory()');
 assert.equal(field('model').value,coder);

 field('model').change(alternate);
 run('inventory()');
 assert.equal(field('model').value,alternate);

 field('worker').change('amd');
 assert.equal(field('model').value,alternate);
 assert.equal(field('model').children.find(option=>option.value===alternate).disabled,true);
 assert.deepEqual(field('model').children.map(option=>option.value),[amd,alternate]);
 assert.equal(field('send').disabled,true);
 field('prompt').value='A draft question.';
 scope.route=async()=>assert.fail('Unavailable choice must never send a request');
 run('api=route');
 await run('send({preventDefault(){}})');
 assert.equal(field('prompt').value,'A draft question.');
 assert.match(field('progress').textContent,/available local model/);

 field('worker').change('nvidia');
 assert.equal(field('model').value,alternate);
 assert.equal(field('send').disabled,false);
 assert.deepEqual(field('model').children.map(option=>option.value),[alternate]);
 assert(field('researchModel').children.some(option=>option.value===coder));

 const posts=[];
 scope.route=async(p,m='GET',body)=>{
  if(p==='/jobs'&&m==='POST'){posts.push(body);return {job_id:job};}
  if(p==='/jobs/'+job)return {state:'completed',worker:'nvidia'};
  if(p==='/conversations/'+conv)return {messages:[]};
  if(p==='/state')return {models,role:'admin',username:'operator'};
  throw Error('unexpected route '+p);
 };
 run('api=route');
 await run('send({preventDefault(){}})');
 assert.equal(posts.length,1);
 assert.equal(posts[0].model_id,alternate);
 assert.equal(posts[0].target,'nvidia');
 assert.equal(field('model').value,alternate);

 field('worker').change('auto');
 scope.route=async()=>({models,role:'admin',username:'new-account'});
 run('api=route');
 await run('loadState()');
 assert.equal(field('model').value,coder);

 scope.route=async()=>({models,role:'guest'});
 run('api=route');
 await run('loadState()');
 assert.equal(field('model').value,coder);
 assert.equal(field('model').disabled,true);
 console.log('PASS: actual model choice through POST, target filtering, unavailable guard, guest and account defaults');
})().catch(error=>{console.error(error);process.exitCode=1;});
