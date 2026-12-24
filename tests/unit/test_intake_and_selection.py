"""Page selection per topic (the investments note must reach the AI), the improved prompt, and the GitHub-side intake (preview / save / links / cleanup)."""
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
from test_manual_annual_reports import ANSWER, CFG, FakeLLM, NoMap, make_pdf, report  # noqa: E402
from mizan.annual_report import intake  # noqa: E402
from mizan.annual_report.config import AnnualReportConfig  # noqa: E402
from mizan.annual_report.extract import page_sections, select_pages, select_pages_by_topic  # noqa: E402
from mizan.annual_report.ingest import run_ingest  # noqa: E402
from mizan.annual_report.prompt import build_prompt  # noqa: E402
from mizan.screeners.shariah.evidence import EvidenceStore  # noqa: E402

INCOME = "Notes to accounts\nOther income\nInterest income\nSegment reporting\nRevenue from operations\nDisaggregation of revenue\nSegment information\n"
INVEST = "Notes to accounts\nNote 8 Non-current investments\nInvestments in mutual fund units\nDebentures\nBonds\nCurrent investments\nFixed deposit\n"


class CapturingLLM(FakeLLM):
    def generate_json(self, prompt, max_output_tokens):
        self.last_prompt = prompt
        return super().generate_json(prompt, max_output_tokens)


class TestPageSelection(unittest.TestCase):
    def pages(self):
        return ["Cover"] + [INCOME + f"table {i}" for i in range(14)] + [INVEST + "balance 1", INVEST + "balance 2", "Directors report"]

    def test_the_investments_note_is_never_crowded_out(self):
        picked = [n for n, _ in select_pages_by_topic(self.pages())]
        self.assertTrue({16, 17} <= set(picked), picked)                       # both investments pages are in
        self.assertLessEqual(len(picked), 12)
        self.assertEqual(picked, sorted(picked))                                  # page order is kept
        old = [n for n, _ in select_pages(self.pages(), max_pages=8)]
        self.assertFalse({16, 17} <= set(old))                                    # the old picker lost them: this is what we fixed

    def test_every_topic_gets_pages_even_when_one_topic_dominates(self):
        picked = {n for n, _ in select_pages_by_topic(self.pages(), per_topic=2, max_pages=6)}
        self.assertTrue(picked & {16, 17})
        self.assertTrue(picked & set(range(2, 16)))

    def test_pages_share_the_character_budget_equally(self):
        picked = [(n, "x" * 20000) for n in range(1, 13)]
        secs = page_sections(picked, 60000)
        self.assertEqual(len(secs), 12)
        self.assertTrue(all(s.startswith("[page ") for s in secs))
        self.assertLessEqual(sum(len(s) for s in secs), 60000 + 12 * 20)
        self.assertEqual(len(page_sections([(1, "short")], 60000)[0]), len("[page 1] short"))      # short pages are not padded

    def test_a_real_pdf_sends_the_investments_page_to_the_ai(self):
        pdf = make_pdf(["Cover"] + [INCOME + f"t{i}" for i in range(14)] + [INVEST + "KEEPME"])
        d = Path(tempfile.mkdtemp())
        try:
            (d / "inbox").mkdir()
            (d / "inbox" / "AAA__2026-03-31.pdf").write_bytes(pdf)
            llm = CapturingLLM()
            run_ingest(inbox=d / "inbox", evidence_dir=d / "ev", state_dir=d / "st", llm=llm, cfg=CFG, universe=["AAA"], mapper=NoMap(), sleep=lambda s: None)
            self.assertIn("KEEPME", llm.last_prompt)
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestPromptAndConfig(unittest.TestCase):
    def test_new_rules_are_in_the_prompt(self):
        p = build_prompt("AAA", "Aaa Ltd", "2026-03-31", "[page 1] text")
        for phrase in ("CONSOLIDATED", "audited", "item amount + item amount = total", "total_investments", "Do NOT convert between units", "Never estimate and never derive"):
            self.assertIn(phrase, p)
        self.assertIn("null", p)                                                       # the original 'never guess' rule is still there

    def test_defaults(self):
        c = AnnualReportConfig()
        self.assertEqual((c.model, c.max_pages, c.max_input_chars), ("gemini-3.5-flash-lite", 12, 60000))


