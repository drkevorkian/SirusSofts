import tempfile
from pathlib import Path
import sys
from unittest.mock import patch
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import gentoo_native as gt

class GentooNativeTests(unittest.TestCase):
    def test_rooted_service_launcher_and_unknown_paths_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            init=Path(temp)/"service"
            init.write_text('command_args="--foo /opt/sirus-ai-dual/release-1/gentoo/input_server.py --db /var/lib/sirus-ai-dual/input.sqlite3"\n')
            with patch.object(gt,"trusted",side_effect=lambda path,**kwargs:path):
                self.assertEqual(str(gt.runtime_root(init)), "/opt/sirus-ai-dual/release-1/gentoo")
                init.write_text('command_args="--foo /tmp/input_server.py --db /var/lib/sirus-ai-dual/input.sqlite3"\n')
                with self.assertRaises(gt.ReleaseError):gt.runtime_root(init)
                init.write_text('command_args="--foo /opt/sirus-ai-dual/gentoo/input_server.py --db /tmp/other.sqlite3"\n')
                with self.assertRaises(gt.ReleaseError):gt.runtime_root(init)

    def test_quiesce_restore_existing_relay_and_research_no_gpu_calls(self):
        events=[];state={gt.SERVICE:True,gt.RELAY:True}
        def service(action,name=gt.SERVICE):
            events.append((action,name))
            if action=="status":return state[name]
            if action=="stop":state[name]=False;state[gt.RELAY]=False;return True
            if action=="start":state[name]=True;return True
            return False
        with patch.object(gt,"service",side_effect=service),patch.object(gt,"healthy",return_value=True), \
             patch.object(gt,"pause",return_value=("running",12)),patch.object(gt,"drained",return_value=True), \
             patch.object(gt,"wait_healthy",return_value=True),patch.object(gt,"restore") as restore:
            life=gt.Maintenance();life.prepare();self.assertFalse(state[gt.SERVICE])
            life.activate();self.assertTrue(state[gt.SERVICE]);self.assertTrue(state[gt.RELAY])
            life.finish()
            restore.assert_called_once_with("running",12)
            self.assertTrue(all(name in (gt.SERVICE,gt.RELAY) for _,name in events))

    def test_unhealthy_rollback_does_not_resume_research(self):
        life=gt.Maintenance();life.original="running";life.stamp=12
        with patch.object(gt,"restore") as restore:
            with self.assertRaises(gt.ReleaseError):life.finish(safe=False)
            restore.assert_not_called()
