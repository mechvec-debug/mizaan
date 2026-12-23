from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from .config import DividendConfig

# Map canonical names used here -> candidate keys in your existing fundamental_records.
# Edit ONLY this dict once you align with screeners/fundamental/.
FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "company": ("Company", "company", "company_name", "name", "short_name", "shortName"),
    "industry": ("Sector", "industry", "sector", "nse_industry"),
    "price": ("Current price", "price", "current_price", "currentPrice", "close", "ltp", "last_price", "lastPrice"),
    "market_cap": ("Market Cap", "market_cap_cr", "mcap_cr", "market_cap", "marketCap"),
    "debt_to_equity": ("Debt/Equity", "Debt to Equity", "debt_to_equity", "de_ratio", "d_e", "debtToEquity"),
    "roce": ("ROCE", "roce_pct", "roce"),
    "roe": ("ROE", "roe_pct", "roe", "return_on_equity", "returnOnEquity"),
    "payout_ratio": ("Payout Ratio", "payout_ratio_pct", "payout_ratio", "payoutRatio"),
    "earnings_growth": ("Profit growth", "earnings_growth_pct", "profit_growth_yoy", "earnings_growth", "earningsGrowth"),
    "sales_growth": ("Sales growth", "sales_growth_pct", "sales_growth"),
    "fcf": ("FCF", "fcf_cr", "free_cash_flow_cr", "fcf", "free_cash_flow", "freeCashflow"),
    "pe": ("PE", "pe", "trailing_pe", "pe_ratio", "trailingPE"),
    "eps": ("EPS current", "eps", "trailing_eps", "trailingEps"),
    "drawdown_52w": ("Drawdown %", "drawdown_52w_pct", "drawdown_pct"),
    "div_yield": ("Dividend Yield", "dividend_yield_pct", "ttm_yield_pct", "dividend_yield", "dividendYield"),
    "ttm_div": ("TTM Div", "ttm_div", "dividend_rate", "dividendRate", "annual_dividend"),
    "median_div": ("median_5y_div", "median_div"),
    "div_years_paid": ("div_years_paid_5y", "div_years_paid"),
    "annual_div_history": ("annual_div_history", "div_history"),
    "five_year_avg_yield_pct": ("five_year_avg_yield_pct", "fiveYearAvgDividendYield"),
    "last_div_value": ("last_div_value", "lastDividendValue"),
    "last_div_date": ("last_div_date", "lastDividendDate"),
    "ex_dividend_date": ("ex_dividend_date", "exDividendDate"),

    "fund_grade": ("Status", "grade", "rating"),
    "fund_score": ("Tech Score", "score", "fundamental_score"),
}



@dataclass
class DividendSnapshot:
    ticker: str
    company: str
    industry: str
    price: float | None
    last_bar: str | None
    bars: int
    drawdown_52w_pct: float | None
    market_cap_cr: float | None
    ttm_div: float | None
    ttm_yield_pct: float | None
    median_div: float | None
    median_yield_pct: float | None
    div_years_paid: int
    div_history_years: int
    annual_div_history: dict[int, float]
    is_special_spike: bool
    div_source: str                        # "ohlcv_dividends" | "fundamental_record" | "missing"
    debt_to_equity: float | None
    roce_pct: float | None
    roe_pct: float | None
    payout_ratio_pct: float | None
    earnings_growth_pct: float | None
    fcf_cr: float | None
    pe: float | None
    fund_grade: str | None
    fund_score: float | None
    five_year_avg_yield_pct: float | None = None
    last_div_value: float | None = None
    last_div_date: str | None = None
    ex_dividend_date: str | None = None

    technical_context: dict[str, Any] = field(default_factory=dict)


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, str):
        cleaned = (
            val.replace("₹", "")
            .replace(",", "")
            .replace("%", "")
            .replace("Cr.", "")
            .replace("Cr", "")
            .strip()
        )
        if not cleaned or cleaned.lower() in ("none", "nan", "n/a", "-", "null"):
            return None
        val = cleaned
    try:
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except (TypeError, ValueError):
        return None


def _lookup(record: dict | None, canonical_key: str) -> Any:
    if not record:
        return None
    containers = [record]
    for sub in ("details", "fundamentals", "metrics"):
        if isinstance(record.get(sub), dict):
            containers.append(record[sub])
    for alias in FIELD_ALIASES.get(canonical_key, ()):
        for box in containers:
            if alias in box and box[alias] is not None:
                return box[alias]
    return None


def _col(df: pd.DataFrame, target: str) -> pd.Series | None:
    target_l = target.lower()
    for c in df.columns:
        matched = (
            any(str(part).strip().lower() == target_l for part in c)
            if isinstance(c, tuple)
            else str(c).strip().lower() == target_l
        )
        if matched:
            col = df[c]
            return col.iloc[:, 0] if isinstance(col, pd.DataFrame) else col
    return None



