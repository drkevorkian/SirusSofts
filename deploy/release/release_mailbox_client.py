"""Outbound-only generic transport for a single enrolled node or sender."""
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler,ProxyHandler,Request,build_opener

MAX=32768
ID=re.compile(r"[a-f0-9]{64}")

class Refused(ValueError):pass

def canonical(x):
    return json.dumps(x,ensure_ascii=True,allow_nan=False,sort_keys=True,separators=(",",":")).encode("ascii")

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

class Client:
    def __init__(self,url,token,*,opener=None):
        u=urlsplit(url)
        if (u.scheme!="https" or not u.hostname or u.username or u.password or u.path!="/mailbox/v1"
                or u.query or u.fragment or not isinstance(token,str) or not ID.fullmatch(token)):
            raise Refused("fixed enrolled HTTPS mailbox required")
        self.url=url;self.token=token
        self.opener=opener or build_opener(ProxyHandler({}),NoRedirect())
    def exchange(self,op,**fields):
        raw=canonical(dict(op=op,**fields))
        if len(raw)>MAX:raise Refused("oversize transport request")
        req=Request(self.url,data=raw,method="POST",headers={"Authorization":"Bearer "+self.token,
                    "Content-Type":"application/json","User-Agent":"SourceReleaseMailbox/1","Cache-Control":"no-store"})
        with self.opener.open(req,timeout=12) as result:
            if result.status!=200 or result.geturl()!=self.url:raise Refused("mailbox transport refused")
            reply=result.read(MAX+1)
        if not 0<len(reply)<=MAX:raise Refused("invalid mailbox response length")
        doc=json.loads(reply)
        if not isinstance(doc,dict) or canonical(doc)!=reply:raise Refused("noncanonical mailbox response")
        return doc

def read_file(path,owner,mode,limit=MAX):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        st=os.fstat(stream.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_uid!=owner or st.st_nlink!=1
                or stat.S_IMODE(st.st_mode)!=mode or not 0<st.st_size<=limit):
            raise Refused("unsafe local transport file")
        raw=stream.read(limit+1)
        if len(raw)!=st.st_size:raise Refused("changed local packet")
        doc=json.loads(raw)
        if not isinstance(doc,dict) or canonical(doc)!=raw:raise Refused("invalid local packet")
        return doc

