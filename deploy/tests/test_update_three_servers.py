"""Offline orchestration checks; the fixture cannot contact any real host."""
import errno
import os
from pathlib import Path
import pty
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "update-three-servers.sh"
SHA = "a" * 40
SENTINEL = "b" * 40


class UpdaterTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.log = self.root / "calls"
        self.approved = self.root / "approved"
        self.approved.write_text(SHA + "\n")
        self.approved.chmod(0o600)
        (self.root / "gentoo").touch()
        raw = SCRIPT.read_text()
        start = raw.index("worker() (")
        end = raw.index("# Calculate's forced SSH endpoint")
        fixture = raw[:start] + """worker() (
    printf 'worker %s %s %s\\n' "$@" >> "$TEST_LOG"
    [[ "$1:$2" != "${FAIL_WORKER:-}" ]]
)
""" + raw[end:]
        fixture = fixture.replace("/etc/gentoo-release", str(self.root / "gentoo"))
        fixture = fixture.replace("/etc/sirus-calculate-update.approved-sha", str(self.approved))
        fixture = fixture.replace("export PATH=/usr/sbin:/usr/bin:/sbin:/bin", ":")
        fixture = fixture.replace("== 0:600", f"== {os.getuid()}:600")
        path = self.root / "updater.sh"
        path.write_text(fixture)
        self.path = path
        for name, script in {
            "id": "echo 0",
            "ssh": r'''
while [[ $1 != -- ]]; do
    if [[ $1 == -o ]]; then
        [[ "$2" == ForwardAgent=yes ]] && exit 98
        shift
    fi
    shift
done
shift
printf 'ssh %s\n' "$1" >> "$TEST_LOG"
if [[ $1 == ubuntu ]]; then
    exec /bin/sh -c "$2"
fi
[[ $1 == calculate && $2 == sirus-calculate-update ]] || exit 99
exec /bin/bash "$TEST_SCRIPT" --calculate-helper
''',
        }.items():
            p = self.root / name
            p.write_text("#!/bin/bash\n" + script)
            p.chmod(0o755)
        self.env = {**os.environ, "PATH": f"{self.root}:{os.environ['PATH']}",
                    "TEST_SCRIPT": str(path), "TEST_LOG": str(self.log)}

    def plain(self, *args, data=None):
        return subprocess.run(["/bin/bash", self.path, *args], input=data, text=True,
                              capture_output=True, env=self.env, timeout=5)

    def terminal(self, mode, answer="", **env):
        master, slave = pty.openpty()
        try:
            with subprocess.Popen(["/bin/bash", self.path, mode, SHA, SENTINEL, "ubuntu", "calculate"],
                                  stdin=slave, stdout=slave, stderr=slave,
                                  env={**self.env, **env}) as proc:
                os.close(slave)
                slave = None
                if answer:
                    os.write(master, (answer + "\n").encode())
                proc.wait(timeout=5)
                try:
                    os.read(master, 8192)
                except OSError as exc:
                    if exc.errno != errno.EIO:
                        raise
                return proc.returncode
        finally:
            os.close(master)
            if slave is not None:
                os.close(slave)

    def worker_calls(self):
        return [line.split()[1:3] for line in self.log.read_text().splitlines()
                if line.startswith("worker ")]

    def test_plan_is_local_and_bad_values_rejected(self):
        self.assertEqual(self.plain("--plan", SHA, SENTINEL, "ubuntu", "calculate").returncode, 0)
        for args in [(SHA, SENTINEL, "ubuntu", "ubuntu"), ("main", SENTINEL, "ubuntu", "calculate"),
                     (SHA, SENTINEL, "ubuntu", "-oBadOption")]:
            self.assertNotEqual(self.plain("--plan", *args).returncode, 0)
        self.assertFalse(self.log.exists())

    def test_gentoo_local_and_remote_checks_precede_apply(self):
        self.assertEqual(self.terminal("--apply", "UPDATE SIRUS"), 0)
        self.assertEqual(self.worker_calls(), [
            [role, phase] for phase in ("--plan", "--apply")
            for role in ("gentoo", "calculate", "sentinel", "ubuntu")
        ])
        self.assertNotIn("ssh gentoo", self.log.read_text())

    def test_sentinel_pin_is_sent_separately(self):
        self.assertEqual(self.terminal("--check"), 0)
        self.assertIn(f"worker sentinel --plan {SENTINEL}", self.log.read_text())
        self.assertIn(f"worker calculate --plan {SHA}", self.log.read_text())

    def test_preflight_failure_prevents_apply(self):
        self.assertNotEqual(self.terminal("--apply", "UPDATE SIRUS",
                                          FAIL_WORKER="calculate:--plan"), 0)
        self.assertEqual(self.worker_calls(), [["gentoo", "--plan"], ["calculate", "--plan"]])

    def test_update_failure_stops_subsequent_hosts(self):
        self.assertNotEqual(self.terminal("--apply", "UPDATE SIRUS",
                                          FAIL_WORKER="calculate:--apply"), 0)
        self.assertNotIn(["ubuntu", "--apply"], self.worker_calls())

    def test_calculate_only_accepts_approved_sha_and_fixed_modes(self):
        for request in ["calculate --apply " + SENTINEL, "whoami", "sentinel --apply " + SHA + " extra"]:
            self.assertNotEqual(self.plain("--calculate-helper", data=request + "\n").returncode, 0)
        self.assertFalse(self.log.exists())
        self.assertEqual(self.plain("--calculate-helper", data=f"calculate --plan {SHA}\n").returncode, 0)
        self.assertEqual(self.worker_calls(), [["calculate", "--plan"]])


if __name__ == "__main__":
    unittest.main()
