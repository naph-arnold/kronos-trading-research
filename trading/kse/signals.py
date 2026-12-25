"""Research-only causal M5-direction / M1-entry candidate generators for XAUUSD.

These are three competing hypotheses, not an approved trading strategy. Inputs must
contain closed UTC candles. A candidate is timestamped at the confirming M1 close
and can only be simulated from the next M1 candle open.
"""
from __future__ import annotations
from dataclasses import dataclass
import numpy as np
import pandas as pd
from trading.mtf.features import atr, confirmed_swings, edge, ema, structure_trend
from trading.mtf.frames import Frame, align, take, validate_base

CANDIDATE_COLUMNS = ("time_ns", "side", "entry_ref", "stop", "rr", "min_net_rr", "max_hold_minutes", "atr", "tag")
NS_MIN = 60_000_000_000

@dataclass(frozen=True)
class GoldScalpParams:
    reward_to_risk: float = 1.5
    min_net_rr: float = 1.0
    max_hold_minutes: int = 60
    atr_period: int = 14
    min_stop_atr: float = 0.5
    stop_buffer_atr: float = 0.10
    m1_retest_window: int = 12
    m1_retest_tolerance_atr: float = 0.20

@dataclass(frozen=True)
class SwingBreakParams(GoldScalpParams):
    swing_k: int = 2
    min_displacement_atr: float = 0.60
    close_location: float = 0.75

@dataclass(frozen=True)
class TrendPullbackParams(GoldScalpParams):
    fast_ema: int = 20
    slow_ema: int = 50
    slope_bars: int = 3
    structure_k: int = 2
    m1_entry_ema: int = 21
    m1_pullback_depth_atr: float = 0.20

@dataclass(frozen=True)
class RangeExpansionParams(GoldScalpParams):
    range_lookback: int = 12
    compression_bars: int = 6
    baseline_bars: int = 24
    compression_ratio: float = 0.75
    expansion_atr: float = 1.20
    min_displacement_atr: float = 0.70
    close_location: float = 0.75

def _validate_frames(frames: dict[str, Frame]) -> tuple[Frame, Frame]:
    if set(("1m", "5m")) - set(frames):
        raise ValueError("KSE candidates require both 1m and 5m frames")
    f1, f5 = frames["1m"], frames["5m"]
    if f1.interval != "1m" or f5.interval != "5m":
        raise ValueError("KSE frame keys must match 1m and 5m intervals")
    if len(f1):
        validate_base(f1.df, "1m")
    if len(f5):
        validate_base(f5.df, "5m")
        if "partial" in f5.df:
            f5 = Frame("5m", f5.df.loc[~f5.df["partial"].astype(bool)].copy())
    return f1, f5

def _empty() -> pd.DataFrame:
    # Keep the public schema stable even when a prefix produces no signals.
    # In particular, time_ns must remain int64 for causal prefix comparisons.
    return pd.DataFrame({
        "time_ns": pd.Series(dtype="int64"),
        "side": pd.Series(dtype="int64"),
        "entry_ref": pd.Series(dtype="float64"),
        "stop": pd.Series(dtype="float64"),
        "rr": pd.Series(dtype="float64"),
        "min_net_rr": pd.Series(dtype="float64"),
        "max_hold_minutes": pd.Series(dtype="int64"),
        "atr": pd.Series(dtype="float64"),
        "tag": pd.Series(dtype="object"),
    }, columns=CANDIDATE_COLUMNS)

def _m1_stops(f1: Frame, atr1: np.ndarray, p: GoldScalpParams) -> tuple[np.ndarray, np.ndarray]:
    lows = f1.df["low"].rolling(5, min_periods=5).min().to_numpy()
    highs = f1.df["high"].rolling(5, min_periods=5).max().to_numpy()
    # Do not derive a structural stop from five merely-adjacent observations if
    # one-minute candles are missing between them.
    gap = np.r_[True, np.diff(f1.open_time) != NS_MIN]
    continuous = pd.Series((~gap).astype(int)).rolling(4, min_periods=4).sum().to_numpy() == 4
    lows[~continuous] = np.nan
    highs[~continuous] = np.nan
    return lows - p.stop_buffer_atr * atr1, highs + p.stop_buffer_atr * atr1

