'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const source=fs.readFileSync(process.env.SIRUS_TEST_APP||path.join(__dirname,'../ubuntu/web/app.js'),'utf8');
const key='sirus-ai-active-job-v1',job='a'.repeat(32),conv='b'.repeat(32);
const stored=()=>JSON.stringify({job,conversation:conv,role:'admin',username:'operator',started:Date.now()});
const tick=()=>new Promise(resolve=>setImmediate(resolve));

async function browser(storage=new Map()){
 const nodes=new Map();
 const element=id=>{
  if(!nodes.has(id))nodes.set(id,{value:'',textContent:'',style:{},addEventListener(){}});
  return nodes.get(id);
 };
 const scope=vm.createContext({
  window:{setInterval(){}},
  document:{getElementById:element},setTimeout:fn=>setImmediate(fn),
  fetch:async()=>{throw Error('disabled bootstrap in offline test');},
  sessionStorage:{
   setItem(name,value){storage.set(name,value);},
   getItem(name){return storage.get(name)??null;},
   removeItem(name){storage.delete(name);}
  }
 });
 vm.runInContext(source,scope);await tick();
 vm.runInContext('globalThis.realSidebar=refreshConversations',scope);
 vm.runInContext(`s.role='admin';s.username='operator';
  draw=()=>{};inventory=()=>{};renderAttachments=()=>{};
  nav=()=>{};refreshConversations=async()=>{};loadState=async()=>{};`,scope);
 return {scope,storage,element,eval:code=>vm.runInContext(code,scope),route(fn){
  scope.route=fn;vm.runInContext('api=route',scope);
 }};
}
async function until(test){
 for(let i=0;i<50;i++){
  if(test())return;
  await tick();
 }
 throw Error('watcher did not settle');
}
function http(status){return Object.assign(Error('fixture transport'),{status});}

