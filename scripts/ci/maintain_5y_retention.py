"""Monthly data retention & deduplication guard for Mizan's data_store.

- Prunes OHLCV bars, statement periods, and annual dividend history strictly older than 5 years.
- Deduplicates OHLCV rows by date (keep="last") and JSON ticker arrays by normalized ticker.
- Writes files atomically ONLY when content actually changes (no spurious git diffs).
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


def five_years_ago(today: date) -> date:
    try:
        return today.replace(year=today.year - 5)
    except ValueError:  # Feb 29 -> Feb 28 on non-leap years
        return today.replace(year=today.year - 5, day=28)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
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
    day_key = ts.dt.strftime("%Y-%m-%d")

    work = df.copy()
    work["_day_key"] = day_key
    work["_valid_dt"] = ts.dt.date

    before_len = len(work)
    # Keep rows without parseable date untouched only if none exist; otherwise drop strictly < cutoff
    mask_old = work["_valid_dt"].notna() & (work["_valid_dt"] < cutoff)
    pruned_old = int(mask_old.sum())
    work = work[~mask_old]

    after_prune_len = len(work)
    work = work.drop_duplicates(subset=["_day_key"], keep="last")
    dropped_dupes = after_prune_len - len(work)

    if "_day_key" in work.columns:
        work = work.sort_values("_day_key", kind="mergesort")
    work = work.drop(columns=["_day_key", "_valid_dt"])
    if len(work) == before_len and pruned_old == 0 and dropped_dupes == 0:
        return df, 0, 0
    return work, pruned_old, dropped_dupes


def process_ohlcv_dir(ohlcv_dir: Path, cutoff: date, dry_run: bool) -> dict[str, int]:
    stats = {"files": 0, "modified": 0, "pruned_rows": 0, "deduped_rows": 0, "skipped_parquet": 0}
    if not ohlcv_dir.exists():
        return stats

    for path in sorted(p for p in ohlcv_dir.rglob("*") if p.is_file()):
        suf = path.suffix.lower()
        if suf not in (".csv", ".json", ".parquet"):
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
                        _atomic_write_text(path, cleaned.to_csv(index=False))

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

            elif suf == ".parquet":
                try:
                    df = pd.read_parquet(path)
                except ImportError:
                    stats["skipped_parquet"] += 1
                    continue
                if df.empty:
                    continue
                idx_name = df.index.name or "Date"
                df_reset = df.reset_index() if df.index.dtype.kind == "M" else df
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
                        if df.index.dtype.kind == "M":
                            cleaned = cleaned.set_index(date_col)
                        tmp = path.with_suffix(".parquet.tmp")
                        cleaned.to_parquet(tmp)
                        os.replace(tmp, path)
        except Exception as exc:
            print(f"[warn] skipped {path}: {type(exc).__name__}: {exc}")

    return stats


def _prune_json_periods(obj: Any, cutoff: date) -> tuple[Any, int, int]:
    """Recursively remove ISO-date keys or list records strictly older than cutoff."""
    pruned = 0
    deduped = 0
    if isinstance(obj, dict):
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
        stats["files"] += 1
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            cleaned, pruned, deduped = _prune_json_periods(raw, cutoff)
            if pruned > 0 or deduped > 0:
                stats["modified"] += 1
                stats["pruned_periods"] += pruned
                stats["deduped_periods"] += deduped
                if not dry_run:
                    _atomic_write_text(path, json.dumps(cleaned, ensure_ascii=False, indent=1) + "\n")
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
        # Trim annual_div_history to max 5 calendar years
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


def process_result_jsons(store: Path, today: date, dry_run: bool) -> dict[str, int]:
    min_div_year = today.year - 4  # 5 calendar years inclusive (e.g. 2022..2026)
    stats = {"files": 0, "modified": 0, "deduped_tickers": 0, "pruned_div_years": 0}
    skip_names = {"manifest.json", "status.json", "universe.json", "annual_report.json"}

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
    parser = argparse.ArgumentParser(description="5-year data retention & deduplication maintenance.")
    parser.add_argument("--store", type=Path, default=Path("data_store"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--summary-file", type=Path, default=None)
    args = parser.parse_args()

    today = date.today()
    cutoff = five_years_ago(today)

    ohlcv = process_ohlcv_dir(args.store / "raw" / "ohlcv", cutoff, args.dry_run)
    stmts = process_statements_dir(args.store / "raw" / "statements", cutoff, args.dry_run)
    results = process_result_jsons(args.store, today, args.dry_run)

    lines = [
        f"### 5-Year Data Retention & Deduplication ({'DRY RUN' if args.dry_run else 'APPLIED'})",
        f"- Run date: `{today.isoformat()}` | Hard cutoff (5Y): `{cutoff.isoformat()}`",
        f"- **OHLCV** (`raw/ohlcv`): {ohlcv['files']} scanned, {ohlcv['modified']} modified, "
        f"{ohlcv['pruned_rows']} old rows pruned, {ohlcv['deduped_rows']} duplicate dates removed"
        + (f" ({ohlcv['skipped_parquet']} parquet skipped — pyarrow missing)" if ohlcv["skipped_parquet"] else ""),
        f"- **Statements** (`raw/statements`): {stmts['files']} scanned, {stmts['modified']} modified, "
        f"{stmts['pruned_periods']} old periods pruned, {stmts['deduped_periods']} duplicate periods removed",
        f"- **Results & Published JSON**: {results['files']} scanned, {results['modified']} modified, "
        f"{results['deduped_tickers']} duplicate tickers removed, {results['pruned_div_years']} dividend years >5Y pruned",
    ]
    report = "\n".join(lines) + "\n"
    print(report)
    if args.summary_file:
        args.summary_file.write_text(report, encoding="utf-8")


if __name__ == "__main__":
    main()