def _make_rows(f1: Frame, side: np.ndarray, stop: np.ndarray, atr1: np.ndarray, tag: str,
               p: GoldScalpParams) -> pd.DataFrame:
    close = f1.df["close"].to_numpy(dtype=float)
    distance = (close - stop) * side
    ok = (side != 0) & np.isfinite(stop) & np.isfinite(atr1) & (distance >= p.min_stop_atr * atr1) & (distance > 0)
    idx = np.flatnonzero(ok)
    if not len(idx):
        return _empty()
    return pd.DataFrame({
        "time_ns": f1.close_ns[idx], "side": side[idx].astype(int), "entry_ref": close[idx], "stop": stop[idx],
        "rr": p.reward_to_risk, "min_net_rr": p.min_net_rr, "max_hold_minutes": p.max_hold_minutes,
        "atr": atr1[idx], "tag": tag,
    }, columns=CANDIDATE_COLUMNS)

def _latest_events(event_side: np.ndarray, event_level: np.ndarray):
    idx = np.arange(len(event_side), dtype=float)
    idx[event_side == 0] = np.nan
    last_idx = pd.Series(idx).ffill().to_numpy()
    side = pd.Series(np.where(event_side == 0, np.nan, event_side)).ffill().fillna(0).to_numpy()
    level = pd.Series(np.where(event_side == 0, np.nan, event_level)).ffill().to_numpy()
    return last_idx, side.astype(int), level

def _m1_retest_candidates(f1: Frame, f5: Frame, event_side: np.ndarray, event_level: np.ndarray,
                          p: GoldScalpParams, tag: str) -> pd.DataFrame:
    if not len(f1) or not len(f5):
        return _empty()
    i5 = align(f1, f5)
    event_idx, side5, level5 = _latest_events(event_side, event_level)
    h1, l1, o1, c1 = (f1.df[k].to_numpy(dtype=float) for k in ("high", "low", "open", "close"))
    atr1 = atr(h1, l1, c1, p.atr_period)
    stop_long, stop_short = _m1_stops(f1, atr1, p)
    out_side = np.zeros(len(f1), dtype=int)
    used_events: set[int] = set()
    for i, j in enumerate(i5):
        if j < 0 or not np.isfinite(event_idx[j]) or not np.isfinite(level5[j]):
            continue
        event = int(event_idx[j])
        age = (int(f1.close_ns[i]) - int(f5.close_ns[event])) // NS_MIN
        if age < 1 or age > p.m1_retest_window or event in used_events or not np.isfinite(atr1[i]):
            continue
        side, level = int(side5[j]), float(level5[j])
        tolerance = p.m1_retest_tolerance_atr * atr1[i]
        if side == 1:
            valid, stop = l1[i] <= level + tolerance and c1[i] > level and c1[i] > o1[i], stop_long[i]
        elif side == -1:
            valid, stop = h1[i] >= level - tolerance and c1[i] < level and c1[i] < o1[i], stop_short[i]
        else:
            continue
        distance = (c1[i] - stop) * side
        if valid and np.isfinite(stop) and distance >= p.min_stop_atr * atr1[i] and distance > 0:
            out_side[i] = side
            used_events.add(event)
    stop = np.where(out_side == 1, stop_long, stop_short)
    return _make_rows(f1, out_side, stop, atr1, tag, p)

def swing_break_retest_candidates(frames: dict[str, Frame],
                                  p: SwingBreakParams = SwingBreakParams()) -> pd.DataFrame:
    """Candidate A: confirmed M5 swing break with displacement, then M1 retest."""
    f1, f5 = _validate_frames(frames)
    if not len(f1) or not len(f5):
        return _empty()
    h, low, op, close = (f5.df[k].to_numpy(dtype=float) for k in ("high", "low", "open", "close"))
    ph, pl = confirmed_swings(h, low, p.swing_k)
    prior_high, prior_low = pd.Series(ph).ffill().shift(1).to_numpy(), pd.Series(pl).ffill().shift(1).to_numpy()
    a5 = atr(h, low, close, p.atr_period)
    span, body = np.maximum(h - low, np.finfo(float).eps), np.abs(close - op)
    location = (close - low) / span
    prev_close = np.concatenate([[np.nan], close[:-1]])
    long_break = ((close > prior_high) & (prev_close <= prior_high) & (close > op) &
                  (body >= p.min_displacement_atr * a5) & (location >= p.close_location) & np.isfinite(a5))
    short_break = ((close < prior_low) & (prev_close >= prior_low) & (close < op) &
                   (body >= p.min_displacement_atr * a5) & (location <= 1.0 - p.close_location) & np.isfinite(a5))
    event_side = np.where(long_break, 1, np.where(short_break, -1, 0))
    event_level = np.where(long_break, prior_high, np.where(short_break, prior_low, np.nan))
    return _m1_retest_candidates(f1, f5, event_side, event_level, p, "KSE_A_SWING_BREAK")

