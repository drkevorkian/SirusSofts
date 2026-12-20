"""Keep research workers off any model when starting explicitly for chat."""
from contextlib import contextmanager
import io
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gentoo"))
import input_server as ai


class ChatOnlyTests(unittest.TestCase):
    def startup(self, *argv):
        engine = Mock()
        with (patch.object(sys, "argv", ["input_server.py", *argv]),
              patch.object(ai, "resolve_index_selection"),
              patch.object(ai, "init_db"),
              patch.object(ai, "Engine", return_value=engine),
              patch.object(ai.threading, "Thread") as thread,
              patch.object(ai.http.server, "ThreadingHTTPServer") as server):
            ai.main()
        self.assertEqual(server.call_args.args[0], ("127.0.0.1",18082))
        self.assertIs(server.return_value.engine, engine)
        return engine, [call.kwargs["target"] for call in thread.call_args_list]

    def test_chat_only_launcher_starts_no_research_or_index_workers(self):
        engine, targets = self.startup("--chat-only", "--workers", "1")
        self.assertTrue(engine.chat_only)
        self.assertEqual(targets, [engine.worker_loop, engine.dispatch_loop])

    def test_existing_startup_still_starts_research_when_not_chat_only(self):
        engine, targets = self.startup("--workers", "1")
        self.assertFalse(engine.chat_only)
        self.assertEqual(targets.count(ai.role_thread), 4)

    def test_mac_only_requires_chat_only_single_worker_and_no_gpu_options(self):
        for flags in (
            ("--mac-chat-only", "--workers", "1"),
            ("--mac-chat-only", "--chat-only"),
            ("--mac-chat-only", "--chat-only", "--workers", "1", "--gpu-only"),
            ("--mac-chat-only", "--chat-only", "--workers", "1", "--interactive-amd2"),
        ):
            with (self.subTest(flags=flags), patch.object(sys, "argv", ["input_server.py", *flags]),
                  patch.object(sys, "stderr", io.StringIO()), patch.object(ai, "init_db") as init,
                  self.assertRaises(SystemExit) as err):
                ai.main()
            self.assertEqual(err.exception.code, 2)
            init.assert_not_called()
        engine, targets = self.startup("--chat-only", "--mac-chat-only", "--workers", "1")
        self.assertTrue(engine.chat_only)
        self.assertEqual(targets, [engine.worker_loop, engine.dispatch_loop])

    def test_windows_manual_consent_requires_windows_enrollment(self):
        flags = ["input_server.py", "--chat-only", "--mac-chat-only", "--workers", "1",
                 "--windows-approved-manuals"]
        with (patch.object(sys, "argv", flags), patch.object(sys, "stderr", io.StringIO()),
              patch.object(ai, "init_db") as init, self.assertRaises(SystemExit) as exc):
            ai.main()
        self.assertEqual(exc.exception.code, 2)
        init.assert_not_called()

    def test_mac_only_health_does_not_probe_gpu(self):
        handler = object.__new__(ai.Handler)
        handler.path = "/api/in/health"
        handler.respond = Mock()
        handler.server = SimpleNamespace(engine=SimpleNamespace(mac_chat_only=True,
            chat_only=True, gpu_only=False, gpu_percent=90,
            output_dispatch_status=Mock(snapshot=Mock(return_value={"ready": True}))))
        with (patch.object(ai, "worker_healthy", return_value=True) as health,
              patch.object(ai, "local_model_ids", return_value=[ai.DEFAULT_MODEL]) as models):
            handler.do_GET()
        health.assert_called_once_with(ai.MAC_RESEARCH)
        models.assert_called_once_with(ai.MAC_RESEARCH)
        result = handler.respond.call_args.args[1]
        self.assertEqual(result["models"], {"mac": [ai.DEFAULT_MODEL]})
        self.assertTrue(result["ready"])

    def test_mac_only_queue_delivers_or_fails_without_falling_back(self):
        model = ai.DEFAULT_MODEL
        for scenario, state in (("ok", "completed"), ("wrong_model", "error"),
                                ("offline", "error"), ("generation_error", "error")):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as directory:
                db = Path(directory) / "jobs.sqlite3"
                secret = Path(directory) / "secret"
                secret.write_text("x" * 32)
                ai.init_db(db)
                engine = ai.Engine(db, secret, mac_chat_only=True)
                msgs = [{"role": "user", "content": "A fictional workshop question."}]
                with self.assertRaisesRegex(ValueError, "auto"):
                    engine.enqueue(msgs, "amd")
                job = engine.enqueue(msgs, "auto")
                called = []

                @contextmanager
                def endpoint(url, **_kwargs):
                    self.assertTrue(url.startswith(ai.MAC_RESEARCH + "/"))
                    suffix = url[len(ai.MAC_RESEARCH):]
                    called.append(suffix)
                    if scenario == "offline" or (scenario == "generation_error" and
                                                   suffix == "/v1/chat/completions"):
                        raise OSError("synthetic failure")
                    payload = {
                        "/health": {},
                        "/v1/models": {"data": [{"id": "different" if scenario == "wrong_model" else model}]},
                        "/props": {"default_generation_settings": {"n_ctx": 2048}},
                        "/apply-template": {"prompt": "fixture"},
                        "/tokenize": {"tokens": [1] * 128},
                        "/v1/chat/completions": {"choices": [{"message": {"content": "Mac fixture answer"}}]},
                    }[suffix]
                    response = io.BytesIO(json.dumps(payload).encode())
                    response.status = 200
                    yield response

                with patch.object(ai, "local_open", side_effect=endpoint):
                    self.assertTrue(engine.run_one())
                with ai.db_connect(db) as con:
                    outcome, worker = con.execute("SELECT state,worker FROM jobs WHERE id=?", (job,)).fetchone()
                    self.assertEqual(outcome, state)
                    if scenario == "ok":
                        self.assertEqual(worker, "mac")
                        events = con.execute("SELECT content FROM outbox WHERE job_id=?", (job,)).fetchall()
                        self.assertIn(("Mac fixture answer",), events)
                self.assertEqual(called.count("/v1/chat/completions"), int(scenario in ("ok", "generation_error")))

    def post(self, path, body):
        h = object.__new__(ai.Handler)
        h.path = path
        payload = json.dumps(body).encode()
        h.headers = {"Content-Type":"application/json","Content-Length":str(len(payload))}
        h.rfile = io.BytesIO(payload)
        h.respond = Mock()
        h.server = SimpleNamespace(engine=Mock(chat_only=True))
        h.do_POST()
        return h

    def test_new_research_and_configuration_posts_are_denied_before_input_read(self):
        for path in ("/api/in/research", "/api/in/research/continuous/control",
                     "/api/in/research/evidence/control", "/api/in/research/procedures/control"):
            with self.subTest(path=path):
                h = self.post(path, {"action":"resume"})
                self.assertEqual(h.respond.call_args.args[0], 503 if path == "/api/in/research" else 403)
                self.assertEqual(h.rfile.tell(), 0)
                self.assertEqual(h.server.engine.mock_calls, [])

    def test_chat_and_read_only_manual_context_can_still_queue(self):
        h = self.post("/api/in/jobs", {"local_only":True, "use_manuals":True,
                      "messages":[{"role":"user","content":"Manual question"}]})
        self.assertEqual(h.respond.call_args.args[0], 202)
        self.assertTrue(h.server.engine.enqueue.call_args.kwargs["use_manuals"])


if __name__ == "__main__":
    unittest.main()
