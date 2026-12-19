"""Keep research workers off any model when starting explicitly for chat."""
import io
import json
from pathlib import Path
from types import SimpleNamespace
import sys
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
