"""Diagnose why BSE look-ups return nothing.   python scripts/bse_diagnose.py [SYMBOL ...]     (default TCS INFY RELIANCE)
Shows the raw BSE announcement listing for each symbol, every attachment in it, and why each was or was not accepted as the XBRL filing,
so "0 candidates" becomes an answer instead of a guess. Read-only: nothing is published or saved."""
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mizan.core.errors import ProviderError  # noqa: E402
from mizan.data.providers.bse import BseXbrlProvider, xml_from_bytes  # noqa: E402
from mizan.screeners.shariah.mapper import BseMapper  # noqa: E402
from mizan.screeners.shariah.xbrl import parse_xbrl_facts  # noqa: E402

symbols = sys.argv[1:] or ["TCS", "INFY", "RELIANCE"]
mapper, bse, today = BseMapper(), BseXbrlProvider(parse_xbrl_facts), datetime.now()
for sym in symbols:
    code = mapper.resolve(sym)
    print(f"\n=== {sym}  (BSE code {code or 'NOT MAPPED - run: python scripts/build_bse_map.py --download'})")
    if not code:
        continue
    try:
        rows = bse._candidates(code, today, accept=lambda a, s, h: True)       # every announcement with an attachment, unfiltered
    except ProviderError as exc:
        print(f"  BSE REQUEST FAILED: {type(exc).__name__}: {exc}")
        continue
    if not rows:
        print("  0 announcements with an attachment in the last 365 days (BSE may be blocking this network - try another network)")
        continue
    pdfs = [r for r in rows if r["attachment"].lower().endswith(".pdf") and "ANNUAL REPORT" in r["subject"] + r.get("headline", "")]
    print(f"  {len(rows)} announcement(s) with an attachment; annual-report PDFs among them: {len(pdfs)}")
    found_xml = False
    for r in rows[:15]:
        is_x = bse._is_xbrl(r["attachment"], r["subject"], r.get("headline", ""))
        print(f"    {r['news_date']:<22} {r['attachment']:<28} {'XML/XBRL candidate' if is_x else 'other'}  subj={r['subject'][:50]!r}")
        if is_x and not found_xml:
            raw = bse.download(r["attachment"])
            xml = xml_from_bytes(raw) if raw else None
            if xml is None:
                print("        -> could not download / unzip this attachment")
                continue
            try:
                facts = parse_xbrl_facts(xml)
                print(f"        -> parsed: fy_end={facts['fy_end']} annual={facts['annual']} facts={len(facts['facts'])} scale={facts['scale']}")
            except Exception as exc:
                print(f"        -> parser raised {type(exc).__name__}: {exc}")
            found_xml = True
    if not found_xml:
        print("  -> no XML/XBRL attachment on BSE for this stock" + (" - its annual-report PDF will be used instead" if pdfs else " and no annual-report PDF either"))
