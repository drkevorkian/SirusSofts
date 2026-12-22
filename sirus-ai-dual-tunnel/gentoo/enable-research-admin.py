#!/usr/bin/env python3
"""Owner-run, narrow Gentoo OpenRC private research relay installation."""
import argparse
import hashlib
import json
import os
import pwd
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import time

ROUTER=Path("/etc/init.d/sirus-ai-input")
SOURCE=Path("/opt/sirus-ai-dual/windows-manuals-117c359.kBRlNw/sirus-ai-dual-tunnel/gentoo/input_server.py")
CONFIG=Path("/etc/sirus-ai-dual/tunnel.json")
KEY=Path("/etc/sirus-ai-dual/research-relay/id_ed25519")
HOSTS=Path("/etc/sirus-ai-dual/research-relay-known_hosts")
SERVICE=Path("/etc/init.d/sirus-ai-research-tunnel")
OLD_HASH="c3b0cbb2f5c904299a95f4f3777a4acb69fa01bc3aa00a1fdfe3fdcdafbafa3e"
NEW_HASH="ed1f003f716d10bb8b7cb4fdf8b3dfc9d4e79b7cef25ed9421f789f5fb8ae80b"
# Reviewed exact native source includes previous Google and OS-label patches.
NATIVE_HASH="2595ce5adfd850a3325a04127651561d0b9f22e7ebecece469a143ec91d80e89"
NATIVE_PATCHED_HASH="36109b7e1390bbfc65fe9072276b5c9104450aea71abc3d688f9b552e5a45918"
EDITS=[["class Handler(http.server.BaseHTTPRequestHandler):","class Handler(http.server.BaseHTTPRequestHandler):\n    private_research_admin = False",1],["        # This listener is reachable through the public application transport.\n        if self.path in ADMIN_ROUTES:\n            return self.respond(403, {'error': 'Private administration required'})","        # Only the distinct, opt-in private listener accepts signed admin routes.\n        if self.private_research_admin and self.path not in ADMIN_ROUTES:\n            return self.respond(404, {'error': 'Not found'})\n        if self.path in ADMIN_ROUTES and not self.private_research_admin:\n            return self.respond(403, {'error': 'Private administration required'})",2],["\ndef manual_index_loop(stop, index=None):","\nclass PrivateResearchAdminHandler(Handler):\n    private_research_admin = True\n\n\nclass PrivateResearchAdminServer(http.server.ThreadingHTTPServer):\n    def get_request(self):\n        sock, address = super().get_request()\n        sock.settimeout(5)\n        return sock, address\n\n\ndef manual_index_loop(stop, index=None):",1],["    ap.add_argument('--port', type=int, default=18082)","    ap.add_argument('--port', type=int, default=18082)\n    ap.add_argument('--research-admin-port', type=int, default=None,\n                    help='Opt-in dedicated loopback-only signed research administration listener')",1],["    args = ap.parse_args()\n","    args = ap.parse_args()\n    if args.research_admin_port is not None and (not 1024 <= args.research_admin_port <= 65535\n            or args.research_admin_port == args.port):\n        ap.error('Research admin requires a distinct unprivileged loopback port')\n",1],["    server = http.server.ThreadingHTTPServer(('127.0.0.1', args.port), Handler)\n    server.engine = engine\n    print('Sirus AI INPUT listening on 127.0.0.1:%s' % args.port, flush=True)\n    try:\n        server.serve_forever(poll_interval=0.5)\n    finally:\n        engine.stop.set()\n","    server = http.server.ThreadingHTTPServer(('127.0.0.1', args.port), Handler)\n    server.engine = engine\n    admin_server = None\n    admin_thread = None\n    try:\n        if args.research_admin_port is not None:\n            try:\n                admin_server = PrivateResearchAdminServer(\n                    ('127.0.0.1', args.research_admin_port), PrivateResearchAdminHandler)\n            except OSError:\n                print('Private research admin listener unavailable; public chat remains active',\n                      file=sys.stderr, flush=True)\n            else:\n                admin_server.engine = engine\n                admin_thread = threading.Thread(target=admin_server.serve_forever, daemon=True)\n                admin_thread.start()\n                print('Private signed research admin listening on loopback', flush=True)\n        print('Sirus AI INPUT listening on 127.0.0.1:%s' % args.port, flush=True)\n        server.serve_forever(poll_interval=0.5)\n    finally:\n        engine.stop.set()\n        if admin_server is not None:\n            if admin_thread is not None and admin_thread.is_alive():\n                admin_server.shutdown()\n                admin_thread.join(timeout=2)\n            admin_server.server_close()\n        server.server_close()\n",1]]

def digest(b):
    return hashlib.sha256(b).hexdigest()

