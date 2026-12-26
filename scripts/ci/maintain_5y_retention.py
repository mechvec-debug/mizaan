"""Monthly tiered data retention & deduplication guard for Mizan's data_store.

- raw/ohlcv: keeps up to --ohlcv-years (default 10) for technical monthly CHoCH/ADX; deduplicates dates.
- raw/statements: prunes fiscal periods older than --data-years (default 5); deduplicates period dates.
- results/ & published/v1/: trims annual_div_history > 5 years and deduplicates tickers.
- Never touches single-snapshot caches (raw/info, raw/xbrl) or metadata sidecars (*.meta.json).
- Writes files atomically ONLY when content changes.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

ISO_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
DATE_KEYS = ("date", "period", "fiscaldateending", "financial_date", "fiscal_year_end", "as_of")
LIST_WRAPPERS = ("rows", "records", "items", "results", "data", "alerts")


def years_ago(today: date, years: int) -> date:
    try:
        return today.replace(year=today.year - years)
    except ValueError:  # Feb 29 -> Feb 28 on non-leap years
        return today.replace(year=today.year - years, day=28)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".w.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _parse_iso_prefix(val: Any) -> date | None:
    if not isinstance(val, str):
        return None
    m = ISO_DATE_RE.match(val.strip())
    if not m:
        return None
    try:
        return date.fromisoformat(m.group(1))
    except ValueError:
        return None


def _norm_ticker(rec: dict) -> str | None:
    for k, v in rec.items():
        if str(k).strip().lower() in ("ticker", "symbol") and v is not None:
            s = str(v).strip().upper().removesuffix(".NS").removesuffix(".BO")
            if s:
                return s
    return None


def _clean_ohlcv_df(df: pd.DataFrame, date_col: str, cutoff: date) -> tuple[pd.DataFrame, int, int]:
    """Return (cleaned_df, pruned_old_rows, dropped_dupes)."""
    ts = pd.to_datetime(df[date_col], errors="coerce")
    if getattr(ts.dt, "tz", None) is not None:
        ts = ts.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)

    if ts.notna().sum() == 0:
        return df, 0, 0

    work = df.copy()
    work["_day_key"] = ts.dt.strftime("%Y-%m-%d")
    work["_valid_dt"] = ts.dt.date

    mask_old = work["_valid_dt"].notna() & (work["_valid_dt"] < cutoff)
    pruned_old = int(mask_old.sum())
    work = work[~mask_old]

    after_prune_len = len(work)
    work = work.drop_duplicates(subset=["_day_key"], keep="last")
    dropped_dupes = after_prune_len - len(work)

    if pruned_old == 0 and dropped_dupes == 0:
        return df, 0, 0

    work = work.sort_values("_day_key", kind="mergesort")
    work = work.drop(columns=["_day_key", "_valid_dt"])
    return work, pruned_old, dropped_dupes


def _prune_split_table(obj: dict, cutoff: date) -> tuple[dict | None, int, int]:
    """Prune pandas orient='split' table dicts: {'columns': [...], 'index': [...], 'data': [[...], ...]}."""
    cols, idx, data = obj.get("columns"), obj.get("index"), obj.get("data")
    if not (isinstance(cols, list) and isinstance(idx, list) and isinstance(data, list)):
        return obj, 0, 0

    pruned = 0
    deduped = 0
    new_cols, new_idx, new_data = cols, idx, data

    # Fiscal period dates in columns (standard yfinance income_stmt / balance_sheet)
    if any(_parse_iso_prefix(str(c)) is not None for c in cols):
        keep_c: list[int] = []
        seen_c: dict[str, int] = {}
        for i, c in enumerate(cols):
            cd = _parse_iso_prefix(str(c))
            if cd is not None and cd < cutoff:
                pruned += 1
                continue
            if cd is not None:
                ds = cd.isoformat()
                if ds in seen_c:
                    keep_c[seen_c[ds]] = i
                    deduped += 1
                    continue
                seen_c[ds] = len(keep_c)
            keep_c.append(i)
        if len(keep_c) != len(cols):
            new_cols = [cols[i] for i in keep_c]
            new_data = [
                [row[i] for i in keep_c] if isinstance(row, list) and len(row) == len(cols) else row
                for row in new_data
            ]

    # Dates in index (e.g. OHLCV or transposed table)
    if any(_parse_iso_prefix(str(x)) is not None for x in new_idx) and len(new_idx) == len(new_data):
        keep_r: list[int] = []
        seen_r: dict[str, int] = {}
        for i, x in enumerate(new_idx):
            rd = _parse_iso_prefix(str(x))
            if rd is not None and rd < cutoff:
                pruned += 1
                continue
            if rd is not None:
                ds = rd.isoformat()
                if ds in seen_r:
                    keep_r[seen_r[ds]] = i
                    deduped += 1
                    continue
                seen_r[ds] = len(keep_r)
            keep_r.append(i)
        if len(keep_r) != len(new_idx):
            new_idx = [new_idx[i] for i in keep_r]
            new_data = [new_data[i] for i in keep_r]

    if pruned == 0 and deduped == 0:
        return obj, 0, 0
    if not new_cols:
        return None, pruned, deduped
    return {**obj, "columns": new_cols, "index": new_idx, "data": new_data}, pruned, deduped


def process_ohlcv_dir(ohlcv_dir: Path, cutoff: date, dry_run: bool) -> dict[str, int]:
    stats = {"files": 0, "modified": 0, "pruned_rows": 0, "deduped_rows": 0, "skipped_parquet": 0}
    if not ohlcv_dir.exists():
        return stats

    for path in sorted(p for p in ohlcv_dir.rglob("*") if p.is_file()):
        name_l = path.name.lower()
        suf = path.suffix.lower()
        if suf not in (".csv", ".json", ".parquet") or name_l.endswith(".meta.json") or name_l == "meta.json":
            continue
        stats["files"] += 1

        try:
            if suf == ".csv":
                df = pd.read_csv(path)
                if df.empty:
                    continue
                date_col = next(
                    (c for c in df.columns if str(c).strip().lower() in ("date", "datetime", "timestamp")),
                    df.columns[0],
                )
                cleaned, pruned, deduped = _clean_ohlcv_df(df, date_col, cutoff)
                if pruned > 0 or deduped > 0:
                    stats["modified"] += 1
                    stats["pruned_rows"] += pruned
                    stats["deduped_rows"] += deduped
                    if not dry_run:
                        _atomic_write_text(
                            path,
                            cleaned.to_csv(index=False, date_format="%Y-%m-%d", lineterminator="\n"),
                        )
                        meta_path = path.with_suffix(".meta.json")
                        if meta_path.exists():
                            meta = json.loads(meta_path.read_text(encoding="utf-8"))
                            ts_clean = pd.to_datetime(cleaned[date_col], errors="coerce").dropna()
                            if not ts_clean.empty:
                                meta["rows"] = int(len(cleaned))
                                meta["first_date"] = ts_clean.min().strftime("%Y-%m-%d")
                                meta["last_date"] = ts_clean.max().strftime("%Y-%m-%d")
                                _atomic_write_text(meta_path, json.dumps(meta, indent=1, sort_keys=True) + "\n")


            elif suf == ".json":
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, list) and raw and isinstance(raw[0], dict):
                    df = pd.DataFrame(raw)
                    date_col = next(
                        (c for c in df.columns if str(c).strip().lower() in ("date", "datetime", "timestamp")),
                        None,
                    )
                    if not date_col:
                        continue
                    cleaned, pruned, deduped = _clean_ohlcv_df(df, date_col, cutoff)
                    if pruned > 0 or deduped > 0:
                        stats["modified"] += 1
                        stats["pruned_rows"] += pruned
                        stats["deduped_rows"] += deduped
                        if not dry_run:
                            _atomic_write_text(path, json.dumps(cleaned.to_dict(orient="records"), indent=1) + "\n")
                elif isinstance(raw, dict) and {"columns", "index", "data"} <= raw.keys():
                    cleaned_d, pruned, deduped = _prune_split_table(raw, cutoff)
                    if pruned > 0 or deduped > 0:
                        stats["modified"] += 1
                        stats["pruned_rows"] += pruned
                        stats["deduped_rows"] += deduped
                        if not dry_run:
                            _atomic_write_text(path, json.dumps(cleaned_d, indent=1) + "\n")

            elif suf == ".parquet":
                try:
                    df = pd.read_parquet(path)
                except ImportError:
                    stats["skipped_parquet"] += 1
                    continue
                if df.empty:
                    continue
                has_dt_index = df.index.dtype.kind == "M"
                idx_name = df.index.name or "Date"
                df_reset = df.reset_index() if has_dt_index else df
                date_col = next(
                    (c for c in df_reset.columns if str(c).strip().lower() in ("date", "datetime", "timestamp", str(idx_name).lower())),
                    df_reset.columns[0],
                )
                cleaned, pruned, deduped = _clean_ohlcv_df(df_reset, date_col, cutoff)
                if pruned > 0 or deduped > 0:
                    stats["modified"] += 1
                    stats["pruned_rows"] += pruned
                    stats["deduped_rows"] += deduped
                    if not dry_run:
                        if has_dt_index:
                            cleaned = cleaned.set_index(date_col)
                        tmp = path.with_suffix(".parquet.tmp")
                        cleaned.to_parquet(tmp)
                        os.replace(tmp, path)
        except Exception as exc:
            print(f"[warn] skipped {path}: {type(exc).__name__}: {exc}")

    return stats


def _prune_json_periods(obj: Any, cutoff: date) -> tuple[Any, int, int]:
    """Recursively remove ISO-date keys, split-table columns/rows, or list records older than cutoff."""
    pruned = 0
    deduped = 0
    if isinstance(obj, dict):
        if {"columns", "index", "data"} <= obj.keys():
            return _prune_split_table(obj, cutoff)

        new_d: dict[str, Any] = {}
        for k, v in obj.items():
            kd = _parse_iso_prefix(k)
            if kd is not None and kd < cutoff:
                pruned += 1
                continue
            nv, p2, d2 = _prune_json_periods(v, cutoff)
            new_d[k] = nv
            pruned += p2
            deduped += d2
        return new_d, pruned, deduped

    if isinstance(obj, list):
        kept = []
        seen_dates: dict[str, int] = {}
        for item in obj:
            if isinstance(item, dict):
                item_dt = None
                for k, v in item.items():
                    if str(k).strip().lower() in DATE_KEYS:
                        item_dt = _parse_iso_prefix(v)
                        if item_dt is not None:
                            break
                if item_dt is not None and item_dt < cutoff:
                    pruned += 1
                    continue
                n_item, p2, d2 = _prune_json_periods(item, cutoff)
                pruned += p2
                deduped += d2
                if item_dt is not None:
                    ds = item_dt.isoformat()
                    if ds in seen_dates:
                        kept[seen_dates[ds]] = n_item
                        deduped += 1
                        continue
                    seen_dates[ds] = len(kept)
                kept.append(n_item)
            else:
                kept.append(item)
        return kept, pruned, deduped

    return obj, 0, 0


def process_statements_dir(stmt_dir: Path, cutoff: date, dry_run: bool) -> dict[str, int]:
    stats = {"files": 0, "modified": 0, "pruned_periods": 0, "deduped_periods": 0}
    if not stmt_dir.exists():
        return stats
    for path in sorted(stmt_dir.rglob("*.json")):
        if path.name.lower().endswith(".meta.json"):
            continue
        stats["files"] += 1
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            cleaned, pruned, deduped = _prune_json_periods(raw, cutoff)
            if pruned > 0 or deduped > 0:
                stats["modified"] += 1
                stats["pruned_periods"] += pruned
                stats["deduped_periods"] += deduped
                if not dry_run:
                    _atomic_write_text(path, json.dumps(cleaned, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
        except Exception as exc:
            print(f"[warn] skipped {path}: {type(exc).__name__}: {exc}")
    return stats


def _dedupe_ticker_records(records: list[dict], min_div_year: int) -> tuple[list[dict], int, int]:
    deduped = 0
    pruned_div_years = 0
    by_ticker: dict[str, dict] = {}
    passthrough: list[dict] = []

    for rec in records:
        if not isinstance(rec, dict):
            continue
        details = rec.get("details")
        if isinstance(details, dict) and isinstance(details.get("annual_div_history"), dict):
            hist = details["annual_div_history"]
            new_hist = {
                str(y): v for y, v in hist.items()
                if (int(y) if str(y).isdigit() else min_div_year) >= min_div_year
            }
            if len(new_hist) < len(hist):
                pruned_div_years += len(hist) - len(new_hist)
                details["annual_div_history"] = new_hist

        tk = _norm_ticker(rec)
        if not tk:
            passthrough.append(rec)
            continue
        ts = str(rec.get("Updated") or rec.get("time_received") or rec.get("evaluated_at") or "")
        prev = by_ticker.get(tk)
        if prev is None:
            by_ticker[tk] = rec
        else:
            deduped += 1
            prev_ts = str(prev.get("Updated") or prev.get("time_received") or prev.get("evaluated_at") or "")
            if ts >= prev_ts:
                by_ticker[tk] = rec

    return list(by_ticker.values()) + passthrough, deduped, pruned_div_years


def process_result_jsons(store: Path, today: date, data_years: int, dry_run: bool) -> dict[str, int]:
    # Keeps up to `data_years` completed calendar years plus current YTD (e.g. Jan 2027 keeps 2022..2027)
    min_div_year = today.year - data_years
    stats = {"files": 0, "modified": 0, "deduped_tickers": 0, "pruned_div_years": 0}
    skip_names = {"manifest.json", "status.json", "universe.json", "annual_report.json", "price_gate_state.json"}

    targets: list[Path] = []
    for sub in (store / "results", store / "published" / "v1"):
        if sub.exists():
            targets.extend(
                p for p in sorted(sub.rglob("*.json"))
                if p.name.lower() not in skip_names and "report" not in p.name.lower()
            )

    for path in targets:
        stats["files"] += 1
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            changed = False
            if isinstance(raw, list):
                cleaned, dd, py = _dedupe_ticker_records(raw, min_div_year)
                if dd > 0 or py > 0:
                    raw = cleaned
                    stats["deduped_tickers"] += dd
                    stats["pruned_div_years"] += py
                    changed = True
            elif isinstance(raw, dict):
                for key in LIST_WRAPPERS:
                    val = raw.get(key)
                    if isinstance(val, list):
                        cleaned, dd, py = _dedupe_ticker_records(val, min_div_year)
                        if dd > 0 or py > 0:
                            raw[key] = cleaned
                            if "count" in raw and isinstance(raw["count"], int):
                                raw["count"] = len(cleaned)
                            stats["deduped_tickers"] += dd
                            stats["pruned_div_years"] += py
                            changed = True
                        break
            if changed:
                stats["modified"] += 1
                if not dry_run:
                    _atomic_write_text(path, json.dumps(raw, ensure_ascii=False, indent=1) + "\n")
        except Exception as exc:
            print(f"[warn] skipped {path}: {type(exc).__name__}: {exc}")

    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Tiered 10Y OHLCV / 5Y fundamental & dividend retention cleanup.")
    parser.add_argument("--store", type=Path, default=Path("data_store"))
    parser.add_argument("--ohlcv-years", type=int, default=10, help="Retention window in years for raw/ohlcv")
    parser.add_argument("--data-years", type=int, default=5, help="Retention window in years for statements & dividend history")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--summary-file", type=Path, default=None)
    args = parser.parse_args()

    today = date.today()
    ohlcv_cutoff = years_ago(today, args.ohlcv_years)
    data_cutoff = years_ago(today, args.data_years)

    ohlcv = process_ohlcv_dir(args.store / "raw" / "ohlcv", ohlcv_cutoff, args.dry_run)
    stmts = process_statements_dir(args.store / "raw" / "statements", data_cutoff, args.dry_run)
    results = process_result_jsons(args.store, today, args.data_years, args.dry_run)

    lines = [
        f"### Tiered Data Retention & Deduplication ({'DRY RUN' if args.dry_run else 'APPLIED'})",
        f"- Run date: `{today.isoformat()}` | OHLCV cutoff ({args.ohlcv_years}Y): `{ohlcv_cutoff.isoformat()}` | Data cutoff ({args.data_years}Y): `{data_cutoff.isoformat()}`",
        f"- **OHLCV** (`raw/ohlcv`): {ohlcv['files']} scanned, {ohlcv['modified']} modified, "
        f"{ohlcv['pruned_rows']} rows >{args.ohlcv_years}Y pruned, {ohlcv['deduped_rows']} duplicate dates removed"
        + (f" ({ohlcv['skipped_parquet']} parquet skipped — pyarrow missing)" if ohlcv["skipped_parquet"] else ""),
        f"- **Statements** (`raw/statements`): {stmts['files']} scanned, {stmts['modified']} modified, "
        f"{stmts['pruned_periods']} periods >{args.data_years}Y pruned, {stmts['deduped_periods']} duplicate periods removed",
        f"- **Results & Published JSON**: {results['files']} scanned, {results['modified']} modified, "
        f"{results['deduped_tickers']} duplicate tickers removed, {results['pruned_div_years']} dividend years >{args.data_years}Y pruned",
    ]
    report = "\n".join(lines) + "\n"
    print(report)
    if args.summary_file:
        args.summary_file.write_text(report, encoding="utf-8")


if __name__ == "__main__":
    main()
