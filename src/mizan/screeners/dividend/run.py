"""Build & publish dividend_alerts.json using Mizan's existing universe, fundamental, and technical outputs.

Runs on a quarterly cadence (YYYY-QN guard via dividend_run_report.json) so it skips redundant runs
within the same quarter unless --force is supplied.

CLI usage (from repo root):
    python -m mizan.screeners.dividend.run            # skips if current quarter already ran
    python -m mizan.screeners.dividend.run --force    # force immediate run
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from mizan.core.config import load_config
from mizan.core.errors import DataUnavailableError
from mizan.modules.context import RunContext

from .config import DividendConfig
from .scanner import ScanResult, build_record, write_outputs
from .signals import S_FILTERED, sort_key
from ...core.price_gate import DEFAULT_PRICE_CHANGE_THRESHOLD_INR, fingerprint_inputs, should_recalculate



def _quarter_key(dt: datetime) -> str:
    return f"{dt.year}-Q{(dt.month - 1) // 3 + 1}"


def _should_skip_quarterly(report_path: Path, now: datetime) -> tuple[bool, str]:
    """Return (should_skip, reason) by checking the last completed run's calendar quarter."""
    if not report_path.exists():
        return False, "no previous dividend_run_report.json found"
    try:
        prev_report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False, "previous report unreadable"

    cur_q = _quarter_key(now)
    saved_q = prev_report.get("quarter")
    run_at = prev_report.get("run_at")

    if not saved_q and run_at:
        try:
            saved_dt = datetime.fromisoformat(str(run_at))
            if saved_dt.tzinfo is None:
                saved_dt = saved_dt.replace(tzinfo=now.tzinfo)
            saved_q = _quarter_key(saved_dt.astimezone(now.tzinfo))
        except ValueError:
            saved_q = None

    if saved_q == cur_q:
        return True, f"already completed for {cur_q} (last run: {run_at or 'unknown'})"
    return False, f"new quarter {cur_q} (previous: {saved_q or 'none'})"

def _extract_ticker_key(rec: dict) -> str | None:
    for k, v in rec.items():
        if str(k).strip().lower() in ("ticker", "symbol") and v is not None:
            s = str(v).strip()
            if s:
                return s
    return None

def extract_records(payload: Any) -> list[dict]:
    """Handle list JSON, wrapped dict JSON ({records: [...]}), or ticker-keyed dicts."""
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for key in ("records", "items", "results", "data", "rows", "stocks", "alerts"):
            val = payload.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
        if payload and all(isinstance(v, dict) for v in payload.values()):
            out = []
            for sym, rec in payload.items():
                out.append(rec if _extract_ticker_key(rec) else {"ticker": sym, **rec})

            return out
    return []


def extract_tickers(payload: Any) -> list[str]:
    if isinstance(payload, list):
        out = []
        for item in payload:
            if isinstance(item, str) and item.strip():
                out.append(item.strip())
            elif isinstance(item, dict):
                t = _extract_ticker_key(item)

                if t:
                    out.append(str(t).strip())
        return out
    if isinstance(payload, dict):
        for key in ("tickers", "symbols", "stocks", "universe", "items", "records", "data"):
            if key in payload:
                return extract_tickers(payload[key])
    return []


def _load_json(path: Path | None) -> Any:
    if path is None or not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _first_existing(candidates: list[Path]) -> Path | None:
    for p in candidates:
        if p.exists() and p.is_file():
            return p
    return None


