"""A cited excerpt must not be silently denied by the answer formatter."""
import importlib.util
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("manual_rag", ROOT / "gentoo" / "manual_rag.py")
rag=importlib.util.module_from_spec(spec)
spec.loader.exec_module(rag)

class ManualDenials(unittest.TestCase):
    def setUp(self):
        self.messages=[{"role":"system","content":"LOCAL MANUAL RETRIEVAL: fictional source.\n[M1] Fictional manual | PDF page 7 | SHA256 "+"a"*64+"\n[BEGIN MANUAL DATA]\nFictional approved excerpt.\n[END MANUAL DATA]"},{"role":"user","content":"Find the manual."}]

    def test_generic_denials_with_retrieved_reference(self):
        for answer in ("I don't have direct access to the service manual.", "I am unable to access local manuals.", "I lack the ability to access any manual.", "I do not have access to the specific manual."):
            with self.subTest(answer=answer):
                corrected=rag.repair_false_no_access(answer,self.messages)
                self.assertIn("Fictional manual | PDF page 7",corrected)
                self.assertIn("not necessarily",corrected)

    def test_no_sources_does_not_manufacture_access(self):
        answer="I do not have direct access to the manual."
        self.assertEqual(rag.repair_false_no_access(answer,[{"role":"system","content":"LOCAL MANUAL RETRIEVAL: No approved excerpts."}]),answer)

    def test_honest_limitations_and_grounded_answer_unchanged(self):
        for answer in ("The excerpts do not establish the requested specification.", "The source is [M1]; additional unseen pages are needed.", "I can cite [M1], but not inspect unseen pages."):
            self.assertEqual(rag.repair_false_no_access(answer,self.messages),answer)
