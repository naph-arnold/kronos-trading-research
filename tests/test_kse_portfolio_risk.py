from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D

import pytest

from trading.common import Market
from trading.kse.risk import KSEPortfolioRisk, PortfolioPosition, PortfolioSnapshot

XAU = Market.XAUUSD_MT5
BTC = Market.BTCUSDT_BINANCE_SPOT


def coordinator():
    risk = KSEPortfolioRisk()
    risk.reconcile(PortfolioSnapshot(D("10000"), (), True, True))
    return risk


def test_unreconciled_state_fails_closed():
    decision = KSEPortfolioRisk().reserve(reservation_id="a", market=XAU, risk_usd=D("10"))
    assert not decision.approved
    assert "not reconciled" in decision.reason


def test_per_position_ceiling_is_half_percent():
    risk = coordinator()
    decision = risk.reserve(reservation_id="a", market=XAU, risk_usd=D("50.01"))
    assert not decision.approved
    assert "0.50%" in decision.reason


def test_combined_cross_market_cap_is_one_percent():
    risk = coordinator()
    assert risk.reserve(reservation_id="gold", market=XAU, risk_usd=D("50")).approved
    assert risk.reserve(reservation_id="btc", market=BTC, risk_usd=D("50")).approved
    blocked = risk.reserve(reservation_id="gold2", market=XAU, risk_usd=D("0.01"))
    assert not blocked.approved
    assert "1.00%" in blocked.reason


def test_additional_positions_can_use_only_remaining_risk_room():
    risk = coordinator()
    assert risk.reserve(reservation_id="x1", market=XAU, risk_usd=D("20")).approved
    assert risk.reserve(reservation_id="x2", market=XAU, risk_usd=D("20")).approved
    assert risk.reserve(reservation_id="b1", market=BTC, risk_usd=D("20")).approved
    assert risk.snapshot()["open_risk_usd"] == "60"


def test_three_position_limit_is_per_market():
    risk = coordinator()
    for i in range(3):
        assert risk.reserve(reservation_id=f"x{i}", market=XAU, risk_usd=D("10")).approved
    blocked = risk.reserve(reservation_id="x3", market=XAU, risk_usd=D("1"))
    assert not blocked.approved
    assert "three" in blocked.reason
    assert risk.reserve(reservation_id="b0", market=BTC, risk_usd=D("10")).approved


def test_unknown_or_unverified_fx_fails_closed():
    risk = KSEPortfolioRisk()
    with pytest.raises(ValueError):
        risk.reconcile(PortfolioSnapshot(D("10000"), (), True, False))


def test_unknown_open_position_risk_fails_closed():
    risk = KSEPortfolioRisk()
    with pytest.raises(ValueError):
        risk.reconcile(PortfolioSnapshot(D("10000"), (
            PortfolioPosition("p1", XAU, D("-1")),
        ), True, True))


def test_duplicate_reservation_rejected_and_release_works():
    risk = coordinator()
    assert risk.reserve(reservation_id="same", market=XAU, risk_usd=D("10")).approved
    assert not risk.reserve(reservation_id="same", market=XAU, risk_usd=D("10")).approved
    assert risk.release("same")
    assert not risk.release("same")


def test_reconcile_replaces_open_positions_and_clears_pending_reservations():
    risk = coordinator()
    assert risk.reserve(reservation_id="pending", market=XAU, risk_usd=D("10")).approved
    risk.reconcile(PortfolioSnapshot(D("20000"), (
        PortfolioPosition("broker-pos-1", BTC, D("40")),
    ), True, True))
    state = risk.snapshot()
    assert state["open_risk_usd"] == "40"
    assert state["equity_usd"] == "20000"
    assert state["reservations"] == []


def test_concurrent_reservations_never_cross_portfolio_cap():
    risk = coordinator()
    def attempt(i):
        return risk.reserve(reservation_id=f"r{i}", market=XAU if i % 2 else BTC, risk_usd=D("50")).approved
    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(attempt, range(12)))
    assert sum(outcomes) == 2
    assert risk.snapshot()["open_risk_usd"] == "100"
