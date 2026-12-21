"""Exercise actual durable queue context fitting without loading a GPU."""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'gentoo'))
import input_server as ai
import manual_rag as rag


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.user = {'role':'user','content':'current question'}
        self.history = [{'role':'user','content':'old question'},
                        {'role':'assistant','content':'old answer'},self.user]
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(ai,'worker_context_size',return_value=2048).start()
        mock.patch.object(ai,'worker_prompt_tokens',
                          side_effect=lambda url,m: sum(len(x['content']) for x in m)).start()

    def test_8192_requested_fits_small_window(self):
        prompt,cap=ai.fit_interactive_prompt(ai.AMD,[self.user],lambda m,b:m,8192)
        self.assertEqual(prompt,[self.user])
        self.assertEqual(cap,2048-32-len(self.user['content']))

    def test_small_requested_cap_is_preserved(self):
        _,cap=ai.fit_interactive_prompt(ai.AMD,[self.user],lambda m,b:m,64)
        self.assertEqual(cap,64)

    def test_old_turns_removed_without_dropping_question_or_system(self):
        history=[{'role':'user','content':'x'*1700},
                 {'role':'assistant','content':'y'*800},self.user]
        system={'role':'system','content':'sources'}
        prompt,cap=ai.fit_interactive_prompt(ai.AMD,history,
                                             lambda m,b:[system]+m,8192)
        self.assertEqual(prompt,[system,self.user])
        self.assertGreater(cap,256)

    def test_complete_manual_context_rebuilt_and_cap_measured(self):
        seen=[]
        def build(messages,budget):
            seen.append(budget)
            return [{'role':'system','content':'LOCAL MANUAL RETRIEVAL:\n[M1] '
                     +'x'*(budget//2 if budget else 3000)}]+messages
        prompt,cap=ai.fit_interactive_prompt(ai.AMD,self.history,build,8192,use_manuals=True)
        self.assertIn(2600,seen)
        self.assertEqual(prompt[-1],self.user)
        self.assertNotIn(self.history[0],prompt)
        self.assertLessEqual(sum(len(m['content']) for m in prompt)+cap+32,2048)

    def test_no_source_silent_removal(self):
        def build(messages,budget):
            return [{'role':'system','content':'LOCAL MANUAL RETRIEVAL:\n'+
                     ('[M1] '+'x'*3000 if budget is None else 'no refs')}]+messages
        with self.assertRaisesRegex(RuntimeError,'exceed'):
            ai.fit_interactive_prompt(ai.AMD,[self.user],build,8192,use_manuals=True)

    def test_oversized_latest_question_refused(self):
        with self.assertRaisesRegex(RuntimeError,'exceed'):
            ai.fit_interactive_prompt(ai.AMD,[{'role':'user','content':'x'*2500}],lambda m,b:m,8192)

    def test_queue_completed_and_uses_exact_bounded_evidence(self):
        with tempfile.TemporaryDirectory() as d:
            db=str(Path(d)/'input.sqlite3')
            ai.init_db(db)
            eng=ai.Engine.__new__(ai.Engine)
            eng.db=db
            eng.knowledge=None
            eng.gpu_percent=100
            eng.gpu_only=True
            eng.interactive_amd2=False
            eng.manual_index=Path(d)/"selected.sqlite"
            eng.sampling_profile=ai.SamplingProfile(temperature=0.3)
            question={'role':'user','content':'current question'}
            job=eng.enqueue([{'role':'user','content':'x'*1600},
                             {'role':'assistant','content':'y'*1000},question],
                             'amd',max_tokens=8192,use_manuals=True,manual_query='question')
            def make_manual(messages,query,**kw):
                self.assertEqual(kw.get('index'), eng.manual_index)
                return [{'role':'system','content':'LOCAL MANUAL RETRIEVAL:\n[M1] test.pdf | PDF page 1 | SHA256 '+'a'*64+'\n[BEGIN MANUAL DATA]\n'+'x'*(2800 if 'max_context' not in kw else kw['max_context']//2)+'\n[END MANUAL DATA]\n'}]+messages
            with mock.patch.object(ai,'choose_worker',return_value=('amd',ai.AMD)), \
                 mock.patch.object(ai,'augment_manuals',side_effect=make_manual), \
                 mock.patch.object(ai,'chat',return_value='Source [M1].') as chat:
                self.assertTrue(eng.run_one())
            sent=chat.call_args.args[1]
            cap=chat.call_args.kwargs['max_tokens']
            self.assertEqual(chat.call_args.kwargs['sampling_profile'], eng.sampling_profile)
            self.assertEqual(sent[-1],question)
            self.assertLessEqual(sum(len(m['content']) for m in sent)+cap+32,2048)
            with sqlite3.connect(db) as con:
                self.assertEqual(con.execute('SELECT state FROM jobs WHERE id=?',(job,)).fetchone()[0],'completed')
                self.assertIn('test.pdf',con.execute("SELECT content FROM outbox WHERE job_id=? AND type='completed'",(job,)).fetchone()[0])


    def test_manual_followup_scope_is_bound_before_history_trimming(self):
        with tempfile.TemporaryDirectory() as d:
            db=str(Path(d)/'queue.sqlite3')
            ai.init_db(db)
            eng=ai.Engine.__new__(ai.Engine)
            eng.db=db
            eng.knowledge=None
            eng.gpu_percent=100
            eng.gpu_only=True
            eng.interactive_amd2=False
            question="What torque on the same vehicle?"
            messages=[{"role":"user","content":"MY24 Defender HD10: where is the plug?"},
                      {"role":"assistant","content":"y"*2300},
                      {"role":"user","content":question}]
            job=eng.enqueue(messages,'amd',max_tokens=256,use_manuals=True,manual_query=question)
            from manual_page_compare import answer
            def augment(messages, query, **kwargs):
                self.assertEqual(query,question+" Defender HD10 MY2024")
                return self.compact_evidence(messages,kwargs.get('max_context'))
            with mock.patch("manual_page_compare.answer",wraps=answer) as comparison, (
                mock.patch.object(ai,'choose_worker',return_value=('amd',ai.AMD))
            ), mock.patch.object(ai,'augment_manuals',side_effect=augment), (
                mock.patch.object(ai,'chat',return_value='Source [M1].')
            ) as model:
                self.assertTrue(eng.run_one())
            comparison.assert_called_once_with(question,messages)
            self.assertEqual(model.call_args.args[1][1:],messages[-1:])
            with sqlite3.connect(db) as con:
                self.assertEqual(con.execute('SELECT state FROM jobs WHERE id=?',(job,)).fetchone()[0],
                                 'completed')

    @staticmethod
    def compact_evidence(messages,budget):
        length=2600 if budget is None else budget//3
        header=('LOCAL MANUAL RETRIEVAL:\n[M1] fixture.pdf | PDF page 2 | SHA256 '+'a'*64
                +'\n[BEGIN MANUAL DATA]\n'+'x'*length+'\n[END MANUAL DATA]\n')
        return [{'role':'system','content':header}]+messages

    def test_compact_manual_restores_at_most_latest_complete_turn(self):
        older=[{'role':'user','content':'other older question'},
               {'role':'assistant','content':'other older answer'}]
        raw=older+self.history
        prompt,cap=ai.fit_interactive_prompt(ai.AMD,raw,self.compact_evidence,256,use_manuals=True)
        self.assertEqual(prompt[1:],self.history)
        self.assertEqual(cap,256)
        self.assertIn('PDF page 2',prompt[0]['content'])
        self.assertLessEqual(sum(len(x['content']) for x in prompt)+cap+32,2048)
        self.assertEqual(raw,older+self.history)

    def test_compact_manual_keeps_safe_fit_when_recent_turn_cannot_be_restored(self):
        recent=[self.history[0],{'role':'assistant','content':'x'*650},self.user]
        for raw in (recent,[self.history[0],self.user],[self.history[1],self.user]):
            with self.subTest(raw=raw):
                prompt,cap=ai.fit_interactive_prompt(ai.AMD,raw,self.compact_evidence,256,use_manuals=True)
                self.assertEqual(prompt[1:],[self.user])
                self.assertEqual(cap,256)
        checks=[]
        def measure(url,messages):
            checks.append(messages)
            # Only the extra best-effort measurement fails.
            if messages[-3:] == self.history and len(messages[0]['content']) < 2000:
                raise RuntimeError("fictional worker count disruption")
            return sum(len(x['content']) for x in messages)
        with mock.patch.object(ai,'worker_prompt_tokens',side_effect=measure):
            prompt,cap=ai.fit_interactive_prompt(ai.AMD,self.history,self.compact_evidence,256,use_manuals=True)
        self.assertEqual(len([r for r in checks if r[-3:]==self.history and len(r[0]['content'])<2000]),1)
        self.assertEqual(prompt[1:],[self.user])
        self.assertEqual(cap,256)

    def test_queue_generates_with_restored_turn_same_evidence_and_output_cap(self):
        with tempfile.TemporaryDirectory() as d:
            db=str(Path(d)/'queue.sqlite3')
            ai.init_db(db)
            engine=ai.Engine.__new__(ai.Engine)
            engine.db=db
            engine.knowledge=None
            engine.gpu_percent=100
            engine.gpu_only=True
            engine.interactive_amd2=False
            job=engine.enqueue(self.history,'amd',max_tokens=256,use_manuals=True,manual_query='question')
            def augment(messages,query,**kwargs):
                return self.compact_evidence(messages,kwargs.get('max_context'))
            with mock.patch.object(ai,'choose_worker',return_value=('amd',ai.AMD)), (
                mock.patch.object(ai,'augment_manuals',side_effect=augment)
            ), mock.patch.object(ai,'chat',return_value='Source [M1].') as model:
                self.assertTrue(engine.run_one())
            prompt=model.call_args.args[1]
            self.assertEqual(prompt[1:],self.history)
            self.assertEqual(model.call_args.kwargs['max_tokens'],256)
            trimmed, trimmed_cap = ai.fit_interactive_prompt(
                ai.AMD,[self.user],self.compact_evidence,256,use_manuals=True)
            self.assertEqual((prompt[0],256),(trimmed[0],trimmed_cap))
            with sqlite3.connect(db) as con:
                self.assertEqual(con.execute("SELECT state FROM jobs WHERE id=?",(job,)).fetchone()[0],"completed")
                answer=con.execute("SELECT content FROM outbox WHERE job_id=? AND type='completed'",(job,)).fetchone()[0]
                self.assertIn("fixture.pdf",answer)

    def test_manual_budget_preserves_full_heading_and_data_delimiters(self):
        refs=[{'filename':'manual.pdf','page':1,'sha256':'a'*64,'text':'x '*2000},
              {'filename':'second.pdf','page':2,'sha256':'b'*64,'text':'y '*2000}]
        with mock.patch.object(rag,'retrieve',return_value=refs):
            result=rag.augment([self.user],'current question',max_context=1300)
        ctx=result[0]['content']
        self.assertLessEqual(len(ctx),1300)
        self.assertIn('[M1] manual.pdf',ctx)
        self.assertEqual(ctx.count('[BEGIN MANUAL DATA]'),ctx.count('[END MANUAL DATA]'))

if __name__=='__main__':
    unittest.main()
