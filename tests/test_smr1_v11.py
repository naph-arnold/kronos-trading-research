from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
import pytest
from trading.marketdata import Bar
from trading.indicators import round_price
from trading.strategies.smr1_v11 import SMR1V11, SMR1V11Params

UTC = timezone.utc

def b(interval, start, o, h, low, c):
    return Bar.create(symbol="XAUUSD", interval=interval, open_time=start,
                      open=o, high=h, low=low, close=c, volume=1)

def test_parameters_lock_sessions_risk_target_and_trade_limits():
    SMR1V11Params().validate()
    with pytest.raises(ValueError):
        SMR1V11Params(reward_to_risk=D("2.0")).validate()
    with pytest.raises(ValueError):
        SMR1V11Params(max_trades_per_session=2).validate()

def test_tokyo_new_york_dst_and_london_exclusion():
    s = SMR1V11()
    winter = s._state(datetime(2026, 12, 2, 0, 15, tzinfo=UTC))
    summer = s._state(datetime(2026, 7, 1, 23, 15, tzinfo=UTC))
    assert winter and winter.name == "tokyo" and winter.start == datetime(2026, 12, 2, 0, tzinfo=UTC)
    assert summer and summer.name == "tokyo" and summer.start == datetime(2026, 7, 1, 23, tzinfo=UTC)
    assert s._state(datetime(2026, 12, 1, 8, 15, tzinfo=UTC)) is None

def test_new_york_window_is_60_plus_120_minutes():
    s = SMR1V11()
    state = s._state(datetime(2026, 12, 1, 13, 15, tzinfo=UTC))
    assert state and state.name == "newyork"
    assert state.or_end == datetime(2026, 12, 1, 14, tzinfo=UTC)
    assert state.execution_end == datetime(2026, 12, 1, 16, tzinfo=UTC)
    assert s._state(datetime(2026, 12, 1, 16, 1, tzinfo=UTC)) is None

def test_opening_range_only_accumulates_first_hour():
    s = SMR1V11()
    start = datetime(2026, 12, 1, 13, tzinfo=UTC)
    first = b("1m", start, 4000, 4002, 3999, 4001)
    s.update(m1=first)
    state = s._state(first.close_time - timedelta(microseconds=1))
    for i in range(1, 60):
        s.update(m1=b("1m", start + timedelta(minutes=i), 4000, 4001, 3999, 4000))
    assert (state.or_high, state.or_low) == (D("4002"), D("3999"))
    later = b("1m", start + timedelta(minutes=60), 4001, 4005, 3998, 4002)
    s.update(m1=later)
    assert (state.or_high, state.or_low) == (D("4002"), D("3999"))

def test_rejects_wrong_m5_interval_and_duplicate_m1():
    s = SMR1V11()
    start = datetime(2026, 12, 1, 13, tzinfo=UTC)
    one = b("1m", start, 4000, 4001, 3999, 4000)
    assert s.update(m1=one) is None
    assert s.update(m1=one) is None
    with pytest.raises(ValueError):
        s.update(m1=b("1m", start + timedelta(minutes=1), 4000, 4001, 3999, 4000),
                 m5_closed=b("1m", start, 4000, 4001, 3999, 4000))


def test_new_session_after_inactive_gap_is_not_invalidated():
    s = SMR1V11()
    ny_start = datetime(2026, 12, 1, 13, tzinfo=UTC)
    tokyo_start = datetime(2026, 12, 2, 0, tzinfo=UTC)
    s.update(m1=b("1m", ny_start, 4000,4001,3999,4000))
    tokyo_first = b("1m", tokyo_start, 4000,4001,3999,4000)
    s.update(m1=tokyo_first)
    tokyo = s._state(tokyo_first.close_time - timedelta(microseconds=1))
    assert tokyo and tokyo.name == "tokyo" and not tokyo.invalidated

def test_m5_bar_must_close_with_the_current_m1_bar():
    s = SMR1V11()
    start = datetime(2026, 12, 1, 13, tzinfo=UTC)
    current = b("1m", start + timedelta(minutes=1), 4000,4001,3999,4000)
    stale = b("5m", start, 4000,4001,3999,4000)
    with pytest.raises(ValueError):
        s.update(m1=current, m5_closed=stale)

def test_missing_m1_data_invalidates_session_fail_closed():
    s = SMR1V11()
    start = datetime(2026, 12, 1, 13, tzinfo=UTC)
    s.update(m1=b("1m", start, 4000, 4001, 3999, 4000))
    gap = b("1m", start + timedelta(minutes=2), 4000, 4001, 3999, 4000)
    s.update(m1=gap)
    state = s._state(gap.close_time - timedelta(microseconds=1))
    assert state.invalidated


