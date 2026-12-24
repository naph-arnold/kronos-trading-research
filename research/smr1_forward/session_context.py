"""DST-aware SMR-1 prior-session context builder.

The SMR-1 trading sessions are the strategy's defined windows:
Tokyo 19:00-22:00 America/New_York and New York 08:00-11:00
America/New_York. The immediately preceding completed window supplies the
candidate liquidity levels. Every completed M1 bar after that window and before
the candidate signal is checked for a touch/sweep.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from research.smr1_forward.liquidity import PriorSessionLiquidity, validate_prior_session_liquidity
from trading.marketdata import Bar

UTC = timezone.utc
NY = ZoneInfo("America/New_York")
SESSION_MINUTES = 180


@dataclass(frozen=True)
class SessionWindow:
    session_id: str
    name: str
    start_utc: datetime
    end_utc: datetime


def _window(name: str, local_date: date, start_clock: time) -> SessionWindow:
    start_local = datetime.combine(local_date, start_clock, tzinfo=NY)
    start_utc = start_local.astimezone(UTC)
    end_utc = (start_utc + timedelta(minutes=SESSION_MINUTES))
    return SessionWindow(
        session_id=f"{name}:{local_date.isoformat()}:{start_utc.isoformat()}",
        name=name, start_utc=start_utc, end_utc=end_utc,
    )


def preceding_session_window(signal_time: datetime) -> SessionWindow:
    """Return the latest defined SMR-1 session window completed by signal_time."""
    if signal_time.tzinfo is None or signal_time.utcoffset() is None:
        raise ValueError("signal_time must be timezone-aware")
    signal_time = signal_time.astimezone(UTC)
    local_day = signal_time.astimezone(NY).date()
    candidates: list[SessionWindow] = []
    for offset in range(0, 5):
        day = local_day - timedelta(days=offset)
        if day.weekday() >= 5:
            continue
        candidates.append(_window("newyork", day, time(8, 0)))
        candidates.append(_window("tokyo", day, time(19, 0)))
    completed = [item for item in candidates if item.end_utc <= signal_time]
    if not completed:
        raise ValueError("No preceding completed SMR-1 session window found")
    return max(completed, key=lambda item: item.end_utc)


def build_smr1_session_context(bars_m1: list[Bar], signal_time: datetime) -> dict:
    """Build validated prior-session levels using completed M1 bars only.

    Input must include the prior session window and all M1 bars through the
    candidate signal time. Bars must be XAUUSD M1, unique and chronological.
    The current candidate bar is excluded by requiring close_time <= signal_time;
    callers should pass only bars completed before/at signal_time.
    """
    if signal_time.tzinfo is None or signal_time.utcoffset() is None:
        raise ValueError("signal_time must be timezone-aware")
    signal_time = signal_time.astimezone(UTC)
    if not bars_m1:
        raise ValueError("M1 history is required to build SMR-1 session context")
    previous = None
    for bar in bars_m1:
        bar.validate()
        if bar.symbol != "XAUUSD" or bar.interval != "1m":
            raise ValueError("Session context accepts XAUUSD M1 bars only")
        if previous is not None and bar.open_time <= previous.open_time:
            raise ValueError("M1 bars must be strictly chronological")
        if bar.close_time > signal_time:
            raise ValueError("Cannot build context using a bar that closes after signal_time")
        previous = bar

    session = preceding_session_window(signal_time)
    session_bars = [b for b in bars_m1
                    if b.open_time >= session.start_utc and b.close_time <= session.end_utc]
    expected_count = SESSION_MINUTES
    if len(session_bars) != expected_count:
        raise ValueError(
            f"Incomplete preceding session history: expected {expected_count} M1 bars, "
            f"received {len(session_bars)}"
        )
    if session_bars[0].open_time != session.start_utc or session_bars[-1].close_time != session.end_utc:
        raise ValueError("Prior-session M1 history does not cover the full session window")
    high = max(float(b.high) for b in session_bars)
    low = min(float(b.low) for b in session_bars)
    after = [b for b in bars_m1 if b.open_time >= session.end_utc and b.close_time <= signal_time]
    levels: PriorSessionLiquidity = validate_prior_session_liquidity(
        session_id=session.session_id, high=high, low=low, bars_after_session=after
    )
    return {
        "prior_session_id": levels.session_id,
        "prior_session_name": session.name,
        "prior_session_start_utc": session.start_utc.isoformat(),
        "prior_session_end_utc": session.end_utc.isoformat(),
        "prior_session_high": levels.high,
        "prior_session_low": levels.low,
        "prior_session_high_untouched": levels.high_untouched,
        "prior_session_low_untouched": levels.low_untouched,
        "liquidity_validated_at_utc": signal_time.isoformat(),
    }
