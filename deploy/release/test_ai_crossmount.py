import errno,os,tempfile,pathlib,unittest
from unittest.mock import patch
import site_transaction as st
from source_bundles import AI_REQUIRED,Entry,digest
import hashlib

def entries(data):return [Entry(n,len(b),hashlib.sha256(b).hexdigest(),False) for n,b in sorted(data.items())]

class CrossMount(unittest.TestCase):
 def test_flat_file_exdev_apply_and_rollback(self):
  with tempfile.TemporaryDirectory() as d:
   base=pathlib.Path(d);root=base/"web";root.mkdir();rec=base/"recovery";rec.mkdir(mode=0o700)
   old={n:("old"+n).encode() for n in AI_REQUIRED};new={n:("new"+n).encode() for n in AI_REQUIRED}
   for n,b in old.items():(root/n).write_bytes(b)
   pre=digest("AI:frontend",entries(old),complete=True);target=digest("AI:frontend",entries(new),complete=True)
   def exdev(*a,**k):raise OSError(errno.EXDEV,"cross device")
   with patch.object(st.os,"rename",side_effect=exdev):
    result=st.apply_group("AI:frontend","a"*32,"b"*40,root,rec,pre,target,entries(new),new,uid=os.getuid(),gid=os.getgid(),lint=lambda *_:None,activate=lambda:None,health=lambda:True)
   self.assertEqual(result["state"],"verified")
   self.assertEqual({p.name:p.read_bytes() for p in root.iterdir()},new)
   with patch.object(st.os,"rename",side_effect=exdev):
    result=st.rollback_group("AI:frontend","a"*32,"c"*32,root,rec,uid=os.getuid(),gid=os.getgid(),lint=lambda *_:None,activate=lambda:None,health=lambda:True)
   self.assertEqual(result["state"],"rolled_back")
   self.assertEqual({p.name:p.read_bytes() for p in root.iterdir()},old)
 def test_non_ai_exdev_not_weakened(self):
  with patch.object(st.os,"rename",side_effect=OSError(errno.EXDEV,"cross device")):
   with self.assertRaises(OSError):st.move_managed("CMS:website","index.php",-1,-1)
 def test_zero_move_rollback_clears_intent_after_proof(self):
  with tempfile.TemporaryDirectory() as d:
   base=pathlib.Path(d);root=base/"web";root.mkdir();rec=base/"recovery";rec.mkdir(mode=0o700)
   old={n:("old"+n).encode() for n in AI_REQUIRED};new={n:("new"+n).encode() for n in AI_REQUIRED}
   for n,b in old.items():(root/n).write_bytes(b)
   pre=digest("AI:frontend",entries(old),complete=True);target=digest("AI:frontend",entries(new),complete=True)
   import json
   with patch.object(st,"move_managed",side_effect=OSError(errno.EXDEV,"cross device")):
    with self.assertRaises(st.BundleError):st.apply_group("AI:frontend","a"*32,"b"*40,root,rec,pre,target,entries(new),new,uid=os.getuid(),gid=os.getgid(),lint=lambda *_:None,activate=lambda:None,health=lambda:True)
   j=json.loads((rec/("a"*32)/"journal.json").read_text())
   self.assertEqual(j["state"],"rolled_back");self.assertIsNone(j["intent"]);self.assertEqual(j["moves"],[])
   self.assertEqual({p.name:p.read_bytes() for p in root.iterdir()},old)
if __name__=="__main__":unittest.main()

class RecoveryGate(unittest.TestCase):
 def test_exact_zero_move_only(self):
  from reconcile_ai_rollback import validate_journal
  i=dict(commit="b"*40,baseline_sha256="c"*64,target_sha256="d"*64)
  p="a"*32;j=dict(id=p,group="AI:frontend",**i,state="rolled_back",moves=[],intent=["old","TEMML_LICENSE.txt"],failed_phase="managed-file-swap")
  validate_journal(j,i,p)
  for change in (dict(moves=[["old","TEMML_LICENSE.txt"]]),dict(intent=["new","TEMML_LICENSE.txt"]),dict(state="rollback_required"),dict(baseline_sha256="e"*64)):
   with self.assertRaises(RuntimeError):validate_journal(dict(j,**change),i,p)
