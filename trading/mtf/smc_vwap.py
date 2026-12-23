"""Causal XAUUSD H4 -> M15 -> M5 SMC + session VWAP candidate generator.

Research only. No order routing. Requires completed, broker-validated frames and explicit session keys.
"""
from __future__ import annotations

from dataclasses import dataclass
import numpy as np
import pandas as pd

from trading.mtf.features import atr, confirmed_swings, ema, structure_trend
from trading.mtf.frames import Frame, align, take

COLUMNS = ("time_ns", "side", "entry_ref", "stop", "rr", "min_net_rr", "max_hold_minutes", "atr", "tag",
           "setup", "sweep_level", "sweep_extreme", "break_type", "zone_type", "zone_low", "zone_high", "vwap")


@dataclass(frozen=True)
class SMCVWAPParams:
    swing_k: int = 2
    h4_ema: int = 50
    h4_slope_bars: int = 3
    m15_ema: int = 20
    atr_n: int = 14
    sweep_lookback: int = 20
    displacement_body_fraction: float = 0.60
    displacement_atr_multiple: float = 1.0
    min_fvg_atr_fraction: float = 0.05
    stop_buffer_atr: float = 0.10
    reward_to_risk: float = 2.0
    min_net_rr: float = 1.5
    max_hold_minutes: int = 180
    max_retest_bars: int = 12
    allow_short: bool = True


def _direction(close: np.ndarray, n: int, slope: int) -> np.ndarray:
    e = ema(close, n)
    prior = np.r_[np.full(slope, np.nan), e[:-slope]]
    return np.where((close > e) & (e > prior), 1, np.where((close < e) & (e < prior), -1, 0))


def _session_vwap(frame: Frame, session_keys: np.ndarray) -> np.ndarray:
    """Cumulative HLC3 x tick-volume VWAP, reset on caller-supplied explicit session IDs."""
    if len(session_keys) != len(frame):
        raise ValueError("session_keys must have one explicit key per M5 candle")
    vol = frame.df["volume"].to_numpy(dtype=float)
    if not np.isfinite(vol).all() or (vol <= 0).any():
        raise ValueError("VWAP requires finite, positive MT5 tick volume")
    h, low, c = (frame.df[k].to_numpy(dtype=float) for k in ("high", "low", "close"))
    typ = (h + low + c) / 3.0
    out = np.full(len(frame), np.nan)
    num = den = 0.0
    prev_key = object()
    for i, key in enumerate(session_keys):
        if i == 0 or key != prev_key:
            num = den = 0.0
        num += typ[i] * vol[i]
        den += vol[i]
        out[i] = num / den
        prev_key = key
    return out


