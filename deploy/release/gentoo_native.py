"""Gen Two local updater adapters, using the actual root-owned OpenRC launcher.

No GPU changes, model download, tunnel reconfiguration, index rebuild, arbitrary
shell or database replacement. An explicitly approved runtime update drains
research/chat before the input service is stopped; preserves its prior mode.
"""
from __future__ import annotations
import contextlib
import hashlib
import json
import os
from pathlib import Path
import pwd
import shlex
import sqlite3
import stat
import subprocess
import tempfile
import time
from urllib.request import ProxyHandler,build_opener

from source_authority import AUTHORITY,ACCOUNT,MAX_AGE,read_private,load_bundle,load_component
from source_bundles import digest as group_digest
from source_executor import ALLOWED,Release,ReleaseError,apply,rollback,release_from_backup,check_host
from site_transaction import capture,directory_fd,apply_group,rollback_group,require_clear_recovery

SERVICE="sirus-ai-input"
RELAY="sirus-ai-research-tunnel"
DB=Path("/var/lib/sirus-ai-dual/input.sqlite3")
INIT=Path("/etc/init.d")/SERVICE
RECOVERY=Path("/var/lib/sirussofts/source-releases")
SCOPE={"gentoo-node/client.py","gentoo-node/dashboard.py","JARVIS:runtime"}


def trusted(path:Path,*,regular=True):
    if not path.is_absolute() or path.resolve(strict=True)!=path:
        raise ReleaseError("Unexpected linked Gentoo runtime path")
    for parent in [*reversed(path.parents),path]:
        st=parent.lstat()
        if st.st_uid!=0 or st.st_mode&0o002 or st.st_mode&0o020 and st.st_gid!=0:
            raise ReleaseError("Runtime source ownership or permissions differ")
    if regular and not stat.S_ISREG(path.lstat().st_mode):
        raise ReleaseError("Expected a regular source file")
    return path


def runtime_root(init=INIT,*,expected_db=DB):
    text=trusted(init).read_text()
    lines=[line for line in text.splitlines() if line.startswith("command_args=")]
    if len(lines)!=1:raise ReleaseError("Unexpected input service launcher")
    value=shlex.split(lines[0].split("=",1)[1])
    if len(value)!=1:raise ReleaseError("Unexpected input service arguments")
    args=shlex.split(value[0])
    scripts=[Path(arg) for arg in args if arg.endswith("/input_server.py")]
    if (len(scripts)!=1 or not scripts[0].is_relative_to("/opt/sirus-ai-dual")
            or args.count("--db")!=1 or args[-1]=="--db"
            or args[args.index("--db")+1]!=str(expected_db)):
        raise ReleaseError("Unexpected input service runtime or database")
    return trusted(scripts[0]).parent


@contextlib.contextmanager
def connection(path=DB):
    if path.resolve(strict=True)!=path or not stat.S_ISREG(path.lstat().st_mode):
        raise ReleaseError("Unexpected research database")
    user=pwd.getpwnam("sirusai")
    uid,gid=os.geteuid(),os.getegid()
    if uid!=0 or path.stat().st_uid!=user.pw_uid:
        raise ReleaseError("Unexpected research database owner")
    os.setegid(user.pw_gid); os.seteuid(user.pw_uid)
    try:
        db=sqlite3.connect(str(path),timeout=10)
        try:
            db.execute("PRAGMA busy_timeout=10000")
            with db:yield db
        finally:db.close()
    finally:
        os.seteuid(uid);os.setegid(gid)


def pause():
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        mode,stamp=db.execute("SELECT mode,updated FROM cr_config WHERE id=1").fetchone()
        if mode not in ("running","paused","disabled","stopped"):
            raise ReleaseError("Unexpected research mode")
        if mode=="running":
            stamp=time.time()
            db.execute("UPDATE cr_config SET mode='paused',updated=? WHERE id=1",(stamp,))
        return mode,stamp


def restore(original,stamp):
    if original!="running":return
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        count=db.execute("""UPDATE cr_config SET mode='running',updated=?
                         WHERE id=1 AND mode='paused' AND updated=?""",
                         (time.time(),stamp)).rowcount
        if count!=1:raise ReleaseError("Research mode independently changed; no automatic resume")


def drained():
    with connection() as db:
        active=db.execute("SELECT 1 FROM cr_jobs WHERE state='leased' AND lease_until>? LIMIT 1",(time.time(),)).fetchone()
        chat=db.execute("SELECT 1 FROM jobs WHERE state IN ('queued','running') LIMIT 1").fetchone()
        manual=db.execute("SELECT 1 FROM research_jobs WHERE state IN ('queued','running') LIMIT 1").fetchone()
        return not (active or chat or manual)


