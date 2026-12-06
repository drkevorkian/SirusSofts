"""Pinned draft composition and offline execution policy regressions."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import validate_pinned_drafts as runner


class GitFixtureTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "caller"
        self.workspace = self.root / "run"
        self.repo.mkdir()
        self.workspace.mkdir()
        self.git("init", "--quiet", "--template=", "--object-format=sha1")
        (self.repo / "shared.txt").write_text("base\n", encoding="utf-8")
        self.base = self.commit("base")

    def git(self, *args):
        return runner.git(self.repo, "-c", "user.name=Fixture",
                          "-c", "user.email=fixture@example.invalid", *args)

    def commit(self, message):
        self.git("add", "--all")
        self.git("commit", "--quiet", "-m", message)
        return self.git("rev-parse", "HEAD").stdout.decode().strip()

    def branch_change(self, path, content):
        self.git("checkout", "--quiet", "--detach", self.base)
        (self.repo / path).write_bytes(content)
        return self.commit(path)

    def test_two_compatible_pinned_drafts_and_unmodified_source(self):
        first = self.branch_change("a.txt", b"first\n")
        second = self.branch_change("b.bin", b"\x00\x01\xff")
        (self.repo / "untracked-local").write_text("not committed", encoding="utf-8")
        before = self.git("status", "--porcelain").stdout
        result = runner.prepare(self.repo, self.workspace, self.base, [first, second])
        self.assertEqual((result.checkout / "a.txt").read_bytes(), b"first\n")
        self.assertEqual((result.checkout / "b.bin").read_bytes(), b"\x00\x01\xff")
        self.assertRegex(result.tree, r"^[0-9a-f]{40}$")
        self.assertFalse((result.checkout / "untracked-local").exists())
        self.assertFalse((result.checkout / ".git").exists())
        self.assertEqual(self.git("status", "--porcelain").stdout, before)
        self.assertEqual(self.git("rev-parse", "HEAD").stdout.decode().strip(), second)

    def test_unknown_pin_and_annotated_tag_are_not_commit_pins(self):
        self.git("tag", "-a", "fixture-tag", "-m", "test tag", self.base)
        tag = self.git("rev-parse", "fixture-tag").stdout.decode().strip()
        for label, oid in (("unknown", "f" * 40), ("annotated", tag)):
            with self.subTest(label=label):
                work = self.workspace / label
                work.mkdir()
                with self.assertRaisesRegex(runner.ValidationError, "not an exact commit"):
                    runner.prepare(self.repo, work, self.base, [oid])
                self.assertFalse((work / "test-tree").exists())

    def test_rejects_short_pins_and_duplicate_tips(self):
        with self.assertRaisesRegex(runner.ValidationError, "full, lowercase"):
            runner.prepare(self.repo, self.workspace, self.base[:12], [])
        with self.assertRaisesRegex(runner.ValidationError, "duplicate pins"):
            runner.prepare(self.repo, self.workspace, self.base, [self.base])

    def test_non_descendant_tip_fails_before_export(self):
        pinned = self.branch_change("a.txt", b"first\n")
        incompatible = self.branch_change("b.txt", b"second\n")
        with self.assertRaisesRegex(runner.ValidationError, "common base"):
            runner.prepare(self.repo, self.workspace, pinned, [incompatible])
        self.assertFalse((self.workspace / "test-tree").exists())

    def test_conflicting_drafts_stop_before_export(self):
        first = self.branch_change("shared.txt", b"first\n")
        second = self.branch_change("shared.txt", b"second\n")
        with self.assertRaisesRegex(runner.ValidationError, "could not be applied cleanly"):
            runner.prepare(self.repo, self.workspace, self.base, [first, second])
        self.assertFalse((self.workspace / "test-tree").exists())
        self.assertEqual((self.repo / "shared.txt").read_bytes(), b"second\n")

    def test_stacked_chain_can_be_applied_once_using_only_leaf(self):
        earlier = self.branch_change("early.txt", b"earlier\n")
        (self.repo / "later.txt").write_bytes(b"later\n")
        leaf = self.commit("leaf")
        result = runner.prepare(self.repo, self.workspace, self.base, [leaf])
        self.assertTrue((result.checkout / "early.txt").is_file())
        self.assertTrue((result.checkout / "later.txt").is_file())
        self.assertNotEqual(earlier, leaf)


class OfflinePolicyTests(unittest.TestCase):
    image = "sha256:" + "a" * 64
    workspace = Path("/synthetic/run")
    tree = workspace / "tree"

    def test_policy_rejects_mutable_image_tag(self):
        with self.assertRaisesRegex(runner.ValidationError, "locally present image"):
            runner.test_command(["docker"], self.workspace, self.tree, "test:latest", "sirus")

    def test_runner_sanitizes_git_and_container_environments(self):
        with patch.dict("os.environ", {"SSH_AUTH_SOCK": "/synthetic/ssh",
                                       "DOCKER_HOST": "tcp://example.invalid",
                                       "HTTP_PROXY": "https://example.invalid",
                                       "GH_TOKEN": "synthetic"}):
            for env in (runner.git_env(), runner.engine_env()):
                self.assertNotIn("SSH_AUTH_SOCK", env)
                self.assertNotIn("DOCKER_HOST", env)
                self.assertNotIn("HTTP_PROXY", env)
                self.assertNotIn("GH_TOKEN", env)
        self.assertEqual(runner.git_env()["GIT_ALLOW_PROTOCOL"], "")
        self.assertEqual(runner.git_env()["GIT_NO_LAZY_FETCH"], "1")

    def test_engine_commands_are_offline_read_only_and_bounded(self):
        for engine in ("podman", "docker"):
            with self.subTest(engine=engine), patch.object(Path, "mkdir"):
                prefix = runner.engine_prefix(engine, self.workspace)
                cmd = runner.test_command(prefix, self.workspace, self.tree, self.image, "all")
                for flag in ("--pull=never", "--network=none", "--read-only", "--cap-drop=ALL",
                             "--security-opt=no-new-privileges", "--user=65534:65534",
                             "--pids-limit=160", "--memory=2g", "--cpus=2"):
                    self.assertIn(flag, cmd)
                self.assertEqual(cmd.count("--mount"), 1)
                self.assertIn(f"type=bind,source={self.tree},target=/src,readonly", cmd)
                self.assertEqual(cmd[-1], runner.PROFILES["all"])
                if engine == "podman":
                    self.assertIn("--remote=false", cmd)
                    self.assertIn("--http-proxy=false", cmd)
                    self.assertIn("--env-host=false", cmd)
                else:
                    self.assertIn("unix:///var/run/docker.sock", cmd)
                    self.assertIn(str(self.workspace / "docker-config"), cmd)

    def test_missing_image_never_launches_test_container(self):
        missing = subprocess.CompletedProcess([], 1, b"", b"synthetic")
        with patch.object(runner, "engine_prefix", return_value=["docker"]), \
             patch.object(runner.subprocess, "run", return_value=missing) as run:
            with self.assertRaisesRegex(runner.ValidationError, "no pull attempted"):
                runner.run_tests("docker", self.workspace,
                                 runner.Composition("dummy", self.tree), self.image, "all", 30)
        run.assert_called_once()
        self.assertIn("inspect", run.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
