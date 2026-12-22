import importlib.util
from pathlib import Path
import unittest

p=Path(__file__).resolve().parent/"enable-research-admin.py"
spec=importlib.util.spec_from_file_location("enable_research_admin",p)
m=importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

class InstallerTest(unittest.TestCase):
    def test_reject_unreviewed_source(self):
        with self.assertRaises(ValueError):
            m.patch_source(b"other")

    def test_preserve_launcher_args(self):
        old='command="/usr/sbin/taskset"\ncommand_args="-c 2-7 /usr/bin/python3 '+str(m.SOURCE)+' --db /var/lib/sirus-ai-dual/input.sqlite3 --gpu-only --workers 1"\n'
        new=m.patch_launcher(old)
        self.assertEqual(new,old.replace('--workers 1"','--workers 1 --research-admin-port 18089"'))
        with self.assertRaises(ValueError):
            m.patch_launcher(new)
        with self.assertRaises(ValueError):
            m.patch_launcher(old.replace("--gpu-only","--chat-only"))

    def test_exact_host_fingerprint(self):
        expected="SHA256:"+"a"*43
        row="256 "+expected+" test.example (ED25519)\\n".replace("\\n","\n")
        m.validate_host_fingerprint(row,expected)
        with self.assertRaises(ValueError): m.validate_host_fingerprint(row,"SHA256:"+"b"*43)
        with self.assertRaises(ValueError): m.validate_host_fingerprint(row+row,expected)
        with self.assertRaises(ValueError): m.validate_host_fingerprint(row.replace("ED25519","RSA"),expected)

    def test_restricted_transport(self):
        cfg={"host":"74.208.40.187","ssh_port":22}
        args=m.args_for(cfg)
        self.assertEqual(args[args.index("-R")+1],"127.0.0.1:18489:127.0.0.1:18089")
        self.assertEqual(args[args.index("-l")+1],"sirus-research-relay")
        self.assertIn("StrictHostKeyChecking=yes",args)
        self.assertIn("ExitOnForwardFailure=yes",args)
        self.assertNotIn("-L",args)
        self.assertNotIn("18485",args)
        self.assertNotIn("18483",args)
        self.assertIn("command_user=\"sirusai:sirusai\"",m.service_text(cfg))
        with self.assertRaises(ValueError):
            m.args_for({"host":"-oProxyCommand=bad","ssh_port":22})

if __name__=="__main__":
    unittest.main()
