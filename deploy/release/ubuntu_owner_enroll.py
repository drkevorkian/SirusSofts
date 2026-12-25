#!/usr/bin/env python3
"""Resumable root-only production owner mailbox enrollment; never deploys code."""
from __future__ import annotations
import argparse, fcntl, hashlib, json, os, pathlib, pwd, re, secrets, socket, ssl, stat, subprocess, sys, time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, HTTPSHandler, build_opener
P=pathlib.Path
LIVE=P("/usr/local/libexec/sirus-release"); CONF=P("/etc/sirus-remote-release"); ROOT=P("/var/lib/sirus-remote-release")
INV=P("/var/lib/sirussofts/release-inventory"); SERVICE="sirus-owner-release-mailbox.service"
HOST="ubuntu-primary"
HEX64=re.compile(r"[0-9a-f]{64}")
def check(x,why):
    if not x: raise RuntimeError(why)
def run(*args,read=False):
    return subprocess.run(args,check=True,stdout=subprocess.PIPE if read else None,timeout=45).stdout
def canon(obj):return json.dumps(obj,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode()
def directory(p,u,g,m):
    if not p.exists():p.mkdir(mode=m);os.chown(p,u,g);p.chmod(m)
    s=p.lstat();check(stat.S_ISDIR(s.st_mode) and (s.st_uid,s.st_gid,stat.S_IMODE(s.st_mode))==(u,g,m),"Unsafe directory: "+str(p))
def read(p,u,g,m):
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        s=os.fstat(f.fileno());check(stat.S_ISREG(s.st_mode) and s.st_nlink==1 and (s.st_uid,s.st_gid,stat.S_IMODE(s.st_mode))==(u,g,m) and 0<s.st_size<=32768,"Unsafe metadata: "+str(p));return f.read()
def put(p,data,u,g,m):
    if not p.exists():
        fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,m)
        with os.fdopen(fd,"wb") as f:os.fchown(f.fileno(),u,g);os.fchmod(f.fileno(),m);f.write(data);f.flush();os.fsync(f.fileno())
    check(read(p,u,g,m)==data,"Existing enrollment differs: "+str(p))
def account():
    try:a=pwd.getpwnam("sirusbridge")
    except KeyError:
        run("useradd","--system","--user-group","--home-dir","/nonexistent","--shell","/usr/sbin/nologin","sirusbridge");a=pwd.getpwnam("sirusbridge")
    check(a.pw_uid!=0 and a.pw_dir=="/nonexistent" and a.pw_shell=="/usr/sbin/nologin","Unexpected mailbox user")
    check(run("id","-Gn","sirusbridge",read=True).decode().strip()=="sirusbridge","Mailbox account has additional groups")
    check(run("passwd","-S","sirusbridge",read=True).decode().split()[1] in ("L","NP"),"Mailbox password must be locked");return a
def stage(a,cert,owner_key,fingerprint):
    for p,m in ((CONF,0o755),(ROOT,0o755),(INV,0o700)):directory(p,0,0,m)
    directory(ROOT/"owner-inbox",a.pw_uid,a.pw_gid,0o700);directory(ROOT/"outbox",0,a.pw_gid,0o750);directory(ROOT/"ubuntu-owner-ledger",0,0,0o700)
    directory(CONF/"empty-ca",0,0,0o755);check(not list((CONF/"empty-ca").iterdir()),"CA directory must be empty")
    check(hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.decode())).hexdigest()==fingerprint,"Certificate pin mismatch")
    put(CONF/"relay.crt",cert,0,0,0o644);put(CONF/"host.json",canon({"host":HOST}),0,0,0o644)
    key=CONF/"receipt.pem"
    if not key.exists():run("openssl","genpkey","-algorithm","ED25519","-out",str(key));key.chmod(0o600)
    keybytes=read(key,0,0,0o600)
    der=run("openssl","pkey","-in",str(key),"-pubout","-outform","DER",read=True)
    check(len(der)==44 and der[:12].hex()=="302a300506032b6570032100","Incorrect receipt key type")
    pub=der[12:].hex();check(pub!=owner_key,"Approval and receipt keys must be distinct")
    put(INV/"receipt.pem",keybytes,0,0,0o600)
    t=CONF/"node.token.staged"
    if not t.exists():put(t,secrets.token_hex(32).encode(),0,0,0o600)
    token=read(t,0,0,0o600).decode();check(HEX64.fullmatch(token),"Invalid local token")
    print("UBUNTU_NODE_TOKEN_SHA256="+hashlib.sha256(bytes.fromhex(token)).hexdigest(),flush=True)
    print("UBUNTU_RECEIPT_PUBLIC_KEY="+pub,flush=True)
    return token,pub
def native_observation():
    from ubuntu_release_inventory import native_projection, sign_local
    from source_executor import LOCK
    fd=os.open(LOCK,os.O_RDWR|os.O_NOFOLLOW|os.O_CREAT,0o600)
    try:
        deadline=time.monotonic()+45
        while True:
            try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);break
            except BlockingIOError:
                if time.monotonic()>=deadline:raise RuntimeError("Controller lock busy; rerun safely")
                time.sleep(1)
        p=native_projection(signer=lambda data:sign_local(data,CONF/"receipt.pem"),qualified=False)
    finally:os.close(fd)
    rows=p["body"]["components"]
    check(all(x["state"]=="idle" for x in rows),"Native release state requires review")
    return p
