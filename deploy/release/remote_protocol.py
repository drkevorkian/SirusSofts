"""Bounded, host-bound remote source release requests and durable receipts.

A transport signature identifies an enrolled request channel, not permission
to install arbitrary software. The local executor must separately validate
the fixed source authority, exact installed baseline, and maintenance policy.
No commands, URL parameters, external paths or privileges are sent.
"""
from __future__ import annotations
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

HOST_COMPONENTS={
    "gentoo-home":frozenset(("gentoo-node/client.py","gentoo-node/dashboard.py","JARVIS:runtime")),
    "ubuntu-org":frozenset(("ORG:security-packages",)),
    "ubuntu-primary":frozenset(("CMS:website","AI:frontend","ubuntu-worker/worker.py","realtime/server.py")),
}
HEX32=re.compile(r"[0-9a-f]{32}")
HEX40=re.compile(r"[0-9a-f]{40}")
HEX64=re.compile(r"[0-9a-f]{64}")
MAX_REQUEST=2048
FIELDS=frozenset(("id","plan_id","host","component","commit","target_sha256",
                  "baseline_sha256","action","issued_at","expires_at"))
MAX_LIFETIME=900
TERMINAL=("verified","rolled_back","failed","interrupted")


class RemoteReleaseError(RuntimeError):
    pass


def canonical(message):
    return json.dumps(message,sort_keys=True,separators=(",",":"),
                      ensure_ascii=True,allow_nan=False).encode("ascii")


def validate(message,host,*,now=None):
    now=int(time.time()) if now is None else int(now)
    if not isinstance(message,dict) or set(message)!=FIELDS:
        raise RemoteReleaseError("Unknown or missing remote release fields")
    if (host not in HOST_COMPONENTS or message["host"]!=host
            or not isinstance(message["component"],str)
            or message["component"] not in HOST_COMPONENTS[host]):
        raise RemoteReleaseError("Request not assigned to this enrolled host/component")
    for key,pattern in (("id",HEX32),("plan_id",HEX32),("commit",HEX40),
                        ("target_sha256",HEX64),("baseline_sha256",HEX64)):
        if not isinstance(message[key],str) or not pattern.fullmatch(message[key]):
            raise RemoteReleaseError("Invalid remote release identity")
    if host=="ubuntu-org" and message["action"]!="apply":
        raise RemoteReleaseError("Package operations do not promise automatic rollback")
    if (message["action"] not in ("apply","rollback")
            or message["baseline_sha256"]==message["target_sha256"]
            or type(message["issued_at"]) is not int or type(message["expires_at"]) is not int
            or not 0<message["expires_at"]-message["issued_at"]<=MAX_LIFETIME
            or not message["issued_at"]-5<=now<=message["expires_at"]):
        raise RemoteReleaseError("Expired or invalid scoped update request")
    if len(canonical(message))>MAX_REQUEST:
        raise RemoteReleaseError("Remote release request exceeds bound")
    return message


def sign(message,key):
    if not isinstance(key,bytes) or len(key)!=32:
        raise RemoteReleaseError("Dedicated enrollment key required")
    return hmac.new(key,canonical(message),hashlib.sha256).hexdigest()


def receive(raw,signature,key,host,*,now=None):
    if not isinstance(raw,bytes) or not 0<len(raw)<=MAX_REQUEST:
        raise RemoteReleaseError("Invalid remote release request body")
    if not isinstance(signature,str) or not HEX64.fullmatch(signature):
        raise RemoteReleaseError("Invalid remote release signature")
    try:
        message=json.loads(raw)
    except (ValueError,UnicodeError) as exc:
        raise RemoteReleaseError("Invalid remote release JSON") from exc
    validate(message,host,now=now)
    if raw!=canonical(message):
        raise RemoteReleaseError("Noncanonical remote request encoding")
    if not hmac.compare_digest(sign(message,key),signature):
        raise RemoteReleaseError("Remote release channel authentication failed")
    return message


