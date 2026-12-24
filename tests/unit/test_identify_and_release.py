"""Phone route: files with any name are matched to their company from the title pages (and never guessed); the release workflow is safe."""
import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parent))
import dash_helpers as H  # noqa: E402
from test_manual_annual_reports import CFG, FakeLLM, NoMap, make_pdf  # noqa: E402
from mizan.annual_report import intake  # noqa: E402
from mizan.annual_report.identify import Identifier, load_names, norm  # noqa: E402
from mizan.annual_report.inbox import InboxReportProvider  # noqa: E402
from mizan.annual_report.ingest import run_ingest  # noqa: E402
from mizan.screeners.shariah.evidence import EvidenceStore  # noqa: E402

NAMES = {"FINCABLES": "Finolex Cables Limited", "AARTIDRUGS": "Aarti Drugs Limited", "AARTIIND": "Aarti Industries Limited",
         "ABB": "ABB India Limited", "ABBPP": "ABB Power Products and Systems India Limited", "ITC": "ITC Limited", "AAA": "AAA Industries Limited"}
NOTES = "Notes to accounts\nSegment reporting\nOther income\nBorrowings\nCurrent investments\nInterest income"


def report_for(title):
    return make_pdf([f"{title}\nAnnual Report 2025-26", NOTES, "Directors report"])


