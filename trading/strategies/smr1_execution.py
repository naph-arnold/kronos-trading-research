"""SMR-1 session execution: one-hour opening range, then two-hour M1 MSB/retest.

No broker or order-routing interface. Caller must enforce the H4 sweep and M15
confirmation gates before accepting a signal from this execution module.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from trading.marketdata import Bar

NY = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class SessionSpec:
    name: str
    start: time


SESSIONS = (
    SessionSpec("tokyo", time(19, 0)),
    SessionSpec("newyork", time(8, 0)),
)


@dataclass(frozen=True)
class ExecutionParams:
    opening_range_minutes: int = 60
    execution_minutes: int = 120
    swing_left: int = 2
    swing_right: int = 2
    retest_expiry_bars: int = 20
    minimum_body_fraction: float = 0.55
    stop_buffer: float = 0.20
    reward_to_risk: float = 2.3


@dataclass(frozen=True)
class ExecutionSignal:
    session: str
    side: str
    signal_time: datetime
    entry_reference: float
    stop: float
    minimum_target: float
    or_high: float
    or_low: float
    broken_level: float
    entry_zone: tuple[float, float]
    entry_type: str


@dataclass
class _PendingMSB:
    side: str
    level: float
    zone_low: float
    zone_high: float
    zone_type: str
    age: int = 0


@dataclass
class _SessionState:
    key: str
    session: str
    start: datetime
    or_end: datetime
    execution_end: datetime
    bars: list[Bar]
    or_high: float | None = None
    or_low: float | None = None
    pending: _PendingMSB | None = None
    traded: bool = False
    msb_seen: bool = False


class SMR1SessionExecution:
    """First clean M1 MSB inside ORH/ORL, followed by a retest in next 120 minutes.

    The MSB is a close beyond a confirmed local M1 swing, with a minimum body
    fraction. The MSB candle's close must be strictly between ORL and ORH.
    Wicks may sweep outside the range and return inside. Retest can touch the
    broken level or the displacement candle's OB/BB proxy.
    """

    def __init__(self, params: ExecutionParams = ExecutionParams()):
        self.params = params
        self.states: dict[str, _SessionState] = {}
        self._day_trades: dict[str, int] = {}

    @staticmethod
    def _session_start(moment: datetime, spec: SessionSpec) -> datetime:
        local = moment.astimezone(NY)
        candidate = datetime.combine(local.date(), spec.start, tzinfo=NY)
        if local < candidate:
            candidate -= timedelta(days=1)
        return candidate

    def _active_spec(self, moment: datetime):
        local = moment.astimezone(NY)
        if local.weekday() >= 5:
            return None
        candidates = []
        for spec in SESSIONS:
            start = self._session_start(moment, spec)
            end = start + timedelta(minutes=self.params.opening_range_minutes +
                                   self.params.execution_minutes)
            if start <= moment < end:
                candidates.append((start, spec))
        return max(candidates, key=lambda item: item[0]) if candidates else None

    @staticmethod
    def _key(start: datetime) -> str:
        return start.astimezone(NY).strftime("%Y-%m-%d")

    def _state_for(self, moment: datetime) -> _SessionState | None:
        active = self._active_spec(moment)
        if active is None:
            return None
        start, spec = active
        key = f"{spec.name}:{self._key(start)}"
        if key not in self.states:
            self.states[key] = _SessionState(
                key, spec.name, start,
                start + timedelta(minutes=self.params.opening_range_minutes),
                start + timedelta(minutes=self.params.opening_range_minutes +
                                  self.params.execution_minutes), [])
        return self.states[key]

    @staticmethod
    def _body_fraction(bar: Bar) -> float:
        span = float(bar.high - bar.low)
        return 0.0 if span <= 0 else abs(float(bar.close - bar.open)) / span

    def _confirmed_swings(self, bars: list[Bar]):
        left = self.params.swing_left
        right = self.params.swing_right
        if len(bars) < left + right + 1:
            return None, None
        window = bars[-(left + right + 1):]
        pivot = window[left]
        others = window[:left] + window[left + 1:]
        high = float(pivot.high) if all(pivot.high > b.high for b in others) else None
        low = float(pivot.low) if all(pivot.low < b.low for b in others) else None
        return high, low

    def update(self, bar: Bar, *, h4_m15_gate_passed: bool,
               prior_session_high: float, prior_session_low: float) -> ExecutionSignal | None:
        bar.validate()
        if bar.interval != "1m":
            raise ValueError("SMR-1 session execution requires closed M1 bars")
        if not h4_m15_gate_passed:
            return None
        state = self._state_for(bar.close_time - timedelta(microseconds=1))
        if state is None or state.traded:
            return None
        day_key = state.start.astimezone(NY).strftime("%Y-%m-%d")
        if self._day_trades.get(day_key, 0) >= 2:
            return None
        if state.bars and bar.open_time != state.bars[-1].close_time:
            # Reset local swing context across missing M1 data; never bridge a gap.
            state.bars.clear()
            state.pending = None
        state.bars.append(bar)
        state.bars = state.bars[-(self.params.swing_left + self.params.swing_right + 10):]

        if bar.close_time <= state.or_end:
            state.or_high = max(state.or_high or float(bar.high), float(bar.high))
            state.or_low = min(state.or_low or float(bar.low), float(bar.low))
            return None
        if bar.close_time <= state.or_end or state.or_high is None or state.or_low is None:
            return None
        if bar.close_time > state.execution_end:
            return None

        # Resolve a pending retest first; only the first clean MSB is eligible.
        pending = state.pending
        if pending is not None:
            pending.age += 1
            if pending.age > self.params.retest_expiry_bars:
                state.pending = None
            else:
                lo, hi, close = float(bar.low), float(bar.high), float(bar.close)
                touched = lo <= pending.zone_high and hi >= pending.zone_low
                confirmed = (pending.side == "long" and close > pending.zone_high and bar.close > bar.open) or (
                    pending.side == "short" and close < pending.zone_low and bar.close < bar.open)
                if touched and confirmed:
                    entry = close
                    stop = (min(float(bar.low), pending.zone_low) - self.params.stop_buffer
                            if pending.side == "long" else
                            max(float(bar.high), pending.zone_high) + self.params.stop_buffer)
                    risk = abs(entry - stop)
                    if risk <= 0:
                        state.pending = None
                        return None
                    # Require the relevant prior-session liquidity target to offer >= 2.3R.
                    liquidity_target = prior_session_high if pending.side == "long" else prior_session_low
                    reward = (liquidity_target - entry if pending.side == "long" else entry - liquidity_target)
                    if reward / risk < self.params.reward_to_risk:
                        state.pending = None
                        return None
                    state.traded = True
                    self._day_trades[day_key] = self._day_trades.get(day_key, 0) + 1
                    return ExecutionSignal(
                        state.session, pending.side, bar.close_time, entry, stop,
                        liquidity_target, state.or_high, state.or_low, pending.level,
                        (pending.zone_low, pending.zone_high), pending.zone_type)
            return None

        if state.msb_seen:
            return None

        # MSB itself must close strictly inside OR. A wick may poke outside and reclaim.
        close = float(bar.close)
        if not (state.or_low < close < state.or_high):
            return None
        if self._body_fraction(bar) < self.params.minimum_body_fraction:
            return None
        swing_high, swing_low = self._confirmed_swings(state.bars[:-1])
        if swing_high is not None and close > swing_high and bar.close > bar.open:
            side, level = "long", swing_high
        elif swing_low is not None and close < swing_low and bar.close < bar.open:
            side, level = "short", swing_low
        else:
            return None

        # Displacement candle body is the OB/BB proxy; broken level remains an alternate retest.
        body_low = min(float(bar.open), float(bar.close))
        body_high = max(float(bar.open), float(bar.close))
        state.pending = _PendingMSB(side, level, min(level, body_low),
                                    max(level, body_high), "OB/BB-or-level")
        state.msb_seen = True
        return None