def discover_sources(store: Path) -> dict[str, Path | None]:
    """Locate existing Mizan data files without hardcoding a Windows absolute path."""
    div_path = _first_existing([
        store / "results" / "dividend" / "dividend_alerts.json",
        store / "results" / "technical" / "dividend_alerts.json",
        store / "published" / "v1" / "dividend.json",
    ])
    fund_candidates = [
        store / "published" / "v1" / "fundamental.json",
        store / "results" / "fundamental" / "fundamental.json",
        store / "results" / "fundamental" / "fundamental_alerts.json",
        store / "results" / "fundamental" / "results.json",
    ]
    fund_dir = store / "results" / "fundamental"
    if fund_dir.exists():
        fund_candidates.extend(
            sorted(p for p in fund_dir.glob("*.json") if "report" not in p.name.lower())
        )
    tech_path = _first_existing([
        store / "results" / "technical" / "trading_alerts.json",
        store / "published" / "v1" / "technical.json",
    ])
    univ_path = _first_existing([
        store / "published" / "v1" / "universe.json",
    ])
    raw_info_dir = store / "raw" / "info" / "yahoo"
    return {
        "dividend": div_path,
        "fundamental": _first_existing(fund_candidates),
        "technical": tech_path,
        "universe": univ_path,
        "raw_info_dir": raw_info_dir if raw_info_dir.exists() else None,
    }



def _norm_key(ticker: str) -> str:
    return ticker.strip().upper().removesuffix(".NS").removesuffix(".BO")

def _index_records(records: list[dict] | None) -> dict[str, dict]:
    idx: dict[str, dict] = {}
    for rec in records or []:
        t = _extract_ticker_key(rec)
        if not t:
            continue
        ts = str(rec.get("Updated") or rec.get("time_received") or "")
        for key in (t.upper(), _norm_key(t)):
            prev = idx.get(key)
            prev_ts = str((prev or {}).get("Updated") or (prev or {}).get("time_received") or "")
            if prev is None or ts >= prev_ts:
                idx[key] = rec
    return idx



def _resolve_tickers(
    ctx: RunContext,
    fund_records: list[dict],
    tech_records: list[dict],
    univ_path: Path | None,
) -> tuple[list[str], str]:
    svc = getattr(ctx, "universe_service", None)
    if svc is not None:
        try:
            snap = svc.get()
            for attr in ("tickers", "symbols", "stocks", "items", "records"):
                val = getattr(snap, attr, None)
                if val:
                    parsed = extract_tickers(list(val))
                    if parsed:
                        return list(dict.fromkeys(parsed)), f"universe_service ({svc.path.name})"
            p = getattr(svc, "path", None)
            if p is not None and Path(p).exists() and Path(p).suffix.lower() == ".txt":
                lines = [
                    ln.strip()
                    for ln in Path(p).read_text(encoding="utf-8").splitlines()
                    if ln.strip() and not ln.strip().startswith("#")
                ]
                if lines:
                    return list(dict.fromkeys(lines)), f"universe_file ({Path(p).name})"
        except Exception:
            pass

    if univ_path is not None:
        parsed = extract_tickers(_load_json(univ_path))
        if parsed:
            return list(dict.fromkeys(parsed)), str(univ_path)

    combined = extract_tickers(fund_records) + extract_tickers(tech_records)
    return list(dict.fromkeys(combined)), "union_of_fundamental_and_technical"

def _pos_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def _fmt_epoch_date(val: Any) -> str | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        if len(s) >= 10 and s[4] == "-" and s[7] == "-":
            return s[:10]
        try:
            val = float(s)
        except ValueError:
            return None
    try:
        ts = float(val)
        if ts <= 0:
            return None
        if ts > 1e12:
            ts /= 1000.0
        return datetime.fromtimestamp(ts, tz=ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError):
        return None


def _unwrap_yahoo_info(blob: Any) -> dict:
    if not isinstance(blob, dict):
        return {}
    info_hints = {
        "dividendRate", "dividendYield", "trailingAnnualDividendRate",
        "trailingAnnualDividendYield", "fiveYearAvgDividendYield",
        "payoutRatio", "debtToEquity", "lastDividendValue",
        "exDividendDate", "marketCap", "shortName", "longName",
    }
    if any(k in blob for k in info_hints):
        return blob
    for sub in ("info", "data", "payload", "raw", "result"):
        inner = blob.get(sub)
        if isinstance(inner, dict):
            unwrapped = _unwrap_yahoo_info(inner)
            if unwrapped:
                return unwrapped
    return blob


