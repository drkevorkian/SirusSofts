"""Operator-imported Google result snapshots, locally indexed and searched.

This module never opens the network. Saved result pages are untrusted, and
their provenance is operator-declared, not independently attested by Google.
"""
import argparse
from contextlib import closing
from datetime import datetime, timezone
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from urllib.parse import parse_qs, urlsplit

INDEX = Path('/var/lib/sirus-ai-dual/google-results.sqlite3')
MAX_IMPORT = 5 * 1024 * 1024
MAX_ROWS = 100
MAX_INDEX_ROWS = 10000
MAX_TERMS = 12
STOP_WORDS = {'a','an','the','to','how','what','is','are','of','for','in','and','or','with','please'}
AD_LABELS = {'sponsored','sponsored result','ad','advertisement','ads','patrocinado','gesponsert','annoncer','annuncio'}
AD_CLASSES = {'uEierd','ads-ad','commercial-unit-desktop-top','commercial-unit-desktop-rhs','pla-unit','ad-slot'}
AD_IDS = {'tads','tadsb','bottomads','topads','rhs_ads','ads'}


def _plain(s, limit):
    return ' '.join(s.split())[:limit] if isinstance(s, str) else ''


def _link(s):
    # The browser already navigated normally. Decode a saved Google outbound
    # link locally without following a redirect or fetching destination pages.
    from live_web_search import _source_url
    if not isinstance(s, str) or len(s) > 4096:
        return None
    try:
        p = urlsplit(s)
        if p.path == '/url' and ((not p.scheme and not p.netloc) or
              (p.scheme == 'https' and p.hostname in ('google.com', 'www.google.com'))):
            args = parse_qs(p.query, max_num_fields=30)
            targets = args.get('q', args.get('url', []))
            if len(targets) != 1:
                return None
            s = targets[0]
            p = urlsplit(s)
        host=(p.hostname or '').rstrip('.')
        if (any(host==d or host.endswith('.'+d) for d in ('googleadservices.com','doubleclick.net','googlesyndication.com','googleads.g.doubleclick.net'))
                or p.path.startswith('/aclk') or (host in ('google.com','www.google.com') and p.path in ('/search','/url','/sorry'))):
            return None
        return _source_url(s)
    except ValueError:
        return None


def ad_marker(attrs):
    attrs = dict(attrs)
    keys = set(attrs)
    classes = set(attrs.get('class', '').split())
    label = _plain(attrs.get('aria-label', ''), 100).casefold()
    return (attrs.get('id') in AD_IDS or bool(classes & AD_CLASSES)
            or any(k.startswith(('data-ad-','data-text-ad','data-sponsored')) for k in keys)
            or label in AD_LABELS)


def rank_tier(url):
    host=(urlsplit(url).hostname or '').casefold().rstrip('.')
    if host.endswith('.edu') or re.search(r'\.(?:edu|ac)\.[a-z]{2}$',host):
        return 0
    if (host.endswith('.gov') or any(host==d or host.endswith('.'+d) for d in
        ('w3schools.com','docs.python.org','developer.mozilla.org','cppreference.com','microsoft.com','developers.google.com','codecademy.com'))):
        return 1
    return 2


