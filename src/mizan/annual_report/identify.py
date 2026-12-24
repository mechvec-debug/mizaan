"""Which company is this annual report? Read it from the report's own title pages, so a PDF saved on a phone as 'Annual-Report-2025-26.pdf'
needs no renaming. The printed company name is matched against the names in your stock list (data/universe/nse_bse_map.csv).
It REFUSES when unsure: a wrong guess would attach one company's figures to another."""
from __future__ import annotations

import csv
import io
import re
from pathlib import Path

DROP = {"LIMITED", "LTD", "PRIVATE", "PVT", "THE"}
MIN_NAME_LEN = 6            # very short names ("ITC", "ABB") are too easy to hit by accident
EARLY = 4000                # a company's own name appears this early (cover page / title block) ...
OFTEN = 3                   # ... or repeats this often on the first pages


def norm(text: str) -> str:
    t = re.sub(r"[^A-Z0-9]+", " ", (text or "").upper().replace("&", " AND "))
    return " ".join(w for w in t.split() if w not in DROP)


def load_names(map_csv) -> dict[str, str]:
    p = Path(map_csv)
    if not p.exists():
        return {}
    out = {}
    for row in csv.DictReader(io.StringIO(p.read_text(encoding="utf-8-sig"))):
        if row.get("symbol") and row.get("name"):
            out[row["symbol"].strip().upper()] = row["name"].strip()
    return out


def first_pages(content: bytes, n: int = 4) -> list[str]:
    from pypdf import PdfReader
    r = PdfReader(io.BytesIO(content))
    return [(r.pages[i].extract_text() or "") for i in range(min(n, len(r.pages)))]


class Identifier:
    def __init__(self, names: dict[str, str], universe):
        uni = set(universe)
        index = {sym: norm(name) for sym, name in names.items() if sym in uni}
        self.index = {s: n for s, n in index.items() if len(n) >= MIN_NAME_LEN}

    def identify(self, pages: list[str]) -> tuple[str | None, str]:
        text = f" {norm(' '.join(pages))} "
        hits = []
        for sym, nm in self.index.items():
            needle = f" {nm} "
            pos = text.find(needle)
            if pos >= 0:
                hits.append((pos, -len(nm), sym, nm, text.count(needle)))
        if not hits:
            return None, "no company of your stock list is named on its first pages"
        hits.sort()
        pos, _, sym, nm, count = hits[0]
        if pos > EARLY and count < OFTEN:
            return None, f"'{nm}' is mentioned only in passing"
        for p2, _, s2, n2, _c in hits[1:]:
            if p2 <= pos + 300 and n2 not in nm and nm not in n2:
                return None, f"ambiguous: {sym} or {s2}"
        return sym, f"matched '{nm}' on the first pages"

    def identify_file(self, path) -> tuple[str | None, str]:
        try:
            pages = first_pages(Path(path).read_bytes())
        except Exception as exc:
            return None, f"could not read the PDF ({type(exc).__name__})"
        if not "".join(pages).strip():
            return None, "the first pages have no text (a scanned image?)"
        return self.identify(pages)
