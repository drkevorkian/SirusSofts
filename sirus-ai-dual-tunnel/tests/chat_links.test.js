'use strict';
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const fs=require('node:fs'),path=require('node:path');
const s=fs.readFileSync(path.join(__dirname,'../ubuntu/web/app.js'),'utf8');
const helper=s.slice(s.indexOf('function linkifyAnswer('),s.indexOf('function draw(){'));
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH||chromium.executablePath(),headless:true,args:['--no-sandbox']});
 try{
  const page=await browser.newPage();
  await page.setContent('<div id="answer"></div>');
  await page.addScriptTag({content:helper});
  const result=await page.evaluate(()=>{
   const root=document.getElementById('answer');
   root.append(document.createTextNode('Sources: https://example.edu/cpp?q=a%2Bb, (https://www.w3schools.com/cpp/). javascript:alert(1) https://user:password@example.com/'));
   for(const [tag,cls] of [['code',''],['span','math-inline'],['a','']]){
    const e=document.createElement(tag);e.className=cls;e.textContent=' https://untouched.example.com';root.append(e);
   }
   const before=root.textContent;
   const md=document.createElement('p');md.textContent='[Microsoft Learn](https://learn.microsoft.com/en-us/cpp/) [bad](javascript:alert(1))';
   document.body.append(md);linkifyAnswer(md);
   linkifyAnswer(root);
   return {links:[...root.querySelectorAll('a[href]')].map(a=>({href:a.href,target:a.target,rel:a.rel})),same:root.textContent===before,
      untouched:[...root.querySelectorAll('code,.math-inline')].every(e=>!e.querySelector('a')),markdown:{text:md.textContent,links:[...md.querySelectorAll('a')].map(a=>({href:a.href,label:a.textContent}))}};
  });
  assert.equal(result.same,true);assert.equal(result.untouched,true);
  assert.deepEqual(result.links.map(x=>x.href),['https://example.edu/cpp?q=a%2Bb','https://www.w3schools.com/cpp/']);
  assert.deepEqual(result.markdown.links,[{href:'https://learn.microsoft.com/en-us/cpp/',label:'Microsoft Learn'}]);
  assert.equal(result.markdown.text,'Microsoft Learn [bad](javascript:alert(1))');
  for(const x of result.links){assert.equal(x.target,'_blank');assert.equal(x.rel,'noopener noreferrer nofollow')}
  console.log('PASS: real Chromium safe clickable source links, text/math/code preserved');
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
