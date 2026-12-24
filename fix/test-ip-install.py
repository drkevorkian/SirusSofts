"""Exercise the complete installer transaction in a relocated, simulated host."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("installer", Path(__file__).with_name("ip-install.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
OLD_RULE = "[ 1] 22/tcp ALLOW IN 192.0.2.10"
NEW_RULE = "[ 2] 22422/tcp ALLOW IN Anywhere # sirus-ip-sync-transport"
USER = "sirusip:x:997:997::/nonexistent:/bin/sh"
GROUP = "sirusip:x:997:"


class Host:
    def __init__(self, fail=None):
        self.calls = []
        self.rules = [OLD_RULE]
        self.account = None
        self.group = None
        self.active = False
        self.enabled = False
        self.normal = True
        self.fail = fail

    def __call__(self, command, *args, allowed=(0,)):
        self.calls.append((command, *args))
        if command == "ssh_keygen":
            result = subprocess.run(["/usr/bin/ssh-keygen", *args], capture_output=True, text=True)
            if result.returncode:
                raise m.Stop("key validation failed")
            return result.stdout.strip(), 0
        if command == "ps":
            return "systemd", 0
        if command == "ss":
            port = args[-1].split()[-1]
            return ("listener" if (port == ":22" and self.normal) or
                    (port == ":22422" and self.active) else ""), 0
        if command == "ufw":
            if args[0] == "status":
                return "Status: active\n" + "\n".join(self.rules), 0
            if args[0] == "allow":
                assert args == (*m.RULE, "comment", m.TAG)
                self.rules.append(NEW_RULE)
                if self.fail == "ambiguous":
                    self.rules.append("[ 3] 22422/tcp ALLOW IN Anywhere")
                if self.fail == "firewall":
                    raise m.Stop("simulated partial UFW failure")
                return "", 0
            if args[:2] == ("--force", "delete"):
                assert args[2:] == m.RULE
                self.rules.remove(NEW_RULE)
                return "", 0
        if command == "getent":
            value = self.account if args[0] == "passwd" else self.group
            if len(args) == 1:
                return "root:x:0:0::/root:/bin/bash", 0
            return (value, 0) if value else ("", 2)
        if command == "useradd":
            self.account, self.group = USER, GROUP
            if self.fail == "partial_account":
                raise m.Stop("partial account creation")
            return "", 0
        if command == "userdel":
            self.account = None
            # Explicitly test systems where userdel leaves a group.
            return "", 0
        if command == "groupdel":
            self.group = None
            return "", 0
        if command == "sshd":
            if args[0] == "-T":
                policy = dict(m.REQUIRED_POLICY)
                for line in Path(args[-1]).read_text().splitlines():
                    name, _, value = line.partition(" ")
                    if name in ("HostKey", "AuthorizedKeysFile"):
                        policy[name.lower()] = value
                policy["listenaddress"] = "0.0.0.0:22422"
                if self.fail == "policy":
                    policy["passwordauthentication"] = "yes"
                return "\n".join(f"{k} {v}" for k, v in policy.items()), 0
            return "", 0
        if command == "visudo":
            return "", 0
        if command == "systemctl":
            if args[0] == "show":
                return "not-found", 0
            if args[0] == "is-enabled":
                return ("enabled", 0) if self.enabled else ("disabled", 1)
            if args[0] == "enable":
                self.active = self.enabled = True
                if self.fail == "start":
                    raise m.Stop("simulated partial startup failure")
                return "", 0
            if args[0] == "disable":
                self.active = self.enabled = False
                return "", 0
            return "", 0
        raise AssertionError((command, args))


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.keydir = tempfile.TemporaryDirectory()
        cls.keyfile = Path(cls.keydir.name) / "client"
        subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "",
                        "-f", str(cls.keyfile)], check=True)
        cls.key = cls.keyfile.with_suffix(".pub").read_text().strip()

    @classmethod
    def tearDownClass(cls):
        cls.keydir.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name in ("etc/ssh", "usr/local/sbin", "etc/sudoers.d", "etc/systemd/system"):
            (self.root / name).mkdir(parents=True)
        self.normal_config = self.root / "etc/ssh/sshd_config"
        self.normal_config.write_text("normal SSH stays unchanged")

    def installer(self, fail=None):
        host = Host(fail)
        return m.Installer(self.root, host), host

    def assert_old_intact(self, host):
        self.assertEqual(self.normal_config.read_text(), "normal SSH stays unchanged")
        self.assertTrue(host.normal)
        self.assertIn(OLD_RULE, host.rules)
        self.assertFalse(any(call[0] == "systemctl" and "ssh.service" in call for call in host.calls))

    def assert_clean(self, host):
        self.assert_old_intact(host)
        self.assertFalse(host.active)
        self.assertFalse(host.enabled)
        self.assertEqual(host.rules, [OLD_RULE])
        self.assertIsNone(host.account)
        self.assertIsNone(host.group)
        for dest in (m.CONFIG_DIR, *m.DESTINATIONS):
            self.assertFalse(os.path.lexists(self.root / dest.lstrip("/")), dest)

    def test_plan_read_only(self):
        installer, host = self.installer()
        installer.plan()
        self.assert_clean(host)
        self.assertFalse(any(call[0] in ("useradd", "userdel", "groupdel") for call in host.calls))

    def test_full_install(self):
        installer, host = self.installer()
        pub, fingerprint = installer.install(self.key)
        self.assertTrue(pub.startswith("ssh-ed25519 "))
        self.assertIn("SHA256:", fingerprint)
        self.assertTrue(host.active and host.enabled)
        self.assertEqual(host.rules, [OLD_RULE, NEW_RULE])
        self.assert_old_intact(host)
        for dest, mode in m.DESTINATIONS.items():
            self.assertEqual((self.root / dest.lstrip("/")).stat().st_mode & 0o777, mode)
        self.assertEqual((self.root / "etc/ssh/sirus-ip-sync/client.pub").read_text(), "restrict " + self.key + "\n")

    def test_invalid_key_or_policy_never_persists(self):
        for key, fail in (("ssh-ed25519 AAAA", None), (self.key, "policy")):
            installer, host = self.installer(fail)
            with self.assertRaises(m.Stop):
                installer.install(key)
            self.assert_clean(host)

    def test_preexisting_state_refused(self):
        installer, host = self.installer()
        host.rules.append("[ 2] 22422/tcp ALLOW IN Anywhere")
        with self.assertRaisesRegex(m.Stop, "existing dedicated"):
            installer.install(self.key)
        self.assertEqual(host.rules[0], OLD_RULE)
        self.assertIsNone(host.account)

    def test_no_normal_ssh_refused(self):
        installer, host = self.installer()
        host.normal = False
        with self.assertRaisesRegex(m.Stop, "normal SSH"):
            installer.plan()

    def test_partial_start_rolls_back(self):
        installer, host = self.installer("start")
        with self.assertRaisesRegex(m.Stop, "rolled back"):
            installer.install(self.key)
        self.assert_clean(host)

    def test_partial_firewall_rolls_back_exact_rule(self):
        installer, host = self.installer("firewall")
        with self.assertRaisesRegex(m.Stop, "rolled back"):
            installer.install(self.key)
        self.assert_clean(host)
        self.assertIn(("ufw", "--force", "delete", *m.RULE), host.calls)

    def test_ambiguous_firewall_stops_listener_and_retains_evidence(self):
        installer, host = self.installer("ambiguous")
        with self.assertRaisesRegex(m.Stop, "rollback incomplete"):
            installer.install(self.key)
        self.assertFalse(host.active)
        self.assertFalse(host.enabled)
        self.assert_old_intact(host)
        self.assertFalse(any(call[:3] == ("ufw", "--force", "delete") for call in host.calls))
        self.assertTrue((self.root / "etc/ssh/sirus-ip-sync").exists())

    def test_partial_account_never_activates(self):
        installer, host = self.installer("partial_account")
        with self.assertRaisesRegex(m.Stop, "rollback incomplete"):
            installer.install(self.key)
        self.assertFalse(host.active)
        self.assertEqual(host.rules, [OLD_RULE])
        self.assertFalse(any(call[0] == "userdel" for call in host.calls))
        self.assertFalse((self.root / "etc/sudoers.d/sirus-ip-sync").exists())
        self.assertFalse((self.root / "etc/systemd/system/sirus-ip-sync.service").exists())
        self.assert_old_intact(host)


if __name__ == "__main__":
    unittest.main()
