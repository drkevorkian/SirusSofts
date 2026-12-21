'use strict';
/* Pure, CSP-safe citation parsing. URL authorization happens server-side. */
function referencedNumbers(prose){
 const numbers=new Set();let fenced=null;
 for(const line of prose.split(/\r?\n/)){
  const fence=/^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
  if(fence){
   if(!fenced){fenced=fence[1];continue;}
   if(fence[1][0]===fenced[0]&&fence[1].length>=fenced.length&&!fence[2].trim())fenced=null;
   continue;
  }
  if(fenced||/^ {0,3}>|^(?: {4}|\t)/.test(line))continue;
  const text=line.replace(/`+[^`]*`+/g,'');
  for(const match of text.matchAll(/(?<!\\)\[M([1-9][0-9]?)\s*(?:[,;:]\s*(?:pp?\.?|pages?)\s*\d{1,5}(?:\s*[-–]\s*\d{1,5})?)?\s*\]/gi))
   numbers.add(Number(match[1]));
 }
 return numbers;
}
window.SirusManualSources=Object.freeze({
 parse(content){
  const sourceText=String(content||'');
  const begin='[[SIRUS_MANUAL_SOURCES_START]]';
  const end='[[SIRUS_MANUAL_SOURCES_END]]';
  const i=sourceText.indexOf(begin),j=sourceText.indexOf(end,i+begin.length);
  const hasManifest=i>=0&&j>i&&j-i<5000;
  const lines=hasManifest?sourceText.slice(i+begin.length,j):sourceText;
  const prose=hasManifest?(
    sourceText.slice(0,i)+sourceText.slice(j+end.length)).trim():sourceText;
  const rx=/^\s*\*?\s*\[M(\d{1,2})\]\s+([^\r\n]{1,180}?)\s+\|\s+PDF page\s+(\d{1,5})\s+\|\s+SHA256\s+([0-9a-f]{12}|[0-9a-f]{64})\s*$/gm;
  const sources=[],seen=new Map();let match;
  while((match=rx.exec(lines))!==null&&sources.length<6){
   const page=Number(match[3]),sha=match[4];
   if(!Number.isInteger(page)||page<1||page>20000)continue;
   const key=sha+':'+page,number=Number(match[1]);
   const existing=seen.get(key);
   if(existing){
    if(!existing.numbers.includes(number))existing.numbers.push(number);
    continue;
   }
   const source={number,numbers:[number],title:match[2],page,sha};
   seen.set(key,source);sources.push(source);
  }
  const cited=hasManifest?referencedNumbers(prose):null;
  for(const source of sources){
   source.reference=cited?(source.numbers.some(number=>cited.has(number))?'referenced':'retrieved'):'unknown';
  }
  return {prose,sources};
 },
 pageDraft(source,draft=''){
  if(typeof source?.sha!=='string'||!/^(?:[0-9a-f]{12}|[0-9a-f]{64})$/.test(source.sha)||
     !Number.isInteger(source.page)||source.page<1||source.page>20000)return null;
  const text=String(draft);
  const question=text.replace(/^manual-page[ \t]+(?:[0-9a-f]{12}|[0-9a-f]{64})[ \t]+[1-9][0-9]{0,4}(?:\r?\n|$)/i,'');
  return 'manual-page '+source.sha+' '+source.page+'\n'+question;
 }
});