def service(action,name=SERVICE):
    return subprocess.run(["/sbin/rc-service",name,action],timeout=60,check=False,
                          stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0


def healthy():
    try:
        with build_opener(ProxyHandler({})).open("http://127.0.0.1:18082/healthz",timeout=3) as response:
            raw=response.read(32769)
            data=json.loads(raw)
            return response.status==200 and len(raw)<=32768 and data.get("status")=="ok" and data.get("ready") is True
    except (OSError,ValueError,AttributeError):
        return False


def wait_healthy():
    for _ in range(30):
        if service("status") and healthy():return True
        time.sleep(1)
    return False


class Maintenance:
    """Lifecycle adapter. Restores original research mode only on healthy code."""
    def __init__(self):
        self.original=None;self.stamp=None;self.relay=False;self.prepared=False
    def prepare(self):
        if not service("status") or not healthy():
            raise ReleaseError("Input service health is not verified")
        self.relay=service("status",RELAY)
        self.original,self.stamp=pause()
        deadline=time.monotonic()+240
        while not drained():
            if time.monotonic()>=deadline:raise ReleaseError("Research/chat did not drain")
            time.sleep(1)
        if not service("stop"):raise ReleaseError("Unable to stop input service")
        self.prepared=True
        if not drained():raise ReleaseError("Work appeared during input stop")
    def activate(self):
        if not service("start") or not wait_healthy():
            raise ReleaseError("Input service startup health failed")
        if self.relay and not service("status",RELAY):
            if not service("start",RELAY) or not service("status",RELAY):
                raise ReleaseError("Previously active research relay failed startup")
    def before_restore(self):
        if service("status") and not service("stop"):
            raise ReleaseError("Unable to stop unverified input before rollback")
    def finish(self,*,safe=True):
        if self.original is None:return
        if not safe:
            raise ReleaseError("Runtime recovery requires operator review; research remains paused")
        if not service("status") or not healthy():
            self.activate()
        restore(self.original,self.stamp)


def inventory(now=None):
    check_host("gentoo-home")
    now=int(time.time()) if now is None else int(now)
    uid=pwd.getpwnam(ACCOUNT).pw_uid
    manifest=read_private(AUTHORITY,uid,65536)
    if type(manifest.get("checked_at")) is not int or not 0<=now-manifest["checked_at"]<=MAX_AGE:
        return []
    rows=[]
    for name in sorted(SCOPE):
        try:
            if name=="JARVIS:runtime":
                require_clear_recovery(name,RECOVERY)
                target=manifest["groups"][name]
                fd=directory_fd(runtime_root())
                try:entries,_=capture(name,fd)
                finally:os.close(fd)
                baseline=group_digest(name,entries,complete=False)
            else:
                target=manifest["files"][name]
                dest=trusted(Path(ALLOWED["gentoo-home"][name][0]))
                baseline=hashlib.sha256(dest.read_bytes()).hexdigest()
            rows.append({"component":name,"commit":manifest["commit"],
                         "target_sha256":target,"baseline_sha256":baseline})
        except (OSError,KeyError,RuntimeError,ValueError):
            continue
    return rows


def authorize(request):
    check_host("gentoo-home")
    if request["host"]!="gentoo-home" or request["component"] not in SCOPE:return False
    if request["action"]=="rollback":return True # executor verifies exact root recovery journal
    return any(row["component"]==request["component"] and row["commit"]==request["commit"]
               and row["target_sha256"]==request["target_sha256"]
               and row["baseline_sha256"]==request["baseline_sha256"] for row in inventory())


def lint_runtime(stage):
    for path in stage.glob("*.py"):
        compile(path.read_bytes(),str(path),"exec",dont_inherit=True)


def execute(request):
    if not authorize(request):raise ReleaseError("Independent local release verification failed")
    name=request["component"]; ident=request["plan_id"]
    if name=="JARVIS:runtime":
        life=Maintenance()
        safe=True
        try:
            if request["action"]=="apply":
                entries,contents=load_bundle(name,request["commit"],request["target_sha256"])
                result=apply_group(name,ident,request["commit"],runtime_root(),RECOVERY,
                                   request["baseline_sha256"],request["target_sha256"],entries,contents,
                                   uid=0,gid=0,lint=lint_runtime,prepare=life.prepare,
                                   activate=life.activate,health=healthy,before_restore=life.before_restore)
            else:
                result=rollback_group(name,ident,request["id"],runtime_root(),RECOVERY,
                       uid=0,gid=0,lint=lint_runtime,prepare=life.prepare,
                       activate=life.activate,health=healthy,before_restore=life.before_restore)
            return result
        except Exception:
            journal=RECOVERY/(ident if request["action"]=="apply" else request["id"])/"journal.json"
            if journal.is_file():
                try:safe=json.loads(journal.read_text()).get("state") in ("rolled_back","verified")
                except (ValueError,OSError):safe=False
            raise
        finally:life.finish(safe=safe)
    if request["action"]=="rollback":
        release=release_from_backup("gentoo-home",ident)
        if (release.path!=name or release.commit!=request["commit"] or
                release.target_sha!=request["target_sha256"] or release.baseline_sha!=request["baseline_sha256"]):
            raise ReleaseError("Remote rollback differs from local recovery journal")
        return rollback(release)
    raw=load_component(name,request["commit"],request["target_sha256"])
    destination,restart,health=ALLOWED["gentoo-home"][name]
    dest=trusted(Path(destination))
    with tempfile.TemporaryDirectory(prefix="source-stage-",dir=RECOVERY) as temp:
        stage=Path(temp)/"component.py"
        stage.write_bytes(raw)
        os.chmod(stage,0o600)
        release=Release(ident,"gentoo-home",name,request["commit"],request["target_sha256"],
                        request["baseline_sha256"],stage,dest,restart,health)
        return apply(release)
