"""dividend Quality Screener: shared universe -> cached DataManager + fundamental/technical records -> JSON.
No separate NSE CSV fetch and zero duplicate Yahoo Finance calls. One ticker's failure never stops the others."""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from ...core.errors import DataUnavailableError
from .config import DividendConfig
from .engine import run_engine
from .filters import evaluate_filters
from .signals import (
    S_FILTERED,
    grade as make_grade,
    payout_status,
    post_tax_metrics,
    quality_score,
    sort_key,
    state_text,
)

ORIGINAL_COLUMNS = [
    "ticker",
    "action",
    "market_cap_cr",
    "ttm_yield_pct",
    "median_yield_pct",
    "post_tax_yield_pct",
    "payout_ratio_pct",
    "debt_to_equity",
    "roce_pct",
    "quality_score",
    "time_received",
]


@dataclass
class ScanResult:
    records: list = field(default_factory=list)
    skipped: dict = field(default_factory=dict)
    failures: dict = field(default_factory=dict)
    meta: dict = field(default_factory=dict)


def _num(x, ndigits: int = 2):
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), ndigits)


def _norm_key(ticker: str) -> str:
    return ticker.strip().upper().removesuffix(".NS").removesuffix(".BO")


def _extract_ticker_key(rec: dict) -> str | None:
    for k, v in rec.items():
        if str(k).strip().lower() in ("ticker", "symbol") and v is not None:
            s = str(v).strip()
            if s:
                return s
    return None


def _index_records(records: list[dict] | None) -> dict[str, dict]:
    indexed: dict[str, dict] = {}
    for rec in records or []:
        t = _extract_ticker_key(rec)
        if not t:
            continue
        ts = str(rec.get("Updated") or rec.get("time_received") or "")
        for key in (t.upper(), _norm_key(t)):
            prev = indexed.get(key)
            prev_ts = str((prev or {}).get("Updated") or (prev or {}).get("time_received") or "")
            if prev is None or ts >= prev_ts:
                indexed[key] = rec
    return indexed


def _lookup_by_ticker(index: dict[str, dict], ticker: str) -> dict | None:
    up = ticker.strip().upper()
    return index.get(up) or index.get(_norm_key(up))


def build_record(
    ticker: str,
    df: pd.DataFrame | None,
    fund_rec: dict | None,
    tech_rec: dict | None,
    cfg: DividendConfig,
    now: datetime,
    data_status: str,
    data_issues: list,
    prev: dict | None,
) -> dict:
    s = run_engine(ticker, df, fund_rec, tech_rec, cfg)
    passed, fail_reasons = evaluate_filters(s, cfg)
    score = quality_score(s)
    state = state_text(passed, s)

    stale = data_status == "stale"
    if s.last_bar:
        last_dt = datetime.strptime(s.last_bar, "%Y-%m-%d").date()
        stale = stale or (now.date() - last_dt).days > cfg.stale_bar_days

    g, reason = make_grade(passed, score, stale, s.is_special_spike)
    tax = post_tax_metrics(s.ttm_yield_pct, cfg)

    today = now.strftime("%Y-%m-%d")
    prev_d = (prev or {}).get("details", {})
    changed = prev is None or prev.get("action") != state
    state_since = today if changed else prev_d.get("state_since", today)

    rec = {
        "ticker": ticker,
        "action": state,
        "market_cap_cr": _num(s.market_cap_cr, 0),
        "ttm_yield_pct": _num(s.ttm_yield_pct, 2),
        "median_yield_pct": _num(s.median_yield_pct, 2),
        "post_tax_yield_pct": tax["post_tax_yield_pct"],
        "payout_ratio_pct": _num(s.payout_ratio_pct, 1),
        "debt_to_equity": _num(s.debt_to_equity, 2),
        "roce_pct": _num(s.roce_pct, 1),
        "quality_score": score,
        "time_received": now.strftime("%Y-%m-%d %H:%M:%S"),
    }
    rec["details"] = {
        "company": s.company,
        "industry": s.industry,
        "passed": passed,
        "fail_reasons": fail_reasons,
        "grade": g,
        "reason": reason,
        "price": _num(s.price, 2),
        "ttm_div": _num(s.ttm_div, 2),
        "median_div": _num(s.median_div, 2),
        "payout_status": payout_status(s.payout_ratio_pct),
        "roe_pct": _num(s.roe_pct, 1),
        "earnings_growth_pct": _num(s.earnings_growth_pct, 1),
        "fcf_cr": _num(s.fcf_cr, 0),
        "pe": _num(s.pe, 1),
        "drawdown_52w_pct": _num(s.drawdown_52w_pct, 1),
        "div_years_paid": s.div_years_paid,
        "div_history_years": s.div_history_years,
        "special_spike": s.is_special_spike,
        "div_source": s.div_source,
        "annual_div_history": s.annual_div_history,
        "five_year_avg_yield_pct": _num(s.five_year_avg_yield_pct, 2),
        "last_div_value": _num(s.last_div_value, 2),
        "last_div_date": s.last_div_date,
        "ex_dividend_date": s.ex_dividend_date,
        "est_gross_div_inr": tax["est_gross_div_inr"],
        "est_net_div_inr": tax["est_net_div_inr"],
        "tds_applicable": tax["tds_applicable"],
        "est_tds_inr": tax["est_tds_inr"],
        "fund_grade": s.fund_grade,
        "fund_score": _num(s.fund_score, 1),
        "technical": s.technical_context,
        "changed_today": bool(changed),
        "prev_action": (prev or {}).get("action"),
        "state_since": state_since,
        "last_bar": s.last_bar,
        "bars": s.bars,
        "data_status": "stale" if stale else data_status,
        "data_issues": data_issues,
    }
    return rec


