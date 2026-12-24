"""Turn annual-report PDFs you downloaded into Shariah evidence.        python scripts/ingest_annual_reports.py [--dry-run] [--only TCS,INFY]

1. Put the PDFs in  annual_reports_inbox/  named  SYMBOL.pdf  or  SYMBOL__2026-03-31.pdf  (symbol, then '__', then the fiscal year end).
2. Run this. For each PDF it reads the most relevant note pages, asks the AI for three figures WITH their quotes, and saves them to
   data/evidence/SYMBOL.json. Nothing it cannot find is guessed (not found = not written).
3. READ the printed quotes. When they look right:  git add data/evidence && git commit -m "evidence" && git push
--dry-run shows the same output but saves nothing. Needs GEMINI_API_KEY in .env and the two annual_report limits in config/app.yaml."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mizan.annual_report.config import AnnualReportConfig  # noqa: E402
from mizan.annual_report.identify import load_names  # noqa: E402
from mizan.annual_report.ingest import run_ingest  # noqa: E402
from mizan.core.config import load_config  # noqa: E402
from mizan.core.errors import ConfigError  # noqa: E402
from mizan.screeners.shariah.mapper import BseMapper  # noqa: E402


def main(argv=None, *, llm=None, root=ROOT, cfg_all=None, universe=None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    root = Path(root)
    dry = "--dry-run" in a
    only = set(a[a.index("--only") + 1].upper().split(",")) if "--only" in a else None
    cfg_all = cfg_all if cfg_all is not None else load_config()
    cfg = AnnualReportConfig.from_config(cfg_all)
    inbox = root / "annual_reports_inbox"
    inbox.mkdir(exist_ok=True)
    try:
        cfg.require_limits()
        if llm is None:
            from mizan.annual_report.llm import GeminiClient
            llm = GeminiClient(model=cfg.model)
    except (ConfigError, ValueError) as exc:
        print("NOT RUNNING:", exc)
        return 2
    if universe is None:
        from mizan.universe import UniverseService
        universe = UniverseService().get().tickers
    res = run_ingest(inbox=inbox, evidence_dir=root / "data" / "evidence", state_dir=root / "annual_reports_ingest_state", llm=llm, cfg=cfg,
                     universe=universe, mapper=BseMapper(root / "data" / "universe" / "nse_bse_map.csv"), only=only, dry_run=dry,
                     names=load_names(root / "data" / "universe" / "nse_bse_map.csv"))
    if not res["found"]:
        print(f"No PDFs found in {inbox}\nName them SYMBOL.pdf or SYMBOL__2026-03-31.pdf, put them there and run this again.")
        return 0
    for fname, (sym, why) in res["identified"].items():
        print(f"IDENTIFIED {fname} as {sym} ({why}) - check this is the right company")
    for s in res["unknown"]:
        print(f"SKIPPED {s}: not in your stock list (check the file name is the NSE symbol)")
    for s in res["already_done"]:
        print(f"SKIPPED {s}: this exact file was already analysed (a revised PDF is picked up automatically)")
    for r in res["results"]:
        print(f"\n=== {r['symbol']}   fiscal year end: {r['fy_end'] or 'UNKNOWN'}   ({r['status']})")
        print(f"  pages shown to the AI: {', '.join(map(str, r['pages'])) or 'n/a'}")
        for f, v in r["fields"].items():
            print(f"  {f}: INR {v['value_cr']:,.2f} crore\n      quote: {' '.join(v['evidence'].split())[:220]}")
            for c in v["cautions"]:
                print(f"      CHECK: {c}")
        for f, why in r["rejected"].items():
            print(f"  {f}: NOT written - {why}")
    for s, why in res["failed"].items():
        print(f"FAILED {s}: {why}")
    if res["stopped"] not in (None, "completed"):
        print(f"\nStopped early: {res['stopped']} (run again later; finished stocks are not repeated)")
    wrote = any(r["fields"] for r in res["results"])
    if dry:
        print("\nDRY RUN: nothing was saved.")
    elif wrote:
        print("\nSaved to data/evidence/. Check the quotes above, then:\n  git add data/evidence\n  git commit -m \"Annual-report evidence\"\n  git push")
    return 0 if not res["failed"] else 1


if __name__ == "__main__":
    sys.exit(main())