def patch_source(data):
    original_hash=digest(data)
    expected={OLD_HASH:NEW_HASH,NATIVE_HASH:NATIVE_PATCHED_HASH}.get(original_hash)
    if expected is None:
        raise ValueError("Installed router differs from reviewed sources: "+original_hash)
    text=data.decode("utf-8")
    for old,new,count in EDITS:
        if text.count(old)!=count:
            raise ValueError("Unknown router layout")
        text=text.replace(old,new)
    result=text.encode("utf-8")
    if digest(result)!=expected:
        raise ValueError("Unexpected patched router digest")
    compile(text,str(SOURCE),"exec")
    return result

def patch_launcher(text):
    lines=text.splitlines(keepends=True)
    positions=[i for i,l in enumerate(lines) if l.startswith("command_args=")]
    if len(positions)!=1:
        raise ValueError("Unknown input launcher layout")
    i=positions[0]
    raw=lines[i].rstrip("\n")
    if not raw.startswith('command_args="') or not raw.endswith('"'):
        raise ValueError("Unsupported launcher syntax")
    args=shlex.split(raw[len('command_args="'):-1])
    if (args.count(str(SOURCE))!=1 or args.count("--gpu-only")!=1 or
        "--chat-only" in args or "--research-admin-port" in args or
        any(not re.fullmatch(r"[A-Za-z0-9_./:=+,-]+",x) for x in args)):
        raise ValueError("Unexpected active input service configuration")
    if "--db" not in args or args[args.index("--db")+1:args.index("--db")+2]!=["/var/lib/sirus-ai-dual/input.sqlite3"]:
        raise ValueError("Unexpected queue database")
    lines[i]=raw[:-1]+' --research-admin-port 18089"\n'
    return "".join(lines)

def trusted_regular(path, *, reviewed_root_group=False):
    info=path.lstat()
    mask=0o002 if reviewed_root_group and info.st_gid==0 else 0o022
    if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_mode&mask:
        raise ValueError("Untrusted source/config file: "+str(path))
    return info

def atomic(path,data,mode,uid=0,gid=0):
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix=".sirus-research.")
    try:
        with os.fdopen(fd,"wb") as f:
            f.write(data); f.flush(); os.fsync(f.fileno())
            os.fchown(f.fileno(),uid,gid); os.fchmod(f.fileno(),mode)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

def run(*args,timeout=60):
    return subprocess.run(args,check=True,timeout=timeout)

def args_for(cfg):
    host=cfg["host"]
    port=cfg["ssh_port"]
    if not isinstance(host,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}",host) or type(port) is not int or not 1<=port<=65535:
        raise ValueError("Invalid existing pinned tunnel host or port")
    return ["-F","/dev/null","-N","-T","-o","BatchMode=yes","-o","IdentitiesOnly=yes",
            "-o","StrictHostKeyChecking=yes","-o","UserKnownHostsFile="+str(HOSTS),
            "-o","GlobalKnownHostsFile=/dev/null","-o","HostKeyAlgorithms=ssh-ed25519",
            "-o","ExitOnForwardFailure=yes","-o","ServerAliveInterval=15","-o","ServerAliveCountMax=3",
            "-o","ConnectTimeout=10","-o","ForwardAgent=no","-o","ForwardX11=no","-o","ControlMaster=no",
            "-i",str(KEY),"-p",str(port),"-l","sirus-research-relay",
            "-R","127.0.0.1:18489:127.0.0.1:18089",host]

def service_text(cfg):
    args=args_for(cfg)
    return ('#!/sbin/openrc-run\nname="SirusSofts private research administration relay"\n'
            'supervisor=supervise-daemon\ncommand="/usr/bin/ssh"\n'
            'command_user="sirusai:sirusai"\ncommand_args="'+ " ".join(args)+'"\n'
            'respawn_delay=10\nrespawn_period=60\nrespawn_max=0\ndepend() { need net sirus-ai-input; }\n')

PROBE="""import sys,time,secrets,json,urllib.request
sys.path.insert(0,sys.argv[1])
from research_admin_auth import signature,load_secret
key=load_secret()
if key is None: raise SystemExit("Private research signing key unavailable")
path="/api/in/research/continuous"
t=str(int(time.time())); n=secrets.token_hex(16)
r=urllib.request.Request("http://127.0.0.1:18089"+path,headers={"X-Sirus-Admin-Time":t,"X-Sirus-Admin-Nonce":n,"X-Sirus-Admin-Signature":signature(key,t,n,path,b"")})
with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(r,timeout=20) as f:
    raw=f.read(600001)
    if len(raw)>600000: raise SystemExit("Research status too large")
    x=json.loads(raw)
    print("PASS: signed private research status; jobs",x.get("jobs"))
"""

def validate_host_fingerprint(output, expected):
    rows=[line.split() for line in output.splitlines() if line.strip()]
    if (len(rows)!=1 or len(rows[0])<4 or rows[0][0]!='256' or rows[0][1]!=expected
            or rows[0][-1]!='(ED25519)'):
        raise ValueError('Pinned SSH host fingerprint mismatch')


