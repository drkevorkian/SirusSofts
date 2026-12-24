import importlib.util
import unittest
import os
import tempfile
from pathlib import Path

spec=importlib.util.spec_from_file_location("refresh", Path(__file__).with_name("ip-apply.py"))
m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
class Fake:
    def __init__(self, rows, fail=False):
        self.rows=list(rows); self.calls=[]; self.fail=fail
    def __call__(self,*args):
        self.calls.append(args)
        if args[0]=="status":
            return "Status: active\n"+"\n".join(f"[{i+1:2}] 22/tcp ALLOW IN {a}"+(" # sirus-ip-sync" if tag else "") for i,(a,tag) in enumerate(self.rows))
        if args[0]=="insert":
            if self.fail: raise RuntimeError("failed")
            self.rows.append((args[4],True))
        elif args[:2]==("--force","delete"):
            self.rows.remove((args[4],True))
        else: raise AssertionError(args)
class Test(unittest.TestCase):
    def test_rotate(self):
        f=Fake([("8.8.8.8",True),("1.0.0.1",False)])
        self.assertEqual(m.refresh("9.9.9.9",f),"PASS SSH address current")
        self.assertEqual(f.rows,[("1.0.0.1",False),("9.9.9.9",True)])
    def test_no_change(self):
        f=Fake([("8.8.8.8",True)])
        m.refresh("8.8.8.8",f); self.assertTrue(all(c[0]=="status" for c in f.calls))
    def test_failed_insert(self):
        f=Fake([("8.8.8.8",True)],True)
        with self.assertRaises(RuntimeError): m.refresh("9.9.9.9",f)
        self.assertEqual(f.rows,[("8.8.8.8",True)])
    def test_bad_input(self):
        for value in ("0.0.0.0","127.0.0.1","192.168.1.1","0.0.0.0/0","8.8.8.8;id","224.0.0.1","239.1.1.1","240.0.0.1"):
            f=Fake([])
            with self.assertRaises(ValueError): m.refresh(value,f)
            self.assertEqual(f.calls,[])
    def test_ambiguous(self):
        f=Fake([("8.8.8.8",True),("8.8.8.8",False)])
        with self.assertRaises(RuntimeError): m.refresh("9.9.9.9",f)
        self.assertEqual(len(f.calls),1)
    def test_manual_new(self):
        f=Fake([("8.8.8.8",True),("9.9.9.9",False)])
        m.refresh("9.9.9.9",f); self.assertEqual(f.rows,[("9.9.9.9",False)])
    def test_unsafe_lock_permissions_and_links(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"lock"
            fd=os.open(p,os.O_CREAT|os.O_RDWR,0o600)
            with os.fdopen(fd,"r+") as f:
                m.require_safe_lock(f)
                p.chmod(0o644)
                with self.assertRaises(RuntimeError): m.require_safe_lock(f)
                p.chmod(0o600)
                os.link(p,Path(d)/"alias")
                with self.assertRaises(RuntimeError): m.require_safe_lock(f)
    def test_inactive(self):
        with self.assertRaises(RuntimeError): m.parse("Status: inactive")
if __name__=="__main__": unittest.main()
