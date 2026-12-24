import os
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import remote_protocol as rp
import remote_bridge as bridge
import remote_runner as runner

class RunnerTests(unittest.TestCase):
    def test_root_ledger_and_signed_receipt_path(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            inbox=root/"inbox";inbox.mkdir(mode=0o700)
            outbox=root/"outbox";outbox.mkdir(mode=0o750)
            state=root/"state";state.mkdir(mode=0o700)
            ledger=rp.LocalLedger(state/"releases.db","gentoo-home")
            try:
                req={"id":"a"*32,"plan_id":"b"*32,"host":"gentoo-home",
                  "component":"JARVIS:runtime","commit":"c"*40,"target_sha256":"d"*64,
                  "baseline_sha256":"e"*64,"action":"apply","issued_at":100,"expires_at":200}
                key=b"K"*32
                bridge.deliver(inbox,req,rp.sign(req,key),req["host"],key,now=101)
                calls=[]
                kwargs=dict(bridge_uid=os.getuid(),bridge_gid=os.getgid(),
                        authorize=lambda request:True,execute=lambda request:(calls.append(request) or {"state":"verified"}),
                        signer=lambda receipt:"a"*128,root_uid=os.getuid(),now=101)
                receipt=runner.process_once(req["host"],key,ledger,root,**kwargs)
                self.assertEqual(receipt["state"],"verified")
                envelope=bridge.read_object(outbox/(req["id"]+".json"),os.getuid(),0o640,4096)
                self.assertEqual(envelope["receipt"],receipt)
                self.assertEqual(envelope["signature"],"a"*128)
                self.assertIsNone(runner.process_once(req["host"],key,ledger,root,**kwargs))
                self.assertEqual(len(calls),1)
            finally:ledger.db.close()

    def test_real_ed25519_signature_and_tampered_receipt(self):
        with tempfile.TemporaryDirectory() as temp:
            base=Path(temp);key=base/"private.pem";pub=base/"public.pem"
            subprocess.run(["/usr/bin/openssl","genpkey","-algorithm","ED25519","-out",str(key)],check=True,capture_output=True)
            key.chmod(0o600)
            subprocess.run(["/usr/bin/openssl","pkey","-in",str(key),"-pubout","-out",str(pub)],check=True,capture_output=True)
            receipt={"id":"a"*32,"state":"verified"}
            sig=runner.receipt_signature(receipt,key=key,owner=os.getuid())
            signature=base/"sig";signature.write_bytes(bytes.fromhex(sig))
            message=base/"msg"
            def verify(value):
                message.write_bytes(rp.canonical(value))
                return subprocess.run(["/usr/bin/openssl","pkeyutl","-verify","-rawin","-pubin","-inkey",str(pub),"-sigfile",str(signature),"-in",str(message)],capture_output=True).returncode
            self.assertEqual(verify(receipt),0)
            self.assertNotEqual(verify(dict(receipt,state="rolled_back")),0)
            key.chmod(0o644)
            with self.assertRaises(rp.RemoteReleaseError):
                runner.receipt_signature(receipt,key=key,owner=os.getuid())
