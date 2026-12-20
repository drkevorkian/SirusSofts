"""Private Windows chat transport and routing, without a live Windows host."""
from contextlib import contextmanager
import http.server
import io
import json
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import unittest
from threading import Thread
from urllib.error import HTTPError, URLError
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gentoo"))
import input_server as ai


class WindowsChatTests(unittest.TestCase):
    def test_key_permissions_length_and_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / "key"
            key.write_text("a" * 64 + "\n")
            key.chmod(0o640)
            self.assertEqual(ai.read_windows_chat_key(key), "a" * 64)
            key.chmod(0o644)
            with self.assertRaises(ValueError):
                ai.read_windows_chat_key(key)
            key.chmod(0o640)
            alias = Path(directory) / "alias"
            alias.symlink_to(key)
            with self.assertRaises(OSError):
                ai.read_windows_chat_key(alias)
            key.write_text("a" * 64 + "\n\n\nother")
            with self.assertRaises(ValueError):
                ai.read_windows_chat_key(key)

    def test_bearer_is_scoped_to_fixed_paths_and_fresh_lease(self):
        worker = object.__new__(ai.WindowsChatClient)
        worker.key = "a" * 64
        worker.available = Mock(return_value=True)
        worker.opener = Mock()
        worker.open(ai.WINDOWS_CHAT + "/v1/models", None, 2)
        req = worker.opener.open.call_args.args[0]
        self.assertEqual(req.get_header("Authorization"), "Bearer " + worker.key)
        for suffix in ("/other", "/v1/models?external=1", "/v1/models#fragment"):
            with self.assertRaises(ValueError):
                worker.open(ai.WINDOWS_CHAT + suffix, None, 2)
        worker.available.return_value = False
        with self.assertRaises(RuntimeError):
            worker.open(ai.WINDOWS_CHAT + "/v1/chat/completions", b"{}", 2)
        worker.opener.open.assert_called_once()

    def test_lease_fails_closed_on_age_owner_permissions_and_file_type(self):
        worker = object.__new__(ai.WindowsChatClient)
        worker.ready_file = Mock()
        meta = worker.ready_file.lstat.return_value
        meta.st_uid = 0
        meta.st_mtime = 100
        meta.st_mode = 0o100644
        for now, ok in ((99, False), (100, True), (130, True), (131, False)):
            with patch.object(ai.time, "time", return_value=now):
                self.assertIs(worker.available(), ok)
        with patch.object(ai.time, "time", return_value=101):
            for owner, mode in ((1, 0o100644), (0, 0o100666), (0, 0o120644)):
                meta.st_uid, meta.st_mode = owner, mode
                self.assertFalse(worker.available())
            worker.ready_file.lstat.side_effect = FileNotFoundError
            self.assertFalse(worker.available())

    @unittest.skipUnless(shutil.which("openssl"), "openssl test fixture unavailable")
    def test_tls_rejects_wrong_certificate_before_sending_bearer(self):
        seen = []
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.headers.get("Authorization"))
                self.send_response(302 if len(seen) == 2 else 200)
                if len(seen) == 2:
                    self.send_header("Location", "/other")
                self.end_headers()

            def log_message(self, *_):
                pass

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            for name in ("enrolled", "wrong"):
                subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048",
                    "-nodes", "-days", "1", "-subj", "/CN=127.0.0.1",
                    "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", str(base / (name + ".key")),
                    "-out", str(base / (name + ".pem"))], check=True, capture_output=True)
            api_key = base / "api"
            api_key.write_text("b" * 64)
            api_key.chmod(0o600)
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(base / "enrolled.pem", base / "enrolled.key")
            with http.server.HTTPServer(("127.0.0.1", 0), Handler) as server:
                server.socket = tls.wrap_socket(server.socket, server_side=True)
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                worker_url = f"https://127.0.0.1:{server.server_port}"
                try:
                    with (patch.object(ai, "WINDOWS_CHAT", worker_url),
                          patch.object(ai.WindowsChatClient, "available", return_value=True)):
                        wrong = ai.WindowsChatClient(base / "wrong.pem", api_key, base / "ready")
                        with self.assertRaises(URLError):
                            wrong.open(worker_url + "/v1/models", None, 2)
                        self.assertFalse(seen)
                        good = ai.WindowsChatClient(base / "enrolled.pem", api_key, base / "ready")
                        with good.open(worker_url + "/v1/models", None, 2) as response:
                            self.assertEqual(response.status, 200)
                        with self.assertRaises(HTTPError) as redirect:
                            good.open(worker_url + "/v1/models", None, 2)
                        self.assertEqual(redirect.exception.code, 302)
                        self.assertEqual(seen, ["Bearer " + "b" * 64] * 2)
                finally:
                    server.shutdown()
                    thread.join(2)

    def test_queue_uses_windows_or_mac_without_duplicate_generation(self):
        cases = (
            ("ready", "windows", "completed", [ai.WINDOWS_CHAT]),
            ("wrong_model", "mac", "completed", [ai.MAC_RESEARCH]),
            ("offline", "mac", "completed", [ai.MAC_RESEARCH]),
            ("no_lease", "mac", "completed", [ai.MAC_RESEARCH]),
            ("manual", "mac", "completed", [ai.MAC_RESEARCH]),
            ("approved_manual", "windows", "completed", [ai.WINDOWS_CHAT]),
            ("approved_manual_offline", "mac", "completed", [ai.MAC_RESEARCH]),
            ("approved_manual_extra", "mac", "completed", [ai.MAC_RESEARCH]),
            ("before_generation", "mac", "completed", [ai.MAC_RESEARCH]),
            ("ambiguous_timeout", "windows", "error", [ai.WINDOWS_CHAT]),
            ("normal_stop", "windows", "completed", [ai.WINDOWS_CHAT]),
            ("length_capped", "windows", "completed", [ai.WINDOWS_CHAT]),
            ("mac_length_capped", "mac", "completed", [ai.MAC_RESEARCH]),
            ("null_content", "windows", "error", [ai.WINDOWS_CHAT]),
            ("blank_content", "windows", "error", [ai.WINDOWS_CHAT]),
            ("non_text_content", "windows", "error", [ai.WINDOWS_CHAT]),
            ("no_choices", "windows", "error", [ai.WINDOWS_CHAT]),
            ("unreadable_json", "windows", "error", [ai.WINDOWS_CHAT]),
            ("length_without_text", "windows", "error", [ai.WINDOWS_CHAT]),
        )
        for scenario, expected_worker, expected_state, expected_generations in cases:
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as directory:
                db = Path(directory) / "db"
                secret = Path(directory) / "secret"
                secret.write_text("x" * 32)
                ai.init_db(db)
                approved = scenario.startswith("approved_manual")
                engine = ai.Engine(db, secret, mac_chat_only=True, windows_approved_manuals=approved)
                if scenario == "approved_manual_extra":
                    engine.knowledge = Mock()
                    engine.knowledge.augment_messages.side_effect = lambda messages, profile: messages
                use_manuals = scenario == "manual" or approved
                excerpt = {"role": "system", "content": "Synthetic approved excerpt only."}
                def augment(messages, *_a, **_k):
                    return [excerpt, *messages]
                job = engine.enqueue([{"role": "user", "content": "Synthetic question."}],
                                     "auto", use_manuals=use_manuals,
                                     manual_query="synthetic" if use_manuals else "")
                windows = Mock()
                windows.available.return_value = scenario not in ("no_lease", "mac_length_capped")
                long_answer = "Fixture reply " * 3000
                generations = []
                contacted = []

                @contextmanager
                def endpoint(url, **kwargs):
                    base, suffix = url.split("/", 3)[2:]
                    base = ("https://" if url.startswith("https") else "http://") + base
                    suffix = "/" + suffix
                    contacted.append(base)
                    if base == ai.WINDOWS_CHAT:
                        if scenario in ("offline", "approved_manual_offline"):
                            raise OSError("synthetic disconnect")
                        if scenario == "before_generation" and suffix == "/props":
                            raise OSError("synthetic disconnect")
                    if suffix == "/v1/chat/completions":
                        generations.append(base)
                        if use_manuals:
                            self.assertIn(excerpt, json.loads(kwargs["data"])["messages"])
                        if scenario == "ambiguous_timeout":
                            raise TimeoutError("synthetic timeout")
                    model = "other" if base == ai.WINDOWS_CHAT and scenario == "wrong_model" else ai.DEFAULT_MODEL
                    payload = {
                        "/health": {},
                        "/v1/models": {"data": [{"id": model}]},
                        "/props": {"default_generation_settings": {"n_ctx": 2048}},
                        "/apply-template": {"prompt": "fixture"},
                        "/tokenize": {"tokens": [1] * 128},
                        "/v1/chat/completions": {"choices": [{"message": {"content": "Fixture reply"}}]},
                    }[suffix]
                    if suffix == "/v1/chat/completions":
                        if scenario == "no_choices":
                            payload["choices"] = []
                        if payload["choices"]:
                            choice = payload["choices"][0]
                            if scenario == "normal_stop":
                                choice["finish_reason"] = "stop"
                            if scenario in ("length_capped", "mac_length_capped", "length_without_text"):
                                choice["finish_reason"] = "length"
                                choice["message"]["content"] = long_answer if scenario == "length_capped" else (
                                    None if scenario == "length_without_text" else "Fixture reply")
                            if scenario in ("null_content", "blank_content", "non_text_content"):
                                choice["message"]["content"] = {
                                    "null_content": None, "blank_content": "  ", "non_text_content": ["invalid"],
                                }[scenario]
                    response = io.BytesIO(
                        b"not valid JSON" if suffix == "/v1/chat/completions" and scenario == "unreadable_json"
                        else json.dumps(payload).encode())
                    response.status = 200
                    yield response

                with (patch.object(ai, "WINDOWS_CHAT_CLIENT", windows),
                      patch.object(ai, "local_open", side_effect=endpoint),
                      patch.object(ai, "augment_manuals", side_effect=augment)):
                    self.assertTrue(engine.run_one())
                with ai.db_connect(db) as con:
                    state, worker = con.execute("SELECT state,worker FROM jobs WHERE id=?", (job,)).fetchone()
                    events = con.execute("SELECT seq,type,content,worker FROM outbox WHERE job_id=? ORDER BY seq",
                                         (job,)).fetchall()
                self.assertEqual((state, worker), (expected_state, expected_worker))
                terminal = events[-1]
                self.assertEqual(terminal[1], expected_state)
                if scenario in ("length_capped", "mac_length_capped"):
                    displayed = "".join(content for _, kind, content, _ in events if kind in ("chunk", "completed"))
                    expected = "Incomplete answer: the model reached its output limit.\n\n" + (
                        long_answer if scenario == "length_capped" else "Fixture reply")
                    self.assertEqual(displayed, expected)
                    if scenario == "length_capped":
                        self.assertEqual(terminal[2], "")
                        self.assert_website_snapshot(directory, job, events, expected)
                elif scenario in ("ready", "normal_stop"):
                    self.assertEqual(terminal[2], "Fixture reply")
                elif scenario in ("null_content", "blank_content", "non_text_content"):
                    self.assertEqual(terminal[2], "The model returned no answer text.")
                elif scenario == "length_without_text":
                    self.assertEqual(terminal[2], "The model reached its output limit before returning answer text.")
                elif scenario in ("no_choices", "unreadable_json"):
                    self.assertEqual(terminal[2], "Model returned an unreadable response.")
                self.assertEqual(generations, expected_generations)
                self.assertLessEqual(set(contacted), {ai.WINDOWS_CHAT, ai.MAC_RESEARCH})
                if scenario in ("manual", "no_lease", "approved_manual_extra"):
                    self.assertNotIn(ai.WINDOWS_CHAT, contacted)

    def assert_website_snapshot(self, directory, job, events, expected):
        # Exercise the loopback gateway JSON snapshot consumed by the CMS.
        # The persisted API status remains complete, but the answer is marked.
        from test_stack import out, request, server
        output_db = str(Path(directory, "events.db"))
        out.init_db(output_db)
        gateway = server(out.Handler)
        gateway.db = output_db
        gateway.secret = "a" * 64
        base = "http://127.0.0.1:%d" % gateway.server_port
        try:
            for seq, kind, content, worker in events:
                status, _ = request(base + "/internal/push",
                                    {"job_id": job, "seq": seq, "type": kind,
                                     "content": content, "worker": worker},
                                    {"X-Sirus-AI-Token": gateway.secret})
                self.assertEqual(status, 200)
            status, data = request(base + "/api/out/snapshot/" + job)
            self.assertEqual(status, 200)
            self.assertEqual(data["events"][-1]["type"], "completed")
            self.assertEqual(data["events"][-1]["worker"], "windows")
            self.assertEqual("".join(e["content"] for e in data["events"]
                                     if e["type"] in ("chunk", "completed")), expected)
        finally:
            gateway.shutdown()
            gateway.server_close()


if __name__ == "__main__":
    unittest.main()
