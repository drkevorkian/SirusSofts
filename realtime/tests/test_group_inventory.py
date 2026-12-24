import importlib.util
import sqlite3
import tempfile
import time
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location("group_socket",Path(__file__).resolve().parents[1]/"server.py")
server=importlib.util.module_from_spec(spec);spec.loader.exec_module(server)

class GroupInventoryTests(unittest.TestCase):
    def test_only_fresh_valid_groups_join_snapshot(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)/"nodes";root.mkdir()
            data=root.parent/"data";data.mkdir()
            dbpath=data/"cms.sqlite3"
            now=int(time.time())
            with sqlite3.connect(dbpath) as db:
                db.execute("""CREATE TABLE cms_source_release_plans(
                    id TEXT,host TEXT,source_path TEXT,commit_sha TEXT,target_sha256 TEXT,
                    baseline_sha256 TEXT,state TEXT,created_at INTEGER,approved_at INTEGER)""")
                db.execute("""CREATE TABLE cms_source_group_inventory(
                    group_name TEXT,commit_sha TEXT,target_sha256 TEXT,baseline_sha256 TEXT,checked_at INTEGER)""")
                db.execute("INSERT INTO cms_source_group_inventory VALUES(?,?,?,?,?)",
                    ("CMS:website","a"*40,"b"*64,"c"*64,now))
                db.execute("INSERT INTO cms_source_group_inventory VALUES(?,?,?,?,?)",
                    ("AI:frontend","d"*40,"e"*64,"f"*64,now-1000))
            snap=server.snapshot(root)
            self.assertEqual(len(snap["source"]["groups"]),1)
            self.assertEqual(snap["source"]["groups"][0]["group_name"],"CMS:website")
            self.assertEqual(snap["source"]["candidates"][0]["commit"],"a"*40)