def scan_universe(
    tickers,
    dm,
    cfg: DividendConfig,
    fundamental_records: list[dict] | None = None,
    technical_records: list[dict] | None = None,
    now: datetime | None = None,
    previous: list[dict] | None = None,
) -> ScanResult:
    ticker_list = list(tickers)
    now = (now or datetime.now(ZoneInfo(cfg.timezone))).astimezone(ZoneInfo(cfg.timezone))
    prev_idx = _index_records(previous)
    fund_idx = _index_records(fundamental_records)
    tech_idx = _index_records(technical_records)
    res = ScanResult()

    for t in ticker_list:
        try:
            dr = dm.get_ohlcv(t, min_bars=cfg.min_bars, adjusted=False)
            if dr.status == "partial":
                res.skipped[t] = f"only {dr.rows} daily bars (< {cfg.min_bars})"
                continue
            rec = build_record(
                t,
                dr.data,
                _lookup_by_ticker(fund_idx, t),
                _lookup_by_ticker(tech_idx, t),
                cfg,
                now,
                dr.status,
                dr.issues,
                _lookup_by_ticker(prev_idx, t),
            )
            if cfg.keep_non_passing_records or rec["action"] != S_FILTERED:
                res.records.append(rec)
        except DataUnavailableError as exc:
            res.failures[t] = f"data: {exc.reason}"
        except Exception as exc:
            res.failures[t] = f"engine: {type(exc).__name__}: {exc}"

    res.records.sort(key=sort_key)

    by_state: dict[str, int] = {}
    div_sources: dict[str, int] = {}
    for r in res.records:
        by_state[r["action"]] = by_state.get(r["action"], 0) + 1
        src = r["details"]["div_source"]
        div_sources[src] = div_sources.get(src, 0) + 1

    grades = {
        g or "none": sum(1 for r in res.records if r["details"]["grade"] == g)
        for g in ("A", "B", "C", "")
    }
    res.meta = {
        "module": "dividend",
        "run_at": now.isoformat(timespec="seconds"),
        "requested": len(ticker_list),
        "scanned": len(res.records),
        "passed": sum(1 for r in res.records if r["details"]["passed"]),
        "skipped": len(res.skipped),
        "failed": len(res.failures),
        "by_state": by_state,
        "by_grade": grades,
        "div_source_counts": div_sources,
        "min_bars": cfg.min_bars,
    }
    return res


def write_outputs(res: ScanResult, out_dir: str | Path, extra_meta: dict | None = None) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    alerts = out / "dividend_alerts.json"
    alerts.write_text(json.dumps(res.records, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    report = out / "dividend_run_report.json"   # avoids overwriting technical's run_report.json
    report.write_text(
        json.dumps(
            {**res.meta, **(extra_meta or {}), "skipped_detail": res.skipped, "failed_detail": res.failures},
            ensure_ascii=False,
            indent=1,
        )
        + "\n",
        encoding="utf-8",
    )
    return {"alerts": str(alerts), "report": str(report)}

