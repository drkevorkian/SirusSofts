"""Disposable fixture tests for the source-only scheduler update."""
import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location("scheduler_update",
    Path(__file__).resolve().parents[1]/"gentoo"/"update-research-scheduler.py")
update=importlib.util.module_from_spec(spec)
spec.loader.exec_module(update)

class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)
        self.db=self.path/"input.sqlite3"
        with sqlite3.connect(self.db) as db:
            db.executescript("""CREATE TABLE cr_config(id INTEGER PRIMARY KEY,mode TEXT,updated REAL,scan_requested INTEGER);
              INSERT INTO cr_config VALUES(1,'running',0,0);
              CREATE TABLE cr_jobs(state TEXT,lease_until REAL);
              CREATE TABLE jobs(state TEXT); CREATE TABLE research_jobs(state TEXT);""")
        self.module=self.path/"continuous_research.py"
        self.module.write_bytes(b"old")
        self.backup=self.path/"backup"
        self.backup.mkdir()
        self.calls=[]
        self.relay_running=True
        self.stop_relay_with_input=False
        self.fail_relay_start=False
        self.db_patch=patch.object(update,"DB",self.db)
        # The synthetic fixture bypasses the production UID transition.
        original=update.connection
        def fixture(path):
            with patch.object(update,"DB",None):
                return original(path)
        self.addCleanup(self.db_patch.stop)
        self.db_patch.start()
        from contextlib import contextmanager
        @contextmanager
        def fixture_connection(path):
            with patch.object(update,"DB",None):
                with original(path) as c:
                    yield c
        self.addCleanup(patch.stopall)
        patch.object(update,"connection",fixture_connection).start()
        patch.object(update,"installed_module",return_value=self.module).start()
        patch.object(update,"BEFORE",update.digest(b"old")).start()
        patch.object(update,"AFTER",update.digest(b"new")).start()
        patch.object(update,"fetch",return_value=b"new").start()
        patch.object(update.os,"geteuid",return_value=0).start()
        patch.object(update.tempfile,"mkdtemp",return_value=str(self.backup)).start()
        patch.object(update,"healthy",return_value=True).start()
        patch.object(update,"wait_healthy",return_value=True).start()
        patch.object(update,"service",side_effect=self.service).start()
        patch("sys.argv",["update","--install"]).start()
    def service(self, action, name=update.SERVICE):
        self.calls.append((name,action))
        if name==update.RELAY:
            if action=="status": return self.relay_running
            if action=="start":
                self.relay_running=not self.fail_relay_start
                return self.relay_running
        if name==update.SERVICE and action=="stop" and self.stop_relay_with_input:
            self.relay_running=False
        return True
    def mode(self):
        with sqlite3.connect(self.db) as db:
            return db.execute("SELECT mode,scan_requested FROM cr_config").fetchone()
    def test_success_preserves_queue_and_only_restarts_input(self):
        update.main()
        self.assertEqual(self.module.read_bytes(),b"new")
        self.assertEqual((self.backup/self.module.name).read_bytes(),b"old")
        self.assertEqual(self.mode(),("running",1))
        self.assertEqual([c for c in self.calls if c[1] in ("stop","start")],
                         [(update.SERVICE,"stop"),(update.SERVICE,"start")])
    def test_openrc_dependent_relay_restored_after_success(self):
        self.stop_relay_with_input=True
        update.main()
        self.assertTrue(self.relay_running)
        self.assertEqual(self.mode(),("running",1))
        self.assertEqual([c for c in self.calls if c[1] in ("stop","start")],
                         [(update.SERVICE,"stop"),(update.SERVICE,"start"),
                          (update.RELAY,"start")])
    def test_previously_stopped_relay_not_started(self):
        self.relay_running=False
        update.main()
        self.assertFalse(self.relay_running)
        self.assertNotIn((update.RELAY,"start"),self.calls)
    def test_rollback_restores_previously_running_relay(self):
        self.stop_relay_with_input=True
        with patch.object(update,"wait_healthy",side_effect=[False,True]):
            with self.assertRaises(update.Stop): update.main()
        self.assertEqual(self.module.read_bytes(),b"old")
        self.assertTrue(self.relay_running)
        self.assertEqual(self.mode(),("running",0))
    def test_relay_failure_reports_incomplete_without_undoing_source(self):
        self.stop_relay_with_input=True
        self.fail_relay_start=True
        with self.assertRaisesRegex(update.Stop,"relay failed to restart"):
            update.main()
        self.assertEqual(self.module.read_bytes(),b"new")
        self.assertEqual(self.mode(),("running",1))
        self.assertFalse(self.relay_running)
    def test_unknown_preimage_stops_before_service_or_pause(self):
        self.module.write_bytes(b"unknown")
        with self.assertRaises(update.Stop): update.main()
        self.assertEqual(self.mode(),("running",0))
        self.assertEqual(self.calls,[])
    def test_startup_failure_restores_source_and_original_mode(self):
        with patch.object(update,"wait_healthy",side_effect=[False,True]):
            with self.assertRaises(update.Stop): update.main()
        self.assertEqual(self.module.read_bytes(),b"old")
        self.assertEqual(self.mode(),("running",0))
        self.assertEqual([c for c in self.calls if c[1] in ("stop","start")],
                         [(update.SERVICE,"stop"),(update.SERVICE,"start"),
                          (update.SERVICE,"stop"),(update.SERVICE,"start")])
    def test_chat_appearing_after_stop_retains_old_source(self):
        with patch.object(update,"drained",side_effect=[True,False]):
            with self.assertRaises(update.Stop): update.main()
        self.assertEqual(self.module.read_bytes(),b"old")
        self.assertEqual(self.mode(),("running",0))
    def test_existing_paused_mode_is_not_resumed(self):
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE cr_config SET mode='paused'")
        update.main()
        self.assertEqual(self.mode(),("paused",0))

if __name__=="__main__":
    unittest.main()
