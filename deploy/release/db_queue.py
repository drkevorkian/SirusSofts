#!/usr/bin/env python3
"""Unprivileged SQLite transport for the SirusSofts Ubuntu source controller.

Run only as the Hestia site owner (sirusweb). This helper does not execute
source code, restart services, load root-owned backups, or require root.
"""
import argparse
import hashlib
import re
import stat
import json
import os
import pwd
import sqlite3
from pathlib import Path
import sys
import time

DB = Path("/home/sirusweb/web/sirussofts.com/private/sirus-cms/data/cms.sqlite3")


def connect(path=DB):
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("CMS release queue database unavailable")
    db = sqlite3.connect(str(path), timeout=5, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=5000")
    return db


def heartbeat(db, now=None):
    now = int(time.time()) if now is None else int(now)
    db.execute("""INSERT INTO cms_source_controller_health(host,last_seen,state)
        VALUES('ubuntu-primary',?,'ready')
        ON CONFLICT(host) DO UPDATE SET last_seen=excluded.last_seen,state='ready'""",
        (now,))


def recover_interrupted(db, now=None):
    now = int(time.time()) if now is None else int(now)
    db.execute("""UPDATE cms_source_deploy_requests
        SET state='interrupted',updated_at=?,
            error='Service stopped during deployment; operator review required'
        WHERE host='ubuntu-primary' AND state='running'""", (now,))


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


def plan_for_request(db, request):
    """Return only fixed approval metadata; keep every SQLite access unprivileged."""
    if request is None:
        return None
    try:
        row=db.execute("""SELECT id,host,source_path,commit_sha,target_sha256,
                              baseline_sha256,state,approved_at
                         FROM cms_source_release_plans WHERE id=?""",
                       (request["plan_id"],)).fetchone()
    except sqlite3.OperationalError:
        return None
    return dict(row) if row is not None else None


def finish(db, request_id, state, *, result=None, error="", now=None):
    if state not in ("done","failed"):
        raise ValueError("Invalid terminal deployment state")
    now = int(time.time()) if now is None else int(now)
    db.execute("""UPDATE cms_source_deploy_requests
               SET state=?,updated_at=?,result_json=?,error=?
               WHERE id=? AND state='running'""",
               (state,now,json.dumps(result or {},separators=(",",":")),
                error[:190],request_id))


def backup_database(db, request_id, *, directory=DB.parent):
    """Consistent private SQLite backup, made only as the site owner."""
    if not isinstance(request_id,str) or not re.fullmatch(r"[0-9a-f]{32}",request_id):
        raise ValueError("Invalid backup request ID")
    target=directory/(".release-db-"+request_id+".sqlite3")
    fd=os.open(target,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
    os.close(fd)
    backup=sqlite3.connect(str(target))
    try:
        db.backup(backup)
        if backup.execute("PRAGMA integrity_check").fetchone()[0]!="ok":
            raise RuntimeError("SQLite backup integrity check failed")
    finally:
        backup.close()
    h=hashlib.sha256()
    with target.open("rb") as stream:
        for block in iter(lambda:stream.read(65536),b""):
            h.update(block)
        os.fsync(stream.fileno())
    return {"ok":True,"sha256":h.hexdigest(),"bytes":target.stat().st_size}


def cleanup_backup(request_id, *, directory=DB.parent):
    if not isinstance(request_id,str) or not re.fullmatch(r"[0-9a-f]{32}",request_id):
        raise ValueError("Invalid backup request ID")
    target=directory/(".release-db-"+request_id+".sqlite3")
    info=target.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_uid!=os.geteuid()
            or stat.S_IMODE(info.st_mode)!=0o600):
        raise RuntimeError("Unsafe temporary backup")
    target.unlink()
    return {"ok":True}


ALLOWED_STATES = ("done", "failed")


def report_groups(db, groups):
    if not isinstance(groups,list) or len(groups)>2:
        raise ValueError("Invalid website group inventory")
    for item in groups:
        if (not isinstance(item,dict)
                or set(item)!={"group","commit","target_sha256","baseline_sha256","checked_at"}
                or item["group"] not in ("CMS:website","AI:frontend")
                or not isinstance(item["commit"],str) or not re.fullmatch(r"[a-f0-9]{40}",item["commit"])
                or any(not isinstance(item[k],str) or not re.fullmatch(r"[a-f0-9]{64}",item[k])
                       for k in ("target_sha256","baseline_sha256"))
                or type(item["checked_at"]) is not int):
            raise ValueError("Invalid website group inventory entry")
        db.execute("""INSERT INTO cms_source_group_inventory
                   (group_name,commit_sha,target_sha256,baseline_sha256,checked_at)
                   VALUES(?,?,?,?,?) ON CONFLICT(group_name) DO UPDATE SET
                   commit_sha=excluded.commit_sha,target_sha256=excluded.target_sha256,
                   baseline_sha256=excluded.baseline_sha256,checked_at=excluded.checked_at""",
                   (item["group"],item["commit"],item["target_sha256"],item["baseline_sha256"],item["checked_at"]))
    return {"ok":True}


def do_action(db, action, *, request_id="", state="", result=None, error="", groups=None):
    if action == "bootstrap-status":
        pending=db.execute("""SELECT COUNT(*) FROM cms_source_deploy_requests
                     WHERE host='ubuntu-primary' AND state IN ('queued','running','interrupted')""").fetchone()[0]
        return {"ok":True,"pending":pending}
    if action == "report-groups":
        return report_groups(db,groups)
    if action == "backup":
        return backup_database(db,request_id)
    if action == "cleanup-backup":
        return cleanup_backup(request_id)
    if action == "recover":
        recover_interrupted(db)
        return {"ok": True}
    if action == "next":
        heartbeat(db)
        request=claim(db)
        return {"ok": True, "request": request, "plan": plan_for_request(db,request)}
    if action == "finish":
        if (not isinstance(request_id, str) or len(request_id) != 32
                or any(ch not in "0123456789abcdef" for ch in request_id)
                or state not in ALLOWED_STATES
                or not isinstance(result, dict)
                or not isinstance(error, str)):
            raise ValueError("Invalid source deployment completion request")
        finish(db, request_id, state, result=result, error=error)
        return {"ok": True}
    raise ValueError("Unknown database helper action")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("recover", "next", "finish", "backup", "cleanup-backup", "report-groups", "bootstrap-status"))
    parser.add_argument("--request-id", default="")
    parser.add_argument("--state", default="")
    args = parser.parse_args()
    if os.geteuid() == 0 or pwd.getpwuid(os.geteuid()).pw_name != "sirusweb":
        raise PermissionError("Deployment database helper must run as sirusweb")
    payload = {}
    if args.action in ("finish","report-groups"):
        raw = sys.stdin.buffer.read(8193)
        if len(raw) > 8192:
            raise ValueError("Deployment result exceeds 8 KiB")
        payload = json.loads(raw)
        if not isinstance(payload, dict) or set(payload) - ({"result","error"} if args.action=="finish" else {"groups"}):
            raise ValueError("Invalid completion payload")
    db = connect()
    try:
        output = do_action(db, args.action,
                           request_id=args.request_id, state=args.state,
                           result=payload.get("result", {}),
                           error=payload.get("error", ""),groups=payload.get("groups"))
        print(json.dumps(output, separators=(",", ":")))
    finally:
        db.close()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, PermissionError, RuntimeError, sqlite3.Error) as exc:
        print("FAIL source queue helper: " + type(exc).__name__, file=sys.stderr)
        raise SystemExit(1)
