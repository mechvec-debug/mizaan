from __future__ import annotations

from .config import DividendConfig
from .engine import DividendSnapshot

S_PASS_QUALITY = "DIVIDEND_BUY_ZONE"   # passes fundamental + technical entry/zone
S_PASS = "PASS"
S_SPIKE = "PASS_SPIKE_WARN"
S_FILTERED = "FILTERED_OUT"


def payout_status(payout_pct: float | None) -> str:
    if payout_pct is None:
        return "Unknown"
    if payout_pct <= 70.0:
        return "Sustainable (<=70%)"
    if payout_pct <= 95.0:
        return "High (70%-95%)"
    return "Stretched (>95%)"


def quality_score(s: DividendSnapshot) -> float:
    """0-100 score balancing recurring yield, capital efficiency, leverage, payout, and consistency."""
    pts = 0.0

    eff_y = s.median_yield_pct if (s.median_yield_pct is not None and s.median_yield_pct > 0) else (s.ttm_yield_pct or 0.0)
    pts += min(max(eff_y / 8.0, 0.0), 1.0) * 30.0

    eff_ret = s.roce_pct if s.roce_pct is not None else (s.roe_pct if s.roe_pct is not None else 0.0)
    pts += min(max(eff_ret / 30.0, 0.0), 1.0) * 25.0

    de = s.debt_to_equity if s.debt_to_equity is not None else 0.5
    pts += min(max((1.0 - de) / 1.0, 0.0), 1.0) * 20.0

    pr = s.payout_ratio_pct if s.payout_ratio_pct is not None else 50.0
    if 20.0 <= pr <= 75.0:
        pts += 15.0
    elif 75.0 < pr <= 95.0:
        pts += 9.0
    else:
        pts += 3.0

    if s.div_history_years > 0:
        consistency = min(s.div_years_paid / max(min(s.div_history_years, 5), 1), 1.0)
    else:
        consistency = 0.0
    pts += consistency * 10.0

    return round(pts, 1)


def grade(passed: bool, score: float, stale: bool, spike: bool) -> tuple[str, str]:
    if not passed:
        return "", "filtered_out"
    if stale:
        return "C", "stale_data"
    if spike:
        return "C", "special_dividend_spike"
    if score >= 75.0:
        return "A", "high_quality_recurring"
    if score >= 60.0:
        return "B", "solid_dividend_payer"
    return "C", "borderline_quality"


def post_tax_metrics(ttm_yield_pct: float | None, cfg: DividendConfig) -> dict:
    if ttm_yield_pct is None or ttm_yield_pct <= 0:
        return {
            "post_tax_yield_pct": 0.0,
            "est_gross_div_inr": 0.0,
            "est_net_div_inr": 0.0,
            "tds_applicable": False,
            "est_tds_inr": 0.0,
        }
    eff_tax = (cfg.tax_slab_pct / 100.0) * (1.0 + cfg.cess_pct / 100.0)
    post_tax_y = ttm_yield_pct * (1.0 - eff_tax)
    gross_div = cfg.target_corpus_inr * (ttm_yield_pct / 100.0)
    net_div = cfg.target_corpus_inr * (post_tax_y / 100.0)
    tds_applies = gross_div > cfg.tds_threshold_inr
    est_tds = gross_div * (cfg.tds_rate_pct / 100.0) if tds_applies else 0.0
    return {
        "post_tax_yield_pct": round(post_tax_y, 2),
        "est_gross_div_inr": round(gross_div, 0),
        "est_net_div_inr": round(net_div, 0),
        "tds_applicable": tds_applies,
        "est_tds_inr": round(est_tds, 0),
    }


def state_text(passed: bool, s: DividendSnapshot) -> str:
    if not passed:
        return S_FILTERED
    if s.is_special_spike:
        return S_SPIKE
    tech_action = (s.technical_context.get("action") or "").upper()
    if any(tok in tech_action for tok in ("TRIGGER", "ZONE", "BUY")):
        return S_PASS_QUALITY
    return S_PASS


def sort_key(rec: dict) -> tuple:
    priority = {S_PASS_QUALITY: 0, S_PASS: 1, S_SPIKE: 2, S_FILTERED: 3}
    return (
        priority.get(rec.get("action", ""), 9),
        -(rec.get("quality_score") or 0.0),
        -(rec.get("ttm_yield_pct") or 0.0),
    )
