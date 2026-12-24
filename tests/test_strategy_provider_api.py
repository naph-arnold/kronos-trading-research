from datetime import datetime, timezone

from trading.marketdata import Bar
from trading.strategies.provider_api import (
    StrategyContext, StrategyRouter, StrategySignal,
)

UTC = timezone.utc


class FakeProvider:
    def __init__(self, strategy_id, intervals=("1m",), *, fail=False):
        self.strategy_id = strategy_id
        self.intervals = frozenset(intervals)
        self.fail = fail
        self.calls = 0

    def on_bar(self, bar, context):
        self.calls += 1
        if self.fail:
            raise RuntimeError("isolated test failure")
        return [StrategySignal(self.strategy_id, f"{self.strategy_id}:{self.calls}",
                               bar.close_time, {"close": str(bar.close)})]


def m1():
    return Bar.create(symbol="XAUUSD", interval="1m",
                      open_time=datetime(2026, 12, 1, 14, 0, tzinfo=UTC),
                      open=2000, high=2001, low=1999, close=2000.5)


def test_independent_providers_both_receive_same_market_bar():
    router = StrategyRouter()
    smr = FakeProvider("smr1")
    smc = FakeProvider("smc_vwap", intervals=("5m", "15m", "4h"))
    router.register(smr)
    router.register(smc)
    signals = router.dispatch(m1())
    assert len(signals) == 1
    assert signals[0].strategy_id == "smr1"
    assert smr.calls == 1
    assert smc.calls == 0


def test_provider_failure_does_not_block_other_strategy():
    router = StrategyRouter()
    broken = FakeProvider("strategy_broken", fail=True)
    healthy = FakeProvider("strategy_healthy")
    router.register(broken)
    router.register(healthy)
    signals = router.dispatch(m1())
    assert [s.strategy_id for s in signals] == ["strategy_healthy"]
    assert len(router.failures) == 1
    assert router.failures[0].strategy_id == "strategy_broken"


def test_duplicate_strategy_id_rejected():
    router = StrategyRouter()
    router.register(FakeProvider("smr1"))
    try:
        router.register(FakeProvider("smr1"))
    except ValueError as exc:
        assert "already registered" in str(exc)
    else:
        raise AssertionError("duplicate strategy registration should fail")


def test_context_is_routed_only_to_matching_strategy():
    router = StrategyRouter()

    class ContextProvider(FakeProvider):
        def on_bar(self, bar, context):
            assert context.values == {"own_filter": True}
            return super().on_bar(bar, context)

    provider = ContextProvider("smr1")
    router.register(provider)
    signals = router.dispatch(m1(), {"smr1": StrategyContext({"own_filter": True})})
    assert len(signals) == 1
