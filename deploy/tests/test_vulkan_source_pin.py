"""Offline checks of the runtime installer; only local test Git objects are fetched."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


INSTALLER = Path(__file__).resolve().parents[1] / "ubuntu-desktop/install-vulkan-inference.sh"
GIT = shutil.which("git")


@unittest.skipUnless(GIT and os.geteuid() != 0, "requires Git and an ordinary user")
class VulkanSourcePinTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="vulkan-pin-test-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        fixture = self.fixture = root / "upstream"
        home = self.home = root / "home"
        bin_dir = root / "bin"
        for path in (fixture, home, bin_dir):
            path.mkdir()
        self.log = root / "executed"
        self.env = {
            **os.environ, "HOME": str(home), "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "PIN_REAL_GIT": GIT, "PIN_GIT_FIXTURE": fixture.as_uri(),
            "PIN_TEST_LOG": str(self.log), "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
        }
        self.git(fixture, "init", "--quiet")
        self.git(fixture, "config", "user.name", "Test Fixture")
        self.git(fixture, "config", "user.email", "fixture@example.invalid")
        (fixture / ".gitignore").write_text("ignored-cache\n", encoding="utf-8")
        project = fixture / "CMakeLists.txt"
        project.write_text("# first\n", encoding="utf-8")
        self.git(fixture, "add", ".")
        self.git(fixture, "commit", "--quiet", "-m", "reviewed local commit")
        self.approved = self.git(fixture, "rev-parse", "HEAD")
        project.write_text("# second\n", encoding="utf-8")
        self.git(fixture, "commit", "--quiet", "-am", "newer unapproved local commit")
        self.newer = self.git(fixture, "rev-parse", "HEAD")
        self.base = home / ".local/share/sirus-vulkan"
        self.source = self.base / "llama.cpp"

        # Run the exact installer except its host-release probe, so Debian or
        # Ubuntu CI can exercise identical Git and installer control flow.
        self.script = root / "installer.sh"
        original = INSTALLER.read_text(encoding="utf-8")
        probe = ". /etc/os-release\n"
        self.assertEqual(original.count(probe), 1)
        self.script.write_text(original.replace(probe, "ID=ubuntu\n"), encoding="utf-8")

        self.write_tool(bin_dir / "git", """#!/usr/bin/env python3
import os
import sys
args = sys.argv[1:]
if "fetch" in args:
    pos = args.index("fetch")
    if args[pos + 1:pos + 4] != ["--no-tags", "--depth=1", "origin"]:
        raise SystemExit("refusing an unexpected fetch command")
    with open(os.environ["PIN_TEST_LOG"], "a", encoding="utf-8") as out:
        out.write("fetch:" + args[pos + 4] + "\\n")
    args[pos + 3] = os.environ["PIN_GIT_FIXTURE"]
os.execv(os.environ["PIN_REAL_GIT"], [os.environ["PIN_REAL_GIT"], *args])
""")
        self.write_tool(bin_dir / "sudo", """#!/usr/bin/env bash
printf '%s\\n' sudo >> "$PIN_TEST_LOG"
""")
        self.write_tool(bin_dir / "cmake", """#!/usr/bin/env bash
set -Eeuo pipefail
printf '%s\\n' cmake >> "$PIN_TEST_LOG"
if [[ $1 == --build ]]; then
  mkdir -p "$2/bin"
  printf '#!/usr/bin/env bash\\nexit 0\\n' > "$2/bin/llama-cli"
  chmod +x "$2/bin/llama-cli"
fi
""")

    @staticmethod
    def write_tool(path, content):
        path.write_text(content, encoding="utf-8")
        path.chmod(0o700)

    def git(self, path, *args):
        return subprocess.check_output(
            [GIT, "-C", str(path), *args], env=self.env, text=True, timeout=10
        ).strip()

    def run_install(self, *args):
        return subprocess.run(
            ["bash", str(self.script), "--install", *args], env=self.env,
            capture_output=True, text=True, timeout=20,
        )

    def install_approved(self):
        result = self.run_install(self.approved)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git(self.source, "rev-parse", "HEAD"), self.approved)

    def assert_refused_before_admin_or_build(self, *args):
        result = self.run_install(*args)
        self.assertNotEqual(result.returncode, 0)
        if self.log.exists():
            entries = self.log.read_text(encoding="utf-8").splitlines()
            self.assertNotIn("sudo", entries)
            self.assertNotIn("cmake", entries)

    def test_requires_single_full_commit_before_side_effects(self):
        for args in ((), (self.approved[:8],), ("HEAD",), (self.approved, "extra")):
            with self.subTest(args=args):
                self.assert_refused_before_admin_or_build(*args)
        self.assertFalse(self.base.exists())

    def test_initial_install_builds_reviewed_commit_not_latest(self):
        self.install_approved()
        self.assertEqual(
            (self.base / "source-commit.txt").read_text(encoding="utf-8").strip(), self.approved
        )
        self.assertEqual(self.log.read_text(encoding="utf-8").splitlines()[0],
                         f"fetch:{self.approved}")

    def test_unknown_commit_does_not_publish_checkout(self):
        self.assert_refused_before_admin_or_build("0" * 40)
        self.assertFalse(self.source.exists())
        self.assertEqual(list(self.base.glob(".llama-checkout.*")), [])

    def test_matching_clean_checkout_is_reused_without_refetch(self):
        self.install_approved()
        self.log.unlink()
        self.install_approved()
        self.assertFalse(self.log.read_text(encoding="utf-8").startswith("fetch:"))

    def test_existing_checkout_at_other_commit_is_untouched(self):
        self.install_approved()
        self.log.unlink()
        self.assert_refused_before_admin_or_build(self.newer)
        self.assertEqual(self.git(self.source, "rev-parse", "HEAD"), self.approved)

    def test_ignored_or_hidden_worktree_entries_fail_closed(self):
        self.install_approved()
        self.log.unlink()
        ignored = self.source / "ignored-cache"
        ignored.write_text("synthetic", encoding="utf-8")
        self.assert_refused_before_admin_or_build(self.approved)
        ignored.unlink()
        self.git(self.source, "update-index", "--skip-worktree", "CMakeLists.txt")
        self.assert_refused_before_admin_or_build(self.approved)

    def test_unexpected_origin_fails_closed(self):
        self.install_approved()
        self.log.unlink()
        self.git(self.source, "remote", "set-url", "origin", self.fixture.as_uri())
        self.assert_refused_before_admin_or_build(self.approved)


if __name__ == "__main__":
    unittest.main()
