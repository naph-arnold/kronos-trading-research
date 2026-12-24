"""Strategy-provider contracts and isolated signal routing for Kronos.

Each strategy owns its own rules, state and context. The router only distributes
market bars and labels outputs; it never combines conditions between providers.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Mapping, Protocol, Sequence

from trading.marketdata import Bar


@dataclass(frozen=True)
class StrategyContext:
    """Context explicitly supplied to one strategy; never shared implicitly."""
    values: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class StrategySignal:
    strategy_id: str
    signal_id: str
    occurred_at: datetime
    payload: Mapping[str, Any]


class StrategyProvider(Protocol):
    strategy_id: str
    intervals: frozenset[str]

    def on_bar(self, bar: Bar, context: StrategyContext) -> Sequence[StrategySignal]:
        """Consume one completed bar and return zero or more independent signals."""
        ...


@dataclass(frozen=True)
class ProviderFailure:
    strategy_id: str
    interval: str
    bar_time: datetime
    error_type: str
    message: str


class StrategyRouter:
    """Dispatch completed bars to independently registered providers.

    Providers are called independently. A provider failure is captured and does
    not suppress signals from other providers. Duplicate provider IDs are rejected.
    """

    def __init__(self):
        self._providers: dict[str, StrategyProvider] = {}
        self.failures: list[ProviderFailure] = []

    @property
    def strategy_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._providers))

    def register(self, provider: StrategyProvider) -> None:
        strategy_id = provider.strategy_id.strip()
        if not strategy_id:
            raise ValueError("strategy_id is required")
        if strategy_id in self._providers:
            raise ValueError(f"Strategy provider already registered: {strategy_id}")
        if not provider.intervals:
            raise ValueError("Provider must subscribe to at least one bar interval")
        self._providers[strategy_id] = provider

    def dispatch(self, bar: Bar, contexts: Mapping[str, StrategyContext] | None = None
                 ) -> list[StrategySignal]:
        bar.validate()
        contexts = contexts or {}
        output: list[StrategySignal] = []
        for strategy_id, provider in self._providers.items():
            if bar.interval not in provider.intervals:
                continue
            try:
                signals = provider.on_bar(bar, contexts.get(strategy_id, StrategyContext()))
                for signal in signals:
                    if signal.strategy_id != strategy_id:
                        raise ValueError(
                            f"Provider {strategy_id} emitted signal tagged {signal.strategy_id}"
                        )
                    if signal.occurred_at.tzinfo is None:
                        raise ValueError("Strategy signal timestamp must be timezone-aware")
                    output.append(signal)
            except Exception as exc:  # isolate provider faults; surfaced in router.failures
                self.failures.append(ProviderFailure(
                    strategy_id, bar.interval, bar.close_time, type(exc).__name__, str(exc)
                ))
        return output
