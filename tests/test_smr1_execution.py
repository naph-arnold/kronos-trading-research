from datetime import datetime, timezone

from trading.strategies.smr1_execution import SMR1SessionExecution


def utc(y, m, d, h, minute=0):
    return datetime(y, m, d, h, minute, tzinfo=timezone.utc)


def test_tokyo_opening_range_and_two_hour_window_are_new_york_dst_aware():
    engine = SMR1SessionExecution()
    # Winter: 19:00 New York = 00:00 UTC next day.
    tokyo = engine._state_for(utc(2026, 12, 2, 0, 15))
    assert tokyo is not None and tokyo.session == "tokyo"
    assert tokyo.start == utc(2026, 12, 2, 0, 0)
    # Summer: 19:00 New York = 23:00 UTC.
    tokyo_summer = engine._state_for(utc(2026, 7, 1, 23, 15))
    assert tokyo_summer is not None and tokyo_summer.session == "tokyo"
    assert tokyo_summer.start == utc(2026, 7, 1, 23, 0)


def test_new_york_session_starts_at_0800_local():
    engine = SMR1SessionExecution()
    # Winter 08:00 EST = 13:00 UTC.
    state = engine._state_for(utc(2026, 12, 1, 13, 15))
    assert state is not None and state.session == "newyork"
    assert state.start == utc(2026, 12, 1, 13, 0)


def test_london_session_is_not_an_execution_session():
    engine = SMR1SessionExecution()
    # 08:00 London is outside the Tokyo and New York windows.
    assert engine._state_for(utc(2026, 12, 1, 8, 15)) is None


def test_execution_window_ends_after_two_hours_following_opening_range():
    engine = SMR1SessionExecution()
    state = engine._state_for(utc(2026, 12, 1, 15, 59))
    assert state is not None
    assert state.or_end == utc(2026, 12, 1, 14, 0)
    assert state.execution_end == utc(2026, 12, 1, 16, 0)
    assert engine._state_for(utc(2026, 12, 1, 16, 1)) is None
