#!/usr/bin/env python3
"""Nonprivileged outbound remote update delivery; no local execution.

The bridge has a dedicated scoped channel secret, never root's release
authority or source-signing key. It writes immutable requests to a private
inbox and forwards root-produced receipts. The root executor is separate.
"""
from __future__ import annotations
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time
from urllib.request import ProxyHandler, Request, build_opener

from remote_protocol import HOST_COMPONENTS, MAX_REQUEST, RemoteReleaseError, canonical, receive
from source_authority import NoRedirect

URL="https://sirussofts.com/node-release.php"
ROOT=Path("/var/lib/sirus-remote-release")
KEY=Path("/etc/sirus-remote-release/channel.key")
CONFIG=Path("/etc/sirus-remote-release/host.json")
MAX_REPLY=16_384
ID=re.compile(r"[a-f0-9]{32}")


def read_object(path:Path,owner:int,mode:int,limit:int)->dict:
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        st=os.fstat(stream.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_uid!=owner or st.st_nlink!=1
                or stat.S_IMODE(st.st_mode)!=mode or not 0<st.st_size<=limit):
            raise RemoteReleaseError("Unsafe local delivery object")
        data=stream.read(limit+1)
    if len(data)>limit:
        raise RemoteReleaseError("Local delivery object exceeds bound")
    result=json.loads(data)
    if not isinstance(result,dict):
        raise RemoteReleaseError("Invalid local delivery object")
    return result


def load_key(path=KEY,*,owner=None):
    owner=os.geteuid() if owner is None else owner
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        st=os.fstat(stream.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_uid!=owner
                or stat.S_IMODE(st.st_mode) not in (0o400,0o600) or st.st_size!=32):
            raise RemoteReleaseError("Unsafe enrolled channel key")
        raw=stream.read(33)
    if len(raw)!=32:
        raise RemoteReleaseError("Invalid channel key length")
    return raw


def transport(host,key,operation,*,payload=None,now=None,opener=None):
    if host not in HOST_COMPONENTS or operation not in ("inventory","claim","receipt"):
        raise RemoteReleaseError("Unknown release transport operation")
    now=int(time.time()) if now is None else int(now)
    msg={"host":host,"op":operation,"sent_at":now,"nonce":secrets.token_hex(16)}
    if operation=="inventory":msg["groups"]=payload
    if operation=="receipt":
        msg["receipt"]=payload["receipt"]
        msg["receipt_signature"]=payload["signature"]
    raw=canonical(msg)
    if len(raw)>8192:raise RemoteReleaseError("Oversized transport message")
    signature=hmac.new(key,raw,hashlib.sha256).hexdigest()
    req=Request(URL,data=raw,method="POST",headers={"Content-Type":"application/json",
                   "X-Sirus-Release-Signature":signature,"User-Agent":"SirusReleaseBridge/1"})
    opener=opener or build_opener(ProxyHandler({}),NoRedirect())
    with opener.open(req,timeout=12) as response:
        if response.status!=200 or response.geturl()!=URL:
            raise RemoteReleaseError("Release coordinator rejected transport")
        body=response.read(MAX_REPLY+1)
    if len(body)>MAX_REPLY:raise RemoteReleaseError("Oversized coordinator reply")
    result=json.loads(body)
    if not isinstance(result,dict) or result.get("ok") is not True or result.get("host")!=host:
        raise RemoteReleaseError("Invalid coordinator reply")
    return result


def deliver(inbox:Path,request:dict,signature:str,host:str,key:bytes,*,now=None):
    """Validate an envelope and publish once; never overwrite an existing ID."""
    receive(canonical(request),signature,key,host,now=now)
    own=os.geteuid()
    st=inbox.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid!=own or stat.S_IMODE(st.st_mode)!=0o700:
        raise RemoteReleaseError("Unsafe release inbox")
    path=inbox/(request["id"]+".json")
    content={"request":request,"signature":signature}
    raw=canonical(content)
    # Atomic hard-link of a private complete file gives no-clobber delivery.
    import tempfile
    fd,tmp=tempfile.mkstemp(prefix=".message-",dir=inbox)
    try:
        with os.fdopen(fd,"wb") as stream:
            os.fchmod(stream.fileno(),0o600);stream.write(raw);stream.flush();os.fsync(stream.fileno())
        try:
            os.link(tmp,path,follow_symlinks=False)
        except FileExistsError:
            old=read_object(path,own,0o600,MAX_REQUEST+256)
            if old!=content:
                raise RemoteReleaseError("Conflicting already-delivered request")
        return path
    finally:
        if os.path.exists(tmp):os.unlink(tmp)


