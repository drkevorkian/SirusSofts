import importlib.util
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location("installer",Path(__file__).with_name("enable-1660-vulkan.py"))
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
ORIGINAL='''#!/sbin/openrc-run
command="/usr/bin/python3"
command_args="/opt/sirus-ai-dual/gentoo/input_server.py --db /var/lib/sirus-ai-dual/input.sqlite3 --secret /etc/sirus-ai-dual/secret --gpu-percent 100 --workers 1 --chat-only --mac-chat-only --windows-chat-key-file /etc/sirus-ai/key --windows-chat-cert /etc/sirus-ai/cert --windows-chat-ready-file /run/ready --windows-approved-manuals"
command_user="sirusai:sirusai"
depend() { need net; }
'''

class Tests(unittest.TestCase):
    def test_router_switch_preserves_queue_and_other_flags(self):
        change=m.router_candidate(ORIGINAL)
        self.assertIn("--db /var/lib/sirus-ai-dual/input.sqlite3",change)
        self.assertIn("--secret /etc/sirus-ai-dual/secret",change)
        self.assertIn("--workers 1 --gpu-only",change)
        for removed in ("--mac-chat-only","--chat-only","--windows-chat","--windows-approved-manuals","/run/ready"):
            self.assertNotIn(removed,change)
        self.assertIn('command_user="sirusai:sirusai"',change)

    def test_native_taskset_source_and_cpu_affinity_are_preserved(self):
        actual=ORIGINAL.replace('command="/usr/bin/python3"','command="/usr/sbin/taskset"').replace(
            "/opt/sirus-ai-dual/gentoo/input_server.py",
            "-c 2-15 /usr/bin/python3 -B /opt/sirus-ai-dual/windows-manuals-117c359.kBRlNw/sirus-ai-dual-tunnel/gentoo/input_server.py")
        candidate=m.router_candidate(actual)
        self.assertIn("-c 2-15 /usr/bin/python3 -B /opt/sirus-ai-dual/windows-manuals-117c359.kBRlNw/",candidate)
        source=m.router_tokens(candidate)[4]
        self.assertEqual(source.parent.name,"gentoo")
        self.assertNotIn("--mac-chat-only",candidate)

    def test_router_refuses_broken_or_unexpected_state(self):
        for original in (ORIGINAL.replace("--mac-chat-only",""),ORIGINAL.replace("/var/lib/sirus-ai-dual/input.sqlite3","/var/lib/unrelated.sqlite3"),
                         ORIGINAL.replace("/run/ready","$(malicious)"),ORIGINAL.replace("/opt/sirus-ai-dual/gentoo/input_server.py","/tmp/input_server.py")):
            with self.assertRaises(RuntimeError):
                m.router_candidate(original)

    def test_device_choice_not_index(self):
        report="Vulkan0: NVIDIA GeForce GTX 1060 (3 GB)\nVulkan1: NVIDIA GeForce GTX 1660 (6 GB)"
        self.assertEqual(m.choose_device(report),"Vulkan1")
        self.assertEqual(m.choose_device(report.replace("Vulkan1:","Vulkan2:")),"Vulkan2")
        for text in ("Vulkan0: NVIDIA GeForce GTX 1060",report+"\nVulkan3: NVIDIA GeForce GTX 1660",report.replace("GTX 1660 (6 GB)","GTX 1660 Ti")):
            with self.assertRaises(RuntimeError):
                m.choose_device(text)

    def test_service_uses_dedicated_user_and_restart_bound(self):
        s=m.service_source()
        self.assertIn('command_user="sirusai:sirusai"',s)
        self.assertIn("respawn_max=1",s)

    def test_install_routes_only_after_worker_and_restores_on_failed_router(self):
        import tempfile
        from unittest.mock import patch,Mock
        from types import SimpleNamespace
        import subprocess
        import os
        for should_fail in (False,True):
            with tempfile.TemporaryDirectory() as tmp:
                d=Path(tmp)
                router=d/"input";router.write_text(ORIGINAL)
                worker=d/"worker";launch=d/"launcher.py"
                real_lstat=Path.lstat
                def lstat(path):
                    st=real_lstat(path)
                    return SimpleNamespace(st_uid=0,st_mode=st.st_mode) if path==router else st
                real_mkdtemp=tempfile.mkdtemp
                def backup(**_):return real_mkdtemp(dir=d)
                event=[]
                def control(*args):event.append(args)
                def wait(predicate,*_):
                    if len([v for v in event if v[:2]==("rc-service","sirus-ai-nvidia")])!=1:
                        self.fail("Router changed before worker start")
                    if ("rc-service","sirus-ai-input","restart") in event and should_fail:
                        raise RuntimeError("Unready router")
                    self.assertTrue(predicate())
                def fetch(port,path):
                    if port==18486:
                        return {"status":"ok","data":[{"id":m.ALIAS}]}
                    if ("rc-service","sirus-ai-input","restart") in event:
                        return {"ready":True,"chat_only":False,"workers":{"nvidia":True},"models":{"nvidia":[m.ALIAS]}}
                    return {"ready":False,"chat_only":True,"workers":{"mac":False,"windows":False}}
                with patch.object(m,"ROUTER",router),patch.object(m,"WORKER",worker),patch.object(m,"LAUNCH",launch), \
                     patch.object(m.os,"geteuid",return_value=0),patch.object(Path,"is_file",return_value=True), \
                     patch.object(Path,"lstat",lstat),patch.object(m.tempfile,"mkdtemp",side_effect=backup), \
                     patch.object(m,"endpoint_free",return_value=True),patch.object(m,"fetch_json",side_effect=fetch), \
                     patch.object(m,"health_wait",side_effect=wait),patch.object(m,"control",side_effect=control), \
                     patch.object(m.subprocess,"run",return_value=Mock()) as local:
                    if should_fail:
                        with self.assertRaisesRegex(RuntimeError,"Unready"):
                            m.install()
                        self.assertEqual(router.read_text(),ORIGINAL)
                        self.assertTrue(any("stop" in c.args[0] for c in local.call_args_list))
                    else:
                        m.install()
                        self.assertNotIn("--chat-only",router.read_text())
                        self.assertIn("--gpu-only",router.read_text())
                        self.assertTrue(any("--research" in c.args[0] for c in local.call_args_list))
                        self.assertIn(("rc-update","add","sirus-ai-nvidia","default"),event)

if __name__=="__main__":unittest.main()
