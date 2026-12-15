import hashlib
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gentoo"))
import manual_rag
from reviewed_specification import (Applicability, MAX_EXCERPT_CHARS, MAX_RECORDS,
                                    ReviewedSource, Specification, Verdict,
                                    verify_specification)


class SpecificationTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE documents (sha256 TEXT, status TEXT, reviewed INTEGER, excerpts INTEGER);
            CREATE TABLE excerpts (sha256 TEXT, page INTEGER, part INTEGER, text TEXT);
        """)
        self.scope = Applicability("Example Machine A", 2024, "Rev 2")
        self.claim = Specification(self.scope, "Example fastener torque", "32", "N·m")
        self.one = self.add("a", "Header\nExample fastener torque: 32.0 N·m\nAppendix", line=2)

    def add(self, doc, passage, *, line=1, scope=None, page=8, part=0):
        ident = doc * 64
        self.db.execute("INSERT INTO documents VALUES (?, 'approved', 1, 1)", (ident,))
        self.db.execute("INSERT INTO excerpts VALUES (?, ?, ?, ?)", (ident, page, part, passage))
        self.db.commit()
        return ReviewedSource(scope or self.scope, self.claim.label, ident, page, part,
                              hashlib.sha256(passage.encode()).hexdigest(), line)

    def verify(self, refs=None, claim=None, scope=None):
        return verify_specification(self.db, claim or self.claim, scope=scope or self.scope,
                                    reviewed=(self.one,) if refs is None else refs)

    def test_exact_numeric_match_with_decimal_trailing_zero(self):
        self.assertEqual(self.verify().verdict, Verdict.VERIFIED)
        self.assertEqual(self.verify().sources, (self.one,))

    def test_nearby_but_wrong_value_is_rejected(self):
        claim = Specification(self.scope, self.claim.label, "31.99999999", "N·m")
        self.assertEqual(self.verify(claim=claim).verdict, Verdict.MISMATCH)

    def test_exact_unit_required_no_conversion_or_alias_inference(self):
        for unit in ("Nm", "lbf·ft", "mm"):
            with self.subTest(unit=unit):
                claim = Specification(self.scope, self.claim.label, "32", unit)
                self.assertEqual(self.verify(claim=claim).verdict, Verdict.MISMATCH)

    def test_wrong_machine_year_or_revision_cannot_verify(self):
        for scope in (Applicability("Example Machine B", 2024, "Rev 2"),
                      Applicability("Example Machine A", 2025, "Rev 2"),
                      Applicability("Example Machine A", 2024, "Rev 3")):
            with self.subTest(scope=scope):
                claim = Specification(scope, self.claim.label, "32", "N·m")
                self.assertEqual(self.verify(claim=claim).verdict, Verdict.OUT_OF_SCOPE)
                self.assertEqual(self.verify(claim=claim, scope=scope).verdict, Verdict.NO_EVIDENCE)

    def test_applicable_second_source_can_disagree(self):
        other = self.add("b", "Example fastener torque: 35 N·m")
        result = self.verify((self.one, other))
        self.assertEqual(result.verdict, Verdict.CONFLICT)
        self.assertEqual(result.sources, ())

    def test_wrong_year_is_not_substitute_or_conflict(self):
        other = self.add("b", "Example fastener torque: 40 N·m",
                         scope=Applicability(self.scope.machine, 2023, "Rev 2"))
        self.assertEqual(self.verify((other,)).verdict, Verdict.NO_EVIDENCE)
        self.assertEqual(self.verify((self.one, other)).sources, (self.one,))

    def test_revocation_and_review_status_rechecked(self):
        self.assertEqual(self.verify().verdict, Verdict.VERIFIED)
        for status, reviewed in (("revoked", 1), ("approved", 0)):
            self.db.execute("UPDATE documents SET status=?, reviewed=?", (status, reviewed))
            self.db.commit()
            self.assertEqual(self.verify().verdict, Verdict.UNAVAILABLE)

    def test_changed_excerpt_or_duplicate_locator_fails_closed(self):
        self.db.execute("INSERT INTO excerpts SELECT * FROM excerpts")
        self.db.commit()
        self.assertEqual(self.verify().verdict, Verdict.UNAVAILABLE)
        self.db.execute("DELETE FROM excerpts WHERE rowid=2")
        self.db.execute("UPDATE excerpts SET text=text || ' CHANGED'")
        self.db.commit()
        self.assertEqual(self.verify().verdict, Verdict.UNAVAILABLE)

    def test_prose_wrong_subject_range_or_wrong_line_are_not_evidence(self):
        for number, passage in enumerate((
            "Example fastener torque: 32 N·m for other variants.",
            "Other fastener torque: 32 N·m",
            "Example fastener torque: 32-36 N·m",
            "Example fastener torque: 32 N·m\nUnrelated",
        )):
            with self.subTest(passage=passage):
                other = self.add(str(number), passage, line=2 if number==3 else 1)
                self.assertEqual(self.verify((other,)).verdict, Verdict.UNAVAILABLE)

    def test_stale_snapshot_and_input_caps_fail_closed(self):
        self.assertEqual(self.verify((self.one,)*(MAX_RECORDS+1)).verdict, Verdict.UNAVAILABLE)
        self.db.execute("BEGIN")
        try:
            self.assertEqual(self.verify().verdict, Verdict.UNAVAILABLE)
            self.assertTrue(self.db.in_transaction)
        finally:
            self.db.rollback()
        large = self.add("b", "Example fastener torque: 32 N·m\n" + "#" * MAX_EXCERPT_CHARS)
        self.assertEqual(self.verify((large,)).verdict, Verdict.UNAVAILABLE)

    def test_invalid_numeric_and_scope_formats(self):
        for v in ("NaN", "Inf", "+32", "3.2e1", "32,0", "32;"):
            with self.subTest(v=v), self.assertRaises(ValueError):
                Specification(self.scope, self.claim.label, v, "N·m")
        with self.assertRaises(ValueError):
            Applicability(self.scope.machine, 2024, " ")

    def test_opt_in_manual_api_uses_authoritative_source(self):
        with patch.object(manual_rag, "checked_paths") as validate, \
             patch.object(manual_rag, "connect_source", return_value=self.db) as open_db:
            result = manual_rag.verify_reviewed_specification(
                self.claim, scope=self.scope, reviewed=(self.one,))
        validate.assert_called_once_with(manual_rag.SOURCE, manual_rag.INDEX)
        open_db.assert_called_once_with(manual_rag.SOURCE)
        self.assertEqual(result.verdict, Verdict.VERIFIED)

    def test_unmounted_source_not_verifiable(self):
        with patch.object(manual_rag, "checked_paths", side_effect=manual_rag.RetrievalUnavailable):
            result = manual_rag.verify_reviewed_specification(
                self.claim, scope=self.scope, reviewed=(self.one,))
        self.assertEqual(result.verdict, Verdict.UNAVAILABLE)


if __name__ == "__main__":
    unittest.main()