(async()=>{
 const prepare=async()=>{
  const b=await browser();
  b.eval(`s.id='${conv}';s.models={windows:['local-model']};s.workerOS={windows:'Windows 11',mac:null,cpu:'Gentoo Linux'}`);
  b.element('model').value='local-model';
  b.element('prompt').value='  A legitimate question.  ';
  return b;
 };
 for(const response of ['rejected','bad-receipt']){
  const b=await prepare();
  const receipt=new Promise(r=>{b.resolveReceipt=r;});
  let posts=0;
  b.route(async(p,m)=>{
   assert.equal(p,'/jobs');assert.equal(m,'POST');posts++;
   await receipt;
   if(response==='rejected')throw http(503);
   return {job_id:'not-a-valid-job'};
  });
  const waiting=b.eval('send({preventDefault(){}})');
  await until(()=>posts===1);
  assert.equal(b.element('prompt').value,'  A legitimate question.  ');
  assert.equal(b.eval('s.msgs.length'),0);
  await b.eval('send({preventDefault(){}})');
  b.resolveReceipt();await waiting;
  assert.equal(posts,1);
  assert.equal(b.element('prompt').value,'  A legitimate question.  ');
  assert.match(b.element('progress').textContent,/Check the conversation before retrying/);
  assert(!b.eval('s.busy'));assert(!b.storage.has(key));
 }
 for(const [progress,wanted] of [
  [{state:'queued',worker:'mac'},'Queued at the inference coordinator…'],
  [{state:'running',worker:'windows'},'Generating on WINDOWS worker (Windows 11)…'],
  [{state:'running',worker:'mac'},'Generating on MAC worker (OS unverified)…'],
  [{state:'running'},'Inference running; worker not reported…'],
  [{state:'running',worker:'unexpected worker'},'Inference running; worker not reported…'],
  [{state:'running',worker:'ubuntu'},'Inference running; worker not reported…'],
  [{state:'running',worker:'cpu'},'Generating on CPU worker (Gentoo Linux)…'],
  [{state:'starting'},'Waiting for an inference update…'],
 ]){
  const b=await prepare();let next;
  const terminal=new Promise(r=>{next=r;});let polls=0;
  b.route(async(p,m)=>{
   if(p==='/jobs'&&m==='POST')return {job_id:job};
   if(p==='/jobs/'+job)return polls++===0?progress:terminal;
   if(p==='/conversations/'+conv)return {messages:[]};
   throw Error('unexpected fixture route '+p);
  });
  const watching=b.eval('send({preventDefault(){}})');
  await until(()=>polls>1);
  assert.equal(b.element('progress').textContent,wanted);
  next({state:'completed',worker:'windows'});await watching;
  assert.equal(b.element('progress').textContent,'Completed on WINDOWS worker (Windows 11)');
 }
 const sidebar=await prepare(),deferred=[];
 sidebar.eval('refreshConversations=realSidebar');
 sidebar.route(async(p,m)=>{
  if(p==='/jobs'&&m==='POST')return {job_id:job};
  if(p==='/jobs/'+job)return {state:'completed',worker:'windows'};
  if(p==='/conversations/'+conv)return {messages:[{role:'assistant',content:'Verified answer.'}]};
  if(p==='/conversations')return new Promise(resolve=>deferred.push(resolve));
  throw Error('unexpected fixture route '+p);
 });
 const submission=sidebar.eval('send({preventDefault(){}})');
 await until(()=>sidebar.element('progress').textContent==='Completed on WINDOWS worker (Windows 11)');
 await submission;
 assert.equal(sidebar.eval('s.msgs[0].content'),'Verified answer.');
 assert.equal(deferred.length,2);
 deferred[1]({conversations:[{title:'Fresh list'}]});await tick();
 deferred[0]({conversations:[{title:'Superseded list'}]});await tick();
 assert.equal(sidebar.eval('s.convs[0].title'),'Fresh list');
 const oldAccount=sidebar.eval('refreshConversations()');
 await until(()=>deferred.length===3);
 sidebar.eval("s.username='different-account';s.convs=[]");
 deferred[2]({conversations:[{title:'Private old list'}]});await oldAccount;
 assert.equal(sidebar.eval('s.convs.length'),0);

 const edited=await prepare();
 const receipt=new Promise(r=>{edited.resolveReceipt=r;});
 edited.route(async(p,m)=>{
  if(p==='/jobs'&&m==='POST')return receipt;
  if(p==='/jobs/'+job)return {state:'completed',worker:'windows'};
  if(p==='/conversations/'+conv)return {messages:[{role:'assistant',content:'Saved answer.'}]};
  throw Error('unexpected fixture route '+p);
 });
 const editing=edited.eval('send({preventDefault(){}})');
 edited.element('prompt').value='Draft for a different question.';
 edited.resolveReceipt({job_id:job});await editing;
 assert.equal(edited.element('prompt').value,'Draft for a different question.');
 assert.equal(edited.eval('s.msgs[0].content'),'Saved answer.');

 const initial=await browser();let resolve;
 const pending=new Promise(r=>{resolve=r;});
 const calls=[];
 initial.eval(`s.id='${conv}';s.models={windows:['local-model']};s.workerOS={windows:'Windows 11',mac:null,cpu:'Gentoo Linux'}`);
 initial.element('model').value='local-model';
 initial.element('prompt').value='A legitimate question.';
 initial.route(async(p,m='GET',body)=>{
  calls.push([p,m]);
  if(p==='/jobs'&&m==='POST'){assert.equal(body.message,'A legitimate question.');return {job_id:job};}
  if(p==='/jobs/'+job)return pending;
  if(p==='/conversations/'+conv)return {messages:[{role:'assistant',content:'Saved answer.'}]};
  throw Error('unexpected fixture route '+p);
 });
 const submitted=initial.eval('send({preventDefault(){}})');
 await until(()=>initial.storage.has(key));
 assert.equal(initial.element('prompt').value,'');
 const saved=initial.storage.get(key);
 assert(!saved.includes('A legitimate question.'));
 assert.deepEqual(Object.keys(JSON.parse(saved)).sort(),['conversation','job','role','started','username']);
 assert.equal(JSON.parse(saved).job,job);
 resolve({state:'completed',worker:'windows'});
 await submitted;
 assert.equal(calls.filter(([,method])=>method==='POST').length,1);
 assert(!initial.storage.has(key));

 const restored=await browser(new Map([[key,saved]]));
 const resumed=[];let polls=0,reads=0,oldConversation;
 const loading=new Promise(r=>{oldConversation=r;});
 restored.route(async(p,m='GET')=>{
  resumed.push([p,m]);
  if(p==='/conversations/'+conv){
   if(++reads===1)return loading;
   return {messages:[{role:'assistant',content:'Recovered answer.'}]};
  }
  if(p==='/jobs/'+job){
   if(++polls===1)throw http(503);
   if(polls===2)return {state:'running'};
   return {state:'completed',worker:'mac'};
  }
  throw Error('unexpected fixture route '+p);
 });
 assert.equal(restored.eval('resumeActiveJob()'),true);
 assert.equal(restored.eval('s.id'),conv);
 assert.equal(restored.eval('s.busy'),true);
 await until(()=>!restored.eval('s.busy'));
 oldConversation({messages:[{role:'assistant',content:'Outdated prefetch.'}]});
 await tick();
 assert.equal(restored.eval('s.msgs[0].content'),'Recovered answer.');
 assert.equal(restored.element('progress').textContent,'Completed on MAC worker (OS unverified)');
 assert.equal(polls,3);
 assert(resumed.every(([,method])=>method==='GET'));
 assert(!restored.storage.has(key));

 for(const [mode,receipt] of [
  ['other identity',JSON.stringify({...JSON.parse(stored()),username:'other'})],
  ['expired',JSON.stringify({...JSON.parse(stored()),started:Date.now()-3600001})],
  ['malformed','{invalid'],
  ['untrusted locator',JSON.stringify({...JSON.parse(stored()),job:'../invalid'})],
  ['guest',stored()]
 ]){
  const refused=await browser(new Map([[key,receipt]]));
  if(mode==='guest')refused.eval("s.role='guest';s.username=null");
  refused.route(async()=>assert.fail(mode+' should not fetch'));
  assert.equal(refused.eval('resumeActiveJob()'),false,mode);
  assert.equal(refused.storage.has(key),false,mode);
 }
 const missing=await browser(new Map([[key,stored()]]));
 missing.route(async(p,m='GET')=>{
  assert.equal(m,'GET');
  if(p==='/jobs/'+job)throw http(404);
  return {messages:[]};
 });
 assert.equal(missing.eval('resumeActiveJob()'),true);
 await until(()=>!missing.eval('s.busy'));
 assert(!missing.storage.has(key));
 assert.match(missing.element('progress').textContent,/no longer available/);
 console.log('PASS: signed-in acceptance, reload recovery, transient reconnect, read-only polling, account/expiry guards');
})().catch(error=>{console.error(error);process.exitCode=1;});