def _load_yahoo_info(raw_info_dir: Path | None, ticker: str) -> dict:
    if raw_info_dir is None or not raw_info_dir.exists():
        return {}
    for stem in (_norm_key(ticker), ticker.strip().upper()):
        p = raw_info_dir / f"{stem}.json"
        if p.exists():
            return _unwrap_yahoo_info(_load_json(p))
    return {}


def _merge_yahoo_info(fund_rec: dict | None, info: dict) -> dict | None:
    """Merge missing dividend/payout/debt fields from cached Yahoo .info JSON into fund_rec.
    Existing values from fundamental/data.json always take priority."""
    if not info:
        return fund_rec

    merged = dict(fund_rec) if fund_rec else {}
    merged["_from_yahoo_info"] = True

    name = info.get("longName") or info.get("shortName")
    if name:
        merged.setdefault("Company", str(name).strip())

    sector = info.get("sector") or info.get("industry")
    if sector:
        merged.setdefault("Sector", str(sector).strip())

    price = _pos_float(info.get("currentPrice")) or _pos_float(info.get("regularMarketPrice"))
    if price is not None:
        merged.setdefault("Current price", price)

    if merged.get("Market Cap") is None:
        mcap = _pos_float(info.get("marketCap"))
        if mcap is not None:
            merged["Market Cap"] = round(mcap / 1e7, 2)

    # TTM / Annual Dividend Per Share (INR) — exact rate avoids percent/decimal guesswork
    t_rate = _pos_float(info.get("trailingAnnualDividendRate"))
    f_rate = _pos_float(info.get("dividendRate"))
    ttm_div = t_rate if t_rate is not None else f_rate

    t_yld = _pos_float(info.get("trailingAnnualDividendYield"))
    d_yld = _pos_float(info.get("dividendYield"))
    last_div_val = _pos_float(info.get("lastDividendValue"))

    if ttm_div is not None:
        merged.setdefault("ttm_div", ttm_div)
    elif any(k in info for k in ("trailingAnnualDividendRate", "dividendRate", "trailingAnnualDividendYield", "dividendYield")):
        if t_yld is None and d_yld is None:
            merged.setdefault("ttm_div", 0.0)

    # Fallback yield (%) only when TTM rate is absent
    if t_yld is not None:
        merged.setdefault("dividend_yield_pct", round(t_yld * 100.0 if t_yld <= 1.0 else t_yld, 4))
    elif d_yld is not None:
        ref_price = _pos_float(merged.get("Current price")) or price
        if last_div_val is not None and ref_price is not None:
            approx_pct = (last_div_val / ref_price) * 100.0
            scaled = d_yld * 100.0 if abs(d_yld * 100.0 - approx_pct) < abs(d_yld - approx_pct) else d_yld
            merged.setdefault("dividend_yield_pct", round(scaled, 4))
        else:
            # Recent yfinance typically stores dividendYield as % (e.g. 4.25), older builds as decimal (0.0425)
            merged.setdefault("dividend_yield_pct", round(d_yld if d_yld >= 0.25 else d_yld * 100.0, 4))
    elif merged.get("ttm_div") == 0.0:
        merged.setdefault("dividend_yield_pct", 0.0)

    avg_5y = _pos_float(info.get("fiveYearAvgDividendYield"))
    if avg_5y is not None:
        merged.setdefault("five_year_avg_yield_pct", round(avg_5y, 2))

    if last_div_val is not None:
        merged.setdefault("last_div_value", round(last_div_val, 2))

    last_div_dt = _fmt_epoch_date(info.get("lastDividendDate"))
    if last_div_dt:
        merged.setdefault("last_div_date", last_div_dt)

    ex_div_dt = _fmt_epoch_date(info.get("exDividendDate"))
    if ex_div_dt:
        merged.setdefault("ex_dividend_date", ex_div_dt)

    # Yahoo stores payoutRatio & earningsGrowth as decimals, debtToEquity as percentage
    raw_pr = info.get("payoutRatio")
    if raw_pr is not None and not isinstance(raw_pr, bool):
        try:
            merged.setdefault("payout_ratio_pct", round(float(raw_pr) * 100.0, 2))
        except (TypeError, ValueError):
            pass

    raw_de = info.get("debtToEquity")
    if raw_de is not None and not isinstance(raw_de, bool):
        try:
            merged.setdefault("debt_to_equity", round(float(raw_de) / 100.0, 4))
        except (TypeError, ValueError):
            pass

    raw_eg = info.get("earningsGrowth")
    if raw_eg is not None and not isinstance(raw_eg, bool):
        try:
            merged.setdefault("earnings_growth_pct", round(float(raw_eg) * 100.0, 2))
        except (TypeError, ValueError):
            pass

    if merged.get("ROE") is None and merged.get("roe") is None:
        raw_roe = info.get("returnOnEquity")
        if raw_roe is not None and not isinstance(raw_roe, bool):
            try:
                merged["ROE"] = round(float(raw_roe) * 100.0, 2)
            except (TypeError, ValueError):
                pass

    raw_fcf = info.get("freeCashflow")
    if raw_fcf is not None and not isinstance(raw_fcf, bool):
        try:
            merged.setdefault("fcf_cr", round(float(raw_fcf) / 1e7, 2))
        except (TypeError, ValueError):
            pass

    if merged.get("PE") is None and info.get("trailingPE") is not None:
        merged["PE"] = info.get("trailingPE")
    if merged.get("EPS current") is None and info.get("trailingEps") is not None:
        merged["EPS current"] = info.get("trailingEps")

    return merged



