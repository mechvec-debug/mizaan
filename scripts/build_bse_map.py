"""Build data/universe/nse_bse_map.csv - the NSE symbol -> BSE scrip code map (matched by ISIN) - and report how much of YOUR universe it covers.

    python scripts/build_bse_map.py --download                      fetch both exchange lists automatically
    python scripts/build_bse_map.py NSE_EQUITY_L.csv BSE_LIST.csv   use files you downloaded yourself (the manual fallback)

Without this file only 10 stocks (a seed copied from the original code) can be looked up on BSE, so annual reports and XBRL are
unavailable for everything else. Commit the generated CSV so the GitHub runs see it. Run it on your own PC (exchanges often refuse cloud IPs)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mizan.screeners.shariah.mapper import BseMapper, build_map, build_map_from_rows, download_lists, write_map  # noqa: E402
from mizan.universe import UniverseService  # noqa: E402

OUT = ROOT / "data" / "universe" / "nse_bse_map.csv"
MANUAL = ("Manual fallback: download the NSE equity list (EQUITY_L.csv, 'Securities available for trading' on nseindia.com) and the BSE "
          "list of scrips (Equity, Active, as CSV, on bseindia.com), then run:  python scripts/build_bse_map.py NSE_EQUITY_L.csv BSE_LIST.csv")


def main(argv) -> int:
    try:
        if argv == ["--download"]:
            rows, rep = build_map_from_rows(*download_lists())
        elif len(argv) == 2 and not argv[0].startswith("-"):
            rows, rep = build_map(argv[0], argv[1])
        else:
            print(__doc__)
            return 2
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"COULD NOT BUILD THE MAP: {exc}\n{MANUAL}")
        return 1
    write_map(rows, OUT)
    mapper = BseMapper(OUT)
    tickers = UniverseService().get().tickers
    unmapped = [t for t in tickers if mapper.resolve(t) is None]
    (OUT.parent / "nse_bse_unmapped.txt").write_text("\n".join(unmapped) + ("\n" if unmapped else ""), encoding="utf-8")
    print(f"map written: {OUT}  ({rep['mapped']} of {rep['nse_rows']} NSE rows matched by ISIN)")
    print(f"YOUR UNIVERSE: {len(tickers) - len(unmapped)} of {len(tickers)} stocks now have a BSE code; {len(unmapped)} do not "
          f"(listed in data/universe/nse_bse_unmapped.txt: {', '.join(unmapped[:15])}{' ...' if len(unmapped) > 15 else ''})")
    if rep["seed_conflicts"]:
        print("NOTE: the ISIN match disagrees with the old seed code for:", rep["seed_conflicts"], "- the ISIN match is used")
    print("Next: git add data/universe/nse_bse_map.csv && git commit -m 'BSE code map' && git push")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
