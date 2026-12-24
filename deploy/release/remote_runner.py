#!/usr/bin/env python3
"""Local-only root release runner. Inbox is an untrusted request channel.

Requires the separate source-authority account and root-owned release
ledger. No inbound server, no remote shell or inference connection.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import tempfile
import time

from remote_bridge import ROOT,CONFIG,KEY,read_object,load_key
from remote_protocol import LocalLedger,receive,canonical,MAX_REQUEST,RemoteReleaseError
from source_executor import LOCK
import gentoo_native
import org_native

BRIDGE_ACCOUNT="sirusbridge"
ID=re.compile(r"[a-f0-9]{32}")
RECEIPT_KEY=Path("/etc/sirus-remote-release/receipt.pem")


def publish(path:Path,document:dict,*,uid=0,gid:int):
    info=path.parent.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid!=uid or info.st_gid!=gid
            or stat.S_IMODE(info.st_mode)!=0o750):
        raise RemoteReleaseError("Root-owned receipt directory differs")
    raw=canonical(document)
    if len(raw)>8192:raise RemoteReleaseError("Receipt exceeds bound")
    fd,temp=tempfile.mkstemp(prefix=".receipt-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as stream:
            os.fchown(stream.fileno(),uid,gid);os.fchmod(stream.fileno(),0o640)
            stream.write(raw);stream.flush();os.fsync(stream.fileno())
        os.replace(temp,path)
    finally:
        if os.path.exists(temp):os.unlink(temp)



def receipt_signature(receipt,*,key=RECEIPT_KEY,owner=0):
    info=key.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid!=owner or info.st_nlink!=1
            or stat.S_IMODE(info.st_mode) not in (0o400,0o600)):
        raise RemoteReleaseError("Root-only receipt signing key is unsafe")
    # OpenSSL's Ed25519 one-shot signature requires known input size.
    with tempfile.NamedTemporaryFile() as stream:
        stream.write(canonical(receipt));stream.flush()
        proc=subprocess.run(["/usr/bin/openssl","pkeyutl","-sign","-rawin","-inkey",str(key),
                             "-in",stream.name],capture_output=True,timeout=5,check=False)
    if proc.returncode!=0 or len(proc.stdout)!=64:
        raise RemoteReleaseError("Root receipt signature unavailable")
    return proc.stdout.hex()


def process_once(host,key,ledger,root:Path,*,bridge_uid,bridge_gid,
                 authorize,execute,root_uid=0,now=None,signer=receipt_signature):
    inbox=root/"inbox";outbox=root/"outbox"
    info=inbox.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid!=bridge_uid
            or stat.S_IMODE(info.st_mode)!=0o700):
        raise RemoteReleaseError("Unsafe unprivileged delivery inbox")
    for path in sorted(inbox.glob("*.json")):
        ident=path.stem
        if not ID.fullmatch(ident):continue
        receipt=outbox/path.name
        if receipt.is_file() and not receipt.is_symlink():continue
        prior=ledger.receipt(ident)
        if prior is not None and prior["state"]!="running":
            publish(receipt,{"receipt":prior,"signature":signer(prior)},uid=root_uid,gid=bridge_gid)
            return prior
        try:
            envelope=read_object(path,bridge_uid,0o600,MAX_REQUEST+256)
            if set(envelope)!={"request","signature"}:
                raise RemoteReleaseError("Unexpected delivery envelope")
            request=receive(canonical(envelope["request"]),envelope["signature"],key,host,now=now)
            if request["id"]!=ident:raise RemoteReleaseError("Delivery filename does not match request ID")
            result=ledger.run(request,authorize=authorize,execute=execute,now=now)
            publish(receipt,{"receipt":result,"signature":signer(result)},uid=root_uid,gid=bridge_gid)
            return result
        except (OSError,ValueError,RemoteReleaseError):
            # No action, request content or secrets in logs. A stale receipt
            # remains unresolved at coordinator and must not trigger retry.
            continue
    return None


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--check",action="store_true")
    p.add_argument("--once",action="store_true")
    args=p.parse_args()
    if args.check:
        print("PASS root local release runner module available")
        return
    if os.geteuid()!=0:
        raise RemoteReleaseError("Local release runner requires root")
    config=read_object(CONFIG,0,0o644,1024)
    if set(config)!={"host"} or config.get("host") not in ("gentoo-home","ubuntu-org"):
        raise RemoteReleaseError("No reviewed adapter for enrolled host")
    host=config["host"]
    adapter=org_native if host=="ubuntu-org" else gentoo_native
    account=pwd.getpwnam(BRIDGE_ACCOUNT)
    if host=="gentoo-home" and account.pw_uid==pwd.getpwnam("sirusrelease").pw_uid:
        raise RemoteReleaseError("Delivery and independent source authority accounts must differ")
    key=load_key(KEY,owner=account.pw_uid)
    ledger=LocalLedger(ROOT/"state"/"releases.sqlite3",host)
    ledger.recover()
    last_inventory=0
    while True:
        fd=os.open(LOCK,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,"rb") as locked:
            try:fcntl.flock(locked.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:pass
            else:
                if time.monotonic()-last_inventory>=60:
                    last_inventory=time.monotonic()
                    try:
                        groups=adapter.inventory()
                        if host=="ubuntu-org":
                            groups=[dict(group,inventory_signature=receipt_signature(group)) for group in groups]
                        publish(ROOT/"outbox"/"inventory.json",
                            {"host":host,"checked_at":int(time.time()),"groups":groups},
                            gid=account.pw_gid)
                    except (RuntimeError,OSError,KeyError,ValueError):
                        print("Local remote source inventory unavailable",flush=True)
                process_once(host,key,ledger,ROOT,bridge_uid=account.pw_uid,
                             bridge_gid=account.pw_gid,authorize=adapter.authorize,
                             execute=adapter.execute)
        if args.once:break
        time.sleep(5)


if __name__=="__main__":
    try:main()
    except (RemoteReleaseError,OSError,KeyError):raise SystemExit("FAIL local remote release runner")
