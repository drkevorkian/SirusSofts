import hashlib
import http.client
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gentoo"))
from knowledge import KnowledgeIndex
from knowledge_handoff import PublishServer, ROUTE, _mac
from test_knowledge_batch import lines, pack


class TestKnowledgeHandoff(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        folder = Path(self.temp.name)
        self.destination = folder / "knowledge.jsonl"
        self.previous = lines("previous approved knowledge")
        self.destination.write_bytes(self.previous)
        self.key = b"k" * 32
        key_file = folder / "knowledge-publisher.key"
        key_file.write_bytes(self.key)
        key_file.chmod(0o600)
        self.server = PublishServer(0, self.destination, folder / "nonce.sqlite3", self.key)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.finish)

    def finish(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def test_requires_publisher_permission(self):
        client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=4)
        self.addCleanup(client.close)
        client.request("POST", ROUTE, b"fixture", {"Content-Type":"application/octet-stream"})
        self.assertEqual(client.getresponse().status, 403)
        self.assertEqual(self.destination.read_bytes(), self.previous)

    def test_bad_batch_preserves_prior_file_and_replay_is_rejected(self):
        good = pack(lines("first", "second"))
        payload = good[:-len(lines("second"))]
        timestamp, nonce = str(int(time.time())), "a" * 32
        digest = hashlib.sha256(payload).hexdigest()
        headers = {"Content-Type":"application/octet-stream", "X-Jarvis-Time":timestamp,
                   "X-Jarvis-Nonce":nonce, "X-Jarvis-Batch":digest,
                   "X-Jarvis-Signature":_mac(self.key,"sirus-knowledge-publish-v1",
                                             timestamp,nonce,digest,len(payload))}
        for expected in (422, 409):
            with self.subTest(expected=expected):
                client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=4)
                try:
                    client.request("POST", ROUTE, payload, headers)
                    with client.getresponse() as response:
                        self.assertEqual(response.status, expected)
                        response.read()
                finally:
                    client.close()
                self.assertEqual(self.destination.read_bytes(), self.previous)

    def test_complete_3104_reference_wire_publish_spools_and_keeps_original_on_bad_rows(self):
        large = lines("fictional torque " * 65)
        body = 3103 * large + lines("unique-final-reference")
        self.assertGreater(len(body), 512 * 1024)

        def publish(wire, nonce):
            timestamp, digest = str(int(time.time())), hashlib.sha256(wire).hexdigest()
            headers = {"Content-Type": "application/octet-stream", "X-Jarvis-Time": timestamp,
                       "X-Jarvis-Nonce": nonce, "X-Jarvis-Batch": digest,
                       "X-Jarvis-Signature": _mac(self.key, "sirus-knowledge-publish-v1",
                                                    timestamp, nonce, digest, len(wire))}
            client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=8)
            try:
                client.request("POST", ROUTE, wire, headers)
                with client.getresponse() as response:
                    return response.status, json.loads(response.read()), timestamp, digest
            finally:
                client.close()

        nonce = "b" * 32
        status, reply, stamp, digest = publish(pack(body), nonce)
        self.assertEqual(status, 200)
        self.assertEqual(reply, {"status": "published", "records": 3104,
                                 "sha256": digest, "nonce": nonce,
                                 "receipt": _mac(self.key, "sirus-knowledge-receipt-v1",
                                                    stamp, nonce, digest, 3104)})
        self.assertEqual(self.destination.read_bytes(), body)
        index = KnowledgeIndex.from_file(self.destination)
        self.assertEqual(index.retrieve("unique-final-reference")[0]["text"], "unique-final-reference")
        corrupt = 3103 * large + b'{"kind":"invalid"}\n'
        self.assertEqual(publish(pack(corrupt), "c" * 32)[0], 422)
        self.assertEqual(self.destination.read_bytes(), body)

    @unittest.skipUnless(os.environ.get("SIRUS_PHP_PUBLISH_COMMAND"), "PHP publisher not provided")
    def test_cms_admin_action_publishes_and_audits(self):
        env = os.environ | {"SIRUS_KNOWLEDGE_TEST":"1", "SIRUS_CMS_PRIVATE_ROOT":self.temp.name,
                            "SIRUS_AI_KNOWLEDGE_RELAY_PORT":str(self.server.server_port)}
        cmd = shlex.split(env["SIRUS_PHP_PUBLISH_COMMAND"])
        guest = subprocess.run(cmd+["--guest"], env=env, timeout=10, capture_output=True, text=True)
        self.assertNotEqual(guest.returncode, 0)
        self.assertEqual(self.destination.read_bytes(), self.previous)
        result = subprocess.run(cmd, env=env, timeout=12, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(json.loads(result.stdout), {"action":"ai-knowledge-published","reference":"records=1"})
        records = KnowledgeIndex.from_file(self.destination).records
        self.assertEqual([rec["text"] for rec in records], ["Torque fixture"])


    @unittest.skipUnless(os.environ.get("SIRUS_PHP_PUBLISH_COMMAND"), "PHP publisher not provided")
    def test_cms_admin_publishes_all_3104_reviewed_enabled_references(self):
        env = os.environ | {"SIRUS_KNOWLEDGE_TEST": "1", "SIRUS_CMS_PRIVATE_ROOT": self.temp.name,
                            "SIRUS_AI_KNOWLEDGE_RELAY_PORT": str(self.server.server_port)}
        cmd = shlex.split(env["SIRUS_PHP_PUBLISH_COMMAND"])
        result = subprocess.run(cmd + ["--large-fixture"], env=env,
                                timeout=20, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(json.loads(result.stdout), {"action": "ai-knowledge-published",
                                                     "reference": "records=3104"})
        index = KnowledgeIndex.from_file(self.destination)
        self.assertEqual(len(index.records), 3104)
        self.assertEqual(index.records[-1]["text"], "Final physics fixture")
        self.assertEqual(index.records[-1]["profile"], "physics")

    def run_form_status(self, *args, relay_port=None, fixture=None):
        env = os.environ | {"SIRUS_KNOWLEDGE_TEST":"1", "SIRUS_CMS_PRIVATE_ROOT":self.temp.name,
                            "SIRUS_AI_KNOWLEDGE_RELAY_PORT":str(relay_port or self.server.server_port)}
        cmd = shlex.split(env["SIRUS_PHP_PUBLISH_COMMAND"])
        if fixture is not None:
            cmd[-1] = str(fixture)
        result = subprocess.run(cmd+["--show-flash", *args], env=env, timeout=12,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], 303)
        self.assertEqual(report["flash"]["type"], "error")
        return report["flash"]["message"]

    @unittest.skipUnless(os.environ.get("SIRUS_PHP_PUBLISH_COMMAND"), "PHP publisher not provided")
    def test_missing_relay_redirects_with_setup_message_without_sending(self):
        message = self.run_form_status(relay_port="not-configured")
        self.assertEqual(message, "Nothing sent. The private Jarvis relay or publisher key is not configured.")
        self.assertEqual(self.destination.read_bytes(), self.previous)

    @unittest.skipUnless(os.environ.get("SIRUS_PHP_PUBLISH_COMMAND"), "PHP publisher not provided")
    def test_incomplete_release_redirects_without_sending(self):
        cms = Path(__file__).resolve().parents[2] / "CMS"
        for module in ("ai_knowledge_handoff.php", "ai_knowledge_batch.php"):
            with self.subTest(module=module), tempfile.TemporaryDirectory() as directory:
                stage = Path(directory)
                shutil.copytree(cms / "app", stage / "app", ignore=shutil.ignore_patterns(module))
                (stage / "tests").mkdir()
                fixture = stage / "tests" / "ai_knowledge_handoff_fixture.php"
                shutil.copyfile(cms / "tests" / fixture.name, fixture)
                self.assertEqual(self.run_form_status(fixture=fixture),
                                 "Nothing sent. The Jarvis publisher is incomplete on this website release.")
                self.assertEqual(self.destination.read_bytes(), self.previous)

    @unittest.skipUnless(os.environ.get("SIRUS_PHP_PUBLISH_COMMAND"), "PHP publisher not provided")
    def test_rejected_publish_redirects_without_claiming_delivery(self):
        Path(self.temp.name,"knowledge-publisher.key").write_bytes(b"z"*32)
        message = self.run_form_status()
        self.assertEqual(message, "Jarvis did not confirm publication. Check the receiver before retrying.")
        self.assertEqual(self.destination.read_bytes(), self.previous)

    @unittest.skipUnless(os.environ.get("SIRUS_PHP_PUBLISH_COMMAND"), "PHP publisher not provided")
    def test_confirmed_receipt_with_failed_audit_does_not_suggest_retry(self):
        message = self.run_form_status("--break-audit")
        self.assertIn("Jarvis accepted 1 reviewed references", message)
        self.assertIn("Do not resend", message)
        records = KnowledgeIndex.from_file(self.destination).records
        self.assertEqual([rec["text"] for rec in records], ["Torque fixture"])


if __name__ == "__main__":
    unittest.main()
