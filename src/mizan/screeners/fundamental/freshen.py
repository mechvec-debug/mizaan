"""Keep Yahoo's PRICE-LINKED info fields current without downloading info again.

Market cap, trailing / forward PE and the PEG ratios are all (price x something that changes only when results arrive), so when the cached info is
a few days old they are scaled by today's close / the price the info was fetched at. This is exactly what Yahoo would have returned today, as long as the
share count and earnings are unchanged (they change at results time, and the info is re-downloaded on its own staggered schedule anyway).
Safety: a split, a bonus issue or a very large move (more than 40 %) makes the scaling untrustworthy, and so does a missing price: in those cases that ONE
stock's info is downloaded again. The business rules that read these fields are untouched."""
from __future__ import annotations

PRICE_LINKED = ("marketCap", "trailingPE", "forwardPE", "pegRatio", "trailingPegRatio")
MAX_MOVE = 0.40            # more than +-40 % since the info was fetched: do not scale, ask Yahoo again
FRESH_HOURS = 18.0         # fetched today (this run or just before): use as is, exactly like before


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v


def freshen(info: dict, price_now) -> tuple[dict, str]:
    """-> (info, 'scaled' | 'moved' | 'no_price'). Only 'scaled' returns a changed copy."""
    p0 = info.get("currentPrice") or info.get("regularMarketPrice")
    if not _num(p0) or p0 <= 0 or not _num(price_now) or price_now <= 0:
        return info, "no_price"
    scale = price_now / p0
    if abs(scale - 1.0) > MAX_MOVE:
        return info, "moved"
    out = dict(info)
    for k in PRICE_LINKED:
        if _num(out.get(k)):
            out[k] = out[k] * scale
    return out, "scaled"


def info_for_today(dm, symbol: str, result, price_now) -> tuple[dict, str]:
    """-> (info to evaluate, 'fresh' | 'scaled' | 'refreshed')."""
    if dm.age_hours(result.fetched_at) < FRESH_HOURS:
        return result.data, "fresh"
    info, how = freshen(result.data, price_now)
    if how == "scaled":
        return info, "scaled"
    return dm.get_info(symbol, max_age_hours=0).data, "refreshed"      # split / big move / no price: this one stock only
