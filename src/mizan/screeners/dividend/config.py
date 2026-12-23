from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DividendConfig:
    timezone: str = "Asia/Kolkata"
    # Keep <= technical min_bars so dm cache hits directly without extra history fetch.
    # For a full 5Y median yield, your shared DataManager fetch needs ~1250 daily bars.
    min_bars: int = 200
    stale_bar_days: int = 5

    # Core fundamental filters
    min_market_cap_cr: float = 1000.0
    min_ttm_yield_pct: float = 3.5
    max_debt_to_equity: float = 0.50
    min_return_pct: float = 12.0              # ROCE first, falls back to ROE
    min_payout_pct: float = 10.0
    max_payout_pct: float = 95.0
    exclude_special_spikes: bool = False
    special_spike_multiplier: float = 1.75    # TTM > 1.75x historical median
    min_history_years_for_spike: int = 3
    require_positive_growth: bool = False
    include_missing_debt_equity: bool = True  # keeps Banks / NBFCs (e.g., PFC, RECLTD)
    include_missing_payout: bool = True
    require_fundamental_match: bool = False

    # Unit assumptions for values coming from fundamental_records
    # (set explicitly so you never rely on silent auto-scaling)
    mcap_unit: str = "cr"                     # "cr" or "inr"
    fcf_unit: str = "cr"                      # "cr" or "inr"
    debt_equity_is_percent: bool = False      # True if upstream stores 12.5 instead of 0.125
    ratio_pct_as_decimal: bool = False        # True if upstream stores 0.18 instead of 18.0 for yield/ROCE/ROE/payout/growth

    # Post-tax income simulation (India FY 2026-27 defaults)
    target_corpus_inr: float = 1_000_000.0
    tax_slab_pct: float = 30.0
    cess_pct: float = 4.0
    tds_threshold_inr: float = 10_000.0       # per company per tax year (resident individual)
    tds_rate_pct: float = 10.0

    # Output behavior: True writes all scanned stocks with pass/fail flags so UI sliders
    # can re-filter JSON instantly without re-running the scanner
    keep_non_passing_records: bool = True
