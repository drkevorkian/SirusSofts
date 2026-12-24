"""Fixed Ubuntu website group adapter; no browser-provided path/command.

Native health and migration adapters must be independently enrolled and
qualified before this is exposed in the production controller. The pure
dispatch function is exercised with an isolated runtime.
"""
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from source_authority import load_bundle
from source_bundles import BundleError, PREFIXES
from site_transaction import apply_group, rollback_group

CMS = Path("/home/sirusweb/web/sirussofts.com/public_html")
AI = Path("/opt/sirus-ai-dual/ubuntu/web")
RECOVERY = Path("/var/lib/sirussofts/source-releases")
LOCATIONS = {"CMS:website": CMS, "AI:frontend": AI}


@dataclass(frozen=True)
class Runtime:
    root: Path
    recovery: Path
    uid: int
    gid: int
    lint: Callable
    activate: Callable
    health: Callable
    prepare: Callable = lambda:None


def execute(request, plan, *, runtime_for, load=load_bundle):
    group=plan["source_path"]
    if (group not in PREFIXES or request["host"]!="ubuntu-primary"
            or plan["host"]!="ubuntu-primary" or plan["id"]!=request["plan_id"]):
        raise BundleError("Wrong website deployment host or group")
    runtime=runtime_for(group)
    if request["action"]=="apply":
        entries,contents=load(group,plan["commit_sha"],plan["target_sha256"])
        return apply_group(group,request["plan_id"],plan["commit_sha"],runtime.root,
                           runtime.recovery,plan["baseline_sha256"],plan["target_sha256"],
                           entries,contents,uid=runtime.uid,gid=runtime.gid,
                           lint=runtime.lint,activate=runtime.activate,health=runtime.health,prepare=runtime.prepare)
    if request["action"]=="rollback":
        return rollback_group(group,request["plan_id"],request["id"],runtime.root,
                              runtime.recovery,uid=runtime.uid,gid=runtime.gid,
                              lint=runtime.lint,activate=runtime.activate,health=runtime.health)
    raise BundleError("Unsupported website deployment action")
