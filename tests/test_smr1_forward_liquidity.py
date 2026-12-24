from datetime import datetime, timedelta, timezone

import pytest

from research.smr1_forward.liquidity import validate_prior_session_liquidity
from trading.marketdata import Bar

UTC = timezone.utc


def make_bar(minute, *, high, low):
    start = datetime(2026, 12, 24, 9, minute, tzinfo=UTC)
    return Bar.create(symbol="XAUUSD", interval="1m", open_time=start,
                      open=2000, high=high, low=low, close=2000)


def test_both_prior_session_extremes_remain_valid_if_not_touched():
    levels = validate_prior_session_liquidity(
        session_id="previous_completed_session", high=2025, low=1975,
        bars_after_session=[make_bar(0, high=2024, low=1976),
                            make_bar(1, high=2023, low=1977)])
    assert levels.high_untouched and levels.low_untouched
    assert levels.target_for("long") == 2025
    assert levels.target_for("short") == 1975


def test_taken_prior_session_high_is_not_a_long_target():
    levels = validate_prior_session_liquidity(
        session_id="previous_completed_session", high=2025, low=1975,
        bars_after_session=[make_bar(0, high=2025, low=1980)])
    assert not levels.high_untouched
    assert levels.low_untouched
    with pytest.raises(ValueError, match="high has already been taken"):
        levels.target_for("long")
    assert levels.target_for("short") == 1975


def test_taken_prior_session_low_is_not_a_short_target():
    levels = validate_prior_session_liquidity(
        session_id="previous_completed_session", high=2025, low=1975,
        bars_after_session=[make_bar(0, high=2020, low=1974.9)])
    assert levels.high_untouched
    assert not levels.low_untouched
    assert levels.target_for("long") == 2025
    with pytest.raises(ValueError, match="low has already been taken"):
        levels.target_for("short")


def test_rejects_invalid_levels_and_out_of_order_bars():
    with pytest.raises(ValueError, match="high > low"):
        validate_prior_session_liquidity(session_id="s", high=1975, low=2025, bars_after_session=[])
    with pytest.raises(ValueError, match="strictly chronological"):
        validate_prior_session_liquidity(
            session_id="s", high=2025, low=1975,
            bars_after_session=[make_bar(1, high=2020, low=1980),
                                make_bar(0, high=2020, low=1980)])
