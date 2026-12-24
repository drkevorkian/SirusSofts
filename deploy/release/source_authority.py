#!/usr/bin/env python3
"""Independently verify update candidates from the fixed public GitHub source.

The CMS inventory and its staging directory are untrusted inputs. A dedicated
non-web account refreshes this bounded manifest; the root executor admits only
matching current-branch bytes. No request supplies a URL or executable command.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from source_bundles import (BundleError, Entry, PREFIXES, build_from_tree, digest as group_digest)

REPOSITORY = "drkevorkian/SirusSofts"
BRANCH = "main"
AUTHORITY = Path("/var/lib/sirus-release-authority/current.json")
ACCOUNT = "sirusrelease"
MAX_AGE = 900
MAX_FILE = 2_000_000
MAX_MANIFEST = 65536
MAX_BUNDLE = 24_000_000
COMMIT = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")

# Start with the already approved service components. Whole-site and other host
# bundles must get explicit fixed manifests, not arbitrary paths from requests.
COMPONENTS = (
    "ubuntu-worker/worker.py",
    "realtime/server.py",
    "gentoo-node/client.py",
    "gentoo-node/dashboard.py",
)


class AuthorityError(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(url: str, limit: int) -> bytes:
    # No ambient proxies/credentials or redirects. urllib's default HTTPS
    # handler verifies TLS certificates and hostname via the OS trust store.
    opener = build_opener(ProxyHandler({}), NoRedirect())
    request = Request(url, headers={
        "User-Agent": "SirusSofts-Release-Authority/1",
        "Accept": "application/vnd.github+json",
    })
    try:
        with opener.open(request, timeout=12) as response:
            if response.status != 200 or response.geturl() != url:
                raise AuthorityError("Unexpected source response")
            data = response.read(limit + 1)
    except (HTTPError, URLError, OSError) as exc:
        raise AuthorityError("Trusted source unavailable") from exc
    if not data or len(data) > limit:
        raise AuthorityError("Trusted source response exceeds bounds")
    return data


def refresh(*, reader=fetch, now=None, payloads=None) -> dict:
    now = int(time.time()) if now is None else int(now)
    try:
        info = json.loads(reader(
            f"https://api.github.com/repos/{REPOSITORY}/commits/{BRANCH}",
            MAX_FILE))
        head = info["sha"]
    except (ValueError, TypeError, KeyError) as exc:
        raise AuthorityError("Invalid branch response") from exc
    if not isinstance(head, str) or not COMMIT.fullmatch(head):
        raise AuthorityError("Invalid branch commit")
    files = {}
    for path in COMPONENTS:
        raw = reader(
            f"https://raw.githubusercontent.com/{REPOSITORY}/{head}/{path}",
            MAX_FILE)
        if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_FILE:
            raise AuthorityError("Invalid approved artifact")
        files[path] = hashlib.sha256(raw).hexdigest()
        if payloads is not None:payloads[path]=raw
    return {"repository": REPOSITORY, "branch": BRANCH,
            "commit": head, "checked_at": now, "files": files}


def private_directory(path: Path, uid: int) -> None:
    # Directory must belong to the independent fetcher, and must not grant
    # permissions to the website account. Root installs its parent.
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != uid
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise AuthorityError("Unsafe authority directory")


def publish(document: dict, path=AUTHORITY, *, uid=None, limit=MAX_MANIFEST) -> None:
    uid = os.geteuid() if uid is None else uid
    private_directory(path.parent, uid)
    raw = (json.dumps(document, separators=(",", ":")) + "\n").encode()
    if len(raw) > limit:
        raise AuthorityError("Authority manifest too large")
    fd, temporary = tempfile.mkstemp(prefix=".authority-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def verify(path: str, commit: str, target_sha: str, *, manifest=AUTHORITY,
           owner_uid=None, now=None) -> None:
    now = int(time.time()) if now is None else int(now)
    if (path not in COMPONENTS or not isinstance(commit, str)
            or not COMMIT.fullmatch(commit) or not isinstance(target_sha, str)
            or not DIGEST.fullmatch(target_sha)):
        raise AuthorityError("Unapproved component or revision")
    try:
        uid = pwd.getpwnam(ACCOUNT).pw_uid if owner_uid is None else owner_uid
        private_directory(manifest.parent, uid)
        fd = os.open(manifest, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid
                    or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600
                    or not 0 < info.st_size <= MAX_MANIFEST):
                raise AuthorityError("Unsafe authority manifest")
            raw = stream.read(MAX_MANIFEST + 1)
        if len(raw) > MAX_MANIFEST:
            raise AuthorityError("Authority manifest too large")
        data = json.loads(raw)
    except (OSError, KeyError, ValueError, TypeError) as exc:
        raise AuthorityError("Independent source authority unavailable") from exc
    if (not isinstance(data, dict) or data.get("repository") != REPOSITORY
            or data.get("branch") != BRANCH or data.get("commit") != commit
            or type(data.get("checked_at")) is not int
            or not 0 <= now - data["checked_at"] <= MAX_AGE
            or not isinstance(data.get("files"), dict)
            or set(data["files"]) != set(COMPONENTS)
            or data["files"].get(path) != target_sha):
        raise AuthorityError("Source is not the independently verified current revision")



def bundle_path(group: str, manifest=AUTHORITY) -> Path:
    if group not in PREFIXES:
        raise AuthorityError("Unknown release dependency group")
    return manifest.parent / ("bundle-" + group.replace(":", "-") + ".json")


def read_private(path: Path, uid: int, limit: int) -> dict:
    private_directory(path.parent, uid)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600
                or not 0 < info.st_size <= limit):
            raise AuthorityError("Unsafe release authority object")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise AuthorityError("Release authority object too large")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise AuthorityError("Invalid release authority object")
    return data


def decode_bundle(document: dict, group: str, commit: str, expected_sha: str):
    if (document.get("group") != group or document.get("commit") != commit
            or not isinstance(document.get("files"), list)
            or not isinstance(document.get("contents"), dict)):
        raise AuthorityError("Unexpected dependency group payload")
    try:
        entries = [Entry(**v) for v in document["files"]]
        if group_digest(group,entries) != expected_sha:
            raise AuthorityError("Dependency group manifest mismatch")
        if set(document["contents"]) != {e.path for e in entries}:
            raise AuthorityError("Dependency group contents mismatch")
        contents = {e.path:base64.b64decode(document["contents"][e.path],validate=True)
                    for e in entries}
        for e in entries:
            if len(contents[e.path]) != e.size or hashlib.sha256(contents[e.path]).hexdigest() != e.sha256:
                raise AuthorityError("Dependency group byte digest mismatch")
    except (ValueError, TypeError, KeyError, BundleError) as exc:
        raise AuthorityError("Invalid dependency group payload") from exc
    return entries,contents


def refresh_bundles(*, reader=fetch, manifest=AUTHORITY, now=None, uid=None,
                    groups=("CMS:website","AI:frontend")):
    """Build a full immutable dependency-group cache; reuse unchanged head."""
    now = int(time.time()) if now is None else int(now)
    uid = os.geteuid() if uid is None else uid
    if not groups or not set(groups).issubset(PREFIXES):
        raise AuthorityError("Unknown local authority groups")
    endpoint = f"https://api.github.com/repos/{REPOSITORY}/commits/{BRANCH}"
    response = reader(endpoint,MAX_FILE)
    try:
        branch = json.loads(response)
        tree_sha = branch["commit"]["tree"]["sha"]
        if not isinstance(tree_sha,str) or not COMMIT.fullmatch(tree_sha):
            raise ValueError
    except (ValueError, TypeError, KeyError) as exc:
        raise AuthorityError("Invalid immutable Git tree identity") from exc
    payloads={}
    document = refresh(reader=lambda url,limit:response if url==endpoint else reader(url,limit),now=now,payloads=payloads)
    head = document["commit"]
    # Cache is written by the independent account only, read by root. If any
    # old group is malformed/missing, reconstruct the entire candidate.
    try:
        previous = read_private(manifest,uid,MAX_MANIFEST)
        if previous.get("commit")!=head or set(previous.get("groups",{}))!=set(groups):
            raise AuthorityError("Changed release")
        for group,sha in previous["groups"].items():
            decode_bundle(read_private(bundle_path(group,manifest),uid,MAX_BUNDLE),group,head,sha)
        document["groups"] = previous["groups"]
    except (AuthorityError,OSError,ValueError,TypeError,KeyError):
        raw_tree=reader(f"https://api.github.com/repos/{REPOSITORY}/git/trees/{tree_sha}?recursive=1",MAX_FILE)
        tree=json.loads(raw_tree)
        if not isinstance(tree,dict) or tree.get("sha")!=tree_sha:
            raise AuthorityError("Git tree response does not match selected commit")
        document["groups"]={}
        for group in groups:
            entries,contents=build_from_tree(group,head,tree,reader)
            sha=group_digest(group,entries)
            payload={"group":group,"commit":head,"files":[e.record() for e in entries],
                     "contents":{p:base64.b64encode(b).decode("ascii") for p,b in contents.items()}}
            publish(payload,bundle_path(group,manifest),uid=uid,limit=MAX_BUNDLE)
            document["groups"][group]=sha
    # Fixed single-component payloads let an enrolled node install bytes from
    # its own trusted authority, not from the public CMS staging directory.
    for path,raw in payloads.items():
        publish({"path":path,"commit":head,"sha256":document["files"][path],
                 "content":base64.b64encode(raw).decode("ascii")},
                component_path(path,manifest),uid=uid,limit=MAX_FILE*2)
    # Publish authority last, so partially refreshed files cannot be admitted.
    publish(document,manifest,uid=uid)
    return document


def load_bundle(group: str, commit: str, target_sha: str, *, manifest=AUTHORITY,owner_uid=None,now=None):
    now=int(time.time()) if now is None else int(now)
    if (group not in PREFIXES or not isinstance(commit,str) or not COMMIT.fullmatch(commit)
            or not isinstance(target_sha,str) or not DIGEST.fullmatch(target_sha)):
        raise AuthorityError("Invalid group update identity")
    try:
        uid=pwd.getpwnam(ACCOUNT).pw_uid if owner_uid is None else owner_uid
        data=read_private(manifest,uid,MAX_MANIFEST)
        if (data.get("repository")!=REPOSITORY or data.get("branch")!=BRANCH
                or data.get("commit")!=commit or type(data.get("checked_at")) is not int
                or not 0<=now-data["checked_at"]<=MAX_AGE
                or not isinstance(data.get("groups"),dict) or data["groups"].get(group)!=target_sha):
            raise AuthorityError("Independent group approval absent or expired")
        return decode_bundle(read_private(bundle_path(group,manifest),uid,MAX_BUNDLE),
                             group,commit,target_sha)
    except (OSError,ValueError,KeyError,TypeError) as exc:
        raise AuthorityError("Independent dependency group unavailable") from exc


def component_path(path,manifest=AUTHORITY):
    if path not in COMPONENTS:
        raise AuthorityError("Unknown fixed release component")
    return manifest.parent/("component-"+hashlib.sha256(path.encode()).hexdigest()+".json")


def load_component(path,commit,target_sha,*,manifest=AUTHORITY,owner_uid=None,now=None):
    verify(path,commit,target_sha,manifest=manifest,owner_uid=owner_uid,now=now)
    uid=pwd.getpwnam(ACCOUNT).pw_uid if owner_uid is None else owner_uid
    data=read_private(component_path(path,manifest),uid,MAX_FILE*2)
    try:
        raw=base64.b64decode(data["content"],validate=True)
    except (ValueError,KeyError,TypeError) as exc:
        raise AuthorityError("Invalid component payload") from exc
    if (data.get("path")!=path or data.get("commit")!=commit or data.get("sha256")!=target_sha
            or not 0<len(raw)<=MAX_FILE or hashlib.sha256(raw).hexdigest()!=target_sha):
        raise AuthorityError("Independent component payload differs")
    return raw

def main() -> None:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--host",choices=("ubuntu-primary","gentoo-home"),default="ubuntu-primary")
    parser.add_argument("--loop",action="store_true")
    args = parser.parse_args()
    if args.check:
        print("PASS fixed-source authority module available")
        return
    if os.geteuid() == 0 or os.geteuid() != pwd.getpwnam(ACCOUNT).pw_uid:
        raise AuthorityError("Dedicated non-web release authority account required")
    while True:
        try:
            refresh_bundles(groups=("JARVIS:runtime",) if args.host=="gentoo-home" else ("CMS:website","AI:frontend"))
            print("PASS independent source authority refreshed",flush=True)
        except (AuthorityError,BundleError,OSError,ValueError,KeyError):
            if not args.loop:raise
            print("Independent source authority temporarily unavailable",flush=True)
        if not args.loop:break
        time.sleep(300)


if __name__ == "__main__":
    try:
        main()
    except (AuthorityError, BundleError, OSError, KeyError, ValueError):
        raise SystemExit("FAIL independent source authority refresh")
