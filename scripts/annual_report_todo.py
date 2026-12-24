"""Which annual reports should you fetch by hand?       python scripts/annual_report_todo.py [--top 25] [--all] [--local]

Lists the stocks whose Shariah verdict is UNDETERMINED only because Criteria 1 and/or 6 need the annual report, most interesting first
(actionable Swing Setups and execution-ready Quality Value Rebounds on top). For each: the exact name to save the PDF as, the fiscal
year it must cover, and a page where the report is one click away. Also writes annual_report_todo.csv.
Uses the published data on GitHub (--local: your own data_store/published/v1 instead). Reports for a March year-end usually appear from about August."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mizan.annual_report.todo import build_todo, load_published, write_csv  # noqa: E402
from mizan.core.config import load_config  # noqa: E402
from mizan.core.paths import resolve  # noqa: E402
from mizan.screeners.shariah.evidence import EvidenceStore, LayeredEvidence  # noqa: E402


def main(argv=None, *, root=ROOT, published=None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    root = Path(root)
    top = int(a[a.index("--top") + 1]) if "--top" in a else 25
    try:
        if published is None:
            local = resolve(load_config()["paths"]["store"]) / "published" / "v1" if "--local" in a else None
            published = load_published(local)
    except (RuntimeError, OSError, ValueError) as exc:
        print("COULD NOT LOAD THE DATA:", exc)
        return 1
    ev = LayeredEvidence([EvidenceStore(root / "data" / "evidence")])
    items = build_todo(published["shariah"], published["technical"], published["fundamental"], ev, include_all="--all" in a)
    if not items:
        print("Nothing to do: no stock is waiting only for an annual report (or evidence for all of them is already on file).")
        return 0
    write_csv(items, root / "annual_report_todo.csv")
    print(f"{len(items)} stock(s) are waiting for an annual report; top {min(top, len(items))} shown (all in annual_report_todo.csv)\n")
    for x in items[:top]:
        print(f"{x['rank']:>3}. {x['symbol']:<14} {'; '.join(x['why']) or '-'}\n      needs: {', '.join(c.split(':')[0] for c in x['pending'])}   "
              f"year end: {x['fy_end'] or 'unknown'}\n      save the PDF as: annual_reports_inbox/{x['file_name']}\n      find it: {x['screener_url']}"
              f"{'   (BSE code ' + str(x['bse_code']) + ')' if x['bse_code'] and x['bse_code'] != 'N/A' else ''}")
    print("\nThen:  python scripts/ingest_annual_reports.py --dry-run     (preview)     and without --dry-run to save.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
