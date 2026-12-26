"""Native activation gates (synthetic fixtures; never modify actual services)."""
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

path=Path(__file__).resolve().parents[1]/'gentoo/enable-windows-hybrid.py'
spec=importlib.util.spec_from_file_location('hybrid_install',path)
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
ROUTER='#!/sbin/openrc-run\ncommand_args="/opt/sirus-ai-dual/gentoo/input_server.py --db /var/lib/sirus-ai-dual/input.sqlite3 --workers 1 --gpu-only --research-admin-port 18089"\n'

class InstallerTests(unittest.TestCase):
    def test_router_preserves_existing_policy_and_requires_exact_source(self):
        data=b'reviewed fixture'
        sha=hashlib.sha256(data).hexdigest()
        with patch.object(m,'trusted_regular'),patch.object(Path,'read_bytes',return_value=data),patch.object(m,'INPUT_SHA',sha),patch.object(m,'RESEARCH_SHA',sha):
            candidate,source=m.configured_router(ROUTER,Path('/cert'),Path('/key'),Path('/lease'))
            self.assertIn('--research-admin-port 18089 --windows-hybrid',candidate)
            self.assertIn('--workers 1 --gpu-only',candidate)
            self.assertEqual(str(source),'/opt/sirus-ai-dual/gentoo/input_server.py')
            with self.assertRaisesRegex(RuntimeError,'Expected existing GPU-only'):
                m.configured_router(ROUTER.replace('--gpu-only','--mac-chat-only'),Path('/cert'),Path('/key'),Path('/lease'))
        with patch.object(m,'trusted_regular'),patch.object(Path,'read_bytes',return_value=b'other'):
            with self.assertRaisesRegex(RuntimeError,'reviewed hybrid runtime'):
                m.configured_router(ROUTER,Path('/cert'),Path('/key'),Path('/lease'))

    def test_unexpected_settings_never_write_or_probe(self):
        with patch.object(m,'config',return_value=('running','nvidia',m.MODEL,1,512,0)),patch.object(m,'probe') as probe,patch.object(m,'atomic') as atomic:
            with self.assertRaisesRegex(RuntimeError,'settings differ'):
                m.activate(Path('/cert'),Path('/key'),Path('/available'))
            probe.assert_not_called()
            atomic.assert_not_called()

    def test_failed_probe_never_refreshes_lease(self):
        with tempfile.TemporaryDirectory() as d:
            ready=Path(d)/'available.hybrid'
            with patch.object(m,'trusted_dir'),patch.object(m,'probe',side_effect=RuntimeError('offline')),patch.object(m,'atomic') as atomic:
                with self.assertRaisesRegex(RuntimeError,'offline'):
                    m.lease(Path('/cert'),Path('/key'),ready)
                atomic.assert_not_called()
            with patch.object(m,'trusted_dir'),patch.object(m,'probe'),patch.object(m,'atomic') as atomic:
                m.lease(Path('/cert'),Path('/key'),ready)
                atomic.assert_called_once_with(ready,b'Windows GPU verified\n',0o644)

    def test_no_overwrite_of_other_lease(self):
        with patch.object(m,'trusted_dir'),patch.object(m,'probe') as probe:
            with self.assertRaisesRegex(RuntimeError,'Unexpected hybrid lease'):
                m.lease(Path('/cert'),Path('/key'),Path('/tmp/available'))
            probe.assert_not_called()

if __name__=='__main__':unittest.main()
