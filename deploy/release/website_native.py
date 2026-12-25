"""Fixed Ubuntu native website adapter. Never takes a URL, shell or file path
from a request. Source, approvals and actual service health are independent.
"""
import hashlib
import grp
import os
from pathlib import Path
import pwd
import shutil
import stat
import subprocess
import tempfile
import time

from source_authority import ACCOUNT, AUTHORITY, MAX_AGE, REPOSITORY, BRANCH, read_private
from source_health import RECEIPT, verify as verify_health
from source_bundles import BundleError, digest as group_digest, HEX40, HEX64
from site_transaction import capture, directory_fd, require_clear_recovery
from website_adapter import Runtime, LOCATIONS, RECOVERY, execute
from cms_session_store import require_scope, rotate

DB_DIR=Path("/home/sirusweb/web/sirussofts.com/private/sirus-cms/data")
DB_BACKUPS=Path("/var/lib/sirussofts/source-db-backups")
MAX_DB=512*1024*1024
ASSET={"CMS:website":"assets/live.js","AI:frontend":"manual.js"}


def checked(command, *, data=None, timeout=30, label='fixed check'):
    result=subprocess.run(command,input=data,stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL,timeout=timeout,check=False)
    if result.returncode!=0:
        raise BundleError("Fixed website release check failed: "+label)


def snapshot_database(request_id, queue, *, web_uid, root=DB_BACKUPS, db_dir=DB_DIR):
    """Copy only the bounded, owner-created SQLite snapshot to root storage."""
    if not isinstance(request_id,str) or len(request_id)!=32 or any(c not in "0123456789abcdef" for c in request_id):
        raise BundleError("Invalid database snapshot identifier")
    if not root.exists():
        root.mkdir(mode=0o700)
    info=root.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.geteuid()
            or stat.S_IMODE(info.st_mode)!=0o700):
        raise BundleError("Unsafe root-owned database backup path")
    receipt=queue("backup",request_id=request_id)
    source=db_dir/(".release-db-"+request_id+".sqlite3")
    target=root/(request_id+".sqlite3")
    pending=root/(request_id+".sqlite3.partial")
    if target.exists() or target.is_symlink():
        raise BundleError("Existing database recovery requires operator review")
    fd=os.open(source,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        with os.fdopen(fd,"rb") as stream:
            info=os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid!=web_uid
                    or info.st_nlink!=1 or stat.S_IMODE(info.st_mode)!=0o600
                    or not 0<info.st_size<=MAX_DB or receipt.get("bytes")!=info.st_size):
                raise BundleError("Invalid site-owner SQLite snapshot")
            if shutil.disk_usage(root).free<info.st_size+64*1024*1024:
                raise BundleError("Insufficient space for database recovery")
            h=hashlib.sha256()
            with pending.open("xb") as out:
                os.fchmod(out.fileno(),0o600)
                remaining=info.st_size
                while remaining:
                    block=stream.read(min(65536,remaining))
                    if not block:
                        raise BundleError("SQLite snapshot ended early")
                    out.write(block);h.update(block);remaining-=len(block)
                if stream.read(1) or h.hexdigest()!=receipt.get("sha256"):
                    raise BundleError("SQLite snapshot digest mismatch")
                out.flush();os.fsync(out.fileno())
    except Exception:
        # Never claim or use a partial recovery file; keep the original
        # website-owner snapshot for the operator. No live DB restoration.
        raise
    os.rename(pending,target)
    queue("cleanup-backup",request_id=request_id)
    return target


def health_summary(group,receipt,wanted):
    routes=receipt.get("routes",{}) if isinstance(receipt,dict) else {}
    if not isinstance(routes,dict):routes={}
    names=("cms_home","cms_asset","cms_admin") if group=="CMS:website" else ("ai_health","ai_asset")
    fields=[]
    for name in names:
        row=routes.get(name,{})
        if not isinstance(row,dict):row={}
        status=row.get("status")
        fields.append(name+"="+str(status if type(status) is int and 0<=status<=599 else 0))
        for flag in ("expected_brand","protected","expected_service"):
            if flag in row:fields.append(flag+"="+str(row[flag] is True))
        if name.endswith("_asset"):
            sha=row.get("sha256")
            fields.append("asset_match="+str(isinstance(sha,str) and HEX64.fullmatch(sha) is not None and sha==wanted))
    return " ".join(fields)


def bounded_health(group,wanted,probe,*,pause=time.sleep):
    """Only retry a live, protected CMS serving stale asset bytes.
    An unprotected admin route is an immediate failure, not a grace period.
    """
    receipt={}
    for delay in (0,2,4,8,16,30):
        if delay:pause(delay)
        good,receipt=probe()
        if good:return True
        routes=receipt.get("routes",{}) if isinstance(receipt,dict) else {}
        home=routes.get("cms_home",{})
        admin=routes.get("cms_admin",{})
        asset=routes.get("cms_asset",{})
        if (group!="CMS:website" or home.get("expected_brand") is not True
                or admin.get("protected") is not True or asset.get("status")!=200
                or asset.get("sha256")==wanted):
            break
    print("FAIL independent release health: "+health_summary(group,receipt,wanted),flush=True)
    return False


def validate_root(info,uid,allowed):
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid!=uid
            or info.st_gid not in allowed or info.st_mode&0o022):
        raise BundleError("Installed website location ownership or mode differs")


