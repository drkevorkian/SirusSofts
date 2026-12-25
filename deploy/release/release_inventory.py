"""Generic local source-release inventory proof, with no command or delivery API.

Uses existing independently verified adapters; projects only fixed component
fingerprints and state. Never exports package rows, secrets or host addresses.
"""
import re
from pathlib import Path
from remote_protocol import HOST_COMPONENTS, canonical, RemoteReleaseError

DOMAIN=b"source-release-inventory-v1\x00"
HEX40=re.compile(r"[0-9a-f]{40}")
HEX64=re.compile(r"[0-9a-f]{64}")
SIG=re.compile(r"[0-9a-f]{128}")
ID_FIELDS={"component","commit","baseline_sha256","target_sha256"}
# The remote runner remains restricted to Gentoo and .org; the separate
# local Ubuntu controller may project its own fixed inventory.
REPORT_HOSTS={"gentoo-home","ubuntu-org","ubuntu-primary"}
QUALIFICATION=Path("/etc/sirus-remote-release/inventory-qualified.json")

def qualification(host, reader, *, owner=0):
    """Missing enrollment acknowledgement always leaves this report unqualified."""
    try:
        data=reader(QUALIFICATION,owner,0o600,1024)
        return data=={"schema":1,"host":host,"qualification":"native_release_inventory_verified"}
    except (OSError,ValueError,RemoteReleaseError):
        return False

def report(host,groups,state,*,now,qualified,sign_bytes):
    if (host not in REPORT_HOSTS or type(now) is not int or now<1
            or type(qualified) is not bool or state not in {"idle","running","recovery_required"}
            or not isinstance(groups,list) or len(groups)!=len(HOST_COMPONENTS[host])):
        raise RemoteReleaseError("Incomplete or unqualified release inventory")
    seen=set();components=[];commits=set()
    for row in groups:
        fields=ID_FIELDS|({"packages"} if host=="ubuntu-org" else set())
        if (not isinstance(row,dict) or set(row)!=fields or not isinstance(row["component"],str)
                or row["component"] not in HOST_COMPONENTS[host] or row["component"] in seen
                or any(not isinstance(row[k],str) or not pattern.fullmatch(row[k])
                       for k,pattern in (("commit",HEX40),("baseline_sha256",HEX64),("target_sha256",HEX64)))):
            raise RemoteReleaseError("Unexpected release component")
        seen.add(row["component"]);commits.add(row["commit"])
        components.append(dict(host=host,component=row["component"],authority_commit=row["commit"],
                   baseline_sha256=row["baseline_sha256"],target_sha256=row["target_sha256"],
                   observed_at=now,state=state,enrolled=True,qualified=qualified))
    if len(commits)!=1:
        raise RemoteReleaseError("Mixed source authority revisions")
    body={"schema":1,"host":host,"observed_at":now,"components":sorted(components,key=lambda x:x["component"])}
    sig=sign_bytes(DOMAIN+canonical(body))
    if not isinstance(sig,str) or not SIG.fullmatch(sig):
        raise RemoteReleaseError("Invalid local inventory signature")
    return {"body":body,"signature":sig}
