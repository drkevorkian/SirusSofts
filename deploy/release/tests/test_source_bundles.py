import hashlib
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import source_bundles as sb

class BundleTests(unittest.TestCase):
    def fixture(self, group):
        paths = sb.REQUIRED[group]
        prefix=sb.PREFIXES[group]
        source={prefix+p:("fixture "+p).encode() for p in paths}
        tree=[]
        for p,raw in source.items():
            tree.append({"path":p,"type":"blob","mode":"100644","size":len(raw),
                         "sha":hashlib.sha1(f"blob {len(raw)}\0".encode()+raw).hexdigest()})
        def read(url,limit):
            return source[url.split("/"+"b"*40+"/")[1]]
        return {"truncated":False,"tree":tree},source,read

    def test_complete_groups_and_deterministic_digest(self):
        for group in sb.PREFIXES:
            tree,source,read=self.fixture(group)
            entries,files=sb.build_from_tree(group,"b"*40,tree,read)
            self.assertEqual(len(files),len(source))
            self.assertEqual(sb.digest(group,entries),sb.digest(group,list(reversed(entries))))
            changed=list(entries)
            item=changed[0]
            changed[0]=sb.Entry(item.path,item.size,"f"*64)
            self.assertNotEqual(sb.digest(group,entries),sb.digest(group,changed))

    def test_missing_file_rejected(self):
        tree,source,read=self.fixture("CMS:website")
        tree["tree"].pop()
        with self.assertRaises(sb.BundleError):
            sb.build_from_tree("CMS:website","b"*40,tree,read)

    def test_symlink_and_unknown_file_rejected(self):
        tree,source,read=self.fixture("CMS:website")
        tree["tree"][0]["mode"]="120000"
        with self.assertRaises(sb.BundleError):
            sb.build_from_tree("CMS:website","b"*40,tree,read)
        tree,source,read=self.fixture("CMS:website")
        tree["tree"].append(dict(tree["tree"][0],path="CMS/app/private.key"))
        with self.assertRaises(sb.BundleError):
            sb.build_from_tree("CMS:website","b"*40,tree,read)

    def test_wrong_blob_and_untrusted_commit_rejected(self):
        tree,source,read=self.fixture("AI:frontend")
        tree["tree"][0]["sha"]="0"*40
        with self.assertRaises(sb.BundleError):
            sb.build_from_tree("AI:frontend","b"*40,tree,read)
        with self.assertRaises(sb.BundleError):
            sb.build_from_tree("AI:frontend","../main",tree,read)

    def test_truncated_and_duplicate_rejected(self):
        tree,source,read=self.fixture("CMS:website")
        with self.assertRaises(sb.BundleError):
            sb.build_from_tree("CMS:website","b"*40,dict(tree,truncated=True),read)
        tree["tree"].append(tree["tree"][0])
        with self.assertRaises(sb.BundleError):
            sb.build_from_tree("CMS:website","b"*40,tree,read)
