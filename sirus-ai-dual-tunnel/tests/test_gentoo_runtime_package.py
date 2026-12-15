"""Verify the installer manifests from a standalone, disposable installed layout."""

from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "gentoo"
REVIEWED_MODULES = (
    "reviewed_specification.py",
    "reviewed_spec_receipt.py",
    "reviewed_training_candidates.py",
)


def manifest(script: str, variable: str) -> tuple[str, ...]:
    source = (SOURCE / script).read_text(encoding="utf-8")
    entry = re.search(rf"^{variable}=\(([^)]+)\)$", source, flags=re.MULTILINE)
    if entry is None:
        raise AssertionError(f"{script} has no {variable} allowlist")
    return tuple(entry[1].split())


class GentooRuntimePackageTests(unittest.TestCase):
    def copy_modules(self, names, target):
        self.assertEqual(len(names), len(set(names)))
        for name in names:
            self.assertRegex(name, r"^[a-z][a-z0-9_]*\.py$")
            shutil.copyfile(SOURCE / name, target / name)

    def check_bundle(self, target):
        body = (
            "import sys; from pathlib import Path; "
            "sys.path.insert(0,sys.argv[1]); "
            "import input_server, manual_rag, reviewed_specification, "
            "reviewed_spec_receipt, reviewed_training_candidates; "
            "assert all(Path(m.__file__).parent == Path(sys.argv[1]) for m in "
            "(input_server, manual_rag, reviewed_specification, "
            "reviewed_spec_receipt, reviewed_training_candidates))"
        )
        run = subprocess.run([sys.executable, "-IB", "-c", body, str(target)],
                             cwd=target, text=True, capture_output=True, timeout=15)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_fresh_installer_contains_runnable_reviewed_modules(self):
        with tempfile.TemporaryDirectory() as root:
            target = Path(root)
            self.copy_modules(manifest("install.sh", "runtime_modules"), target)
            self.check_bundle(target)

    def test_upgrade_installs_both_new_modules_and_refreshes_existing_candidate_tool(self):
        with tempfile.TemporaryDirectory() as root:
            target = Path(root)
            fresh = manifest("install.sh", "runtime_modules")
            self.copy_modules(tuple(name for name in fresh if name not in REVIEWED_MODULES), target)
            # Emulate the existing install with no new review modules and an old preview tool.
            (target / "reviewed_training_candidates.py").write_text("# prior release\n", encoding="utf-8")
            upgraded = manifest("upgrade-in-place.sh", "research_modules")
            self.copy_modules(upgraded + ("input_server.py", "manual_rag.py"), target)
            for name in REVIEWED_MODULES:
                self.assertEqual((target / name).read_bytes(), (SOURCE / name).read_bytes())
            self.check_bundle(target)
