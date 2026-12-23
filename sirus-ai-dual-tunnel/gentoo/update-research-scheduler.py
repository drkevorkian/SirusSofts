#!/usr/bin/env python3
"""Update only the reviewed Gen Two research controller module.

Explicit operator run; preserve GPU worker, router, existing relay state and source data.
"""
import argparse
import contextlib
import hashlib
import json
import os
import pwd
from pathlib import Path
import shlex
import sqlite3
import stat
import subprocess
import tempfile
import time
import urllib.request

URL = ("https://raw.githubusercontent.com/drkevorkian/SirusSofts/"
       "a60c0fdec67457d9e620aefca555575127a293bc/"
       "sirus-ai-dual-tunnel/gentoo/continuous_research.py")
BEFORE = "dcda783bbf4b4e9e9920588d550a2a77493ef1b1f9ad818a697132ef466421c0"
AFTER = "ab8c1f10ab76585cd6550def7ddf7ed698c7621276ad50006be8fd75b594e0c3"
SERVICE = "sirus-ai-input"
RELAY = "sirus-ai-research-tunnel"
DB = Path("/var/lib/sirus-ai-dual/input.sqlite3")
INIT = Path("/etc/init.d") / SERVICE
MAX_SOURCE = 256 * 1024

class Stop(RuntimeError):
    pass

def digest(data):
    return hashlib.sha256(data).hexdigest()

def trusted(path):
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise Stop("Unexpected source location or symlink.")
    for parent in [*reversed(path.parents), path]:
        st = parent.lstat()
        if st.st_uid != 0 or st.st_mode & 0o002 or (st.st_mode & 0o020 and st.st_gid != 0):
            raise Stop("Unexpected ownership or write permissions.")
    if not stat.S_ISREG(path.lstat().st_mode):
        raise Stop("Expected a regular source file.")
    return path

def installed_module():
    service = trusted(INIT).read_text()
    lines = [ln for ln in service.splitlines() if ln.startswith("command_args=")]
    if len(lines) != 1:
        raise Stop("Unexpected input service launcher.")
    value = shlex.split(lines[0].split("=", 1)[1])
    if len(value) != 1:
        raise Stop("Unexpected input service arguments.")
    args = shlex.split(value[0])
    scripts = [Path(a) for a in args if a.endswith("/input_server.py")]
    if len(scripts) != 1 or not scripts[0].is_relative_to("/opt/sirus-ai-dual"):
        raise Stop("Unexpected input server path.")
    if args.count("--db") != 1 or args[args.index("--db")+1] != str(DB):
        raise Stop("Unexpected research database.")
    trusted(scripts[0])
    return trusted(scripts[0].with_name("continuous_research.py"))

def fetch():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(URL, timeout=30) as r:
        if r.geturl() != URL:
            raise Stop("Unexpected module download location.")
        raw = r.read(MAX_SOURCE + 1)
    if len(raw) > MAX_SOURCE or digest(raw) != AFTER:
        raise Stop("Module download checksum mismatch.")
    compile(raw, "continuous_research.py", "exec")
    return raw

@contextlib.contextmanager
def connection(path):
    if path.resolve(strict=True) != path or not stat.S_ISREG(path.lstat().st_mode):
        raise Stop("Unexpected SQLite database.")
    # SQLite may create WAL/SHM sidecars. Use the running service UID, not
    # root, so a stop/restart never leaves root-owned database files.
    previous_uid, previous_gid = os.geteuid(), os.getegid()
    if path == DB:
        account = pwd.getpwnam("sirusai")
        if previous_uid != 0 or path.stat().st_uid != account.pw_uid:
            raise Stop("Unexpected research database owner.")
        os.setegid(account.pw_gid)
        os.seteuid(account.pw_uid)
    try:
        db = sqlite3.connect(str(path), timeout=10)
        try:
            db.execute("PRAGMA busy_timeout=10000")
            with db:
                yield db
        finally:
            db.close()
    finally:
        if path == DB:
            os.seteuid(previous_uid)
            os.setegid(previous_gid)


def pause(db_path):
    with connection(db_path) as db:
        db.execute("BEGIN IMMEDIATE")
        mode, updated = db.execute("SELECT mode,updated FROM cr_config WHERE id=1").fetchone()
        if mode not in ("running","paused","disabled","stopped"):
            raise Stop("Unexpected research mode.")
        if mode != "running":
            return mode, updated
        stamp = time.time()
        db.execute("UPDATE cr_config SET mode='paused',updated=? WHERE id=1",(stamp,))
        return mode, stamp

def restore(db_path, original, stamp, *, scan=False):
    if original != "running":
        return
    with connection(db_path) as db:
        db.execute("BEGIN IMMEDIATE")
        changed = db.execute("""UPDATE cr_config SET mode='running',updated=?,
                                  scan_requested=CASE WHEN ? THEN 1 ELSE scan_requested END
                                  WHERE id=1 AND mode='paused' AND updated=?""",
                             (time.time(),int(scan),stamp)).rowcount
        if changed != 1:
            raise Stop("Research mode changed independently; no automatic resume.")

