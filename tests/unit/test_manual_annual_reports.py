"""Manual annual-report route: PDF inbox -> engine -> evidence files -> Shariah verdict. Nothing is guessed; same file is never repeated."""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import dash_helpers as H  # noqa: E402
from mizan.annual_report.config import AnnualReportConfig  # noqa: E402
from mizan.annual_report.extract import pdf_pages  # noqa: E402
from mizan.annual_report.ingest import run_ingest  # noqa: E402
from mizan.annual_report.inbox import InboxReportProvider, parse_name  # noqa: E402
from mizan.annual_report.llm import Usage  # noqa: E402
from mizan.annual_report.todo import build_todo, load_published, write_csv  # noqa: E402
from mizan.screeners.shariah.evidence import EvidenceStore, LayeredEvidence  # noqa: E402


def make_pdf(pages):
    """A minimal real PDF (text pages) so the real pypdf extraction runs in the tests."""
    esc = lambda t: t.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            ("<< /Type /Pages /Kids [" + " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages))) + f"] /Count {len(pages)} >>").encode(),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, text in enumerate(pages):
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {5 + 2 * i} 0 R /Resources << /Font << /F1 3 0 R >> >> >>".encode())
        stream = "BT /F1 10 Tf 40 760 Td 12 TL " + " ".join(f"({esc(l)}) Tj T*" for l in text.split("\n")) + " ET"
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream".encode())
    out, offsets = b"%PDF-1.4\n", []
    for n, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    return out + f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()


def report(extra=""):
    return make_pdf(["Annual Report cover page", "Notes to accounts\nSegment reporting\nOther income\nBorrowings\nCurrent investments\nInterest income\n" + extra, "Directors report"])


ANSWER = {"fiscal_year_end": "2026-03-31",
          "haram_business_revenue": {"value": 0, "evidence": "Note 34 Segment reporting: no excluded segments, nil"},
          "impermissible_interest_income": {"value": 1.2, "evidence": "Note 25 Other income: interest on deposits 1.2 crore"},
          "non_compliant_investments": {"value": 20.5, "evidence": "Note 8 Investments: debentures 20.5 crore"}}


class FakeLLM:
    model = "fake-model"

    def __init__(self, answer=ANSWER):
        self.answer, self.calls = answer, 0

    def generate_json(self, prompt, max_output_tokens):
        self.calls += 1
        return json.loads(json.dumps(self.answer)), Usage(input_tokens=1000, output_tokens=100)


class NoMap:
    def resolve(self, s):
        return None


CFG = AnnualReportConfig(daily_token_budget=10_000_000, requests_per_minute=6000)


