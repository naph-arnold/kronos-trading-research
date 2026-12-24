"""Isolated, event-driven SMR-1 M1-vs-M5 confirmation experiment.

This module does not alter the canonical execution engine or place orders.
The caller supplies identical M1 MSB/retest candidates and their common
post-entry R outcomes from a chronological replay.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

from trading.marketdata import Bar


@dataclass(frozen=True)
class M1Candidate:
    """A first-eligible M1 MSB and its later baseline M1 retest outcome."""
    session: str
    side: str
    msb_time: datetime
    retest_time: datetime
    realized_r: float

    def validate(self) -> None:
        if self.side not in {"long", "short"}:
            raise ValueError("side must be 'long' or 'short'")
        if self.msb_time >= self.retest_time:
            raise ValueError("M1 retest must occur after the M1 MSB")
        if not self.session:
            raise ValueError("session is required")


@dataclass(frozen=True)
class GateResult:
    accepted: bool
    reason: str
    confirmation_time: datetime | None = None


def _confirmed_pivots(bars: list[Bar], left: int, right: int):
    """Yield (confirmation index, pivot high, pivot low), with no look-ahead."""
    for confirm_idx in range(left + right, len(bars)):
        pivot_idx = confirm_idx - right
        window = bars[pivot_idx - left:pivot_idx + right + 1]
        pivot = bars[pivot_idx]
        others = window[:left] + window[left + 1:]
        high = float(pivot.high) if all(pivot.high > b.high for b in others) else None
        low = float(pivot.low) if all(pivot.low < b.low for b in others) else None
        yield confirm_idx, high, low


def m5_confirmation(candidate: M1Candidate, m5_bars: Iterable[Bar], *,
                    swing_left: int = 2, swing_right: int = 2,
                    expiry_bars: int = 4) -> GateResult:
    """Require a completed M5 body close beyond a confirmed same-side swing.

    Only bars closing after the M1 MSB and no later than its M1 retest count.
    Opposite-side displacement invalidates the candidate. Four completed M5
    bars after the MSB are the maximum confirmation window.
    """
    candidate.validate()
    bars = list(m5_bars)
    if any(b.interval != "5m" for b in bars):
        raise ValueError("m5_confirmation accepts only 5m bars")
    if any(b.symbol != "XAUUSD" for b in bars):
        raise ValueError("SMR-1 experiment is XAUUSD only")
    bars.sort(key=lambda b: b.open_time)
    if any(a.close_time > b.open_time for a, b in zip(bars, bars[1:])):
        raise ValueError("M5 bars overlap")

    eligible = [b for b in bars if candidate.msb_time < b.close_time <= candidate.retest_time]
    if not eligible:
        return GateResult(False, "no_completed_m5_bar_before_retest")

    # Count completed bars after the MSB; bars preceding it only establish swings.
    after_msb = [b for b in bars if b.close_time > candidate.msb_time]
    if len(after_msb) > expiry_bars:
        after_msb = after_msb[:expiry_bars]
    eligible_ids = {b.open_time for b in eligible}
    allowed_ids = {b.open_time for b in after_msb}

    pivots = list(_confirmed_pivots(bars, swing_left, swing_right))
    high_by_idx = {i: h for i, h, _ in pivots if h is not None}
    low_by_idx = {i: lo for i, _, lo in pivots if lo is not None}
    last_high = last_low = None

    for idx, bar in enumerate(bars):
        if idx in high_by_idx:
            last_high = high_by_idx[idx]
        if idx in low_by_idx:
            last_low = low_by_idx[idx]
        if bar.open_time not in allowed_ids or bar.open_time not in eligible_ids:
            continue
        bullish = float(bar.close) > float(bar.open)
        bearish = float(bar.close) < float(bar.open)
        if candidate.side == "long":
            if bearish and last_low is not None and float(bar.close) < last_low:
                return GateResult(False, "opposite_m5_confirmation")
            if bullish and last_high is not None and float(bar.close) > last_high:
                return GateResult(True, "same_direction_m5_body_close", bar.close_time)
        else:
            if bullish and last_high is not None and float(bar.close) > last_high:
                return GateResult(False, "opposite_m5_confirmation")
            if bearish and last_low is not None and float(bar.close) < last_low:
                return GateResult(True, "same_direction_m5_body_close", bar.close_time)

    if len(after_msb) >= expiry_bars:
        return GateResult(False, "m5_confirmation_expired")
    return GateResult(False, "no_same_direction_m5_confirmation")


def _metrics(outcomes: list[float]) -> dict:
    wins = [r for r in outcomes if r > 0]
    losses = [r for r in outcomes if r < 0]
    gross_win, gross_loss = sum(wins), abs(sum(losses))
    equity = peak = drawdown = 0.0
    for result in outcomes:
        equity += result
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    return {
        "trades": len(outcomes),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": len(wins) / len(outcomes) if outcomes else 0.0,
        "expectancy_r": sum(outcomes) / len(outcomes) if outcomes else 0.0,
        "profit_factor": gross_win / gross_loss if gross_loss else (float("inf") if gross_win else 0.0),
        "average_r": sum(outcomes) / len(outcomes) if outcomes else 0.0,
        "max_drawdown_r": drawdown,
    }


def compare_candidates(candidates: Iterable[M1Candidate], m5_bars: Iterable[Bar]) -> dict:
    """Compare A (unfiltered) and B (M5-gated) on the same M1 outcomes."""
    items, m5 = list(candidates), list(m5_bars)
    for item in items:
        item.validate()
    items.sort(key=lambda x: x.retest_time)
    baseline = [x.realized_r for x in items]
    accepted, rejected = [], {}
    for item in items:
        result = m5_confirmation(item, m5)
        if result.accepted:
            accepted.append(item.realized_r)
        else:
            rejected[result.reason] = rejected.get(result.reason, 0) + 1
    return {
        "arm_a_m1_only": _metrics(baseline),
        "arm_b_m1_plus_m5": _metrics(accepted),
        "candidate_count": len(items),
        "accepted_by_b": len(accepted),
        "rejected_by_reason": rejected,
        "research_only": True,
        "live_orders_enabled": False,
    }
