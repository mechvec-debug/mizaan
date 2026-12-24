"""Fundamental no longer re-downloads every stock's info every day: staggered lifetimes + price-linked fields follow today's close."""
import shutil
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from fakes import FakeClock, FakeProvider  # noqa: E402
import dash_helpers as H  # noqa: E402
from mizan.data import DataManager  # noqa: E402
from mizan.screeners.fundamental.freshen import FRESH_HOURS, MAX_MOVE, PRICE_LINKED, freshen, info_for_today  # noqa: E402

CFG = {"throttle": {"requests_per_minute": 0, "max_retries": 0}}


class TestStagger(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.clock = FakeClock()
        self.p = FakeProvider()
        self.dm = DataManager(self.p, self.d, CFG, clock=self.clock, sleep=lambda s: None)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_each_stock_gets_its_own_stable_lifetime_inside_the_window(self):
        base_i, spread_i = self.dm.cfg["cache_freshness_hours"]["info"], self.dm.cfg["cache_stagger_hours"]["info"]
        ttls = {t: self.dm.effective_ttl_hours("info", t) for t in (f"S{i}" for i in range(500))}
        self.assertTrue(all(base_i <= v <= base_i + spread_i for v in ttls.values()))
        self.assertGreater(len({round(v, 3) for v in ttls.values()}), 400)                  # spread out, not bunched
        self.assertEqual(self.dm.effective_ttl_hours("info", "S7"), self.dm.effective_ttl_hours("info", "S7"))   # stable: same every run
        self.assertEqual(self.dm.effective_ttl_hours("ohlcv", "S7"), self.dm.cfg["cache_freshness_hours"]["ohlcv"])  # prices stay exactly daily

    def test_zero_stagger_is_the_old_behaviour(self):
        self.dm.cfg["cache_stagger_hours"] = {}
        self.assertEqual(self.dm.effective_ttl_hours("info", "TCS"), self.dm.cfg["cache_freshness_hours"]["info"])

    def test_the_daily_load_is_spread_instead_of_all_on_one_day(self):
        """1,228 stocks all fetched on day 0 (the real situation). Count how many come due on each later day, with the recommended lifetimes."""
        self.dm.cfg["cache_freshness_hours"].update(info=120, statements=480)
        stocks = [f"S{i}" for i in range(1228)]
        for kind, horizon in (("info", 60), ("statements", 240)):
            due_day = Counter()
            for t in stocks:
                day, ttl = 0.0, self.dm.effective_ttl_hours(kind, t)
                while day < horizon:
                    day += ttl / 24                                                          # next refresh of this stock
                    if day < horizon:
                        due_day[int(day)] += 1
            counts = [due_day.get(d, 0) for d in range(horizon)]
            total = sum(counts)
            window = [c for c in counts[int(self.dm.effective_ttl_hours(kind, "x") / 24) + 12:]]   # after the first wave
            avg = total / horizon
            self.assertLess(max(counts), 0.4 * len(stocks), f"{kind}: one day would download {max(counts)} of {len(stocks)} stocks")
            self.assertLess(max(window), 3.2 * (sum(window) / len(window)), f"{kind}: refreshes are bunched")

    def test_a_stock_refreshes_only_after_ITS_lifetime(self):
        self.dm.cfg["cache_freshness_hours"]["info"] = 20
        ts = sorted((f"T{i}" for i in range(40)), key=lambda t: self.dm.effective_ttl_hours("info", t))
        short, long_ = ts[0], ts[-1]
        for t in (short, long_):
            self.p.add(t, seed=1) if hasattr(self.p, "add") else None
            self.dm.get_info(t)
        calls = self.p.info_calls
        self.clock.advance(hours=self.dm.effective_ttl_hours("info", short) + 1)
        self.dm.get_info(short); self.dm.get_info(long_)
        self.assertEqual(self.p.info_calls, calls + 1)                                       # only the short-lived one refreshed
        self.assertTrue(self.dm.get_info(long_).from_cache)

    def test_one_stock_can_be_forced_without_touching_the_others(self):
        self.dm.get_info("AAA"); self.dm.get_info("BBB")
        n = self.p.info_calls
        self.dm.get_info("AAA", max_age_hours=0)
        self.assertEqual(self.p.info_calls, n + 1)
        self.clock.advance(hours=1)
        self.assertTrue(self.dm.get_info("BBB").from_cache)
        self.assertEqual(self.p.info_calls, n + 1)

    def test_age_hours(self):
        r = self.dm.get_info("AAA")
        self.clock.advance(hours=7)
        self.assertAlmostEqual(self.dm.age_hours(r.fetched_at), 7.0, places=2)


class TestFreshen(unittest.TestCase):
    INFO = {"currentPrice": 100.0, "marketCap": 5000.0, "trailingPE": 20.0, "forwardPE": 15.0, "pegRatio": 1.5, "trailingPegRatio": 1.6,
            "returnOnEquity": 0.18, "trailingEps": 5.0, "sector": "IT"}

    def test_price_linked_fields_scale_exactly_and_the_rest_is_untouched(self):
        out, how = freshen(self.INFO, 110.0)
        self.assertEqual(how, "scaled")
        for k in PRICE_LINKED:
            self.assertAlmostEqual(out[k], self.INFO[k] * 1.1, places=9, msg=k)
        for k in ("returnOnEquity", "trailingEps", "sector", "currentPrice"):
            self.assertEqual(out[k], self.INFO[k], k)
        self.assertEqual(self.INFO["trailingPE"], 20.0)                                       # the cached copy is never mutated

    def test_pe_equals_price_over_eps_after_scaling(self):
        out, _ = freshen(self.INFO, 90.0)
        self.assertAlmostEqual(out["trailingPE"], 90.0 / self.INFO["trailingEps"], places=9)

    def test_missing_or_non_numeric_fields_are_skipped(self):
        info = {**self.INFO, "trailingPE": None, "pegRatio": "n/a"}
        out, how = freshen(info, 105.0)
        self.assertEqual((how, out["trailingPE"], out["pegRatio"]), ("scaled", None, "n/a"))

    def test_a_split_or_big_move_or_missing_price_is_not_trusted(self):
        self.assertEqual(freshen(self.INFO, 50.0)[1], "moved")                                # 2:1 split looks like -50 %
        self.assertEqual(freshen(self.INFO, 100.0 * (1 + MAX_MOVE) + 1)[1], "moved")
        self.assertEqual(freshen(self.INFO, 100.0 * (1 + MAX_MOVE) - 1)[1], "scaled")         # just inside the limit
        self.assertEqual(freshen({k: v for k, v in self.INFO.items() if k != "currentPrice"}, 100.0)[1], "no_price")
        self.assertEqual(freshen(self.INFO, None)[1], "no_price")
        self.assertEqual(freshen({**self.INFO, "currentPrice": 0}, 100.0)[1], "no_price")


class StubResult:
    def __init__(self, data, fetched_at="t"):
        self.data, self.fetched_at = data, fetched_at


class StubDM:
    def __init__(self, age, fresh_info=None):
        self.age, self.calls, self.fresh_info = age, [], fresh_info

    def age_hours(self, fetched_at):
        return self.age

    def get_info(self, symbol, max_age_hours=None):
        self.calls.append((symbol, max_age_hours))
        return StubResult(self.fresh_info)


class TestInfoForToday(unittest.TestCase):
    INFO = TestFreshen.INFO

    def test_info_fetched_today_is_used_exactly_as_before(self):
        dm = StubDM(age=FRESH_HOURS - 1)
        info, how = info_for_today(dm, "AAA", StubResult(self.INFO), 130.0)                   # even a big move: it is today's data
        self.assertEqual((how, info, dm.calls), ("fresh", self.INFO, []))

    def test_old_info_is_scaled_with_no_download(self):
        dm = StubDM(age=72)
        info, how = info_for_today(dm, "AAA", StubResult(self.INFO), 104.0)
        self.assertEqual((how, dm.calls), ("scaled", []))
        self.assertAlmostEqual(info["marketCap"], 5200.0, places=6)

    def test_old_info_with_a_split_triggers_a_download_of_that_one_stock(self):
        fresh = {"currentPrice": 50.0, "marketCap": 5000.0}
        dm = StubDM(age=72, fresh_info=fresh)
        info, how = info_for_today(dm, "AAA", StubResult(self.INFO), 50.0)
        self.assertEqual((how, info, dm.calls), ("refreshed", fresh, [("AAA", 0)]))


class TestScannerStillMatches(unittest.TestCase):
    def test_a_real_fundamental_run_makes_no_info_download_on_the_next_day(self):
        d = Path(tempfile.mkdtemp())
        try:
            ctx, _, prov = H.make_ctx(d)
            orig = prov.fetch_info

            def with_price(symbol):                                                          # real Yahoo info carries the price it was fetched at
                info = dict(orig(symbol))
                info["currentPrice"] = float(prov.data[symbol]["Close"].iloc[-1])
                return info
            prov.fetch_info = with_price
            ctx.registry.run("fundamental", ctx)
            first = prov.info_calls
            self.assertEqual(first, 5)
            ctx.clock.advance(hours=26)                                                      # the next daily run
            ctx.registry.run("fundamental", ctx)
            self.assertEqual(prov.info_calls, first, "info was downloaded again although it is only a day old")
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
