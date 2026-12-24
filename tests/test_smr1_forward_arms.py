from datetime import datetime, timedelta, timezone

import pytest

from research.smr1_forward.arms import ForwardParams, SMR1ForwardArms, _Pending, _Session
from trading.marketdata import Bar

UTC = timezone.utc


def make_bar(moment, interval, o, h, l, c, symbol="XAUUSD"):
    return Bar.create(symbol=symbol, interval=interval, open_time=moment,
                      open=o, high=h, low=l, close=c)


def test_sessions_are_new_york_dst_aware_and_london_is_excluded():
    engine = SMR1ForwardArms()
    winter = datetime(2026, 12, 2, 0, 15, tzinfo=UTC)
    summer = datetime(2026, 7, 1, 23, 15, tzinfo=UTC)
    london = datetime(2026, 12, 1, 8, 15, tzinfo=UTC)
    assert engine._active_session(winter)[0] == "tokyo"
    assert engine._active_session(summer)[0] == "tokyo"
    assert engine._active_session(london) is None


def test_m5_confirmation_only_changes_arm_b_state():
    engine = SMR1ForwardArms(ForwardParams(swing_left=1, swing_right=1))
    start = datetime(2026, 12, 1, 13, 0, tzinfo=UTC)
    session = _Session("newyork", start, start + timedelta(hours=1),
                       start + timedelta(hours=3))
    msb_time = datetime(2026, 12, 1, 14, 10, tzinfo=UTC)
    session.pending = _Pending("long", 2008.0, 2008.0, 2009.0, msb_time=msb_time)
    engine.sessions["A"]["newyork:test"] = _Session(
        "newyork", start, start + timedelta(hours=1), start + timedelta(hours=3),
        pending=_Pending("long", 2008.0, 2008.0, 2009.0, msb_time=msb_time))
    engine.sessions["B"]["newyork:test"] = session
    t = datetime(2026, 12, 1, 14, 0, tzinfo=UTC)
    engine.m5_bars = [
        make_bar(t, "5m", 2000, 2005, 1998, 2002),
        make_bar(t + timedelta(minutes=5), "5m", 2002, 2010, 2001, 2008),
        make_bar(t + timedelta(minutes=10), "5m", 2008, 2009, 2003, 2005),
    ]
    engine.last_m5 = engine.m5_bars[-1].close_time
    confirmation = make_bar(t + timedelta(minutes=15), "5m", 2005, 2013, 2004, 2012)
    events = engine.on_m5(confirmation)
    assert len(events) == 1
    assert events[0].arm == "B"
    assert events[0].kind == "m5_confirmed"
    assert engine.sessions["B"]["newyork:test"].pending.m5_confirmed
    assert not engine.sessions["A"]["newyork:test"].pending.m5_confirmed


def test_m5_confirmation_expires_after_four_completed_bars():
    engine = SMR1ForwardArms(ForwardParams(swing_left=1, swing_right=1))
    start = datetime(2026, 12, 1, 13, 0, tzinfo=UTC)
    state = _Session("newyork", start, start + timedelta(hours=1), start + timedelta(hours=3))
    state.pending = _Pending("long", 2008, 2008, 2009,
                             msb_time=datetime(2026, 12, 1, 14, 0, tzinfo=UTC))
    engine.sessions["B"]["test"] = state
    t = datetime(2026, 12, 1, 14, 5, tzinfo=UTC)
    for i in range(4):
        bar = make_bar(t + timedelta(minutes=5*i), "5m", 2000, 2005, 1998, 2002)
        engine.on_m5(bar)
    assert state.pending is None
    assert any(e.kind == "m5_rejected" and e.reason == "confirmation_expired"
               for e in engine.events)


def test_rejects_wrong_symbol_and_out_of_order_m1():
    engine = SMR1ForwardArms()
    now = datetime(2026, 12, 1, 13, 0, tzinfo=UTC)
    with pytest.raises(ValueError, match="XAUUSD"):
        engine.on_m1(make_bar(now, "1m", 2000, 2001, 1999, 2000, symbol="EURUSD"),
                     h4_m15_gate_passed=True, prior_session_high=2100, prior_session_low=1900)
    first = make_bar(now, "1m", 2000, 2001, 1999, 2000)
    engine.on_m1(first, h4_m15_gate_passed=True,
                 prior_session_high=2100, prior_session_low=1900)
    with pytest.raises(ValueError, match="chronological"):
        engine.on_m1(first, h4_m15_gate_passed=True,
                     prior_session_high=2100, prior_session_low=1900)


