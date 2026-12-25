"""Local Ubuntu owner-intent / independently approved CMS request correlation.

No CMS queue creation, approval, password handling or privilege delegation.
The existing controller holds its exclusive release lock over all calls.
"""
import os
import pwd
import stat
import tempfile
import time
from pathlib import Path

from owner_release_intent import verify, digest, RECEIPT_DOMAIN, SIG, MAX_PROOF
from remote_protocol import HEX32, HEX64, RemoteReleaseError, canonical
from ubuntu_release_inventory import GROUPS, read_private_json, private_dir, sign_local, native_projection, PRIVATE

HOST = "ubuntu-primary"
ROOT = Path("/var/lib/sirus-remote-release")
CONFIG = Path("/etc/sirus-remote-release/owner-intent.json")
RECEIPT = CONFIG.with_name("receipt.pem")
QUALIFICATION = "native_owner_intent_verified"


def safe_directory(path, uid, mode, gid=None):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != uid
            or stat.S_IMODE(info.st_mode) != mode
            or (gid is not None and info.st_gid != gid)):
        raise RemoteReleaseError("Unsafe local Ubuntu owner bridge directory")


def atomic(path, data, uid, gid, mode):
    raw = canonical(data)
    if len(raw) > 8192:
        raise RemoteReleaseError("Owner bridge record too large")
    fd, name = tempfile.mkstemp(prefix=".owner-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchown(stream.fileno(), uid, gid)
            os.fchmod(stream.fileno(), mode)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        parent = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def matches(body, request, plan, now):
    row = body["intent"]
    return (request.get("host") == HOST and request.get("action") == "apply"
            and isinstance(request.get("id"), str) and HEX32.fullmatch(request["id"])
            and isinstance(request.get("plan_id"), str) and HEX32.fullmatch(request["plan_id"])
            and plan.get("id") == request["plan_id"] and plan.get("host") == HOST
            and plan.get("state") == "approved"
            and type(plan.get("approved_at")) is int and 0 <= now-plan["approved_at"] <= 86400
            and body["approved_at"] <= now <= body["expires_at"]
            and (row["component"], row["commit"], row["baseline_sha256"], row["target_sha256"])
            == (plan.get("source_path"), plan.get("commit_sha"),
                plan.get("baseline_sha256"), plan.get("target_sha256")))


class Bridge:
    def __init__(self, root, *, owner, bridge_uid, bridge_gid, key, signer, backups,
                 installed, now=lambda: int(time.time())):
        self.root, self.owner, self.gid = root, owner, bridge_gid
        self.bridge_uid, self.key, self.signer = bridge_uid, key, signer
        self.backups, self.installed, self.now = backups, installed, now
        self.inbox, self.outbox, self.ledger = (root/"owner-inbox",root/"outbox",root/"ubuntu-owner-ledger")
        # The root parent prevents an unprivileged delivery account from replacing
        # the inbox, ledger or receipt directories between checks.
        safe_directory(root, owner, 0o755)
        safe_directory(self.inbox, bridge_uid, 0o700)
        safe_directory(self.outbox, owner, 0o750, bridge_gid)
        safe_directory(self.ledger, owner, 0o700)

    def publish_transport_inventory(self, *, directory=PRIVATE, projector=native_projection):
        """Explicitly qualified, root-observed inventory for the existing mailbox."""
        safe_directory(self.outbox, self.owner, 0o750, self.gid)
        output = self.outbox/"release-inventory.json"
        try:
            private_dir(directory, self.owner)
            marker=read_private_json(directory/"qualified.json",self.owner,1024)
            if marker != {"schema":1,"host":HOST,"qualification":"native_release_inventory_verified"}:
                raise RemoteReleaseError("Native inventory not qualified")
            proof=projector(signer=self.signer,qualified=True)
            atomic(output,proof,self.owner,self.gid,0o640)
            return True
        except (OSError,ValueError,RuntimeError,KeyError):
            output.unlink(missing_ok=True)
            return False

    def observe(self):
        """Record a verified owner offer as awaiting independent CMS admission.

        Neither receipt nor queue operation occurs while waiting. Expiration
        is evaluated by recover even if the transport stops replaying the offer.
        Root-owned records are retained to prevent a late offer from rearming.
        """
        observed = 0
        for path in sorted(self.inbox.glob("*.json")):
            if not HEX64.fullmatch(path.stem):
                continue
            output=self.ledger/(path.stem+".json")
            if output.exists():
                continue
            observed += 1
            if observed > 128:
                break
            try:
                packet = read_private_json(path,self.bridge_uid,MAX_PROOF)
                body,_ = verify(canonical(packet),HOST,self.key,allowed_hosts={HOST})
                if body["id"] != path.stem or self.now() < body["approved_at"]:
                    continue
                record = {"body":body,"request_id":None,"plan_id":None,
                          "bound_at":None,"receipt":None,
                          "admission_status":"awaiting_independent_cms_approval_and_queue"}
                atomic(output,record,self.owner,os.getegid(),0o600)
                print("Ubuntu coordinated release awaiting matching independent CMS approval and queue",flush=True)
            except (OSError,ValueError,RuntimeError,KeyError,TypeError):
                continue

    def bind(self, request, plan):
        """Correlate only the existing claimed request and separately approved plan."""
        now = self.now()
        candidates = []
        self.observe()
        for path in sorted(self.ledger.glob("*.json")):
            if not HEX64.fullmatch(path.stem):
                continue
            try:
                record=read_private_json(path,self.owner,8192)
                body=record["body"]
                if (path.stem != body["id"] or record["receipt"] is not None
                        or record["plan_id"] is not None or record["request_id"] is not None
                        or not matches(body,request,plan,now)
                        or (self.backups/plan["id"]).exists()):
                    continue
                candidates.append(body)
                if len(candidates)>1:
                    break
            except (OSError,ValueError,RuntimeError,KeyError,TypeError):
                continue
        if len(candidates) != 1:
            return None
        body = candidates[0]
        record = {"body":body, "request_id":request["id"], "plan_id":plan["id"],
                  "bound_at":now, "receipt":None,
                  "admission_status":"bound_to_independently_approved_cms_request"}
        path = self.ledger/(body["id"]+".json")
        atomic(path, record, self.owner, os.getegid(), 0o600)
        return path

    def evidence(self, record, *, execution_failed=False):
        """Root native plan journal, never CMS result_json or browser claims."""
        body, ident = record["body"], record["plan_id"]
        row = body["intent"]
        try:
            safe_directory(self.backups, self.owner, 0o700)
            safe_directory(self.backups/ident, self.owner, 0o700)
            journal = read_private_json(self.backups/ident/"journal.json", self.owner, 65536)
        except (OSError, ValueError, RuntimeError):
            return "failed" if execution_failed and not (self.backups/ident).exists() else "interrupted"
        if (not isinstance(journal,dict) or journal.get("id") != ident or journal.get("commit") != row["commit"]
                or journal.get("baseline_sha256") != row["baseline_sha256"]
                or journal.get("target_sha256") != row["target_sha256"]
                or type(journal.get("created_at")) is not int
                or not record["bound_at"] <= journal["created_at"] <= self.now()):
            return "interrupted"
        component = row["component"]
        if component in GROUPS:
            if journal.get("group") != component or journal.get("intent") is not None:
                return "interrupted"
        elif journal.get("host") != HOST or journal.get("path") != component:
            return "interrupted"
        state = journal.get("state")
        expected = row["target_sha256"] if state == "verified" else row["baseline_sha256"]
        if state in ("verified","rolled_back","preflight_failed"):
            try:
                if self.installed(component) != expected:
                    return "interrupted"
            except (OSError, ValueError, RuntimeError, KeyError):
                return "interrupted"
            return "failed" if state == "preflight_failed" else state
        return "interrupted"

    def complete(self, path, *, execution_failed=False):
        record = read_private_json(path, self.owner, 8192)
        body = record["body"]
        if path.stem != body["id"]:
            raise RemoteReleaseError("Conflicting native owner binding")
        packet = record["receipt"]
        if packet is None:
            if record["plan_id"] is None:
                if (record["request_id"] is not None or record["bound_at"] is not None
                        or self.now() <= body["expires_at"]):
                    raise RemoteReleaseError("Independent CMS admission still pending")
                # No root execution was bound. A signed negative admission
                # result releases the occupied mailbox without claiming install.
                state="failed"
                record["admission_status"]="expired_without_independent_cms_request"
            else:
                if not HEX32.fullmatch(record["plan_id"]):
                    raise RemoteReleaseError("Invalid native plan binding")
                state=self.evidence(record,execution_failed=execution_failed)
            proof = dict(schema=1,id=body["id"],host=HOST,
                         intent_sha256=digest(body["intent"]),state=state,
                         checked_at=self.now())
            signature = self.signer(RECEIPT_DOMAIN+canonical(proof))
            if not isinstance(signature,str) or not SIG.fullmatch(signature):
                raise RemoteReleaseError("Invalid local Ubuntu receipt signature")
            packet = {"body":proof,"signature":signature}
            record["receipt"] = packet
            atomic(path, record, self.owner, os.getegid(), 0o600)
        atomic(self.outbox/("owner-"+body["id"]+".json"),packet,self.owner,self.gid,0o640)
        return packet

    def recover(self):
        """Recover bound transactions; never replay or expire a valid pending offer."""
        self.observe()
        for path in sorted(self.ledger.glob("*.json")):
            if HEX64.fullmatch(path.stem):
                output = self.outbox/("owner-"+path.stem+".json")
                if not output.exists():
                    record=read_private_json(path,self.owner,8192)
                    if (record["receipt"] is None and record["plan_id"] is None
                            and self.now() <= record["body"]["expires_at"]):
                        continue
                    self.complete(path)


def installed_digest(component):
    from source_executor import ALLOWED
    from ubuntu_release_inventory import installed_digest as file_digest
    if component in GROUPS:
        from site_transaction import capture, directory_fd
        from website_adapter import LOCATIONS
        from source_bundles import digest as group_digest
        fd = directory_fd(LOCATIONS[component])
        try:
            entries,_ = capture(component,fd)
            return group_digest(component,entries,complete=False)
        finally:
            os.close(fd)
    return file_digest(Path(ALLOWED[HOST][component][0]))


def optional():
    """Root-only separately provisioned enrollment; absent configuration is off."""
    try:
        config = read_private_json(CONFIG, 0, 1024)
    except FileNotFoundError:
        return None
    if (set(config) != {"schema","host","public_key","qualification"}
            or type(config["schema"]) is not int or config["schema"] != 1
            or config["host"] != HOST or config["qualification"] != QUALIFICATION
            or not isinstance(config["public_key"],str) or not HEX64.fullmatch(config["public_key"])):
        raise RemoteReleaseError("Invalid Ubuntu owner intent enrollment")
    if os.geteuid() != 0:
        raise RemoteReleaseError("Ubuntu owner bridge requires local root")
    from source_executor import BACKUPS
    account = pwd.getpwnam("sirusbridge")
    return Bridge(ROOT,owner=0,bridge_uid=account.pw_uid,bridge_gid=account.pw_gid,
                  key=bytes.fromhex(config["public_key"]),signer=lambda raw:sign_local(raw,RECEIPT),
                  backups=BACKUPS, installed=installed_digest)