class ResultParser(HTMLParser):
    """Recognize explicit saved organic cards; refuse unknown markup rather than guess."""
    CARDS = {'MjjYud', 'g'}
    SNIPPETS = {'VwiC3b', 'st', 'IsZvec'}
    VOID = {'area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.card = None
        self.rows = []

    def handle_starttag(self, tag, attrs):
        if tag in self.VOID:
            return
        attrs = dict(attrs)
        classes = set(attrs.get('class', '').split())
        organic_area=any(a.get('id')=='rso' for _,a in self.stack)
        blocked=ad_marker(attrs) or any(ad_marker(a) for _,a in self.stack)
        if self.card is None and tag == 'div' and classes & self.CARDS and organic_area and not blocked:
            self.card = {'depth': len(self.stack), 'url': None, 'title': [], 'snippet': [], 'h3': None, 'snip': None, 'ad': False}
        if self.card is not None and blocked:
            self.card['ad']=True
        self.stack.append((tag, attrs))
        if len(self.stack) > 200:
            raise ValueError('Saved result markup nesting limit')
        if self.card is None:
            return
        c = self.card
        if tag == 'h3' and c['url'] is None:
            anchor = next((a for t,a in reversed(self.stack[:-1]) if t == 'a'), None)
            link = _link(anchor.get('href')) if anchor else None
            if link:
                c['url'] = link
                c['h3'] = len(self.stack)-1
        if c['url'] and tag in ('div','span') and classes & self.SNIPPETS and c['snip'] is None:
            c['snip'] = len(self.stack)-1

    def handle_startendtag(self, tag, attrs):
        if tag not in self.VOID:
            self.handle_starttag(tag, attrs)
            self.handle_endtag(tag)

    def handle_data(self, data):
        if self.card is None or any(t in ('script','style','noscript','template') for t,_ in self.stack):
            return
        c = self.card
        if _plain(data,100).casefold() in AD_LABELS:
            c['ad']=True
        if c['h3'] is not None and len(self.stack) > c['h3'] and sum(map(len,c['title'])) < 300:
            c['title'].append(data[:300])
        if c['snip'] is not None and len(self.stack) > c['snip'] and sum(map(len,c['snippet'])) < 600:
            c['snippet'].append(data[:600])

    def handle_endtag(self, tag):
        index = next((i for i in range(len(self.stack)-1,-1,-1) if self.stack[i][0] == tag), None)
        if index is None:
            return
        self.stack = self.stack[:index]
        c = self.card
        if c is None:
            return
        if c['h3'] is not None and index <= c['h3']:
            c['h3'] = None
        if c['snip'] is not None and index <= c['snip']:
            c['snip'] = None
        if index <= c['depth']:
            title = _plain(' '.join(c['title']), 90)
            snippet = _plain(' '.join(c['snippet']), 180)
            if not c['ad'] and c['url'] and title and snippet and len(self.rows) < MAX_ROWS:
                self.rows.append({'url':c['url'], 'title':title, 'snippet':snippet})
            self.card = None


def parse_snapshot(text):
    parser = ResultParser()
    parser.feed(text)
    parser.close()
    if not parser.rows:
        raise ValueError('No recognized public Google result cards with snippets; no index change')
    return parser.rows


def reviewed_json(text):
    obj = json.loads(text)
    if not isinstance(obj,dict) or set(obj) != {'source','results'} or obj['source'] != 'operator-reviewed-google-snapshot':
        raise ValueError('Expected reviewed Google snapshot JSON')
    if not isinstance(obj['results'],list) or not 1 <= len(obj['results']) <= MAX_ROWS:
        raise ValueError('Invalid reviewed result count')
    rows = []
    for row in obj['results']:
        if not isinstance(row,dict) or set(row) != {'url','title','snippet','organic'} or row.get('organic') is not True:
            raise ValueError('Invalid result fields')
        link,title,snippet = _link(row['url']),_plain(row['title'],90),_plain(row['snippet'],180)
        if not link or not title or not snippet:
            raise ValueError('Invalid public result evidence')
        rows.append({'url':link,'title':title,'snippet':snippet})
    return rows


def read_local(path):
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:
        before=os.fstat(f.fileno())
        if not stat.S_ISREG(before.st_mode) or not 1 <= before.st_size <= MAX_IMPORT:
            raise ValueError('Import must be a bounded local regular file')
        raw=f.read(MAX_IMPORT+1)
        after=os.fstat(f.fileno())
        if len(raw)!=before.st_size or before.st_mtime_ns!=after.st_mtime_ns:
            raise ValueError('Import changed while reading')
        return raw.decode('utf-8')


def import_rows(path, rows):
    """Only an explicit operator apply writes to the separate index."""
    if path.is_symlink():
        raise ValueError('Index symlink refused')
    day=datetime.now(timezone.utc).date().isoformat()
    with closing(sqlite3.connect(path,timeout=5)) as con, con:
        con.execute('BEGIN IMMEDIATE')
        con.execute('CREATE TABLE IF NOT EXISTS results(id INTEGER PRIMARY KEY,url TEXT UNIQUE NOT NULL,title TEXT NOT NULL,snippet TEXT NOT NULL,day TEXT NOT NULL,tier INTEGER NOT NULL)')
        con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS result_fts USING fts5(title,snippet,content='results',content_rowid='id',tokenize='porter unicode61')")
        con.execute("CREATE TRIGGER IF NOT EXISTS result_insert AFTER INSERT ON results BEGIN INSERT INTO result_fts(rowid,title,snippet) VALUES(new.id,new.title,new.snippet); END")
        con.execute("CREATE TRIGGER IF NOT EXISTS result_update AFTER UPDATE ON results BEGIN INSERT INTO result_fts(result_fts,rowid,title,snippet) VALUES('delete',old.id,old.title,old.snippet); INSERT INTO result_fts(rowid,title,snippet) VALUES(new.id,new.title,new.snippet); END")
        count=con.execute('SELECT count(*) FROM results').fetchone()[0]
        for hit in rows:
            if not con.execute('SELECT 1 FROM results WHERE url=?',(hit['url'],)).fetchone():
                count+=1
                if count>MAX_INDEX_ROWS:raise ValueError('Local search index capacity reached; operator review required')
            con.execute('INSERT INTO results(url,title,snippet,day,tier) VALUES(?,?,?,?,?) ON CONFLICT(url) DO UPDATE SET title=excluded.title,snippet=excluded.snippet,day=excluded.day,tier=excluded.tier',
                        (hit['url'],hit['title'],hit['snippet'],day,rank_tier(hit['url'])))
    return count


def search(query, path=INDEX, limit=3):
    if type(limit) is not int or not 1<=limit<=50:
        raise ValueError("Search result limit must be 1–50")
    # Match literal words only, never interpret user queries as FTS syntax.
    tokens=re.findall(r'[^\W_]+(?:\+\+|#)?',query.casefold(),flags=re.UNICODE)
    special=next((t for t in tokens if t in ('c++','c#')),None)
    words=[w for w in tokens if len(w)>=2 and w not in STOP_WORDS][:MAX_TERMS]
    if not words:return []
    if not path.is_file() or path.is_symlink():
        raise RuntimeError('No local Google-result index has been imported yet')
    match=(' OR ' if special else ' AND ').join('"'+term+'"' for term in words)
    try:
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=3)) as con:
            # Apply query-intent filtering before selecting the final top N:
            # filtered books/marketplace hits must not crowd out good tutorials.
            # Bound the index itself at import, then iterate relevant results
            # in ranked order until the requested number of permitted hits.
            from live_web_search import permits_result,product_intent,amazon_retail,book_listing
            shopping=product_intent(query)
            books=shopping and bool(re.search(r"\b(?:books?|textbooks?)\b",query,re.I))
            retail=[]; preferred=[]; other=[]
            for url,title,snippet,day in con.execute("SELECT r.url,r.title,r.snippet,r.day FROM result_fts JOIN results r ON r.id=result_fts.rowid WHERE result_fts MATCH ? AND (? IS NULL OR instr(lower(r.title || ' ' || r.snippet),?)>0) ORDER BY r.tier,bm25(result_fts),r.day DESC,r.url",(match,special,special)):
                row={'url':url,'title':title,'snippet':snippet,'imported_day':day}
                if _link(url)!=url or not permits_result(query,row):
                    continue
                if shopping and amazon_retail(url):
                    if len(retail)<limit:retail.append(row)
                elif not books or book_listing(row):
                    if len(preferred)<limit:preferred.append(row)
                elif len(other)<limit:
                    other.append(row)
                if (not shopping and len(preferred)>=limit) or len(retail)>=limit:break
    except sqlite3.Error as e:
        raise RuntimeError('Local Google-result index unavailable') from e
    return (retail+preferred+other)[:limit]