def test_h4_m15_gate_blocks_both_arms():
    engine = SMR1ForwardArms()
    now = datetime(2026, 12, 1, 13, 0, tzinfo=UTC)
    bar = make_bar(now, "1m", 2000, 2001, 1999, 2000)
    assert engine.on_m1(bar, h4_m15_gate_passed=False,
                        prior_session_high=2100, prior_session_low=1900) == []
    assert engine.sessions["A"] == {}
    assert engine.sessions["B"] == {}


def _engine_with_open_execution_session():
    engine = SMR1ForwardArms(ForwardParams(swing_left=1, swing_right=1))
    start = datetime(2026, 12, 1, 13, 0, tzinfo=UTC)  # 08:00 New York
    state = _Session("newyork", start, start + timedelta(hours=1),
                     start + timedelta(hours=3), or_high=2010.0, or_low=1990.0)
    # The middle candle is a confirmed swing high (2005); the surrounding
    # candles have lower highs. These bars are contiguous and completed.
    state.bars = [
        make_bar(datetime(2026, 12, 1, 14, 7, tzinfo=UTC), "1m", 2000, 2003, 1998, 2001),
        make_bar(datetime(2026, 12, 1, 14, 8, tzinfo=UTC), "1m", 2001, 2005, 1999, 2002),
        make_bar(datetime(2026, 12, 1, 14, 9, tzinfo=UTC), "1m", 2002, 2004, 2000, 2003),
    ]
    key = "newyork:2026-12-01"
    engine.sessions["A"][key] = state
    engine.sessions["B"][key] = _Session(
        "newyork", start, start + timedelta(hours=1), start + timedelta(hours=3),
        bars=list(state.bars), or_high=2010.0, or_low=1990.0,
    )
    return engine, state


@pytest.mark.parametrize("close", [2010.0, 2011.0])
def test_first_bullish_msb_at_or_above_orh_is_rejected_and_locks_session(close):
    engine, state = _engine_with_open_execution_session()
    t = datetime(2026, 12, 1, 14, 10, tzinfo=UTC)
    # This is a bullish structural break, but its close is on/above ORH.
    bar = make_bar(t, "1m", 2006.0, max(close, 2011.0), 2005.5, close)
    engine.on_m1(bar, h4_m15_gate_passed=True,
                 prior_session_high=2100, prior_session_low=1900)
    assert state.msb_seen is True
    assert state.pending is None
    assert any(e.kind == "m1_msb_rejected" and
               e.reason == "msb_close_outside_opening_range" for e in engine.events)


@pytest.mark.parametrize("close", [1990.0, 1989.0])
def test_first_bearish_msb_at_or_below_orl_is_rejected_and_locks_session(close):
    engine = SMR1ForwardArms(ForwardParams(swing_left=1, swing_right=1))
    start = datetime(2026, 12, 1, 13, 0, tzinfo=UTC)
    state = _Session("newyork", start, start + timedelta(hours=1),
                     start + timedelta(hours=3), or_high=2010.0, or_low=1990.0)
    state.bars = [
        make_bar(datetime(2026, 12, 1, 14, 7, tzinfo=UTC), "1m", 2000, 2002, 1997, 1999),
        make_bar(datetime(2026, 12, 1, 14, 8, tzinfo=UTC), "1m", 1999, 2001, 1995, 1998),
        make_bar(datetime(2026, 12, 1, 14, 9, tzinfo=UTC), "1m", 1998, 2000, 1996, 1997),
    ]
    key = "newyork:2026-12-01"
    engine.sessions["A"][key] = state
    engine.sessions["B"][key] = _Session(
        "newyork", start, start + timedelta(hours=1), start + timedelta(hours=3),
        bars=list(state.bars), or_high=2010.0, or_low=1990.0,
    )
    t = datetime(2026, 12, 1, 14, 10, tzinfo=UTC)
    # Break below the confirmed swing low, but close is on/below ORL.
    bar = make_bar(t, "1m", 1994.0, 1994.5, min(close, 1989.0), close)
    engine.on_m1(bar, h4_m15_gate_passed=True,
                 prior_session_high=2100, prior_session_low=1900)
    assert state.msb_seen is True
    assert state.pending is None
    assert any(e.kind == "m1_msb_rejected" and
               e.reason == "msb_close_outside_opening_range" for e in engine.events)


def test_msb_wick_may_sweep_orh_if_close_reclaims_inside_range():
    engine, state = _engine_with_open_execution_session()
    t = datetime(2026, 12, 1, 14, 10, tzinfo=UTC)
    bar = make_bar(t, "1m", 2005.5, 2012.0, 2005.0, 2009.5)
    engine.on_m1(bar, h4_m15_gate_passed=True,
                 prior_session_high=2100, prior_session_low=1900)
    assert state.msb_seen is True
    assert state.pending is not None
    assert state.pending.side == "long"
    assert any(e.kind == "m1_msb" for e in engine.events)
