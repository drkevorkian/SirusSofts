'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const src=fs.readFileSync(path.join(__dirname,'../ubuntu/web/manual.js'),'utf8');
const sha='a'.repeat(64);
async function fixture({pages=20000,initial=150,ok=true,metaSha=sha}={}){
 let requests=[],metadata=[],pending=[],frames=[],resize;
 const nodes=new Map();
 class El{
  constructor(tag='div'){Object.assign(this,{tag,children:[],dataset:{},style:{},hidden:false,value:'',listeners:{},clientHeight:580,clientWidth:1000,scrollTop:0});}
  append(...items){for(const n of items)this.insertBefore(n,null);}
  insertBefore(n,ref){n.remove();const i=ref?this.children.indexOf(ref):-1;this.children.splice(i<0?this.children.length:i,0,n);n.parent=this;}
  remove(){if(this.parent){const i=this.parent.children.indexOf(this);if(i>=0)this.parent.children.splice(i,1);this.parent=null;}}
  addEventListener(k,f){this.listeners[k]=f;}
  blur(){document.activeElement=null;}
  set src(value){this.url=value;requests.push(value);pending.push(this);}
  removeAttribute(k){if(k==='src')this.url='';}
 }
 const get=id=>{if(!nodes.has(id))nodes.set(id,new El());return nodes.get(id);};
 const document={getElementById:get,createElement:t=>new El(t),activeElement:null};
 const location={href:'https://fixture.invalid/Gentoo/AI/manual.html?sha='+sha.slice(0,12)+'&page='+initial,search:'?sha='+sha.slice(0,12)+'&page='+initial};
 const ctx=vm.createContext({document,location,URL,URLSearchParams,history:{replaceState(_,__,u){location.href=u.href;}},
  fetch:async(url,opts)=>{metadata.push([url,opts]);return {ok,json:async()=>({sha256:metaSha,title:'Synthetic manual',pages})};},
  requestAnimationFrame:f=>frames.push(f),ResizeObserver:class{constructor(f){resize=f;}observe(){}},
  setTimeout:()=>1,clearTimeout(){}});
 vm.runInContext(src,ctx);
 await new Promise(r=>setImmediate(r));
 function settle(){const img=pending.shift();assert(img);img.onload();}
 function flush(){while(pending.length)settle();}
 function scrollTo(p){const pitch=parseInt(get('manualPages').children[0].style.height);get('manualScroll').scrollTop=(p-1)*pitch;get('manualScroll').listeners.scroll();while(frames.length)frames.shift()();}
 function active(){return Number(new URL(location.href).searchParams.get('page'));}
 return {ctx,get,metadata,requests,pending,settle,flush,scrollTo,active,resize};
}
(async()=>{
 const f=await fixture();assert.equal(f.metadata.length,1);
 assert.equal(f.metadata[0][0],'/ai/api/manuals/meta/'+sha.slice(0,12));
 assert.equal(f.metadata[0][1].credentials,'same-origin');
 assert.equal(f.metadata[0][1].cache,'no-store');
 assert.equal(f.active(),150);assert(f.requests[0].includes('/150?size=full'));
 assert(f.pending.length<=2);f.flush();assert.equal(f.get('manualStatus').textContent,'Page 150 of 20000');
 f.scrollTo(151);f.flush();assert.equal(f.active(),151);
 f.scrollTo(19999);assert(f.pending.length<=2);f.flush();
 assert.equal(f.active(),19999);assert(f.get('manualPages').children.length<=12);
 assert(f.requests.every(u=>new RegExp('^/ai/api/manuals/page/'+sha+'/[1-9][0-9]*\\?size=full$').test(u)));
 f.get('pageNumber').value='20000';f.get('pageForm').onsubmit({preventDefault(){}});f.flush();
 assert.equal(f.active(),20000);assert(f.get('nextPage').disabled);
 f.get('manualScroll').clientWidth=600;f.resize();f.flush();assert.equal(f.active(),20000);
 const denied=await fixture({ok:false});assert.equal(denied.requests.length,0);
 const mismatched=await fixture({metaSha:'b'.repeat(64)});assert.equal(mismatched.requests.length,0);
 const oversized=await fixture({pages:20001});assert.equal(oversized.requests.length,0);
 const fail=await fixture({initial:1});fail.pending.shift().onerror();const count=fail.requests.length;
 fail.scrollTo(2);fail.flush();assert.equal(fail.requests.length,count);
 assert.equal(fail.get('retryPage').hidden,false);
 fail.get('retryPage').onclick();fail.flush();assert.equal(fail.get('manualStatus').textContent,'Page 2 of 20000');
 // Rapid jumps retain the global two-request bound while old loads finish.
 const fast=await fixture({initial:1});fast.scrollTo(500);fast.scrollTo(10000);
 assert.equal(fast.requests.length,2);fast.flush();assert.equal(fast.active(),10000);
 assert(fast.requests.some(u=>u.includes('/10000?size=full')));
 assert(fast.get('manualPages').children.length<=12);
 console.log('PASS: actual viewer JS; cited jumps, bounded prefetch, scroll, invalid metadata, fail/retry and rapid navigation');
})().catch(e=>{console.error(e);process.exitCode=1;});
