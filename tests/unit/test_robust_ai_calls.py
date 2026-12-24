"""Reliable AI calls: cut-off answers are retried, thinking tokens are counted, old config values cannot undo the improvements,
consolidated vs standalone is enforced."""
import contextlib
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from test_manual_annual_reports import CFG, FakeLLM, NoMap, make_pdf  # noqa: E402
from mizan.annual_report.config import AnnualReportConfig  # noqa: E402
from mizan.annual_report.extract import page_sections  # noqa: E402
from mizan.annual_report.ingest import run_ingest  # noqa: E402
from mizan.annual_report.llm import GeminiClient, LLMOutputError, parse_model_json  # noqa: E402
from mizan.annual_report.prompt import FIELDS, build_prompt, validate_output  # noqa: E402


class Resp:
    def __init__(self, text, prompt=100, out=50, thoughts=0, finish="STOP"):
        self.text = text
        self.usage_metadata = types.SimpleNamespace(prompt_token_count=prompt, candidates_token_count=out, thoughts_token_count=thoughts)
        self.candidates = [types.SimpleNamespace(finish_reason=finish)]


@contextlib.contextmanager
def fake_gemini(responses):
    """Installs a fake google.genai whose model returns the given responses in order; yields the list of output limits it was called with."""
    limits, queue = [], list(responses)

    class Models:
        def generate_content(self, model, contents, config):
            limits.append(config.kw["max_output_tokens"])
            r = queue.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

    class Client:
        def __init__(self, api_key=None):
            self.models = Models()

    genai = types.ModuleType("google.genai")
    genai.Client = Client
    t = types.ModuleType("google.genai.types")
    t.GenerateContentConfig = lambda **kw: types.SimpleNamespace(kw=kw)
    google = types.ModuleType("google")
    google.genai = genai
    genai.types = t
    saved = {k: sys.modules.get(k) for k in ("google", "google.genai", "google.genai.types")}
    sys.modules.update({"google": google, "google.genai": genai, "google.genai.types": t})
    try:
        yield limits
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


GOOD = '{"fiscal_year_end": "2026-03-31", "total_investments": {"value": 5, "unit": "crore", "evidence": "x"}}'


class TestGeminiCalls(unittest.TestCase):
    def client(self):
        return GeminiClient(model="m", api_key="k")

    def test_a_cut_off_answer_is_retried_once_with_a_bigger_limit_and_all_tokens_are_counted(self):
        with fake_gemini([Resp('{"a": 1,', prompt=100, out=50, thoughts=900, finish="MAX_TOKENS"), Resp(GOOD, prompt=100, out=60, thoughts=300)]) as limits:
            data, usage = self.client().generate_json("p", 1024)
        self.assertEqual(limits, [1024, 4096])
        self.assertEqual(data["fiscal_year_end"], "2026-03-31")
        self.assertEqual((usage.input_tokens, usage.output_tokens), (200, 50 + 900 + 60 + 300))        # the model's thinking tokens count against the budget

    def test_a_clean_answer_makes_exactly_one_call_and_counts_thinking(self):
        with fake_gemini([Resp(GOOD, prompt=10, out=20, thoughts=30)]) as limits:
            _, usage = self.client().generate_json("p", 4096)
        self.assertEqual((limits, usage.output_tokens), ([4096], 50))

    def test_the_retry_limit_is_capped(self):
        with fake_gemini([Resp("{", finish="MAX_TOKENS"), Resp(GOOD)]) as limits:
            self.client().generate_json("p", 8000)
        self.assertEqual(limits, [8000, 16384])

    def test_two_cut_off_answers_give_a_clear_error_with_the_usage_of_both(self):
        with fake_gemini([Resp('{"a":', finish="MAX_TOKENS"), Resp('{"b":', finish="MAX_TOKENS")]):
            with self.assertRaises(LLMOutputError) as cm:
                self.client().generate_json("p", 1024)
        self.assertIn("cut off at the output limit (4096 tokens)", str(cm.exception))

    def test_invalid_json_that_was_not_cut_off_is_reported_as_invalid(self):
        with fake_gemini([Resp("this is not json"), Resp("still not json")]):
            with self.assertRaises(LLMOutputError) as cm:
                self.client().generate_json("p", 1024)
        self.assertIn("invalid JSON from model", str(cm.exception))

    def test_json_that_is_not_an_object_is_refused(self):
        with fake_gemini([Resp("[1, 2]")]):
            with self.assertRaises(LLMOutputError) as cm:
                self.client().generate_json("p", 1024)
        self.assertIn("not an object", str(cm.exception))


