"""The audit prompt. Method kept from the original (Islamic-finance auditor, Ind-AS footnotes, three figures in INR crore, JSON).
Two changes the strict policy REQUIRES: 'not stated' is null (the original said 'assign 0.0', turning silence into a number),
and every figure must carry the evidence it came from (so nothing enters the screener unexplained)."""
from __future__ import annotations

FIELDS = ("haram_business_revenue", "impermissible_interest_income", "non_compliant_investments", "total_investments")


def build_prompt(symbol: str, company: str, fy_end: str | None, excerpt: str) -> str:
    return f"""You are an Islamic finance auditor reviewing extracts from an Indian Ind-AS annual report.
Company: {company} ({symbol}). Fiscal year end: {fy_end or 'not known - read it from the report'}.

Extract the values below. Report each number EXACTLY as printed and give the unit the report's table header states: one of
"crore", "lakh", "million", "billion", "thousand" or "rupees". Do NOT convert between units - that is done afterwards.

STRICT RULES:
- Never estimate and never derive. If the extract does not plainly print a figure, return null and put the reason in "evidence"
  (for example "the investments note is not in the pages provided"). null means "not found" and is NOT zero.
- Return 0 only when the report explicitly states nil / none. For every non-null value, "evidence" is the note or page and the
  figures exactly as written.
- Never write that a figure is "derived", "matched", "inferred" or "not shown": if you cannot point to the printed figure, return null.
- Prefer the audited financial statements and their notes over narrative sections (Directors' report, Management Discussion). Name the note and page.
- Each page header may say "consolidated" or "standalone". Use ONLY CONSOLIDATED pages when any are provided. Use standalone figures only if the report
  has no consolidated statements, and then write "no consolidated statements" in the evidence.
- Keep every evidence string under 300 characters, on ONE line, and never put a double-quote character inside it (use single quotes).
- Where a figure is a sum, write the components in the evidence as "item amount + item amount = total" so a reviewer can check it.

VALUES:
1. haram_business_revenue - revenue from impermissible business activities (alcohol, tobacco, pork, gambling, conventional
   banking / insurance, adult entertainment, weapons). Use the segment / revenue disaggregation note. 0 if the notes show none.
2. impermissible_interest_income - total interest and similar income (bank deposits, bonds, loans, other interest) for the year.
3. total_investments - the TOTAL of all investments on the BALANCE SHEET: current + non-current investments (mutual funds, bonds,
   debentures, equity shares, subsidiaries and so on). Do NOT try to decide which are Shariah compliant. If the balance sheet
   shows no investments, return 0 and quote that.
4. non_compliant_investments - OPTIONAL. Only if the report itself states how much is held in interest-bearing instruments (bonds,
   debentures, NCDs, government securities, treasury bills, term deposits). If it gives no such split, return null - that is normal.

Also return "fiscal_year_end" (YYYY-MM-DD) of the statements you used.
Answer with ONLY this JSON:
{{"fiscal_year_end": "YYYY-MM-DD" or null,
 "haram_business_revenue": {{"value": number or null, "unit": "crore|lakh|million|billion|thousand|rupees", "evidence": "text"}},
 "impermissible_interest_income": {{"value": number or null, "unit": "...", "evidence": "text"}},
 "total_investments": {{"value": number or null, "unit": "...", "evidence": "text"}},
 "non_compliant_investments": {{"value": number or null, "unit": "...", "evidence": "text"}}}}

REPORT EXTRACT:
{excerpt}
"""


# 1 crore = 10 million = 100 lakh = 10,000,000 rupees. The model reports the printed unit; the CONVERSION is done here, never by the model.
UNIT_TO_CRORE = {"crore": 1.0, "crores": 1.0, "cr": 1.0, "lakh": 0.01, "lakhs": 0.01, "lac": 0.01, "lacs": 0.01, "million": 0.1, "mn": 0.1,
                 "billion": 100.0, "bn": 100.0, "thousand": 1e-4, "rupees": 1e-7, "inr": 1e-7}
HEDGES = ("not explicitly", "not shown", "derived", "inferred", "matched from", "assumed", "estimated", "approximately", "not in the extract", "not available in the extract")


def cautions(evidence: str) -> list[str]:
    """Things a human reviewer should look at twice (the figure itself is still valid)."""
    low, out = (evidence or "").lower(), []
    if "standalone" in low and "consolidated" not in low:
        out.append("standalone figure (the statements used for the ratios are consolidated)")
    if (evidence or "").strip().upper().startswith("UPPER BOUND"):
        out.append("an upper bound, not an exact figure")
    return out


def validate_output(data: dict) -> tuple[dict, dict]:
    """-> (accepted {field: (value in INR crore, evidence)}, rejected {field: reason}). A figure is accepted only when it has a quote, a known
    unit, and the quote does not itself admit the figure is not plainly printed."""
    ok, bad = {}, {}
    for f in FIELDS:
        item = data.get(f)
        if not isinstance(item, dict):
            bad[f] = "missing from the answer"
            continue
        v, ev = item.get("value"), str(item.get("evidence") or "").strip()
        if v is None:
            bad[f] = "not found in the extract" + (f" - {ev[:200]}" if ev else "")
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v < 0:
            bad[f] = f"invalid value {v!r}"
            continue
        if not ev:
            bad[f] = "no evidence given for the figure"
            continue
        hit = next((h for h in HEDGES if h in ev.lower()), None)
        if hit:
            bad[f] = f"the quote itself says the figure is not plainly shown ('{hit}')"
            continue
        if "standalone" in ev.lower() and "consolidated" not in ev.lower():
            bad[f] = "standalone figure: the ratios use consolidated statements (use consolidated, or say 'no consolidated statements')"
            continue
        factor = UNIT_TO_CRORE.get(str(item.get("unit") or "crore").strip().lower())
        if factor is None:
            bad[f] = f"unknown unit {item.get('unit')!r}"
            continue
        ok[f] = (round(float(v) * factor, 6), ev)
    return ok, bad
