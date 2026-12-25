from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D

import pytest

from trading.common import ValidationError
from trading.kse.risk import (
    MAX_OPEN_POSITIONS,
    XAUPortfolioRisk,
    XAUPortfolioSnapshot,
    XAUPosition,
)


def coordinator(path=":memory:", equity="10000", positions=()):
    risk = XAUPortfolioRisk(path)
    risk.reconcile(XAUPortfolioSnapshot(D(equity), tuple(positions), True))
    return risk


def test_unreconciled_state_fails_closed():
    risk = XAUPortfolioRisk()
    decision = risk.reserve(reservation_id="a", risk_amount=D("10"))
    assert not decision.approved
    assert "not reconciled" in decision.reason


def test_per_position_ceiling_is_half_percent():
    risk = coordinator()
    decision = risk.reserve(reservation_id="a", risk_amount=D("50.01"))
    assert not decision.approved
    assert "0.50%" in decision.reason


def test_aggregate_cap_limits_two_full_risk_positions():
    risk = coordinator()
    assert risk.reserve(reservation_id="gold-1", risk_amount=D("50")).approved
    assert risk.reserve(reservation_id="gold-2", risk_amount=D("50")).approved
    blocked = risk.reserve(reservation_id="gold-3", risk_amount=D("0.01"))
    assert not blocked.approved
    assert "1.00%" in blocked.reason


def test_additional_position_can_use_only_remaining_risk_room():
    risk = coordinator()
    assert risk.reserve(reservation_id="x1", risk_amount=D("20")).approved
    assert risk.reserve(reservation_id="x2", risk_amount=D("20")).approved
    assert risk.reserve(reservation_id="x3", risk_amount=D("20")).approved
    assert risk.snapshot()["open_risk"] == "60"


def test_three_position_limit_is_hard_cap():
    risk = coordinator()
    for i in range(MAX_OPEN_POSITIONS):
        assert risk.reserve(reservation_id=f"x{i}", risk_amount=D("10")).approved
    blocked = risk.reserve(reservation_id="x3", risk_amount=D("1"))
    assert not blocked.approved
    assert "three" in blocked.reason


def test_unknown_or_negative_open_position_risk_fails_closed():
    with pytest.raises(ValidationError):
        XAUPortfolioSnapshot(D("10000"), (XAUPosition("p1", D("-1")),), True).validate()


def test_duplicate_reservation_rejected_and_release_works():
    risk = coordinator()
    assert risk.reserve(reservation_id="same", risk_amount=D("10")).approved
    assert not risk.reserve(reservation_id="same", risk_amount=D("10")).approved
    assert risk.release("same")
    assert not risk.release("same")


def test_reconcile_replaces_positions_and_clears_pending_reservations():
    risk = coordinator()
    assert risk.reserve(reservation_id="pending", risk_amount=D("10")).approved
    risk.reconcile(XAUPortfolioSnapshot(D("20000"), (XAUPosition("broker-pos-1", D("40")),), True))
    state = risk.snapshot()
    assert state["open_risk"] == "40"
    assert state["equity"] == "20000"
    assert state["reservations"] == []


def test_reconciliation_fails_closed_for_more_than_three_positions():
    positions = tuple(XAUPosition(f"p{i}", D("1")) for i in range(4))
    with pytest.raises(ValidationError):
        XAUPortfolioSnapshot(D("10000"), positions, True).validate()


def test_restart_requires_reconciliation_but_persisted_risk_is_retained(tmp_path):
    db = tmp_path / "kse.sqlite"
    first = coordinator(db)
    assert first.reserve(reservation_id="pending", risk_amount=D("20")).approved
    first.close()

    restarted = XAUPortfolioRisk(db)
    blocked = restarted.reserve(reservation_id="new", risk_amount=D("10"))
    assert not blocked.approved
    assert "not reconciled" in blocked.reason
    # Reservation remains persisted until the authoritative account snapshot arrives.
    assert restarted.snapshot()["reservations"] == [{"id": "pending", "risk": "20"}]
    restarted.reconcile(XAUPortfolioSnapshot(D("10000"), (), True))
    assert restarted.snapshot()["reservations"] == []
    assert restarted.reserve(reservation_id="new", risk_amount=D("10")).approved


def test_concurrent_reservations_never_cross_aggregate_cap(tmp_path):
    db = tmp_path / "shared.sqlite"
    risk = coordinator(db)

    def attempt(i):
        return risk.reserve(reservation_id=f"r{i}", risk_amount=D("50")).approved

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(attempt, range(12)))
    assert sum(outcomes) == 2
    assert risk.snapshot()["open_risk"] == "100"
    risk.close()


