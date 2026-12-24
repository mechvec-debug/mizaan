"""BSE adapter honesty, PDF fallback for annual reports, XBRL default-off, the full-universe BSE map builder, Android model sync."""
import contextlib
import importlib.util
import io
import json
import re
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import dash_helpers as H  # noqa: E402
from mizan.annual_report.reports import BseReportProvider  # noqa: E402
from mizan.core.errors import PermanentProviderError  # noqa: E402
from mizan.data.providers.bse import BseXbrlProvider  # noqa: E402
from mizan.execution import ExecutionManager  # noqa: E402
from mizan.publish import publish_all  # noqa: E402
from mizan.screeners.shariah.mapper import (BseMapper, SEED, bse_rows_from_json, build_map_from_rows, download_lists,  # noqa: E402
                                            nse_rows_from_csv_text)
from mizan.screeners.shariah.xbrl import parse_xbrl_facts  # noqa: E402

TODAY = datetime(2026, 11, 28)


class Resp:
    def __init__(self, status=200, js=None, text="", content=b""):
        self.status_code, self._js, self.text, self.content = status, js, text, content

    def json(self):
        if self._js is None:
            raise ValueError("not json")
        return self._js


class Sess:
    def __init__(self, route):
        self.route, self.calls = route, []

    def get(self, url, headers=None, timeout=None, params=None):
        self.calls.append((url, dict(params or {})))
        return self.route(url, params or {})


def provider(route):
    s = Sess(route)
    return BseXbrlProvider(parse_xbrl_facts, session=s), s


def listing(rows):
    return lambda url, params: Resp(js={"Table": rows if params.get("pageno") == 1 else []}) if "AnnGetData" in url else Resp(404)


class TestBseAdapter(unittest.TestCase):
    def test_uses_the_documented_subcategory_value(self):
        p, s = provider(listing([]))
        p._candidates("532540", TODAY)
        self.assertEqual(s.calls[0][1]["subcategory"], "-1")

    def test_a_page_that_is_not_a_listing_is_an_error_not_silence(self):
        p, _ = provider(lambda u, q: Resp(text="<html>Access Denied</html>"))
        with self.assertRaises(PermanentProviderError) as cm:
            p._candidates("532540", TODAY)
        self.assertIn("unexpected BSE response", str(cm.exception))
        self.assertIn("Access Denied", str(cm.exception))

    def test_a_refusal_is_an_error_not_silence(self):
        p, _ = provider(lambda u, q: Resp(status=403))
        with self.assertRaises(PermanentProviderError) as cm:
            p._candidates("532540", TODAY)
        self.assertIn("refused", str(cm.exception))

    def test_empty_listing_is_legitimately_empty_and_stops_after_one_call(self):
        p, s = provider(listing([]))
        self.assertEqual(p._candidates("532540", TODAY), [])
        self.assertEqual(len(s.calls), 1)

    def test_paging_stops_at_the_first_empty_page(self):
        p, s = provider(listing([{"ATTACHMENTNAME": "a.xml", "NEWSSUB": "Results XBRL"}]))
        self.assertEqual(len(p._candidates("532540", TODAY)), 1)
        self.assertEqual(len(s.calls), 2)


