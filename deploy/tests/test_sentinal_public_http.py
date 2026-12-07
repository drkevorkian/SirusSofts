"""Offline HTTP checks for the public Sentinal projection (PHP CLI required)."""
from http.client import HTTPConnection
from pathlib import Path
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest


HANDLER = Path(__file__).resolve().parents[2] / "CMS/app/sentinal_public.php"
# Approved public HTML emitted by the independent exporter; no private data.
PUBLIC_ARTIFACT = b"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>SirusSofts Sentinal</title></head>
<body><main><h1>SirusSofts Sentinal</h1><p>Read-only public view. Security information is withheld at source.</p>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 340" width="100%" role="img" aria-label="Information withheld">
<rect width="640" height="340" fill="#fff"/>
<g fill="#000">
<rect x="24" y="24" width="592" height="30"/>
<rect x="24" y="68" width="592" height="30"/>
<rect x="24" y="112" width="592" height="30"/>
<rect x="24" y="156" width="592" height="30"/>
<rect x="24" y="200" width="592" height="30"/>
<rect x="24" y="244" width="592" height="30"/>
<rect x="24" y="288" width="592" height="30"/>
</g></svg></main></body></html>
"""
ROUTER = """<?php
require __DIR__ . '/CMS/app/sentinal_public.php';
cms_sentinal_dispatch((string)parse_url($_SERVER['REQUEST_URI'], PHP_URL_PATH));
http_response_code(404);
"""


class SentinalPublicHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        php = os.environ.get("PHP_BINARY") or shutil.which("php")
        if not php:
            raise RuntimeError("PHP CLI is required for the public projection HTTP test")
        tmp = tempfile.TemporaryDirectory(prefix="sentinal-public-test-")
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name)
        handler = root / "CMS/app/sentinal_public.php"
        handler.parent.mkdir(parents=True)
        shutil.copyfile(HANDLER, handler)
        router = root / "router.php"
        router.write_text(ROUTER, encoding="utf-8")
        cls.export = root / "private/sirus-cms/sentinal/public.html"
        cls.export.parent.mkdir(parents=True)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            cls.port = probe.getsockname()[1]
        cls.server = subprocess.Popen(
            [php, "-n", "-S", f"127.0.0.1:{cls.port}", str(router)],
            cwd=root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        cls.addClassCleanup(cls.stop_server)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if cls.server.poll() is not None:
                raise RuntimeError("PHP loopback test server exited during startup")
            try:
                with socket.create_connection(("127.0.0.1", cls.port), timeout=0.2):
                    return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("PHP loopback test server did not start")

    @classmethod
    def stop_server(cls):
        if cls.server.poll() is None:
            cls.server.terminate()
            try:
                cls.server.wait(timeout=3)
            except subprocess.TimeoutExpired:
                cls.server.kill()
                cls.server.wait(timeout=3)

    def setUp(self):
        self.export.unlink(missing_ok=True)

    def request(self, method, path="/sentinal"):
        client = HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            client.request(method, path)
            response = client.getresponse()
            return response.status, {k.lower(): v for k, v in response.getheaders()}, response.read()
        finally:
            client.close()

    def assert_safe_html(self, headers):
        self.assertEqual(headers.get("content-type"), "text/html; charset=utf-8")
        self.assertEqual(headers.get("cache-control"), "no-store")
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")
        csp = {p.strip() for p in headers.get("content-security-policy", "").split(";")}
        self.assertTrue({"default-src 'none'", "frame-ancestors 'none'",
                         "base-uri 'none'", "form-action 'none'"}.issubset(csp))

    def test_get_returns_only_approved_artifact_on_both_paths(self):
        self.export.write_bytes(PUBLIC_ARTIFACT)
        for path in ("/sentinal", "/sentinal/"):
            with self.subTest(path=path):
                status, headers, body = self.request("GET", path)
                self.assertEqual(status, 200)
                self.assert_safe_html(headers)
                self.assertEqual(body, PUBLIC_ARTIFACT)

    def test_head_has_policy_but_no_body(self):
        self.export.write_bytes(PUBLIC_ARTIFACT)
        status, headers, body = self.request("HEAD")
        self.assertEqual(status, 200)
        self.assert_safe_html(headers)
        self.assertEqual(body, b"")

    def test_non_read_method_is_rejected(self):
        self.export.write_bytes(PUBLIC_ARTIFACT)
        status, headers, body = self.request("POST")
        self.assertEqual(status, 405)
        self.assertEqual(headers.get("allow"), "GET, HEAD")
        self.assertEqual(body, b"")

    def test_missing_or_unapproved_artifact_fails_closed(self):
        for artifact in (None, b"", PUBLIC_ARTIFACT + b"x", b"x" * len(PUBLIC_ARTIFACT)):
            with self.subTest(length=None if artifact is None else len(artifact)):
                if artifact is not None:
                    self.export.write_bytes(artifact)
                status, headers, body = self.request("GET")
                self.assertEqual(status, 503)
                self.assertEqual(headers.get("cache-control"), "no-store")
                self.assertEqual(headers.get("content-type"), "text/plain; charset=utf-8")
                self.assertEqual(body, b"Public Sentinal display not provisioned.")
        status, headers, body = self.request("HEAD")
        self.assertEqual(status, 503)
        self.assertEqual(headers.get("cache-control"), "no-store")
        self.assertEqual(body, b"")

    def test_public_handler_has_no_administration(self):
        for path in ("/admin/sentinal", "/admin/sentinal/status"):
            with self.subTest(path=path):
                status, headers, body = self.request("GET", path)
                self.assertEqual(status, 403)
                self.assertEqual(headers.get("cache-control"), "no-store")
                self.assertEqual(headers.get("content-type"), "text/plain; charset=utf-8")
                self.assertEqual(body, b"Sentinal administration is available only on the local controller.")


if __name__ == "__main__":
    unittest.main()