def smc_vwap_candidates(frames: dict[str, Frame], p: SMCVWAPParams, *, session_keys: np.ndarray) -> pd.DataFrame:
    """Emit M5 candidates only after sweep -> later displacement/BOS/CHOCH -> later confirmed zone retest.

    H4/M15 alignment is causal through close-time alignment. The session key array must be created by a
    DST-aware caller using the intended session calendar; this module intentionally does not guess sessions.
    """
    f4, f15, f5 = frames["4h"], frames["15m"], frames["5m"]
    if f5.interval != "5m" or f15.interval != "15m" or f4.interval != "4h":
        raise ValueError("Expected 4h, 15m and 5m frames")
    d4 = take(_direction(f4.df.close.to_numpy(float), p.h4_ema, p.h4_slope_bars).astype(float), align(f5, f4), 0)
    h15, l15, c15 = (f15.df[k].to_numpy(float) for k in ("high", "low", "close"))
    st15 = structure_trend(h15, l15, p.swing_k)
    e15 = ema(c15, p.m15_ema)
    confirm15 = np.where((st15 == 1) & (c15 > e15), 1, np.where((st15 == -1) & (c15 < e15), -1, 0))
    m15 = take(confirm15.astype(float), align(f5, f15), 0)

    o, h, lo, c = (f5.df[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    a = atr(h, lo, c, p.atr_n)
    vwap = _session_vwap(f5, np.asarray(session_keys, dtype=object))
    # Confirmed local swing levels: only previous candles are eligible liquidity/structure references.
    prior_hi = pd.Series(h).shift(1).rolling(p.sweep_lookback, min_periods=p.sweep_lookback).max().to_numpy()
    prior_lo = pd.Series(lo).shift(1).rolling(p.sweep_lookback, min_periods=p.sweep_lookback).min().to_numpy()
    # Last confirmed M5 fractal swings, shifted so the current candle cannot use a pivot it just confirms.
    ph, pl = confirmed_swings(h, lo, p.swing_k)
    swing_hi = pd.Series(ph).ffill().shift(1).to_numpy()
    swing_lo = pd.Series(pl).ffill().shift(1).to_numpy()
    m5_structure = structure_trend(h, lo, p.swing_k)
    body = np.abs(c - o)
    rng = np.maximum(h - lo, 1e-12)
    body_ok = body / rng >= p.displacement_body_fraction
    displacement = (rng >= p.displacement_atr_multiple * a) & body_ok

    rows = []
    # State machine: each sweep can produce at most one setup; displacement candle creates zone, retest must be later.
    for side in (1, -1):
        if side == -1 and not p.allow_short:
            continue
        pending = None
        swept_state = None
        for i in range(p.sweep_lookback, len(f5)):
            if not np.isfinite(a[i]) or not np.isfinite(vwap[i]):
                continue
            bias = int(d4[i])
            confirm = int(m15[i])
            if pending is not None:
                age = i - pending["break_i"]
                if age > p.max_retest_bars:
                    pending = None
                elif i > pending["break_i"]:
                    zl, zh = pending["zone"]
                    touched = lo[i] <= zh and h[i] >= zl
                    vwap_ok = c[i] > vwap[i] if side == 1 else c[i] < vwap[i]
                    reject = c[i] > (zl + zh) / 2 if side == 1 else c[i] < (zl + zh) / 2
                    if touched and vwap_ok and reject:
                        entry = c[i]
                        stop = pending["sweep_extreme"] - side * p.stop_buffer_atr * a[i]
                        risk = (entry - stop) * side
                        if risk > 0:
                            rows.append({"time_ns": int(f5.close_ns[i]), "side": side, "entry_ref": entry,
                                         "stop": stop, "rr": p.reward_to_risk, "min_net_rr": p.min_net_rr,
                                         "max_hold_minutes": p.max_hold_minutes, "atr": a[i], "tag": "SMC_VWAP",
                                         "setup": "SMC_VWAP", "sweep_level": pending["sweep_level"],
                                         "sweep_extreme": pending["sweep_extreme"], "break_type": pending["break_type"],
                                         "zone_type": pending["zone_type"], "zone_low": zl, "zone_high": zh,
                                         "vwap": vwap[i]})
                        pending = None
                        continue
            if pending is not None:
                continue
            if bias != side or confirm != side:
                swept_state = None
                continue
            # Record a liquidity sweep and reclaim. The displacement/BOS must occur later.
            if swept_state is None:
                swept = (lo[i] < prior_lo[i] and c[i] > prior_lo[i]) if side == 1 else (h[i] > prior_hi[i] and c[i] < prior_hi[i])
                if swept:
                    swept_state = {"sweep_i": i,
                                   "sweep_level": float(prior_lo[i] if side == 1 else prior_hi[i]),
                                   "sweep_extreme": float(lo[i] if side == 1 else h[i])}
                continue
            if i - swept_state["sweep_i"] > p.max_retest_bars:
                swept_state = None
                continue
            if i <= swept_state["sweep_i"] or not displacement[i]:
                continue
            broke = (np.isfinite(swing_hi[i]) and c[i] > swing_hi[i]) if side == 1 else (np.isfinite(swing_lo[i]) and c[i] < swing_lo[i])
            if not broke:
                continue
            break_type = "BOS" if m5_structure[i] == side else "CHOCH"
            # Three-candle FVG from the displacement bar, otherwise last opposite candle OB.
            fvg = (i >= 2 and lo[i] > h[i-2]) if side == 1 else (i >= 2 and h[i] < lo[i-2])
            gap = (lo[i] - h[i-2]) if side == 1 and i >= 2 else ((lo[i-2] - h[i]) if side == -1 and i >= 2 else 0.0)
            if fvg and gap >= p.min_fvg_atr_fraction * a[i]:
                zone = (h[i-2], lo[i]) if side == 1 else (h[i], lo[i-2])
                zone_type = "FVG"
            else:
                # Candidate OB is the immediately preceding opposite-colour candle.
                j = i - 1
                opposite = c[j] < o[j] if side == 1 else c[j] > o[j]
                if not opposite:
                    continue
                zone = (lo[j], h[j])
                zone_type = "OB"
            pending = {"break_i": i, "zone": (float(min(zone)), float(max(zone))),
                       "sweep_level": swept_state["sweep_level"],
                       "sweep_extreme": swept_state["sweep_extreme"],
                       "break_type": break_type, "zone_type": zone_type}
            swept_state = None
    return pd.DataFrame(rows, columns=COLUMNS).sort_values("time_ns", kind="stable").reset_index(drop=True) if rows else pd.DataFrame(columns=COLUMNS)
