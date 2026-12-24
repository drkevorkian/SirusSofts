import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
spec=importlib.util.spec_from_file_location("bootstrap_website",Path(__file__).resolve().parents[1]/"bootstrap-website.py")
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.j=self.root/"bootstrap.json"
        self.commit="a"*40
        self.plan={"cms":{"group":"CMS:website","commit":self.commit,
                         "baseline_sha256":"b"*64,"target_sha256":"c"*64},
                   "socket":{"baseline_sha256":"d"*64,"target_sha256":"e"*64}}
        self.events=[]
    def run_tx(self,handler=None):
        return m.transaction(self.commit,self.plan,journal=self.j,backups=self.root,
          group_handler=handler or (lambda r,p,queue:(self.events.append("cms") or {"state":"verified"})),
          install_socket=lambda r:(self.events.append("socket") or {"state":"verified"}),
          restore_socket=lambda r:(self.events.append("restore-socket") or {"state":"rolled_back"}),
          load=lambda *a:b"fixture",socket_health=lambda:True,cms_health=lambda q:True)
    def test_socket_then_complete_group(self):
        self.assertEqual(self.run_tx()["state"],"verified")
        self.assertEqual(self.events,["socket","cms"])
        with self.assertRaises(m.ReleaseError):self.run_tx()
    def test_cms_failure_restores_socket_blocks_reentry(self):
        def invalid(*args,**kwargs):raise m.ReleaseError("fixture")
        with self.assertRaises(m.ReleaseError):self.run_tx(invalid)
        self.assertEqual(self.events,["socket","restore-socket"])
        self.assertEqual(json.loads(self.j.read_text())["state"],"recovery-required")
        with self.assertRaises(m.ReleaseError):self.run_tx()
    def test_already_matching_code_still_requires_health(self):
        self.plan["cms"]["target_sha256"]=self.plan["cms"]["baseline_sha256"]
        self.plan["socket"]["target_sha256"]=self.plan["socket"]["baseline_sha256"]
        with self.assertRaises(m.ReleaseError):
            m.transaction(self.commit,self.plan,journal=self.j,backups=self.root,socket_health=lambda:False)
        self.assertEqual(json.loads(self.j.read_text())["state"],"recovery-required")

    def test_unprivileged_queue_status_does_not_claim_or_change_request(self):
        import sqlite3
        import db_queue
        db=sqlite3.connect(":memory:")
        db.execute("CREATE TABLE cms_source_deploy_requests(host TEXT,state TEXT)")
        db.execute("INSERT INTO cms_source_deploy_requests VALUES('ubuntu-primary','queued')")
        db.execute("INSERT INTO cms_source_deploy_requests VALUES('ubuntu-primary','interrupted')")
        db.execute("INSERT INTO cms_source_deploy_requests VALUES('other','queued')")
        self.assertEqual(db_queue.do_action(db,"bootstrap-status"),{"ok":True,"pending":2})
        self.assertEqual(db.execute("SELECT COUNT(*) FROM cms_source_deploy_requests WHERE state='queued'").fetchone()[0],2)
        db.close()

    def test_reconcile_confirmed_pre_cms_failure_preserves_journal(self):
        with self.assertRaises(m.ReleaseError):
            self.run_tx(lambda *a,**k: (_ for _ in ()).throw(m.ReleaseError("fixture")))
        old=json.loads(self.j.read_text())
        kwargs=dict(journal=self.j,backups=self.root,db_backups=self.root,
                    socket_health=lambda:True,cms_health=lambda q:True)
        altered={**self.plan,"socket":{**self.plan["socket"],"baseline_sha256":"f"*64}}
        with self.assertRaises(m.ReleaseError):m.reconcile_unstarted_cms(old,altered,**kwargs)
        (self.root/old["cms_id"]).mkdir()
        with self.assertRaises(m.ReleaseError):m.reconcile_unstarted_cms(old,self.plan,**kwargs)
        (self.root/old["cms_id"]).rmdir()
        with self.assertRaises(m.ReleaseError):
            m.reconcile_unstarted_cms(old,self.plan,**{**kwargs,"cms_health":lambda q:False})
        result=m.reconcile_unstarted_cms(old,self.plan,**kwargs)
        self.assertEqual(result["state"],"rolled_back")
        self.assertEqual(json.loads((self.root/result["recovery_archive"]).read_text()),old)

    def test_reconcile_fully_rolled_back_cms_with_preserved_db(self):
        import sqlite3
        with self.assertRaises(m.ReleaseError):
            self.run_tx(lambda *a,**k: (_ for _ in ()).throw(m.ReleaseError("fixture")))
        old=json.loads(self.j.read_text())
        ident=old["cms_id"]
        run=self.root/ident;run.mkdir(mode=0o700)
        saved=self.root/(ident+".sqlite3")
        with sqlite3.connect(saved) as db:
            db.execute("CREATE TABLE fixture(value TEXT)")
        saved.chmod(0o600)
        state={"state":"rolled_back","intent":None,"group":"CMS:website","id":ident,
               "commit":self.commit,"baseline_sha256":"b"*64,"target_sha256":"c"*64}
        m.record(run/"journal.json",state)
        kwargs=dict(journal=self.j,backups=self.root,db_backups=self.root,
                    socket_health=lambda:True,cms_health=lambda q:True)
        result=m.reconcile_unstarted_cms(old,self.plan,**kwargs)
        self.assertEqual(result["state"],"rolled_back")
        self.assertTrue(saved.exists())