class TestParseAndDownload(unittest.TestCase):
    def test_parse_reports(self):
        specs, problems = intake.parse_reports("fincables 2026-03-31 https://a.example/x.pdf; HINDZINC https://b.example/y.pdf\nINFOBEAN 2026-03-31 http://c/z.pdf")
        self.assertEqual(specs, [("FINCABLES", "2026-03-31", "https://a.example/x.pdf"), ("HINDZINC", None, "https://b.example/y.pdf"), ("INFOBEAN", "2026-03-31", "http://c/z.pdf")])
        self.assertEqual(problems, [])
        specs, problems = intake.parse_reports("FINCABLES notalink; ;TCS 31-03-2026 https://x/y.pdf")
        self.assertEqual((specs, len(problems)), ([], 2))
        self.assertEqual(intake.parse_reports("")[0], [])

    def test_download_validation(self):
        d = Path(tempfile.mkdtemp())

        class R:
            def __init__(self, status=200, content=b"%PDF-1.4 ok"):
                self.status_code, self.content = status, content
        try:
            intake.download_pdf("u", d / "a.pdf", get=lambda *a, **k: R())
            self.assertEqual((d / "a.pdf").read_bytes(), b"%PDF-1.4 ok")
            for resp, word in ((R(403), "upload"), (R(404), "404"), (R(200, b"<html>login</html>"), "did not return a PDF")):
                with self.assertRaises(RuntimeError) as cm:
                    intake.download_pdf("u", d / "b.pdf", get=lambda *a, r=resp, **k: r)
                self.assertIn(word, str(cm.exception))
            saved, errors = intake.fetch_reports([("AAA", "2026-03-31", "u1"), ("BBB", None, "u2")], d / "inbox",
                                                 get=lambda url, **k: R() if url == "u1" else R(403))
            self.assertEqual((saved, list(errors)), (["AAA__2026-03-31.pdf"], ["BBB"]))        # one bad link does not stop the others
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_cleanup_deletes_old_and_new_of_the_same_stock_only(self):
        d = Path(tempfile.mkdtemp())
        try:
            for n in ("AAA__2025-03-31.pdf", "AAA__2026-03-31.pdf", "aaa.PDF", "BBB.pdf", "notes.txt"):
                (d / n).write_bytes(b"x")
            self.assertEqual(sorted(intake.cleanup(d, ["AAA"])), ["AAA__2025-03-31.pdf", "AAA__2026-03-31.pdf", "aaa.PDF"])
            self.assertEqual(sorted(p.name for p in d.iterdir()), ["BBB.pdf", "notes.txt"])
            self.assertEqual(intake.cleanup(d / "missing", ["AAA"]), [])
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestIntakeMain(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.store, self.inbox = self.d / "store", self.d / "store" / "annual_reports_inbox"
        self.inbox.mkdir(parents=True)
        self.cfg = {"annual_report": {"daily_token_budget": 10_000_000, "requests_per_minute": 6000}}

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def go(self, *args, llm=None, cfg=None, **kw):
        out, summary = io.StringIO(), self.d / "summary.md"
        with contextlib.redirect_stdout(out):
            code = intake.main(["--store", str(self.store), "--summary-file", str(summary), *args], llm=llm or FakeLLM(), root=self.d,
                               cfg_all=self.cfg if cfg is None else cfg, universe=["AAA", "BBB"], **kw)
        return code, summary.read_text(encoding="utf-8")

    def evidence(self):
        return EvidenceStore(self.store / "state" / "shariah_evidence").get("AAA")

    def test_preview_shows_quotes_and_changes_nothing(self):
        (self.inbox / "AAA__2026-03-31.pdf").write_bytes(report())
        code, text = self.go("--mode", "preview")
        self.assertEqual(code, 0)
        self.assertIn("PREVIEW", text)
        self.assertIn("Note 34 Segment reporting", text)                                # the quote is on screen for review
        self.assertIn("mode = save", text)
        self.assertEqual(self.evidence(), {})
        self.assertTrue((self.inbox / "AAA__2026-03-31.pdf").exists())                  # nothing deleted

    def test_save_keeps_the_evidence_and_deletes_old_and_new_pdfs(self):
        (self.inbox / "AAA__2025-03-31.pdf").write_bytes(report("older year"))
        (self.inbox / "AAA__2026-03-31.pdf").write_bytes(report())
        code, text = self.go("--mode", "save")
        self.assertEqual(code, 0)
        ev = self.evidence()
        self.assertEqual((ev["haram_business_revenue"]["fy_end"], ev["haram_business_revenue"]["source"]), ("2026-03-31", "ai"))
        self.assertEqual(list(self.inbox.iterdir()), [])                                 # the old report is gone too
        self.assertIn("Saved", text)
        code, text = self.go("--mode", "save")                                           # nothing left to do: safe to run again
        self.assertEqual(code, 0)
        self.assertIn("No PDFs found", text)

    def test_links_are_downloaded_then_processed(self):
        class R:
            status_code, content = 200, report()
        code, text = self.go("--mode", "save", "--reports", "AAA 2026-03-31 https://example.com/ar.pdf", get=lambda *a, **k: R())
        self.assertEqual(code, 0)
        self.assertIn("downloaded `AAA__2026-03-31.pdf`", text)
        self.assertIn("haram_business_revenue", self.evidence())
        self.assertEqual(list(self.inbox.iterdir()), [])

    def test_a_failed_pdf_is_kept_and_reported(self):
        (self.inbox / "AAA__2026-03-31.pdf").write_bytes(make_pdf(["Hello", "World"]))
        code, text = self.go("--mode", "save")
        self.assertEqual(code, 1)
        self.assertIn("failed", text)
        self.assertIn("no usable note text", text)
        self.assertTrue((self.inbox / "AAA__2026-03-31.pdf").exists())                   # kept so you can fix it and run again

    def test_unknown_symbol_is_kept_with_a_message(self):
        (self.inbox / "ZZZ__2026-03-31.pdf").write_bytes(report())
        code, text = self.go("--mode", "save")
        self.assertIn("not in your stock list", text)
        self.assertTrue((self.inbox / "ZZZ__2026-03-31.pdf").exists())

    def test_a_bad_link_is_reported_and_exit_code_is_failure(self):
        code, text = self.go("--mode", "preview", "--reports", "AAA https://x/y.pdf", get=lambda *a, **k: type("R", (), {"status_code": 403, "content": b""})())
        self.assertEqual(code, 1)
        self.assertIn("upload the PDF instead", text)

    def test_without_limits_it_explains_and_exits_with_2(self):
        code, text = self.go("--mode", "preview", cfg={})
        self.assertEqual(code, 2)
        self.assertIn("NOT RUNNING", text)


class TestWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (H.ROOT / ".github/workflows/annual_reports_intake.yml").read_text(encoding="utf-8")
        cls.wf = yaml.safe_load(cls.raw)
        cls.job = cls.wf["jobs"]["intake"]
        cls.steps = {s.get("name") or s.get("uses"): s for s in cls.job["steps"]}

    def test_inputs(self):
        inp = (self.wf.get("on") or self.wf.get(True))["workflow_dispatch"]["inputs"]
        self.assertEqual((inp["mode"]["type"], inp["mode"]["options"], inp["mode"]["default"]), ("choice", ["preview", "save"], "preview"))     # safe by default
        self.assertFalse(inp["reports"]["required"])

    def test_shares_the_one_writer_lock_and_has_a_time_limit(self):
        self.assertEqual(self.wf["concurrency"], {"group": "mizan-data", "cancel-in-progress": False})
        self.assertLessEqual(self.job["timeout-minutes"], 360)
        self.assertEqual(self.wf["permissions"]["contents"], "write")

    def test_inputs_reach_the_shell_only_through_environment_variables(self):
        for s in self.job["steps"]:
            self.assertNotIn("${{ inputs", s.get("run", ""), s.get("name"))
        self.assertEqual(self.steps["Read the reports"]["env"], {"MODE": "${{ inputs.mode }}", "REPORTS": "${{ inputs.reports }}"})

    def test_preview_never_writes_to_the_data_branch(self):
        for name in ("Refresh Shariah and publish (save mode only)", "Save the data to the data branch (save mode only)"):
            self.assertIn("inputs.mode == 'save'", self.steps[name]["if"])
            self.assertIn("always()", self.steps[name]["if"])
        self.assertIn("commit_data_branch.sh", self.steps["Save the data to the data branch (save mode only)"]["run"])

    def test_the_commands_it_runs_exist(self):
        self.assertIn("python -m mizan.annual_report.intake", self.steps["Read the reports"]["run"])
        self.assertTrue(callable(intake.main))
        self.assertTrue((H.ROOT / "scripts/ci/checkout_data_branch.sh").exists())
        self.assertNotIn("GEMINI_API_KEY: AIza", self.raw)                                 # secrets only by reference
        self.assertIn("secrets.GEMINI_API_KEY", self.raw)


if __name__ == "__main__":
    unittest.main()
