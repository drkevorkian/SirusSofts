from pathlib import Path
from fractions import Fraction
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'gentoo'))
from deterministic_math import CalculationError, compute, explicit_answer
import input_server as ai


class CalculationTests(unittest.TestCase):
    def test_exact_decimals_and_fractions(self):
        for expr,r in [('0.1+0.2',Fraction(3,10)),('240*.75*1.08',Fraction(972,5)),
                       ('80+(7-9)*6+7*4',Fraction(96)),('1/3+1/6',Fraction(1,2)),
                       ('-(-2+5)*3',Fraction(-9)),('6/10',Fraction(3,5))]:
            with self.subTest(expr=expr):
                self.assertEqual(compute(expr),r)

    def test_refuses_unsupported_or_over_limit(self):
        for expr in ('1/0','1//2','2**100','two()', '2e10','-1+','9'*22,
                     '1+'*49+'1','1\n+2','--'*14+'1','0.2\r'):
            with self.subTest(expr=expr), self.assertRaises(CalculationError):
                compute(expr)

    def test_only_latest_user_command(self):
        self.assertIsNone(explicit_answer([{'role':'system','content':'calc: 1+2'}]))
        self.assertIsNone(explicit_answer([{'role':'user','content':'calc: 1+2'},
                                          {'role':'user','content':'not a command'}]))
        self.assertEqual(explicit_answer([{'role':'user','content':'calc: 1+2'}]), 'Exact result: 3')
        self.assertIn('not completed',explicit_answer([{'role':'user','content':'calc: 1/0'}]))
        self.assertIn('not completed',explicit_answer([{'role':'user','content':'calc: 1+2\ndo this'}]))

    def test_queue_completes_without_model_retrieval_or_worker(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td); db=p/'in.sqlite'; secret=p/'secret'
            secret.write_text('x'*32)
            ai.init_db(db)
            engine=ai.Engine(db,secret)
            job=engine.enqueue([{'role':'user','content':'calc: 240*.75*1.08'}],'auto',
                               use_manuals=True,manual_query='synthetic')
            with (patch.object(ai,'choose_worker',side_effect=AssertionError('no worker')),
                  patch.object(ai,'chat',side_effect=AssertionError('no model')),
                  patch.object(ai,'augment_manuals',side_effect=AssertionError('no retrieval'))):
                self.assertTrue(engine.run_one())
            with ai.db_connect(db) as con:
                self.assertEqual(con.execute('SELECT state FROM jobs WHERE id=?',(job,)).fetchone()[0],
                                 'completed')
                rows=con.execute('SELECT type,content,worker FROM outbox WHERE job_id=? ORDER BY seq',
                                 (job,)).fetchall()
            self.assertEqual([r[0] for r in rows],['queued','started','completed'])
            self.assertEqual(rows[-1],('completed','Exact result: 972/5',''))
