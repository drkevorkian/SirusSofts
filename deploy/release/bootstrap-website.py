#!/usr/bin/env python3
"""One-time local operator bootstrap of CMS and realtime release interface.

No browser provided commands or paths. Use the already-installed independent
current-main source cache, fixed native group adapter and fixed socket executor.
Root confirmation is local and the website DB remains site-owner-only.
"""
import argparse
import sqlite3
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import secrets
import stat
import subprocess
import tempfile
import time

from source_authority import AUTHORITY,ACCOUNT,MAX_MANIFEST,read_private,load_component
from source_bundles import HEX40
from source_executor import ALLOWED,BACKUPS,LOCK,Release,ReleaseError,apply,rollback,release_from_backup,check_host,ensure_regular,digest
from website_native import group_inventory,execute_native,runtime_for,DB_BACKUPS
from site_transaction import record,rollback_group
from ubuntu_controller import database_helper

JOURNAL=BACKUPS/"bootstrap-website.json"
PATH="realtime/server.py"
HOST="ubuntu-primary"


def read_state(path=JOURNAL):
    if not path.exists() and not path.is_symlink():return None
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_nlink!=1 or stat.S_IMODE(info.st_mode)!=0o600 or not 0<info.st_size<=16384:
            raise ReleaseError("Unsafe bootstrap recovery state")
        result=json.loads(stream.read(16385))
    if not isinstance(result,dict):raise ReleaseError("Invalid bootstrap recovery state")
    return result


def inspect(commit,*,inventory=group_inventory,queue=database_helper,source=read_private,
            hash_file=digest):
    if not HEX40.fullmatch(commit):raise ReleaseError("Expected exact reviewed GitHub commit")
    if queue("bootstrap-status").get("pending")!=0:raise ReleaseError("Existing deploy request needs local reconciliation")
    rows=[r for r in inventory() if r["group"]=="CMS:website" and r["commit"]==commit]
    if len(rows)!=1:raise ReleaseError("Fresh exact CMS group or installed baseline unavailable")
    authority=source(AUTHORITY,pwd.getpwnam(ACCOUNT).pw_uid,MAX_MANIFEST)
    if authority.get("commit")!=commit:raise ReleaseError("Independent authority revision differs")
    dest=Path(ALLOWED[HOST][PATH][0]);ensure_regular(dest)
    st=dest.stat()
    if st.st_uid!=0 or st.st_mode&0o022:raise ReleaseError("Unsafe installed realtime source")
    return {"cms":rows[0],"socket":{"baseline_sha256":hash_file(dest),
            "target_sha256":authority["files"][PATH]}}


def current_socket_healthy():
    return subprocess.run(ALLOWED[HOST][PATH][2],capture_output=True,timeout=15,check=False).returncode==0


def current_cms_healthy(queue):
    return runtime_for("CMS:website",{"id":"0"*32,"action":"verify"},queue).health()


