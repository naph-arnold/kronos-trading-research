"""Independent streaming SMR-1 forward-test arms.

Arm A: M1 MSB -> M1 retest.
Arm B: same M1 MSB -> completed M5 same-direction swing confirmation -> M1 retest.

This module is paper-signal generation only. It has no broker/order API and does
not calculate fills or P&L. It consumes completed UTC bars in chronological order.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from trading.marketdata import Bar

NY = ZoneInfo("America/New_York")
Side = Literal["long", "short"]
Arm = Literal["A", "B"]


@dataclass(frozen=True)
class ForwardParams:
    opening_range_minutes: int = 60
    execution_minutes: int = 120
    swing_left: int = 2
    swing_right: int = 2
    minimum_body_fraction: float = 0.55
    retest_expiry_bars: int = 20
    m5_confirmation_expiry_bars: int = 4
    stop_buffer: float = 0.20
    minimum_reward_to_risk: float = 2.3


@dataclass(frozen=True)
class ForwardEvent:
    arm: Arm
    kind: str
    time: datetime
    session: str
    side: Side | None = None
    level: float | None = None
    reason: str | None = None


@dataclass(frozen=True)
class PaperSignal:
    arm: Arm
    session: str
    side: Side
    signal_time: datetime
    entry_reference: float
    stop: float
    target: float
    or_high: float
    or_low: float
    broken_level: float
    entry_zone: tuple[float, float]


@dataclass
class _Pending:
    side: Side
    level: float
    zone_low: float
    zone_high: float
    age: int = 0
    m5_wait_bars: int = 0
    m5_confirmed: bool = False
    msb_time: datetime | None = None


@dataclass
class _Session:
    name: str
    start: datetime
    or_end: datetime
    execution_end: datetime
    bars: list[Bar] = field(default_factory=list)
    or_high: float | None = None
    or_low: float | None = None
    pending: _Pending | None = None
    msb_seen: bool = False
    traded: bool = False


class SMR1ForwardArms:
    """Streaming paired experiment with independent A/B session state."""

    def __init__(self, params: ForwardParams = ForwardParams()):
        self.params = params
        self.sessions: dict[str, dict[str, _Session]] = {"A": {}, "B": {}}
        self.last_m1: datetime | None = None
        self.last_m5: datetime | None = None
        self.m5_bars: list[Bar] = []
        self.day_trades: dict[tuple[str, str], int] = {}
        self.events: list[ForwardEvent] = []

    @staticmethod
    def _session_start(moment: datetime, start_time: time) -> datetime:
        local = moment.astimezone(NY)
        candidate = datetime.combine(local.date(), start_time, tzinfo=NY)
        if local < candidate:
            candidate -= timedelta(days=1)
        return candidate

    def _active_session(self, moment: datetime) -> tuple[str, datetime] | None:
        local = moment.astimezone(NY)
        if local.weekday() >= 5:
            return None
        candidates = []
        for name, start_time in (("tokyo", time(19, 0)), ("newyork", time(8, 0))):
            start = self._session_start(moment, start_time)
            end = start + timedelta(minutes=self.params.opening_range_minutes +
                                    self.params.execution_minutes)
            if start <= moment < end:
                candidates.append((name, start))
        return max(candidates, key=lambda x: x[1]) if candidates else None

    def _state(self, arm: Arm, moment: datetime) -> _Session | None:
        active = self._active_session(moment)
        if active is None:
            return None
        name, start = active
        key = f"{name}:{start.astimezone(NY).date().isoformat()}"
        if key not in self.sessions[arm]:
            self.sessions[arm][key] = _Session(
                name, start,
                start + timedelta(minutes=self.params.opening_range_minutes),
                start + timedelta(minutes=self.params.opening_range_minutes +
                                  self.params.execution_minutes))
        return self.sessions[arm][key]

    @staticmethod
    def _body_fraction(bar: Bar) -> float:
        span = float(bar.high - bar.low)
        return 0.0 if span <= 0 else abs(float(bar.close - bar.open)) / span

    def _swings(self, bars: list[Bar]) -> tuple[float | None, float | None]:
        p = self.params
        if len(bars) < p.swing_left + p.swing_right + 1:
            return None, None
        window = bars[-(p.swing_left + p.swing_right + 1):]
        pivot = window[p.swing_left]
        others = window[:p.swing_left] + window[p.swing_left + 1:]
        high = float(pivot.high) if all(pivot.high > b.high for b in others) else None
        low = float(pivot.low) if all(pivot.low < b.low for b in others) else None
        return high, low

    def _latest_confirmed_m5_swings(self) -> tuple[float | None, float | None]:
        """Find the latest pivots confirmed using only bars closed before the current M5 bar."""
        left, right = self.params.swing_left, self.params.swing_right
        bars = self.m5_bars[:-1]
        latest_high = latest_low = None
        for pivot_idx in range(left, len(bars) - right):
            window = bars[pivot_idx - left:pivot_idx + right + 1]
            pivot = bars[pivot_idx]
            others = window[:left] + window[left + 1:]
            if all(pivot.high > item.high for item in others):
                latest_high = float(pivot.high)
            if all(pivot.low < item.low for item in others):
                latest_low = float(pivot.low)
        return latest_high, latest_low

    def on_m5(self, bar: Bar) -> list[ForwardEvent]:
        bar.validate()
        if bar.symbol != "XAUUSD" or bar.interval != "5m":
            raise ValueError("Forward M5 processor accepts completed XAUUSD 5m bars only")
        if self.last_m5 is not None and bar.close_time <= self.last_m5:
            raise ValueError("M5 bars must arrive once in chronological order")
        self.last_m5 = bar.close_time
        self.m5_bars.append(bar)
        self.m5_bars = self.m5_bars[-(self.params.swing_left + self.params.swing_right + 12):]
        emitted: list[ForwardEvent] = []
        for state in self.sessions["B"].values():
                pending = state.pending
                if pending is None or pending.m5_confirmed:
                    continue
                if pending.msb_time is None or bar.close_time <= pending.msb_time:
                    continue
                pending.m5_wait_bars += 1
                high, low = self._latest_confirmed_m5_swings()
                bullish = float(bar.close) > float(bar.open)
                bearish = float(bar.close) < float(bar.open)
                accepted = ((pending.side == "long" and bullish and high is not None and float(bar.close) > high)
                            or (pending.side == "short" and bearish and low is not None and float(bar.close) < low))
                opposite = ((pending.side == "long" and bearish and low is not None and float(bar.close) < low)
                            or (pending.side == "short" and bullish and high is not None and float(bar.close) > high))
                if accepted:
                    pending.m5_confirmed = True
                    event = ForwardEvent("B", "m5_confirmed", bar.close_time, state.name,
                                         pending.side, float(bar.close), "same_direction_body_close")
                    self.events.append(event)
                    emitted.append(event)
                elif opposite:
                    state.pending = None
                    event = ForwardEvent("B", "m5_rejected", bar.close_time, state.name,
                                         pending.side, float(bar.close), "opposite_direction_break")
                    self.events.append(event)
                    emitted.append(event)
                elif pending.m5_wait_bars >= self.params.m5_confirmation_expiry_bars:
                    state.pending = None
                    event = ForwardEvent("B", "m5_rejected", bar.close_time, state.name,
                                         pending.side, None, "confirmation_expired")
                    self.events.append(event)
                    emitted.append(event)
        return emitted

    def on_m1(self, bar: Bar, *, h4_m15_gate_passed: bool,
              prior_session_high: float, prior_session_low: float) -> list[PaperSignal]:
        bar.validate()
        if bar.symbol != "XAUUSD" or bar.interval != "1m":
            raise ValueError("Forward M1 processor accepts completed XAUUSD 1m bars only")
        if self.last_m1 is not None and bar.close_time <= self.last_m1:
            raise ValueError("M1 bars must arrive once in chronological order")
        self.last_m1 = bar.close_time
        if not h4_m15_gate_passed:
            return []
        moment = bar.close_time - timedelta(microseconds=1)
        signals: list[PaperSignal] = []
        for arm in ("A", "B"):
            state = self._state(arm, moment)
            if state is None or state.traded:
                continue
            day = state.start.astimezone(NY).date().isoformat()
            day_count_key = (arm, day)
            if self.day_trades.get(day_count_key, 0) >= 2:
                continue
            if state.bars and bar.open_time != state.bars[-1].close_time:
                state.bars.clear()
                state.pending = None
            state.bars.append(bar)
            state.bars = state.bars[-(self.params.swing_left + self.params.swing_right + 10):]
            if bar.close_time <= state.or_end:
                state.or_high = max(state.or_high or float(bar.high), float(bar.high))
                state.or_low = min(state.or_low or float(bar.low), float(bar.low))
                continue
            if state.or_high is None or state.or_low is None or bar.close_time > state.execution_end:
                continue
            pending = state.pending
            if pending is not None:
                pending.age += 1
                if pending.age > self.params.retest_expiry_bars:
                    state.pending = None
                    self._emit(ForwardEvent(arm, "retest_expired", bar.close_time, state.name, pending.side))
                    continue
                if arm == "B" and not pending.m5_confirmed:
                    continue
                touched = float(bar.low) <= pending.zone_high and float(bar.high) >= pending.zone_low
                confirmed = ((pending.side == "long" and float(bar.close) > pending.zone_high and bar.close > bar.open)
                             or (pending.side == "short" and float(bar.close) < pending.zone_low and bar.close < bar.open))
                if not (touched and confirmed):
                    continue
                entry = float(bar.close)
                stop = (min(float(bar.low), pending.zone_low) - self.params.stop_buffer
                        if pending.side == "long" else
                        max(float(bar.high), pending.zone_high) + self.params.stop_buffer)
                risk = abs(entry - stop)
                target = prior_session_high if pending.side == "long" else prior_session_low
                reward = target - entry if pending.side == "long" else entry - target
                if risk <= 0 or reward / risk < self.params.minimum_reward_to_risk:
                    state.pending = None
                    self._emit(ForwardEvent(arm, "setup_rejected", bar.close_time, state.name,
                                            pending.side, None, "target_below_minimum_2_3R"))
                    continue
                state.traded = True
                self.day_trades[day_count_key] = self.day_trades.get(day_count_key, 0) + 1
                signal = PaperSignal(arm, state.name, pending.side, bar.close_time, entry,
                                     stop, target, state.or_high, state.or_low, pending.level,
                                     (pending.zone_low, pending.zone_high))
                signals.append(signal)
                self._emit(ForwardEvent(arm, "paper_signal", bar.close_time, state.name,
                                        pending.side, entry))
                continue
            # Only the first structural M1 MSB in the execution window is considered.
            # Lock the session as soon as that first MSB is identified, even when its
            # close is outside the OR; later MSBs must not become replacement entries.
            if state.msb_seen:
                continue
            if self._body_fraction(bar) < self.params.minimum_body_fraction:
                continue
            swing_high, swing_low = self._swings(state.bars[:-1])
            if swing_high is not None and float(bar.close) > swing_high and bar.close > bar.open:
                side: Side = "long"
                level = swing_high
            elif swing_low is not None and float(bar.close) < swing_low and bar.close < bar.open:
                side = "short"
                level = swing_low
            else:
                continue
            state.msb_seen = True
            if not (state.or_low < float(bar.close) < state.or_high):
                self._emit(ForwardEvent(
                    arm, "m1_msb_rejected", bar.close_time, state.name, side, float(bar.close),
                    "msb_close_outside_opening_range",
                ))
                continue
            body_low, body_high = sorted((float(bar.open), float(bar.close)))
            state.pending = _Pending(side, level, min(level, body_low), max(level, body_high),
                                     msb_time=bar.close_time)
            self._emit(ForwardEvent(arm, "m1_msb", bar.close_time, state.name, side, level))
        return signals

    def _emit(self, event: ForwardEvent) -> None:
        self.events.append(event)
