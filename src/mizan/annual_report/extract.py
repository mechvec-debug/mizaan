"""Section-level extraction: only the note sections that matter are sent to the AI - never a whole annual report.

XML first (the XBRL filing's text-block disclosures); PDF page selection is the workaround for filings with no usable XML text.
Page selection keeps the original's keywords and its cap of 8 pages, but ranks pages by relevance instead of taking the first 8
matches (the original could spend its whole cap on a table of contents).
"""
from __future__ import annotations

import io
import re

KEYWORDS = ("other income", "borrowings", "segment reporting", "current investments", "interest income")      # as in the original
TAG_HINTS = ("disclosure", "note", "segment", "explanatory", "otherincome", "borrowing", "investment", "interest")


def score_page(text: str, keywords=KEYWORDS) -> float:
    low = text.lower()
    distinct = sum(1 for k in keywords if k in low)
    if not distinct:
        return 0.0
    hits = sum(low.count(k) for k in keywords)
    lines = [l for l in text.splitlines() if l.strip()]
    toc = len(lines) > 25 and sum(1 for l in lines if re.search(r"\s\d{1,3}\s*$", l)) / len(lines) > 0.5      # contents / index page
    return (3 * distinct + min(hits, 10)) * (0.1 if toc else 1.0)


def select_pages(pages: list[str], keywords=KEYWORDS, max_pages: int = 8) -> list[tuple[int, str]]:
    scored = [(score_page(t, keywords), i, t) for i, t in enumerate(pages)]
    top = sorted((x for x in scored if x[0] > 0), key=lambda x: (-x[0], x[1]))[:max_pages]
    return sorted(((i + 1, t) for _, i, t in top), key=lambda x: x[0])                                   # (1-based page no., text) in page order


# What each of the three figures needs. Every topic is guaranteed pages, so one topic's many matches (e.g. a long segment note)
# can never push the investments note out of the extract.
TOPICS = {
    "investments": ("non-current investments", "current investments", "investments in", "investment in", "mutual fund", "debentures", "bonds",
                    "fixed deposit", "units of", "treasury bill", "government securities"),
    "income": ("other income", "interest income", "finance income", "income from investments"),
    "revenue": ("segment reporting", "segment information", "operating segments", "disaggregat", "revenue from operations", "revenue from contracts"),
}


def select_pages_by_topic(pages: list[str], topics=TOPICS, per_topic: int = 4, max_pages: int = 12, keywords=KEYWORDS) -> list[tuple[int, str]]:
    """Best `per_topic` pages for EACH topic, then topped up with the overall best pages, in page order as (1-based number, text)."""
    chosen: dict[int, float] = {}
    for kws in topics.values():
        ranked = sorted(((score_page(t, kws), i) for i, t in enumerate(pages)), key=lambda x: (-x[0], x[1]))
        for sc, i in [r for r in ranked if r[0] > 0][:per_topic]:
            chosen[i] = max(chosen.get(i, 0.0), sc)
    for sc, i, _ in sorted(((score_page(t, keywords), i, t) for i, t in enumerate(pages)), key=lambda x: (-x[0], x[1])):
        if len(chosen) >= max_pages:
            break
        if sc > 0 and i not in chosen:
            chosen[i] = sc
    if len(chosen) > max_pages:                                      # quotas larger than the cap: keep the best-scoring pages
        chosen = dict(sorted(chosen.items(), key=lambda kv: (-kv[1], kv[0]))[:max_pages])
    return [(i + 1, pages[i]) for i in sorted(chosen)]


def page_sections(picked: list[tuple[int, str]], max_chars: int) -> list[str]:
    """Format the chosen pages for the AI. Each page gets an equal share of the character budget, so no page is silently dropped at the end."""
    share = max(1500, max_chars // max(1, len(picked)) - 20)
    def basis(t: str) -> str:
        head = t[:600].lower()
        return " consolidated" if "consolidated" in head else (" standalone" if "standalone" in head else "")
    return [f"[page {n}{basis(t)}] {t[:share]}" for n, t in picked]


def pdf_pages(content: bytes) -> list[str]:
    from pypdf import PdfReader
    return [(p.extract_text() or "") for p in PdfReader(io.BytesIO(content)).pages]


def _plain(text: str) -> str:
    try:
        import lxml.html
        return lxml.html.fromstring(f"<div>{text}</div>").text_content()
    except Exception:
        return re.sub(r"<[^>]+>", " ", text)


def sections_from_xbrl(content: bytes, min_chars: int = 200, keywords=KEYWORDS) -> list[str]:
    """Long non-numeric text blocks (the notes) from an XBRL filing, kept when the tag name or the text looks relevant."""
    from lxml import etree
    try:
        root = etree.fromstring(content)
    except etree.XMLSyntaxError:
        return []
    out = []
    for e in root.iter():
        if not isinstance(e.tag, str) or e.get("contextRef") is None:
            continue
        txt = (e.text or "").strip()
        if len(txt) < min_chars:
            continue
        try:
            float(txt)
            continue
        except ValueError:
            pass
        name = etree.QName(e).localname
        plain = " ".join(_plain(txt).split())
        if any(h in name.lower() for h in TAG_HINTS) or any(k in plain.lower() for k in keywords):
            out.append(f"[{name}] {plain}")
    return out


def build_excerpt(sections: list[str], max_chars: int) -> str:
    """Join sections in order until the character cap is reached (the last one is truncated, the rest dropped)."""
    out, used = [], 0
    for s in sections:
        room = max_chars - used
        if room <= 0:
            break
        chunk = s[:room]
        out.append(chunk)
        used += len(chunk) + 2
    return "\n\n".join(out)


def estimate_tokens(text: str, chars_per_token: float = 3.0) -> int:
    return int(len(text) / chars_per_token) + 1