class TestAnnualReportDiscovery(unittest.TestCase):
    PDF = {"ATTACHMENTNAME": "ar2025.pdf", "NEWSSUB": "Submission of Annual Report for FY 2024-25", "NEWS_DT": "2026-08-01"}

    def test_no_xml_filing_means_the_annual_report_pdf_is_used(self):
        p, s = provider(listing([self.PDF, {"ATTACHMENTNAME": "x.pdf", "NEWSSUB": "Board meeting outcome"}]))
        ref = BseReportProvider(p, parse_xbrl_facts).find("TCS", "532540", TODAY)
        self.assertEqual((ref.kind, ref.attachment, ref.source, ref.fy_end), ("pdf", "ar2025.pdf", "bse_pdf", None))
        self.assertEqual(len(s.calls), 2)                              # ONE listing (page 1 + the empty page 2) served both XML and PDF searches

    def test_pdf_fallback_can_be_switched_off(self):
        p, _ = provider(listing([self.PDF]))
        self.assertIsNone(BseReportProvider(p, parse_xbrl_facts, pdf_fallback=False).find("TCS", "532540", TODAY))

    def test_unmapped_stock_makes_no_bse_call(self):
        p, s = provider(listing([self.PDF]))
        self.assertIsNone(BseReportProvider(p, parse_xbrl_facts).find("NEWCO", None, TODAY))
        self.assertEqual(s.calls, [])

    def test_annual_xml_is_preferred_over_the_pdf(self):
        xml = (b'<?xml version="1.0"?><xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:n="http://x">'
               b'<xbrli:context id="I"><xbrli:entity><xbrli:identifier scheme="x">A</xbrli:identifier></xbrli:entity><xbrli:period><xbrli:instant>2026-03-31</xbrli:instant></xbrli:period></xbrli:context>'
               b'<xbrli:context id="D"><xbrli:entity><xbrli:identifier scheme="x">A</xbrli:identifier></xbrli:entity><xbrli:period><xbrli:startDate>2025-04-01</xbrli:startDate><xbrli:endDate>2026-03-31</xbrli:endDate></xbrli:period></xbrli:context>'
               b'<n:Assets contextRef="I">1000</n:Assets><n:RevenueFromOperations contextRef="D">800</n:RevenueFromOperations></xbrli:xbrl>')

        def route(url, params):
            if "AnnGetData" in url:
                return Resp(js={"Table": [{"ATTACHMENTNAME": "res.xml", "NEWSSUB": "Results"}, self.PDF] if params["pageno"] == 1 else []})
            return Resp(content=xml) if url.endswith("res.xml") else Resp(404)
        p, _ = provider(route)
        ref = BseReportProvider(p, parse_xbrl_facts).find("TCS", "532540", TODAY)
        self.assertEqual((ref.kind, ref.fy_end), ("xbrl", "2026-03-31"))


class TestXbrlSwitch(unittest.TestCase):
    def test_default_never_touches_the_bse_xbrl_provider(self):
        d = Path(tempfile.mkdtemp())
        try:
            ctx, _, _ = H.make_ctx(d)
            ctx.xbrl_provider_factory = lambda: (_ for _ in ()).throw(AssertionError("XBRL provider must not be created while use_xbrl is off"))
            o = ctx.registry.run("shariah", ctx)
            self.assertEqual(o.status, "ok", o.error)
        finally:
            shutil.rmtree(d, ignore_errors=True)


NSE_CSV = "SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE\nTCS,Tata Consultancy,EQ,25-AUG-2004,1,1,INE467B01029,1\nNEWCO,New Co,EQ,01-JAN-2026,1,1,INE999Z01011,1\nM&M,Mahindra,EQ,1-JAN-1990,5,1,INE101A01026,5\n"


