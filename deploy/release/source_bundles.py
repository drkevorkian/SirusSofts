"""Website update dependency groups, independent of an HTTP request.

Canonical manifests describe complete groups, not piecemeal PHP updates. The
same digest can be computed on installed code and trusted GitHub source. This
module does not execute source, touch a native host, migrate data or restart
services. Root-side transactions must consume independently trusted manifests.
"""
from __future__ import annotations
from dataclasses import dataclass
import hashlib
import json
import re
from pathlib import PurePosixPath
from typing import Callable

CMS_ROOTS = frozenset(("index.php", "api.php", "node-heartbeat.php",
                       "node-work.php", "node-release.php", ".htaccess", "app", "assets", "bin"))
CMS_REQUIRED = frozenset(("index.php", "api.php", "node-heartbeat.php",
                          "node-work.php", "node-release.php", ".htaccess", "app/core.php",
                          "app/admin.php", "app/operations.php",
                          "app/source_releases.php", "app/remote_releases.php", "assets/live.js",
                          "bin/migrate-schema.php"))
AI_REQUIRED = frozenset(("index.html", "app.js", "styles.css", "manual.html",
                         "manual.js", "manual_sources.js", "render_math.js",
                         "math.css", "temml.min.js", "TEMML_LICENSE.txt"))
# Input-server runtime only. Installers, tuning tools, PDF ingestion, tunnels,
# tests, models and data are deliberately not part of this group.
JARVIS_REQUIRED = frozenset((
    "input_server.py","continuous_research.py","deterministic_math.py",
    "equipment_attestation.py","feasibility_review.py","knowledge.py",
    "knowledge_batch.py","knowledge_handoff.py","live_web_search.py",
    "local_google_index.py","manual_page_compare.py","manual_procedure_dependencies.py",
    "manual_rag.py","manual_relationship_compare.py","manual_relationship_context.py",
    "manual_relationship_index.py","manual_relationships.py","manual_summary.py",
    "procedure_discovery.py","procedure_review_admin.py","procedure_review_queue.py",
    "relationship_scheduler.py","research_admin_auth.py","research_archive.py",
    "research_cold_history.py","research_evidence.py","research_loop.py",
    "reviewed_spec_receipt.py","reviewed_specification.py","reviewed_training_candidates.py",
    "web_research.py","web_source_summary.py",
))
PREFIXES = {"CMS:website": "CMS/","AI:frontend": "sirus-ai-dual-tunnel/ubuntu/web/",
            "JARVIS:runtime":"sirus-ai-dual-tunnel/gentoo/"}
REQUIRED = {"CMS:website":CMS_REQUIRED,"AI:frontend":AI_REQUIRED,"JARVIS:runtime":JARVIS_REQUIRED}
MAX_COUNT = 160
MAX_FILE = 2_000_000
MAX_BYTES = 16_000_000
SAFE = re.compile(r"[A-Za-z0-9_.-]{1,128}(?:/[A-Za-z0-9_.-]{1,128}){0,5}")
HEX40 = re.compile(r"[0-9a-f]{40}")
HEX64 = re.compile(r"[0-9a-f]{64}")


class BundleError(RuntimeError):
    pass


@dataclass(frozen=True)
class Entry:
    path: str
    size: int
    sha256: str
    executable: bool = False

    def record(self):
        return {"path": self.path,"size": self.size,"sha256": self.sha256,
                "executable": self.executable}


def allowed(group: str, path: str) -> bool:
    if (group not in PREFIXES or not isinstance(path, str)
            or not SAFE.fullmatch(path)):
        return False
    parts = PurePosixPath(path).parts
    if any(c in (".", "..") or c.startswith(".") and c != ".htaccess"
           for c in parts):
        return False
    if group in ("AI:frontend","JARVIS:runtime"):
        return len(parts) == 1 and parts[0] in REQUIRED[group]
    if len(parts) == 1:
        return path in CMS_ROOTS - {"app","assets","bin"}
    if parts[0] not in ("app","assets","bin"):
        return False
    if parts[0] == "app":
        return path.endswith(".php")
    if parts[0] == "bin":
        return path.endswith((".php",".sh"))
    return path.endswith((".js",".css",".svg",".png",".webp",".jpg",".woff2",".txt"))


