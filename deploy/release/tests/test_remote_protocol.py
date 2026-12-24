import tempfile
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import remote_protocol as rp

class RemoteProtocolTests(unittest.TestCase):
    def setUp(self):
        self.req={"id":"a"*32,"plan_id":"b"*32,"host":"gentoo-home",
                  "component":"JARVIS:runtime","commit":"c"*40,"target_sha256":"d"*64,
                  "baseline_sha256":"e"*64,"action":"apply","issued_at":100,"expires_at":200}
        self.key=b"K"*32
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.ledger=rp.LocalLedger(Path(self.tmp.name)/"releases.db","gentoo-home")
        self.addCleanup(self.ledger.db.close)

    def test_channel_host_and_exact_fields(self):
        raw=rp.canonical(self.req);sig=rp.sign(self.req,self.key)
        self.assertEqual(rp.receive(raw,sig,self.key,"gentoo-home",now=101),self.req)
        with self.assertRaises(rp.RemoteReleaseError):
            rp.receive(raw,sig,self.key,"ubuntu-org",now=101)
        with self.assertRaises(rp.RemoteReleaseError):
            rp.receive(raw,sig,b"X"*32,"gentoo-home",now=101)
        with self.assertRaises(rp.RemoteReleaseError):
            rp.receive(raw+b" ",sig,self.key,"gentoo-home",now=101)
        for change in ({"command":"rm -rf /"},{"component":"../../root"},{"expires_at":10000}):
            with self.assertRaises(rp.RemoteReleaseError):
                rp.validate(dict(self.req,**change),"gentoo-home",now=101)

    def test_transport_auth_does_not_grant_source_approval(self):
        calls=[]
        result=self.ledger.run(self.req,authorize=lambda q:False,
                       execute=lambda q:calls.append(q),now=101)
        self.assertEqual(result["state"],"failed")
        self.assertEqual(calls,[])

    def test_same_request_replay_and_plan_alias_do_not_execute_twice(self):
        calls=[]
        def execute(q):calls.append(q);return {"state":"verified"}
        for i in range(2):
            r=self.ledger.run(self.req,authorize=lambda q:True,execute=execute,now=101)
            self.assertEqual(r["state"],"verified")
        self.assertEqual(len(calls),1)
        with self.assertRaises(rp.RemoteReleaseError):
            self.ledger.run(dict(self.req,id="f"*32),authorize=lambda q:True,execute=execute,now=101)
        with self.assertRaises(rp.RemoteReleaseError):
            self.ledger.run(dict(self.req,commit="f"*40),authorize=lambda q:True,execute=execute,now=101)
        self.assertEqual(len(calls),1)

    def test_interruption_is_not_retried(self):
        class Interrupted(BaseException):pass
        def interrupted(q):raise Interrupted
        with self.assertRaises(Interrupted):
            self.ledger.run(self.req,authorize=lambda q:True,execute=interrupted,now=101)
        self.ledger.recover(now=102)
        r=self.ledger.run(self.req,authorize=lambda q:True,execute=lambda q:{"state":"verified"},now=103)
        self.assertEqual(r["state"],"interrupted")

    def test_rollback_requires_verified_local_plan(self):
        rollback=dict(self.req,id="f"*32,action="rollback")
        with self.assertRaises(rp.RemoteReleaseError):
            self.ledger.run(rollback,authorize=lambda q:True,execute=lambda q:{"state":"rolled_back"},now=101)
        self.ledger.run(self.req,authorize=lambda q:True,execute=lambda q:{"state":"verified"},now=101)
        self.assertEqual(self.ledger.run(rollback,authorize=lambda q:True,
                         execute=lambda q:{"state":"rolled_back"},now=102)["state"],"rolled_back")
