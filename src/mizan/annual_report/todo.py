"""Which annual reports are worth fetching by hand, most valuable first.

A stock is 'one document away' when Shariah says UNDETERMINED and the only open criteria are 1 (core business) and 6 (non-compliant
investments): those two need facts that exist only in the annual report. Stocks that already look interesting in the other two screeners
(an actionable Swing Setup, an execution-ready Quality Value Rebound) come first, so your manual effort goes where it matters."""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from urllib.parse import quote

DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
NEEDED_C1 = "haram_business_revenue"                                    # Criterion 1
NEEDED_C6 = ("non_compliant_investments", "total_investments")            # Criterion 6: either one settles it
GITHUB_DEFAULT = "mechvec-debug/mizaan"


def _crit_no(name: str) -> str | None:
    m = re.search(r"(\d+)", name or "")
    return m.group(1) if m else None


def build_todo(shariah_rows, technical_rows=(), fundamental_rows=(), evidence=None, include_all: bool = False) -> list[dict]:
    tech = {r["ticker"]: r for r in technical_rows}
    fund = {r["Ticker"]: r for r in fundamental_rows}
    out = []
    for r in shariah_rows:
        if r.get("verdict") != "UNDETERMINED":
            continue
        pending = [u.get("criterion", "") for u in r.get("undetermined", [])]
        if not include_all and not {_crit_no(p) for p in pending} <= {"1", "6"}:
            continue                                                      # something else is missing too (e.g. no statements): a report alone will not settle it
        sym = r["ticker"]
        fy = next((v for v in (r.get("fiscal_year_end"), r.get("financial_date")) if isinstance(v, str) and DATE.match(v)), None)
        if evidence is not None and fy and (lambda used: NEEDED_C1 in used and any(f in used for f in NEEDED_C6))(evidence.for_fy(sym, fy)[0]):
            continue                                                      # evidence for that year is already on file
        why, score = [], 0
        t = tech.get(sym)
        if t:
            g = (t.get("details") or {}).get("grade")
            if g in ("A", "B"):
                score += 3
                why.append(f"Swing setup grade {g}: {t.get('action', '')}")
            elif g == "C":
                score += 1
                why.append("Swing setup on watch (C)")
        f = fund.get(sym)
        if f:
            st = f.get("Status", "")
            if "PASS" in st:
                score += 2
                why.append("Quality Value Rebound: execution ready")
            elif "WATCH" in st:
                score += 1
                why.append("Quality Value Rebound: watchlist")
        out.append({"symbol": sym, "score": score, "why": why, "pending": pending, "fy_end": fy, "bse_code": r.get("bse_code"),
                    "file_name": f"{sym}__{fy}.pdf" if fy else f"{sym}.pdf", "screener_url": f"https://www.screener.in/company/{quote(sym)}/",
                    "market_cap_cr": r.get("market_cap_cr")})
    out.sort(key=lambda x: (-x["score"], x["symbol"]))
    for i, x in enumerate(out, 1):
        x["rank"] = i
    return out


def load_published(local_dir=None, repo: str = GITHUB_DEFAULT, get=None) -> dict:
    """{'shariah': rows, 'technical': rows, 'fundamental': rows} from local published files if present, else from GitHub (public repo)."""
    out = {}
    for name in ("shariah", "technical", "fundamental"):
        f = Path(local_dir) / f"{name}.json" if local_dir else None
        if f and f.exists():
            text = f.read_text(encoding="utf-8")
        else:
            if get is None:
                import requests
                get = requests.get
            res = get(f"https://raw.githubusercontent.com/{repo}/data/published/v1/{name}.json", timeout=60)
            if res.status_code != 200:
                raise RuntimeError(f"could not download {name}.json from GitHub (HTTP {res.status_code}); is the repo public and the data branch present?")
            text = res.text
        out[name] = json.loads(text)["rows"]
    return out


def write_csv(items: list[dict], path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["rank", "symbol", "why", "pending_criteria", "fiscal_year_end", "save_pdf_as", "bse_code", "where_to_find_the_report"])
        for x in items:
            w.writerow([x["rank"], x["symbol"], " | ".join(x["why"]) or "-", "; ".join(x["pending"]), x["fy_end"] or "", x["file_name"], x["bse_code"] or "", x["screener_url"]])
