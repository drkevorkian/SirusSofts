"""Deterministic comparison of explicitly scoped approved PDF extracted page text.

No network or model inference; never infer page equality from missing retrieval.
The original image/diagram content is not compared.
"""
from collections import Counter
from contextlib import closing
from itertools import combinations
import hashlib
from pathlib import Path
import re
import sqlite3
import time
import unicodedata

SOURCE = Path("/srv/sirussofts/storage/databases/pdf_ingest.sqlite3")
MAX_DOCS = 24
MAX_PAGES = 20000
MAX_BYTES = 64 * 1024 * 1024
MAX_PAIRS = 60000
MAX_SECONDS = 25
PLATFORM = re.compile(r"\b(?:defender|traxter|commander|maverick)\b", re.I)
ENGINE = re.compile(r"\bhd[\s_-]*(\d{1,2})\b", re.I)
COMPARE = re.compile(r"\b(?:identical|duplicate[sd]?|same|similar|copied|copy|overlap)\b", re.I)
CORPUS = re.compile(r"\b(?:manuals?|pdfs?|pages?|files?|documents?|information)\b", re.I)
YEAR = re.compile(r"\b(?:my[\s_-]*)?(20\d{2})\b|\bmy[\s_-]*(\d{2})\b", re.I)
YEAR_LIST = re.compile(r"\b(?:model\s+years?|my)\s*[:=]?\s*((?:20)?\d{2}(?:\s*(?:[,/&]|and|through|to|[-–])\s*(?:20)?\d{2}){0,9})", re.I)


def years(text):
    normalized=str(text).replace("_"," ")
    result={int(a) if a else 2000+int(b) for a,b in YEAR.findall(normalized)}
    for match in YEAR_LIST.finditer(normalized):
        values=[int(v) if len(v)==4 else 2000+int(v) for v in re.findall(r"\b(?:20)?\d{2}\b",match[1])]
        result.update(values)
        if len(values)==2 and re.search(r"(?:through|\bto\b|[-–])",match[1],re.I):
            if 0<=values[1]-values[0]<=10:result.update(range(values[0],values[1]+1))
    return result


def topic(text):
    found=PLATFORM.search(str(text).replace("_"," ").replace("-"," "))
    if not found:return ""
    label=found[0].lower()
    return "defender" if label=="traxter" else label


RETRY = re.compile(r"(?i)^(?:please[ ,]+)?(?:check|verify|confirm|recheck|re-check|double[- ]check|try|run|compare|look)(?:\s+(?:it|that|them|the results?|the comparison|the manuals?|the data))?(?:\s+(?:again|once more|one more time))?[.!?]*$")
PAGE_RETRY = re.compile(r"(?i)^(?:(?:please\s+)?(?:compare|check|verify)\s+)?(?:pdf\s+)?page\s+(\d{1,5})(?:\s+(?:again|in each|in all manuals))?[.!?]*$")
SURE = re.compile(r"(?i)^(?:are you sure|is that correct|do it again|really|one more time)[.!?]*$")


def comparative(query):
    return bool(COMPARE.search(query) and CORPUS.search(query) and
                (not re.search(r"\bsame\b",query,re.I) or
                 re.search(r"\b(?:identical|duplicate[sd]?|similar|copied|copy|overlap|compare|how many|one page|pages|manuals|files|documents|information)\b",query,re.I)))


def retry(query):
    return bool(RETRY.fullmatch(query.strip()) or PAGE_RETRY.fullmatch(query.strip()) or SURE.fullmatch(query.strip()))


def prior_comparison(messages):
    # Cross only explicit short comparison follow-ups, never unrelated turns.
    users=[m.get("content","") for m in messages[:-1] if isinstance(m,dict) and m.get("role")=="user"]
    for previous in reversed(users[-5:]):
        if not isinstance(previous,str) or len(previous)>16000:break
        if comparative(previous) and topic(previous):
            engine=ENGINE.search(previous)
            if len(set(ENGINE.findall(previous)))>1:return None
            return (topic(previous),"hd"+engine[1] if engine else "",tuple(sorted(years(previous))))
        if retry(previous) or (comparative(previous) and not topic(previous)):
            continue
        break
    return None