def trend_regime_pullback_candidates(frames: dict[str, Frame],
                                     p: TrendPullbackParams = TrendPullbackParams()) -> pd.DataFrame:
    """Candidate B: M5 EMA regime and confirmed structure, followed by M1 EMA pullback."""
    f1, f5 = _validate_frames(frames)
    if not len(f1) or not len(f5):
        return _empty()
    h5, l5, c5 = (f5.df[k].to_numpy(dtype=float) for k in ("high", "low", "close"))
    fast, slow = ema(c5, p.fast_ema), ema(c5, p.slow_ema)
    lag = np.concatenate([np.full(p.slope_bars, np.nan), fast[:-p.slope_bars]])
    structure = structure_trend(h5, l5, p.structure_k)
    direction = np.where((fast > slow) & (fast > lag) & (c5 > fast) & (structure == 1), 1,
                         np.where((fast < slow) & (fast < lag) & (c5 < fast) & (structure == -1), -1, 0))
    aligned = take(direction.astype(float), align(f1, f5), 0).astype(int)
    h1, l1, o1, c1 = (f1.df[k].to_numpy(dtype=float) for k in ("high", "low", "open", "close"))
    a1, e1 = atr(h1, l1, c1, p.atr_period), ema(c1, p.m1_entry_ema)
    depth = p.m1_pullback_depth_atr * a1
    raw_long = (l1 <= e1 + depth) & (c1 > e1) & (c1 > o1) & np.isfinite(a1)
    raw_short = (h1 >= e1 - depth) & (c1 < e1) & (c1 < o1) & np.isfinite(a1)
    trigger = np.where(aligned == 1, raw_long, np.where(aligned == -1, raw_short, False))
    side = np.where(edge(trigger), aligned, 0).astype(int)
    stop_long, stop_short = _m1_stops(f1, a1, p)
    stop = np.where(side == 1, stop_long, stop_short)
    return _make_rows(f1, side, stop, a1, "KSE_B_TREND_PULLBACK", p)

def range_expansion_retest_candidates(frames: dict[str, Frame],
                                      p: RangeExpansionParams = RangeExpansionParams()) -> pd.DataFrame:
    """Candidate C: compressed M5 range, expansion close beyond range, then M1 retest."""
    f1, f5 = _validate_frames(frames)
    if not len(f1) or not len(f5):
        return _empty()
    h, low, op, close = (f5.df[k].to_numpy(dtype=float) for k in ("high", "low", "open", "close"))
    prior_high = pd.Series(h).shift(1).rolling(p.range_lookback, min_periods=p.range_lookback).max().to_numpy()
    prior_low = pd.Series(low).shift(1).rolling(p.range_lookback, min_periods=p.range_lookback).min().to_numpy()
    bar_range = h - low
    recent = pd.Series(bar_range).shift(1).rolling(p.compression_bars, min_periods=p.compression_bars).median().to_numpy()
    baseline = pd.Series(bar_range).shift(p.compression_bars + 1).rolling(
        p.baseline_bars, min_periods=p.baseline_bars).median().to_numpy()
    a5 = atr(h, low, close, p.atr_period)
    span, body = np.maximum(bar_range, np.finfo(float).eps), np.abs(close - op)
    location = (close - low) / span
    compressed = recent <= baseline * p.compression_ratio
    expansion = (bar_range >= p.expansion_atr * a5) & (body >= p.min_displacement_atr * a5)
    long_break = compressed & expansion & (close > prior_high) & (close > op) & (location >= p.close_location)
    short_break = compressed & expansion & (close < prior_low) & (close < op) & (location <= 1.0 - p.close_location)
    event_side = np.where(long_break, 1, np.where(short_break, -1, 0))
    event_level = np.where(long_break, prior_high, np.where(short_break, prior_low, np.nan))
    return _m1_retest_candidates(f1, f5, event_side, event_level, p, "KSE_C_RANGE_EXPANSION")

def all_gold_candidates(frames: dict[str, Frame]) -> dict[str, pd.DataFrame]:
    """Return independent candidate sets; does not rank, select, or combine them."""
    return {
        "swing_break": swing_break_retest_candidates(frames),
        "trend_pullback": trend_regime_pullback_candidates(frames),
        "range_expansion": range_expansion_retest_candidates(frames),
    }