def test_incomplete_opening_range_fails_closed():
    s = SMR1V11()
    start = datetime(2026, 12, 1, 13, tzinfo=UTC)
    s.update(m1=b("1m", start + timedelta(minutes=1), 4000,4001,3999,4000))
    state = s._state(start + timedelta(minutes=2))
    assert state.invalidated

def test_one_sided_or_sweep_must_reclaim_inside_range():
    s = SMR1V11()
    start = datetime(2026, 12, 1, 13, tzinfo=UTC)
    state = s._state(start + timedelta(minutes=65))
    state.or_low, state.or_high = D("3990"), D("4010")
    sweep = b("5m", start + timedelta(minutes=60), 4005,4012,4002,4007)
    s._process_m5(state, sweep)
    assert state.sweep_side == "short" and state.sweep_extreme == D("4012")

def test_m5_mss_needs_confirmed_swing_body_displacement_and_in_range_close():
    s = SMR1V11()
    start = datetime(2026, 12, 1, 13, tzinfo=UTC)
    state = s._state(start + timedelta(minutes=65))
    state.or_low, state.or_high = D("3990"), D("4010")
    state.sweep_side, state.sweep_extreme = "long", D("3988")
    base = start + timedelta(minutes=60)
    vals = [(4000,4002,3999,4001),(4001,4003,4000,4002),
            (4002,4007,4001,4003),(4003,4004,4001,4002),(4002,4005,4001,4003)]
    for i, values in enumerate(vals):
        s._process_m5(state, b("5m", base + timedelta(minutes=5*i), *values))
    s._process_m5(state, b("5m", base + timedelta(minutes=25), 4004,4008,4003,4008))
    assert state.mss_confirmed and state.mss_level == D("4007")

def test_ambiguous_two_sided_or_sweep_invalidates_session():
    s = SMR1V11()
    start = datetime(2026, 12, 1, 13, tzinfo=UTC)
    state = s._state(start + timedelta(minutes=65))
    state.or_low, state.or_high = D("3990"), D("4010")
    s._process_m5(state, b("5m", start + timedelta(minutes=60), 4000,4011,3989,4000))
    assert state.invalidated

def test_m1_fvg_retest_directional_close_and_fixed_2_3r_target():
    s = SMR1V11()
    start = datetime(2026, 12, 1, 13, tzinfo=UTC)
    state = s._state(start + timedelta(minutes=70))
    state.or_low, state.or_high = D("3990"), D("4010")
    state.sweep_side, state.sweep_extreme = "long", D("3988")
    state.mss_confirmed, state.mss_level = True, D("4005")
    values = [(4000,4002,3999,4001),(4001,4005,4000,4004),(4004,4007,4004,4006)]
    for i, values_i in enumerate(values):
        assert s._process_m1(state, b("1m", start + timedelta(minutes=66+i), *values_i)) is None
    assert state.fvg and (state.fvg.low, state.fvg.high) == (D("4002"), D("4004"))
    signal = s._process_m1(state, b("1m", start + timedelta(minutes=69), 4003,4007,4003,4006))
    assert signal and signal.side == "long"
    assert signal.target - signal.entry == D("2.3") * (signal.entry - signal.stop)
    assert state.traded

def test_wrong_directional_retest_does_not_enter():
    s = SMR1V11()
    start = datetime(2026, 12, 1, 13, tzinfo=UTC)
    state = s._state(start + timedelta(minutes=70))
    state.or_low, state.or_high = D("3990"), D("4010")
    state.sweep_side, state.sweep_extreme = "long", D("3988")
    state.mss_confirmed, state.mss_level = True, D("4005")
    for i, vals in enumerate([(4000,4002,3999,4001),(4001,4005,4000,4004),(4004,4007,4004,4006)]):
        s._process_m1(state, b("1m", start + timedelta(minutes=66+i), *vals))
    assert s._process_m1(state, b("1m", start + timedelta(minutes=69), 4005,4006,4001,4002)) is None
    assert not state.traded

def test_round_price_accepts_decimal_and_float_inputs():
    assert round_price(D("4000.123"), D("0.01"), up=True) == D("4000.13")
    assert round_price(D("4000.123"), D("0.01"), up=False) == D("4000.12")
    assert round_price(4000.123, D("0.01"), up=True) == D("4000.13")
