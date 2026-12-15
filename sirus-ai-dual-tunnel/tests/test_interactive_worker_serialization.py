"""No real models, GPU, network, or manual data used in these concurrency tests."""
import contextlib
from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gentoo"))
import input_server as ai


class WorkerSerializationTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.db = Path(td.name) / "queue.sqlite3"
        secret = Path(td.name) / "secret"
        secret.write_text("x" * 32)
        ai.init_db(self.db)
        self.engine = ai.Engine(self.db, secret)
        self.message = [{"role": "user", "content": "Fictional workshop note."}]

    def _state(self, job):
        with contextlib.closing(sqlite3.connect(self.db)) as con:
            return con.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()[0]

    def test_inflight_pdf_and_entire_chat_request_chain_never_overlap(self):
        with sqlite3.connect(self.db) as con:
            con.execute("UPDATE cr_config SET mode='running',target='amd' WHERE id=1")
        entered = threading.Event()
        finish = threading.Event()
        overlap = threading.Event()
        tracker = threading.Lock()
        counts = {"active":0,"peak":0}
        order = []
        local = threading.local()

        @contextlib.contextmanager
        def endpoint(url, *, timeout=None, data=None):
            self.assertTrue(url.startswith(ai.AMD))
            path = url[len(ai.AMD):]
            with tracker:
                counts["active"] += 1
                counts["peak"] = max(counts["peak"], counts["active"])
                if counts["active"] > 1: overlap.set()
                order.append((getattr(local,"role","chat"), path))
            try:
                if path == "/v1/chat/completions" and getattr(local,"role","chat") == "pdf":
                    entered.set()
                    if not finish.wait(6):
                        raise AssertionError("test did not release synthetic PDF worker")
                payload = {
                    "/health":{},
                    "/v1/models":{"data":[{"id":ai.DEFAULT_MODEL}]},
                    "/props":{"default_generation_settings":{"n_ctx":2048}},
                    "/apply-template":{"prompt":"fictional prompt"},
                    "/tokenize":{"tokens":[1]*128},
                    "/v1/chat/completions":{"choices":[{"message":{"content":"synthetic"}}]},
                }[path]
                response=io.BytesIO(json.dumps(payload).encode())
                response.status=200
                yield response
            finally:
                with tracker: counts["active"] -= 1

        def pdf_run(infer, **kw):
            infer(self.message, "amd", ai.DEFAULT_MODEL, "a"*32)
            return True

        def pdf_dispatch():
            local.role="pdf"
            return self.engine._continuous_step("amd")

        with patch.object(ai,"local_open",side_effect=endpoint), (
            patch.object(self.engine.continuous,"run_once",side_effect=pdf_run)
        ), ThreadPoolExecutor(2) as pool:
            pdf=pool.submit(pdf_dispatch)
            self.assertTrue(entered.wait(3))
            try:
                job=self.engine.enqueue(self.message,"amd")
                chat=pool.submit(self.engine.run_one)
                end=time.monotonic()+3
                while self._state(job) != "running" and time.monotonic()<end:
                    time.sleep(0.01)
                self.assertEqual(self._state(job),"running")
                overlapped = overlap.wait(0.25)
                self.assertFalse(self.engine._continuous_step("amd"))
            finally:
                finish.set()
            self.assertTrue(pdf.result(timeout=4))
            self.assertTrue(chat.result(timeout=4))
        self.assertFalse(overlapped, "chat called the occupied PDF model")
        self.assertEqual(counts["peak"],1)
        self.assertEqual(self._state(job),"completed")
        chat_only=[p for role,p in order if role == "chat"]
        self.assertEqual(chat_only,["/health","/v1/models","/props","/apply-template",
                                   "/tokenize","/v1/models","/v1/chat/completions"])

    def test_fit_exception_releases_slot_and_leaves_durable_error(self):
        job=self.engine.enqueue(self.message,"amd")
        with patch.object(ai,"choose_worker",return_value=("amd",ai.AMD)), (
            patch.object(ai,"fit_interactive_prompt",side_effect=RuntimeError("fixture preflight failure"))
        ), patch.object(ai,"chat") as chat:
            self.assertTrue(self.engine.run_one())
        chat.assert_not_called()
        self.assertEqual(self._state(job),"error")
        lock=ai.WORKER_LOCKS[ai.AMD]
        with ThreadPoolExecutor(1) as pool:
            def probe():
                if not lock.acquire(blocking=False): return False
                lock.release()
                return True
            self.assertTrue(pool.submit(probe).result(timeout=3))

    def test_fallback_does_not_hold_primary_slot(self):
        fallback_name, fallback_url = (("nvidia", ai.NVIDIA) if hasattr(self.engine,"gpu_only")
                                       else ("cpu", ai.CPU))
        job=self.engine.enqueue(self.message,"auto")
        seen=[]
        def fit(url,*args,**kwargs):
            seen.append(url)
            lock=ai.WORKER_LOCKS[url]
            primary=ai.WORKER_LOCKS[ai.AMD]
            def available(slot):
                if not slot.acquire(blocking=False): return False
                slot.release()
                return True
            with ThreadPoolExecutor(1) as pool:
                self.assertFalse(pool.submit(available,lock).result(timeout=3))
                if url != ai.AMD:
                    self.assertTrue(pool.submit(available,primary).result(timeout=3))
            return self.message,128
        with patch.object(ai,"choose_worker",side_effect=[("amd",ai.AMD),(fallback_name,fallback_url)]), (
            patch.object(ai,"fit_interactive_prompt",side_effect=fit)
        ), patch.object(ai,"worker_healthy",return_value=True), (
            patch.object(ai,"local_model_ids",return_value=[ai.DEFAULT_MODEL])
        ), patch.object(ai,"chat",side_effect=[TimeoutError(),"safe fallback"]):
            self.assertTrue(self.engine.run_one())
        self.assertEqual(self._state(job),"completed")
        self.assertEqual(seen,[ai.AMD,fallback_url])

if __name__ == "__main__":
    unittest.main()
