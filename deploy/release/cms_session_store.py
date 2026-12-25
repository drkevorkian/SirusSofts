"""Locally enrolled, site-specific PHP files-session generation rotation.

No session contents are read, no shared PHP storage is enumerated or changed,
and no PHP-FPM config is created or edited by a release. The local operator
must first establish and independently test the dedicated CMS pool mapping.
"""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import uuid

from source_bundles import BundleError

STORE = Path("/var/lib/sirussofts-cms-session-store")
POOLS = Path("/etc/php/8.3/fpm/pool.d")
QUALIFICATION = "cms_scoped_files_session_verified"
MAX_CONFIG = 65536
MAX_RETIRED = 64


def require_directory(path, uid, mode=None, gid=None):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != uid
            or (gid is not None and info.st_gid != gid)
            or (mode is not None and stat.S_IMODE(info.st_mode) != mode)
            or (mode is None and info.st_mode & 0o022)):
        raise BundleError("Unsafe isolated CMS session directory")


def require_ancestors(path, owner):
    for parent in reversed(path.parents):
        require_directory(parent, owner)


def private_bytes(path, owner, mode, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner
                or info.st_nlink != 1 or info.st_mode & 0o022
                or (mode is not None and stat.S_IMODE(info.st_mode) != mode)
                or not 0 < info.st_size <= limit):
            raise BundleError("Unsafe CMS session qualification file")
        raw = stream.read(limit + 1)
        if len(raw) != info.st_size:
            raise BundleError("Session qualification changed during read")
        return raw


def require_scope(web_uid, web_gid, *, root=STORE, pools=POOLS, owner=0,
                  check_ancestors=True, reserve=2):
    """Verify locally pinned configuration; never infer a shared save_path."""
    if check_ancestors:
        require_ancestors(root, owner)
        require_ancestors(pools, owner)
    require_directory(root, owner, 0o711)
    require_directory(root / "retired", owner, 0o700)
    require_directory(root / "active", web_uid, 0o700, web_gid)
    require_directory(pools, owner)
    marker = json.loads(private_bytes(root / "qualification.json", owner, 0o600, 2048))
    if (not isinstance(marker, dict) or set(marker) != {
            "schema", "host", "qualification", "pool_file", "pool_sha256"}
            or marker["schema"] != 1 or marker["host"] != "ubuntu-primary"
            or marker["qualification"] != QUALIFICATION
            or not isinstance(marker["pool_file"], str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}\.conf", marker["pool_file"])
            or not isinstance(marker["pool_sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", marker["pool_sha256"])):
        raise BundleError("CMS session scope not independently qualified")
    conf = pools / marker["pool_file"]
    raw = private_bytes(conf, owner, None, MAX_CONFIG)
    if hashlib.sha256(raw).hexdigest() != marker["pool_sha256"]:
        raise BundleError("Qualified CMS PHP pool configuration changed")
    directives = {}
    sections = []
    for row in raw.decode("utf-8").splitlines():
        line = row.strip()
        if not line or line.startswith((";", "#")):
            continue
        if line.startswith("[") and line.endswith("]"):
            sections.append(line)
        elif "=" in line:
            key, val = (x.strip() for x in line.split("=", 1))
            directives.setdefault(key, []).append(val)
    # Root-pinned configuration must expressly force the dedicated path. Native
    # qualification separately proves the actual vhost maps only to this pool
    # and stale-cookie rejection, not merely the existence of these strings.
    required = {"user": "sirusweb",
                "php_admin_value[session.save_handler]": "files",
                "php_admin_value[session.save_path]": str(root / "active"),
                "php_admin_value[session.use_strict_mode]": "1"}
    if len(sections) != 1 or any(directives.get(k) != [v] for k, v in required.items()):
        raise BundleError("CMS pool does not force its isolated file session store")
    if reserve not in (1, 2) or len(list(root.joinpath("retired").iterdir())) > MAX_RETIRED-reserve:
        raise BundleError("CMS session recovery retention requires local review")
    return True


def exchange(left_fd, left, right_fd, right):
    """Ubuntu Linux/glibc atomic rename exchange; no unsafe fallback."""
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                       ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(left_fd, os.fsencode(left), right_fd, os.fsencode(right), 2):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def rotate(web_uid, web_gid, *, root=STORE, pools=POOLS, owner=0,
           check_ancestors=True, swap=exchange):
    """Put a fresh empty store at the active path, never restore old sessions.

    The old directory is moved atomically beneath a root-only parent. PHP
    workers already holding old file descriptors cannot access the new store
    via those descriptors. A native in-flight request/logout test is required
    for qualification; this function is not a process-kill or global cleanup.
    """
    require_scope(web_uid, web_gid, root=root, pools=pools, owner=owner,
                  check_ancestors=check_ancestors, reserve=1)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    base = os.open(root, flags)
    try:
        retired = os.open("retired", flags, dir_fd=base)
        try:
            name = "generation-" + uuid.uuid4().hex
            os.mkdir(name, 0o700, dir_fd=retired)
            try:
                fresh = os.open(name, flags, dir_fd=retired)
                try:
                    os.fchown(fresh, web_uid, web_gid)
                    os.fchmod(fresh, 0o700)
                    os.fsync(fresh)
                finally:
                    os.close(fresh)
                swap(base, "active", retired, name)
            except Exception:
                # A failing atomic exchange leaves active unchanged. Remove
                # only our empty staging directory, never any session files.
                try:
                    os.rmdir(name, dir_fd=retired)
                except OSError:
                    pass
                raise
            os.fsync(retired)
            os.fsync(base)
        finally:
            os.close(retired)
    finally:
        os.close(base)
