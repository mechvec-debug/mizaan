"""Annual-report intake that runs on GitHub, so it works from a phone or a laptop with no Python on your side.

    python -m mizan.annual_report.intake --mode preview|save [--reports "SYMBOL YEAR-END LINK; ..."] [--store DIR] [--summary-file F]

PDFs come from two places: files you uploaded to the `data` branch folder annual_reports_inbox/, and links you typed into the workflow form.
* preview: the AI reads them and the figures WITH their quotes are shown; nothing is saved or deleted.
* save:    the evidence is saved to the data store, and every PDF of the stocks processed (old and new ones) is deleted from the inbox.
Failures keep their PDF so you can fix the name or file and run again."""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from ..core.errors import ConfigError
from .config import AnnualReportConfig
from .identify import load_names
from .inbox import parse_name
from .ingest import run_ingest

SPEC_SEP = re.compile(r"[;\n]+")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
MAX_BYTES = 120 * 1024 * 1024


def parse_reports(text: str) -> tuple[list[tuple[str, str | None, str]], list[str]]:
    """'FINCABLES 2026-03-31 https://a.pdf; HINDZINC https://b.pdf' -> ([(symbol, year_end|None, url), ...], [problems])."""
    specs, problems = [], []
    for part in SPEC_SEP.split(text or ""):
        part = part.strip()
        if not part:
            continue
        t = part.split()
        if len(t) == 2 and t[1].lower().startswith("http"):
            specs.append((t[0].upper(), None, t[1]))
        elif len(t) == 3 and DATE.match(t[1]) and t[2].lower().startswith("http"):
            specs.append((t[0].upper(), t[1], t[2]))
        else:
            problems.append(f"could not read '{part[:70]}' - write: SYMBOL YEAR-END LINK   e.g. FINCABLES 2026-03-31 https://example.com/report.pdf")
    return specs, problems


def download_pdf(url: str, dest: Path, get=None) -> None:
    if get is None:
        import requests
        get = requests.get
    res = get(url, headers={"User-Agent": UA, "Accept": "application/pdf,*/*"}, timeout=120)
    if res.status_code != 200:
        raise RuntimeError(f"HTTP {res.status_code}" + (" - the site refuses downloads from GitHub's servers; upload the PDF instead" if res.status_code in (401, 403) else ""))
    data = res.content
    if not data.startswith(b"%PDF"):
        raise RuntimeError("the link did not return a PDF (a web page or a login screen?) - upload the file instead")
    if len(data) > MAX_BYTES:
        raise RuntimeError("the file is larger than 120 MB")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)


def fetch_reports(specs, folder: Path, get=None) -> tuple[list[str], dict]:
    saved, errors = [], {}
    for sym, fy, url in specs:
        name = f"{sym}__{fy}.pdf" if fy else f"{sym}.pdf"
        try:
            download_pdf(url, Path(folder) / name, get)
            saved.append(name)
        except Exception as exc:                                       # one bad link must not stop the others
            errors[sym] = f"{type(exc).__name__}: {exc}" if not isinstance(exc, RuntimeError) else str(exc)
    return saved, errors


def cleanup(folder: Path, symbols, aliases: dict | None = None) -> list[str]:
    """Delete every PDF (old and new) of the given symbols from the inbox. Other files are never touched."""
    gone = []
    wanted = {s.upper() for s in symbols}
    aliases = aliases or {}
    if Path(folder).is_dir():
        for p in sorted(Path(folder).iterdir()):
            if p.is_file() and p.suffix.lower() == ".pdf" and (aliases.get(p.name) or parse_name(p)[0]) in wanted:
                p.unlink()
                gone.append(p.name)
    return gone


