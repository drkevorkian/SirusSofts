import hashlib
import json
import os
import socket
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import inference_worker as w


class InferenceWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        for name in ("llama-server","model.gguf","key","hosts"):
            (self.root/name).write_bytes(b"test")
        os.chmod(self.root/"llama-server",0o700)
        os.chmod(self.root/"key",0o600)
        self.config=self.root/"config.json"
        self.raw={"gentoo_host":"gentoo.local","ssh_user":"sirus-mac-inference",
                  "llama_server":str(self.root/"llama-server"),
                  "model_file":str(self.root/"model.gguf"),
                  "identity_file":str(self.root/"key"),
                  "known_hosts_file":str(self.root/"hosts"),
                  "model_sha256":hashlib.sha256(b"test").hexdigest()}
    def load(self):
        self.config.write_text(json.dumps(self.raw))
        return w.load_config(self.config)
    def test_pinned_forward_cpu_only(self):
        cfg=self.load()
        w.verify_model(cfg)
        llama,ssh=w.commands(cfg)
        self.assertIn("127.0.0.1",llama)
        self.assertEqual(llama[llama.index("--n-gpu-layers")+1],"0")
        self.assertIn("127.0.0.1:18588:127.0.0.1:18588",ssh)
        self.assertIn("StrictHostKeyChecking=yes",ssh)
        self.assertIn("ExitOnForwardFailure=yes",ssh)
        self.assertEqual(ssh[-1],"sirus-mac-inference@gentoo.local")
        self.assertIn("-N",ssh)
    def test_bad_host_and_user(self):
        for key,value in (("gentoo_host","-oProxyCommand=x"),("ssh_user","root")):
            with self.subTest(key=key):
                old=self.raw[key]
                self.raw[key]=value
                with self.assertRaises(ValueError):
                    self.load()
                self.raw[key]=old
    def test_model_mismatch(self):
        cfg=self.load()
        (self.root/"model.gguf").write_bytes(b"different")
        with self.assertRaises(ValueError):
            w.verify_model(cfg)
    def test_insecure_identity(self):
        os.chmod(self.root/"key",0o644)
        with self.assertRaises(ValueError):
            self.load()

class Child:
    def __init__(self, rc=None):
        self.rc = rc
        self.terminated = 0
    def poll(self):
        return self.rc
    def terminate(self):
        self.terminated += 1
        self.rc = -15
    def wait(self, timeout=None):
        return self.rc

class Supervise(unittest.TestCase):
    def case(self, tunnels, hook=None):
        model = Child()
        calls, delays, handlers = [], [], {}
        def popen(args, **_):
            calls.append(args)
            return model if args == ["synthetic-model"] else tunnels[len(calls)-2]
        def sleep(seconds):
            delays.append(seconds)
            if hook:
                hook(model, calls, delays, handlers)
            if len(delays) > 50:
                raise AssertionError("unbounded poll")
        with (patch.object(w, "verify_model") as verify,
              patch.object(w, "commands", return_value=(["synthetic-model"], ["unchanged-pinned-ssh"])),
              patch.object(w, "ready", return_value=True),
              patch.object(w.subprocess, "Popen", side_effect=popen),
              patch.object(w.time, "sleep", side_effect=sleep),
              patch.object(w.time, "monotonic", return_value=0),
              patch.object(w.signal, "signal", side_effect=handlers.__setitem__),
              patch.object(socket, "socket")):
            status = w.supervise({})
        self.assertEqual(calls.count(["synthetic-model"]),1)
        verify.assert_called_once()
        return status, model, calls, delays
    def test_short_outage_reuses_model_and_identical_ssh_arguments(self):
        forward = Child()
        def stop_after_retry(model, calls, delays, handlers):
            self.assertEqual(model.terminated,0)
            if len(calls)==3:
                handlers[w.signal.SIGTERM]()
        status, model, calls, delays = self.case([Child(255), forward],stop_after_retry)
        self.assertEqual(status,0)
        self.assertEqual(calls,[["synthetic-model"],["unchanged-pinned-ssh"],["unchanged-pinned-ssh"]])
        self.assertEqual(delays,[1,1,2])
        self.assertEqual((model.terminated,forward.terminated),(1,1))
    def test_fourth_attempt_recovers_without_reloading(self):
        forward = Child()

        def stop_after_recovery(model, calls, delays, handlers):
            self.assertEqual(model.terminated, 0)
            if len(calls) == 5:
                handlers[w.signal.SIGTERM]()

        status, model, calls, delays = self.case(
            [Child(255), Child(255), Child(255), forward], stop_after_recovery
        )
        self.assertEqual(status, 0)
        self.assertEqual(calls[1:], [["unchanged-pinned-ssh"]] * 4)
        self.assertEqual(delays, [1] * 15 + [2])
        self.assertEqual((model.terminated, forward.terminated), (1, 1))

    def test_persistent_failure_exits_after_one_initial_attempt_and_five_retries(self):
        children = [Child(255) for _ in range(6)]
        status, model, calls, delays = self.case(children)
        self.assertEqual((status,len(calls),sum(delays),model.terminated),(1,7,42,1))
        self.assertTrue(all(c.terminated==0 for c in children))
    def test_stop_during_backoff_does_not_spawn_again(self):
        status, model, calls, delays = self.case([Child(255)],lambda m,c,d,h:h[w.signal.SIGINT]())
        self.assertEqual((status,len(calls),delays,model.terminated),(0,2,[1],1))
    def test_model_exit_during_backoff_does_not_spawn_again(self):
        status, model, calls, delays = self.case([Child(255)],lambda m,c,d,h:setattr(m,"rc",1))
        self.assertEqual((status,len(calls),delays,model.terminated),(1,2,[1],0))
    def test_model_exit_while_tunnel_is_running_closes_tunnel(self):
        tunnel = Child()
        status, model, calls, delays = self.case([tunnel],lambda m,c,d,h:setattr(m,"rc",1))
        self.assertEqual((status,len(calls),delays,tunnel.terminated),(1,2,[2],1))