def install(expected_host_fingerprint):
    if os.geteuid()!=0 or not Path("/etc/gentoo-release").is_file():
        raise ValueError("Run as root on Gen Two Gentoo")
    rinfo=trusted_regular(ROUTER); sinfo=trusted_regular(SOURCE,reviewed_root_group=True)
    trusted_regular(CONFIG)
    if any(os.path.lexists(p) for p in (HOSTS,SERVICE)):
        raise ValueError("Relay installation already exists; no changes made")
    if subprocess.check_output(["ss","-ltnH","( sport = :18089 )"],text=True).strip():
        raise ValueError("Private port occupied")
    cfg=json.loads(CONFIG.read_text())
    if isinstance(cfg.get("ssh_port"),str) and re.fullmatch(r"[0-9]{1,5}",cfg["ssh_port"]):
        cfg["ssh_port"]=int(cfg["ssh_port"])
    cmd=service_text(cfg)
    known=Path(cfg["known_hosts"])
    if known!=Path('/etc/sirus-gentoo-node/tunnel_known_hosts'):
        raise ValueError('Unexpected existing tunnel host-key path')
    knowninfo=known.lstat()
    if (not stat.S_ISREG(knowninfo.st_mode) or knowninfo.st_uid not in (0,pwd.getpwnam('sirusnode').pw_uid)
            or knowninfo.st_mode&0o077):
        raise ValueError('Existing host-key file is not private and trusted')
    keyinfo=KEY.lstat()
    if (not stat.S_ISREG(keyinfo.st_mode) or keyinfo.st_uid!=__import__("pwd").getpwnam("sirusai").pw_uid or keyinfo.st_mode&0o077):
        raise ValueError("Relay identity must be private and owned by sirusai")
    original=SOURCE.read_bytes(); launcher=ROUTER.read_bytes()
    patched=patch_source(original); new_launcher=patch_launcher(launcher.decode()).encode()
    backup=Path(tempfile.mkdtemp(prefix="sirus-research-admin-",dir="/root"))
    atomic(backup/"input_server.py",original,0o600)
    atomic(backup/"sirus-ai-input",launcher,0o600)
    print("Recovery backup:",backup,flush=True)
    changed=False; created=[]; enabled=False
    try:
        atomic(HOSTS,known.read_bytes(),0o644); created.append(HOSTS)
        fingerprint=subprocess.check_output(["ssh-keygen","-lf",str(HOSTS)],text=True,timeout=10)
        validate_host_fingerprint(fingerprint,expected_host_fingerprint)
        host=cfg["host"] if cfg["ssh_port"]==22 else "["+cfg["host"]+"]:"+str(cfg["ssh_port"])
        subprocess.run(["ssh-keygen","-F",host,"-f",str(HOSTS)],check=True,timeout=10,stdout=subprocess.DEVNULL)
        if SOURCE.read_bytes()!=original or ROUTER.read_bytes()!=launcher:
            raise ValueError("Router changed during preflight")
        changed=True
        atomic(SOURCE,patched,stat.S_IMODE(sinfo.st_mode),sinfo.st_uid,sinfo.st_gid)
        atomic(ROUTER,new_launcher,stat.S_IMODE(rinfo.st_mode),rinfo.st_uid,rinfo.st_gid)
        run("rc-service","sirus-ai-input","restart",timeout=90)
        for i in range(6):
            try:
                run("runuser","-u","sirusai","--","/usr/bin/python3","-c",PROBE,str(SOURCE.parent),timeout=30)
                break
            except (subprocess.CalledProcessError,subprocess.TimeoutExpired):
                if i==5: raise
                time.sleep(2)
        atomic(SERVICE,cmd.encode(),0o755); created.append(SERVICE)
        run("rc-service",SERVICE.name,"start")
        time.sleep(3)
        run("rc-service",SERVICE.name,"status")
        run("rc-update","add",SERVICE.name,"default"); enabled=True
        print("PASS: local private listener and persistent relay service started; verify remote port on Ubuntu.")
    except BaseException:
        if SERVICE in created:
            subprocess.run(["rc-service",SERVICE.name,"stop"],check=False,timeout=30)
        if enabled:
            subprocess.run(["rc-update","del",SERVICE.name,"default"],check=False,timeout=30)
        for p in reversed(created):
            p.unlink(missing_ok=True)
        if changed:
            atomic(SOURCE,original,stat.S_IMODE(sinfo.st_mode),sinfo.st_uid,sinfo.st_gid)
            atomic(ROUTER,launcher,stat.S_IMODE(rinfo.st_mode),rinfo.st_uid,rinfo.st_gid)
            run("rc-service","sirus-ai-input","restart",timeout=90)
        print("Rolled back newly installed Gentoo listener/relay; database and GPU worker untouched.")
        raise

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--install",action="store_true",required=True)
    p.add_argument("--expected-host-fingerprint",required=True)
    args=p.parse_args()
    if not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}",args.expected_host_fingerprint):
        p.error("Provide the verified ED25519 host-key fingerprint")
    try: install(args.expected_host_fingerprint)
    except (ValueError,OSError,subprocess.SubprocessError) as e:
        raise SystemExit("STOP: "+str(e))

if __name__=="__main__":
    main()