class TestNames(unittest.TestCase):
    def test_normalisation(self):
        self.assertEqual(norm("Finolex Cables Limited"), "FINOLEX CABLES")
        self.assertEqual(norm("Tata Consumer Products Ltd."), "TATA CONSUMER PRODUCTS")
        self.assertEqual(norm("M&M Financial (India) Pvt. Ltd"), "M AND M FINANCIAL INDIA")

    def test_load_names_from_the_map_csv(self):
        d = Path(tempfile.mkdtemp())
        try:
            (d / "m.csv").write_text("symbol,bse_code,isin,name\nTCS,532540,INE1,Tata Consultancy Services Limited\nXYZ,1,I,\n", encoding="utf-8")
            self.assertEqual(load_names(d / "m.csv"), {"TCS": "Tata Consultancy Services Limited"})
            self.assertEqual(load_names(d / "missing.csv"), {})
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestIdentify(unittest.TestCase):
    def setUp(self):
        self.ident = Identifier(NAMES, set(NAMES))

    def test_the_company_named_on_the_cover_is_found(self):
        sym, why = self.ident.identify(["FINOLEX CABLES LIMITED\nAnnual Report 2025-26", "Directors report"])
        self.assertEqual(sym, "FINCABLES")
        self.assertIn("FINOLEX CABLES", why)

    def test_the_earliest_company_wins_over_one_mentioned_later(self):
        pages = ["AARTI DRUGS LIMITED Annual Report" + " filler" * 120, "Our associate Aarti Industries Limited supplies raw material"]
        self.assertEqual(self.ident.identify(pages)[0], "AARTIDRUGS")

    def test_two_companies_named_together_is_refused_not_guessed(self):
        sym, why = self.ident.identify(["Aarti Drugs Limited (a group company of Aarti Industries Limited) Annual Report"])
        self.assertIsNone(sym)
        self.assertIn("ambiguous", why)

    def test_a_passing_mention_deep_in_the_text_is_not_enough(self):
        sym, why = self.ident.identify(["Some Other Company Annual Report" + " filler" * 800 + " we compete with Finolex Cables Limited."])
        self.assertIsNone(sym)
        self.assertIn("in passing", why)

    def test_a_repeated_name_is_accepted_even_if_late(self):
        text = "Cover" + " filler" * 800 + (" Finolex Cables Limited is committed." * 3)
        self.assertEqual(self.ident.identify([text])[0], "FINCABLES")

    def test_very_short_names_and_unknown_companies_are_refused(self):
        self.assertIsNone(self.ident.identify(["ITC LIMITED Annual Report"])[0])                    # "ITC" is too short to trust
        sym, why = self.ident.identify(["Some Completely Different Company Limited"])
        self.assertEqual(sym, None)
        self.assertIn("no company of your stock list", why)

    def test_a_scanned_pdf_with_no_text_says_so(self):
        d = Path(tempfile.mkdtemp())
        try:
            (d / "scan.pdf").write_bytes(make_pdf(["", ""]))
            sym, why = self.ident.identify_file(d / "scan.pdf")
            self.assertEqual(sym, None)
            self.assertIn("no text", why)
            (d / "broken.pdf").write_bytes(b"not a pdf")
            self.assertIn("could not read", self.ident.identify_file(d / "broken.pdf")[1])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_a_real_pdf_is_identified_from_its_first_pages_only(self):
        d = Path(tempfile.mkdtemp())
        try:
            (d / "Annual-Report-2025-26.pdf").write_bytes(report_for("AAA INDUSTRIES LIMITED"))
            self.assertEqual(self.ident.identify_file(d / "Annual-Report-2025-26.pdf")[0], "AAA")
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestProviderAliases(unittest.TestCase):
    def test_a_file_with_any_name_can_belong_to_a_symbol(self):
        d = Path(tempfile.mkdtemp())
        try:
            (d / "Annual-Report-2025-26.pdf").write_bytes(b"x")
            (d / "BBB__2026-03-31.pdf").write_bytes(b"y")
            p = InboxReportProvider(d, aliases={"Annual-Report-2025-26.pdf": "AAA"})
            self.assertEqual(p.symbols(), ["AAA", "BBB"])
            ref = p.find("AAA")
            self.assertEqual((ref.attachment, ref.fy_end), ("Annual-Report-2025-26.pdf", None))
            self.assertEqual(p.find("BBB").fy_end, "2026-03-31")                                       # symbol-named files work exactly as before
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestPhoneFlowEndToEnd(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.store, self.inbox = self.d / "store", self.d / "store" / "annual_reports_inbox"
        self.inbox.mkdir(parents=True)
        (self.d / "data" / "universe").mkdir(parents=True)
        (self.d / "data" / "universe" / "nse_bse_map.csv").write_text(
            "symbol,bse_code,isin,name\nAAA,1,I1,AAA Industries Limited\nBBB,2,I2,Bee Bee Bee Limited\n", encoding="utf-8")
        self.cfg = {"annual_report": {"daily_token_budget": 10_000_000, "requests_per_minute": 6000}}

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def go(self, *args, llm=None):
        out, summary = io.StringIO(), self.d / "summary.md"
        with contextlib.redirect_stdout(out):
            code = intake.main(["--store", str(self.store), "--summary-file", str(summary), *args], llm=llm or FakeLLM(), root=self.d, cfg_all=self.cfg,
                               universe=["AAA", "BBB"])
        return code, summary.read_text(encoding="utf-8")

    def test_a_batch_of_phone_named_files_is_matched_saved_and_cleaned_up(self):
        (self.inbox / "Annual-Report-2025-26.pdf").write_bytes(report_for("AAA INDUSTRIES LIMITED"))
        (self.inbox / "BBB__2026-03-31.pdf").write_bytes(report_for("BEE BEE BEE LIMITED"))
        (self.inbox / "document (3).pdf").write_bytes(report_for("A Company Nobody Listed Limited"))
        llm = FakeLLM()
        code, text = self.go("--mode", "save", llm=llm)
        self.assertIn("`Annual-Report-2025-26.pdf` identified as **AAA**", text)
        self.assertEqual(llm.calls, 2)                                                                  # the unmatched file never reaches the AI
        for sym in ("AAA", "BBB"):
            self.assertIn("haram_business_revenue", EvidenceStore(self.store / "state" / "shariah_evidence").get(sym))
        left = sorted(p.name for p in self.inbox.iterdir())
        self.assertEqual(left, ["document (3).pdf"])                                                    # processed files deleted; the unknown one is kept
        self.assertIn("could not be matched from its title pages", text)
        self.assertIn("rename it SYMBOL.pdf", text)

    def test_preview_changes_nothing_but_still_identifies(self):
        (self.inbox / "scan0001.pdf").write_bytes(report_for("AAA INDUSTRIES LIMITED"))
        code, text = self.go("--mode", "preview")
        self.assertIn("identified as **AAA**", text)
        self.assertEqual(EvidenceStore(self.store / "state" / "shariah_evidence").get("AAA"), {})
        self.assertTrue((self.inbox / "scan0001.pdf").exists())

    def test_run_ingest_reports_identification_and_failures(self):
        (self.inbox / "x.pdf").write_bytes(report_for("Nobody Known Limited"))
        res = run_ingest(inbox=self.inbox, evidence_dir=self.d / "ev", state_dir=self.d / "st", llm=FakeLLM(), cfg=CFG, universe=["AAA"], mapper=NoMap(),
                         names={"AAA": "AAA Industries Limited"}, sleep=lambda s: None)
        self.assertEqual((res["identified"], [u[0] for u in res["unidentified"]], res["unknown"]), ({}, ["x.pdf"], ["X"]))


class TestReleaseWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (H.ROOT / ".github/workflows/annual_reports_release.yml").read_text(encoding="utf-8")
        cls.wf = yaml.safe_load(cls.raw)
        cls.job = cls.wf["jobs"]["intake"]
        cls.steps = {s.get("name") or s.get("uses"): s for s in cls.job["steps"]}
        cls.on = cls.wf.get("on") or cls.wf.get(True)

    def test_it_starts_when_a_release_is_published_and_can_be_rerun_by_hand(self):
        self.assertEqual(self.on["release"], {"types": ["published"]})
        inp = self.on["workflow_dispatch"]["inputs"]
        self.assertTrue(inp["tag"]["required"])
        self.assertEqual((inp["mode"]["options"], inp["mode"]["default"]), (["save", "preview"], "save"))

    def test_only_releases_tagged_reports_start_it(self):
        self.assertIn("startsWith(github.event.release.tag_name, 'reports')", self.job["if"])
        self.assertIn("workflow_dispatch", self.job["if"])

    def test_the_tag_and_mode_reach_the_shell_only_through_environment_variables(self):
        for s in self.job["steps"]:
            run = s.get("run", "")
            self.assertNotIn("${{ inputs", run, s.get("name"))
            self.assertNotIn("${{ github.event", run, s.get("name"))
        self.assertEqual(self.job["env"]["TAG"], "${{ github.event.release.tag_name || inputs.tag }}")

    def test_shares_the_single_writer_lock_and_has_a_time_limit(self):
        self.assertEqual(self.wf["concurrency"], {"group": "mizan-data", "cancel-in-progress": False})
        self.assertLessEqual(self.job["timeout-minutes"], 360)

    def test_download_comes_before_the_intake_and_the_release_is_deleted_only_after_a_full_success(self):
        order = [s.get("name") or s.get("uses") for s in self.job["steps"]]
        self.assertLess(order.index("Download the PDFs of the release"), order.index("Read the reports"))
        self.assertLess(order.index("Read the reports"), order.index("Delete the release after a fully successful save"))
        d = self.steps["Delete the release after a fully successful save"]
        self.assertIn("steps.intake.outcome == 'success'", d["if"])
        self.assertIn("env.MODE == 'save'", d["if"])
        self.assertIn("--cleanup-tag", d["run"])
        self.assertIn("gh release download", self.steps["Download the PDFs of the release"]["run"])

    def test_preview_never_writes_and_save_refreshes_shariah_then_commits(self):
        for name in ("Refresh Shariah and publish (save mode only)", "Save the data to the data branch (save mode only)"):
            self.assertIn("env.MODE == 'save'", self.steps[name]["if"])
        self.assertIn("--modules shariah", self.steps["Refresh Shariah and publish (save mode only)"]["run"])
        self.assertIn("commit_data_branch.sh", self.steps["Save the data to the data branch (save mode only)"]["run"])

    def test_secrets_only_by_reference(self):
        self.assertIn("secrets.GEMINI_API_KEY", self.raw)
        self.assertNotIn("AIza", self.raw)


if __name__ == "__main__":
    unittest.main()
