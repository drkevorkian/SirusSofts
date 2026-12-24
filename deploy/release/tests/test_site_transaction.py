import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import source_bundles as sb
import site_transaction as st

class SiteTransactionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.live=self.root/"public_html";self.live.mkdir()
        self.recovery=self.root/"private";self.recovery.mkdir(mode=0o700)
        self.group="CMS:website"
        self.old={p:("old "+p).encode() for p in sb.CMS_REQUIRED}
        self.new={p:("new "+p).encode() for p in sb.CMS_REQUIRED}
        self.new["app/new.php"]=b"new application file"
        self.old["app/obsolete.php"]=b"old retired application file"
        for path,raw in self.old.items():
            file=self.live/path;file.parent.mkdir(exist_ok=True,parents=True);file.write_bytes(raw)
        (self.live/"unmanaged.txt").write_text("preserve")
        self.entries=[sb.Entry(p,len(raw),hashlib.sha256(raw).hexdigest()) for p,raw in self.new.items()]
        self.old_sha=self.current_sha()
        self.new_sha=sb.digest(self.group,self.entries)
        self.calls=[]

    def current_sha(self):
        fd=st.directory_fd(self.live)
        try:
            e,_=st.capture(self.group,fd)
            return sb.digest(self.group,e,complete=False)
        finally:os.close(fd)

    def apply(self,**kwargs):
        opts={"uid":os.getuid(),"gid":os.getgid(),
              "lint":lambda stage:self.calls.append("lint"),
              "activate":lambda:self.calls.append("activate"),
              "health":lambda:True}
        opts.update(kwargs)
        return st.apply_group(self.group,"a"*32,"b"*40,self.live,self.recovery,
                              self.old_sha,self.new_sha,self.entries,self.new,**opts)

    def test_success_updates_all_and_preserves_unmanaged(self):
        r=self.apply()
        self.assertEqual(r["state"],"verified")
        self.assertEqual(self.current_sha(),self.new_sha)
        self.assertEqual((self.live/"unmanaged.txt").read_text(),"preserve")
        self.assertFalse((self.live/"app/obsolete.php").exists())
        self.assertEqual((self.recovery/("a"*32)/"baseline"/"app/obsolete.php").read_bytes(),
                         self.old["app/obsolete.php"])
        self.assertEqual(self.calls,["lint","activate"])

    def test_health_failure_restores_all(self):
        checks=iter([False,True])
        with self.assertRaisesRegex(sb.BundleError,"rolled_back"):
            self.apply(health=lambda:next(checks))
        self.assertEqual(self.current_sha(),self.old_sha)
        self.assertFalse((self.live/"app/new.php").exists())
        self.assertEqual((self.live/"unmanaged.txt").read_text(),"preserve")

    def test_failure_restoring_health_remains_unresolved(self):
        with self.assertRaisesRegex(sb.BundleError,"rollback_required"):
            self.apply(health=lambda:False)
        self.assertEqual(self.current_sha(),self.old_sha)
        state=json.loads((self.recovery/("a"*32)/"journal.json").read_text())
        self.assertEqual(state["state"],"rollback_required")

    def test_lint_failure_changes_no_installed_bytes(self):
        def refuse(stage):
            raise RuntimeError("lint failed")
        with self.assertRaises(RuntimeError):
            self.apply(lint=refuse)
        self.assertEqual(self.current_sha(),self.old_sha)

    def test_preimage_drift_and_symlink_refused(self):
        (self.live/"app/admin.php").write_bytes(b"drift")
        with self.assertRaisesRegex(sb.BundleError,"drifted"):
            self.apply()
        (self.live/"app/admin.php").unlink()
        (self.live/"app/admin.php").symlink_to(self.live/"unmanaged.txt")
        with self.assertRaises(sb.BundleError):
            self.apply()
        self.assertEqual((self.live/"unmanaged.txt").read_text(),"preserve")

    def test_stage_bytes_tampering_refused(self):
        self.new["app/admin.php"]=b"unauthorized bytes"
        with self.assertRaisesRegex(sb.BundleError,"digest"):
            self.apply()
        self.assertEqual(self.current_sha(),self.old_sha)

    def test_explicit_rollback_uses_exact_journal_and_rechecks_current(self):
        self.apply()
        result=st.rollback_group(self.group,"a"*32,"c"*32,self.live,self.recovery,
              uid=os.getuid(),gid=os.getgid(),lint=lambda stage:None,
              activate=lambda:None,health=lambda:True)
        self.assertEqual(result["state"],"rolled_back")
        self.assertEqual(self.current_sha(),self.old_sha)
        self.assertTrue((self.recovery/("c"*32)/"baseline"/"app/new.php").is_file())

    def test_explicit_rollback_refuses_newer_drift(self):
        self.apply()
        (self.live/"app/admin.php").write_bytes(b"new local change")
        with self.assertRaisesRegex(sb.BundleError,"drifted"):
            st.rollback_group(self.group,"a"*32,"c"*32,self.live,self.recovery,
                 uid=os.getuid(),gid=os.getgid(),lint=lambda stage:None,
                 activate=lambda:None,health=lambda:True)
        self.assertEqual((self.live/"app/admin.php").read_bytes(),b"new local change")

    def test_group_request_to_controller_to_transaction_and_rollback(self):
        import ubuntu_controller as controller
        import website_adapter as adapter
        req={"id":"d"*32,"plan_id":"a"*32,"host":"ubuntu-primary","action":"apply"}
        plan={"id":req["plan_id"],"host":"ubuntu-primary","state":"approved",
              "source_path":self.group,"commit_sha":"b"*40,"target_sha256":self.new_sha,
              "baseline_sha256":self.old_sha,"approved_at":100}
        completions=[]
        def queue(action,**kwargs):
            if action=="next":return {"ok":True,"request":dict(req),"plan":plan}
            completions.append(kwargs);return {"ok":True}
        runtime=adapter.Runtime(self.live,self.recovery,os.getuid(),os.getgid(),
                               lambda stage:None,lambda:None,lambda:True)
        def handler(request,plan):
            return adapter.execute(request,plan,runtime_for=lambda group:runtime,
                                   load=lambda *args:(self.entries,self.new))
        self.assertEqual(controller.process_privileged(queue=queue,group_handler=handler,now=101),"done")
        self.assertEqual(completions[-1]["result"]["state"],"verified")
        self.assertEqual(self.current_sha(),self.new_sha)
        req.update(id="c"*32,action="rollback")
        self.assertEqual(controller.process_privileged(queue=queue,group_handler=handler,now=101),"done")
        self.assertEqual(completions[-1]["result"]["state"],"rolled_back")
        self.assertEqual(self.current_sha(),self.old_sha)

    def test_group_request_without_enrolled_adapter_fails_closed(self):
        import ubuntu_controller as controller
        req={"id":"d"*32,"plan_id":"a"*32,"host":"ubuntu-primary","action":"apply"}
        plan={"id":req["plan_id"],"host":"ubuntu-primary","state":"approved",
              "source_path":self.group,"commit_sha":"b"*40,"target_sha256":self.new_sha,
              "baseline_sha256":self.old_sha,"approved_at":100}
        def queue(action,**kwargs):
            return {"ok":True,"request":req,"plan":plan} if action=="next" else {"ok":True}
        self.assertEqual(controller.process_privileged(queue=queue,now=101),"failed")
        self.assertEqual(self.current_sha(),self.old_sha)

    def test_hard_interrupt_intent_blocks_new_plan(self):
        from unittest.mock import patch
        real=st.os.rename
        def interrupt_at_first_move(*args,**kwargs):
            real(*args,**kwargs)
            raise KeyboardInterrupt("simulated loss after rename")
        with patch.object(st.os,"rename",side_effect=interrupt_at_first_move):
            with self.assertRaises(KeyboardInterrupt):
                self.apply()
        journal=self.recovery/("a"*32)/"journal.json"
        state=json.loads(journal.read_text())
        self.assertEqual(state["state"],"prepared")
        self.assertEqual(state["intent"][0],"old")
        with self.assertRaisesRegex(sb.BundleError,"Interrupted group release"):
            self.apply()
        self.assertTrue((journal.parent/"baseline").is_dir())

    def test_prepare_interruption_has_durable_intent(self):
        def pause_then_interrupt():
            raise KeyboardInterrupt("simulated loss in maintenance")
        with self.assertRaises(KeyboardInterrupt):
            self.apply(prepare=pause_then_interrupt)
        self.assertEqual(self.current_sha(),self.old_sha)
        state=json.loads((self.recovery/("a"*32)/"journal.json").read_text())
        self.assertEqual(state["state"],"preparing")
        with self.assertRaisesRegex(sb.BundleError,"Interrupted group release"):
            self.apply()

    def test_native_prepare_failure_records_no_moves(self):
        def fail():raise sb.BundleError("Fixed website release check failed: isolated CMS schema migration")
        with self.assertRaisesRegex(sb.BundleError,"isolated CMS schema migration"):
            self.apply(prepare=fail)
        state=json.loads((self.recovery/("a"*32)/"journal.json").read_text())
        self.assertEqual(state["state"],"preflight_failed")
        self.assertEqual(state["moves"],[])
        self.assertEqual(self.current_sha(),self.old_sha)
