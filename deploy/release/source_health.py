#!/usr/bin/env python3
"""Independent fixed-route health receipt for a website release.

This service is non-root, uses no cookies or secrets, and never posts or runs
inference. The root executor verifies freshness and deployed asset hashes.
"""
import hashlib
import json
import os
from pathlib import Path
import pwd
import time
from uuid import uuid4
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from source_authority import ACCOUNT, AUTHORITY, NoRedirect, publish

RECEIPT=AUTHORITY.parent/"health.json"
MAX_HTTP=2_000_000
ROUTES={
    "cms_home":"https://sirussofts.com/",
    "cms_asset":"https://sirussofts.com/assets/live.js",
    "cms_admin":"https://sirussofts.com/admin/updates",
    "ai_health":"http://127.0.0.1:18483/healthz",
    "ai_asset":"http://127.0.0.1:18483/assets/manual.js",
}


def get(url):
    req=Request(url,headers={"User-Agent":"SirusSofts-Release-Health/1","Cache-Control":"no-cache",
                              "Pragma":"no-cache","Accept-Encoding":"identity"})
    opener=build_opener(ProxyHandler({}),NoRedirect())
    try:
        with opener.open(req,timeout=6) as response:
            raw=response.read(MAX_HTTP+1)
            if len(raw)>MAX_HTTP or response.geturl()!=url:
                return 0,b"",""
            return response.status,raw,response.headers.get("Location","")
    except HTTPError as exc:
        # Redirect/refusal metadata only; never consume authentication pages.
        return exc.code,b"",exc.headers.get("Location","")
    except (URLError,OSError):
        return 0,b"",""


def check(reader=get,*,now=None):
    now=int(time.time()) if now is None else int(now)
    results={}
    for name,url in ROUTES.items():
        status,body,loc=reader(url)
        item={"status":status}
        if name.endswith("_asset") and status==200 and 0<len(body)<=MAX_HTTP:
            item["sha256"]=hashlib.sha256(body).hexdigest()
        if name=="cms_home":
            item["expected_brand"]=status==200 and b"SirusSofts" in body
        if name=="cms_admin":
            item["protected"]=status in (401,403) or (status in (301,302,303,307,308)
                and loc in ("/admin/login","https://sirussofts.com/admin/login"))
        if name=="ai_health":
            try:
                info=json.loads(body)
                item["expected_service"]=status==200 and info.get("status")=="ok" and info.get("channel")=="output-gateway"
            except (ValueError,TypeError,AttributeError):
                item["expected_service"]=False
        results[name]=item
    return {"checked_at":now,"probe_id":uuid4().hex,"routes":results}


def verify(group,receipt,expected_sha,*,previous_id=None,started_at=None):
    if (not isinstance(receipt,dict) or not isinstance(receipt.get("probe_id"),str)
            or receipt["probe_id"]==previous_id or type(receipt.get("checked_at")) is not int
            or (started_at is not None and receipt["checked_at"]<started_at)
            or not isinstance(receipt.get("routes"),dict)):
        return False
    r=receipt["routes"]
    if group=="CMS:website":
        return (r.get("cms_home",{}).get("expected_brand") is True
                and r.get("cms_admin",{}).get("protected") is True
                and r.get("cms_asset",{}).get("status")==200
                and r["cms_asset"].get("sha256")==expected_sha)
    if group=="AI:frontend":
        return (r.get("ai_health",{}).get("expected_service") is True
                and r.get("ai_asset",{}).get("status")==200
                and r["ai_asset"].get("sha256")==expected_sha)
    return False


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser();p.add_argument("--check",action="store_true")
    args=p.parse_args()
    if args.check:
        print("PASS fixed-route release health verifier available")
    else:
        if os.geteuid()==0 or os.geteuid()!=pwd.getpwnam(ACCOUNT).pw_uid:
            raise SystemExit("Dedicated non-web health account required")
        publish(check(),RECEIPT)
        print("PASS independent health receipt produced")
