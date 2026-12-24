"""What the AI says is checked, converted and flagged by CODE: units, hedged quotes, reasons for 'not found', the total-investments bound for C6."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import dash_helpers as H  # noqa: E402
from test_manual_annual_reports import CFG, FakeLLM, NoMap, report  # noqa: E402
from mizan.annual_report.ingest import run_ingest  # noqa: E402
from mizan.annual_report.prompt import FIELDS, cautions, validate_output  # noqa: E402
from mizan.annual_report.todo import build_todo  # noqa: E402
from mizan.screeners.shariah.evidence import EvidenceStore, LayeredEvidence  # noqa: E402


def one(field, value, unit="crore", ev="Note 8 page 100: investments 12.5"):
    base = {f: {"value": None, "evidence": ""} for f in FIELDS}
    base[field] = {"value": value, "unit": unit, "evidence": ev}
    return validate_output(base)


class TestUnits(unittest.TestCase):
    def test_conversion_is_done_by_code_not_by_the_model(self):
        for value, unit, crore in ((126, "lakh", 1.26), (126, "lakhs", 1.26), (50, "million", 5.0), (1.5, "billion", 150.0), (12_500_000, "rupees", 1.25),
                                   (20_000, "thousand", 2.0), (20.11, "crore", 20.11), (3, "Cr", 3.0), (4, " CRORE ", 4.0)):
            ok, bad = one("total_investments", value, unit)
            self.assertAlmostEqual(ok["total_investments"][0], crore, places=6, msg=f"{value} {unit}")

    def test_a_missing_unit_means_crore_and_an_unknown_unit_is_refused(self):
        item = {f: {"value": None, "evidence": ""} for f in FIELDS}
        item["total_investments"] = {"value": 7.0, "evidence": "Balance sheet page 5: 7.0"}            # no "unit" key at all
        self.assertEqual(validate_output(item)[0]["total_investments"][0], 7.0)
        ok, bad = one("total_investments", 7.0, "dollars")
        self.assertIn("unknown unit", bad["total_investments"])
        self.assertNotIn("total_investments", ok)


class TestHonestyRules(unittest.TestCase):
    def test_a_quote_that_admits_the_figure_is_not_printed_is_rejected(self):
        for phrase in ("(not explicitly shown in extracted pages, but derived or matched from standalone Note 22)", "estimated from the segment note", "inferred from sector",
                       "approximately 20 crore", "assumed to be nil", "figure is not in the extract"):
            ok, bad = one("impermissible_interest_income", 794.0, ev=f"Note 22 page 515: bank deposits 20 + investments 340 {phrase}")
            self.assertIn("not plainly shown", bad["impermissible_interest_income"], phrase)
            self.assertNotIn("impermissible_interest_income", ok)

    def test_a_clean_quote_with_the_same_figure_is_accepted(self):
        ok, _ = one("impermissible_interest_income", 794.0, ev="Consolidated Note 22 page 515: bank deposits 20 + investments 774 = 794")
        self.assertEqual(ok["impermissible_interest_income"][0], 794.0)

    def test_the_reason_for_not_found_is_kept_so_the_gap_can_be_diagnosed(self):
        ok, bad = one("non_compliant_investments", None, ev="the investments note is not in the pages provided")
        self.assertEqual(bad["non_compliant_investments"], "not found in the extract - the investments note is not in the pages provided")
        self.assertEqual(one("non_compliant_investments", None, ev="")[1]["non_compliant_investments"], "not found in the extract")

    def test_zero_needs_a_quote_and_bad_numbers_are_refused(self):
        self.assertIn("no evidence", one("haram_business_revenue", 0, ev="")[1]["haram_business_revenue"])
        self.assertEqual(one("haram_business_revenue", 0, ev="Note 34 page 279: no excluded segments, nil")[0]["haram_business_revenue"][0], 0.0)
        for v in (-1, float("nan"), True, "12"):
            self.assertIn("invalid", one("haram_business_revenue", v)[1]["haram_business_revenue"])

    def test_cautions_for_the_reviewer(self):
        self.assertEqual(len(cautions("Note 23 (Standalone Financial Statements, page 167): 81 lakhs")), 1)
        self.assertEqual(cautions("Consolidated Note 23 page 100 (standalone shown separately)"), [])
        self.assertEqual(len(cautions("UPPER BOUND: total of mixed investments 165")), 1)


class TestTotalInvestmentsSettlesCriterion6(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.ctx, _, _ = H.make_ctx(self.d)
        self.repo = EvidenceStore(self.ctx.evidence_repo_dir)
        self.repo.set("AAA", "haram_business_revenue", 0.0, source="ai", fy_end="2026-03-31", evidence="Note 34: nil")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def aaa(self):
        self.ctx.registry.run("shariah", self.ctx)
        rows = json.loads((self.ctx.results_dir("shariah") / "latest_results.json").read_text(encoding="utf-8"))["data"]
        return next(r for r in rows if r["ticker"] == "AAA")

    def test_a_small_total_proves_c6_and_the_stock_becomes_compliant(self):
        self.repo.set("AAA", "total_investments", 20.0, source="ai", fy_end="2026-03-31", evidence="Balance sheet page 5: 12 + 8 = 20")
        r = self.aaa()
        self.assertEqual(r["verdict"], "COMPLIANT")
        c6 = next(m for k, m in r["metrics"].items() if k.startswith("Criteria 6"))
        self.assertTrue(c6["status"])
        self.assertIn("upper bound: total investments", c6["metric"])

    def test_a_large_total_is_only_an_upper_bound_so_it_never_causes_a_FAIL(self):
        self.repo.set("AAA", "total_investments", 900.0, source="ai", fy_end="2026-03-31", evidence="Balance sheet page 5: 900")   # 90% of assets
        r = self.aaa()
        self.assertEqual(r["verdict"], "UNDETERMINED")                                    # all of it MIGHT be non-compliant, but we cannot say it is
        c6 = next(m for k, m in r["metrics"].items() if k.startswith("Criteria 6"))
        self.assertIsNone(c6["status"])

    def test_the_exact_non_compliant_figure_still_works(self):
        self.repo.set("AAA", "non_compliant_investments", 20.0, source="ai", fy_end="2026-03-31", evidence="Note 8: debentures 20")
        self.assertEqual(self.aaa()["verdict"], "COMPLIANT")


class TestIngestShowsPagesAndCautions(unittest.TestCase):
    def test_pages_cautions_and_lakh_conversion_end_to_end(self):
        d = Path(tempfile.mkdtemp())
        try:
            (d / "inbox").mkdir()
            (d / "inbox" / "AAA__2026-03-31.pdf").write_bytes(report())
            ans = {"fiscal_year_end": "2026-03-31",
                   "haram_business_revenue": {"value": 0, "unit": "crore", "evidence": "Note 34 consolidated page 3: nil"},
                   "impermissible_interest_income": {"value": 126, "unit": "lakh", "evidence": "Consolidated Note 23 page 2: 81 + 21 + 24 = 126 lakhs"},
                   "total_investments": {"value": 16500, "unit": "lakh", "evidence": "Consolidated balance sheet page 2: current investments 16,500 lakhs"},
                   "non_compliant_investments": {"value": None, "evidence": "no split given"}}
            res = run_ingest(inbox=d / "inbox", evidence_dir=d / "ev", state_dir=d / "st", llm=FakeLLM(ans), cfg=CFG, universe=["AAA"], mapper=NoMap(), sleep=lambda s: None)
            r = res["results"][0]
            self.assertEqual({k: v["value_cr"] for k, v in r["fields"].items()}, {"haram_business_revenue": 0.0, "impermissible_interest_income": 1.26, "total_investments": 165.0})
            self.assertEqual(r["fields"]["impermissible_interest_income"]["cautions"], [])
            self.assertEqual(r["fields"]["total_investments"]["cautions"], [])
            self.assertTrue(r["pages"] and all(isinstance(n, int) for n in r["pages"]))
            self.assertEqual(r["rejected"]["non_compliant_investments"], "not found in the extract - no split given")
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestTodoAcceptsEitherC6Field(unittest.TestCase):
    def test_total_investments_is_enough(self):
        d = Path(tempfile.mkdtemp())
        try:
            st = EvidenceStore(d / "ev")
            st.set("AAA", "haram_business_revenue", 0.0, source="ai", fy_end="2026-03-31", evidence="q")
            row = {"ticker": "AAA", "verdict": "UNDETERMINED", "fiscal_year_end": "2026-03-31", "undetermined": [{"criterion": "Criteria 6: x", "reason": "r"}]}
            self.assertEqual(len(build_todo([row], evidence=LayeredEvidence([st]))), 1)               # C6 still open: still on the list
            st.set("AAA", "total_investments", 5.0, source="ai", fy_end="2026-03-31", evidence="q")
            self.assertEqual(build_todo([row], evidence=LayeredEvidence([st])), [])                   # now settled: off the list
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
