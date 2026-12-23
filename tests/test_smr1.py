from datetime import datetime, timezone
from decimal import Decimal

import pytest

from trading.marketdata import Bar
from trading.strategies.smr1 import SMR1, SMR1Params


def bar(interval, stamp, o, h, l, c):
    return Bar.create(symbol="XAUUSD", interval=interval,
                      open_time=datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc),
                      open=o, high=h, low=l, close=c)


def test_new_york_session_is_dst_aware():
    strategy = SMR1()
    winter = datetime(2026, 12, 1, 13, 0, tzinfo=timezone.utc)  # 08:00 EST
    summer = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)   # 08:00 EDT
    assert strategy._in_session(winter)
    assert strategy._in_session(summer)


def test_h4_bullish_sweep_requires_close_back_above_previous_low():
    s = SMR1()
    previous = bar("4h", "2026-12-01T00:00:00", 100, 110, 95, 105)
    swept = bar("4h", "2026-12-01T04:00:00", 105, 108, 93, 97)
    s._on_h4(previous)
    s._on_h4(swept)
    assert s._sweep is not None
    assert s._sweep.side == "long"
    assert s._sweep.extreme == 93


def test_h4_sweep_without_reclaim_does_not_create_setup():
    s = SMR1()
    s._on_h4(bar("4h", "2026-12-01T00:00:00", 100, 110, 95, 105))
    s._on_h4(bar("4h", "2026-12-01T04:00:00", 96, 108, 92, 94))
    assert s._sweep is None


def test_rejects_unfinished_higher_timeframe_bar():
    s = SMR1()
    m1 = bar("1m", "2026-12-01T05:00:00", 100, 101, 99, 100)
    future_h4 = bar("4h", "2026-12-01T04:00:00", 100, 101, 99, 100)
    with pytest.raises(ValueError):
        s.update(m1=m1, h4_closed=future_h4, m15_closed=None)
