"""Durable XAUUSD-only KSE portfolio-risk reservations (research/paper only).

SQLite serializes writers with BEGIN IMMEDIATE. The database is intended for a
single host and a local filesystem with reliable SQLite locking; it is not a
distributed coordinator. A new process must reconcile an authoritative account
snapshot before it can reserve risk. No broker or order-routing calls occur here.
"""
from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from trading.common import Market, ValidationError, to_decimal

XAU = Market.XAUUSD_MT5
MAX_POSITION_RISK = Decimal("0.005")
MAX_PORTFOLIO_RISK = Decimal("0.01")
MAX_OPEN_POSITIONS = 3


@dataclass(frozen=True)
class XAUPosition:
    position_id: str
    stop_risk: Decimal


@dataclass(frozen=True)
class XAUPortfolioSnapshot:
    equity: Decimal
    positions: tuple[XAUPosition, ...]
    reconciled: bool

    def validate(self) -> None:
        if not isinstance(self.equity, Decimal) or not self.equity.is_finite() or self.equity <= 0:
            raise ValidationError("XAUUSD equity must be a finite positive Decimal")
        if type(self.reconciled) is not bool or not self.reconciled:
            raise ValidationError("XAUUSD account must be authoritatively reconciled")
        if not isinstance(self.positions, tuple):
            raise ValidationError("XAUUSD positions must be a tuple")
        seen: set[str] = set()
        for position in self.positions:
            if not isinstance(position.position_id, str) or not position.position_id.strip():
                raise ValidationError("Every XAUUSD position needs an ID")
            if position.position_id in seen:
                raise ValidationError("Duplicate XAUUSD position ID")
            seen.add(position.position_id)
            if (not isinstance(position.stop_risk, Decimal) or not position.stop_risk.is_finite()
                    or position.stop_risk < 0):
                raise ValidationError("Every open XAUUSD position needs known non-negative stop risk")
        if len(self.positions) > MAX_OPEN_POSITIONS:
            raise ValidationError("Snapshot exceeds three open XAUUSD positions")


@dataclass(frozen=True)
class ReservationDecision:
    approved: bool
    reason: str
    risk_amount: Decimal
    aggregate_open_risk: Decimal
    open_position_count: int