def build_dividend_scan(
    ctx: RunContext,
    cfg: DividendConfig | None = None,
    use_dm: bool = True,
    price_threshold_inr: float = DEFAULT_PRICE_CHANGE_THRESHOLD_INR,
    force: bool = False,
) -> tuple[ScanResult, dict[str, Any]]:
    
    cfg = cfg or DividendConfig(keep_non_passing_records=True)
    now = datetime.now(ZoneInfo(cfg.timezone))
    sources = discover_sources(Path(ctx.store))

    fund_records = extract_records(_load_json(sources["fundamental"]))
    tech_records = extract_records(_load_json(sources["technical"]))
    prev_records = extract_records(_load_json(sources["dividend"]))
    tickers, univ_source = _resolve_tickers(ctx, fund_records, tech_records, sources["universe"])

    fund_idx = _index_records(fund_records)
    tech_idx = _index_records(tech_records)
    prev_idx = _index_records(prev_records)

    dm = (getattr(ctx, "dm", None) or getattr(ctx, "data_manager", None)) if use_dm else None
    raw_info_dir = sources.get("raw_info_dir")
    yahoo_info_hits = 0


    res = ScanResult()
    reused_unchanged = 0
    recalculated = 0
    for t in tickers:

        try:
            df = None
            data_status = "ok"
            data_issues: list[str] = []

            if dm is not None:
                try:
                    dr = dm.get_ohlcv(t, min_bars=cfg.min_bars, adjusted=False)
                    if dr.status != "partial":
                        df = dr.data
                        data_status = dr.status
                        data_issues = list(dr.issues or [])
                    else:
                        data_issues.append(f"partial_ohlcv:{dr.rows}")
                except DataUnavailableError as exc:
                    data_issues.append(f"ohlcv_unavailable:{exc.reason}")
                except Exception as exc:
                    data_issues.append(f"ohlcv_err:{type(exc).__name__}")

            yahoo_info = _load_yahoo_info(raw_info_dir, t)
            if yahoo_info:
                yahoo_info_hits += 1
            fund_rec = _merge_yahoo_info(
                fund_idx.get(t.upper()) or fund_idx.get(_norm_key(t)),
                yahoo_info,
            )

            tech_rec = tech_idx.get(t.upper()) or tech_idx.get(_norm_key(t))
            prev_rec = prev_idx.get(t.upper()) or prev_idx.get(_norm_key(t))

            new_price = (fund_rec or {}).get("Current price")
            if new_price is None and df is not None and not df.empty and "Close" in df.columns:
                new_price = df["Close"].iloc[-1]

            new_fp = fingerprint_inputs({
                "mcap": (fund_rec or {}).get("Market Cap"),
                "roce": (fund_rec or {}).get("ROCE"),
                "roe": (fund_rec or {}).get("ROE"),
                "pe": (fund_rec or {}).get("PE"),
                "eps": (fund_rec or {}).get("EPS current"),
                "de": (fund_rec or {}).get("debt_to_equity"),
                "payout": (fund_rec or {}).get("payout_ratio_pct"),
                "ttm_div": (fund_rec or {}).get("ttm_div"),
                "div_yield": (fund_rec or {}).get("dividend_yield_pct"),
                "avg_5y": (fund_rec or {}).get("five_year_avg_yield_pct"),
                "last_div": (fund_rec or {}).get("last_div_value"),
                "ex_date": (fund_rec or {}).get("ex_dividend_date"),
                "eg": (fund_rec or {}).get("earnings_growth_pct"),
                "fcf": (fund_rec or {}).get("fcf_cr"),
            })

            if not force and prev_rec is not None:
                prev_d = prev_rec.get("details") or {}
                must_calc, _reason = should_recalculate(
                    prev_price=prev_d.get("price"),
                    new_price=new_price,
                    prev_fingerprint=prev_d.get("input_fingerprint"),
                    new_fingerprint=new_fp,
                    threshold_inr=price_threshold_inr,
                )
                if not must_calc:
                    rec = prev_rec
                    reused_unchanged += 1
                    if cfg.keep_non_passing_records or rec["action"] != S_FILTERED:
                        res.records.append(rec)
                    continue

            rec = build_record(t, df, fund_rec, tech_rec, cfg, now, data_status, data_issues, prev_rec)
            rec["details"]["input_fingerprint"] = new_fp
            recalculated += 1
            if cfg.keep_non_passing_records or rec["action"] != S_FILTERED:
                res.records.append(rec)

        except Exception as exc:
            res.failures[t] = f"engine: {type(exc).__name__}: {exc}"

    res.records.sort(key=sort_key)

    by_state: dict[str, int] = {}
    div_sources: dict[str, int] = {}
    for r in res.records:
        by_state[r["action"]] = by_state.get(r["action"], 0) + 1
        src = r["details"]["div_source"]
        div_sources[src] = div_sources.get(src, 0) + 1

    res.meta = {
        "module": "dividend",
        "cadence": "quarterly",
        "quarter": _quarter_key(now),
        "run_at": now.isoformat(timespec="seconds"),
        "requested": len(tickers),
        "scanned": len(res.records),
        "passed": sum(1 for r in res.records if r["details"]["passed"]),
        "skipped": len(res.skipped),
        "failed": len(res.failures),
        "by_state": by_state,
        "div_source_counts": div_sources,
        "sources": {k: str(v) if v else None for k, v in sources.items()},
        "universe_source": univ_source,
        "dm_available": dm is not None,
        "reused_unchanged": reused_unchanged,
        "recalculated": recalculated,

        "yahoo_info_hits": yahoo_info_hits,

    }

    diagnostics = {
        **res.meta,
        "fundamental_count": len(fund_records),
        "technical_count": len(tech_records),
        "fundamental_sample_keys": sorted(fund_records[0].keys()) if fund_records else [],
        "technical_sample_keys": sorted(tech_records[0].keys()) if tech_records else [],
    }
    return res, diagnostics