def summary_markdown(res: dict, mode: str, fetched, fetch_errors, spec_problems, deleted) -> str:
    out = [f"## Annual reports intake - **{mode.upper()}**", ""]
    if not res["found"] and not fetch_errors and not spec_problems:
        out += ["No PDFs found in `annual_reports_inbox/`. Upload them to the **data** branch in that folder, or paste links in the workflow form.", ""]
    for p in spec_problems:
        out.append(f"- :warning: {p}")
    for s, why in fetch_errors.items():
        out.append(f"- :warning: **{s}**: download failed - {why}")
    for n in fetched:
        out.append(f"- downloaded `{n}`")
    for fname, (sym, why) in res.get("identified", {}).items():
        out.append(f"- `{fname}` identified as **{sym}** ({why}) - check this is the right company")
    why_not = dict(res.get("unidentified", []))
    for s in res["unknown"]:
        hint = next((w for n, w in why_not.items() if n.upper().startswith(s)), "")
        out.append(f"- :warning: `{s}` is not in your stock list and could not be matched from its title pages" + (f" ({hint})" if hint else "")
                   + "; the file was left in the inbox - rename it SYMBOL.pdf and run again")
    for s in res["already_done"]:
        out.append(f"- `{s}`: this exact file was already analysed")
    for r in res["results"]:
        out += ["", f"### {r['symbol']} - fiscal year end {r['fy_end'] or 'UNKNOWN'} ({r['status']})", "", f"Pages shown to the AI: {', '.join(map(str, r.get('pages', []))) or 'n/a'}", "", "| Figure | INR crore | Quote from the report |", "|---|---|---|"]
        for f, v in r["fields"].items():
            q = " ".join(v["evidence"].replace("|", "/").split())[:320]
            flag = "".join(f" :warning: CHECK: {c}." for c in v.get("cautions", []))
            out.append(f"| {f} | {v['value_cr']:,.2f} | {q}{flag} |")
        for f, why in r["rejected"].items():
            out.append(f"| {f} | **not written** | {str(why).replace('|', '/')[:200]} |")
    for s, why in res["failed"].items():
        out.append(f"- :x: **{s}** failed: {why} (the PDF was kept; fix it and run again)")
    if res["stopped"] not in (None, "completed"):
        out.append(f"- stopped early: {res['stopped']} (run again later; finished stocks are not repeated)")
    out.append("")
    if mode == "preview":
        out.append("**Nothing was saved or deleted.** If every quote supports its number, run this workflow again with **mode = save** (add the same links again if you used links).")
    else:
        out.append(f"**Saved.** Deleted from the inbox: {', '.join(deleted) if deleted else 'nothing'}. Shariah was refreshed by the next step; pull to refresh in the app.")
    return "\n".join(out) + "\n"


def main(argv=None, *, llm=None, root=None, cfg_all=None, universe=None, get=None, now=None) -> int:
    ap = argparse.ArgumentParser(prog="mizan.annual_report.intake")
    ap.add_argument("--mode", choices=["preview", "save"], default="preview")
    ap.add_argument("--reports", default="")
    ap.add_argument("--store")
    ap.add_argument("--summary-file")
    a = ap.parse_args(argv)
    from ..core.config import load_config
    from ..core.paths import project_root, resolve
    root = Path(root) if root else project_root()
    cfg_all = cfg_all if cfg_all is not None else load_config()
    cfg = AnnualReportConfig.from_config(cfg_all)
    store = Path(a.store) if a.store else resolve(cfg_all["paths"]["store"])
    inbox = store / "annual_reports_inbox"
    empty = {"found": [], "unknown": [], "already_done": [], "results": [], "failed": {}, "stopped": None}

    def finish(text: str, code: int) -> int:
        print(text)
        if a.summary_file:
            Path(a.summary_file).write_text(text, encoding="utf-8")
        return code

    specs, spec_problems = parse_reports(a.reports)
    fetched, fetch_errors = fetch_reports(specs, inbox, get) if specs else ([], {})
    try:
        cfg.require_limits()
        if llm is None:
            from .llm import GeminiClient
            llm = GeminiClient(model=cfg.model)
    except (ConfigError, ValueError) as exc:
        return finish(f"## Annual reports intake\n\n:x: **NOT RUNNING:** {exc}\n", 2)
    if universe is None:
        from ..universe import UniverseService
        universe = UniverseService().get().tickers
    from ..screeners.shariah.mapper import BseMapper
    res = run_ingest(inbox=inbox, evidence_dir=store / "state" / "shariah_evidence", state_dir=store / "state" / "annual_inbox", llm=llm, cfg=cfg,
                     universe=universe, mapper=BseMapper(root / "data" / "universe" / "nse_bse_map.csv"), dry_run=a.mode == "preview", now=now, names=load_names(root / "data" / "universe" / "nse_bse_map.csv"))
    deleted = cleanup(inbox, {r["symbol"] for r in res["results"]} | set(res["already_done"]), res.get("aliases")) if a.mode == "save" else []
    text = summary_markdown(res if res["found"] or res["results"] else {**empty, **res}, a.mode, fetched, fetch_errors, spec_problems, deleted)
    return finish(text, 1 if (res["failed"] or fetch_errors or spec_problems) else 0)


if __name__ == "__main__":
    sys.exit(main())