def request_scope(query,messages):
    """Only explicit comparison questions and clearly linked retries enter this path."""
    if not isinstance(query,str) or len(query)>16000:return None
    if retry(query) and not comparative(query):
        return prior_comparison(messages)
    if not comparative(query):return None
    platform=topic(query)
    engine=ENGINE.search(query)
    requested=years(query)
    prior=prior_comparison(messages)
    previous=next((m.get("content","") for m in reversed(messages[:-1])
                   if isinstance(m,dict) and m.get("role")=="user"),"")
    if not platform and prior:
        return (prior[0], "hd"+engine[1] if engine else prior[1], tuple(sorted(requested)) if requested else prior[2])
    if not platform and topic(previous):
        platform=topic(previous)
        engine=engine or ENGINE.search(previous)
        requested=requested or years(previous)
    if not platform or len(set(ENGINE.findall(query)))>1:
        return ("", "", ())
    return (platform, "hd"+engine[1] if engine else "", tuple(sorted(requested)))


def normalize(text):
    return " ".join(unicodedata.normalize("NFKC",text).casefold().split())


def shingles(text):
    words=re.findall(r"\w+|[^\w\s]",text)
    if len(words)<20:return None
    return {tuple(words[i:i+5]) for i in range(len(words)-4)}


def near(left,right):
    if not left or not right:return False
    if min(len(left),len(right))*10<max(len(left),len(right))*9:return False
    a,b=shingles(left),shingles(right)
    return bool(a and b and len(a & b)*100 >= 90*len(a | b))


def load_pages(db,digest,limit):
    pages={};current=None;parts=[];size=0;rows=0
    def finish():
        if current is not None:
            value=normalize(" ".join(parts))
            if value:pages[current]=value
    for page,part,text in db.execute("SELECT page,part,text FROM excerpts WHERE sha256=? ORDER BY page,part",(digest,)):
        if type(page) is not int or page<1 or type(part) is not int or part<1 or not isinstance(text,str):
            raise ValueError("Invalid extracted page record")
        rows+=1;size+=len(text.encode("utf-8"))
        if size>limit or rows>MAX_PAGES*8:
            raise ValueError("Comparison data exceeds the bounded scan")
        if current!=page:
            finish();current=page;parts=[]
        parts.append(text)
        if len(pages)>MAX_PAGES:raise ValueError("Comparison page limit")
    finish()
    return pages,size


def standard_family_manual(name):
    title=str(name).replace("_"," ").replace("-"," ")
    return (bool(re.search(r"\b(?:shop|service)\s+manual\b",title,re.I))
            and not re.search(r"\b(?:pro|6\s*x\s*6|upnext|wiring|hd\s*\d{1,2}|supplement|suppl)\b",title,re.I))