def put_file(path,packet,owner):
    info=path.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=owner or stat.S_IMODE(info.st_mode)!=0o700:
        raise Refused("unsafe local mailbox inbox")
    raw=canonical(packet)
    if not 0<len(raw)<=4096:raise Refused("invalid owner packet size")
    # Same signed request can be transported again harmlessly; never overwrite
    # differing bytes or a symlink at an existing identity.
    try:
        existing=read_file(path,owner,0o600,4096)
        if existing!=packet:raise Refused("conflicting local mailbox item")
        return
    except FileNotFoundError:pass
    fd,temp=tempfile.mkstemp(prefix=".release-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as stream:
            os.fchmod(stream.fileno(),0o600);stream.write(raw);stream.flush();os.fsync(stream.fileno())
        try:os.link(temp,path)
        except FileExistsError:
            if read_file(path,owner,0o600,4096)!=packet:raise Refused("conflicting concurrent mailbox item")
    finally:os.unlink(temp)

def node_once(client,host,root,*,owner,root_owner=0,now=None):
    """Unprivileged poll; only the existing root local runner may apply."""
    root=Path(root)
    now=int(time.time()) if now is None else now
    # Only fixed known local root-produced names are sent. Receipt is signed
    # by native runner; transport cannot manufacture a verified result.
    try:
        inv=read_file(root/"outbox"/"release-inventory.json",root_owner,0o640)
        if inv.get("body",{}).get("host")!=host:raise Refused("inventory role differs")
        observed=inv.get("body",{}).get("observed_at")
        if type(observed) is int and now-120<=observed<=now+5:
            client.exchange("inventory",packet=inv)
    except (OSError,ValueError):pass
    reply=client.exchange("pull")
    if set(reply)!={"offer","active_id"}:raise Refused("unexpected mailbox operation response")
    offer,active=reply["offer"],reply["active_id"]
    if active is not None and (not isinstance(active,str) or not ID.fullmatch(active)):
        raise Refused("invalid mailbox active identity")
    if offer is not None:
        b=offer.get("body") if isinstance(offer,dict) else None
        if (not isinstance(b,dict) or not isinstance(b.get("id"),str) or not ID.fullmatch(b["id"])
                or b["id"]!=active or not isinstance(b.get("intent"),dict) or b["intent"].get("host")!=host):
            raise Refused("offer is not for local host")
        put_file(root/"owner-inbox"/(b["id"]+".json"),offer,owner)
    # Bound each run. Historical receipts may be resent only if relay identifies
    # their id as active; the current pull is the sole untrusted offer identity.
    if active is not None:
        try:
            receipt=read_file(root/"outbox"/("owner-"+active+".json"),root_owner,0o640)
        except FileNotFoundError:
            # A node which was offline until after expiry still needs the
            # authentic proof to record a signed non-execution receipt.
            if offer is None:
                expired=client.exchange("pull_expired")
                if not isinstance(expired,dict) or set(expired)!={"expired_offer"}:
                    raise Refused("unexpected expired mailbox response")
                packet=expired["expired_offer"]
                if packet is not None:
                    body=packet.get("body") if isinstance(packet,dict) else None
                    if (not isinstance(body,dict) or body.get("id")!=active
                            or not isinstance(body.get("intent"),dict)
                            or body["intent"].get("host")!=host
                            or type(body.get("expires_at")) is not int
                            or body["expires_at"]>=now):
                        raise Refused("invalid expired proof routing")
                    put_file(root/"owner-inbox"/(active+".json"),packet,owner)
            return "pending"
        if receipt.get("body",{}).get("id")!=active or receipt.get("body",{}).get("host")!=host:
            raise Refused("native receipt identity differs")
        client.exchange("receipt",packet=receipt)
        return "reported"
    return "idle"

def node_enrollment(conf,uid):
    config=read_file(conf/"owner-mailbox.json",uid,0o600,4096)
    if set(config)!={"schema","qualification","host","url","token"} or type(config["schema"]) is not int or config["schema"]!=1 or config["qualification"]!="native_owner_mailbox_verified":
        raise Refused("node mailbox not qualified")
    # Fixed host enrollment is root-owned, never accepted from the relay.
    fd=os.open(conf/"host.json",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        st=os.fstat(stream.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or st.st_nlink!=1
                or stat.S_IMODE(st.st_mode)!=0o644 or not 0<st.st_size<=1024):
            raise Refused("invalid fixed node enrollment")
        raw=stream.read(1025)
        if len(raw)!=st.st_size:raise Refused("fixed node enrollment changed")
        fixed=json.loads(raw)
    if not isinstance(fixed,dict):raise Refused("invalid fixed node enrollment")
    host=config["host"]
    if set(fixed)!={"host"} or fixed.get("host")!=host or host not in {"ubuntu-primary","gentoo-home","ubuntu-org"}:
        raise Refused("node mailbox role differs from local enrollment")
    return fixed,config


def node_loop(client,host,root,*,uid,baseline,read_enrollment,poll=node_once,sleep=time.sleep):
    """Revocation or changed enrollment stops polling; no stale credentials."""
    while True:
        try:
            if read_enrollment()!=baseline:return
        except (OSError,ValueError,TypeError,KeyError):return
        try:poll(client,host,root,owner=uid)
        except (OSError,ValueError,TypeError,KeyError):pass
        sleep(10)


def run_node():
    """Operator-enrolled outbound-only bridge using fixed local paths."""
    import pwd
    if os.geteuid()==0 or pwd.getpwuid(os.geteuid()).pw_name!="sirusbridge":
        raise Refused("unprivileged node delivery account required")
    uid=os.geteuid()
    conf=Path("/etc/sirus-remote-release")
    read=lambda:node_enrollment(conf,uid)
    baseline=read()
    _,config=baseline
    client=Client(config["url"],config["token"])
    node_loop(client,config["host"],Path("/var/lib/sirus-remote-release"),
              uid=uid,baseline=baseline,read_enrollment=read)

if __name__=="__main__":
    try:run_node()
    except (OSError,ValueError,TypeError,KeyError):
        raise SystemExit("Node mailbox startup refused") from None
