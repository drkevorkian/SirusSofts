#!/usr/bin/env python3
"""Root-only reconciliation of a proven zero-move AI frontend rollback."""
import argparse,fcntl,hashlib,json,os,re,stat,subprocess,sys,tempfile,time
from pathlib import Path
LIVE=Path("/usr/local/libexec/sirus-release")
ROOT=Path("/var/lib/sirus-remote-release")
CONF=Path("/etc/sirus-remote-release")
HOST="ubuntu-primary"; GROUP="AI:frontend"
OLD="1f6d819d66f39a26b140f3184a847dea6dfb7b5c7c432657800823546e121cfd"
NEW="255db0c5b021abe95a2db1a7682d0e0bff025d62a6124d93f07c28d4e59f0f0e"
DOMAIN=b"source-release-reconciliation-v1\x00"
def sha(raw):return hashlib.sha256(raw).hexdigest()
def require(ok,msg):
    if not ok:raise RuntimeError(msg)
def private(path,mode=0o600):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        s=os.fstat(f.fileno());require(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and stat.S_IMODE(s.st_mode)==mode and 0<s.st_size<=65536,"Unsafe root evidence file: "+str(path))
        raw=f.read(65537);require(len(raw)==s.st_size,"Evidence changed");return raw
def atomic(path,raw,mode):
    fd,tmp=tempfile.mkstemp(prefix=".reviewed-ai-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as f:
            os.fchmod(f.fileno(),mode);f.write(raw);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
def validate_journal(j,intent,plan):
    require(j["id"]==plan and j["group"]==GROUP and j["commit"]==intent["commit"] and j["baseline_sha256"]==intent["baseline_sha256"] and j["target_sha256"]==intent["target_sha256"],"Journal identity differs")
    require(j["state"]=="rolled_back" and j["moves"]==[] and j["failed_phase"]=="managed-file-swap" and j["intent"]==["old","TEMML_LICENSE.txt"],"Not the exact zero-move rollback")
def main():
    p=argparse.ArgumentParser();p.add_argument("--request",required=True);p.add_argument("--replacement",type=Path,required=True);a=p.parse_args()
    require(os.geteuid()==0 and re.fullmatch("[0-9a-f]{64}",a.request),"Native production root and exact request required")
    sys.path.insert(0,str(LIVE))
    from source_executor import LOCK,check_host
    from ubuntu_controller import database_helper
    from ubuntu_release_inventory import sign_local
    from owner_release_intent import verify,digest,RECEIPT_DOMAIN
    from release_mailbox_client import read_file
    from remote_protocol import canonical
    from site_transaction import capture,directory_fd,record
    from source_bundles import digest as group_digest
    from website_native import runtime_for,LOCATIONS,RECOVERY
    from cryptography.hazmat.primitives.serialization import load_pem_private_key
    import pwd
    check_host(HOST)
    replacement=a.replacement.read_bytes();require(sha(replacement)==NEW,"Replacement source pin differs")
    compile(replacement,"site_transaction.py","exec")
    live=LIVE/"site_transaction.py";old=private(live,0o700);require(sha(old) in (OLD,NEW),"Unexpected installed transaction module")
    fd=os.open(LOCK,os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        require(database_helper("bootstrap-status").get("pending")==0,"CMS queue not idle")
        row=json.loads(private(ROOT/"ubuntu-owner-ledger"/(a.request+".json")))
        body=row["body"];intent=body["intent"];plan=row["plan_id"]
        require(body["id"]==a.request and intent["host"]==HOST and intent["component"]==GROUP and re.fullmatch("[0-9a-f]{32}",plan) and row["admission_status"]=="bound_to_independently_approved_cms_request","Native owner binding differs")
        config=json.loads(private(CONF/"owner-intent.json"))
        inbound=read_file(ROOT/"owner-inbox"/(a.request+".json"),pwd.getpwnam("sirusbridge").pw_uid,0o600,4096)
        approved,_=verify(canonical(inbound),HOST,bytes.fromhex(config["public_key"]),allowed_hosts={HOST})
        require(approved==body,"Original owner proof differs")
        receipt=read_file(ROOT/"outbox"/("owner-"+a.request+".json"),0,0o640,8192)
        rb=receipt["body"]
        require(receipt==row["receipt"] and rb["id"]==a.request and rb["host"]==HOST and rb["state"]=="interrupted" and rb["intent_sha256"]==digest(intent),"Interrupted receipt differs")
        pub=load_pem_private_key(private(CONF/"receipt.pem"),None).public_key()
        pub.verify(bytes.fromhex(receipt["signature"]),RECEIPT_DOMAIN+canonical(rb))
        run=RECOVERY/plan;require(not run.is_symlink(),"Unsafe recovery directory")
        journal=run/"journal.json";prior=private(journal);j=json.loads(prior)
        before=run/"journal-before-zero-move-reconciliation.json"
        if j.get("intent") is None:
            original=private(before);validate_journal(json.loads(original),intent,plan)
            require(j.get("reconciled_from_sha256")==sha(original),"Missing earlier reviewed journal")
        else:validate_journal(j,intent,plan);original=prior
        require(not list((run/"detached").iterdir()),"Unexpected detached file")
        for where in (LOCATIONS[GROUP],run/"baseline"):
            root=directory_fd(where)
            try:entries,_=capture(GROUP,root)
            finally:os.close(root)
            require(group_digest(GROUP,entries,complete=False)==intent["baseline_sha256"],"Current or preserved baseline differs")
        require(runtime_for(GROUP,{"id":row["request_id"],"action":"apply"},database_helper).health(),"Restored frontend health failed")
        # Preserve original evidence and approval receipts, never edit them.
        if not before.exists():
            ofd=os.open(before,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            with os.fdopen(ofd,"wb") as f:f.write(original);f.flush();os.fsync(f.fileno())
        if sha(old)==OLD:
            backup=Path(tempfile.mkdtemp(prefix="ai-transaction-before-",dir="/root"))
            (backup/"site_transaction.py").write_bytes(old);(backup/"site_transaction.py").chmod(0o600)
            atomic(live,replacement,0o700)
        j["intent"]=None;j["reconciled_from_sha256"]=sha(original);record(journal,j)
        checked=int(time.time())
        proof={"schema":1,"id":a.request,"host":HOST,"state":"rolled_back","checked_at":checked,
               "intent_sha256":digest(intent),"receipt_sha256":sha(canonical(receipt)),
               "baseline_sha256":intent["baseline_sha256"],"journal_sha256":sha(private(journal))}
        packet={"body":proof,"signature":sign_local(DOMAIN+canonical(proof),CONF/"receipt.pem")}
        atomic(run/"rollback-reconciliation.json",canonical(packet),0o600)
        print("PASS restored original baseline and live frontend health; original interrupted receipt preserved",flush=True)
        print("RECOVERY_PROOF="+canonical(packet).decode(),flush=True)
    subprocess.run(["systemctl","restart","sirus-release-controller.service"],check=True,timeout=45)
    subprocess.run(["systemctl","is-active","sirus-release-controller.service"],check=True,timeout=15)
if __name__=="__main__":
    try:main()
    except Exception as e:raise SystemExit("Rollback reconciliation refused: "+str(e)) from None
