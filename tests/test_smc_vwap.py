"""Synthetic tests for the independent H4-M15-M5 SMC + VWAP candidate generator."""
from __future__ import annotations
import numpy as np
import pandas as pd
import pytest
from trading.mtf.frames import Frame
from trading.mtf.smc_vwap import SMCVWAPParams, _session_vwap, smc_vwap_candidates


def make_frame(interval, n, start="2026-01-05 00:00"):
    idx = pd.date_range(start, periods=n, freq=interval, tz="UTC")
    x = 2000 + np.sin(np.arange(n) / 5) * 2 + np.arange(n) * 0.01
    return Frame({"5min":"5m","15min":"15m","4h":"4h"}[interval],
                 pd.DataFrame({"open":x,"high":x+1,"low":x-1,"close":x+0.2,"volume":np.full(n,10.)},index=idx))


def test_session_vwap_resets_on_explicit_key_change():
    f = make_frame("5min", 4)
    keys = np.array(["a","a","b","b"], dtype=object)
    v = _session_vwap(f, keys)
    typical = (f.df.high + f.df.low + f.df.close) / 3
    assert v[0] == pytest.approx(typical.iloc[0])
    assert v[1] == pytest.approx(typical.iloc[:2].mean())
    assert v[2] == pytest.approx(typical.iloc[2])


def test_vwap_rejects_missing_or_zero_tick_volume():
    f = make_frame("5min", 4)
    f.df.iloc[2, f.df.columns.get_loc("volume")] = 0
    with pytest.raises(ValueError, match="positive"):
        _session_vwap(f, np.array([1,1,1,1], dtype=object))


def test_generator_requires_explicit_session_keys_and_expected_frames():
    f5, f15, f4 = make_frame("5min", 300), make_frame("15min", 100), make_frame("4h", 30)
    with pytest.raises(ValueError):
        smc_vwap_candidates({"4h":f4,"15m":f15,"5m":f5}, SMCVWAPParams(), session_keys=np.array([1]))
