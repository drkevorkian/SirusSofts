"""Offline checks for the procedure review claim ordering and indexes."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gentoo"))
from procedure_review_queue import _claim, _schema, _SELECT_DUE, _REQUEUE_EXPIRED


class ReviewQueueIndexTests(unittest.TestCase):
    def test_upgrade_adds_indexes_without_changing_existing_rows(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "review.db"
            with closing(sqlite3.connect(path)) as db:
                _schema(db)
                db.execute("DROP INDEX procedure_review_ready_order")
                db.execute("DROP INDEX procedure_review_expiring_leases")
                db.execute("""INSERT INTO procedure_review_targets(id,request_json,created,updated)
                            VALUES ('existing','{}',1,1)""")
                db.commit()
            with closing(sqlite3.connect(path)) as db:
                original = db.execute("SELECT * FROM procedure_review_targets").fetchall()
                _schema(db)
                _schema(db)
                self.assertEqual(db.execute("SELECT * FROM procedure_review_targets").fetchall(), original)
                names = {row[1] for row in db.execute("PRAGMA index_list('procedure_review_targets')")}
                self.assertTrue({"procedure_review_due", "procedure_review_ready_order",
                                 "procedure_review_expiring_leases"} <= names)

    def test_query_plans_seek_both_partial_indexes_without_a_temp_sort(self):
        with closing(sqlite3.connect(":memory:")) as db:
            _schema(db)
            db.executemany("""INSERT INTO procedure_review_targets
                  (id,request_json,status,next_due,lease_until,created,updated)
                  VALUES (?, '{}', ?, ?, ?, 1, 1)""",
                [(str(i), ("pending", "monitoring", "blocked", "leased")[i % 4],
                  i, 1000 + i) for i in range(4096)])
            db.execute("ANALYZE")
            due = " ".join(row[3] for row in db.execute("EXPLAIN QUERY PLAN " + _SELECT_DUE, (4000,)))
            expiry = " ".join(row[3] for row in db.execute("EXPLAIN QUERY PLAN " + _REQUEUE_EXPIRED, (4000, 4000)))
            self.assertIn("procedure_review_ready_order", due)
            self.assertNotIn("TEMP B-TREE", due.upper())
            self.assertIn("procedure_review_expiring_leases", expiry)

    def test_claim_preserves_order_and_requeues_only_expired_leases(self):
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            _schema(db)
            db.executemany("""INSERT INTO procedure_review_targets
                (id,request_json,status,next_due,lease_until,created,updated)
                VALUES (?, '{}', ?, ?, ?, 1, ?)""", [
                ("b", "monitoring", 2, 0, 5),
                ("a", "blocked", 2, 0, 5),
                ("c", "pending", 2, 0, 4),
                ("recovered", "leased", 1, 10, 6),
                ("still-running", "leased", 0, 11, 1),
                ("later", "pending", 11, 0, 1),
            ])
            self.assertEqual([_claim(db, 10)[0] for _ in range(4)], ["recovered", "c", "a", "b"])
            self.assertIsNone(_claim(db, 10))
            self.assertEqual(db.execute(
                "SELECT lease_until FROM procedure_review_targets WHERE id='still-running'"
            ).fetchone()[0], 11)
