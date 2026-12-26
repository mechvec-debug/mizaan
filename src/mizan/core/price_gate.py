"""Shared recalculation gate for Fundamental and Dividend screeners.

Avoids recomputing and churning JSON/Git history for tiny price moves (e.g. Rs. 0.002).
Triggers recalculation only when |new_price - prev_price| > threshold_inr (default Rs. 2.00)
OR when any non-price fundamental/dividend input changed.
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any

DEFAULT_PRICE_CHANGE_THRESHOLD_INR = 2.0


def _clean_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except (TypeError, ValueError):
        return None


def fingerprint_inputs(payload: dict[str, Any]) -> str:
    """Stable short digest of non-price fundamental/dividend inputs."""
    canonical = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:16]


def should_recalculate(
    prev_price: Any,
    new_price: Any,
    prev_fingerprint: str | None = None,
    new_fingerprint: str | None = None,
    threshold_inr: float = DEFAULT_PRICE_CHANGE_THRESHOLD_INR,
) -> tuple[bool, str]:
    """Return (must_recalculate, reason)."""
    old_p = _clean_float(prev_price)
    new_p = _clean_float(new_price)
    if old_p is None or new_p is None:
        return True, "missing_price"

    if (
        prev_fingerprint is not None
        and new_fingerprint is not None
        and prev_fingerprint != new_fingerprint
    ):
        return True, "fundamental_inputs_changed"

    delta = abs(new_p - old_p)
    if delta > threshold_inr:
        return True, f"price_delta_{delta:.2f}_gt_{threshold_inr:.2f}"

    return False, f"price_delta_{delta:.4f}_le_{threshold_inr:.2f}"