def _extract_dividends_from_ohlcv(
    df: pd.DataFrame,
    price: float | None,
    cfg: DividendConfig,
) -> tuple[float | None, float | None, int, int, dict[int, float], bool] | None:
    div_col = _col(df, "Dividends")
    if div_col is None or div_col.empty:
        return None

    s = pd.to_numeric(div_col, errors="coerce").dropna()
    if s.empty:
        return None

    # Normalize index to tz-naive dates to avoid timezone comparison mismatches
    idx = pd.to_datetime(s.index)
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_localize(None)
    s.index = idx

    end_dt = s.index.max()
    start_dt = s.index.min()
    span_years = max(1, min(5, int(round((end_dt - start_dt).days / 365.25))))

    ttm_div = float(s[s.index >= (end_dt - pd.Timedelta(days=365))].sum())
    s_5y = s[s.index >= (end_dt - pd.DateOffset(years=5))]
    yearly = s_5y.groupby(s_5y.index.year).sum()

    history = {int(k): round(float(v), 2) for k, v in yearly.items() if float(v) > 0}
    years_paid = len(history)

    # Median over calendar years with observed cash payouts (capped at last 5Y)
    median_div = float(yearly[yearly > 0].median()) if years_paid > 0 else 0.0
    is_spike = bool(
        span_years >= cfg.min_history_years_for_spike
        and median_div > 0
        and ttm_div > cfg.special_spike_multiplier * median_div
    )
    return ttm_div, median_div, years_paid, span_years, history, is_spike


def _scale_money_to_cr(val: float | None, unit: str) -> float | None:
    if val is None:
        return None
    return val / 1e7 if unit == "inr" else val


def _scale_pct(val: float | None, as_decimal: bool) -> float | None:
    if val is None:
        return None
    return val * 100.0 if as_decimal else val