def main():
    parser=argparse.ArgumentParser(description='Private offline reader for manually saved Google result snapshots')
    parser.add_argument('snapshot',type=Path,nargs='?')
    parser.add_argument('--query',help='Search the saved local index without network access')
    parser.add_argument('--limit',type=int,default=25)
    parser.add_argument('--json',action='store_true',help='Explicit operator-reviewed JSON format instead of saved HTML')
    parser.add_argument('--apply',action='store_true',help='Import previewed public snippets into the index')
    parser.add_argument('--index',type=Path,default=INDEX)
    args=parser.parse_args()
    try:
        if args.query is not None:
            if args.snapshot or args.apply or args.json:
                raise ValueError('Choose saved snapshot import or local search, not both')
            rows=search(args.query,args.index,args.limit)
            print(json.dumps({'source':'operator-imported-google-results','live':False,'results':rows},indent=2,ensure_ascii=False))
            return
        if not args.snapshot:
            raise ValueError('Supply a saved local snapshot or --query')
        text=read_local(args.snapshot)
        rows=reviewed_json(text) if args.json else parse_snapshot(text)
        if not args.apply:
            print(json.dumps({'preview':rows,'index_changed':False},indent=2,ensure_ascii=False))
        else:
            count=import_rows(args.index,rows)
            print('PASS: imported',len(rows),'public result snippets; indexed total',count)
    except (OSError,ValueError,sqlite3.Error) as e:
        print('STOP: '+str(e)[:180])
        raise SystemExit(1)

if __name__=='__main__':
    main()
