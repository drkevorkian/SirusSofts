import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import source_authority as authority
import ubuntu_controller as controller


class SourceAuthorityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.manifest = self.root / "current.json"
        self.head = "a" * 40
        self.calls = []
        self.path = authority.COMPONENTS[0]
        self.sha = hashlib.sha256(b"reviewed bytes").hexdigest()

    def fetch(self, url, limit):
        self.calls.append((url, limit))
        if url.endswith("/commits/main"):
            return json.dumps({"sha": self.head}).encode()
        self.assertTrue(url.startswith(
            f"https://raw.githubusercontent.com/{authority.REPOSITORY}/{self.head}/"))
        return b"reviewed bytes"

    def write(self, **changes):
        document = authority.refresh(reader=self.fetch, now=100)
        document.update(changes)
        authority.publish(document,self.manifest)

    def verify(self, **kwargs):
        return authority.verify(kwargs.pop("path",self.path),
            kwargs.pop("commit",self.head),kwargs.pop("target_sha",self.sha),
            manifest=self.manifest,owner_uid=os.geteuid(),now=kwargs.pop("now",101),
            **kwargs)

    def test_fixed_branch_and_artifact_urls_and_success(self):
        self.write()
        self.verify()
        self.assertEqual(len(self.calls), 1 + len(authority.COMPONENTS))
        self.assertEqual(self.calls[0][0],
            f"https://api.github.com/repos/{authority.REPOSITORY}/commits/main")

    def test_wrong_commit_sha_path_and_expired_manifest_rejected(self):
        self.write()
        for args in ({"commit":"b"*40},{"target_sha":"0"*64},
                    {"path":"../bad"},{"now":100+authority.MAX_AGE+1},{"now":99}):
            with self.subTest(args=args), self.assertRaises(authority.AuthorityError):
                self.verify(**args)

    def test_wrong_repo_or_incomplete_manifest_rejected(self):
        self.write(repository="other/repo")
        with self.assertRaises(authority.AuthorityError):
            self.verify()
        self.write(files={self.path:self.sha})
        with self.assertRaises(authority.AuthorityError):
            self.verify()

    def test_symlink_and_writeable_manifest_rejected(self):
        self.write()
        self.manifest.chmod(0o666)
        with self.assertRaises(authority.AuthorityError):
            self.verify()
        self.manifest.unlink()
        target = self.root / "elsewhere"
        target.write_text("{}")
        self.manifest.symlink_to(target)
        with self.assertRaises(authority.AuthorityError):
            self.verify()

    def test_invalid_branch_and_oversized_artifact_never_publish(self):
        def wrong(url,limit):
            return b'{"sha":"../../evil"}'
        with self.assertRaises(authority.AuthorityError):
            authority.refresh(reader=wrong)
        def oversized(url,limit):
            if url.endswith("/commits/main"):
                return json.dumps({"sha":self.head}).encode()
            return b"x" * (authority.MAX_FILE+1)
        with self.assertRaises(authority.AuthorityError):
            authority.refresh(reader=oversized)
        self.assertFalse(self.manifest.exists())

    def test_actual_controller_authorizes_before_apply(self):
        release = type("Fixture", (), {"path":self.path,"commit":self.head,
                                        "target_sha":self.sha,"baseline_sha":"c"*64})()
        request = {"id":"a"*32,"plan_id":"b"*32,"host":"ubuntu-primary","action":"apply"}
        plan={"id":request["plan_id"],"host":request["host"],"source_path":self.path,
              "state":"approved","commit_sha":self.head,"target_sha256":self.sha,
              "baseline_sha256":"c"*64,"approved_at":100}
        def queue(action,**kwargs):
            return {"ok":True,"request":request,"plan":plan} if action=="next" else {"ok":True}
        calls = []
        with patch.object(controller,"load_release",return_value=release), \
             patch.object(controller,"verify_source_authority",
                          side_effect=authority.AuthorityError("untrusted")):
            result=controller.process_privileged(queue=queue,
                installer=lambda rel:calls.append(rel),now=101)
        self.assertEqual(result,"failed")
        self.assertEqual(calls,[])
        with patch.object(controller,"load_release",return_value=release), \
             patch.object(controller,"verify_source_authority") as verify:
            result=controller.process_privileged(queue=queue,installer=lambda rel:{"state":"verified"},now=101)
            verify.assert_called_once_with(self.path,self.head,self.sha)
        self.assertEqual(result,"done")

class BundleAuthorityTests(unittest.TestCase):
    def test_fixed_commit_tree_group_cache_and_tamper(self):
        import source_bundles as bundles
        tree_sha="d"*40;head="b"*40
        source={}
        for group in ("CMS:website","AI:frontend"):
            prefix=bundles.PREFIXES[group]
            for path in bundles.REQUIRED[group]:
                source[prefix+path]=("fixture "+path).encode()
        tree=[]
        for path,raw in source.items():
            tree.append({"path":path,"type":"blob","mode":"100644","size":len(raw),
                         "sha":hashlib.sha1(f"blob {len(raw)}\0".encode()+raw).hexdigest()})
        calls=[]
        def reader(url,limit):
            calls.append(url)
            if url.endswith("/commits/main"):
                return json.dumps({"sha":head,"commit":{"tree":{"sha":tree_sha}}}).encode()
            if url.endswith(f"/git/trees/{tree_sha}?recursive=1"):
                return json.dumps({"sha":tree_sha,"truncated":False,"tree":tree}).encode()
            path=url.split("/"+head+"/")[1]
            return source.get(path,b"reviewed bytes")
        with tempfile.TemporaryDirectory() as temp:
            m=Path(temp)/"current.json"
            doc=authority.refresh_bundles(reader=reader,manifest=m,now=100)
            self.assertEqual(set(doc["groups"]),{"CMS:website","AI:frontend"})
            self.assertEqual(len(calls),2+len(authority.COMPONENTS)+len(source))
            sha=doc["groups"]["CMS:website"]
            entries,contents=authority.load_bundle("CMS:website",head,sha,manifest=m,
                                                   owner_uid=os.geteuid(),now=101)
            self.assertEqual(set(contents),bundles.CMS_REQUIRED)
            calls.clear()
            authority.refresh_bundles(reader=reader,manifest=m,now=200)
            self.assertEqual(len(calls),1+len(authority.COMPONENTS))
            payload=authority.bundle_path("CMS:website",m)
            obj=json.loads(payload.read_text())
            obj["contents"]["app/admin.php"]="dGFtcGVy"
            payload.write_text(json.dumps(obj))
            with self.assertRaises(authority.AuthorityError):
                authority.load_bundle("CMS:website",head,sha,manifest=m,
                                      owner_uid=os.geteuid(),now=201)
            calls.clear()
            authority.refresh_bundles(reader=reader,manifest=m,now=202)
            self.assertEqual(len(calls),2+len(authority.COMPONENTS)+len(source))
            with self.assertRaises(authority.AuthorityError):
                authority.load_bundle("CMS:website",head,sha,manifest=m,
                                      owner_uid=os.geteuid(),now=202+authority.MAX_AGE+1)