def compare(source,scope,requested_page=None):
    platform,engine,requested=scope
    if not platform:
        return "Which vehicle or manual family should I compare? I won't use unrelated manuals to answer a duplicate-page question."
    if len(requested)>10:return "Comparison needs ten or fewer explicitly requested model years."
    label=platform.title()+(" "+engine.upper() if engine else "")
    requested=set(requested)
    deadline=time.monotonic()+MAX_SECONDS
    def check(): 
        if time.monotonic()>deadline:raise TimeoutError("Comparison time limit")
    results=[];uncertain=[];family=[];total_bytes=0;total_pages=0
    try:
        with closing(sqlite3.connect(Path(source).absolute().as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
            db.execute("BEGIN")
            rows=db.execute("SELECT sha256,filename,pages FROM documents WHERE status='approved' AND reviewed=1 AND excerpts>0 ORDER BY filename,sha256")
            for digest,name,expected in rows:
                check()
                if topic(name)!=platform:continue
                title_years=years(name)
                if requested and not requested & title_years:continue
                named={"hd"+m for m in ENGINE.findall(name.replace("_"," ").replace("-"," "))}
                if engine and engine not in named:
                    if named:continue
                    if platform=="defender" and engine=="hd10" and requested and standard_family_manual(name):
                        # These real series service manuals may cover HD10,
                        # but a family title is never proof of engine fitment.
                        family.append(name)
                    else:
                        uncertain.append(name)
                        continue
                if len(results)>=MAX_DOCS:raise ValueError("More than 24 scoped documents; narrow the years or manual type")
                pages,size=load_pages(db,digest,MAX_BYTES-total_bytes);total_bytes+=size;total_pages+=len(pages)
                if total_pages>MAX_PAGES:raise ValueError("Comparison page limit")
                results.append((name,title_years,pages,expected))
    except (sqlite3.Error,OSError,ValueError,TimeoutError,TypeError):
        return f"Approved {label} page comparison did not finish within its safe local bounds. No conclusion about identical or different pages was made."
    covered=set().union(*(r[1] for r in results))
    missing=sorted(requested-covered)
    output=[f"Approved {label} comparison: {len(results)-len(family)} explicitly engine-scoped manuals, {len(family)} standard-family service manuals with engine applicability unverified, {total_pages:,} extracted text pages."]
    if family:
        output.append("Family candidates are compared for actual text similarity, not claimed as HD10-only or interchangeable:")
        output.extend("- "+name[:170] for name in family)
    if missing:output.append("No matching approved engine or standard-family title for "+", ".join(map(str,missing))+".")
    if uncertain:output.append(f"{len(uncertain)} additional {platform.title()}/Traxter titles do not state the requested engine; excluded rather than assuming fitment.")
    if requested_page is not None:
        output.append(f"Specific PDF page {requested_page} comparison (same PDF page number only):")
        ready=[(name,pages[requested_page]) for name,_,pages,_ in results if requested_page in pages]
        absent=[name for name,_,pages,_ in results if requested_page not in pages]
        output.extend("- Page text unavailable: "+name[:170] for name in absent)
        if len(ready)<2:output.append("Fewer than two extracted pages are available; no equality conclusion.")
        for (a,ta),(b,tb) in combinations(ready,2):
            verdict="exact normalized text match" if ta==tb else ("near text match" if near(ta,tb) else "different normalized text")
            output.append(f"- {a[:170]} vs {b[:170]}: {verdict}")
        output.append("Image/diagram equality and physical interchangeability were not verified.")
        return "\n".join(output)
    if len(results)<2:
        output.append("Fewer than two scoped manuals are available for comparison. This is not evidence that zero pages match.")
        return "\n".join(output)
    comparisons=0;exact_pairs=0;near_pairs=0;matched_docs=set();records=[];incomplete=0
    try:
        for (i,(name_a,_,a,count_a)),(j,(name_b,_,b,count_b)) in combinations(enumerate(results),2):
            check()
            ha={p:hashlib.sha256(t.encode()).digest() for p,t in a.items()}
            hb={p:hashlib.sha256(t.encode()).digest() for p,t in b.items()}
            ca,cb=Counter(ha.values()),Counter(hb.values())
            exact=sum((ca&cb).values())
            # Equal content counts once per occurrence; match same-number pages
            # only if neither document has unused exact content at that position.
            near_count=0
            for page in a.keys() & b.keys():
                if ha[page] in cb or hb[page] in ca:continue
                comparisons+=1
                if comparisons>MAX_PAIRS:raise TimeoutError("Comparison pair limit")
                check()
                if near(a[page],b[page]):near_count+=1
            denom=max(len(a),len(b))
            complete=type(count_a) is int and type(count_b) is int and count_a>0 and count_b>0 and len(a)>=count_a and len(b)>=count_b
            if not complete:incomplete+=1
            overlap=exact+near_count
            if exact:exact_pairs+=1
            if overlap:matched_docs.update((i,j))
            if complete and denom and overlap*100>=90*denom:near_pairs+=1
            records.append((overlap,exact,near_count,denom,name_a,name_b,complete))
    except (ValueError,TimeoutError,TypeError):
        return f"Approved {label} comparison did not finish within its safe local bounds. No zero-match conclusion was made."
    output.append(f"{len(matched_docs)} manuals share at least one exact or near-matching extracted page; {exact_pairs} manual pairs share exact normalized page text; {near_pairs} fully extracted manual pairs meet the 90% near-identity threshold.")
    if incomplete:output.append(f"{incomplete} pair comparisons have incomplete text-page coverage; no whole-manual identity conclusion for those pairs.")
    for overlap,exact,n,denom,a,b,complete in sorted(records,key=lambda v:(-v[0],v[4],v[5]))[:12]:
        output.append(f"- {a[:170]} vs {b[:170]}: {exact} exact, {n} additional near-matching same-number pages / {denom} extracted pages"+("" if complete else " (partial extraction)"))
    if len(records)>12:output.append(f"{len(records)-12} more pair comparisons included in totals.")
    output.append("Text-only comparison (including any explicitly labeled family candidates): normalized exact page text can match across page numbers; near matches require at least 90% five-token-shingle similarity on the same page number. Diagrams/images, official interchangeability and identical original file aliases are not established by these results.")
    return "\n".join(output)


def answer(query,messages,source=SOURCE):
    scope=request_scope(query,messages)
    if scope is None:return None
    page=PAGE_RETRY.fullmatch(query.strip())
    requested_page=int(page[1]) if page else None
    if requested_page is not None and not 1<=requested_page<=20000:return "Specify a PDF page number between 1 and 20,000."
    return compare(source,scope,requested_page)
