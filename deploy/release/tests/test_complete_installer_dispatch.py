"""Execute the real install-loop and final mode dispatch in a shell fixture."""
from pathlib import Path
import subprocess
import tempfile
import unittest

class CompleteInstallerTest(unittest.TestCase):
    def test_file_permissions_do_not_change_dispatch_mode(self):
        source=(Path(__file__).resolve().parents[1]/"install-ubuntu.sh").read_text()
        loop_end=source.index('if [[ ! -f "$unit" ]]')
        loop_start=source.rindex('for script in ',0,loop_end)
        loop=source[loop_start:loop_end]
        dispatch=source[source.rindex('if [[ "$mode" == --complete ]]'): ]
        with tempfile.TemporaryDirectory() as d:
            for mode,expected in (("--complete",1),("--install",0)):
                code='set -eu\nmode="$1"; target="$2"; here="$2"; commit=fixture\n'
                code+='install(){ :; }\npython3(){ printf "BOOTSTRAP:%s\\n" "$*"; }\n'
                result=subprocess.run(["bash","-c",code+loop+dispatch,"fixture",mode,d],
                                      check=True,capture_output=True,text=True)
                self.assertEqual(result.stdout.count("BOOTSTRAP:"),expected)

if __name__=="__main__":unittest.main()
