"""Annual-report PDFs that YOU downloaded. BSE refuses programs, so this replaces its look-up: the same engine (page selection, AI, validation,
evidence with quotes, token budget, resumable state) runs on a file from your own folder.

File names:   AARTIDRUGS.pdf   or   AARTIDRUGS__2026-03-31.pdf   (the NSE symbol, optionally '__' + the fiscal year end the report covers).
A file with any other name (e.g. 'Annual-Report-2025-26.pdf' saved on a phone) is matched to its company from its title pages (identify.py)."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime
from pathlib import Path

from .reports import ReportRef

FY_AT_END = re.compile(r"__(\d{4}-\d{2}-\d{2})$")


def parse_name(path: Path) -> tuple[str, str | None]:
    """'AARTIDRUGS__2026-03-31.pdf' -> ('AARTIDRUGS', '2026-03-31'); 'tcs.pdf' -> ('TCS', None)."""
    stem, fy = path.stem, None
    m = FY_AT_END.search(stem)
    if m:
        fy, stem = m.group(1), stem[: m.start()]
    elif "__" in stem:
        stem = stem.split("__", 1)[0]
    return stem.strip().upper(), fy


class InboxReportProvider:
    def __init__(self, folder: str | Path, aliases: dict[str, str] | None = None):
        self.folder = Path(folder)
        self.aliases = dict(aliases or {})            # file name -> symbol, for files whose NAME is not a stock symbol

    def files(self) -> list[Path]:
        return [p for p in self.folder.iterdir() if p.is_file() and p.suffix.lower() == ".pdf"] if self.folder.is_dir() else []

    _files = files

    def _sym(self, p: Path) -> str:
        return self.aliases.get(p.name) or parse_name(p)[0]

    def symbols(self) -> list[str]:
        return sorted({self._sym(p) for p in self.files()})

    def find(self, symbol: str, bse_code: str | None = None) -> ReportRef | None:
        mine = [p for p in self.files() if self._sym(p) == symbol.upper()]
        if not mine:
            return None
        p = max(mine, key=lambda x: x.stat().st_mtime)                       # the newest file for that symbol
        version = hashlib.sha256(p.read_bytes()).hexdigest()[:16]            # same bytes = same version: never analysed twice
        return ReportRef("pdf", p.name, datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d"), parse_name(p)[1], version, "inbox_pdf")

    def find_pdf(self, symbol: str, bse_code: str | None = None) -> ReportRef | None:
        return self.find(symbol, bse_code)

    def fetch(self, ref: ReportRef) -> bytes:
        return (self.folder / ref.attachment).read_bytes()
