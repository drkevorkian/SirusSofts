import tempfile, unittest, pathlib, os, sys
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from unittest.mock import patch,Mock
import ubuntu_owner_enroll as m
class Tests(unittest.TestCase):
    def test_idempotent_private_files(self):
        uid=os.getuid();gid=os.getgid()
        with tempfile.TemporaryDirectory() as t:
            p=pathlib.Path(t)/'id';m.put(p,b'abc',uid,gid,0o600);m.put(p,b'abc',uid,gid,0o600)
            with self.assertRaises(RuntimeError):m.put(p,b'def',uid,gid,0o600)
            self.assertEqual(p.read_bytes(),b'abc')
            p.chmod(0o644)
            with self.assertRaises(RuntimeError):m.read(p,uid,gid,0o600)
    def test_no_symlink(self):
        uid=os.getuid();gid=os.getgid()
        with tempfile.TemporaryDirectory() as t:
            p=pathlib.Path(t)/'link';q=pathlib.Path(t)/'real';q.write_bytes(b'abc');p.symlink_to(q)
            with self.assertRaises(OSError):m.read(p,uid,gid,0o600)
    def test_blocked_inventory_never_creates_qualification(self):
        client=Mock();client.exchange.side_effect=[{'offer':None,'active_id':None},m.HTTPError('https://example.org',403,'denied',None,None)]
        with patch.object(m,'transport',return_value=client),patch.object(m,'native_observation',side_effect=RuntimeError('missing group')),patch.object(m,'diagnose'),patch.object(m,'put') as write,patch.object(m,'run') as service:
            with self.assertRaisesRegex(RuntimeError,'Native inventory refused'):m.activate(Mock(),'https://example.org/mailbox/v1','a'*64,'b'*64,'c'*64)
            write.assert_not_called();service.assert_not_called()
    def test_node_cannot_be_sender(self):
        c=Mock();c.exchange.side_effect=[{'active_id':None,'offer':None},{}]
        with patch.object(m,'transport',return_value=c),patch.object(m,'put') as write:
            with self.assertRaisesRegex(RuntimeError,'Node accepted sender'):m.activate(Mock(),'https://example.org/mailbox/v1','a'*64,'b'*64,'c'*64)
            write.assert_not_called()
if __name__=='__main__':unittest.main()