def runtime_for(group,request,queue):
    if os.geteuid()!=0 or group not in LOCATIONS:
        raise BundleError("Website updater requires local root controller")
    web=pwd.getpwnam("sirusweb")
    root=LOCATIONS[group]
    info=root.lstat()
    uid,gid=(web.pw_uid,web.pw_gid) if group=="CMS:website" else (0,0)
    # Hestia's public_html is site-owner:www-data (751); managed app
    # entries remain site-owner:primary group. Never chown the web root.
    allowed={gid}
    if group=="CMS:website":
        try:allowed.add(grp.getgrnam("www-data").gr_gid)
        except KeyError:pass
    validate_root(info,uid,allowed)
    if group=="CMS:website":
        require_scope(web.pw_uid,web.pw_gid)
    # Require real interpreter syntax checks rather than silently skipping.
    commands={".php":("/usr/bin/php8.3","-n","-l"),
              ".js":("/usr/bin/node","--check","-"),
              ".sh":("/bin/bash","-n")}
    first=True
    staged=None

    def lint(stage):
        nonlocal staged
        staged=stage
        for file in sorted(stage.rglob("*")):
            command=commands.get(file.suffix)
            if not file.is_file() or command is None:
                continue
            if not Path(command[0]).is_file():
                raise BundleError("Required website syntax checker unavailable")
            checked(["/usr/sbin/runuser","-u","sirusweb","--",*command],
                    data=file.read_bytes())

    def prepare():
        if group=="CMS:website" and request["action"]=="apply":
            snapshot=snapshot_database(request["id"],queue,web_uid=web.pw_uid)
            if staged is None:
                raise BundleError("Missing website syntax-checked staging")
            # Test the actual candidate migration against a disposable copy of
            # the private snapshot, under the existing site's unprivileged user.
            # Never run a downloaded PHP program as root or touch the real DB.
            with tempfile.TemporaryDirectory(prefix="sirus-migrate-") as name:
                base=Path(name);base.chmod(0o711)
                site=base/"site";shutil.copytree(staged,site);site.chmod(0o755)
                private=base/"private";private.mkdir(mode=0o700);os.chown(private,uid,gid)
                data=private/"data";data.mkdir(mode=0o700);os.chown(data,uid,gid)
                clone=data/"cms.sqlite3";shutil.copyfile(snapshot,clone)
                clone.chmod(0o600);os.chown(clone,uid,gid)
                checked(["/usr/sbin/runuser","-u","sirusweb","--","/usr/bin/env","-i",
                         "PATH=/usr/bin:/bin","SIRUS_CMS_PRIVATE_ROOT="+str(private),
                         "/usr/bin/php8.3",str(site/"bin/migrate-schema.php")],
                         timeout=120,label="isolated CMS schema migration")

    def activate():
        nonlocal first
        if group=="CMS:website":
            migrate=first and request["action"]=="apply"
            first=False
            if migrate:
                checked(["/usr/sbin/runuser","-u","sirusweb","--","/usr/bin/php8.3",
                         str(CMS_MIGRATOR)],timeout=120,label="CMS schema migration")
            # PHP session data survives a reload. Rotate only the independently
            # enrolled CMS pool store, including on source rollback.
            rotate(web.pw_uid,web.pw_gid)
            checked(["/usr/bin/systemctl","reload","php8.3-fpm.service"],timeout=30,label="PHP-FPM reload")
        # The AI gateway reads static files on demand. No inference or gateway
        # restart is required for this frontend-only dependency group.

    def health():
        fd=directory_fd(root)
        try:
            entries,_=capture(group,fd)
        finally:
            os.close(fd)
        wanted=next((e.sha256 for e in entries if e.path==ASSET[group]),None)
        if wanted is None:
            return False
        trusted_uid=pwd.getpwnam(ACCOUNT).pw_uid
        def probe():
            try:
                prior=read_private(RECEIPT,trusted_uid,65536).get("probe_id")
            except (OSError,ValueError,RuntimeError):
                prior=None
            start=int(time.time())
            checked(["/usr/bin/systemctl","start","sirus-release-health.service"],timeout=45)
            latest=read_private(RECEIPT,trusted_uid,65536)
            return verify_health(group,latest,wanted,previous_id=prior,started_at=start),latest
        return bounded_health(group,wanted,probe)

    return Runtime(root,RECOVERY,uid,gid,lint,activate,health,prepare)


CMS_MIGRATOR=LOCATIONS["CMS:website"]/"bin/migrate-schema.php"


def execute_native(request,plan,*,queue):
    return execute(request,plan,runtime_for=lambda group:runtime_for(group,request,queue))


def group_inventory(*,now=None):
    """Produce root-observed group fingerprints; never let a request choose paths."""
    now=int(time.time()) if now is None else int(now)
    trusted_uid=pwd.getpwnam(ACCOUNT).pw_uid
    authority=read_private(AUTHORITY,trusted_uid,65536)
    if (authority.get("repository")!=REPOSITORY or authority.get("branch")!=BRANCH
            or not isinstance(authority.get("commit"),str) or not HEX40.fullmatch(authority["commit"])
            or type(authority.get("checked_at")) is not int
            or not 0<=now-authority["checked_at"]<=MAX_AGE
            or not isinstance(authority.get("groups"),dict)):
        raise BundleError("Fresh independent website source inventory unavailable")
    rows=[]
    for group,root in LOCATIONS.items():
        target=authority["groups"].get(group)
        if not isinstance(target,str) or not HEX64.fullmatch(target):
            continue
        try:
            if group=="CMS:website":
                web=pwd.getpwnam("sirusweb")
                require_scope(web.pw_uid,web.pw_gid)
            require_clear_recovery(group,RECOVERY)
            fd=directory_fd(root)
            try:
                entries,_=capture(group,fd)
            finally:
                os.close(fd)
            baseline=group_digest(group,entries,complete=False)
        except (BundleError,OSError,ValueError):
            continue
        rows.append({"group":group,"commit":authority["commit"],
                     "target_sha256":target,"baseline_sha256":baseline,
                     "checked_at":now})
    return rows
