"""Opt-in Windows GPU shares the private Gen Two router, without weakening leases."""
from contextlib import contextmanager
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"gentoo"))
import input_server as ai
from continuous_research import ContinuousResearch

class WindowsHybridTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name)
        self.db=self.base/'jobs.sqlite3'
        self.key=self.base/'secret'
        self.key.write_text('x'*32)
        ai.init_db(self.db)
        self.engine=ai.Engine(self.db,self.key,gpu_only=True,windows_hybrid=True)
        self.client=Mock()
        self.client.available.return_value=True
        for p in (patch.object(ai,'WINDOWS_CHAT_CLIENT',self.client),
                  patch.dict(ai.RESEARCH_WORKERS,windows=ai.WINDOWS_CHAT),
                  patch.dict(ai.WORKER_LOCKS,{ai.WINDOWS_CHAT:threading.RLock()})):
            p.start()
            self.addCleanup(p.stop)

    def test_no_opt_in_or_lease_no_probe_or_claim(self):
        for enabled,ready in ((False,True),(True,False)):
            self.engine.windows_hybrid=enabled
            self.client.available.return_value=ready
            with patch.object(ai,'worker_healthy',side_effect=AssertionError('probed')),patch.object(self.engine.continuous,'run_once',side_effect=AssertionError('claimed')):
                self.assertFalse(self.engine._continuous_step('windows'))

    def test_window_worker_only_admitted_by_matching_model_and_no_queued_chat(self):
        self.engine.continuous.control('configure',value={'target':'auto','background_concurrency':2})
        self.engine.continuous.control('enable')
        with patch.object(ai,'worker_healthy',return_value=True),patch.object(ai,'local_model_ids',return_value=[ai.DEFAULT_MODEL]),patch.object(self.engine.continuous,'run_once',return_value=True) as run:
            self.assertTrue(self.engine._continuous_step('windows'))
            self.assertEqual(run.call_args.kwargs,{'worker':'windows','model_id':ai.DEFAULT_MODEL})
            self.engine.enqueue([{'role':'user','content':'hello'}],'auto')
            run.reset_mock()
            self.assertFalse(self.engine._continuous_step('windows'))
            run.assert_not_called()
        with patch.object(ai,'worker_healthy',return_value=True),patch.object(ai,'local_model_ids',return_value=['wrong']),patch.object(self.engine.continuous,'run_once',return_value=True) as run:
            with sqlite3.connect(self.db) as c: c.execute("UPDATE jobs SET state='completed'")
            self.assertFalse(self.engine._continuous_step('windows'))
            run.assert_not_called()

    def test_context_budget_and_revocation(self):
        with patch.object(ai,'worker_context_size',return_value=2048),patch.object(ai,'worker_prompt_tokens',return_value=1000),patch.object(ai,'chat',return_value=('draft',{'completion_tokens':3})) as call:
            self.assertEqual(self.engine._continuous_infer([], 'windows',ai.DEFAULT_MODEL,'id'),('draft','windows',{'completion_tokens':3}))
            self.assertEqual(call.call_args.kwargs['max_tokens'],1016)
            self.client.available.return_value=False
            with self.assertRaisesRegex(RuntimeError,'not currently admitted'):
                self.engine._continuous_infer([], 'windows',ai.DEFAULT_MODEL,'id')
        self.client.available.return_value=True
        with patch.object(ai,'worker_context_size',return_value=512),patch.object(ai,'worker_prompt_tokens',return_value=400),patch.object(ai,'chat') as call:
            with self.assertRaisesRegex(RuntimeError,'complete source section'):
                self.engine._continuous_infer([], 'windows',ai.DEFAULT_MODEL,'id')
            call.assert_not_called()

    def test_hybrid_chat_fallback_never_duplicates_windows_generation(self):
        for mode,expected,expected_state in (('ready','windows','completed'),('lease_missing','nvidia','completed'),('pre_generation','nvidia','completed'),('timeout','windows','error')):
            self.client.available.return_value=mode!='lease_missing'
            job=self.engine.enqueue([{'role':'user','content':'synthetic'}],'auto')
            generated=[]
            def probe(url,timeout=.7): return url in (ai.WINDOWS_CHAT,ai.NVIDIA)
            def fit(url,raw,build,*a,**kw):
                if url==ai.WINDOWS_CHAT and mode=='pre_generation': raise RuntimeError('fixture')
                return raw,64
            def chat(url,*a,**kw):
                generated.append(url)
                if mode=='timeout': raise TimeoutError()
                return 'fixture answer'
            # choose_worker binds default probe at definition; use real local_open for /health.
            @contextmanager
            def local(url,**kw):
                if not any(url.startswith(e+'/') for e in (ai.WINDOWS_CHAT,ai.NVIDIA)): raise OSError('fixture offline')
                res=io.BytesIO(b'{}');res.status=200;yield res
            with patch.object(ai,'worker_healthy',side_effect=probe),patch.object(ai,'local_open',side_effect=local),patch.object(ai,'local_model_ids',return_value=[ai.DEFAULT_MODEL]),patch.object(ai,'fit_interactive_prompt',side_effect=fit),patch.object(ai,'chat',side_effect=chat):
                self.assertTrue(self.engine.run_one())
            self.assertEqual(generated,[ai.WINDOWS_CHAT if expected=='windows' else ai.NVIDIA])
            with ai.db_connect(self.db) as con:
                self.assertEqual(con.execute('SELECT worker,state FROM jobs WHERE id=?',(job,)).fetchone(),(expected,expected_state))

    def test_explicit_local_target_and_private_knowledge_not_sent_to_windows(self):
        for target,manual,knowledge in (('nvidia',False,False),('auto',True,False),('auto',False,True)):
            self.assertIsNone(ai.choose_windows_chat_worker(target,ai.DEFAULT_MODEL,manual,knowledge,wait=False))

    def test_window_chat_skips_busy_research_slot(self):
        lock=ai.WORKER_LOCKS[ai.WINDOWS_CHAT]
        entered=threading.Event()
        release=threading.Event()
        def hold():
            with lock:
                entered.set()
                release.wait()
        thread=threading.Thread(target=hold);thread.start()
        try:
            self.assertTrue(entered.wait(2))
            self.assertIsNone(ai.choose_windows_chat_worker('auto',ai.DEFAULT_MODEL,False,False,wait=False))
        finally: release.set();thread.join()

    def test_native_start_requires_enrollment_and_research_mode(self):
        for flags in (['--windows-hybrid'],['--windows-hybrid','--chat-only'],['--windows-hybrid','--mac-chat-only']):
            with patch.object(sys,'argv',['input_server.py']+flags),patch.object(sys,'stderr',io.StringIO()),patch.object(ai,'init_db') as db:
                with self.assertRaises(SystemExit): ai.main()
                db.assert_not_called()

if __name__=='__main__': unittest.main()
