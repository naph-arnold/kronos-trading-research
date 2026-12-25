"""KSE gold-only signal hypotheses: synthetic causal tests, no live market data."""
from __future__ import annotations
import numpy as np
import pandas as pd
import pytest
from trading.kse.signals import all_gold_candidates, range_expansion_retest_candidates, swing_break_retest_candidates, trend_regime_pullback_candidates
from trading.mtf.frames import Frame, resample

def walk(n=18000, seed=17):
    rng = np.random.default_rng(seed)
    drift = np.where((np.arange(n) // 1800) % 2 == 0, 0.000025, -0.000018)
    vol = np.where((np.arange(n) // 900) % 3 == 0, 0.00055, 0.0009)
    close = 4000 * np.exp(np.cumsum(rng.normal(drift, vol)))
    open_ = np.concatenate([[4000.0], close[:-1]])
    wick = np.abs(rng.normal(0, 0.00045, n))
    high, low = np.maximum(open_, close) * (1 + wick), np.minimum(open_, close) * (1 - wick)
    index = pd.date_range("2026-01-05", periods=n, freq="1min", tz="UTC")
    one = Frame("1m", pd.DataFrame({"open":open_, "high":high, "low":low, "close":close,
                                    "volume":rng.integers(1,100,n).astype(float)}, index=index))
    return {"1m":one, "5m":resample(one,"5m")}

@pytest.mark.parametrize("generator", [swing_break_retest_candidates, trend_regime_pullback_candidates,
                                       range_expansion_retest_candidates])
def test_candidate_generators_are_prefix_invariant(generator):
    frames = walk()
    full = generator(frames)
    cut = 12000
    prefix_one = Frame("1m", frames["1m"].df.iloc[:cut])
    partial = generator({"1m":prefix_one, "5m":resample(prefix_one,"5m")})
    cutoff_ns = prefix_one.close_ns[-1]
    expected = full[full.time_ns <= cutoff_ns].reset_index(drop=True)
    pd.testing.assert_frame_equal(partial.reset_index(drop=True), expected, check_exact=False, rtol=1e-11)
    assert (partial.time_ns <= cutoff_ns).all()

def test_all_candidate_sets_are_separate_and_have_common_schema():
    result = all_gold_candidates(walk())
    assert set(result) == {"swing_break", "trend_pullback", "range_expansion"}
    for frame in result.values():
        assert tuple(frame.columns) == ("time_ns","side","entry_ref","stop","rr","min_net_rr","max_hold_minutes","atr","tag")
        if not frame.empty:
            assert set(frame.side.unique()) <= {-1,1}
            assert (frame.entry_ref > 0).all() and (frame.stop > 0).all()
            assert (frame.rr > 0).all() and (frame.max_hold_minutes > 0).all()

def test_candidates_are_timestamped_at_closed_m1_candles():
    frames = walk(n=9000)
    for frame in all_gold_candidates(frames).values():
        if not frame.empty:
            assert all(int(t) % 60_000_000_000 == 0 for t in frame.time_ns)
            assert frame.time_ns.min() >= frames["1m"].close_ns[0]

def test_generators_reject_missing_or_mislabeled_frames():
    with pytest.raises(ValueError, match="both 1m and 5m"):
        swing_break_retest_candidates({"1m":walk()["1m"]})
    bad = walk()
    with pytest.raises(ValueError, match="keys must match"):
        trend_regime_pullback_candidates({"1m":bad["1m"], "5m":Frame("1m",bad["5m"].df)})


def test_partial_m5_bars_are_not_used_as_direction_context():
    frames = walk(n=9000)
    partial = frames["5m"].df.copy()
    partial["partial"] = True
    frames["5m"] = Frame("5m", partial)
    for candidates in all_gold_candidates(frames).values():
        assert candidates.empty


def test_structural_stop_requires_five_contiguous_m1_candles():
    from trading.kse.signals import GoldScalpParams, _m1_stops
    frames = walk(n=100)
    df = frames["1m"].df.drop(frames["1m"].df.index[50])
    one = Frame("1m", df)
    values = np.ones(len(one), dtype=float)
    stop_long, stop_short = _m1_stops(one, values, GoldScalpParams())
    # The four observed candles immediately after the missing minute cannot
    # borrow a stop range across the data gap.
    gap_position = list(one.df.index).index(frames["1m"].df.index[51])
    assert np.isnan(stop_long[gap_position])
    assert np.isnan(stop_short[gap_position])
    assert np.isfinite(stop_long[gap_position + 4])
