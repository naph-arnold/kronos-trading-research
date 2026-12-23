"""SMR-1 XAUUSD multi-timeframe research signal engine.

Research-only: consumes completed UTC H4, M15 and M1 bars and emits signal
descriptions. It has no broker, order, or execution interface.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from trading.marketdata import Bar

NY = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class SMR1Params:
    m15_structure_lookback: int = 8
    m1_fvg_expiry_bars: int = 20
    stop_buffer: float = 0.20
    reward_to_risk: float = 2.0
    session_start_et: time = time(8, 0)
    session_end_et: time = time(11, 0)


@dataclass(frozen=True)
class SMR1Signal:
    side: str
    signal_time: datetime
    entry_reference: float
    stop: float
    target: float
    h4_sweep_extreme: float
    m15_structure_level: float
    m1_fvg: tuple[float, float]


@dataclass
class _SweepState:
    side: str
    extreme: float
    structure_level: float
    h4_close_time: datetime
    mss_confirmed: bool = False


@dataclass
class _FVG:
    side: str
    low: float
    high: float
    created_at: datetime
    age: int = 0


class SMR1:
    """H4 sweep -> M15 close-confirmed structure shift -> M1 FVG retest.

    A bullish H4 sweep takes the previous completed H4 low and closes back above
    it. Bearish is mirrored. M15 MSS requires a completed close beyond the
    recent completed M15 range. M1 FVGs use a three-candle gap and are only
    eligible for retest after their creation candle has closed.
    """

    strategy_id = "xau-smr1-m1"
    version = "1.0.0"

    def __init__(self, params: SMR1Params = SMR1Params()):
        self.params = params
        self._last_h4: datetime | None = None
        self._last_m15: datetime | None = None
        self._last_m1: datetime | None = None
        self._h4_previous: Bar | None = None
        self._sweep: _SweepState | None = None
        self._m15: list[Bar] = []
        self._m1: list[Bar] = []
        self._fvg: _FVG | None = None

    @staticmethod
    def _closed_at_or_before(bar: Bar, cutoff: datetime, interval: str) -> bool:
        return bar.interval == interval and bar.close_time <= cutoff

    def _in_session(self, moment: datetime) -> bool:
        local = moment.astimezone(NY)
        t = local.timetz().replace(tzinfo=None)
        return self.params.session_start_et <= t < self.params.session_end_et and local.weekday() < 5

    def update(self, *, m1: Bar, h4_closed: Bar | None,
               m15_closed: Bar | None) -> SMR1Signal | None:
        """Process one newly closed M1 bar plus latest newly closed HTF bars.

        Caller must pass only broker-verified, completed HTF bars. Duplicate or
        out-of-order bars are ignored; future/unfinished HTF bars are rejected.
        """
        m1.validate()
        if m1.interval != "1m" or (self._last_m1 and m1.close_time <= self._last_m1):
            return None
        cutoff = m1.close_time

        if h4_closed is not None:
            h4_closed.validate()
            if not self._closed_at_or_before(h4_closed, cutoff, "4h"):
                raise ValueError("H4 input is unfinished or not H4")
            if self._last_h4 is None or h4_closed.close_time > self._last_h4:
                self._on_h4(h4_closed)

        if m15_closed is not None:
            m15_closed.validate()
            if not self._closed_at_or_before(m15_closed, cutoff, "15m"):
                raise ValueError("M15 input is unfinished or not M15")
            if self._last_m15 is None or m15_closed.close_time > self._last_m15:
                self._on_m15(m15_closed)

        self._last_m1 = cutoff
        self._m1.append(m1)
        self._m1 = self._m1[-3:]
        if self._sweep is None or not self._sweep.mss_confirmed or not self._in_session(cutoff):
            return None

        signal = self._on_m1(m1)
        return signal

    def _on_h4(self, bar: Bar) -> None:
        previous = self._h4_previous
        self._last_h4 = bar.close_time
        if previous is not None:
            # Liquidity sweep must trade beyond previous H4 liquidity and close back inside.
            if float(bar.low) < float(previous.low) and float(bar.close) > float(previous.low):
                self._sweep = _SweepState("long", float(bar.low), float(previous.high), bar.close_time)
                self._fvg = None
            elif float(bar.high) > float(previous.high) and float(bar.close) < float(previous.high):
                self._sweep = _SweepState("short", float(bar.high), float(previous.low), bar.close_time)
                self._fvg = None
        self._h4_previous = bar

    def _on_m15(self, bar: Bar) -> None:
        self._last_m15 = bar.close_time
        self._m15.append(bar)
        lookback = self.params.m15_structure_lookback
        if self._sweep is None or len(self._m15) < lookback + 1:
            return
        # Exclude the current candle from the reference range.
        prior = self._m15[-(lookback + 1):-1]
        if self._sweep.side == "long":
            level = max(float(b.high) for b in prior)
            if float(bar.close) > level and bar.close_time > self._sweep.h4_close_time:
                self._sweep.structure_level = level
                self._sweep.mss_confirmed = True
        else:
            level = min(float(b.low) for b in prior)
            if float(bar.close) < level and bar.close_time > self._sweep.h4_close_time:
                self._sweep.structure_level = level
                self._sweep.mss_confirmed = True
        self._m15 = self._m15[-(lookback + 1):]

    def _on_m1(self, bar: Bar) -> SMR1Signal | None:
        p, sweep = self.params, self._sweep
        if sweep is None or len(self._m1) < 3:
            return None
        a, _, c = self._m1[-3:]
        # FVG created by three completed candles; displacement candle must agree with direction.
        if sweep.side == "long" and c.close > c.open and float(c.low) > float(a.high):
            self._fvg = _FVG("long", float(a.high), float(c.low), c.close_time)
            return None
        if sweep.side == "short" and c.close < c.open and float(c.high) < float(a.low):
            self._fvg = _FVG("short", float(c.high), float(a.low), c.close_time)
            return None

        zone = self._fvg
        if zone is None or bar.close_time <= zone.created_at:
            return None
        zone.age += 1
        if zone.age > p.m1_fvg_expiry_bars:
            self._fvg = None
            return None

        lo, hi, close = float(bar.low), float(bar.high), float(bar.close)
        touched = lo <= zone.high and hi >= zone.low
        if not touched:
            return None
        if zone.side == "long" and close > zone.high and bar.close > bar.open:
            entry, stop = close, sweep.extreme - p.stop_buffer
            risk = entry - stop
            if risk <= 0:
                self._fvg = None
                return None
            result = SMR1Signal("long", bar.close_time, entry, stop,
                                entry + p.reward_to_risk * risk, sweep.extreme,
                                sweep.structure_level, (zone.low, zone.high))
        elif zone.side == "short" and close < zone.low and bar.close < bar.open:
            entry, stop = close, sweep.extreme + p.stop_buffer
            risk = stop - entry
            if risk <= 0:
                self._fvg = None
                return None
            result = SMR1Signal("short", bar.close_time, entry, stop,
                                entry - p.reward_to_risk * risk, sweep.extreme,
                                sweep.structure_level, (zone.low, zone.high))
        else:
            return None
        # One signal per H4 sweep; downstream paper executor must fill on a later quote.
        self._sweep = None
        self._fvg = None
        return result
