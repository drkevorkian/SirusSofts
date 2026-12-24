"""Offline client entry-point tests; no network and no real crontab writes."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).with_name("ip-client.sh").resolve()


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), PATH=f"{self.bin}:/usr/bin:/bin",
                        MOCK_SSH="ok", MOCK_CRON="ok")
        self.log = self.home / "ssh.log"
        self.cron = self.home / "crontab"
        # Test doubles for outbound operations; actual Bash and ssh-keygen are used.
        self.fake("ssh", """#!/bin/bash
printf '%s\\n' "$@" >> "$HOME/ssh.log"
case "$MOCK_SSH" in
ok) echo 'PASS SSH address current' ;;
wrong) echo 'not a receipt' ;;
*) exit 7 ;;
esac
""")
        self.fake("crontab", """#!/bin/bash
case "$MOCK_CRON" in
fail) echo 'permission denied' >&2; exit 2;;
esac
if [[ "$1" == -l ]]; then
  if [[ -f "$HOME/crontab" ]]; then cat "$HOME/crontab"; else
    echo "no crontab for $(id -un)" >&2; exit 1
  fi
else
  cp "$1" "$HOME/crontab"
fi
""")
        self.root = self.home / ".sirus-ip-sync"
        self.host = "first.example.invalid"
        self.key = self.root / "targets" / self.host / "id_ed25519"
        self.pin = self.key.with_name("known_hosts")

    def fake(self, name, content):
        path = self.bin / name
        path.write_text(content)
        path.chmod(0o700)

    def call(self, *args, input=None):
        return subprocess.run(["bash", str(SCRIPT), *args], input=input, text=True,
                              capture_output=True, env=self.env, timeout=20)

    def public(self, host=None):
        result = self.call("key", host or self.host)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("ssh-ed25519 "))
        return result.stdout

    def enroll(self, host=None):
        host = host or self.host
        # This fixture uses a second independent key as an artificial server pin.
        pub = self.public("server-key.example.invalid")
        self.public(host)
        result = self.call("enroll", host, input=pub)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_distinct_target_keys_and_reuse(self):
        first = self.public()
        self.assertEqual(first, self.public(self.host.upper()))
        self.assertNotEqual(first.split()[1], self.public("second.example.invalid").split()[1])
        self.assertEqual(self.key.stat().st_mode & 0o777, 0o600)

    def test_invalid_pin_not_written(self):
        self.public()
        result = self.call("enroll", self.host, input="ssh-ed25519 AAAA\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.pin.exists())
        self.enroll()
        self.assertTrue(self.pin.read_text().startswith(f"[{self.host}]:22422 ssh-ed25519 "))

    def test_no_empty_refresh_success(self):
        self.public()
        self.assertNotEqual(self.call("refresh").returncode, 0)
        self.assertFalse(self.log.exists())

    def test_refresh_pinned_and_exact_receipt(self):
        self.enroll()
        result = self.call("refresh")
        self.assertEqual(result.returncode, 0, result.stderr)
        args = self.log.read_text().splitlines()
        for expected in ("StrictHostKeyChecking=yes", "UpdateHostKeys=no",
                         "HostKeyAlgorithms=ssh-ed25519", "IdentityAgent=none",
                         "ClearAllForwardings=yes", f"sirusip@{self.host}", "refresh",
                         f"UserKnownHostsFile={self.pin}"):
            self.assertIn(expected, args)
        self.env["MOCK_SSH"] = "wrong"
        self.assertNotEqual(self.call("refresh").returncode, 0)

    def test_missing_key_does_not_block_other_target(self):
        self.enroll()
        self.enroll("second.example.invalid")
        self.key.unlink()
        result = self.call("refresh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PASS second.example.invalid", result.stdout)
        self.assertNotIn(f"sirusip@{self.host}", self.log.read_text())

    def test_pin_rotation_refused(self):
        self.enroll()
        old = self.pin.read_bytes()
        result = self.call("enroll", self.host, input=self.public("second.example.invalid"))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(old, self.pin.read_bytes())

    def test_schedule_preserves_cron_and_defaults_to_five_minutes(self):
        self.enroll()
        self.cron.write_text("0 3 * * * /bin/true # existing\n")
        result = self.call("schedule")
        self.assertEqual(result.returncode, 0, result.stderr)
        installed = self.cron.read_text()
        self.assertIn("0 3 * * * /bin/true # existing", installed)
        self.assertIn("*/5 * * * * /usr/bin/env PATH=/usr/bin:/bin", installed)
        self.assertNotEqual(self.call("schedule").returncode, 0)
        self.assertEqual(self.cron.read_text(), installed)

    def test_cron_read_error_never_replaces_existing(self):
        self.enroll()
        self.cron.write_text("original\n")
        self.env["MOCK_CRON"] = "fail"
        result = self.call("schedule")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.cron.read_text(), "original\n")
        self.assertFalse((self.root / "refresh.sh").exists())

    def test_no_cron_yet_and_explicit_twice_daily(self):
        self.enroll()
        result = self.call("schedule", "--twice-daily")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("0 0,12 * * *", self.cron.read_text())

    def test_bad_host_or_link_refused(self):
        self.assertNotEqual(self.call("key", "a..b").returncode, 0)
        self.assertNotEqual(self.call("key", "a-.b").returncode, 0)
        self.public()
        self.pin.symlink_to(self.home / "missing")
        self.assertNotEqual(self.call("refresh").returncode, 0)
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
