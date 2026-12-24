'use strict';
const $=id=>document.getElementById(id);
const sha=new URLSearchParams(location.search).get('sha')||'';
const requested=Number(new URLSearchParams(location.search).get('page')||1);
const viewport=$('manualScroll'),pages=$('manualPages');
const MAX_IN_FLIGHT=2, MAX_WINDOW=12;
const rows=new Map();
let total=0,page=1,fullSha='',pitch=800,inFlight=0,scheduled=false,blocked=false;
function note(text){$('manualStatus').textContent=text;}
function validSha(s){return /^[0-9a-f]{12}(?:[0-9a-f]{52})?$/.test(s);}
function src(n){return '/ai/api/manuals/page/'+fullSha+'/'+n+'?size=full';}
function heightForViewport(){
 // Keep even a maximum-size supported document under browser scroll-height limits.
 return Math.max(240,Math.min(1200,Math.floor(15000000/total),
  Math.max(viewport.clientHeight,Math.round(viewport.clientWidth*1.25))));
}
function updateControls(n){
 page=n;
 if(document.activeElement!==$('pageNumber'))$('pageNumber').value=String(n);
 $('prevPage').disabled=n===1;
 $('nextPage').disabled=n===total;
 $('retryPage').hidden=!blocked;
 const current=rows.get(n);
 note(blocked?'Rendering paused after an unavailable page. Retry when ready.':
  'Page '+n+' of '+total+(current&&current.state==='ready'?'':' · rendering nearby pages…'));
 const url=new URL(location.href);
 if(url.searchParams.get('sha')!==fullSha||url.searchParams.get('page')!==String(n)){
  url.searchParams.set('sha',fullSha);url.searchParams.set('page',String(n));
  history.replaceState(null,'',url);
 }
}
function createRow(n){
 const row=document.createElement('section');
 row.className='manual-virtual-page';row.dataset.page=String(n);
 row.style.height=pitch+'px';
 const heading=document.createElement('h2');heading.textContent='PDF page '+n;
 const body=document.createElement('div');body.className='manual-virtual-image';
 const placeholder=document.createElement('span');
 placeholder.className='manual-placeholder';placeholder.textContent='Waiting to render…';
 body.append(placeholder);row.append(heading,body);
 return {row,body,placeholder,state:'waiting'};
}
function loadRow(n,item){
 item.state='loading';inFlight++;
 const img=document.createElement('img');img.alt='Rendered PDF page '+n;
 img.hidden=true;img.decoding='async';item.image=img;item.body.append(img);
 item.placeholder.textContent='Rendering page '+n+'…';
 let settled=false;
 const finish=ok=>{
  if(settled)return;settled=true;inFlight--;
  img.onload=null;img.onerror=null;clearTimeout(timer);
  if(rows.get(n)===item){
   item.state=ok?'ready':'error';
   if(ok){img.hidden=false;item.placeholder.remove();}
   else{img.remove();item.image=null;item.placeholder.textContent='Page preview unavailable.';blocked=true;}
  }
  updateControls(page);pump();
 };
 const timer=setTimeout(()=>{img.removeAttribute('src');finish(false);},35000);
 img.onload=()=>finish(true);img.onerror=()=>finish(false);
 img.src=src(n);
}
function pump(){
 if(blocked)return;
 const visibleEnd=Math.min(total,Math.floor((viewport.scrollTop+viewport.clientHeight-1)/pitch)+1);
 const wanted=[...rows.entries()].filter(([n,item])=>item.state==='waiting'&&n>=page-1&&n<=visibleEnd+1);
 wanted.sort((a,b)=>Math.abs(a[0]-page)-Math.abs(b[0]-page)||a[0]-b[0]);
 for(const [n,item] of wanted){if(inFlight>=MAX_IN_FLIGHT)break;loadRow(n,item);}
}
function render(){
 if(!total)return;
 const first=Math.max(1,Math.min(total,Math.floor(viewport.scrollTop/pitch)+1));
 const last=Math.max(first,Math.min(total,Math.floor((viewport.scrollTop+viewport.clientHeight-1)/pitch)+1));
 const start=Math.max(1,first-2),end=Math.min(total,last+2,start+MAX_WINDOW-1);
 for(const [n,item] of rows){
  if(n<start||n>end){item.row.remove();rows.delete(n);}
 }
 for(let n=start;n<=end;n++){
  if(!rows.has(n))rows.set(n,createRow(n));
  const item=rows.get(n);item.row.style.height=pitch+'px';
  const at=pages.children[n-start];
  if(at!==item.row)pages.insertBefore(item.row,at||null);
 }
 $('manualTop').style.height=((start-1)*pitch)+'px';
 $('manualBottom').style.height=((total-end)*pitch+Math.max(0,viewport.clientHeight-pitch))+'px';
 updateControls(first);pump();
}
function queueRender(){
 if(scheduled)return;scheduled=true;
 requestAnimationFrame(()=>{scheduled=false;render();});
}
function jump(n){
 if(!total||!Number.isInteger(n)||n<1||n>total)return;
 // Render a jump target before assigning scrollTop, which would otherwise clamp
 // when the initial virtual page list had not yet established its full extent.
 viewport.scrollTop=(n-1)*pitch;
 render();
}
function retry(){
 if(!blocked)return;blocked=false;
 for(const item of rows.values()){
  if(item.state==='error'){item.state='waiting';item.placeholder.textContent='Waiting to render…';}
 }
 updateControls(page);pump();
}
$('pageForm').onsubmit=e=>{
 e.preventDefault();const n=Number($('pageNumber').value);
 $('pageNumber').blur();jump(n);
};
$('prevPage').onclick=()=>jump(page-1);
$('nextPage').onclick=()=>jump(page+1);
$('retryPage').onclick=retry;
viewport.addEventListener('scroll',queueRender,{passive:true});
const resize=new ResizeObserver(()=>{
 if(!total)return;
 const n=page,next=heightForViewport();
 if(next===pitch)return;
 pitch=next;
 for(const item of rows.values())item.row.style.height=pitch+'px';
 // Establish full extent before preserving the active page at new scale.
 $('manualTop').style.height='0px';$('manualBottom').style.height=(total*pitch)+'px';
 jump(n);
});
resize.observe(viewport);
(async()=>{
 if(!validSha(sha)){note('Invalid manual reference.');return;}
 try{
  const response=await fetch('/ai/api/manuals/meta/'+sha,{
   credentials:'same-origin',cache:'no-store',headers:{Accept:'application/json'}
  });
  const data=await response.json();
  if(!response.ok)throw Error('Manual access denied or unavailable.');
  if(!validSha(data.sha256)||data.sha256.length!==64||!data.sha256.startsWith(sha)
      ||!Number.isInteger(data.pages)||data.pages<1||data.pages>20000
      ||typeof data.title!=='string'||data.title.length>180)throw Error('Invalid source metadata.');
  fullSha=data.sha256;total=data.pages;pitch=heightForViewport();
  $('manualTitle').textContent=data.title;
  $('pageTotal').textContent='of '+total;
  $('pageNumber').max=String(total);
  document.title=data.title+' · SirusSofts';
  $('manualBottom').style.height=(total*pitch+Math.max(0,viewport.clientHeight-pitch))+'px';
  jump(Number.isInteger(requested)&&requested>=1&&requested<=total?requested:1);
 }catch(e){note(e.message);}
})();