class LocalLedger:
    """Root-private ledger: do not auto-retry an interrupted update."""
    def __init__(self,path:Path,host:str):
        if host not in HOST_COMPONENTS:
            raise RemoteReleaseError("Unknown local enrollment")
        self.host=host
        parent=path.parent.lstat()
        if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid!=os.geteuid()
                or stat.S_IMODE(parent.st_mode)!=0o700):
            raise RemoteReleaseError("Unsafe local release ledger directory")
        if path.exists() or path.is_symlink():
            info=path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid()
                    or info.st_nlink!=1 or stat.S_IMODE(info.st_mode)!=0o600):
                raise RemoteReleaseError("Unsafe local release ledger file")
        else:
            fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            os.close(fd)
        self.db=sqlite3.connect(str(path),isolation_level=None,timeout=5)
        self.db.row_factory=sqlite3.Row
        self.db.execute("""CREATE TABLE IF NOT EXISTS releases(
            id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, host TEXT NOT NULL,
            component TEXT NOT NULL, action TEXT NOT NULL, request_sha256 TEXT NOT NULL,
            commit_sha TEXT NOT NULL,target_sha256 TEXT NOT NULL,baseline_sha256 TEXT NOT NULL,
            state TEXT NOT NULL, updated_at INTEGER NOT NULL, result_code TEXT NOT NULL,
            UNIQUE(host,plan_id,action))""")

    def recover(self,*,now=None):
        now=int(time.time()) if now is None else int(now)
        self.db.execute("""UPDATE releases SET state='interrupted',
                       result_code='operator_review_required',updated_at=?
                       WHERE state='running'""",(now,))

    def inventory_state(self):
        # Unresolved recovery or a running local operation cannot appear ready.
        states={r[0] for r in self.db.execute("SELECT DISTINCT state FROM releases WHERE host=?",(self.host,))}
        if states.intersection(("failed","interrupted")):return "recovery_required"
        if "running" in states:return "running"
        return "idle"

    def receipt(self,ident):
        row=self.db.execute("""SELECT id,plan_id,host,component,action,state,
                             updated_at,result_code FROM releases WHERE id=? AND host=?""",
                            (ident,self.host)).fetchone()
        return dict(row) if row else None

    def refuse_expired(self,request,*,now):
        """Record authenticated expired apply as terminal failure, never execute.

        Caller independently verifies signed original proof. Record its exact
        fingerprint and actual refusal time, not a fabricated earlier execution.
        """
        if type(now) is not int or now<=request["expires_at"] or request["action"]!="apply":
            raise RemoteReleaseError("Only already-expired apply may be refused")
        validate(request,self.host,now=request["issued_at"])
        fingerprint=hashlib.sha256(canonical(request)).hexdigest()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            prior=self.db.execute("SELECT * FROM releases WHERE id=?",(request["id"],)).fetchone()
            if prior:
                if prior["request_sha256"]!=fingerprint or prior["host"]!=self.host or prior["state"]=="running":
                    raise RemoteReleaseError("Unresolved or conflicting prior release")
            else:
                self.db.execute("""INSERT INTO releases
                    VALUES(?,?,?,?,?,?,?,?,?,'failed',?,'expired_owner_proof_not_executed')""",
                    (request["id"],request["plan_id"],self.host,request["component"],
                     request["action"],fingerprint,request["commit"],request["target_sha256"],
                     request["baseline_sha256"],now))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return self.receipt(request["id"])

    def run(self,request,*,authorize,execute,now=None):
        now=int(time.time()) if now is None else int(now)
        validate(request,self.host,now=now)
        fingerprint=hashlib.sha256(canonical(request)).hexdigest()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            prior=self.db.execute("SELECT * FROM releases WHERE id=?",(request["id"],)).fetchone()
            if prior:
                if prior["request_sha256"]!=fingerprint:
                    raise RemoteReleaseError("Conflicting reused release request identity")
                self.db.commit()
                return self.receipt(request["id"])
            if self.db.execute("SELECT 1 FROM releases WHERE host=? AND state='running'",
                               (self.host,)).fetchone():
                raise RemoteReleaseError("A local release operation is already active")
            if request["action"]=="rollback":
                previous=self.db.execute("""SELECT component,state,commit_sha,target_sha256,baseline_sha256 FROM releases
                           WHERE host=? AND plan_id=? AND action='apply'""",
                           (self.host,request["plan_id"])).fetchone()
                if (not previous or previous["state"]!="verified" or previous["component"]!=request["component"]
                        or previous["commit_sha"]!=request["commit"]
                        or previous["target_sha256"]!=request["target_sha256"]
                        or previous["baseline_sha256"]!=request["baseline_sha256"]):
                    raise RemoteReleaseError("No matched verified local release to restore")
            self.db.execute("""INSERT INTO releases
                VALUES(?,?,?,?,?,?,?,?,?,'running',?,'pending')""",
                (request["id"],request["plan_id"],self.host,request["component"],
                 request["action"],fingerprint,request["commit"],request["target_sha256"],
                 request["baseline_sha256"],now))
            self.db.commit()
        except sqlite3.IntegrityError as exc:
            self.db.rollback()
            raise RemoteReleaseError("Plan action already processed") from exc
        except Exception:
            self.db.rollback()
            raise
        try:
            # Both callbacks are trusted local adapter code, never request
            # supplied. Authority must check provenance and maintenance first.
            if authorize(request) is not True:
                raise RemoteReleaseError("Independent source or local maintenance authorization absent")
            result=execute(request)
            expected="verified" if request["action"]=="apply" else "rolled_back"
            if not isinstance(result,dict) or result.get("state")!=expected:
                raise RemoteReleaseError("Local executor returned unverified result")
            state,code=expected,"ok"
            if self.host=="ubuntu-org" and result.get("reboot_required") is True:
                code="ok_reboot_required"
        except Exception:
            state,code="failed","local_release_refused_or_failed"
        self.db.execute("""UPDATE releases SET state=?,updated_at=?,result_code=?
                       WHERE id=? AND host=? AND state='running'""",
                       (state,int(time.time()) if now is None else now,code,request["id"],self.host))
        return self.receipt(request["id"])
