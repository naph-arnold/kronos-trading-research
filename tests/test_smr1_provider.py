from datetime import datetime, timezone

import pytest

from research.smr1_forward.provider import SMR1Provider
from trading.marketdata import Bar
from trading.strategies.provider_api import StrategyContext, StrategyRouter

UTC = timezone.utc


def bar(interval="1m", symbol="XAUUSD"):
    return Bar.create(symbol=symbol, interval=interval,
                      open_time=datetime(2026, 12, 1, 14, 0, tzinfo=UTC),
                      open=2000, high=2001, low=1999, close=2000.5)


def test_smr1_registers_as_independent_m1_m5_provider():
    provider = SMR1Provider()
    assert provider.strategy_id == "smr1_m1_retest"
    assert provider.intervals == frozenset({"1m", "5m"})


def test_smr1_does_not_require_external_h4_m15_context():
    router = StrategyRouter()
    provider = SMR1Provider()
    router.register(provider)
    # Only SMR-1's own prior-session target context is supplied; no SMC/VWAP gate.
    signals = router.dispatch(
        bar(),
        {"smr1_m1_retest": StrategyContext({
            "prior_session_id": "tokyo:2026-12-23",
            "liquidity_validated_at_utc": "2026-12-24T13:00:00+00:00",
            "prior_session_high": 2020,
            "prior_session_low": 1980,
            "prior_session_high_untouched": True,
            "prior_session_low_untouched": True,
        })},
    )
    assert signals == []
    assert router.failures == []


def test_smr1_rejects_non_xauusd_without_affecting_router():
    router = StrategyRouter()
    provider = SMR1Provider()
    router.register(provider)
    router.dispatch(
        bar(symbol="EURUSD"),
        {"smr1_m1_retest": StrategyContext({
            "prior_session_id": "tokyo:2026-12-23",
            "liquidity_validated_at_utc": "2026-12-24T13:00:00+00:00",
            "prior_session_high": 2020,
            "prior_session_low": 1980,
            "prior_session_high_untouched": True,
            "prior_session_low_untouched": True,
        })},
    )
    assert len(router.failures) == 1
    assert router.failures[0].strategy_id == "smr1_m1_retest"


def test_smr1_requires_its_own_target_context():
    provider = SMR1Provider()
    with pytest.raises(ValueError, match="untouched prior-session high"):
        provider.on_bar(bar(), StrategyContext())


def test_smr1_rejects_prior_session_level_already_taken_out():
    provider = SMR1Provider()
    with pytest.raises(ValueError, match="untouched prior-session high"):
        provider.on_bar(bar(), StrategyContext({
            "prior_session_id": "tokyo:2026-12-23",
            "liquidity_validated_at_utc": "2026-12-24T13:00:00+00:00",
            "prior_session_high": 2020,
            "prior_session_low": 1980,
            "prior_session_high_untouched": False,
            "prior_session_low_untouched": True,
        }))
