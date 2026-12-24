import hashlib
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import source_health as health

class HealthTests(unittest.TestCase):
    def reader(self,url):
        key=next(k for k,v in health.ROUTES.items() if v==url)
        if key=="cms_home":return 200,b"SirusSofts", ""
        if key=="cms_admin":return 302,b"","/admin/login"
        if key=="ai_health":return 200,b'{"status":"ok","channel":"output-gateway"}',""
        return 200,b"trusted asset",""
    def test_fixed_routes_and_fresh_receipt_binds_asset(self):
        calls=[]
        def reader(url):calls.append(url);return self.reader(url)
        receipt=health.check(reader,now=100)
        sha=hashlib.sha256(b"trusted asset").hexdigest()
        for group in ("CMS:website","AI:frontend"):
            self.assertTrue(health.verify(group,receipt,sha,previous_id="old",started_at=100))
            self.assertFalse(health.verify(group,receipt,"f"*64))
            self.assertFalse(health.verify(group,receipt,sha,previous_id=receipt["probe_id"]))
            self.assertFalse(health.verify(group,receipt,sha,started_at=101))
        self.assertEqual(calls,list(health.ROUTES.values()))
    def test_admin_exposure_or_gateway_wrong_service_rejected(self):
        def reader(url):
            if url==health.ROUTES["cms_admin"]:return 200,b"private admin",""
            if url==health.ROUTES["ai_health"]:return 200,b'{"status":"ok","channel":"wrong"}',""
            return self.reader(url)
        receipt=health.check(reader,now=100)
        sha=hashlib.sha256(b"trusted asset").hexdigest()
        self.assertFalse(health.verify("CMS:website",receipt,sha))
        self.assertFalse(health.verify("AI:frontend",receipt,sha))
