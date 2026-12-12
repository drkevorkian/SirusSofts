import pathlib
import subprocess
import os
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
        self.assertIn('python3 -B "$rag_src" --check', preflight)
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


if __name__ == "__main__":
    unittest.main()