class TestInboxProvider(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_file_names(self):
        for name, want in (("TCS.pdf", ("TCS", None)), ("tcs.PDF", ("TCS", None)), ("AARTIDRUGS__2026-03-31.pdf", ("AARTIDRUGS", "2026-03-31")),
                           ("M&M__annual report.pdf", ("M&M", None)), ("BAJAJ-AUTO__2025-03-31.pdf", ("BAJAJ-AUTO", "2025-03-31"))):
            self.assertEqual(parse_name(Path(name)), want, name)

    def test_find_fetch_and_versions(self):
        p = InboxReportProvider(self.d)
        self.assertEqual((p.symbols(), p.find("TCS")), ([], None))                       # empty / missing folder is fine
        (self.d / "TCS__2026-03-31.pdf").write_bytes(b"one")
        (self.d / "INFY.pdf").write_bytes(b"two")
        (self.d / "notes.txt").write_text("not a pdf")
        self.assertEqual(p.symbols(), ["INFY", "TCS"])
        ref = p.find("tcs")
        self.assertEqual((ref.kind, ref.fy_end, ref.source, p.fetch(ref)), ("pdf", "2026-03-31", "inbox_pdf", b"one"))
        self.assertIsNone(p.find("WIPRO"))
        v1 = ref.version
        (self.d / "TCS__2026-03-31.pdf").write_bytes(b"revised")
        self.assertNotEqual(p.find("TCS").version, v1)                                   # a revised report is a NEW version

    def test_newest_file_wins(self):
        (self.d / "TCS__2025-03-31.pdf").write_bytes(b"old")
        (self.d / "TCS__2026-03-31.pdf").write_bytes(b"new")
        os.utime(self.d / "TCS__2025-03-31.pdf", (1_000_000, 1_000_000))
        self.assertEqual(InboxReportProvider(self.d).find("TCS").fy_end, "2026-03-31")


class TestLayeredEvidence(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.repo, self.state = EvidenceStore(self.d / "repo"), EvidenceStore(self.d / "state")
        self.view = LayeredEvidence([self.repo, self.state])

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def put(self, store, field, value, fy):
        store.set("AAA", field, value, source="ai", fy_end=fy, evidence=f"quote {value}")

    def test_matching_year_is_used_wherever_it_is(self):
        self.put(self.repo, "haram_business_revenue", 5.0, "2025-03-31")                  # older year in the first store
        self.put(self.state, "haram_business_revenue", 2.0, "2026-03-31")                 # the right year in the second
        used, notes = self.view.for_fy("AAA", "2026-03-31")
        self.assertEqual((used, notes), ({"haram_business_revenue": 2.0}, []))             # the older record does not shadow it

    def test_first_store_wins_a_tie(self):
        self.put(self.repo, "non_compliant_investments", 7.0, "2026-03-31")
        self.put(self.state, "non_compliant_investments", 9.0, "2026-03-31")
        self.assertEqual(self.view.for_fy("AAA", "2026-03-31")[0], {"non_compliant_investments": 7.0})

    def test_other_year_is_ignored_with_a_note(self):
        self.put(self.state, "haram_business_revenue", 2.0, "2025-03-31")
        used, notes = self.view.for_fy("AAA", "2026-03-31")
        self.assertEqual(used, {})
        self.assertIn("ignored", notes[0])
        self.assertIn("2025-03-31", notes[0])

    def test_fields_are_combined_across_stores_and_get_merges_to_the_latest_year(self):
        self.put(self.repo, "haram_business_revenue", 0.0, "2026-03-31")
        self.put(self.state, "non_compliant_investments", 4.0, "2026-03-31")
        self.assertEqual(self.view.for_fy("AAA", "2026-03-31")[0], {"haram_business_revenue": 0.0, "non_compliant_investments": 4.0})
        self.put(self.state, "haram_business_revenue", 1.0, "2027-03-31")
        self.assertEqual(self.view.get("AAA")["haram_business_revenue"]["fy_end"], "2027-03-31")
        self.assertEqual(self.view.for_fy("ZZZ", "2026-03-31"), ({}, []))


class TestIngest(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.inbox, self.ev, self.state = self.d / "inbox", self.d / "evidence", self.d / "state"
        self.inbox.mkdir()
        self.llm = FakeLLM()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def go(self, **kw):
        args = dict(inbox=self.inbox, evidence_dir=self.ev, state_dir=self.state, llm=self.llm, cfg=CFG, universe=["AAA", "BBB"], mapper=NoMap(), sleep=lambda s: None)
        args.update(kw)
        return run_ingest(**args)

    def test_the_test_pdf_is_really_readable(self):
        self.assertIn("Segment reporting", " ".join(pdf_pages(report())))

    def test_pdf_to_evidence_with_quotes(self):
        (self.inbox / "AAA__2026-03-31.pdf").write_bytes(report())
        res = self.go()
        self.assertEqual((self.llm.calls, [r["symbol"] for r in res["results"]]), (1, ["AAA"]))
        f = res["results"][0]["fields"]
        self.assertEqual({k: v["value_cr"] for k, v in f.items()}, {"haram_business_revenue": 0.0, "impermissible_interest_income": 1.2, "non_compliant_investments": 20.5})
        saved = EvidenceStore(self.ev).get("AAA")
        self.assertEqual((saved["haram_business_revenue"]["fy_end"], saved["haram_business_revenue"]["source"]), ("2026-03-31", "ai"))
        self.assertIn("Segment reporting", saved["haram_business_revenue"]["evidence"])          # the quote travels with the number

    def test_the_same_file_is_never_analysed_twice_but_a_revised_one_is(self):
        (self.inbox / "AAA__2026-03-31.pdf").write_bytes(report())
        self.go()
        res = self.go()
        self.assertEqual((self.llm.calls, res["already_done"], res["results"]), (1, ["AAA"], []))
        (self.inbox / "AAA__2026-03-31.pdf").write_bytes(report("revised figures"))
        self.go()
        self.assertEqual(self.llm.calls, 2)

    def test_a_failed_stock_is_retried_as_soon_as_you_fix_the_pdf(self):
        (self.inbox / "AAA__2026-03-31.pdf").write_bytes(make_pdf(["Hello", "World"]))           # no note pages at all
        res = self.go()
        self.assertIn("AAA", res["failed"])
        self.assertIn("no usable note text", res["failed"]["AAA"])
        (self.inbox / "AAA__2026-03-31.pdf").write_bytes(report())                                 # the right PDF this time
        res = self.go()
        self.assertEqual([r["symbol"] for r in res["results"]], ["AAA"])
        self.assertEqual(self.llm.calls, 1)

    def test_unknown_and_unselected_symbols_never_reach_the_ai(self):
        for n in ("AAA", "BBB", "ZZZ"):
            (self.inbox / f"{n}__2026-03-31.pdf").write_bytes(report())
        res = self.go(only={"AAA"})
        self.assertEqual((res["unknown"], res["skipped_not_selected"], self.llm.calls), (["ZZZ"], ["BBB"], 1))

    def test_a_figure_the_ai_cannot_find_is_not_written(self):
        ans = json.loads(json.dumps(ANSWER))
        ans["haram_business_revenue"] = {"value": None, "evidence": ""}
        (self.inbox / "AAA__2026-03-31.pdf").write_bytes(report())
        res = self.go(llm=FakeLLM(ans))
        self.assertIn("haram_business_revenue", res["results"][0]["rejected"])
        self.assertNotIn("haram_business_revenue", EvidenceStore(self.ev).get("AAA"))
        self.assertIn("non_compliant_investments", EvidenceStore(self.ev).get("AAA"))        # the others are still written

    def test_a_number_without_a_quote_is_rejected(self):
        ans = json.loads(json.dumps(ANSWER))
        ans["non_compliant_investments"] = {"value": 20.5, "evidence": ""}
        (self.inbox / "AAA__2026-03-31.pdf").write_bytes(report())
        self.go(llm=FakeLLM(ans))
        self.assertNotIn("non_compliant_investments", EvidenceStore(self.ev).get("AAA"))

    def test_the_fiscal_year_in_the_file_name_overrides_the_ais_guess(self):
        ans = json.loads(json.dumps(ANSWER))
        ans["fiscal_year_end"] = "2025-03-31"
        (self.inbox / "AAA__2026-03-31.pdf").write_bytes(report())
        self.go(llm=FakeLLM(ans))
        self.assertEqual(EvidenceStore(self.ev).get("AAA")["haram_business_revenue"]["fy_end"], "2026-03-31")

    def test_an_unknown_fiscal_year_writes_nothing(self):
        ans = json.loads(json.dumps(ANSWER))
        ans["fiscal_year_end"] = None
        (self.inbox / "AAA.pdf").write_bytes(report())                                      # no year in the name either
        res = self.go(llm=FakeLLM(ans))
        self.assertEqual(EvidenceStore(self.ev).get("AAA"), {})
        self.assertEqual(res["results"][0]["status"], "inconclusive")

    def test_dry_run_shows_everything_and_saves_nothing(self):
        (self.inbox / "AAA__2026-03-31.pdf").write_bytes(report())
        res = self.go(dry_run=True)
        self.assertEqual(len(res["results"][0]["fields"]), 3)
        self.assertFalse(self.ev.exists())
        self.assertFalse(self.state.exists())

    def test_the_token_budget_still_applies(self):
        (self.inbox / "AAA__2026-03-31.pdf").write_bytes(report())
        res = self.go(cfg=AnnualReportConfig(daily_token_budget=100, requests_per_minute=6000))
        self.assertEqual((res["stopped"], self.llm.calls), ("token_budget", 0))


class TestShariahUsesIngestedEvidence(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.ctx, _, _ = H.make_ctx(self.d)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def verdicts(self):
        data = json.loads((self.ctx.results_dir("shariah") / "latest_results.json").read_text(encoding="utf-8"))["data"]
        return {r["ticker"]: r for r in data}

    def test_ingested_evidence_settles_criteria_1_and_6(self):
        self.ctx.registry.run("shariah", self.ctx)
        self.assertEqual(self.verdicts()["AAA"]["verdict"], "UNDETERMINED")                # before: C1 and C6 are pending
        repo = EvidenceStore(self.ctx.evidence_repo_dir)
        repo.set("AAA", "haram_business_revenue", 0.0, source="ai", fy_end="2026-03-31", evidence="Note 34: nil")
        repo.set("AAA", "non_compliant_investments", 20.0, source="ai", fy_end="2026-03-31", evidence="Note 8: debentures 20 crore")
        self.ctx.registry.run("shariah", self.ctx)
        v = self.verdicts()
        self.assertEqual(v["AAA"]["verdict"], "COMPLIANT")                                   # after: proven, so compliant
        self.assertEqual(v["CCC"]["verdict"], "UNDETERMINED")                                # a stock with no evidence is untouched
        self.assertIn("haram_business_revenue", v["AAA"]["evidence_used"])

    def test_evidence_for_the_wrong_year_does_not_count(self):
        repo = EvidenceStore(self.ctx.evidence_repo_dir)
        repo.set("AAA", "haram_business_revenue", 0.0, source="ai", fy_end="2025-03-31", evidence="old year")
        repo.set("AAA", "non_compliant_investments", 20.0, source="ai", fy_end="2025-03-31", evidence="old year")
        self.ctx.registry.run("shariah", self.ctx)
        self.assertEqual(self.verdicts()["AAA"]["verdict"], "UNDETERMINED")


class TestTodo(unittest.TestCase):
    def rows(self):
        def sh(t, verdict, pend, fy="2026-03-31"):
            return {"ticker": t, "verdict": verdict, "fiscal_year_end": fy, "financial_date": fy, "bse_code": "500001", "market_cap_cr": 1000.0,
                    "undetermined": [{"criterion": c, "reason": "pending"} for c in pend]}
        c1, c4, c6 = "Criteria 1: Core Business", "Criteria 4: Illiquid / Assets", "Criteria 6: Non-Compliant Inv"
        shariah = [sh("AAA", "UNDETERMINED", [c1, c6]), sh("BBB", "UNDETERMINED", [c1]), sh("CCC", "UNDETERMINED", [c1, c4]),
                   sh("DDD", "COMPLIANT", []), sh("EEE", "NON_COMPLIANT", []), sh("FFF", "UNDETERMINED", [c6]), sh("GGG", "UNDETERMINED", [c1, c6], fy=None)]
        tech = [{"ticker": "AAA", "action": "BUY TRIGGERED", "details": {"grade": "A"}}, {"ticker": "BBB", "action": "WAIT", "details": {"grade": "C"}}]
        fund = [{"Ticker": "AAA", "Status": "🔥 PASS"}, {"Ticker": "CCC", "Status": "👀 WATCH"}]
        return shariah, tech, fund

    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.ev = LayeredEvidence([EvidenceStore(self.d / "ev")])
        for f in ("haram_business_revenue", "non_compliant_investments"):
            EvidenceStore(self.d / "ev").set("FFF", f, 1.0, source="ai", fy_end="2026-03-31", evidence="q")       # already on file

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_ranking_and_exclusions(self):
        items = build_todo(*self.rows(), evidence=self.ev)
        self.assertEqual([x["symbol"] for x in items], ["AAA", "BBB", "GGG"])               # score 5, 1, 0; CCC (other gap), DDD, EEE, FFF excluded
        a = items[0]
        self.assertEqual((a["rank"], a["score"], a["file_name"], a["fy_end"]), (1, 5, "AAA__2026-03-31.pdf", "2026-03-31"))
        self.assertEqual(a["screener_url"], "https://www.screener.in/company/AAA/")
        self.assertEqual(items[2]["file_name"], "GGG.pdf")                                  # no known year: plain name
        self.assertTrue(any("grade A" in w for w in a["why"]) and any("execution ready" in w for w in a["why"]))

    def test_include_all_adds_stocks_with_other_gaps_last(self):
        items = build_todo(*self.rows(), evidence=self.ev, include_all=True)
        self.assertIn("CCC", [x["symbol"] for x in items])

    def test_load_published_local_and_github_errors(self):
        for n in ("shariah", "technical", "fundamental"):
            (self.d / f"{n}.json").write_text(json.dumps({"rows": [{"n": n}]}), encoding="utf-8")
        self.assertEqual(load_published(self.d)["shariah"], [{"n": "shariah"}])

        class R:
            status_code, text = 404, ""
        with self.assertRaises(RuntimeError) as cm:
            load_published(None, get=lambda *a, **k: R())
        self.assertIn("404", str(cm.exception))

    def test_csv(self):
        write_csv(build_todo(*self.rows(), evidence=self.ev), self.d / "t.csv")
        text = (self.d / "t.csv").read_text(encoding="utf-8")
        self.assertIn("save_pdf_as", text)
        self.assertIn("AAA__2026-03-31.pdf", text)


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, H.ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestScripts(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.cfg = {"annual_report": {"daily_token_budget": 10_000_000, "requests_per_minute": 6000}}

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def run_ingest_script(self, argv, **kw):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = load_script("ingest_annual_reports").main(argv, root=self.d, universe=["AAA"], **kw)
        return code, out.getvalue()

    def test_no_pdfs_explains_what_to_do(self):
        code, out = self.run_ingest_script([], llm=FakeLLM(), cfg_all=self.cfg)
        self.assertEqual(code, 0)
        self.assertIn("No PDFs found", out)
        self.assertTrue((self.d / "annual_reports_inbox").is_dir())

    def test_refuses_without_limits(self):
        code, out = self.run_ingest_script([], llm=FakeLLM(), cfg_all={})
        self.assertEqual(code, 2)
        self.assertIn("NOT RUNNING", out)

    def test_full_run_prints_quotes_saves_and_says_how_to_publish(self):
        (self.d / "annual_reports_inbox").mkdir()
        (self.d / "annual_reports_inbox" / "AAA__2026-03-31.pdf").write_bytes(report())
        code, out = self.run_ingest_script([], llm=FakeLLM(), cfg_all=self.cfg)
        self.assertEqual(code, 0)
        self.assertIn("quote: Note 34 Segment reporting", out)
        self.assertIn("git add data/evidence", out)
        self.assertTrue((self.d / "data" / "evidence" / "AAA.json").exists())

    def test_dry_run_saves_nothing(self):
        (self.d / "annual_reports_inbox").mkdir()
        (self.d / "annual_reports_inbox" / "AAA__2026-03-31.pdf").write_bytes(report())
        code, out = self.run_ingest_script(["--dry-run"], llm=FakeLLM(), cfg_all=self.cfg)
        self.assertEqual(code, 0)
        self.assertIn("DRY RUN", out)
        self.assertFalse((self.d / "data" / "evidence").exists())

    def test_todo_script_prints_names_and_writes_the_csv(self):
        shariah, tech, fund = TestTodo().rows()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = load_script("annual_report_todo").main([], root=self.d, published={"shariah": shariah, "technical": tech, "fundamental": fund})
        self.assertEqual(code, 0)
        self.assertIn("save the PDF as: annual_reports_inbox/AAA__2026-03-31.pdf", out.getvalue())
        self.assertTrue((self.d / "annual_report_todo.csv").exists())


class TestRepoHygiene(unittest.TestCase):
    def test_pdfs_and_local_state_are_git_ignored_but_evidence_is_not(self):
        ignored = (H.ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        for need in ("annual_reports_inbox/", "annual_reports_ingest_state/"):
            self.assertIn(need, ignored)
        self.assertNotIn("data/evidence/", ignored)
        self.assertTrue((H.ROOT / "data" / "evidence" / "README.md").exists())


if __name__ == "__main__":
    unittest.main()
