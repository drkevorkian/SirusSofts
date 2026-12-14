from contextlib import contextmanager
from pathlib import Path
import json
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gentoo"))
import reviewed_spec_receipt as receipts
from reviewed_specification import Applicability, Specification, Verdict


class Fixture(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE documents (sha256 TEXT, status TEXT, reviewed INTEGER, excerpts INTEGER);
            CREATE TABLE excerpts (sha256 TEXT, page INTEGER, part INTEGER, text TEXT);
        """)
        self.scope = Applicability("Example Machine", 2024, "Rev 2")
        self.label = "Example reference value"
        self.claim = Specification(self.scope, self.label, "32", "mm")
        self.locator = dict(document="a" * 64, page=7, part=0, line=2)
        self.passage = "Scope reference\nExample reference value: 32 mm\nEnd"
        self.add(self.locator["document"], self.passage)

    def add(self, doc, text):
        self.db.execute("INSERT INTO documents VALUES (?, 'approved', 1, 1)", (doc,))
        self.db.execute("INSERT INTO excerpts VALUES (?, 7, 0, ?)", (doc, text))
        self.db.commit()

    def review(self, claim=None, locator=None):
        return receipts.prepare_review(self.db, claim or self.claim, **(locator or self.locator))


class PureReceiptTests(Fixture):
    def test_review_binds_passage_line_scope_value_and_unit(self):
        current = self.review()
        self.assertEqual(current.excerpt, self.passage)
        self.assertEqual(current.source.line, 2)
        variant = Specification(Applicability("Example Machine", 2025, "Rev 2"),
                                self.label, "32", "mm")
        self.assertNotEqual(self.review(variant).confirmation, current.confirmation)
        self.db.execute("UPDATE excerpts SET text=text || ' changed'")
        self.db.commit()
        self.assertNotEqual(self.review().confirmation, current.confirmation)

    def test_unapproved_or_unreviewed_source_does_not_issue_preview(self):
        for status, reviewed in (("revoked", 1), ("approved", 0)):
            self.db.execute("UPDATE documents SET status=?, reviewed=?", (status, reviewed))
            self.db.commit()
            with self.assertRaises(ValueError):
                self.review()

    def test_wrong_value_unit_and_line_do_not_issue_preview(self):
        for claim in (Specification(self.scope, self.label, "31", "mm"),
                      Specification(self.scope, self.label, "32", "cm")):
            with self.assertRaises(ValueError):
                self.review(claim)
        with self.assertRaises(ValueError):
            self.review(locator=dict(self.locator, line=1))

    def test_explicit_confirmation_must_match_fresh_preview(self):
        original = self.review()
        self.db.execute("UPDATE excerpts SET text=text || ' changed'")
        self.db.commit()
        for confirm in (None, original.confirmation, "0"*64):
            with patch.object(receipts, "_private_directory") as open_storage, self.assertRaises(ValueError):
                receipts.issue_receipt(self.db, self.claim, directory="ignored",
                                       filename="one.json", confirm=confirm, **self.locator)
            open_storage.assert_not_called()

    def test_decoder_rejects_duplicate_fields(self):
        with self.assertRaises(ValueError):
            json.loads('{"schema": "one", "schema": "two"}', object_pairs_hook=receipts._pairs)

    def test_consumer_rechecks_all_selected_current_receipts(self):
        other = Specification(self.scope, self.label, "33", "mm")
        self.add("b"*64, "Scope reference\nExample reference value: 33 mm\nEnd")
        both = [(self.claim, self.review().source),
                (other, self.review(other, dict(self.locator, document="b"*64)).source)]

        @contextmanager
        def mock_directory(_):
            yield 0

        with patch.object(receipts, "_private_directory", mock_directory), \
             patch.object(receipts, "_stamp", return_value=(1, 2)), \
             patch.object(receipts, "_catalog_names", return_value=("one.json", "two.json")), \
             patch.object(receipts, "_read", side_effect=both):
            result = receipts.verify_receipts(self.db, self.claim, scope=self.scope,
                                             directory="ignored")
        self.assertEqual(result.verdict, Verdict.CONFLICT)

    def test_invalid_filename_is_rejected(self):
        for n in ("../manual.json", "/manual.json", "file.txt", "", "test.json\n"):
            with self.subTest(n=n), self.assertRaises(ValueError):
                receipts._name(n)


class FilesystemReceiptTests(Fixture):
    def setUp(self):
        super().setUp()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)

    def issue(self):
        return receipts.issue_receipt(self.db, self.claim, directory=self.folder,
                                      filename="one.json", confirm=self.review().confirmation,
                                      **self.locator)

    def verify(self):
        return receipts.verify_receipts(self.db, self.claim, scope=self.scope,
                                        directory=self.folder).verdict

    def test_emit_private_no_excerpt_then_verify_and_recheck_revocation(self):
        reviewed = self.issue()
        path = self.folder / "one.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(self.passage, path.read_text())
        payload = json.loads(path.read_text())
        self.assertEqual(payload["source"]["excerpt_sha256"], reviewed.excerpt_sha256)
        self.assertNotIn("excerpt", payload)
        self.assertEqual(self.verify(), Verdict.VERIFIED)
        self.db.execute("UPDATE documents SET reviewed=0")
        self.db.commit()
        self.assertEqual(self.verify(), Verdict.UNAVAILABLE)

    def test_receipt_never_overwrites_or_leaves_staging_file_on_collision(self):
        self.issue()
        path = self.folder / "one.json"
        prior = path.read_bytes()
        with self.assertRaises(FileExistsError):
            self.issue()
        self.assertEqual(path.read_bytes(), prior)
        self.assertEqual(list(self.folder.iterdir()), [path])

    def test_permissions_and_symlinks_fail_closed(self):
        self.issue()
        (self.folder / "link.json").symlink_to(self.folder / "one.json")
        self.assertEqual(self.verify(), Verdict.UNAVAILABLE)
        (self.folder / "link.json").unlink()
        (self.folder / "one.json").chmod(0o644)
        self.assertEqual(self.verify(), Verdict.UNAVAILABLE)
        self.folder.chmod(0o755)
        with self.assertRaises(ValueError):
            self.issue()

    def test_entire_catalog_conflict(self):
        self.issue()
        other = Specification(self.scope, self.label, "33", "mm")
        self.add("b"*64, "Header\nExample reference value: 33 mm\nEnd")
        location = dict(self.locator, document="b"*64)
        receipts.issue_receipt(self.db, other, directory=self.folder,
                               filename="second.json", confirm=self.review(other, location).confirmation,
                               **location)
        self.assertEqual(self.verify(), Verdict.CONFLICT)

    def test_invalid_duplicate_fields_on_disk_fail_closed(self):
        self.issue()
        path = self.folder / "one.json"
        path.write_text('{"schema": "one", "schema": "two"}')
        self.assertEqual(self.verify(), Verdict.UNAVAILABLE)


if __name__ == "__main__":
    unittest.main()
