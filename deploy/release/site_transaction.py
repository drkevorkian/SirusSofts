"""Transactional deployment of independently verified website dependency groups.

No shell, database writes, URL selection or root execution of downloaded code.
The caller supplies a fixed host destination and explicit expected baseline,
trusted release manifest, lint/health adapters, and a private same-filesystem
recovery directory. Existing unmanaged top-level paths are excluded from swaps.
"""
from __future__ import annotations
import errno
import hashlib
import secrets
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

from source_bundles import BundleError, CMS_ROOTS, JARVIS_REQUIRED, Entry, HEX40, HEX64, MAX_BYTES, MAX_COUNT, MAX_FILE, allowed, digest, validate

ID = re.compile(r"[0-9a-f]{32}")


def directory_fd(path):
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


def capture(group: str, root_fd: int):
    """Read bounded code via directory descriptors; never follow symlinks."""
    entries, contents = [], {}
    total = 0

    def walk(fd, prefix=""):
        nonlocal total
        for name in sorted(os.listdir(fd)):
            if prefix == "" and group == "CMS:website" and name not in CMS_ROOTS:
                continue
            if prefix == "" and group == "JARVIS:runtime" and name not in JARVIS_REQUIRED:
                continue
            rel = prefix + name
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                if group != "CMS:website" or rel.split("/")[0] not in ("app","assets","bin"):
                    raise BundleError("Unexpected managed directory")
                # Reject empty/overdepth subtrees and hidden components via file path checks.
                if len(rel.split("/")) > 5 or any(x.startswith(".") for x in rel.split("/")):
                    raise BundleError("Unsafe installed directory")
                child = os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
                try:
                    walk(child,rel+"/")
                finally:
                    os.close(child)
                continue
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or not allowed(group,rel) or len(entries) >= MAX_COUNT
                    or not 0 < info.st_size <= MAX_FILE):
                raise BundleError("Unsafe installed code entry")
            f = os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
            with os.fdopen(f,"rb") as stream:
                actual=os.fstat(stream.fileno())
                if (not stat.S_ISREG(actual.st_mode) or actual.st_nlink != 1
                        or (actual.st_dev,actual.st_ino)!=(info.st_dev,info.st_ino)):
                    raise BundleError("Installed code changed while opening")
                raw=stream.read(MAX_FILE+1)
                if len(raw)!=actual.st_size or len(raw)>MAX_FILE:
                    raise BundleError("Installed code size changed")
            total += len(raw)
            if total > MAX_BYTES:
                raise BundleError("Installed group exceeds byte budget")
            entries.append(Entry(rel,len(raw),hashlib.sha256(raw).hexdigest(),
                                 bool(actual.st_mode & 0o111)))
            contents[rel]=raw
    walk(root_fd)
    validate(group,entries,complete=False)
    return entries,contents


def write_image(path: Path, group: str, entries: list[Entry], contents: dict[str,bytes],
                *, uid: int, gid: int, complete=True):
    entries=validate(group,entries,complete=complete)
    if set(contents)!={e.path for e in entries}:
        raise BundleError("Unexpected or missing staged source bytes")
    path.mkdir(mode=0o700)
    for e in entries:
        raw=contents[e.path]
        if (not isinstance(raw,bytes) or len(raw)!=e.size
                or hashlib.sha256(raw).hexdigest()!=e.sha256):
            raise BundleError("Staged source digest mismatch")
        target=path/e.path
        target.parent.mkdir(mode=0o755,parents=True,exist_ok=True)
        with target.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(target,0o755 if e.executable else 0o644)
        os.chown(target,uid,gid)
    for target in sorted(path.rglob("*"),key=lambda p:len(p.parts),reverse=True):
        if target.is_dir():
            os.chmod(target,0o755)
            os.chown(target,uid,gid)
    # The top-level image directory itself stays private and owned by executor.


