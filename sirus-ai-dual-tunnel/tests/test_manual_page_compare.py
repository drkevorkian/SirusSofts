import hashlib,sqlite3,tempfile,unittest
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"gentoo"))
import manual_page_compare as c

class Compare(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.path=Path(t.name)/"fixture.sqlite3"
        with sqlite3.connect(self.path) as db:
            db.executescript("CREATE TABLE documents(sha256 TEXT,filename TEXT,pages INTEGER,excerpts INTEGER,status TEXT,reviewed INTEGER); CREATE TABLE excerpts(sha256 TEXT,page INTEGER,part INTEGER,text TEXT)")
    def add(self,name,pages,*,approved=True,expected=None):
        digest=hashlib.sha256(name.encode()).hexdigest()
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO documents VALUES(?,?,?,?,?,?)",(digest,name,expected if expected is not None else len(pages),len(pages),"approved" if approved else "ready",int(approved)))
            db.executemany("INSERT INTO excerpts VALUES(?,?,1,?)",[(digest,p,t) for p,t in pages.items()])
    def test_model_year_shorthand(self):
        self.assertEqual(c.years("model year 22, 23, 24, 25 and 26"),set(range(2022,2027)))
        self.assertEqual(c.years("MY22 through 26"),set(range(2022,2027)))
        self.assertEqual(c.years("torque 22, 23"),set())
    def test_identical_shifted_page_excludes_unrelated_and_unapproved(self):
        self.add("MY22 Defender HD10 Service Manual",{1:" identical  first page",2:"Other page"})
        self.add("MY23 Defender HD10 Service Manual",{3:"IDENTICAL first page",2:"Changed page"},expected=3)
        self.add("MY23 Ski-Doo Backcountry Sport",{1:"identical first page"})
        self.add("MY24 Defender HD8 Service Manual",{1:"identical first page"})
        self.add("MY24 Defender Service Manual",{1:"identical first page"})
        self.add("MY25 Defender HD10 Service Manual",{1:"identical first page"},approved=False)
        q="If Defender HD10 manuals for model year 22, 23, 24, 25 and 26 are nearly identical, how many?"
        detail=c.answer(q,[{"role":"user","content":q}],self.path)
        self.assertIn("2 explicitly engine-scoped manuals",detail)
        self.assertIn("3 manual pairs share exact",detail)
        self.assertIn("2025, 2026",detail)
        self.assertIn("1 standard-family service manuals",detail)
        self.assertNotIn("Ski-Doo",detail);self.assertNotIn("HD8",detail)
        self.assertIn("partial extraction",detail)
    def test_native_style_generic_series_names_are_candidates_not_engine_proof(self):
        labels=[
            "SSV 2022 DEFENDER AND TRAXTER SERIES (including MAX models) - Shop Manual_SM91Y022_en.pdf",
            "SSV 2023 DEFENDER_TRAXTER (Including MAX models) - Service Manual_SM91Y023_en_rev1.pdf",
            "SSV 2024 Defender_Traxter Series (including MAX models) - Service Manual_SM91Y024.pdf",
            "SSV 2025 Defender_Traxter Series (including MAX models) - Service Manual_SM91Y025.pdf",
            "SSV 2026 Defender Traxter Series - Shop Manual.pdf"]
        for label in labels:self.add(label,{1:"shared first page",2:"shared second page"})
        for label in ("SSV 2026 Defender Traxter PRO Series - Shop Manual.pdf",
                      "SSV 2026 DEFENDER - Wiring Diagram.pdf",
                      "MY26_SSV_Defender_Traxter(UPNEXT) Service Manual.pdf",
                      "SSV 2023 Defender_Traxter HD7 - Shop Manual.pdf",
                      "SSV 2026 Defender Traxter 6X6 Series - Shop Manual.pdf"):
            self.add(label,{1:"shared first page"})
        q="How many Defender HD10 manuals for model year 22, 23, 24, 25 and 26 are nearly identical?"
        result=c.answer(q,[],self.path)
        self.assertIn("0 explicitly engine-scoped manuals, 5 standard-family service manuals with engine applicability unverified",result)
        self.assertIn("10 manual pairs share exact",result)
        self.assertIn("10 fully extracted manual pairs",result)
        self.assertNotIn("Wiring Diagram.pdf",result)
        self.assertNotIn("PRO Series",result)
        self.assertNotIn("UPNEXT",result)
        self.assertNotIn("HD7",result)

    def test_near_full_and_zero_vs_missing(self):
        text=" ".join("token"+str(i) for i in range(400))
        self.add("2022 Defender HD10 manual",{1:text})
        self.add("2023 Defender HD10 manual",{1:text.replace("token140","newword")})
        q="Are Defender HD10 manuals for 2022 and 2023 nearly identical?"
        detail=c.answer(q,[{"role":"user","content":q}],self.path)
        self.assertIn("1 fully extracted manual pairs",detail)
        self.assertIn("0 exact, 1 additional near",detail)
        self.assertIn("not evidence that zero pages match",c.answer("Are Defender HD10 manuals for 2024 and 2025 identical?",[],self.path))
    def test_followup_and_noncomparison(self):
        q="So not even one page is the same?"
        history=[{"role":"user","content":"Are Defender HD10 manuals for MY22 and MY23 identical?"},{"role":"assistant","content":"No."},{"role":"user","content":q}]
        self.assertEqual(c.request_scope(q,history),("defender","hd10",(2022,2023)))
        self.assertIsNone(c.answer("What is the oil capacity of Defender HD10?",[],self.path))
    def test_retry_and_page_followup_keep_previous_comparison(self):
        self.add("2024 Defender HD10 service manual",{193:"identical page text"})
        self.add("2025 Defender HD10 service manual",{193:"identical page text"})
        original={"role":"user","content":"Compare Defender HD10 manuals for 2024 and 2025: how many pages are identical?"}
        history=[original,{"role":"assistant","content":"Comparison result."},{"role":"user","content":"Check again"},{"role":"assistant","content":"Confirmed."},{"role":"user","content":"Please verify that again"}]
        self.assertIn("1 manual pairs share exact",c.answer("Please verify that again",history,self.path))
        history[-1]={"role":"user","content":"Page 193"}
        self.assertIn("exact normalized text match",c.answer("Page 193",history,self.path))
        history[-2]={"role":"user","content":"What is the oil capacity?"}
        self.assertIsNone(c.answer("Page 193",history,self.path))
        self.assertIsNone(c.answer("Check again",[{"role":"user","content":"What's the weather?"},{"role":"assistant","content":"Clear."},{"role":"user","content":"Check again"}],self.path))

    def test_unavailable_never_zero(self):
        q="Are Defender HD10 manuals for 2022 and 2023 identical?"
        self.path.unlink()
        self.assertIn("No conclusion",c.answer(q,[],self.path))
