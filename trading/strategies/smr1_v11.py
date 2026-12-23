"""SMR-1 V1.1: M5 liquidity sweep/MSS with M1 FVG-retouch refinement.
Research/shadow only; no broker or order-routing interface.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo
from trading.marketdata import Bar

NY = ZoneInfo("America/New_York")
D = Decimal

@dataclass(frozen=True)
class SMR1V11Params:
    opening_range_minutes: int = 60
    execution_minutes: int = 120
    m5_swing_left: int = 2
    m5_swing_right: int = 2
    minimum_m5_body_fraction: Decimal = D("0.55")
    m1_fvg_expiry_bars: int = 20
    stop_buffer: Decimal = D("0.20")
    reward_to_risk: Decimal = D("2.3")
    max_trades_per_session: int = 1
    max_trades_per_new_york_day: int = 2

    def validate(self):
        if (self.opening_range_minutes, self.execution_minutes) != (60, 120):
            raise ValueError("SMR-1 requires a 60-minute OR and 120-minute execution window")
        if self.m5_swing_left < 1 or self.m5_swing_right < 1:
            raise ValueError("M5 swing confirmation requires bars on both sides")
        if not D("0") < self.minimum_m5_body_fraction <= D("1"):
            raise ValueError("minimum_m5_body_fraction must be in (0, 1]")
        if self.m1_fvg_expiry_bars < 1 or self.stop_buffer < 0:
            raise ValueError("Invalid FVG expiry or stop buffer")
        if self.reward_to_risk < D("2.3"):
            raise ValueError("Target cannot be below 2.3R")
        if self.max_trades_per_session != 1 or self.max_trades_per_new_york_day != 2:
            raise ValueError("Limits are fixed at one trade/session and two trades/New York day")

@dataclass(frozen=True)
class SMR1V11Signal:
    session: str
    side: str
    signal_time: datetime
    entry: Decimal
    stop: Decimal
    target: Decimal
    risk_per_unit: Decimal
    or_high: Decimal
    or_low: Decimal
    sweep_extreme: Decimal
    mss_level: Decimal
    fvg_low: Decimal
    fvg_high: Decimal

@dataclass
class _FVG:
    side: str
    low: Decimal
    high: Decimal
    created_at: datetime
    age: int = 0

@dataclass
class _Session:
    key: str
    name: str
    start: datetime
    or_end: datetime
    execution_end: datetime
    or_high: Decimal | None = None
    or_low: Decimal | None = None
    or_bars_count: int = 0
    last_m1_close: datetime | None = None
    confirmed_swing_high: Decimal | None = None
    confirmed_swing_low: Decimal | None = None
    m1_bars: list[Bar] = field(default_factory=list)
    m5_bars: list[Bar] = field(default_factory=list)
    sweep_side: str | None = None
    sweep_extreme: Decimal | None = None
    mss_confirmed: bool = False
    mss_level: Decimal | None = None
    fvg: _FVG | None = None
    traded: bool = False
    invalidated: bool = False

class SMR1V11:
    """OR sweep -> M5 confirmed swing break -> M1 FVG retest."""

    strategy_id = "xau-smr1-v11"
    version = "1.1.0"

    def __init__(self, params: SMR1V11Params = SMR1V11Params()):
        params.validate()
        self.params = params
        self.sessions: dict[str, _Session] = {}
        self._last_m1: datetime | None = None
        self._last_m5: datetime | None = None
        self._day_trades: dict[str, int] = {}

    @staticmethod
    def _session_start(moment: datetime, start: time) -> datetime:
        local = moment.astimezone(NY)
        candidate = datetime.combine(local.date(), start, tzinfo=NY)
        return candidate if local >= candidate else candidate - timedelta(days=1)

    def _active_session(self, moment: datetime):
        local = moment.astimezone(NY)
        if local.weekday() >= 5:
            return None
        active = []
        for name, start_time in (("tokyo", time(19, 0)), ("newyork", time(8, 0))):
            start = self._session_start(moment, start_time)
            end = start + timedelta(minutes=180)
            if start <= moment < end:
                active.append((start, name))
        return max(active, key=lambda x: x[0]) if active else None

    def _state(self, moment: datetime) -> _Session | None:
        active = self._active_session(moment)
        if active is None:
            return None
        start, name = active
        key = f"{name}:{start.astimezone(NY):%Y-%m-%d}"
        if key not in self.sessions:
            self.sessions[key] = _Session(
                key, name, start, start + timedelta(minutes=60),
                start + timedelta(minutes=180))
        return self.sessions[key]

    @staticmethod
    def _body_fraction(bar: Bar) -> Decimal:
        span = bar.high - bar.low
        return D("0") if span <= 0 else abs(bar.close - bar.open) / span

    def update(self, *, m1: Bar, m5_closed: Bar | None = None) -> SMR1V11Signal | None:
        m1.validate()
        if m1.interval != "1m":
            raise ValueError("SMR-1 V1.1 requires closed M1 input")
        if self._last_m1 is not None and m1.close_time <= self._last_m1:
            return None
        state = self._state(m1.close_time - timedelta(microseconds=1))
        self._last_m1 = m1.close_time

        signal = None
        if state is not None and not state.invalidated and not state.traded:
            if state.last_m1_close is not None and m1.open_time != state.last_m1_close:
                state.m1_bars.clear()
                state.fvg = None
                state.invalidated = True
            state.last_m1_close = m1.close_time
            if state.invalidated:
                pass
            elif m1.close_time <= state.or_end:
                expected_open = state.start + timedelta(minutes=state.or_bars_count)
                if m1.open_time != expected_open:
                    state.invalidated = True
                else:
                    state.or_high = m1.high if state.or_high is None else max(state.or_high, m1.high)
                    state.or_low = m1.low if state.or_low is None else min(state.or_low, m1.low)
                    state.or_bars_count += 1
            elif m1.close_time <= state.execution_end:
                if state.or_bars_count != self.params.opening_range_minutes:
                    state.invalidated = True
                elif state.or_high is not None and state.or_low is not None:
                    signal = self._process_m1(state, m1)

        if m5_closed is not None:
            m5_closed.validate()
            if m5_closed.interval != "5m":
                raise ValueError("M5 confirmation input must be 5m")
            if m5_closed.symbol != m1.symbol or m5_closed.close_time != m1.close_time:
                raise ValueError("M5 confirmation must match the current M1 symbol and close time")
            if self._last_m5 is None or m5_closed.close_time > self._last_m5:
                self._last_m5 = m5_closed.close_time
                m5_state = self._state(m5_closed.close_time - timedelta(microseconds=1))
                if (m5_state is not None and not m5_state.invalidated and not m5_state.traded
                        and m5_state.or_high is not None and m5_state.or_low is not None
                        and m5_closed.close_time > m5_state.or_end
                        and m5_closed.close_time <= m5_state.execution_end):
                    self._process_m5(m5_state, m5_closed)
        return signal

    def _process_m5(self, state: _Session, bar: Bar) -> None:
        if state.m5_bars and bar.open_time != state.m5_bars[-1].close_time:
            state.m5_bars.clear()
            state.invalidated = True
            return
        state.m5_bars.append(bar)
        state.m5_bars = state.m5_bars[-(self.params.m5_swing_left + self.params.m5_swing_right + 12):]
        if state.sweep_side is None:
            swept_low = bar.low < state.or_low and state.or_low < bar.close < state.or_high
            swept_high = bar.high > state.or_high and state.or_low < bar.close < state.or_high
            if swept_low and swept_high:
                state.invalidated = True
            elif swept_low:
                state.sweep_side, state.sweep_extreme = "long", bar.low
            elif swept_high:
                state.sweep_side, state.sweep_extreme = "short", bar.high
            return
        if state.mss_confirmed:
            return
        left, right = self.params.m5_swing_left, self.params.m5_swing_right
        width = left + right + 1
        if len(state.m5_bars) < width or self._body_fraction(bar) < self.params.minimum_m5_body_fraction:
            return
        # Confirm the pivot using bars that closed BEFORE the current break candle.
        # The break candle must never be counted as a right-side pivot-confirmation bar.
        prior = state.m5_bars[:-1]
        if len(prior) >= width:
            pivot_index = len(prior) - right - 1
            pivot = prior[pivot_index]
            others = prior[pivot_index - left:pivot_index] + prior[pivot_index + 1:pivot_index + right + 1]
            if all(pivot.high > x.high for x in others):
                state.confirmed_swing_high = pivot.high
            if all(pivot.low < x.low for x in others):
                state.confirmed_swing_low = pivot.low
        inside = state.or_low < bar.close < state.or_high
        if state.sweep_side == "long" and state.confirmed_swing_high is not None and bar.close > state.confirmed_swing_high:
            if not inside or bar.close <= bar.open:
                state.invalidated = True
            else:
                state.mss_confirmed, state.mss_level = True, state.confirmed_swing_high
        elif state.sweep_side == "short" and state.confirmed_swing_low is not None and bar.close < state.confirmed_swing_low:
            if not inside or bar.close >= bar.open:
                state.invalidated = True
            else:
                state.mss_confirmed, state.mss_level = True, state.confirmed_swing_low

    def _process_m1(self, state: _Session, bar: Bar) -> SMR1V11Signal | None:
        if not state.mss_confirmed:
            return None
        if state.m1_bars and bar.open_time != state.m1_bars[-1].close_time:
            state.m1_bars.clear()
            state.fvg = None
            state.invalidated = True
            return None
        state.m1_bars.append(bar)
        state.m1_bars = state.m1_bars[-3:]
        if len(state.m1_bars) < 3:
            return None
        first, _, current = state.m1_bars
        if state.fvg is None:
            if state.sweep_side == "long" and current.close > current.open and current.low > first.high:
                state.fvg = _FVG("long", first.high, current.low, current.close_time)
            elif state.sweep_side == "short" and current.close < current.open and current.high < first.low:
                state.fvg = _FVG("short", current.high, first.low, current.close_time)
            return None
        zone = state.fvg
        if bar.close_time <= zone.created_at:
            return None
        zone.age += 1
        if zone.age > self.params.m1_fvg_expiry_bars:
            state.fvg = None
            state.invalidated = True
            return None
        touched = bar.low <= zone.high and bar.high >= zone.low
        directional = (zone.side == "long" and bar.close > zone.high and bar.close > bar.open) or (
            zone.side == "short" and bar.close < zone.low and bar.close < bar.open)
        if not touched or not directional:
            return None
        assert state.sweep_extreme is not None and state.mss_level is not None
        entry = bar.close
        stop = state.sweep_extreme - self.params.stop_buffer if zone.side == "long" else (
            state.sweep_extreme + self.params.stop_buffer)
        risk = entry - stop if zone.side == "long" else stop - entry
        if risk <= 0:
            state.fvg = None
            return None
        target = entry + self.params.reward_to_risk * risk if zone.side == "long" else (
            entry - self.params.reward_to_risk * risk)
        day = state.start.astimezone(NY).strftime("%Y-%m-%d")
        if self._day_trades.get(day, 0) >= self.params.max_trades_per_new_york_day:
            return None
        state.traded = True
        self._day_trades[day] = self._day_trades.get(day, 0) + 1
        return SMR1V11Signal(state.name, zone.side, bar.close_time, entry, stop, target, risk,
                             state.or_high, state.or_low, state.sweep_extreme, state.mss_level,
                             zone.low, zone.high)


class SMR1V11Shadow:
    """HistoryView-compatible callable for a ShadowEngine configured with interval=1m."""

    def __init__(self, *, tick_size: Decimal = D("0.01"), dataset_id: str = "smr1-v11-shadow",
                 params: SMR1V11Params = SMR1V11Params()):
        from trading.common import MARKET_SYMBOLS, Market
        from trading.indicators import round_price
        from trading.signals import TradeSignal
        params.validate()
        self.params, self.tick, self.dataset_id = params, tick_size, dataset_id
        self.engine = SMR1V11(params)
        self._processed = 0
        self._bucket: list[Bar] = []
        self._round_price, self._TradeSignal = round_price, TradeSignal
        self._market = Market.XAUUSD_MT5
        self._symbol = MARKET_SYMBOLS[self._market]
        self.signals_emitted = 0

    def __call__(self, history):
        from trading.common import Side
        result = None
        for index in range(self._processed, len(history)):
            bar = history[index]
            if bar.interval != "1m":
                raise ValueError("SMR-1 V1.1 shadow adapter requires a 1m ShadowEngine")
            minute = (bar.open_time.minute // 5) * 5
            bucket_start = bar.open_time.replace(minute=minute, second=0, microsecond=0)
            if self._bucket and (bar.open_time != self._bucket[-1].close_time or
                                 bucket_start != self._bucket[0].open_time):
                self._bucket.clear()
            self._bucket.append(bar)
            m5 = None
            if len(self._bucket) == 5:
                items = self._bucket
                if all(x.open_time == items[0].open_time + timedelta(minutes=i) for i, x in enumerate(items)):
                    m5 = Bar.create(symbol=bar.symbol, interval="5m", open_time=items[0].open_time,
                                    open=items[0].open, high=max(x.high for x in items),
                                    low=min(x.low for x in items), close=items[-1].close,
                                    volume=sum((x.volume for x in items), D("0")))
                self._bucket = []
            candidate = self.engine.update(m1=bar, m5_closed=m5)
            self._processed = index + 1
            if candidate is None:
                continue
            long = candidate.side == "long"
            side = Side.LONG if long else Side.SHORT
            entry = self._round_price(candidate.entry, self.tick, up=not long)
            stop = self._round_price(candidate.stop, self.tick, up=not long)
            risk = entry - stop if long else stop - entry
            if risk <= 0:
                continue
            target_raw = entry + self.params.reward_to_risk * risk if long else (
                entry - self.params.reward_to_risk * risk)
            # Round the target away from entry so tick snapping cannot reduce the 2.3R floor.
            target = self._round_price(target_raw, self.tick, up=long)
            if (long and not stop < entry < target) or (not long and not target < entry < stop):
                continue
            self.signals_emitted += 1
            result = self._TradeSignal.create(
                signal_id=f"{self.engine.strategy_id}-{candidate.signal_time:%Y%m%dT%H%M}-{side.value}",
                market=self._market, symbol=self._symbol, side=side, entry_price=entry,
                stop_price=stop, take_profit=target, strategy_id=self.engine.strategy_id,
                strategy_version=self.engine.version, generated_at=candidate.signal_time,
                bar_close_time=candidate.signal_time,
                provenance={"dataset_id": self.dataset_id, "interval": "1m",
                    "entry_model": "M5 confirmed swing break with body-close displacement; M1 FVG retest with directional candle-close confirmation",
                    "session": candidate.session, "or_high": str(candidate.or_high),
                    "or_low": str(candidate.or_low), "sweep_extreme": str(candidate.sweep_extreme),
                    "mss_level": str(candidate.mss_level), "fvg": [str(candidate.fvg_low), str(candidate.fvg_high)],
                    "gross_rr": str(self.params.reward_to_risk)})
        return result
