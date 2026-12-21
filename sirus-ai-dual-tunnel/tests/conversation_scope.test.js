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
  if(!nodes.has(id))nodes.set(id,{value:'',textContent:'',style:{},addEventListener(type,fn){this[type]=fn;}});
  return nodes.get(id);
 };
 const scope=vm.createContext({
  window:{setInterval(){}},FormData,
  document:{getElementById:element},setTimeout:fn=>setImmediate(fn),
  fetch:async()=>{throw Error('disabled bootstrap in offline test');},
  sessionStorage:{
   setItem(name,value){storage.set(name,value);},
   getItem(name){return storage.get(name)??null;},
   removeItem(name){storage.delete(name);}
  }
 });
 vm.runInContext(source,scope);await tick();
 vm.runInContext(`s.role='admin';s.username='operator';
  draw=()=>{};inventory=()=>{};renderAttachments=()=>{};
  nav=()=>{};panel=()=>{};refreshConversations=async()=>{};loadState=async()=>{};`,scope);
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

const deferred=()=>{let resolve;const promise=new Promise(r=>{resolve=r;});return {promise,resolve};};

(async()=>{
 const b=await browser(),slow=deferred(),poll=deferred(),upload=deferred();
 const calls=[];
 let holdingPoll=false;
 b.route(async(p,m='GET')=>{
  calls.push([p,m]);
  if(p==='/conversations/A')return slow.promise;
  if(p==='/conversations/B')return {messages:[{content:'Opened B'}]};
  if(p==='/conversations/B/attachments'&&m==='GET'){
   if(holdingPoll)return poll.promise;
   return {attachments:[{id:'b'}]};
  }
  if(p==='/conversations/B/attachments'&&m==='POST')return upload.promise;
  if(p==='/conversations/C')return {messages:[{content:'Opened C'}]};
  if(p==='/conversations/C/attachments')return {attachments:[{id:'c'}]};
  if(p==='/conversations/A/attachments')return {attachments:[{id:'a'}]};
  throw Error('Unexpected route '+p);
 });
 const a=b.eval("openConversation('A')");
 await b.eval("openConversation('B')");
 slow.resolve({messages:[{content:'Late A'}]});await a;
 assert.equal(b.eval('s.id'),'B');
 assert.equal(b.eval('s.msgs[0].content'),'Opened B');
 assert.equal(b.eval('s.attachments[0].id'),'b');

 holdingPoll=true;const stale=b.eval('refreshAttachments()');
 await b.eval("openConversation('C')");
 poll.resolve({attachments:[{id:'stale-b'}]});await stale;
 assert.equal(b.eval('s.attachments[0].id'),'c');

 holdingPoll=false;await b.eval("openConversation('B')");
 b.element('chatAttach').files=['first fixture','second fixture'];
 const pending=b.element('chatAttach').change();
 await until(()=>calls.some(([p,m])=>p==='/conversations/B/attachments'&&m==='POST'));
 await b.eval("openConversation('C')");
 assert.equal(b.eval('s.id'),'B','cannot switch mid-upload');
 upload.resolve({});await pending;
 assert.equal(calls.filter(([,m])=>m==='POST').length,2);
 assert(calls.filter(([,m])=>m==='POST').every(([p])=>p==='/conversations/B/attachments'));
 await b.eval("openConversation('C')");assert.equal(b.eval('s.id'),'C');
 console.log('PASS: actual browser navigation retains latest conversation, drops stale attachment poll, keeps batch upload on original chat');
})().catch(error=>{console.error(error);process.exitCode=1;});