def run_engine(
    ticker: str,
    df: pd.DataFrame | None,
    fund_rec: dict | None,
    tech_rec: dict | None,
    cfg: DividendConfig,
) -> DividendSnapshot:
    # 1. Price & 52W drawdown from cached OHLCV (unadjusted Close)
    price: float | None = None
    last_bar: str | None = None
    bars = 0
    drawdown_52w: float | None = None

    if df is not None and not df.empty:
        bars = len(df)
        last_bar = str(pd.to_datetime(df.index[-1]).date())
        close_s = pd.to_numeric(_col(df, "Close"), errors="coerce").dropna()
        if not close_s.empty:
            price = float(close_s.iloc[-1])
        high_s = pd.to_numeric(_col(df, "High"), errors="coerce").dropna()
        if price is not None and not high_s.empty:
            high_52w = float(high_s.tail(252).max())
            if high_52w > 0:
                drawdown_52w = (price - high_52w) / high_52w * 100.0

    # Fallback price from fundamental record if OHLCV was not provided
    if price is None:
        price = _to_float(_lookup(fund_rec, "price"))
    if drawdown_52w is None:
        drawdown_52w = _to_float(_lookup(fund_rec, "drawdown_52w"))

    # 2. Fundamentals from existing screener output (zero Yahoo calls)
    clean_t = ticker.replace(".NS", "").replace(".BO", "")
    company = str(_lookup(fund_rec, "company") or clean_t)
    industry = str(_lookup(fund_rec, "industry") or "Other")

    mcap_cr = _scale_money_to_cr(_to_float(_lookup(fund_rec, "market_cap")), cfg.mcap_unit)
    fcf_cr = _scale_money_to_cr(_to_float(_lookup(fund_rec, "fcf")), cfg.fcf_unit)

    raw_de = _to_float(_lookup(fund_rec, "debt_to_equity"))
    de_ratio = (raw_de / 100.0 if cfg.debt_equity_is_percent else raw_de) if raw_de is not None else None

    roce_pct = _scale_pct(_to_float(_lookup(fund_rec, "roce")), cfg.ratio_pct_as_decimal)
    roe_pct = _scale_pct(_to_float(_lookup(fund_rec, "roe")), cfg.ratio_pct_as_decimal)
    payout_pct = _scale_pct(_to_float(_lookup(fund_rec, "payout_ratio")), cfg.ratio_pct_as_decimal)
    eg_pct = _scale_pct(_to_float(_lookup(fund_rec, "earnings_growth")), cfg.ratio_pct_as_decimal)
    pe = _to_float(_lookup(fund_rec, "pe"))
    eps = _to_float(_lookup(fund_rec, "eps"))

    fund_grade = _lookup(fund_rec, "fund_grade")
    fund_score = _to_float(_lookup(fund_rec, "fund_score"))
    five_year_avg_yield_pct = _to_float(_lookup(fund_rec, "five_year_avg_yield_pct"))
    last_div_value = _to_float(_lookup(fund_rec, "last_div_value"))
    last_div_date = _lookup(fund_rec, "last_div_date")
    ex_dividend_date = _lookup(fund_rec, "ex_dividend_date")


    # 3. dividend metrics: prefer cached OHLCV "Dividends" column, fallback to fundamental_records
    ttm_div: float | None = None
    median_div: float | None = None
    years_paid = 0
    history_years = 0
    annual_history: dict[int, float] = {}
    is_spike = False
    div_source = "missing"

    ohlcv_div = _extract_dividends_from_ohlcv(df, price, cfg) if df is not None else None
    if ohlcv_div is not None:
        ttm_div, median_div, years_paid, history_years, annual_history, is_spike = ohlcv_div
        div_source = "ohlcv_dividends"
    else:
        raw_hist = _lookup(fund_rec, "annual_div_history")
        if isinstance(raw_hist, dict) and raw_hist:
            annual_history = {int(k): round(float(v), 2) for k, v in raw_hist.items() if _to_float(v) and float(v) > 0}
            years_paid = len(annual_history)
            history_years = years_paid
        ttm_div = _to_float(_lookup(fund_rec, "ttm_div"))
        median_div = _to_float(_lookup(fund_rec, "median_div"))
        if median_div is None and annual_history:
            s_vals = pd.Series(list(annual_history.values()))
            median_div = float(s_vals.median())
        if (
            ttm_div is not None
            and median_div is not None
            and median_div > 0
            and history_years >= cfg.min_history_years_for_spike
        ):
            is_spike = ttm_div > cfg.special_spike_multiplier * median_div
        if (
            ttm_div is not None
            or _to_float(_lookup(fund_rec, "div_yield")) is not None
            or five_year_avg_yield_pct is not None
            or last_div_value is not None
        ):
            div_source = "yahoo_info_cache" if (fund_rec and fund_rec.get("_from_yahoo_info")) else "fundamental_record"


    # Compute yields using unadjusted Close
    ttm_yield_pct: float | None = None
    if ttm_div is not None and price and price > 0:
        ttm_yield_pct = (ttm_div / price) * 100.0
    else:
        raw_y = _to_float(_lookup(fund_rec, "div_yield"))
        if raw_y is not None:
            ttm_yield_pct = _scale_pct(raw_y, cfg.ratio_pct_as_decimal)

    median_yield_pct: float | None = (
        (median_div / price) * 100.0 if (median_div is not None and median_div > 0 and price and price > 0) else None
    )
    if median_yield_pct is None and five_year_avg_yield_pct is not None and five_year_avg_yield_pct > 0:
        median_yield_pct = five_year_avg_yield_pct
        if median_div is None and price and price > 0:
            median_div = price * (five_year_avg_yield_pct / 100.0)
    if (
        not is_spike
        and div_source != "ohlcv_dividends"
        and ttm_yield_pct is not None
        and median_yield_pct is not None
        and median_yield_pct > 0
    ):
        is_spike = ttm_yield_pct > cfg.special_spike_multiplier * median_yield_pct


    # Derive payout ratio from TTM dividend / EPS only if fundamental record lacked it
    if payout_pct is None and ttm_div is not None and ttm_div > 0 and eps is not None and eps > 0:
        payout_pct = (ttm_div / eps) * 100.0

    # 4. Technical context reused directly from screeners/technical/ output
    tech_ctx: dict[str, Any] = {}
    if tech_rec:
        td = tech_rec.get("details", {})
        tech_ctx = {
            "action": tech_rec.get("action"),
            "aligned": tech_rec.get("aligned"),
            "plan": tech_rec.get("plan"),
            "entry": tech_rec.get("entry"),
            "sl": tech_rec.get("sl"),
            "tp1": tech_rec.get("tp1"),
            "grade": td.get("grade"),
            "notify_price": td.get("notify_price"),
            "weekly_bias": td.get("weekly_bias"),
            "monthly_bias": td.get("monthly_bias"),
            "rr_at_close": td.get("rr_at_close"),
            "extras": td.get("extras", {}),
        }

    return DividendSnapshot(
        ticker=ticker,
        company=company,
        industry=industry,
        price=price,
        last_bar=last_bar,
        bars=bars,
        drawdown_52w_pct=drawdown_52w,
        market_cap_cr=mcap_cr,
        ttm_div=ttm_div,
        ttm_yield_pct=ttm_yield_pct,
        median_div=median_div,
        median_yield_pct=median_yield_pct,
        div_years_paid=years_paid,
        div_history_years=history_years,
        annual_div_history=annual_history,
        is_special_spike=is_spike,
        div_source=div_source,
        debt_to_equity=de_ratio,
        roce_pct=roce_pct,
        roe_pct=roe_pct,
        payout_ratio_pct=payout_pct,
        earnings_growth_pct=eg_pct,
        fcf_cr=fcf_cr,
        pe=pe,
        fund_grade=fund_grade,
        fund_score=fund_score,
        five_year_avg_yield_pct=five_year_avg_yield_pct,
        last_div_value=last_div_value,
        last_div_date=last_div_date,
        ex_dividend_date=ex_dividend_date,
        technical_context=tech_ctx,
    )
