"""Causal prior-session liquidity target validation for SMR-1.

A prior-session extreme is eligible only if no completed post-session bar has
traded through it before the candidate signal. Equality counts as taken.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from trading.marketdata import Bar


@dataclass(frozen=True)
class PriorSessionLiquidity:
    session_id: str
    high: float
    low: float
    high_untouched: bool
    low_untouched: bool

    def target_for(self, side: str) -> float:
        if side == "long":
            if not self.high_untouched:
                raise ValueError("Prior-session high has already been taken out")
            return self.high
        if side == "short":
            if not self.low_untouched:
                raise ValueError("Prior-session low has already been taken out")
            return self.low
        raise ValueError("side must be long or short")


def validate_prior_session_liquidity(*, session_id: str, high: float, low: float,
                                     bars_after_session: Iterable[Bar]) -> PriorSessionLiquidity:
    """Validate previous completed session extremes against every later completed bar.

    Caller must supply bars strictly after the prior session close and up to (but
    not including) the candidate signal time, in chronological order. Incomplete
    bars are not accepted by this API. High/low touches count as liquidity taken.
    """
    if not session_id or high <= low:
        raise ValueError("A valid session ID and high > low are required")
    high_untouched = low_untouched = True
    previous_close = None
    for bar in bars_after_session:
        bar.validate()
        if previous_close is not None and bar.close_time <= previous_close:
            raise ValueError("Post-session bars must be strictly chronological")
        previous_close = bar.close_time
        if float(bar.high) >= high:
            high_untouched = False
        if float(bar.low) <= low:
            low_untouched = False
    return PriorSessionLiquidity(session_id, float(high), float(low),
                                 high_untouched, low_untouched)
