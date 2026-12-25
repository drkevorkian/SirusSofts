"""Independent generic one-host owner release proof; no coordinator awareness."""
import hashlib
import json
import re
import time
from remote_protocol import (HOST_COMPONENTS,HEX32,HEX40,HEX64,MAX_LIFETIME,
                             RemoteReleaseError,canonical,validate)

DOMAIN=b"source-release-owner-intent-v1\x00"
RECEIPT_DOMAIN=b"source-release-receipt-v1\x00"
SIG=re.compile(r"[0-9a-f]{128}")
HOSTS={"gentoo-home","ubuntu-org"}
MAX_PROOF=4096

def digest(data):return hashlib.sha256(canonical(data)).hexdigest()

def match(value,pattern):return isinstance(value,str) and pattern.fullmatch(value) is not None

def verify(raw,host,key,*,allowed_hosts=HOSTS):
    """Validate only this role and component; no other host identities enter."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.exceptions import InvalidSignature
    if host not in allowed_hosts or type(raw) is not bytes or not 0<len(raw)<=MAX_PROOF or type(key) is not bytes or len(key)!=32:
        raise RemoteReleaseError("invalid local owner proof")
    try:
        packet=json.loads(raw)
        if (not isinstance(packet,dict) or canonical(packet)!=raw or set(packet)!={"body","signature"}
                or not match(packet["signature"],SIG)):raise RemoteReleaseError("invalid owner envelope")
        b=packet["body"]
        Ed25519PublicKey.from_public_bytes(key).verify(bytes.fromhex(packet["signature"]),DOMAIN+canonical(b))
        if (not isinstance(b,dict) or set(b)!={"schema","id","approval_id","approved_at","expires_at","intent"}
                or type(b["schema"]) is not int or b["schema"]!=1 or not match(b["id"],HEX64)
                or not match(b["approval_id"],HEX32) or type(b["approved_at"]) is not int or type(b["expires_at"]) is not int
                or not 0<b["expires_at"]-b["approved_at"]<=MAX_LIFETIME):
            raise RemoteReleaseError("invalid owner proof scope")
        row=b["intent"]
        if (not isinstance(row,dict) or set(row)!={"host","component","commit","baseline_sha256","target_sha256"}
                or row["host"]!=host or row["component"] not in HOST_COMPONENTS[host]
                or not match(row["commit"],HEX40) or not match(row["baseline_sha256"],HEX64)
                or not match(row["target_sha256"],HEX64) or row["baseline_sha256"]==row["target_sha256"]
                or digest({"approval_id":b["approval_id"],"intent":row})!=b["id"]):
            raise RemoteReleaseError("owner proof not assigned to this local component")
        # Deterministic, per-intent native IDs; no collisions across components
        # of one approval. Local ledger independently binds the full request.
        request=dict(id=b["id"][:32],plan_id=b["id"][32:],action="apply",
                     issued_at=b["approved_at"],expires_at=b["expires_at"],**row)
        validate(request,host,now=b["approved_at"])
        return b,request
    except (InvalidSignature,ValueError,TypeError,KeyError,RecursionError) as exc:
        raise RemoteReleaseError("owner proof refused") from exc

def process(raw,host,key,ledger,*,authorize,execute,sign_bytes,now=None):
    """Use existing root native ledger and source/maintenance adapter.

    Caller holds existing exclusive release lock. Recovery never repeats an
    interrupted request. A late duplicate can only recover an exact receipt.
    """
    b,request=verify(raw,host,key)
    now=int(time.time()) if now is None else now
    prior=ledger.receipt(request["id"])
    if prior is not None:
        record=ledger.db.execute("SELECT request_sha256 FROM releases WHERE id=? AND host=?",(request["id"],host)).fetchone()
        if not record or record[0]!=digest(request):
            raise RemoteReleaseError("conflicting native receipt identity")
        receipt=prior
    elif now>b["expires_at"]:
        receipt=ledger.refuse_expired(request,now=now)
    else:
        if now<b["approved_at"] or ledger.inventory_state()!="idle":
            raise RemoteReleaseError("not yet valid, busy or unresolved local release")
        # Existing adapter independently checks fixed source authority, exact
        # baseline and maintenance policy before executing. No remote callback.
        receipt=ledger.run(request,authorize=authorize,execute=execute)
    if (receipt["state"] not in ("verified","failed","interrupted")
            or receipt["id"]!=request["id"] or receipt["plan_id"]!=request["plan_id"]
            or receipt["host"]!=host or receipt["component"]!=request["component"]
            or receipt["action"]!="apply" or type(receipt["updated_at"]) is not int):
        raise RemoteReleaseError("no matched terminal native receipt")
    proof=dict(schema=1,id=b["id"],host=host,intent_sha256=digest(b["intent"]),
               state=receipt["state"],checked_at=receipt["updated_at"])
    signature=sign_bytes(RECEIPT_DOMAIN+canonical(proof))
    if not match(signature,SIG):raise RemoteReleaseError("invalid local signed receipt")
    return {"body":proof,"signature":signature}