class TestMapBuilder(unittest.TestCase):
    def test_nse_csv_with_messy_headers(self):
        rows = nse_rows_from_csv_text(NSE_CSV)
        self.assertEqual([(r["symbol"], r["isin"]) for r in rows][:2], [("TCS", "INE467B01029"), ("NEWCO", "INE999Z01011")])

    def test_bse_json_with_loosely_named_keys_and_wrapped_in_a_dict(self):
        rows = bse_rows_from_json({"Table": [{"SCRIP_CD": 532540, "ISIN_NUMBER": "INE467B01029", "Scrip_Name": "TCS"}, {"scrip_cd": "500520", "isin": "INE101A01026"}]})
        self.assertEqual([(r["code"], r["isin"]) for r in rows], [("532540", "INE467B01029"), ("500520", "INE101A01026")])

    def test_unrecognised_bse_fields_produce_a_message_that_names_the_fields(self):
        with self.assertRaises(ValueError) as cm:
            bse_rows_from_json([{"foo": 1, "bar": 2}])
        self.assertIn("bar", str(cm.exception))
        with self.assertRaises(ValueError):
            nse_rows_from_csv_text("a,b\n1,2\n")

    def test_download_and_build_matches_by_isin_and_reports_the_rest(self):
        def get(url, headers=None, timeout=None):
            return Resp(text=NSE_CSV) if "nsearchives" in url else Resp(js=[{"SCRIP_CD": "532540", "ISIN_NUMBER": "INE467B01029"}, {"SCRIP_CD": "500520", "ISIN_NUMBER": "INE101A01026"}])
        rows, rep = build_map_from_rows(*download_lists(get))
        self.assertEqual({r["symbol"]: r["bse_code"] for r in rows}, {"TCS": "532540", "M&M": "500520"})
        self.assertEqual((rep["unmatched"], rep["seed_conflicts"]), (["NEWCO"], []))

    def test_a_refused_download_is_a_plain_message(self):
        with self.assertRaises(RuntimeError) as cm:
            download_lists(lambda *a, **k: Resp(status=403))
        self.assertIn("403", str(cm.exception))

    def test_the_seed_is_still_only_a_fallback(self):
        self.assertLessEqual(len(SEED), 10)
        d = Path(tempfile.mkdtemp())
        try:
            (d / "m.csv").write_text("symbol,bse_code,isin,name\nTCS,999999,X,x\nAAA,111111,Y,y\n")
            m = BseMapper(d / "m.csv")
            self.assertEqual((m.resolve("TCS"), m.resolve("AAA"), m.resolve("INFY")), ("999999", "111111", SEED["INFY"]))   # file wins; seed fills gaps
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestBuildScript(unittest.TestCase):
    def load(self):
        spec = importlib.util.spec_from_file_location("build_bse_map", H.ROOT / "scripts" / "build_bse_map.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_download_mode_writes_the_map_and_reports_coverage(self):
        d = Path(tempfile.mkdtemp())
        try:
            mod = self.load()
            mod.OUT = d / "nse_bse_map.csv"
            mod.download_lists = lambda: (nse_rows_from_csv_text(NSE_CSV), [{"code": "532540", "isin": "INE467B01029"}])
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = mod.main(["--download"])
            self.assertEqual(code, 0)
            self.assertIn("532540", mod.OUT.read_text())
            self.assertIn("YOUR UNIVERSE", out.getvalue())
            self.assertTrue((d / "nse_bse_unmapped.txt").exists())
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_failure_and_bad_usage(self):
        mod = self.load()
        mod.download_lists = lambda: (_ for _ in ()).throw(RuntimeError("NSE list download was refused (HTTP 403)"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(mod.main(["--download"]), 1)
            self.assertEqual(mod.main([]), 2)
        self.assertIn("COULD NOT BUILD THE MAP", out.getvalue())
        self.assertIn("Manual fallback", out.getvalue())


class TestAndroidModelsStayInSync(unittest.TestCase):
    """The Kotlin models must cover exactly what Python publishes (guards against silent drift between the two)."""

    @classmethod
    def setUpClass(cls):
        cls.d = Path(tempfile.mkdtemp())
        ctx, _, _ = H.make_ctx(cls.d)
        ExecutionManager(ctx.registry, ctx).run(trigger="t")
        publish_all(ctx.store, ctx.universe())
        cls.out = ctx.store / "published" / "v1"
        cls.kt = (H.ROOT / "android/app/src/main/java/com/mizan/data/Models.kt").read_text(encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def kotlin_names(self, cls_name):
        block = self.kt[self.kt.index(f"data class {cls_name}("):]
        block = block[: block.index("\n)")]
        names = set(re.findall(r'@SerialName\("([^"]+)"\)', block))
        return names | set(re.findall(r"^\s+val\s+(\w+)\s*:", block, flags=re.M))

    def rows(self, name):
        return json.loads((self.out / name).read_text(encoding="utf-8"))["rows"]

    def test_row_types_cover_every_published_top_level_field(self):
        for fname, cls in (("technical.json", "TechnicalRow"), ("fundamental.json", "FundamentalRow"), ("shariah.json", "ShariahRow")):
            real, kt = set(self.rows(fname)[0]), self.kotlin_names(cls)
            self.assertEqual(real - kt, set(), f"{cls}: published fields the Kotlin model does not know")

    def test_kotlin_never_invents_fields(self):
        real_details = set(self.rows("technical.json")[0]["details"])
        self.assertEqual(self.kotlin_names("TechnicalDetails") - real_details, set())
        for fname, cls in (("technical.json", "TechnicalRow"), ("shariah.json", "ShariahRow")):
            self.assertEqual(self.kotlin_names(cls) - set(self.rows(fname)[0]) - {"isActionable"}, set(), cls)

    def test_manifest_and_file_headers(self):
        man = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(set(man) - self.kotlin_names("Manifest"), set())
        self.assertEqual(set(man["files"]["technical.json"]) - self.kotlin_names("ManifestFile"), set())
        sh = json.loads((self.out / "shariah.json").read_text(encoding="utf-8"))
        self.assertEqual(set(sh["kpis"]) - self.kotlin_names("ShariahKpis"), set())
        self.assertEqual(set(sh) - self.kotlin_names("ShariahFile"), set())


if __name__ == "__main__":
    unittest.main()