def record(path: Path, value):
    fd,name=tempfile.mkstemp(prefix=".journal-",dir=path.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as stream:
            json.dump(value,stream,separators=(",",":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name,path)
        pfd=directory_fd(path.parent)
        try:
            os.fsync(pfd)
        finally:
            os.close(pfd)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def roots(group, entries):
    return {e.path.split("/")[0] for e in entries}


def require_clear_recovery(group, recovery):
    """Never start another transaction over an interrupted managed group."""
    for run in recovery.iterdir():
        if not ID.fullmatch(run.name):
            continue
        journal=run/"journal.json"
        if not journal.exists():
            continue  # no maintenance or rename can precede journal creation
        if run.is_symlink() or journal.is_symlink():
            raise BundleError("Unsafe recovery journal; inspect locally")
        info=journal.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid()
                or info.st_nlink!=1 or stat.S_IMODE(info.st_mode)!=0o600
                or not 0<info.st_size<=65536):
            raise BundleError("Unsafe recovery journal; inspect locally")
        try:
            state=json.loads(journal.read_bytes())
        except (OSError,ValueError):
            raise BundleError("Unreadable recovery journal; inspect locally") from None
        if not isinstance(state,dict):
            raise BundleError("Invalid recovery journal; inspect locally")
        if (state.get("group")==group and state.get("state") not in
                ("verified","rolled_back","preflight_failed")):
            raise BundleError("Interrupted group release requires local recovery: "+run.name)


def move_managed(group,name,src_fd,dst_fd):
    """Keep normal atomic renames. For flat AI assets only, safely bridge EXDEV
    between systemd read-write bind mounts; retain the durable move intent.
    """
    try:
        os.rename(name,name,src_dir_fd=src_fd,dst_dir_fd=dst_fd)
        return
    except OSError as exc:
        if exc.errno!=errno.EXDEV or group!="AI:frontend" or not allowed(group,name):
            raise
    info=os.stat(name,dir_fd=src_fd,follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or not 0<info.st_size<=MAX_FILE:
        raise BundleError("Unsafe cross-mount AI asset")
    src=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=src_fd)
    temp=".release-copy-"+secrets.token_hex(16)
    linked=False
    try:
        with os.fdopen(src,"rb") as stream:
            actual=os.fstat(stream.fileno())
            if (actual.st_dev,actual.st_ino,actual.st_size)!=(info.st_dev,info.st_ino,info.st_size):
                raise BundleError("Cross-mount source changed")
            raw=stream.read(MAX_FILE+1)
            if len(raw)!=info.st_size:raise BundleError("Cross-mount source size changed")
        dest=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=dst_fd)
        with os.fdopen(dest,"wb") as f:
            os.fchown(f.fileno(),info.st_uid,info.st_gid)
            os.fchmod(f.fileno(),stat.S_IMODE(info.st_mode))
            f.write(raw);f.flush();os.fsync(f.fileno())
        # No replacement of existing destination. The completed copy is
        # named atomically inside its own mount and synced before unlink.
        os.link(temp,name,src_dir_fd=dst_fd,dst_dir_fd=dst_fd,follow_symlinks=False)
        linked=True
        os.unlink(temp,dir_fd=dst_fd)
        os.fsync(dst_fd)
        current=os.stat(name,dir_fd=src_fd,follow_symlinks=False)
        if (current.st_dev,current.st_ino,current.st_size,current.st_mtime_ns,current.st_ctime_ns)!=(info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns):
            raise BundleError("Cross-mount source changed before removal")
        os.unlink(name,dir_fd=src_fd)
        # Caller records the completed move and syncs both directories.
    except BaseException:
        if linked:
            try:os.stat(name,dir_fd=src_fd,follow_symlinks=False)
            except FileNotFoundError:pass # preserve completed destination
            else:os.unlink(name,dir_fd=dst_fd)
        raise
    finally:
        try:os.unlink(temp,dir_fd=dst_fd)
        except FileNotFoundError:pass


def apply_group(group: str, ident: str, commit: str, root: Path, recovery: Path,
                baseline_sha: str, target_sha: str, entries: list[Entry],
                contents: dict[str,bytes], *, uid: int, gid: int, lint, activate, health,
                complete_target=True, prepare=lambda:None, before_restore=lambda:None):
    """Move complete managed root groups, verify and restore on failure.

    A local caller must hold the global release lock and verify the independent
    source authority before invoking this function. No untrusted request paths.
    """
    if (not isinstance(ident,str) or not ID.fullmatch(ident)
            or not isinstance(commit,str) or not HEX40.fullmatch(commit)
            or not isinstance(baseline_sha,str) or not HEX64.fullmatch(baseline_sha)
            or not isinstance(target_sha,str) or not HEX64.fullmatch(target_sha)):
        raise BundleError("Invalid release identifier")
    if digest(group,entries,complete=complete_target)!=target_sha or baseline_sha==target_sha:
        raise BundleError("Invalid or unchanged release digest")
    meta=recovery.lstat()
    if (not stat.S_ISDIR(meta.st_mode) or meta.st_uid!=os.geteuid()
            or stat.S_IMODE(meta.st_mode)!=0o700):
        raise BundleError("Recovery directory must be executor-owned and private")
    require_clear_recovery(group,recovery)
    current=directory_fd(root)
    try:
        if os.fstat(current).st_dev!=meta.st_dev:
            raise BundleError("Recovery and managed files require same filesystem")
        old,old_contents=capture(group,current)
        if digest(group,old,complete=False)!=baseline_sha:
            raise BundleError("Installed dependency group drifted")
        run=recovery/ident
        run.mkdir(mode=0o700)
        stage,backup,detached=(run/"stage",run/"baseline",run/"detached")
        # Independently reconstruct backup bytes; mutable original directories
        # moved into detached are never trusted as recovery images.
        write_image(backup,group,old,old_contents,uid=uid,gid=gid,complete=False)
        write_image(stage,group,entries,contents,uid=uid,gid=gid,complete=complete_target)
        detached.mkdir(mode=0o700)
        lint(stage)  # must be a fixed syntax-only unprivileged adapter
        state={"id":ident,"group":group,"commit":commit,
               "baseline_sha256":baseline_sha,"target_sha256":target_sha,
               "created_at":int(time.time()),"state":"preparing","moves":[],"intent":None}
        journal=run/"journal.json"
        record(journal,state)
        # A maintenance hook can stop a service. Its durable intent precedes
        # execution, so a hard lock cannot make the next plan silently proceed.
        try:
            prepare()
        except Exception as exc:
            # No managed file moves have begun. Keep snapshot and journal.
            fresh,_=capture(group,current)
            if digest(group,fresh,complete=False)==baseline_sha:
                state["state"]="preflight_failed";state["failed_phase"]="prepare";record(journal,state)
            raise BundleError("Website preflight failed before file swap"
                              +("; isolated CMS schema migration" if str(exc)=="Fixed website release check failed: isolated CMS schema migration" else "")) from exc
        fresh,_=capture(group,current)
        if digest(group,fresh,complete=False)!=baseline_sha:
            raise BundleError("Installed dependency group changed during staging")
        state["state"]="prepared";record(journal,state)
        old_roots,new_roots=roots(group,old),roots(group,entries)
        moved_old=[]; moved_new=[]
        sfd,dfd,bfd=directory_fd(stage),directory_fd(detached),directory_fd(backup)
        try:
            phase="managed-file-swap"
            try:
                for name in sorted(old_roots|new_roots):
                    if name in old_roots:
                        state["intent"]=["old",name];record(journal,state)
                        move_managed(group,name,current,dfd)
                        moved_old.append(name)
                        os.fsync(current);os.fsync(dfd)
                        state["moves"].append(["old",name]);state["intent"]=None;record(journal,state)
                    if name in new_roots:
                        state["intent"]=["new",name];record(journal,state)
                        move_managed(group,name,sfd,current)
                        moved_new.append(name)
                        os.fsync(sfd);os.fsync(current)
                        state["moves"].append(["new",name]);state["intent"]=None;record(journal,state)
                os.fsync(current)
                phase="installed-digest"
                installed,_=capture(group,current)
                if digest(group,installed,complete=complete_target)!=target_sha:
                    raise BundleError("Installed dependency-group digest mismatch")
                state["state"]="installed_unverified";record(journal,state)
                phase="activate"
                activate()
                phase="health"
                if health() is not True:
                    raise BundleError("Website health verification failed")
                state["state"]="verified";record(journal,state)
                return state
            except Exception as exc:
                state["state"]="rollback_required";state["failed_phase"]=phase
                # Only fixed, non-sensitive adapter labels can appear in UI/errors.
                detail=str(exc)
                if detail in ("Fixed website release check failed: CMS schema migration",
                              "Fixed website release check failed: PHP-FPM reload"):
                    state["failed_check"]=detail
                record(journal,state)
                try:
                    before_restore()
                    for name in reversed(moved_new):
                        state["intent"]=["restore-remove",name];record(journal,state)
                        move_managed(group,name,current,sfd)
                        os.fsync(current);os.fsync(sfd)
                        state["intent"]=None;record(journal,state)
                    for name in moved_old:
                        state["intent"]=["restore-baseline",name];record(journal,state)
                        move_managed(group,name,bfd,current)
                        os.fsync(bfd);os.fsync(current)
                        state["intent"]=None;record(journal,state)
                    os.fsync(current)
                    restored,_=capture(group,current)
                    if digest(group,restored,complete=False)!=baseline_sha:
                        raise BundleError("Restored baseline digest mismatch")
                    activate()
                    if health() is not True:
                        raise BundleError("Restored website health verification failed")
                    state["state"]="rolled_back"
                    # Exact baseline readback and health succeeded; no dangling
                    # move intent remains after fully verified rollback.
                    state["intent"]=None
                except Exception:
                    state["state"]="rollback_required"
                record(journal,state)
                raise BundleError("Website deployment failed during "+phase+": "+state["state"]
                                  +("; "+state["failed_check"] if "failed_check" in state else "")) from exc
        finally:
            for fd in (sfd,dfd,bfd):
                os.close(fd)
    finally:
        os.close(current)


def rollback_group(group: str, original_id: str, request_id: str, root: Path,
                   recovery: Path, *, uid: int, gid: int, lint, activate, health,
                   prepare=lambda:None,before_restore=lambda:None):
    """Restore exact preserved baseline as a new journaled transaction."""
    if not isinstance(original_id,str) or not ID.fullmatch(original_id):
        raise BundleError("Invalid original release identifier")
    original=recovery/original_id
    journal=original/"journal.json"
    info=journal.lstat()
    if (original.is_symlink() or not stat.S_ISREG(info.st_mode)
            or info.st_uid!=os.geteuid() or info.st_nlink!=1
            or stat.S_IMODE(info.st_mode)!=0o600 or not 0<info.st_size<=65536):
        raise BundleError("Untrusted recovery journal")
    state=json.loads(journal.read_bytes())
    if (not isinstance(state,dict) or state.get("id")!=original_id
            or state.get("group")!=group or state.get("state")!="verified"
            or not isinstance(state.get("commit"),str) or not HEX40.fullmatch(state["commit"])
            or not isinstance(state.get("baseline_sha256"),str) or not HEX64.fullmatch(state["baseline_sha256"])
            or not isinstance(state.get("target_sha256"),str) or not HEX64.fullmatch(state["target_sha256"])):
        raise BundleError("No verified release to restore")
    fd=directory_fd(original/"baseline")
    try:
        entries,contents=capture(group,fd)
    finally:
        os.close(fd)
    if digest(group,entries,complete=False)!=state["baseline_sha256"]:
        raise BundleError("Preserved website baseline differs from recovery journal")
    result=apply_group(group,request_id,state["commit"],root,recovery,
                       state["target_sha256"],state["baseline_sha256"],
                       entries,contents,uid=uid,gid=gid,lint=lint,
                       activate=activate,health=health,complete_target=False,prepare=prepare,before_restore=before_restore)
    state["state"]="rolled_back"
    state["rollback_request_id"]=request_id
    record(journal,state)
    return dict(result,state="rolled_back",restored_release=original_id)
