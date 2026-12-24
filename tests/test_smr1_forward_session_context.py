from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from research.smr1_forward.session_context import (
    build_smr1_session_context, preceding_session_window,
)
from trading.marketdata import Bar

UTC = timezone.utc
NY = ZoneInfo("America/New_York")


def bars_for_window(start, count, *, high_at=None, low_at=None, post_session=False):
    result = []
    for i in range(count):
        moment = start + timedelta(minutes=i)
        high = 2000.5 if post_session else 2001.0
        low = 1999.5 if post_session else 1999.0
        if high_at == i:
            high = 2025.0
        if low_at == i:
            low = 1975.0
        result.append(Bar.create(
            symbol="XAUUSD", interval="1m", open_time=moment,
            open=2000, high=high, low=low, close=2000.5,
        ))
    return result


def test_preceding_window_is_previous_completed_strategy_session():
    signal = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)  # 08:00 New York
    session = preceding_session_window(signal)
    assert session.name == "tokyo"
    assert session.end_utc < signal


def test_context_uses_previous_session_high_low_and_records_provenance():
    signal = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    session = preceding_session_window(signal)
    prior = bars_for_window(session.start_utc, 180)
    # Supply a completed post-session bar that does not touch either extreme.
    after = bars_for_window(session.end_utc, 1, post_session=True)
    context = build_smr1_session_context(prior + after, signal)
    assert context["prior_session_high"] == 2001.0
    assert context["prior_session_low"] == 1999.0
    assert context["prior_session_high_untouched"] is True
    assert context["prior_session_low_untouched"] is True
    assert context["prior_session_id"] == session.session_id
    assert context["liquidity_validated_at_utc"] == signal.isoformat()


def test_context_rejects_high_taken_after_session():
    signal = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    session = preceding_session_window(signal)
    prior = bars_for_window(session.start_utc, 180)
    after = bars_for_window(session.end_utc, 1, high_at=0, post_session=True)
    context = build_smr1_session_context(prior + after, signal)
    assert context["prior_session_high_untouched"] is False
    assert context["prior_session_low_untouched"] is True


def test_context_rejects_incomplete_prior_session():
    signal = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    session = preceding_session_window(signal)
    prior = bars_for_window(session.start_utc, 179)
    with pytest.raises(ValueError, match="Incomplete preceding session"):
        build_smr1_session_context(prior, signal)


def test_context_rejects_future_or_wrong_market_bars():
    signal = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
    session = preceding_session_window(signal)
    prior = bars_for_window(session.start_utc, 180)
    future = Bar.create(symbol="XAUUSD", interval="1m",
                        open_time=signal, open=2000, high=2001, low=1999, close=2000)
    with pytest.raises(ValueError, match="closes after signal_time"):
        build_smr1_session_context(prior + [future], signal)
    wrong = Bar.create(symbol="EURUSD", interval="1m",
                       open_time=session.start_utc, open=1.1, high=1.2, low=1.0, close=1.1)
    with pytest.raises(ValueError, match="XAUUSD M1"):
        build_smr1_session_context([wrong], signal)


def test_session_windows_are_dst_aware():
    winter = preceding_session_window(datetime(2026, 1, 15, 13, 0, tzinfo=UTC))
    summer = preceding_session_window(datetime(2026, 7, 15, 12, 0, tzinfo=UTC))
    assert winter.start_utc.utcoffset() == timedelta(0)
    assert summer.start_utc.utcoffset() == timedelta(0)
    assert winter.start_utc.hour != summer.start_utc.hour