def run(ctx=None, **kwargs) -> list[dict]:
    """Module-registry entrypoint for config/modules.yaml (quarterly-guarded)."""
    cfg = load_config()
    ctx = ctx or RunContext.live(cfg)
    div_cfg = DividendConfig(keep_non_passing_records=True)
    now = datetime.now(ZoneInfo(div_cfg.timezone))
    store = Path(ctx.store)
    out_dir = store / "results" / "technical"
    report_path = out_dir / "dividend_run_report.json"
    alerts_path = out_dir / "dividend_alerts.json"
    v1_path = store / "published" / "v1" / "dividend.json"

    force = bool(kwargs.get("force", False))
    if not force:
        skip, reason = _should_skip_quarterly(report_path, now)
        if skip:
            print(f"Skipping dividend scan: {reason}.")
            return extract_records(_load_json(alerts_path))

    res, diag = build_dividend_scan(ctx, div_cfg, use_dm=not args.no_dm, force=args.force)
    alerts_path = out_dir / "dividend_alerts.json"
    v1_path = Path(ctx.store) / "published" / "v1" / "dividend.json"
    if not args.force and res.meta.get("recalculated", 0) == 0 and alerts_path.exists():
        print(
            f"No stock moved > Rs. 2.00 or changed fundamentals "
            f"({res.meta['reused_unchanged']} reused); keeping existing files."
        )
        if not (args.publish_v1 and not v1_path.exists()):
            return
    paths = write_outputs(res, out_dir, extra_meta={"universe_source": diag["universe_source"]})


    # Keep published/v1/dividend.json updated for the Android Mizaan app envelope
    v1_path.parent.mkdir(parents=True, exist_ok=True)
    envelope = {
        "schema": 1,
        "module": "dividend",
        "display_name": "Dividend Quality Screener",
        "as_of": res.meta["run_at"],
        "count": len(res.records),
        "rows": res.records,
    }
    v1_path.write_text(json.dumps(envelope, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return res.records
    


def main() -> None:
    parser = argparse.ArgumentParser(description="Quarterly dividend screener from existing Mizan outputs.")
    parser.add_argument("--out-dir", type=Path, default=None, help="Defaults to <ctx.store>/results/technical")
    parser.add_argument("--publish-v1", action="store_true", help="Also write <ctx.store>/published/v1/dividend.json")
    parser.add_argument("--no-dm", action="store_true", help="Skip DataManager OHLCV reads; use JSON files only")
    parser.add_argument("--force", action="store_true", help="Run even if the current calendar quarter already ran")
    args = parser.parse_args()

    cfg = load_config()
    ctx = RunContext.live(cfg)
    div_cfg = DividendConfig(keep_non_passing_records=True)
    now = datetime.now(ZoneInfo(div_cfg.timezone))
    out_dir = args.out_dir or (Path(ctx.store) / "results" / "dividend")
    report_path = out_dir / "dividend_run_report.json"

    if not args.force:
        skip, reason = _should_skip_quarterly(report_path, now)
        if skip:
            print(f"Skipping dividend scan: {reason}. Use --force to rerun.")
            return

    res, diag = build_dividend_scan(ctx, div_cfg, use_dm=not args.no_dm)
    paths = write_outputs(res, out_dir, extra_meta={"universe_source": diag["universe_source"]})
    print(f"Wrote {len(res.records)} dividend records ({res.meta['quarter']}) -> {paths['alerts']}")
    print(f"Wrote dividend run report -> {paths['report']}")
    print(f"Dividend sources: {res.meta['div_source_counts']}")

    if args.publish_v1:
        v1_path = Path(ctx.store) / "published" / "v1" / "dividend.json"
        v1_path.parent.mkdir(parents=True, exist_ok=True)
        envelope = {
            "schema": 1,
            "module": "dividend",
            "display_name": "Dividend Quality Screener",
            "as_of": res.meta["run_at"],
            "count": len(res.records),
            "rows": res.records,
        }
        v1_path.write_text(json.dumps(envelope, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"Also published -> {v1_path}")



if __name__ == "__main__":
    main()
