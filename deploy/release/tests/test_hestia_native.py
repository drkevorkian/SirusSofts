import stat
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from website_native import validate_root
from source_bundles import BundleError
class HestiaTests(unittest.TestCase):
    def test_actual_hestia_root_and_normal_site_owner(self):
        for group in (33,1003):
            validate_root(SimpleNamespace(st_mode=stat.S_IFDIR|0o751,st_uid=1003,st_gid=group),1003,{33,1003})
    def test_deny_unsafe_owners_groups_modes_and_symlink(self):
        for mode,uid,gid in ((stat.S_IFDIR|0o751,0,33),(stat.S_IFDIR|0o751,1003,99),(stat.S_IFDIR|0o771,1003,33),(stat.S_IFLNK|0o777,1003,33)):
            with self.assertRaises(BundleError):
                validate_root(SimpleNamespace(st_mode=mode,st_uid=uid,st_gid=gid),1003,{33,1003})

    def test_only_stale_asset_gets_bounded_retry(self):
        from website_native import bounded_health
        wanted="a"*64
        def receipt(protected=True,sha="b"*64):
            return {"routes":{"cms_home":{"status":200,"expected_brand":True},
                              "cms_admin":{"status":200,"protected":protected},
                              "cms_asset":{"status":200,"sha256":sha}}}
        q=iter([(False,receipt()),(True,receipt(sha=wanted))])
        delays=[]
        self.assertTrue(bounded_health("CMS:website",wanted,lambda:next(q),pause=delays.append))
        self.assertEqual(delays,[2])
        delays=[]
        self.assertFalse(bounded_health("CMS:website",wanted,lambda:(False,receipt(False)),pause=delays.append))
        self.assertEqual(delays,[])
        delays=[]
        self.assertFalse(bounded_health("CMS:website",wanted,lambda:(False,receipt()),pause=delays.append))
        self.assertEqual(delays,[2,4,8,16,30])
