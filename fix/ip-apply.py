#!/usr/bin/python3 -I
"""Root-only narrow allowlist update; input comes from restricted sshd wrapper."""
import fcntl
import ipaddress
import os
import re
import subprocess
import stat
import sys

TAG = "sirus-ip-sync"
RULE = re.compile(r"^\s*\[\s*\d+\]\s+22/tcp\s+ALLOW IN\s+([0-9.]+)(?:\s+#\s*(.*))?\s*$")

def ipv4(value):
    addr = ipaddress.IPv4Address(value)
    if not addr.is_global or addr.is_multicast or addr.is_reserved:
        raise ValueError("not a public IPv4 address")
    return str(addr)

def parse(status):
    if not status.splitlines() or status.splitlines()[0] != "Status: active":
        raise RuntimeError("UFW not active")
    rows = []
    for line in status.splitlines():
        match = RULE.fullmatch(line)
        if re.search(r"#\s*" + TAG + r"\s*$", line) and (not match or match.group(2) != TAG):
            raise RuntimeError("unrecognized managed rule")
        if match:
            rows.append((ipv4(match.group(1)) if match.group(2) == TAG else match.group(1), match.group(2) == TAG))
    return rows

def run_ufw(*args):
    return subprocess.run(["/usr/sbin/ufw", *args], check=True, text=True,
                          capture_output=True, timeout=30,
                          env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LC_ALL":"C"}).stdout

def refresh(ip, run=run_ufw):
    ip = ipv4(ip)
    rows = parse(run("status", "numbered"))
    # Never delete an unmanaged entry: exact duplicate is ambiguous.
    for old, managed in rows:
        if managed and sum(a == old for a, _ in rows) != 1:
            raise RuntimeError("ambiguous managed rule; manual review needed")
    if not any(a == ip for a, _ in rows):
        run("insert", "1", "allow", "from", ip, "to", "any", "port", "22", "proto", "tcp", "comment", TAG)
    rows = parse(run("status", "numbered"))
    if not any(a == ip for a, _ in rows):
        raise RuntimeError("new address not present; previous access retained")
    for old, managed in rows:
        if managed and old != ip:
            fresh = parse(run("status", "numbered"))
            if not any(a == ip for a, _ in fresh):
                raise RuntimeError("new address missing")
            if sum(a == old for a, _ in fresh) != 1 or (old, True) not in fresh:
                raise RuntimeError("managed rule changed; not deleting")
            run("--force", "delete", "allow", "from", old, "to", "any", "port", "22", "proto", "tcp")
    final = parse(run("status", "numbered"))
    if not any(a == ip for a, _ in final) or any(m and a != ip for a, m in final):
        raise RuntimeError("postcondition failed")
    return "PASS SSH address current"

def require_safe_lock(lock):
    st = os.fstat(lock.fileno())
    if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid()
            or st.st_nlink != 1 or st.st_mode & 0o077):
        raise RuntimeError("unsafe refresh lock")

def main():
    if os.geteuid() != 0 or len(sys.argv) != 1:
        raise ValueError("root, no arguments")
    ip = ipv4(sys.stdin.readline(64).strip())
    fd = os.open("/run/lock/sirus-ip-sync.lock", os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDWR, 0o600)
    with os.fdopen(fd, "r+") as lock:
        require_safe_lock(lock)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print(refresh(ip))

if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
        print("STOP: SSH address refresh failed; use existing console", file=sys.stderr)
        sys.exit(1)