def test_new_coordinator_session_fences_previous_process(tmp_path):
    db = tmp_path / "session.sqlite"
    first = coordinator(db)
    assert first.reserve(reservation_id="old", risk_amount=D("20")).approved

    second = XAUPortfolioRisk(db)
    second.reconcile(XAUPortfolioSnapshot(D("10000"), (), True))
    stale = first.reserve(reservation_id="stale", risk_amount=D("10"))
    assert not stale.approved
    assert "superseded" in stale.reason
    assert second.reserve(reservation_id="new", risk_amount=D("10")).approved
    first.close()
    second.close()


def test_invalid_reconciliation_disables_previously_ready_coordinator():
    risk = coordinator()
    with pytest.raises(ValidationError):
        risk.reconcile(XAUPortfolioSnapshot(D("-1"), (), True))
    decision = risk.reserve(reservation_id="blocked", risk_amount=D("1"))
    assert not decision.approved
    assert "not reconciled" in decision.reason


def test_reservation_id_cannot_duplicate_open_position_id():
    risk = coordinator(positions=(XAUPosition("position-1", D("10")),))
    decision = risk.reserve(reservation_id="position-1", risk_amount=D("1"))
    assert not decision.approved
    assert "duplicates an open position" in decision.reason

def test_legacy_sqlite_schema_is_migrated_and_requires_reconciliation(tmp_path):
    import sqlite3

    db = tmp_path / "legacy.sqlite"
    connection = sqlite3.connect(db)
    connection.execute(
        "CREATE TABLE portfolio (id INTEGER PRIMARY KEY CHECK(id=1), equity TEXT NOT NULL)")
    connection.execute(
        "CREATE TABLE positions (position_id TEXT PRIMARY KEY, stop_risk TEXT NOT NULL)")
    connection.execute(
        "CREATE TABLE reservations (reservation_id TEXT PRIMARY KEY, risk_amount TEXT NOT NULL)")
    connection.execute("INSERT INTO portfolio(id,equity) VALUES(1,'10000')")
    connection.execute("INSERT INTO reservations(reservation_id,risk_amount) VALUES('stale','10')")
    connection.commit()
    connection.close()

    risk = XAUPortfolioRisk(db)
    assert not risk.reserve(reservation_id="before-reconcile", risk_amount=D("1")).approved
    columns = {
        table: {row[1] for row in risk._db.execute(f"PRAGMA table_info({table})").fetchall()}
        for table in ("portfolio", "reservations")
    }
    assert "active_session" in columns["portfolio"]
    assert "session_id" in columns["reservations"]
    assert risk._db.execute("PRAGMA user_version").fetchone()[0] == 1

    risk.reconcile(XAUPortfolioSnapshot(D("10000"), (), True))
    assert risk.snapshot()["reservations"] == []
    assert risk.reserve(reservation_id="after-reconcile", risk_amount=D("10")).approved
    risk.close()


def test_newer_sqlite_schema_is_rejected(tmp_path):
    import sqlite3

    db = tmp_path / "future.sqlite"
    connection = sqlite3.connect(db)
    connection.execute("PRAGMA user_version=99")
    connection.commit()
    connection.close()
    with pytest.raises(RuntimeError, match="Unsupported KSE risk database schema"):
        XAUPortfolioRisk(db)



def test_reservation_is_atomically_promoted_and_closed_as_position():
    risk = coordinator()
    assert risk.reserve(reservation_id="paper-order-1", risk_amount=D("25")).approved
    assert risk.commit_reservation("paper-order-1", "paper-position-1")
    state = risk.snapshot()
    assert state["reservations"] == []
    assert state["positions"] == [{"id": "paper-position-1", "stop_risk": "25"}]
    assert state["open_risk"] == "25"
    assert not risk.commit_reservation("paper-order-1", "paper-position-2")
    assert risk.close_position("paper-position-1")
    assert not risk.close_position("paper-position-1")
    assert risk.snapshot()["open_risk"] == "0"


def test_reservation_promotion_fails_closed_after_process_superseded(tmp_path):
    db = tmp_path / "promotion.sqlite"
    first = coordinator(db)
    assert first.reserve(reservation_id="pending", risk_amount=D("20")).approved
    second = XAUPortfolioRisk(db)
    second.reconcile(XAUPortfolioSnapshot(D("10000"), (), True))
    assert not first.commit_reservation("pending", "stale-position")
    first.close()
    second.close()


def test_stale_coordinator_cannot_release_reservation_after_superseded(tmp_path):
    db = tmp_path / "stale-release.sqlite"
    first = coordinator(db)
    assert first.reserve(reservation_id="pending", risk_amount=D("20")).approved
    second = XAUPortfolioRisk(db)
    second.reconcile(XAUPortfolioSnapshot(D("10000"), (), True))
    assert not first.release("pending")
    assert not first.reserve(reservation_id="stale", risk_amount=D("10")).approved
    first.close()
    second.close()
