import contextlib
from io import StringIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gentoo"))
import manual_rag
import reviewed_spec_receipt as api
from reviewed_specification import Applicability, Specification, Verdict
from test_reviewed_spec_receipt import Fixture as _BaseFixture
from tempfile import TemporaryDirectory


class LookupTests(_BaseFixture):
    def catalog(self, claims, *, stamps=((1, 2), (1, 2), (1, 2))):
        recorded = []
        for i, (strike, label, n, unit, revision) in enumerate(claims):
            location = dict(self.locator, document=strike*64)
            spec = Specification(Applicability(self.scope.machine, self.scope.model_year, revision),
                                 label, n, unit)
            self.add(location["document"], f"Header\n{label}: {n} {unit}\nEnd")
            recorded.append((spec, self.review(spec, location).source))
        with patch.object(api, "_private_directory", lambda _: contextlib.nullcontext(7)), \
             patch.object(api, "_stamp", side_effect=stamps), \
             patch.object(api, "_catalog_names", return_value=tuple(f"{i}.json" for i in range(len(recorded)))), \
             patch.object(api, "_read", side_effect=recorded):
            return api.lookup_receipts(self.db, scope=self.scope, label=self.label, directory="unused")

    def test_exact_agreement_returns_normalized_value_unit_and_provenance(self):
        found = self.catalog((("b", self.label, "032.000", "mm", "Rev 2"),
                              ("c", self.label, "32.0", "mm", "Rev 2")))
        self.assertEqual(found.verification.verdict, Verdict.VERIFIED)
        self.assertEqual((found.specification.value, found.specification.unit), ("32", "mm"))
        self.assertEqual(tuple(r.page for r in found.verification.sources), (7, 7))
        self.assertNotIn("excerpt", api._lookup_output(found))

    def test_disagreeing_value_or_unit_omits_all_values(self):
        for unit, number in (("mm", "33"), ("cm", "32")):
            with self.subTest(unit=unit):
                self.db.execute("DELETE FROM documents WHERE sha256 IN (?,?)", ("b"*64, "c"*64))
                self.db.execute("DELETE FROM excerpts WHERE sha256 IN (?,?)", ("b"*64, "c"*64))
                self.db.commit()
                found = self.catalog((("b", self.label, "32", "mm", "Rev 2"),
                                      ("c", self.label, number, unit, "Rev 2")))
                self.assertEqual(api._lookup_output(found), {"verdict": "conflict"})

    def test_no_matching_field_does_not_substitute_another(self):
        found = self.catalog((("b", "Other value", "5", "mm", "Rev 2"),))
        self.assertEqual(api._lookup_output(found), {"verdict": "no_evidence"})

    def test_wrong_revision_omits_values(self):
        found = self.catalog((("b", self.label, "32", "mm", "Rev 3"),))
        self.assertEqual(api._lookup_output(found), {"verdict": "out_of_scope"})

    def test_catalog_movement_omits_values(self):
        found = self.catalog((("b", self.label, "32", "mm", "Rev 2"),),
                             stamps=((1, 2), (1, 2), (1, 3)))
        self.assertEqual(api._lookup_output(found), {"verdict": "unavailable"})

    def test_cli_lookup_without_proposed_value_and_unit(self):
        answer = self.catalog((("b", self.label, "32", "mm", "Rev 2"),))
        out = StringIO()
        with patch.object(manual_rag, "checked_paths"), \
             patch.object(manual_rag, "connect_source", return_value=self.db), \
             patch.object(api, "lookup_receipts", return_value=answer) as lookup, \
             contextlib.redirect_stdout(out):
            code = api.main(["--machine", self.scope.machine, "--model-year", str(self.scope.model_year),
                             "--revision", self.scope.revision, "--label", self.label,
                             "lookup", "--directory", "scope"])
        lookup.assert_called_once()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["specification"]["value"], "32")

    def test_cli_rejects_proposal_in_lookup_before_corpus_access(self):
        err = StringIO()
        with patch.object(manual_rag, "checked_paths") as check, contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit):
                api.main(["--machine", self.scope.machine, "--model-year", str(self.scope.model_year),
                          "--revision", self.scope.revision, "--label", self.label,
                          "--value", "99", "lookup", "--directory", "scope"])
        check.assert_not_called()
        self.assertIn("lookup does not take", err.getvalue())


class FilesystemLookupTests(_BaseFixture):
    def test_review_catalog_and_revocation(self):
        with TemporaryDirectory() as folder:
            api.issue_receipt(self.db, self.claim, directory=folder, filename="one.json",
                              confirm=self.review().confirmation, **self.locator)
            found = api.lookup_receipts(self.db, scope=self.scope, label=self.label, directory=folder)
            self.assertEqual((found.specification.value, found.specification.unit), ("32", "mm"))
            self.db.execute("UPDATE documents SET status='revoked'")
            self.db.commit()
            refused = api.lookup_receipts(self.db, scope=self.scope, label=self.label, directory=folder)
            self.assertEqual(api._lookup_output(refused), {"verdict": "unavailable"})