def drained(db_path):
    with connection(db_path) as db:
        active = db.execute("SELECT 1 FROM cr_jobs WHERE state='leased' AND lease_until>? LIMIT 1",
                            (time.time(),)).fetchone()
        chat = db.execute("SELECT 1 FROM jobs WHERE state IN ('queued','running') LIMIT 1").fetchone()
        manual = db.execute("SELECT 1 FROM research_jobs WHERE state IN ('queued','running') LIMIT 1").fetchone()
        return active is None and chat is None and manual is None

def service(action, name=SERVICE):
    result = subprocess.run(["rc-service",name,action],check=False,timeout=60,
                            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    return result.returncode == 0

def healthy():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open("http://127.0.0.1:18082/healthz",timeout=3) as f:
            if f.status != 200: return False
            raw = f.read(32769)
        if len(raw)>32768: return False
        data=json.loads(raw)
        return data.get("status")=="ok" and data.get("ready") is True
    except (OSError,ValueError):
        return False

def replace(path, data, previous_stat):
    fd, name = tempfile.mkstemp(prefix=".research-stage-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as out:
            os.fchown(out.fileno(),previous_stat.st_uid,previous_stat.st_gid)
            os.fchmod(out.fileno(),stat.S_IMODE(previous_stat.st_mode))
            out.write(data);out.flush();os.fsync(out.fileno())
        os.replace(name,path)
        parent=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try: os.fsync(parent)
        finally: os.close(parent)
    finally:
        if os.path.exists(name): os.unlink(name)

def wait_healthy():
    for _ in range(30):
        if service("status") and healthy():
            return True
        time.sleep(1)
    return False

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install",action="store_true",required=True)
    parser.parse_args()
    if os.geteuid()!=0:
        raise Stop("Run as administrator on Gen Two.")
    module=installed_module()
    before=module.read_bytes()
    if digest(before)==AFTER:
        print("PASS: reviewed scheduler module already installed; no restart.")
        return
    if digest(before)!=BEFORE:
        print("Installed module SHA256:",digest(before))
        raise Stop("Installed module is not the reviewed preimage; no changes made.")
    candidate=fetch()
    if not service("status") or not service("status","sirus-ai-nvidia") or not healthy():
        raise Stop("Existing input/NVIDIA health not verified; no changes made.")
    relay_was_running=service("status",RELAY)
    original,stamp=pause(DB)
    backup=None; stopped=False; swapped=False; succeeded=False
    restart_attempted=False
    try:
        print("Waiting for active research and chat work to drain...",flush=True)
        deadline=time.monotonic()+240
        while not drained(DB):
            if time.monotonic()>=deadline:
                raise Stop("Existing work did not drain; no module changes.")
            time.sleep(1)
        if digest(module.read_bytes())!=BEFORE:
            raise Stop("Installed source changed during preflight.")
        backup=Path(tempfile.mkdtemp(prefix="sirus-research-update-",dir="/root"))
        (backup/module.name).write_bytes(before)
        st=module.stat()
        print("Source recovery backup:",backup,flush=True)
        restart_attempted=True
        if not service("stop"):
            stopped=not service("status")
            raise Stop("Could not stop input service.")
        stopped=True
        # Recheck after stop; a newly queued request can be retained safely.
        if not drained(DB):
            raise Stop("Work appeared during stop; original module retained.")
        replace(module,candidate,st)
        swapped=True
        if digest(module.read_bytes())!=AFTER or not service("start") or not wait_healthy():
            raise Stop("Updated module startup was not verified.")
        stopped=False
        succeeded=True
    finally:
        if not succeeded and swapped:
            service("stop")
            replace(module,before,st)
            stopped=True
        if not succeeded and stopped:
            service("start")
            if not wait_healthy():
                print("STOP: previous input service recovery needs operator review.")
        try:
            restore(DB,original,stamp,scan=succeeded)
        finally:
            # OpenRC may stop its dependent reverse SSH relay when the input
            # service is stopped. Restore only the exact previously active
            # service, including after rollback; never start a disabled relay.
            if restart_attempted and relay_was_running:
                if not service("status",RELAY):
                    if not service("status") or not healthy():
                        raise Stop("Input health unverified; prior research relay needs operator review.")
                    if not service("start",RELAY) or not service("status",RELAY):
                        raise Stop("Prior research relay failed to restart; check its OpenRC status.")
                print("PASS: prior private research relay service running; website reachability not tested.")
    print("PASS: updated research scheduler; input health verified; NVIDIA worker untouched.")
    if original=="running":
        print("PASS: prior research running mode restored; inventory retry requested.")

if __name__=="__main__":
    try:
        main()
    except (Stop,OSError,ValueError,sqlite3.Error,subprocess.SubprocessError,KeyboardInterrupt) as exc:
        print("STOP:",str(exc) if isinstance(exc,Stop) else type(exc).__name__)
        raise SystemExit(2)