def diagnose():
    from website_native import LOCATIONS, RECOVERY, require_clear_recovery, directory_fd, capture, group_digest, require_scope
    from source_authority import AUTHORITY
    try:
        doc=json.loads(AUTHORITY.read_text());print("Authority:",doc.get("commit"),"groups:",list(doc.get("groups",{})))
        for group,where in LOCATIONS.items():
            try:
                if group=="CMS:website":
                    w=pwd.getpwnam("sirusweb");require_scope(w.pw_uid,w.pw_gid)
                require_clear_recovery(group,RECOVERY)
                fd=directory_fd(where)
                try: entries,_=capture(group,fd);group_digest(group,entries,complete=False)
                finally:os.close(fd)
                print(group,"PASS")
            except Exception as e:print(group,type(e).__name__,str(e))
    except Exception as e:print("Authority:",type(e).__name__,str(e))
def transport(url,token,pin):
    from urllib.parse import urlsplit
    from release_mailbox_client import Client,NoRedirect
    u=urlsplit(url);ctx=ssl.create_default_context(cafile=str(CONF/"relay.crt"))
    with socket.create_connection((u.hostname,u.port or 443),timeout=10) as sock:
        with ctx.wrap_socket(sock,server_hostname=u.hostname) as tls:
            check(hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest()==pin,"Remote TLS certificate pin mismatch")
    return Client(url,token,opener=build_opener(ProxyHandler({}),NoRedirect(),HTTPSHandler(context=ctx)))
def activate(a,url,pin,owner_key,token):
    from ubuntu_release_inventory import sign_local
    from owner_release_intent import verify
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from release_inventory import DOMAIN
    client=transport(url,token,pin)
    check(client.exchange("pull")=={"active_id":None,"offer":None},"Peer has unresolved request")
    try:client.exchange("status")
    except HTTPError as e:check(e.code==403,"Unexpected sender-operation response")
    else:raise RuntimeError("Node accepted sender operation")
    # Authenticated inventory proof before enabling any source authority.
    try:p=native_observation()
    except Exception as e:diagnose();raise RuntimeError("Native inventory refused: "+str(e)) from e
    der=run("openssl","pkey","-in",str(CONF/"receipt.pem"),"-pubout","-outform","DER",read=True)
    Ed25519PublicKey.from_public_bytes(der[12:]).verify(bytes.fromhex(p["signature"]),DOMAIN+canon(p["body"]))
    check(client.exchange("inventory",packet=p)=={"ok":True},"Relay rejected signed inventory")
    # This report contains no deployment request and is deliberately unqualified.
    # Native application scope, recovery state, role isolation, and peer signature
    # are independent prerequisites. Write only exact existing marker identities.
    put(CONF/"owner-intent.json",canon({"schema":1,"host":HOST,"public_key":owner_key,"qualification":"native_owner_intent_verified"}),0,0,0o600)
    put(INV/"qualified.json",canon({"schema":1,"host":HOST,"qualification":"native_release_inventory_verified"}),0,0,0o600)
    put(CONF/"owner-mailbox.json",canon({"schema":1,"host":HOST,"qualification":"native_owner_mailbox_verified","url":url,"token":token}),a.pw_uid,a.pw_gid,0o600)
    drop=P("/etc/systemd/system")/(SERVICE+".d");directory(drop,0,0,0o755)
    put(drop/"relay.conf",("[Service]\nEnvironment=SSL_CERT_FILE="+str(CONF/"relay.crt")+"\nEnvironment=SSL_CERT_DIR="+str(CONF/"empty-ca")+"\n").encode(),0,0,0o644)
    run("systemctl","daemon-reload");run("systemctl","enable","--now",SERVICE);run("systemctl","is-active","--quiet",SERVICE)
    print("PASS native production mailbox active; independent CMS approval remains required")
def main():
    q=argparse.ArgumentParser();modes=q.add_mutually_exclusive_group(required=True);modes.add_argument("--stage",action="store_true");modes.add_argument("--activate",action="store_true");modes.add_argument("--install",action="store_true")
    q.add_argument("--certificate",type=P,required=True);q.add_argument("--pin",required=True);q.add_argument("--owner-public",required=True);q.add_argument("--url",required=True)
    args=q.parse_args()
    check(os.geteuid()==0 and HEX64.fullmatch(args.pin) and HEX64.fullmatch(args.owner_public),"Root and exact public pins required")
    from urllib.parse import urlsplit
    u=urlsplit(args.url);check(u.scheme=="https" and u.hostname and not u.username and not u.password and u.path=="/mailbox/v1" and not u.query and not u.fragment,"Expected fixed TLS mailbox endpoint")
    sys.path.insert(0,str(LIVE))
    from source_executor import check_host
    check_host(HOST)
    a=account();token,_=stage(a,args.certificate.read_bytes(),args.owner_public,args.pin)
    if args.stage or args.install:
        transport(args.url,token,args.pin)
        print("PASS pinned TLS; no service activated")
        try:p=native_observation();print("PASS native inventory",[(x["component"],x["state"]) for x in p["body"]["components"]])
        except Exception as e:
            print("NATIVE INVENTORY BLOCKED:",str(e));diagnose()
            if args.install:raise RuntimeError("Native inventory is not qualified") from e
            return
        if args.install:
            print("Waiting for neutral relay registration (rerun this same command to resume)",flush=True)
            deadline=time.monotonic()+600
            while time.monotonic()<deadline:
                try:
                    client=transport(args.url,token,args.pin)
                    client.exchange("pull");break
                except (OSError,ValueError,HTTPError):time.sleep(15)
            else:raise RuntimeError("Relay enrollment pending; safe to rerun this command")
            activate(a,args.url,args.pin,args.owner_public,token)
    else:activate(a,args.url,args.pin,args.owner_public,token)
if __name__=="__main__":
    try:main()
    except Exception as e:raise SystemExit("Enrollment stopped: "+type(e).__name__+": "+str(e))