def transaction(commit,plan,*,journal=JOURNAL,backups=BACKUPS,group_handler=execute_native,
                queue=database_helper,load=load_component,install_socket=apply,restore_socket=rollback,
                socket_health=current_socket_healthy,cms_health=current_cms_healthy):
    previous=read_state(journal)
    if previous and previous.get("state") not in ("verified","rolled_back"):
        raise ReleaseError("An interrupted bootstrap requires local recovery; no automatic retry")
    if previous and previous.get("state")=="verified":
        raise ReleaseError("Bootstrap already verified; use normal Update Center")
    cms=plan["cms"]; socket=plan["socket"]
    state={"state":"prepared","commit":commit,"cms":cms,"socket":socket,
           "cms_id":secrets.token_hex(16),"socket_id":secrets.token_hex(16),
           "started_at":int(time.time())}
    record(journal,state)
    release=None;socket_applied=False
    try:
        if socket["baseline_sha256"]!=socket["target_sha256"]:
            raw=load(PATH,commit,socket["target_sha256"])
            dest,restart,health=ALLOWED[HOST][PATH]
            with tempfile.TemporaryDirectory(prefix="bootstrap-socket-",dir=backups) as temp:
                stage=Path(temp)/"socket.py";stage.write_bytes(raw);stage.chmod(0o600)
                release=Release(state["socket_id"],HOST,PATH,commit,socket["target_sha256"],socket["baseline_sha256"],
                                stage,Path(dest),restart,health)
                state["state"]="socket-applying";record(journal,state)
                result=install_socket(release)
                if result.get("state")!="verified":raise ReleaseError("Realtime deployment not verified")
                socket_applied=True
                state["state"]="socket-verified";record(journal,state)
        elif socket_health() is not True:
            raise ReleaseError("Existing realtime service is unhealthy")
        if cms["target_sha256"]!=cms["baseline_sha256"]:
            req={"id":state["cms_id"],"plan_id":state["cms_id"],"host":HOST,"action":"apply"}
            approved={"id":state["cms_id"],"host":HOST,"source_path":"CMS:website",
                      "commit_sha":commit,"target_sha256":cms["target_sha256"],
                      "baseline_sha256":cms["baseline_sha256"],"state":"approved","approved_at":int(time.time())}
            state["state"]="cms-applying";record(journal,state)
            result=group_handler(req,approved,queue=queue)
            if result.get("state")!="verified":raise ReleaseError("CMS group was not verified")
        elif cms_health(queue) is not True:
            raise ReleaseError("Existing CMS health not verified")
        state["state"]="verified";record(journal,state)
        return state
    except Exception:
        # The group executor handles its own rollback and retains the actual
        # journal. Do not overwrite an unresolved CMS/OS state or pretend an
        # attempted recovery is a verified restoration.
        state["state"]="recovery-required";record(journal,state)
        if socket_applied and release is not None:
            try:
                restored=restore_socket(release)
                if restored.get("state")=="rolled_back":state["socket_restored"]=True
            except Exception:state["socket_restored"]=False
            record(journal,state)
        raise