class XAUPortfolioRisk:
    """Atomic, persistent single-market reservation gate."""

    def __init__(self, path: Path | str = ":memory:") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._ready = False
        self._session_id = uuid4().hex
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=30)
        if self.path != ":memory:":
            self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        existing_version = int(self._db.execute("PRAGMA user_version").fetchone()[0])
        if existing_version > 1:
            self._db.close()
            raise RuntimeError(f"Unsupported KSE risk database schema version: {existing_version}")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS portfolio (id INTEGER PRIMARY KEY CHECK(id=1), equity TEXT NOT NULL, "
            "active_session TEXT NOT NULL)")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS positions (position_id TEXT PRIMARY KEY, stop_risk TEXT NOT NULL)")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS reservations (reservation_id TEXT PRIMARY KEY, risk_amount TEXT NOT NULL, "
            "session_id TEXT NOT NULL)")
        self._migrate_schema()
        self._db.execute("CREATE INDEX IF NOT EXISTS idx_xau_reservations_id ON reservations(reservation_id)")

    def _migrate_schema(self) -> None:
        """Apply additive SQLite migrations; never silently accept a newer schema."""
        version = int(self._db.execute("PRAGMA user_version").fetchone()[0])
        if version > 1:
            raise RuntimeError(f"Unsupported KSE risk database schema version: {version}")

        def columns(table: str) -> set[str]:
            return {row[1] for row in self._db.execute(f"PRAGMA table_info({table})").fetchall()}

        # Earlier local research databases predate session fencing. Additive defaults
        # keep them readable; the next authoritative reconcile replaces stale state.
        if "active_session" not in columns("portfolio"):
            self._db.execute(
                "ALTER TABLE portfolio ADD COLUMN active_session TEXT NOT NULL DEFAULT ''")
        if "session_id" not in columns("reservations"):
            self._db.execute(
                "ALTER TABLE reservations ADD COLUMN session_id TEXT NOT NULL DEFAULT ''")
        self._db.execute("PRAGMA user_version=1")

    def _transaction(self):
        return self._db.execute("BEGIN IMMEDIATE")

    def reconcile(self, snapshot: XAUPortfolioSnapshot) -> None:
        """Replace persisted positions from a complete, trusted account snapshot."""
        with self._lock:
            self._ready = False
            snapshot.validate()
            self._transaction()
            try:
                self._db.execute(
                    "INSERT INTO portfolio(id,equity,active_session) VALUES(1,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET equity=excluded.equity, active_session=excluded.active_session",
                    (str(snapshot.equity), self._session_id))
                self._db.execute("DELETE FROM positions")
                self._db.executemany(
                    "INSERT INTO positions(position_id,stop_risk) VALUES(?,?)",
                    [(p.position_id, str(p.stop_risk)) for p in snapshot.positions])
                # Reservations are transient claims. The authoritative broker snapshot
                # determines which claims became positions; all others expire on reconcile.
                self._db.execute("DELETE FROM reservations")
                self._db.execute("COMMIT")
                self._ready = True
            except BaseException:
                self._db.execute("ROLLBACK")
                self._ready = False
                raise

    def reserve(self, *, reservation_id: str, risk_amount: Decimal) -> ReservationDecision:
        zero = Decimal("0")
        with self._lock:
            if not self._ready:
                return ReservationDecision(False, "XAUUSD portfolio not reconciled in this process", zero, zero, 0)
            if not isinstance(reservation_id, str) or not reservation_id.strip():
                return ReservationDecision(False, "Reservation ID required", zero, zero, 0)
            try:
                risk = to_decimal(risk_amount, "risk_amount", positive=True)
            except ValidationError as exc:
                return ReservationDecision(False, str(exc), zero, zero, 0)
            self._transaction()
            try:
                row = self._db.execute("SELECT equity,active_session FROM portfolio WHERE id=1").fetchone()
                if row is None:
                    self._db.execute("ROLLBACK")
                    self._ready = False
                    return ReservationDecision(False, "XAUUSD portfolio state missing", zero, zero, 0)
                if row[1] != self._session_id:
                    self._db.execute("ROLLBACK")
                    self._ready = False
                    return ReservationDecision(False, "XAUUSD coordinator session was superseded; reconcile again",
                                               zero, zero, 0)
                equity = Decimal(row[0])
                open_risk = sum((Decimal(r[0]) for r in self._db.execute(
                    "SELECT stop_risk FROM positions").fetchall()), zero)
                reserved_risk = sum((Decimal(r[0]) for r in self._db.execute(
                    "SELECT risk_amount FROM reservations").fetchall()), zero)
                count = self._db.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
                reserved_count = self._db.execute("SELECT COUNT(*) FROM reservations").fetchone()[0]
                total = open_risk + reserved_risk
                if risk > equity * MAX_POSITION_RISK:
                    self._db.execute("ROLLBACK")
                    return ReservationDecision(False, "Per-position XAUUSD risk exceeds 0.50%", zero, total, count)
                if count + reserved_count >= MAX_OPEN_POSITIONS:
                    self._db.execute("ROLLBACK")
                    return ReservationDecision(False, "Maximum three XAUUSD positions/reservations reached",
                                               zero, total, count + reserved_count)
                if total + risk > equity * MAX_PORTFOLIO_RISK:
                    self._db.execute("ROLLBACK")
                    return ReservationDecision(False, "Aggregate XAUUSD open-risk cap of 1.00% would be exceeded",
                                               zero, total, count + reserved_count)
                if self._db.execute("SELECT 1 FROM positions WHERE position_id=?", (reservation_id,)).fetchone():
                    self._db.execute("ROLLBACK")
                    return ReservationDecision(False, "Reservation ID duplicates an open position ID",
                                               zero, total, count)
                try:
                    self._db.execute("INSERT INTO reservations VALUES(?,?,?)",
                                     (reservation_id, str(risk), self._session_id))
                except sqlite3.IntegrityError:
                    self._db.execute("ROLLBACK")
                    return ReservationDecision(False, "Duplicate reservation ID", zero, total, count)
                self._db.execute("COMMIT")
                return ReservationDecision(True, "Reserved", risk, total + risk, count + reserved_count + 1)
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise

    def release(self, reservation_id: str) -> bool:
        """Release a reservation only after the caller confirms no position was opened."""
        with self._lock:
            if not self._ready:
                return False
            self._transaction()
            try:
                row = self._db.execute("SELECT active_session FROM portfolio WHERE id=1").fetchone()
                if row is None or row[0] != self._session_id:
                    self._db.execute("ROLLBACK")
                    self._ready = False
                    return False
                cursor = self._db.execute("DELETE FROM reservations WHERE reservation_id=? AND session_id=?",
                                          (reservation_id, self._session_id))
                self._db.execute("COMMIT")
                return cursor.rowcount == 1
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise

    def commit_reservation(self, reservation_id: str, position_id: str) -> bool:
        """Atomically convert a filled paper reservation into tracked open-position risk."""
        with self._lock:
            if not self._ready:
                return False
            if not isinstance(position_id, str) or not position_id.strip():
                return False
            self._transaction()
            try:
                active = self._db.execute("SELECT active_session FROM portfolio WHERE id=1").fetchone()
                if active is None or active[0] != self._session_id:
                    self._db.execute("ROLLBACK")
                    self._ready = False
                    return False
                row = self._db.execute(
                    "SELECT risk_amount FROM reservations WHERE reservation_id=? AND session_id=?",
                    (reservation_id, self._session_id)).fetchone()
                if row is None or self._db.execute(
                        "SELECT 1 FROM positions WHERE position_id=?", (position_id,)).fetchone():
                    self._db.execute("ROLLBACK")
                    return False
                self._db.execute("INSERT INTO positions(position_id,stop_risk) VALUES(?,?)",
                                 (position_id, row[0]))
                self._db.execute(
                    "DELETE FROM reservations WHERE reservation_id=? AND session_id=?",
                    (reservation_id, self._session_id))
                self._db.execute("COMMIT")
                return True
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise

    def close_position(self, position_id: str) -> bool:
        """Remove a paper position only after its close has been confirmed by the caller."""
        with self._lock:
            if not self._ready:
                return False
            if not isinstance(position_id, str) or not position_id.strip():
                return False
            self._transaction()
            try:
                row = self._db.execute("SELECT active_session FROM portfolio WHERE id=1").fetchone()
                if row is None or row[0] != self._session_id:
                    self._db.execute("ROLLBACK")
                    self._ready = False
                    return False
                cursor = self._db.execute("DELETE FROM positions WHERE position_id=?", (position_id,))
                self._db.execute("COMMIT")
                return cursor.rowcount == 1
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise

    def snapshot(self) -> dict:
        with self._lock:
            equity_row = self._db.execute("SELECT equity FROM portfolio WHERE id=1").fetchone()
            equity = Decimal(equity_row[0]) if equity_row else Decimal("0")
            positions = self._db.execute("SELECT position_id,stop_risk FROM positions ORDER BY position_id").fetchall()
            reservations = self._db.execute(
                "SELECT reservation_id,risk_amount FROM reservations ORDER BY reservation_id").fetchall()
            open_risk = sum((Decimal(row[1]) for row in positions), Decimal("0"))
            reserved_risk = sum((Decimal(row[1]) for row in reservations), Decimal("0"))
            return {
                "ready": self._ready,
                "equity": str(equity),
                "open_risk": str(open_risk + reserved_risk),
                "positions": [{"id": row[0], "stop_risk": row[1]} for row in positions],
                "reservations": [{"id": row[0], "risk": row[1]} for row in reservations],
            }

    def close(self) -> None:
        with self._lock:
            self._db.close()
            self._ready = False
