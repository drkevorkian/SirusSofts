import json
import os
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import org_native as org
import remote_protocol as protocol

class Pkg:
    def __init__(self,name,old,new,archive="resolute-security",origin="Ubuntu",trusted=True):
        self.name=name
        self.installed=SimpleNamespace(version=old) if old else None
        self.candidate=SimpleNamespace(version=new,origins=[SimpleNamespace(origin=origin,archive=archive,trusted=trusted)])
        self.is_upgradable=bool(old and old!=new)
        self.marked_upgrade=False;self.marked_delete=False;self.marked_downgrade=False
    def mark_upgrade(self):self.marked_upgrade=True

class Cache:
    def __init__(self,packages,extra=None,commit=True):
        self.packages={p.name:p for p in packages}
        self.extra=extra;self.success=commit;self.commits=0
    def __iter__(self):return iter(self.packages.values())
    def __getitem__(self,name):return self.packages[name]
    def get_changes(self):return [p for p in self if p.marked_upgrade]+([self.extra] if self.extra else [])
    def commit(self):self.commits+=1;return self.success

class OrgTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"package-operation.json"
        self.doc={"codename":"resolute","commit":"a"*40}
        self.cache=Cache([Pkg("libc6","2.43-2ubuntu2.8","2.43-2ubuntu2.9"),
                          Pkg("locales","2.43-2ubuntu2.8","2.43-2ubuntu2.9")])
    def factory(self):return self.cache
    def request(self):
        r=org.inventory(policy=lambda:self.doc,cache_factory=self.factory,journal=self.path)[0]
        return {"id":"a"*32,"plan_id":"b"*32,"host":org.HOST,"action":"apply","issued_at":100,"expires_at":200,
                **{k:r[k] for k in ("component","commit","target_sha256","baseline_sha256")}}
    def test_only_actual_ubuntu_security_origins(self):
        rows=org.plan(Cache([
            Pkg("libc6","1","2"),Pkg("apt","1","2","resolute-updates"),
            Pkg("docker-ce","1","2","resolute","Docker"),Pkg("linux-image-virtual","1","2"),
            Pkg("other","1","2",trusted=False)]),"resolute")
        self.assertEqual(rows,[["libc6","1","2"]])
    def test_resolver_widening_is_refused(self):
        extra=Pkg("new-dependency",None,"2")
        with self.assertRaises(protocol.RemoteReleaseError):
            org.plan(Cache([Pkg("libc6","1","2")],extra),"resolute")
    def test_execute_exact_package_versions_and_reboot(self):
        request=self.request()
        after=Cache([Pkg("libc6","2.43-2ubuntu2.9","2.43-2ubuntu2.9"),
                     Pkg("locales","2.43-2ubuntu2.9","2.43-2ubuntu2.9")])
        caches=iter([self.cache,after])
        result=org.execute(request,policy=lambda:self.doc,cache_factory=lambda:next(caches),
                           journal=self.path,health=lambda:True,reboot=lambda:True)
        self.assertEqual(result,{"state":"verified","reboot_required":True})
        self.assertEqual(self.cache.commits,1)
        self.assertEqual(json.loads(self.path.read_text())["state"],"verified")
    def test_wrong_plan_refuses_before_commit(self):
        request=self.request();request["target_sha256"]="0"*64
        with self.assertRaises(protocol.RemoteReleaseError):
            org.execute(request,policy=lambda:self.doc,cache_factory=self.factory,journal=self.path,health=lambda:True)
        self.assertEqual(self.cache.commits,0); self.assertFalse(self.path.exists())
    def test_partial_failure_blocks_future_inventory(self):
        request=self.request();self.cache.success=False
        with self.assertRaises(protocol.RemoteReleaseError):
            org.execute(request,policy=lambda:self.doc,cache_factory=self.factory,journal=self.path,health=lambda:True)
        self.assertEqual(json.loads(self.path.read_text())["state"],"started")
        with self.assertRaises(protocol.RemoteReleaseError):
            org.inventory(policy=lambda:self.doc,cache_factory=self.factory,journal=self.path)
        self.assertEqual(self.cache.commits,1)
    def test_package_rollback_never_admitted(self):
        request=self.request();request["action"]="rollback"
        with self.assertRaises(protocol.RemoteReleaseError):protocol.validate(request,org.HOST,now=101)
    def test_ledger_reboot_status(self):
        request=self.request()
        state=Path(self.tmp.name)/"state";state.mkdir(mode=0o700)
        ledger=protocol.LocalLedger(state/"ops.sqlite3",org.HOST)
        try:
            receipt=ledger.run(request,authorize=lambda r:True,execute=lambda r:{"state":"verified","reboot_required":True},now=101)
            self.assertEqual(receipt["result_code"],"ok_reboot_required")
        finally:ledger.db.close()