def poll(host,key,root=ROOT,*,send=transport,root_uid=0,now=None):
    now=int(time.time()) if now is None else int(now)
    inbox=root/"inbox";outbox=root/"outbox"
    # Only local root controller writes inventories and receipts. No arbitrary
    # browser data enters these files; signature and root journal bind results.
    try:
        inv=read_object(outbox/"inventory.json",root_uid,0o640,8192)
        if inv.get("host")==host and type(inv.get("checked_at")) is int and 0<=now-inv["checked_at"]<=180:
            send(host,key,"inventory",payload=inv["groups"],now=now)
    except FileNotFoundError:
        pass
    # Reconcile root receipts independently of claims. A delivery may expire
    # during a legitimate local update; the same ID can still receive a late
    # terminal receipt. Acknowledgement markers contain no credentials.
    if outbox.is_dir() and not outbox.is_symlink():
        sent=0
        for file in sorted(outbox.glob("*.json")):
            ident=file.stem
            if not ID.fullmatch(ident):continue
            marker=inbox/(ident+".ack")
            if marker.is_file() and not marker.is_symlink():continue
            receipt=read_object(file,root_uid,0o640,4096)
            if (set(receipt)!={"receipt","signature"} or not isinstance(receipt.get("receipt"),dict)
                    or receipt["receipt"].get("id")!=ident or receipt["receipt"].get("host")!=host
                    or not isinstance(receipt.get("signature"),str) or not re.fullmatch("[a-f0-9]{128}",receipt["signature"])):
                raise RemoteReleaseError("Root receipt differs from enrolled host/ID")
            ack=send(host,key,"receipt",payload=receipt,now=now)
            if ack.get("id")!=ident:
                raise RemoteReleaseError("Coordinator acknowledged an incorrect release receipt")
            try:
                fd=os.open(marker,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
                os.close(fd)
            except FileExistsError:
                pass
            sent+=1
            if sent>=16:break
    answer=send(host,key,"claim",now=now)
    request=answer.get("request")
    if request is None:return {"state":"idle"}
    if not isinstance(request,dict) or not ID.fullmatch(str(request.get("id",""))):
        raise RemoteReleaseError("Invalid received request identifier")
    receipt_path=outbox/(request["id"]+".json")
    try:
        receipt=read_object(receipt_path,root_uid,0o640,4096)
    except FileNotFoundError:
        receipt=None
    if receipt is not None:
        if (set(receipt)!={"receipt","signature"} or not isinstance(receipt.get("receipt"),dict)
                or receipt["receipt"].get("id")!=request["id"] or receipt["receipt"].get("host")!=host
                or not isinstance(receipt.get("signature"),str) or not re.fullmatch("[a-f0-9]{128}",receipt["signature"])):
            raise RemoteReleaseError("Local receipt identity differs")
        return send(host,key,"receipt",payload=receipt,now=now)
    deliver(inbox,request,answer.get("signature"),host,key,now=now)
    return {"state":"delivered","id":request["id"]}


def main():
    import argparse
    p=argparse.ArgumentParser();p.add_argument("--check",action="store_true");p.add_argument("--once",action="store_true")
    args=p.parse_args()
    if args.check:
        print("PASS fixed outbound remote source release bridge")
        return
    import pwd
    if os.geteuid()==0 or os.geteuid()!=pwd.getpwnam("sirusbridge").pw_uid:
        raise RemoteReleaseError("Remote delivery requires dedicated unprivileged bridge")
    config=read_object(CONFIG,0,0o644,1024)
    if set(config)!={"host"} or config["host"] not in HOST_COMPONENTS:
        raise RemoteReleaseError("Local enrolled host missing")
    key=load_key()
    while True:
        try:
            poll(config["host"],key)
        except (RemoteReleaseError,OSError,ValueError) as exc:
            print("Remote release delivery unavailable: "+type(exc).__name__,flush=True)
        if args.once:break
        time.sleep(10)


if __name__=="__main__":
    main()
