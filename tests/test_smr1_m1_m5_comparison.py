from datetime import datetime, timezone

import pytest

from trading.marketdata import Bar
from research.smr1_m1_m5_comparison import M1Candidate, m5_confirmation


def stamp(minute):
    return datetime(2026, 12, 1, 13, minute, tzinfo=timezone.utc)


def m5(minute, o, h, l, c):
    return Bar.create(symbol="XAUUSD", interval="5m", open_time=stamp(minute),
                      open=o, high=h, low=l, close=c)


def candidate():
    return M1Candidate("newyork", "long", stamp(1), stamp(24), 2.3)


def test_requires_completed_m5_body_close_beyond_confirmed_swing():
    bars = [
        m5(0, 100, 102, 99, 101),
        m5(5, 101, 103, 100, 102),
        m5(10, 102, 104, 101, 103),
        m5(15, 103, 105, 102, 104),
        m5(20, 104, 106, 103, 105),
    ]
    result = m5_confirmation(candidate(), bars)
    assert result.accepted
    assert result.reason == "same_direction_m5_body_close"


def test_wick_only_break_does_not_confirm():
    bars = [
        m5(0, 100, 102, 99, 101),
        m5(5, 101, 103, 100, 102),
        m5(10, 102, 104, 101, 103),
        m5(15, 103, 105, 102, 104),
        m5(20, 104, 107, 103, 105),
    ]
    assert not m5_confirmation(candidate(), bars).accepted


def test_rejects_non_m5_bars():
    wrong = Bar.create(symbol="XAUUSD", interval="1m", open_time=stamp(0),
                       open=100, high=101, low=99, close=100)
    with pytest.raises(ValueError):
        m5_confirmation(candidate(), [wrong])


def test_candidate_requires_retest_after_msb():
    invalid = M1Candidate("newyork", "long", stamp(10), stamp(5), 1.0)
    with pytest.raises(ValueError):
        invalid.validate()
