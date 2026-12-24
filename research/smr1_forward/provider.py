"""Concrete provider adapter for the independent SMR-1 M1 retest experiment.

This provider does not use H4/M15 strategy gates. SMR-1's M1 MSB determines
direction; Arm B optionally applies its own M5 confirmation filter.
"""
from __future__ import annotations

from dataclasses import asdict
from typing import Sequence

from research.smr1_forward.arms import ForwardParams, SMR1ForwardArms
from trading.marketdata import Bar
from trading.strategies.provider_api import StrategyContext, StrategySignal


class SMR1Provider:
    strategy_id = "smr1_m1_retest"
    intervals = frozenset({"1m", "5m"})

    def __init__(self, params: ForwardParams = ForwardParams()):
        self.engine = SMR1ForwardArms(params)
        self._event_cursor = 0

    @staticmethod
    def _number(context: StrategyContext, key: str) -> float:
        value = context.values.get(key)
        if value is None:
            raise ValueError(f"SMR-1 context requires {key}")
        number = float(value)
        if number <= 0:
            raise ValueError(f"SMR-1 context {key} must be positive")
        return number

    def on_bar(self, bar: Bar, context: StrategyContext) -> Sequence[StrategySignal]:
        if bar.symbol != "XAUUSD":
            raise ValueError("SMR-1 provider accepts XAUUSD only")
        if bar.interval == "5m":
            self.engine.on_m5(bar)
            return self._new_events(bar)
        if bar.interval != "1m":
            return ()
        # SMR-1 is an independent strategy. It does not inherit H4/M15 gates
        # from the separate SMC+VWAP provider.
        # Levels must come from the immediately preceding completed trading session
        # and must be validated as untouched through this M1 signal timestamp.
        if not context.values.get("prior_session_id"):
            raise ValueError("SMR-1 requires prior-session provenance")
        if not context.values.get("liquidity_validated_at_utc"):
            raise ValueError("SMR-1 requires a liquidity validation timestamp")
        if context.values.get("prior_session_high_untouched") is not True:
            raise ValueError("SMR-1 requires a validated untouched prior-session high")
        if context.values.get("prior_session_low_untouched") is not True:
            raise ValueError("SMR-1 requires a validated untouched prior-session low")
        signals = self.engine.on_m1(
            bar,
            h4_m15_gate_passed=True,
            prior_session_high=self._number(context, "prior_session_high"),
            prior_session_low=self._number(context, "prior_session_low"),
        )
        output = list(self._new_events(bar))
        for signal in signals:
            payload = asdict(signal)
            output.append(StrategySignal(
                self.strategy_id,
                f"{self.strategy_id}:{signal.arm}:{signal.session}:{signal.signal_time.isoformat()}",
                signal.signal_time,
                payload,
            ))
        return output

    def _new_events(self, bar: Bar) -> list[StrategySignal]:
        events = self.engine.events[self._event_cursor:]
        self._event_cursor = len(self.engine.events)
        return [
            StrategySignal(
                self.strategy_id,
                f"{self.strategy_id}:event:{event.arm}:{event.kind}:{event.time.isoformat()}",
                event.time,
                asdict(event),
            )
            for event in events
        ]
