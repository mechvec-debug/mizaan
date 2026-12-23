from __future__ import annotations

from .config import DividendConfig
from .engine import DividendSnapshot


def evaluate_filters(s: DividendSnapshot, cfg: DividendConfig) -> tuple[bool, list[str]]:
    """Return (passed_all_rules, failed_reasons)."""
    reasons: list[str] = []

    if cfg.require_fundamental_match and s.market_cap_cr is None and s.roce_pct is None and s.roe_pct is None:
        reasons.append("missing_fundamental_record")

    if s.market_cap_cr is None or s.market_cap_cr < cfg.min_market_cap_cr:
        reasons.append(f"mcap<{cfg.min_market_cap_cr:.0f}Cr")

    if s.ttm_yield_pct is None or s.ttm_yield_pct < cfg.min_ttm_yield_pct:
        reasons.append(f"yield<{cfg.min_ttm_yield_pct:.2f}%")

    if s.debt_to_equity is None:
        if not cfg.include_missing_debt_equity:
            reasons.append("de_missing")
    elif s.debt_to_equity > cfg.max_debt_to_equity:
        reasons.append(f"de>{cfg.max_debt_to_equity:.2f}")

    eff_ret = s.roce_pct if s.roce_pct is not None else s.roe_pct
    if eff_ret is None or eff_ret < cfg.min_return_pct:
        reasons.append(f"return<{cfg.min_return_pct:.1f}%")

    if s.payout_ratio_pct is None:
        if not cfg.include_missing_payout:
            reasons.append("payout_missing")
    elif not (cfg.min_payout_pct <= s.payout_ratio_pct <= cfg.max_payout_pct):
        reasons.append(f"payout_out_of_range({cfg.min_payout_pct:.0f}-{cfg.max_payout_pct:.0f}%)")

    if cfg.exclude_special_spikes and s.is_special_spike:
        reasons.append("special_dividend_spike")

    if cfg.require_positive_growth and (s.earnings_growth_pct is None or s.earnings_growth_pct <= 0):
        reasons.append("non_positive_growth")

    return (len(reasons) == 0), reasons