def validate(group: str, entries: list[Entry], *, complete=True) -> tuple[Entry, ...]:
    if group not in PREFIXES or not 0 < len(entries) <= MAX_COUNT:
        raise BundleError("Unknown or oversized dependency group")
    result = sorted(entries, key=lambda item: item.path)
    seen = set()
    total = 0
    for item in result:
        if (not allowed(group,item.path) or item.path in seen
                or type(item.size) is not int or not 0 < item.size <= MAX_FILE
                or type(item.executable) is not bool
                or not isinstance(item.sha256,str) or not HEX64.fullmatch(item.sha256)):
            raise BundleError("Unsafe or duplicate dependency group entry")
        seen.add(item.path)
        total += item.size
        if total > MAX_BYTES:
            raise BundleError("Dependency group exceeds byte budget")
    required = REQUIRED[group]
    if complete and not required.issubset(seen):
        raise BundleError("Incomplete website dependency group")
    return tuple(result)


def digest(group: str, entries: list[Entry], *, complete=True) -> str:
    records = [e.record() for e in validate(group,entries,complete=complete)]
    raw = json.dumps({"group":group,"files":records},
                     sort_keys=True,separators=(",",":")).encode("ascii")
    return hashlib.sha256(raw).hexdigest()


def build_from_tree(group: str, commit: str, tree: dict,
                    reader: Callable[[str, int], bytes]) -> tuple[list[Entry], dict[str, bytes]]:
    """Verify fixed group files and their Git blob identities before staging.

    The caller independently obtains the exact commit tree from trusted GitHub.
    Limit trees and refuse truncation instead of producing a partial release.
    Only files under the target group are downloaded, at immutable commit URLs.
    """
    if group not in PREFIXES or not isinstance(commit,str) or not HEX40.fullmatch(commit):
        raise BundleError("Unknown dependency group or commit")
    if (not isinstance(tree,dict) or tree.get("truncated") is not False
            or not isinstance(tree.get("tree"),list) or len(tree["tree"]) > 40_000):
        raise BundleError("Unbounded or truncated Git tree")
    prefix = PREFIXES[group]
    files = {}
    entries = []
    for item in tree["tree"]:
        if not isinstance(item,dict) or not isinstance(item.get("path"),str):
            raise BundleError("Malformed Git tree entry")
        full = item["path"]
        if not full.startswith(prefix):
            continue
        rel = full[len(prefix):]
        if group == "CMS:website" and rel.split("/")[0] not in CMS_ROOTS:
            continue
        if group == "JARVIS:runtime" and rel not in JARVIS_REQUIRED:
            continue
        if item.get("type") == "tree":
            continue
        if not allowed(group,rel) or item.get("type") != "blob" or item.get("mode") not in ("100644","100755"):
            raise BundleError("Unsupported file in managed website tree")
        if rel in files or len(files) >= MAX_COUNT:
            raise BundleError("Duplicate or excessive files in source tree")
        size = item.get("size")
        blob = item.get("sha")
        if (type(size) is not int or not 0 < size <= MAX_FILE
                or not isinstance(blob,str) or not HEX40.fullmatch(blob)):
            raise BundleError("Invalid Git source file identity")
        if sum(e.size for e in entries) + size > MAX_BYTES:
            raise BundleError("Group byte budget exceeded")
        raw = reader(f"https://raw.githubusercontent.com/drkevorkian/SirusSofts/{commit}/{full}",size)
        if not isinstance(raw,bytes) or len(raw) != size:
            raise BundleError("Source byte count mismatch")
        # GitHub's immutable blob identifier is an additional consistency
        # check; installation authority uses SHA-256 of actual retrieved bytes.
        computed = hashlib.sha1(f"blob {size}\0".encode() + raw).hexdigest()
        if computed != blob:
            raise BundleError("Git source blob identity mismatch")
        files[rel] = raw
        entries.append(Entry(rel,size,hashlib.sha256(raw).hexdigest(),
                             executable=item["mode"]=="100755"))
    return list(validate(group,entries)),files
