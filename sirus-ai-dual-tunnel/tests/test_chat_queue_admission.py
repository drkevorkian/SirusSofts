"""Exercise actual SQLite chat admission without starting a model or worker."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"gentoo"))
import input_server as ai


class AdmissionTest(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db=str(Path(directory.name)/"queue.sqlite3")
        ai.init_db(self.db)
        self.engine=ai.Engine.__new__(ai.Engine)
        self.engine.db=self.db
        self.messages=[{"role":"user","content":"A fictional question"}]

    def state(self):
        with ai.db_connect(self.db) as db:
            return (db.execute("SELECT id,state FROM jobs ORDER BY id").fetchall(),
                    db.execute("SELECT job_id,type FROM outbox ORDER BY job_id").fetchall())

    def test_concurrent_last_slot_admits_only_one_job_and_one_event(self):
        connect=ai.db_connect
        first_at_capacity=threading.Event()
        second_at_sql=threading.Event()
        job_names=threading.local()

        @contextmanager
        def gate(path):
            with connect(path) as db:
                class Connection:
                    def execute(_self, sql, params=()):
                        first=job_names.first
                        if not first and sql=="BEGIN IMMEDIATE":
                            # Let first finish while second waits for its actual
                            # writer lock. On the preimage, both instead read.
                            second_at_sql.set()
                        cur=db.execute(sql,params)
                        if "SELECT count(*) FROM jobs" not in sql:
                            return cur
                        count=cur.fetchone()
                        if first:
                            first_at_capacity.set()
                            if not second_at_sql.wait(5):
                                raise AssertionError("second submit did not reach admission")
                        else:
                            second_at_sql.set()
                        class Read:
                            def fetchone(self): return count
                        return Read()
                yield Connection()

        def submit(first):
            job_names.first=first
            try:
                return self.engine.enqueue(self.messages,"auto")
            except RuntimeError as exc:
                return str(exc)
        with patch.object(ai,"STALE_JOB_LIMIT",1),patch.object(ai,"db_connect",gate),ThreadPoolExecutor(2) as pool:
            first=pool.submit(submit,True)
            self.assertTrue(first_at_capacity.wait(5))
            second=pool.submit(submit,False)
            first_id=first.result(8)
            self.assertEqual(second.result(8),"Inference queue full; try again after current tasks finish")
        self.assertEqual(self.state(), ([(first_id,"queued")],[(first_id,"queued")]))

    def test_initial_event_write_failure_rolls_back_admission(self):
        with patch.object(ai,"add_event",side_effect=sqlite3.OperationalError("fictional initial event failure")):
            with self.assertRaises(sqlite3.OperationalError):
                self.engine.enqueue(self.messages,"auto")
        self.assertEqual(self.state(),([],[]))
        ident=self.engine.enqueue(self.messages,"auto")
        self.assertEqual(self.state(), ([(ident,"queued")],[(ident,"queued")]))
