"""Root-observed Ubuntu-primary status only; never queues or approves releases."""
import hashlib
import json
import re
import subprocess
import tempfile
import os
from pathlib import Path
import stat
import time
from release_inventory import HEX40, HEX64, report
from remote_protocol import HOST_COMPONENTS, RemoteReleaseError, canonical

HOST = "ubuntu-primary"
GROUPS = frozenset(("CMS:website", "AI:frontend"))
FILES = HOST_COMPONENTS[HOST] - GROUPS


def installed_digest(path, *, owner=0, limit=2_000_000):
    """Read fixed installed bytes, not a path supplied by a status request."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner
                or info.st_nlink != 1 or info.st_mode & 0o022
                or not 0 < info.st_size <= limit):
            raise RemoteReleaseError("Unsafe installed source file")
        raw = stream.read(limit + 1)
        if len(raw) != info.st_size:
            raise RemoteReleaseError("Installed source changed during read")
        return hashlib.sha256(raw).hexdigest()


def project(authority, groups, *, now, max_age, destinations, digest,
            pending, recovery_clear, qualified, signer):
    """Only exact fixed, complete and contemporaneous evidence is signed."""
    if (not isinstance(authority, dict) or authority.get("repository") != "drkevorkian/SirusSofts"
            or authority.get("branch") != "main"
            or not isinstance(authority.get("commit"), str)
            or not HEX40.fullmatch(authority["commit"])
            or type(authority.get("checked_at")) is not int
            or not 0 <= now-authority["checked_at"] <= max_age
            or not isinstance(authority.get("groups"), dict)
            or not isinstance(authority.get("files"), dict)
            or set(destinations) != FILES
            or type(pending) is not int or pending < 0
            or type(recovery_clear) is not bool or type(qualified) is not bool
            or not isinstance(groups, list) or len(groups) != len(GROUPS)):
        raise RemoteReleaseError("Incomplete Ubuntu release authority")
    commit = authority["commit"]
    rows = []
    seen = set()
    for row in groups:
        if (not isinstance(row, dict) or set(row) != {"group","commit","target_sha256","baseline_sha256","checked_at"}
                or row["group"] not in GROUPS or row["group"] in seen
                or row["commit"] != commit or row["checked_at"] != now
                or row["target_sha256"] != authority["groups"].get(row["group"])):
            raise RemoteReleaseError("Group inventory differs from current source authority")
        seen.add(row["group"])
        rows.append({"component":row["group"], "commit":commit,
                     "baseline_sha256":row["baseline_sha256"], "target_sha256":row["target_sha256"]})
    for component in sorted(FILES):
        target = authority["files"].get(component)
        if not isinstance(target, str) or not HEX64.fullmatch(target):
            raise RemoteReleaseError("Missing fixed source authority")
        rows.append(dict(component=component,commit=commit,
                         baseline_sha256=digest(destinations[component]),target_sha256=target))
    state = "recovery_required" if not recovery_clear else "running" if pending else "idle"
    return report(HOST, rows, state, now=now, qualified=qualified, sign_bytes=signer)


def native_projection(*, signer, qualified=False, now=None):
    """Called only by a local root controller holding its existing release lock.

    The root-owned journal is independently checked here. Unqualified by
    default; no credential, transport, or release admission is created here.
    """
    from source_authority import AUTHORITY, ACCOUNT, MAX_AGE, MAX_MANIFEST, read_private
    from source_executor import ALLOWED, BACKUPS, check_host
    from ubuntu_controller import database_helper
    from website_native import group_inventory
    import pwd
    if os.geteuid() != 0:
        raise RemoteReleaseError("Local root observation required")
    check_host(HOST)
    now = int(time.time()) if now is None else now
    uid = pwd.getpwnam(ACCOUNT).pw_uid
    authority = read_private(AUTHORITY, uid, MAX_MANIFEST)
    groups = group_inventory(now=now)
    pending = database_helper("bootstrap-status").get("pending")
    # Check the full authority again after the native inventory read; never
    # mix two refreshes or sign a status on an unverified moving baseline.
    if read_private(AUTHORITY, uid, MAX_MANIFEST) != authority:
        raise RemoteReleaseError("Source changed during local observation")
    return project(authority, groups, now=now, max_age=MAX_AGE,
                   destinations={k:Path(v[0]) for k,v in ALLOWED[HOST].items()},
                   digest=installed_digest,pending=pending,
                   recovery_clear=clear_recovery(BACKUPS),qualified=qualified,signer=signer)


PRIVATE = Path("/var/lib/sirussofts/release-inventory")
ID = re.compile(r"[0-9a-f]{32}")


def private_dir(path, owner):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != owner
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise RemoteReleaseError("Unsafe local inventory directory")


def read_private_json(path, owner, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600
                or not 0 < info.st_size <= limit):
            raise RemoteReleaseError("Unsafe private inventory metadata")
        raw = stream.read(limit+1)
        if len(raw) != info.st_size:
            raise RemoteReleaseError("Private inventory metadata changed")
        return json.loads(raw)


def clear_recovery(root, *, owner=0):
    """Conservatively inspect both existing journal schemas, never modify them."""
    private_dir(root, owner)
    for run in root.iterdir():
        if not ID.fullmatch(run.name):
            continue
        private_dir(run, owner)
        # An incomplete directory is deliberately blocked for operator review.
        row = read_private_json(run/"journal.json", owner, 65536)
        if (not isinstance(row, dict) or row.get("id") != run.name
                or not isinstance(row.get("commit"), str) or not HEX40.fullmatch(row["commit"])
                or any(not isinstance(row.get(k), str) or not HEX64.fullmatch(row[k])
                       for k in ("baseline_sha256","target_sha256"))):
            return False
        if row.get("group") in GROUPS and "path" not in row:
            if row.get("state") not in ("verified","rolled_back","preflight_failed") or row.get("intent") is not None:
                return False
        elif row.get("host") == HOST and row.get("path") in FILES and "group" not in row:
            if row.get("state") not in ("verified","rolled_back"):
                return False
        else:
            return False
    return True


def sign_local(raw, key, *, owner=0):
    info = key.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner
            or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) not in (0o400,0o600)
            or not 0 < len(raw) <= 8192):
        raise RemoteReleaseError("Unsafe dedicated inventory signing key")
    with tempfile.NamedTemporaryFile() as stream:
        stream.write(raw)
        stream.flush()
        proc = subprocess.run(["/usr/bin/openssl","pkeyutl","-sign","-rawin","-inkey",
                             str(key),"-in",stream.name],capture_output=True,timeout=5)
    if proc.returncode or len(proc.stdout)!=64:
        raise RemoteReleaseError("Inventory signature unavailable")
    return proc.stdout.hex()


def publish_optional(*, directory=PRIVATE, owner=0, projector=native_projection):
    """Optional local private status publisher. No enrollment or apply authority.

    Called under the existing controller lock. A missing directory or marker
    leaves it disabled. A failed observation removes the stale local report.
    Only root can enroll the independently qualified report key.
    """
    try:
        private_dir(directory,owner)
    except FileNotFoundError:
        return False
    output=directory/"release-inventory.json"
    try:
        marker=read_private_json(directory/"qualified.json",owner,1024)
        if marker != {"schema":1,"host":HOST,"qualification":"native_release_inventory_verified"}:
            raise RemoteReleaseError("Local inventory not qualified")
        proof=projector(signer=lambda raw:sign_local(raw,directory/"receipt.pem",owner=owner),
                        qualified=True)
        raw=canonical(proof)
        if not 0<len(raw)<=8192:
            raise RemoteReleaseError("Inventory report exceeds bound")
        fd,temp=tempfile.mkstemp(prefix=".inventory-",dir=directory)
        try:
            with os.fdopen(fd,"wb") as stream:
                os.fchmod(stream.fileno(),0o600)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp,output)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
        return True
    except (OSError,ValueError,RuntimeError,KeyError,subprocess.SubprocessError):
        # Root-owned 0700 parent and fixed name only; no request path.
        output.unlink(missing_ok=True)
        return False
