"""Ubuntu honeypot package-only release adapter; independent local APT authority.

No shell, repository changes, arbitrary commands, source-code replacement,
credential access or automatic OS reboot/rollback. Only installed packages
with trusted Ubuntu security-pocket candidates can be selected. The exact
automatic resolver plan must equal the reviewed local inventory.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import time
from remote_protocol import RemoteReleaseError,canonical,HEX40
from site_transaction import record

HOST="ubuntu-org"
COMPONENT="ORG:security-packages"
HOSTNAME="sirus-honeypot-01"
POLICY=Path("/etc/sirus-remote-release/org-policy.json")
JOURNAL=Path("/var/lib/sirus-remote-release/state/package-operation.json")
MAX_PACKAGES=32
NAME=re.compile(r"[a-z0-9][a-z0-9+.-]{0,99}(?::[a-z0-9-]{1,24})?")
VERSION=re.compile(r"[0-9A-Za-z.+:~\-]{1,100}")
CODENAME=re.compile(r"[a-z][a-z0-9-]{0,31}")


def fixed_policy(path=POLICY):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        st=os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or st.st_nlink!=1 or stat.S_IMODE(st.st_mode)!=0o600 or not 0<st.st_size<=2048:
            raise RemoteReleaseError("Unsafe local package policy")
        raw=stream.read(2049)
    doc=json.loads(raw)
    if set(doc)!={"host","hostname","codename","commit","security_updates","accept_no_automatic_rollback"} or doc["host"]!=HOST or doc["hostname"]!=HOSTNAME or not CODENAME.fullmatch(doc["codename"]) or not HEX40.fullmatch(doc["commit"]) or doc["security_updates"] is not True or doc["accept_no_automatic_rollback"] is not True:
        raise RemoteReleaseError("Missing local package update approval")
    if socket.gethostname()!=HOSTNAME:
        raise RemoteReleaseError("Unexpected isolated host identity")
    release={}
    for line in Path("/etc/os-release").read_text().splitlines():
        if "=" in line:
            k,v=line.split("=",1);release[k]=v.strip('"')
    if release.get("ID")!="ubuntu" or release.get("VERSION_CODENAME")!=doc["codename"]:
        raise RemoteReleaseError("Unexpected local distribution or codename")
    return doc


def clear_journal(path=JOURNAL):
    if not path.exists() and not path.is_symlink():return
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        st=os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.geteuid() or st.st_nlink!=1 or stat.S_IMODE(st.st_mode)!=0o600 or not 0<st.st_size<=8192:
            raise RemoteReleaseError("Unsafe package recovery journal")
        doc=json.loads(stream.read(8193))
    if doc.get("state")!="verified":
        raise RemoteReleaseError("Interrupted package update needs local recovery")


def trusted_security(candidate,codename):
    origins=list(candidate.origins)
    # Only trust the local signed Ubuntu origin, never a third-party
    # repository or an unknown version sharing the requested package name.
    return bool(origins) and any(o.origin=="Ubuntu" and o.archive==codename+"-security" and o.trusted for o in origins) and all(o.origin=="Ubuntu" and o.trusted and o.archive in (codename,codename+"-updates",codename+"-security") for o in origins)


def rows_from_cache(cache,codename):
    rows=[]
    for p in cache:
        if not p.is_upgradable or not p.installed or not p.candidate or not trusted_security(p.candidate,codename):
            continue
        name,old,new=p.name,p.installed.version,p.candidate.version
        if name.startswith(("linux-","docker","containerd")) or name=="bpftool":
            continue # critical kernel/runtime changes require separate maintenance
        if not NAME.fullmatch(name) or not VERSION.fullmatch(old) or not VERSION.fullmatch(new) or old==new:
            raise RemoteReleaseError("Unexpected local package identity")
        rows.append([name,old,new])
        if len(rows)>MAX_PACKAGES:
            raise RemoteReleaseError("Security upgrade requires smaller local maintenance batch")
    rows.sort()
    if len({r[0] for r in rows})!=len(rows):
        raise RemoteReleaseError("Ambiguous package architecture or name")
    return rows


def fingerprints(rows):
    return (hashlib.sha256(canonical([[n,o] for n,o,_ in rows])).hexdigest(),
            hashlib.sha256(canonical([[n,v] for n,_,v in rows])).hexdigest())


def plan(cache,codename):
    rows=rows_from_cache(cache,codename)
    if not rows:return []
    for name,old,new in rows:
        p=cache[name]
        if not p.installed or not p.candidate or p.installed.version!=old or p.candidate.version!=new or not trusted_security(p.candidate,codename):
            raise RemoteReleaseError("Local candidate drift")
        p.mark_upgrade()
    observed=[]
    for p in cache.get_changes():
        if (not p.installed or not p.candidate or not p.marked_upgrade or p.marked_delete or p.marked_downgrade or not trusted_security(p.candidate,codename)):
            raise RemoteReleaseError("Resolver proposed new, removed, downgraded or non-security package")
        observed.append([p.name,p.installed.version,p.candidate.version])
    if sorted(observed)!=rows:
        raise RemoteReleaseError("Resolver widened reviewed package plan")
    return rows


def new_cache():
    import apt
    import apt_pkg
    # APT's native signed index and package hash verification remain enabled.
    apt_pkg.config.set("APT::Get::AllowUnauthenticated","false")
    apt_pkg.config.set("Acquire::AllowInsecureRepositories","false")
    apt_pkg.config.set("Acquire::AllowDowngradeToInsecureRepositories","false")
    apt_pkg.config.set("Dpkg::Options::","--force-confold")
    return apt.Cache()


def healthy():
    for args in (["/usr/bin/dpkg","--audit"],["/usr/bin/systemctl","is-active","--quiet","ssh.service"],
                 ["/usr/bin/systemctl","is-active","--quiet","nginx.service"],
                 ["/usr/sbin/sshd","-t"],["/usr/sbin/nginx","-t"]):
        p=subprocess.run(args,check=False,capture_output=True,timeout=15)
        if p.returncode or (args[0].endswith("dpkg") and p.stdout.strip()):return False
    return True


def inventory(*,policy=fixed_policy,cache_factory=new_cache,journal=JOURNAL):
    clear_journal(journal)
    doc=policy()
    rows=plan(cache_factory(),doc["codename"])
    baseline,target=fingerprints(rows)
    group={"component":COMPONENT,"commit":doc["commit"],"baseline_sha256":baseline,
             "target_sha256":target,"packages":rows}
    if len(canonical(group))>6500:raise RemoteReleaseError("Package group exceeds transport bound")
    return [group]


def matches(request,row):
    return request.get("host")==HOST and request.get("action")=="apply" and all(request.get(k)==row.get(k) for k in ("component","commit","baseline_sha256","target_sha256"))


def authorize(request):
    return any(matches(request,row) for row in inventory())


def execute(request,*,policy=fixed_policy,cache_factory=new_cache,journal=JOURNAL,health=healthy,
            reboot=lambda:Path("/var/run/reboot-required").is_file()):
    clear_journal(journal)
    doc=policy()
    cache=cache_factory(); rows=plan(cache,doc["codename"])
    baseline,target=fingerprints(rows)
    if not rows or not matches(request,{"component":COMPONENT,"commit":doc["commit"],"baseline_sha256":baseline,"target_sha256":target}) or health() is not True:
        raise RemoteReleaseError("Package plan or pre-update service health changed")
    state={"state":"started","request_id":request["id"],"commit":doc["commit"],"packages":rows,
           "baseline_sha256":baseline,"target_sha256":target,"started_at":int(time.time())}
    record(journal,state)
    # Marked local cache uses exact candidates whose trusted security origin
    # and closed resolver changes were verified above. No request arguments.
    # A partial dpkg failure leaves the journal in started state; no retry.
    os.environ["DEBIAN_FRONTEND"]="noninteractive"
    if cache.commit() is not True:
        raise RemoteReleaseError("APT transaction did not confirm completion")
    after=cache_factory()
    for name,_,new in rows:
        if not after[name].installed or after[name].installed.version!=new:
            raise RemoteReleaseError("Installed version differs from approved package")
    if health() is not True:
        raise RemoteReleaseError("Post-update package/SSH/Nginx health needs local review")
    state["state"]="verified";state["reboot_required"]=bool(reboot());record(journal,state)
    return {"state":"verified","reboot_required":state["reboot_required"]}
