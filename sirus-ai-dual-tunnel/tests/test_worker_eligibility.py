from functools import partial
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'gentoo'))
import input_server as ai

JOB='a'*32
MODEL='sirussofts-coder'


class EligibilityTests(unittest.TestCase):
    def test_strict_gpu_only_never_probes_cpu(self):
        probed=[]
        def probe(url):
            probed.append(url)
            return url == ai.CPU
        for target in ('auto','cpu'):
            with self.assertRaises(RuntimeError):
                ai.choose_worker(JOB,target,gpu_only=True,probe=probe)
        self.assertNotIn(ai.CPU,probed)

    def test_eligible_interactive_secondary_and_loaded_model(self):
        healthy={ai.AMD,ai.AMD2_RESEARCH,ai.CPU}
        def models(url):
            return [MODEL] if url != ai.AMD else ['other']
        with patch.dict(ai.RESEARCH_WORKERS,amd2=ai.AMD2_RESEARCH), \
             patch.dict(ai.WORKER_LOCKS,{ai.AMD2_RESEARCH:threading.RLock()}), \
             patch.object(ai,'amd2_research_enabled',return_value=True), \
             patch.object(ai,'local_model_ids',side_effect=models):
            args=dict(probe=healthy.__contains__,model_id=MODEL,preferred_gpu='amd',gpu_only=True)
            self.assertEqual(ai.choose_worker(JOB,'auto',interactive_amd2=True,**args),
                             ('amd2',ai.AMD2_RESEARCH))
            with self.assertRaises(RuntimeError):
                ai.choose_worker(JOB,'auto',**args)

    def test_on_disk_secondary_revocation_is_respected(self):
        with patch.dict(ai.RESEARCH_WORKERS,amd2=ai.AMD2_RESEARCH), \
             patch.dict(ai.WORKER_LOCKS,{ai.AMD2_RESEARCH:threading.RLock()}), \
             patch.object(ai,'amd2_research_enabled',return_value=False):
            with self.assertRaises(RuntimeError):
                ai.choose_worker(JOB,'auto',gpu_only=True,interactive_amd2=True,
                                 preferred_gpu='amd',probe={ai.AMD2_RESEARCH}.__contains__)

    def test_research_gpu_only_cannot_enter_cpu_or_mac(self):
        e=object.__new__(ai.Engine)
        e.gpu_only=True
        for name in ('cpu','mac'):
            self.assertFalse(e._continuous_step(name))
            with self.assertRaises(RuntimeError):
                e._continuous_infer([],name,MODEL,JOB)

    def test_requested_worker_never_silently_retargets(self):
        with self.assertRaises(RuntimeError):
            ai.choose_worker(JOB,'amd',gpu_only=True,probe={ai.NVIDIA}.__contains__)

    def test_interactive_retry_runs_once_on_eligible_worker(self):
        for has_fallback in (True, False):
            with self.subTest(has_fallback=has_fallback), tempfile.TemporaryDirectory() as td:
                db=Path(td)/'input.sqlite'
                secret=Path(td)/'secret'
                secret.write_text('x'*32)
                ai.init_db(db)
                e=ai.Engine(db,secret,gpu_only=True,interactive_amd2=True)
                job=e.enqueue([{'role':'user','content':'synthetic'}],'auto')
                healthy={ai.AMD,ai.CPU}
                if has_fallback:
                    healthy.add(ai.AMD2_RESEARCH)
                choose=partial(ai.choose_worker,probe=healthy.__contains__)
                with patch.dict(ai.RESEARCH_WORKERS,amd2=ai.AMD2_RESEARCH), \
                     patch.dict(ai.WORKER_LOCKS,{ai.AMD2_RESEARCH:threading.RLock()}), \
                     patch.object(ai,'amd2_research_enabled',return_value=True), \
                     patch.object(ai,'local_model_ids',return_value=[MODEL]), \
                     patch.object(ai,'choose_worker',side_effect=choose), \
                     patch.object(ai,'worker_context_size',side_effect=[2048,1024]), \
                     patch.object(ai,'worker_prompt_tokens',return_value=128), \
                     patch.object(ai,'chat',side_effect=[TimeoutError(), 'synthetic answer']) as chat:
                    self.assertTrue(e.run_one())
                    self.assertEqual([c.args[0] for c in chat.call_args_list],
                                     [ai.AMD,ai.AMD2_RESEARCH] if has_fallback else [ai.AMD])
                    self.assertEqual([c.kwargs['max_tokens'] for c in chat.call_args_list],
                                     [1888,864] if has_fallback else [1888])
                with ai.db_connect(db) as con:
                    state=con.execute('SELECT state FROM jobs WHERE id=?',(job,)).fetchone()[0]
                self.assertEqual(state,'completed' if has_fallback else 'error')
