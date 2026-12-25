#!/usr/bin/env python3
"""Ubuntu-only root-owned worker for fixed, previously approved source releases.

Receives no HTTP, SSH, WebSocket, or command-line job arguments from visitors.
The queue in CMS SQLite is a REQUEST, never arbitrary commands. Independently
verifies source hashes, approved plan, host OS and exact destination allowlist.
"""
import argparse
import fcntl
import json
import os
import pwd
import subprocess
from pathlib import Path
import signal
import sqlite3
import sys
import time

from source_executor import (
    CMS_DB, LOCK, ReleaseError, apply, check_host, load_release,
    release_from_backup, rollback,
)

from source_authority import verify as verify_source_authority
from source_bundles import PREFIXES, HEX40, HEX64
from site_transaction import ID
from website_native import execute_native, group_inventory
from ubuntu_release_inventory import publish_optional
from ubuntu_owner_bridge import optional as owner_bridge_optional

RUNNING = True


def stop(*_):
    global RUNNING
    RUNNING = False


def connect(path=CMS_DB):
    if not path.is_file() or path.is_symlink():
        raise ReleaseError("CMS release queue database is unavailable")
    db = sqlite3.connect(str(path), timeout=5, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=5000")
    return db


def heartbeat(db, now=None):
    now = int(time.time()) if now is None else int(now)
    try:
        db.execute("""INSERT INTO cms_source_controller_health(host,last_seen,state)
            VALUES('ubuntu-primary',?,'ready')
            ON CONFLICT(host) DO UPDATE SET last_seen=excluded.last_seen,state='ready'""",
            (now,))
    except sqlite3.OperationalError:
        # Schema is installed by CMS. Do not create DB tables as root.
        pass


def recover_interrupted(db, now=None):
    now = int(time.time()) if now is None else int(now)
    try:
        db.execute("""UPDATE cms_source_deploy_requests
            SET state='interrupted',updated_at=?,
                error='Service stopped during deployment; operator review required'
            WHERE host='ubuntu-primary' AND state='running'""", (now,))
    except sqlite3.OperationalError:
        # The CMS creates this table on first visit to /admin/updates.
        pass


def claim(db, now=None):
    now = int(time.time()) if now is None else int(now)
    db.execute("BEGIN IMMEDIATE")
    try:
        row = db.execute("""SELECT id,plan_id,host,action FROM cms_source_deploy_requests
                  WHERE host='ubuntu-primary' AND state='queued'
                  ORDER BY created_at,id LIMIT 1""").fetchone()
        if row:
            updated = db.execute("""UPDATE cms_source_deploy_requests
                    SET state='running',updated_at=? WHERE id=? AND state='queued'""",
                                 (now,row["id"]))
            if updated.rowcount != 1:
                row = None
        db.commit()
        return dict(row) if row else None
    except BaseException:
        db.rollback()
        raise


def finish(db, request, state, *, result=None, error="", now=None):
    now = int(time.time()) if now is None else int(now)
    if state not in ("done","failed"):
        raise ValueError("Invalid terminal deployment state")
    db.execute("""UPDATE cms_source_deploy_requests
                SET state=?,updated_at=?,result_json=?,error=?
                WHERE id=? AND state='running'""",
               (state,now,json.dumps(result or {},separators=(",",":")),
                error[:190],request["id"]))


def process_one(db, *, loader=load_release, restorer=release_from_backup,
                installer=apply, undo=rollback, now=None):
    try:
        request = claim(db,now=now)
    except sqlite3.OperationalError:
        return None
    if request is None:
        return None
    result = None
    failure = ""
    state = "done"
    try:
        ident = request["plan_id"]
        if request["action"] == "apply":
            release = loader("ubuntu-primary", ident)
            result = installer(release)
        elif request["action"] == "rollback":
            release = restorer("ubuntu-primary", ident)
            result = undo(release)
        else:
            raise ReleaseError("Unsupported deployment action")
        if not isinstance(result,dict) or result.get("state") not in ("verified","rolled_back"):
            raise ReleaseError("Executor returned an unverified state")
    except Exception as exc:
        state = "failed"
        # Never echo arbitrary exception text from a privileged process.
        failure = type(exc).__name__ + ": refer to root-owned release journal"
    finish(db,request,state,result=result,error=failure,now=now)
    print(f"release={request['plan_id']} request={request['id']} "
          f"action={request['action']} state={state}",flush=True)
    return state


def database_helper(action, *, request_id="", state="", result=None, error="",
                    run=subprocess.run, groups=None):
    """Delegate ALL writeable CMS SQLite operations to the Hestia site owner."""
    if action not in ("recover", "next", "finish", "backup", "cleanup-backup", "report-groups", "bootstrap-status"):
        raise ReleaseError("Unsupported SQLite bridge operation")
    account = pwd.getpwnam("sirusweb")
    executable = Path(__file__).with_name("db_queue.py")
    if executable.is_symlink() or not executable.is_file():
        raise ReleaseError("Trusted CMS queue helper is missing")
    args = ["/usr/bin/python3", "-B", str(executable), action]
    payload = None
    if action in ("backup","cleanup-backup"):
        if not isinstance(request_id,str) or not ID.fullmatch(request_id):
            raise ReleaseError("Invalid private backup identifier")
        args.extend(["--request-id",request_id])
    if action == "report-groups":
        payload=json.dumps({"groups":groups})
    if action == "finish":
        if (len(request_id) != 32 or any(ch not in "0123456789abcdef" for ch in request_id)
                or state not in ("done", "failed")):
            raise ReleaseError("Invalid queue completion identifier")
        args.extend(["--request-id", request_id, "--state", state])
        payload = json.dumps({"result": result or {}, "error": error[:190]})

    def drop_privileges():
        os.setgroups([])
        os.setgid(account.pw_gid)
        os.setuid(account.pw_uid)

    completed = run(args, input=payload, capture_output=True, text=True,
                    timeout=15, check=False, preexec_fn=drop_privileges)
    if completed.returncode != 0 or len(completed.stdout) > 8192:
        raise ReleaseError("Unprivileged CMS queue helper failed")
    try:
        response = json.loads(completed.stdout)
    except ValueError:
        raise ReleaseError("CMS queue helper returned invalid data") from None
    if not isinstance(response, dict) or response.get("ok") is not True:
        raise ReleaseError("CMS queue helper rejected request")
    return response


def checked_plan(request, plan, *, now=None):
    now=int(time.time()) if now is None else int(now)
    if (not isinstance(plan,dict)
            or plan.get("id")!=request["plan_id"] or plan.get("host")!=request["host"]
            or plan.get("state")!="approved"
            or not isinstance(plan.get("source_path"),str)
            or not isinstance(plan.get("commit_sha"),str) or not HEX40.fullmatch(plan["commit_sha"])
            or not isinstance(plan.get("target_sha256"),str) or not HEX64.fullmatch(plan["target_sha256"])
            or not isinstance(plan.get("baseline_sha256"),str) or not HEX64.fullmatch(plan["baseline_sha256"])
            or type(plan.get("approved_at")) is not int
            or (request["action"]=="apply" and not 0<=now-plan["approved_at"]<=86400)):
        raise ReleaseError("Invalid or expired unprivileged approval metadata")
    return plan


def load_authorized_release(host, ident, plan):
    """A CMS approval is a request, not the independent source authority."""
    release = load_release(host, ident, confirm_approval=False)
    if (release.path!=plan["source_path"] or release.commit!=plan["commit_sha"]
            or release.target_sha!=plan["target_sha256"] or release.baseline_sha!=plan["baseline_sha256"]):
        raise ReleaseError("Independent staged release differs from unprivileged approval")
    verify_source_authority(release.path, release.commit, release.target_sha)
    return release


def process_privileged(*, queue=database_helper, loader=None,
                       restorer=release_from_backup, installer=apply,
                       undo=rollback, group_handler=None, now=None, owner_bridge=None):
    """One root-managed deployment with unprivileged persistence only."""
    response = queue("next")
    request = response.get("request")
    if request is None:
        return None
    if (not isinstance(request, dict)
            or request.get("host") != "ubuntu-primary"
            or request.get("action") not in ("apply", "rollback")
            or not isinstance(request.get("plan_id"), str) or not ID.fullmatch(request["plan_id"])
            or not isinstance(request.get("id"), str) or not ID.fullmatch(request["id"])):
        raise ReleaseError("Invalid request returned from unprivileged queue")
    state = "done"
    result = {}
    error = ""
    binding = None
    try:
        # Custom loader is used only by deterministic local fixtures. The real
        # entry point always validates the metadata returned by the site owner.
        plan = checked_plan(request,response.get("plan"),now=now) if loader is None else response.get("plan")
        # Optional root-only correlation cannot supply or change CMS approval.
        if owner_bridge is not None and loader is None:
            try:
                binding = owner_bridge.bind(request,plan)
            except (RuntimeError,OSError,ValueError,KeyError):
                print("Local Ubuntu owner binding unavailable",flush=True)
        if isinstance(plan,dict) and plan.get("source_path") in PREFIXES:
            if group_handler is None:
                raise ReleaseError("Website dependency-group executor not enrolled")
            result=group_handler(request,plan)
        elif request["action"] == "apply":
            release = (load_authorized_release("ubuntu-primary",request["plan_id"],plan)
                       if loader is None else loader("ubuntu-primary",request["plan_id"]))
            result = installer(release)
        else:
            release = restorer("ubuntu-primary", request["plan_id"])
            if loader is None and (release.path!=plan["source_path"]
                    or release.commit!=plan["commit_sha"] or release.target_sha!=plan["target_sha256"]
                    or release.baseline_sha!=plan["baseline_sha256"]):
                raise ReleaseError("Rollback journal differs from approved request")
            result = undo(release)
        expected="verified" if request["action"]=="apply" else "rolled_back"
        if not isinstance(result, dict) or result.get("state") != expected:
            raise ReleaseError("Executor returned an unverified deployment state")
    except Exception as exc:
        state = "failed"
        error = type(exc).__name__ + ": inspect root-owned release journal"
        result = {}
    queue("finish", request_id=request["id"], state=state,
          result=result, error=error)
    if binding is not None:
        try:
            owner_bridge.complete(binding,execution_failed=state=="failed")
        except (RuntimeError,OSError,ValueError,KeyError):
            print("Local Ubuntu owner receipt pending recovery",flush=True)
    print(f"release={request['plan_id']} request={request['id']} "
          f"action={request['action']} state={state}", flush=True)
    return state


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--check",action="store_true")
    parser.add_argument("--once",action="store_true")
    parser.add_argument("--loop",action="store_true")
    parser.add_argument("--interval",type=int,default=4)
    args=parser.parse_args()
    if args.check:
        print("PASS fixed Ubuntu source-release controller available")
        return
    if not (args.once or args.loop) or args.interval not in range(2,61):
        parser.error("Choose --once or --loop and interval 2..60 seconds")
    if os.geteuid() != 0:
        raise ReleaseError("Ubuntu release controller requires dedicated root service")
    check_host("ubuntu-primary")
    signal.signal(signal.SIGTERM,stop)
    signal.signal(signal.SIGINT,stop)
    # The privileged worker MUST NOT open writable CMS SQLite connections:
    # doing so could create root-owned WAL/SHM files and break the website.
    database_helper("recover")
    last_inventory=0
    last_private_inventory=0
    while RUNNING:
        fd=os.open(LOCK,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,"rb") as locked:
            try:
                fcntl.flock(locked.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                if time.monotonic()-last_inventory>=60:
                    last_inventory=time.monotonic()
                    try:
                        database_helper("report-groups",groups=group_inventory())
                    except (ReleaseError,RuntimeError,OSError,KeyError,ValueError):
                        print("Website group inventory not ready",flush=True)
                owner_bridge=None
                try:
                    owner_bridge=owner_bridge_optional()
                    if owner_bridge is not None:
                        owner_bridge.recover()
                except (RuntimeError,OSError,ValueError,KeyError,ImportError):
                    owner_bridge=None
                    print("Local Ubuntu owner intent unavailable",flush=True)
                outcome=process_privileged(group_handler=lambda request,plan:
                    execute_native(request,plan,queue=database_helper),owner_bridge=owner_bridge)
                # Read-only, optional separate root-owned inventory. Failure
                # must not prevent the existing independent CMS queue working.
                if outcome is not None or time.monotonic()-last_private_inventory>=60:
                    last_private_inventory=time.monotonic()
                    try:
                        publish_optional()
                        if owner_bridge is not None:
                            owner_bridge.publish_transport_inventory()
                    except (RuntimeError,OSError,ValueError):
                        print("Private source inventory unavailable",flush=True)
        if args.once:
            break
        time.sleep(args.interval)


if __name__=="__main__":
    try:
        main()
    except (ReleaseError,sqlite3.Error,OSError) as error:
        print("FAIL Ubuntu release controller: "+type(error).__name__,file=sys.stderr)
        raise SystemExit(1)
