import os
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import remote_bridge as bridge
import remote_protocol as rp

class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.inbox=self.root/"inbox";self.inbox.mkdir(mode=0o700)
        self.outbox=self.root/"outbox";self.outbox.mkdir(mode=0o750)
        self.host="gentoo-home";self.key=b"K"*32
        self.request={"id":"a"*32,"plan_id":"b"*32,"host":self.host,"component":"JARVIS:runtime",
                      "commit":"c"*40,"target_sha256":"d"*64,"baseline_sha256":"e"*64,
                      "action":"apply","issued_at":100,"expires_at":200}
    def test_verified_delivery_is_idempotent_and_conflicting_bytes_refused(self):
        sig=rp.sign(self.request,self.key)
        one=bridge.deliver(self.inbox,self.request,sig,self.host,self.key,now=101)
        two=bridge.deliver(self.inbox,self.request,sig,self.host,self.key,now=101)
        self.assertEqual(one,two)
        self.assertEqual(one.stat().st_nlink,1)
        changed=dict(self.request,commit="f"*40)
        with self.assertRaises(rp.RemoteReleaseError):
            bridge.deliver(self.inbox,changed,rp.sign(changed,self.key),self.host,self.key,now=101)
        with self.assertRaises(rp.RemoteReleaseError):
            bridge.deliver(self.inbox,self.request,"0"*64,self.host,self.key,now=101)
    def test_late_receipt_reconciled_without_new_claim(self):
        receipt={"id":self.request["id"],"host":self.host,"state":"verified"}
        path=self.outbox/(self.request["id"]+".json")
        path.write_bytes(rp.canonical({"receipt":receipt,"signature":"a"*128}));path.chmod(0o640)
        calls=[]
        def send(host,key,op,**kwargs):
            calls.append(op)
            if op=="receipt":return {"ok":True,"host":host,"id":receipt["id"]}
            return {"ok":True,"host":host,"request":None}
        self.assertEqual(bridge.poll(self.host,self.key,self.root,send=send,root_uid=os.getuid(),now=201)["state"],"idle")
        self.assertEqual(calls,["receipt","claim"])
        calls.clear()
        bridge.poll(self.host,self.key,self.root,send=send,root_uid=os.getuid(),now=202)
        self.assertEqual(calls,["claim"])