def reconcile_unstarted_cms(previous,plan,*,journal=JOURNAL,backups=BACKUPS,
                            db_backups=DB_BACKUPS,socket_health=current_socket_healthy,
                            cms_health=current_cms_healthy,queue=database_helper):
    """Reconcile only an exact confirmed rollback, preserving CMS and DB evidence."""
    if not previous or previous.get("state")!="recovery-required" or previous.get("socket_restored") is not True:
        raise ReleaseError("No confirmed pre-CMS bootstrap rollback")
    ident=previous.get("cms_id")
    if not isinstance(ident,str) or len(ident)!=32 or any(c not in "0123456789abcdef" for c in ident):
        raise ReleaseError("Invalid CMS recovery identifier")
    run=backups/ident
    saved_db=db_backups/(ident+".sqlite3")
    partial=db_backups/(ident+".sqlite3.partial")
    if partial.exists() or partial.is_symlink():
        raise ReleaseError("Partial database snapshot requires local review")
    if run.exists() or run.is_symlink():
        # Accept only the fully rolled-back exact CMS transaction, never an
        # interrupted one. Preserve the prior DB snapshot; don't overwrite DB.
        info=run.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.geteuid() or stat.S_IMODE(info.st_mode)!=0o700:
            raise ReleaseError("Unsafe CMS recovery directory")
        cms_state=read_state(run/"journal.json")
        if (not cms_state or cms_state.get("state") not in ("rolled_back","preflight_failed") or cms_state.get("intent") is not None
                or (cms_state.get("state")=="preflight_failed" and cms_state.get("moves"))
                or cms_state.get("id")!=ident or cms_state.get("group")!="CMS:website"
                or cms_state.get("commit")!=previous.get("commit")
                or cms_state.get("baseline_sha256")!=previous["cms"]["baseline_sha256"]
                or cms_state.get("target_sha256")!=previous["cms"]["target_sha256"]):
            raise ReleaseError("CMS transaction not demonstrably rolled back")
        info=saved_db.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid()
                or info.st_nlink!=1 or stat.S_IMODE(info.st_mode)!=0o600):
            raise ReleaseError("Invalid preserved database snapshot")
        with sqlite3.connect("file:"+str(saved_db)+"?mode=ro&immutable=1",uri=True) as db:
            if db.execute("PRAGMA quick_check").fetchone()!=("ok",):
                raise ReleaseError("Preserved database snapshot not healthy")
    elif saved_db.exists() or saved_db.is_symlink():
        raise ReleaseError("Unexpected database snapshot without CMS journal")
    if (previous["cms"]["baseline_sha256"]!=plan["cms"]["baseline_sha256"]
            or previous["socket"]["baseline_sha256"]!=plan["socket"]["baseline_sha256"]):
        raise ReleaseError("Installed source does not match pre-bootstrap baseline")
    if socket_health() is not True or cms_health(queue) is not True:
        raise ReleaseError("Restored service health not independently verified")
    retained=backups/("bootstrap-recovered-"+ident+".json")
    if retained.exists() or retained.is_symlink():
        raise ReleaseError("Prior recovery archive exists; review locally")
    record(retained,previous)
    state=dict(previous,state="rolled_back",reconciled_at=int(time.time()),recovery_archive=retained.name)
    record(journal,state)
    return state


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--check",action="store_true")
    p.add_argument("--commit")
    modes=p.add_mutually_exclusive_group()
    modes.add_argument("--plan",action="store_true")
    modes.add_argument("--apply",action="store_true")
    modes.add_argument("--recover",action="store_true")
    modes.add_argument("--complete",action="store_true")
    args=p.parse_args()
    if args.check:print("PASS guarded local website bootstrap");return
    if os.geteuid()!=0 or not args.commit or not (args.plan or args.apply or args.recover or args.complete):
        raise ReleaseError("Root console and exact commit required")
    check_host(HOST)
    if (args.apply or args.recover or args.complete) and (not os.isatty(0) or not os.isatty(1)):
        raise ReleaseError("Interactive root approval required")
    with os.fdopen(os.open(LOCK,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600),"rb") as locked:
        try:fcntl.flock(locked.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ReleaseError("Another local release is active")
        previous=read_state()
        if previous and previous.get("state")!="rolled_back" and not (args.recover or args.complete):
            raise ReleaseError("Existing bootstrap journal requires review or normal Update Center")
        if args.complete and previous and previous.get("state")=="verified":
            raise ReleaseError("Bootstrap already verified; use normal Update Center")
        plan=inspect(args.commit)
        # Validate native ownership before installing anything, even in --plan.
        runtime_for("CMS:website",{"id":"0"*32,"action":"verify"},database_helper)
        if args.recover:
            if input("Type RECOVER BOOTSTRAP: ")!="RECOVER BOOTSTRAP":
                raise ReleaseError("Local recovery approval declined")
            reconcile_unstarted_cms(previous,inspect(args.commit))
            print("PASS previous bootstrap baseline and health verified; prior journal retained.")
            return
        print("Reviewed source commit:",args.commit)
        print("CMS baseline:",plan["cms"]["baseline_sha256"],"target:",plan["cms"]["target_sha256"])
        print("Realtime baseline:",plan["socket"]["baseline_sha256"],"target:",plan["socket"]["target_sha256"])
        if args.plan:print("PASS fixed bootstrap plan; no source, DB or services changed");return
        if input("Type BOOTSTRAP "+args.commit[:12]+": ")!="BOOTSTRAP "+args.commit[:12]:
            raise ReleaseError("Local approval declined")
        fresh=inspect(args.commit)
        if args.complete and previous and previous.get("state")!="rolled_back":
            reconcile_unstarted_cms(previous,fresh)
            print("PASS preserved prior rollback reconciled")
            fresh=inspect(args.commit)
        if fresh["cms"]["baseline_sha256"]!=plan["cms"]["baseline_sha256"] or fresh["cms"]["target_sha256"]!=plan["cms"]["target_sha256"] or fresh["socket"]!=plan["socket"]:
            raise ReleaseError("Native plan changed before approval")
        result=transaction(args.commit,fresh)
        print("PASS CMS and realtime bootstrap verified. Recovery journal:",JOURNAL)
        print("Refresh Update Center; authenticated browser acceptance is still required.")

if __name__=="__main__":
    try:main()
    except (OSError,RuntimeError,ValueError,KeyError) as e:
        raise SystemExit("STOP bootstrap: "+str(e)) from None
