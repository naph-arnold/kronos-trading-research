from datetime import datetime, timedelta, timezone

import pytest

from trading.marketdata import Bar
from research.smr1_m1_m5_comparison import M1Candidate, m5_confirmation


def stamp(minute):
    return datetime(2026, 12, 1, 13, 0, tzinfo=timezone.utc) + timedelta(minutes=minute)


def m5(minute, o, h, l, c):
    return Bar.create(symbol="XAUUSD", interval="5m", open_time=stamp(minute),
                      open=o, high=h, low=l, close=c)


def candidate():
    return M1Candidate("newyork", "long", stamp(1), stamp(24), 2.3)


def history_with_confirmed_high(*, breakout_close):
    # A swing high at minute -10 is confirmed by the completed minute-0 bar.
    return [
        m5(-20, 100, 102, 99, 101),
        m5(-15, 101, 103, 100, 102),
        m5(-10, 102, 105, 101, 103),
        m5(-5, 103, 104, 102, 103),
        m5(0, 103, 104, 102, 103),
        m5(5, 103, 106, 102, breakout_close),
    ]


def test_requires_completed_m5_body_close_beyond_confirmed_swing():
    result = m5_confirmation(candidate(), history_with_confirmed_high(breakout_close=105))
    assert result.accepted
    assert result.reason == "same_direction_m5_body_close"


def test_wick_only_break_does_not_confirm():
    result = m5_confirmation(candidate(), history_with_confirmed_high(breakout_close=104))
    assert not result.accepted


def test_rejects_non_m5_bars():
    wrong = Bar.create(symbol="XAUUSD", interval="1m", open_time=stamp(0),
                       open=100, high=101, low=99, close=100)
    with pytest.raises(ValueError):
        m5_confirmation(candidate(), [wrong])


def test_candidate_requires_retest_after_msb():
    invalid = M1Candidate("newyork", "long", stamp(10), stamp(5), 1.0)
    with pytest.raises(ValueError):
        invalid.validate()
