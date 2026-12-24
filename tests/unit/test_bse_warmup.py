"""BSE answers 403 to requests without browser cookies: the adapter visits the home page once and retries; tools stay tidy."""
import ast
import importlib.util
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import dash_helpers as H  # noqa: E402
from mizan.core.errors import PermanentProviderError  # noqa: E402
from mizan.data.providers.bse import BseXbrlProvider  # noqa: E402
from mizan.screeners.shariah.xbrl import parse_xbrl_facts  # noqa: E402

TODAY = datetime(2026, 11, 28)


class Resp:
    def __init__(self, status=200, js=None, text=""):
        self.status_code, self._js, self.text, self.content = status, js, text, text.encode()

    def json(self):
        if self._js is None:
            raise ValueError("no json")
        return self._js


class CookieSite:
    """A fake BSE: refuses (403) until the home page has been visited, like the real one without cookies."""
    def __init__(self, ever=True):
        self.visited, self.calls, self.ever = False, [], ever

    def get(self, url, headers=None, timeout=None, params=None):
        self.calls.append("HOME" if url.rstrip("/").endswith("bseindia.com") else "API")
        if url.rstrip("/").endswith("bseindia.com"):
            self.visited = self.ever
            return Resp(200, text="<html></html>")
        if not self.visited:
            return Resp(403, text="Forbidden")
        return Resp(js={"Table": [{"ATTACHMENTNAME": "a.xml", "NEWSSUB": "Results XBRL"}] if params["pageno"] == 1 else []})


class TestWarmUp(unittest.TestCase):
    def test_a_403_is_retried_once_after_visiting_the_home_page(self):
        site = CookieSite()
        p = BseXbrlProvider(parse_xbrl_facts, session=site)
        self.assertEqual(len(p._candidates("532540", TODAY)), 1)
        self.assertEqual(site.calls[:3], ["API", "HOME", "API"])

    def test_the_home_page_is_visited_only_once_per_session(self):
        site = CookieSite()
        p = BseXbrlProvider(parse_xbrl_facts, session=site)
        p._candidates("532540", TODAY)
        p._candidates("500209", TODAY)
        self.assertEqual(site.calls.count("HOME"), 1)

    def test_a_site_that_keeps_refusing_still_ends_in_a_clear_error(self):
        site = CookieSite(ever=False)
        p = BseXbrlProvider(parse_xbrl_facts, session=site)
        with self.assertRaises(PermanentProviderError) as cm:
            p._candidates("532540", TODAY)
        self.assertIn("refused", str(cm.exception))
        self.assertEqual(site.calls, ["API", "HOME", "API"])


class TestTools(unittest.TestCase):
    def test_probe_script_is_valid_python(self):
        ast.parse((H.ROOT / "scripts" / "bse_probe.py").read_text(encoding="utf-8"))

    def test_doctor_treats_your_own_edits_as_expected(self):
        spec = importlib.util.spec_from_file_location("doctor", H.ROOT / "scripts" / "doctor.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        edited, other = mod.split_editable(["README.md", "data/universe/test_universe.txt", "src/mizan/core/auth.py"])
        self.assertEqual((edited, other), (["README.md", "data/universe/test_universe.txt"], ["src/mizan/core/auth.py"]))


if __name__ == "__main__":
    unittest.main()