class TestJsonRepair(unittest.TestCase):
    def test_what_models_commonly_produce_is_accepted(self):
        self.assertEqual(parse_model_json('{"a": 1,}'), {"a": 1})                                  # trailing comma
        self.assertEqual(parse_model_json('```json\n{"a": [1, 2,]}\n```'), {"a": [1, 2]})          # code fence + trailing comma
        self.assertEqual(parse_model_json('{"a": "line one\nline two"}'), {"a": "line one\nline two"})   # raw line break inside a string
        self.assertEqual(parse_model_json('  {"a": null}  '), {"a": None})

    def test_real_garbage_still_fails(self):
        with self.assertRaises(Exception):
            parse_model_json('{"a": "unterminated')
        with self.assertRaises(Exception):
            parse_model_json("")


class TestConfigFloors(unittest.TestCase):
    def test_an_old_config_file_cannot_undo_the_improvements(self):
        c = AnnualReportConfig.from_config({"annual_report": {"daily_token_budget": 1, "requests_per_minute": 1, "max_pages": 8, "max_input_chars": 32000, "max_output_tokens": 1024}})
        self.assertEqual((c.max_pages, c.max_input_chars, c.max_output_tokens), (12, 60000, 4096))

    def test_a_missing_key_gets_the_minimum_and_a_larger_value_is_respected(self):
        self.assertEqual(AnnualReportConfig.from_config({"annual_report": {}}).max_output_tokens, 4096)
        c = AnnualReportConfig.from_config({"annual_report": {"max_pages": 20, "max_input_chars": 90000, "max_output_tokens": 8000}})
        self.assertEqual((c.max_pages, c.max_input_chars, c.max_output_tokens), (20, 90000, 8000))

    def test_building_the_config_directly_is_not_touched(self):
        self.assertEqual(AnnualReportConfig(max_pages=2).max_pages, 2)


class TestBasisIsEnforced(unittest.TestCase):
    def one(self, ev):
        base = {f: {"value": None, "evidence": ""} for f in FIELDS}
        base["total_investments"] = {"value": 5, "unit": "crore", "evidence": ev}
        return validate_output(base)

    def test_standalone_only_evidence_is_rejected(self):
        ok, bad = self.one("Standalone statements: total current investments 5 crore (page 182)")
        self.assertIn("standalone figure", bad["total_investments"])
        self.assertNotIn("total_investments", ok)

    def test_standalone_is_fine_when_the_report_has_no_consolidated_statements(self):
        ok, _ = self.one("No consolidated statements; standalone balance sheet page 4: investments 5 crore")
        self.assertEqual(ok["total_investments"][0], 5.0)

    def test_consolidated_evidence_that_mentions_standalone_is_fine(self):
        ok, _ = self.one("Consolidated balance sheet page 9: investments 5 crore (standalone is shown on page 4)")
        self.assertIn("total_investments", ok)

    def test_pages_are_labelled_so_the_ai_can_tell_them_apart(self):
        secs = page_sections([(5, "Consolidated Balance Sheet as at 31 March"), (6, "Standalone Statement of Profit and Loss"), (7, "Note 8 investments"),
                              (8, "Standalone and Consolidated notes")], 60000)
        self.assertEqual([s.split("]")[0] for s in secs], ["[page 5 consolidated", "[page 6 standalone", "[page 7", "[page 8 consolidated"])

    def test_the_prompt_tells_it_which_to_use_and_to_keep_quotes_short(self):
        p = build_prompt("AAA", "Aaa Ltd", "2026-03-31", "[page 1 consolidated] text")
        for phrase in ("Use ONLY CONSOLIDATED pages", "no consolidated statements", "under 300 characters", "never put a double-quote"):
            self.assertIn(phrase, p)

    def test_labelled_pages_still_work_end_to_end(self):
        d = Path(tempfile.mkdtemp())
        try:
            (d / "inbox").mkdir()
            (d / "inbox" / "AAA__2026-03-31.pdf").write_bytes(make_pdf(["Consolidated Balance Sheet\nNote 8 Non-current investments\nMutual fund units\nDebentures", "Other income\nInterest income\nSegment reporting"]))
            res = run_ingest(inbox=d / "inbox", evidence_dir=d / "ev", state_dir=d / "st", llm=FakeLLM(), cfg=CFG, universe=["AAA"], mapper=NoMap(), sleep=lambda s: None)
            self.assertTrue(res["results"][0]["pages"] and all(isinstance(n, int) for n in res["results"][0]["pages"]))
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
