import pathlib
import subprocess
import os
import tempfile
import unittest


class UpgradeSyntaxTests(unittest.TestCase):
    @unittest.skipUnless(hasattr(os, "memfd_create"), "Linux in-memory source required")
    def test_plan_syntax_check_compiles_without_running_or_writing_source(self):
        script = pathlib.Path(__file__).resolve().parents[1] / "gentoo" / "upgrade-in-place.sh"
        text = script.read_text()
        function = text[text.index("check_python_syntax(){"):text.index('\nmode="$1"')]
        preflight = text.split('if [[ "$mode" == --plan ]]; then', 1)[0]
        self.assertEqual(preflight.count('check_python_syntax "$'), 3)
        self.assertNotIn("py_compile", preflight)
        self.assertIn('check_fts_support || fail', preflight)
        self.assertNotIn('python3 -B "$rag_src" --check', preflight)
        for code, expected in ((b"raise RuntimeError('not executed')\n", 0), (b"def broken(\n", 1)):
            with self.subTest(code=code):
                fd = os.memfd_create("source")
                try:
                    os.write(fd, code)
                    run = subprocess.run(
                        ["bash", "-c", function + '\ncheck_python_syntax "$1"', "syntax-test",
                         f"/proc/self/fd/{fd}"],
                        pass_fds=(fd,), capture_output=True, text=True, check=False,
                    )
                    self.assertEqual(run.returncode, expected, run.stderr)
                    os.lseek(fd, 0, os.SEEK_SET)
                    self.assertEqual(os.read(fd, 1024), code)
                finally:
                    os.close(fd)


    def test_fts_preflight_does_not_execute_checkout_source(self):
        source = (pathlib.Path(__file__).resolve().parents[1] /
                  "gentoo" / "upgrade-in-place.sh").read_text()
        function = source[source.index("check_fts_support(){"):source.index('\nmode="$1"')]
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            # A same-name local module must not be imported from the checkout.
            (root / "sqlite3.py").write_text("raise RuntimeError('untrusted module imported')\n")
            proc = subprocess.run(["bash", "-c", function + "\ncheck_fts_support"],
                                  cwd=root, capture_output=True,
                                  text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(sorted(p.name for p in root.iterdir()), ["sqlite3.py"])

    def test_staged_verification_dispatches_to_exact_revision_and_never_activates(self):
        script = pathlib.Path(__file__).resolve().parents[1] / "gentoo" / "upgrade-in-place.sh"
        source = script.read_text()
        block = source[source.index('if [[ "$mode" == --check-staged-index ]]; then'):
                       source.index('if [[ "$mode" == --plan ]]; then')]
        revision = "a" * 40
        harness = r"""
set -Eeuo pipefail
mode=--check-staged-index
rag_src='/synthetic/source path/manual_rag.py'
expected="$1"
fail(){ echo "$*" >&2; exit 1; }
runuser(){
  [[ "$#" == 10 && "$1" == -u && "$2" == sirusai &&
     "$3" == -- && "$4" == python3 && "$5" == -I &&
     "$6" == -B && "$7" == "$rag_src" && "$8" == --verify-index &&
     "$9" == --index-revision && "${10}" == "$expected" ]] || return 80
  return "$fixture_result"
}
"""
        # Test the actual isolated dispatch branch (no system runuser or service).
        for result in (0, 1):
            proc = subprocess.run(["bash", "-c", harness + f"\nfixture_result={result}\n" +
                                   block + '\necho ACTIVATION_REACHED', "test", revision],
                                  capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, result, proc.stderr)
            self.assertNotIn("ACTIVATION_REACHED", proc.stdout)
            self.assertEqual("PASS: staged index verified" in proc.stdout, result == 0)
            if result:
                self.assertIn("leave prior index selected", proc.stderr)

    def test_legacy_apply_refuses_existing_or_dangling_marker(self):
        source = (pathlib.Path(__file__).resolve().parents[1] /
                  "gentoo" / "upgrade-in-place.sh").read_text()
        guard = source[source.index('# The legacy installer rebuilds'):
                       source.index('[[ -t 0 && -t 1 ]]')]
        with tempfile.TemporaryDirectory() as folder:
            marker = pathlib.Path(folder) / "manual-index-revision"
            guarded = guard.replace("/etc/sirus-ai-dual/manual-index-revision", '"$1"')
            cmd = 'fail(){ echo "$*" >&2; exit 1; }\n' + guarded + '\necho PROCEED'
            for kind in ("absent", "regular", "dangling"):
                with self.subTest(kind=kind):
                    if kind == "regular":
                        marker.write_text("malformed")
                    if kind == "dangling":
                        marker.unlink()
                        marker.symlink_to(pathlib.Path(folder) / "missing")
                    proc = subprocess.run(["bash", "-c", cmd, "test", str(marker)],
                                          capture_output=True, text=True, check=False)
                    self.assertEqual(proc.returncode, 0 if kind == "absent" else 1)
                    self.assertEqual("PROCEED" in proc.stdout, kind == "absent")
                    if kind != "absent":
                        self.assertIn("legacy apply refused", proc.stderr)


if __name__ == "__main__":
    unittest.main()
