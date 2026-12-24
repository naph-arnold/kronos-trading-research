"""Atomic, cross-market KSE portfolio-risk reservations (paper/research only).

The coordinator is intentionally independent of broker order routing. Callers
must reconcile a complete, verified snapshot before reserving any risk. The
snapshot's equity and stop-risk values must already be converted to USD using
a current, independently verified conversion rate (USDT is not assumed to
equal USD). This in-memory coordinator fails closed after process restart
until reconciliation is repeated.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from threading import RLock

from trading.common import Market, ValidationError, to_decimal

KSE_MARKETS = frozenset({Market.XAUUSD_MT5, Market.BTCUSDT_BINANCE_SPOT})
MAX_POSITION_RISK = Decimal("0.005")
MAX_PORTFOLIO_RISK = Decimal("0.01")
MAX_POSITIONS_PER_MARKET = 3


@dataclass(frozen=True)
class PortfolioPosition:
    position_id: str
    market: Market
    stop_risk_usd: Decimal


@dataclass(frozen=True)
class PortfolioSnapshot:
    """Complete reconciled view of both KSE market books, expressed in USD."""

    equity_usd: Decimal
    positions: tuple[PortfolioPosition, ...]
    reconciled: bool
    fx_verified: bool

    def validate(self) -> None:
        if not isinstance(self.equity_usd, Decimal) or not self.equity_usd.is_finite() or self.equity_usd <= 0:
            raise ValidationError("Portfolio equity_usd must be a finite positive Decimal")
        if type(self.reconciled) is not bool or not self.reconciled:
            raise ValidationError("Both KSE books must be authoritatively reconciled")
        if type(self.fx_verified) is not bool or not self.fx_verified:
            raise ValidationError("USD/USDT conversion must be independently verified")
        if not isinstance(self.positions, tuple):
            raise ValidationError("Portfolio positions must be a tuple")
        seen: set[str] = set()
        counts = {market: 0 for market in KSE_MARKETS}
        for pos in self.positions:
            if not isinstance(pos.market, Market) or pos.market not in KSE_MARKETS:
                raise ValidationError("Unknown KSE market in portfolio snapshot")
            if not isinstance(pos.position_id, str) or not pos.position_id.strip():
                raise ValidationError("Every portfolio position needs an ID")
            if pos.position_id in seen:
                raise ValidationError("Duplicate portfolio position ID")
            seen.add(pos.position_id)
            if not isinstance(pos.stop_risk_usd, Decimal) or not pos.stop_risk_usd.is_finite() or pos.stop_risk_usd < 0:
                raise ValidationError("Every open position needs known non-negative stop risk in USD")
            counts[pos.market] += 1
        if any(n > MAX_POSITIONS_PER_MARKET for n in counts.values()):
            raise ValidationError("Snapshot exceeds three open positions in a KSE market")


@dataclass(frozen=True)
class Reservation:
    reservation_id: str
    market: Market
    risk_usd: Decimal


@dataclass(frozen=True)
class ReservationDecision:
    approved: bool
    reason: str
    risk_usd: Decimal
    aggregate_open_risk_usd: Decimal
    market_position_count: int


class KSEPortfolioRisk:
    """Thread-safe reservation gate; no broker or exchange calls are made here."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._ready = False
        self._equity_usd = Decimal("0")
        self._positions: dict[str, PortfolioPosition] = {}
        self._reservations: dict[str, Reservation] = {}

    def reconcile(self, snapshot: PortfolioSnapshot) -> None:
        """Replace state from a complete trusted snapshot; clears transient reservations."""
        snapshot.validate()
        with self._lock:
            self._equity_usd = snapshot.equity_usd
            self._positions = {p.position_id: p for p in snapshot.positions}
            self._reservations.clear()
            self._ready = True

    def reserve(self, *, reservation_id: str, market: Market, risk_usd: Decimal) -> ReservationDecision:
        """Atomically reserve risk before a paper position can be recorded.

        The reservation must be released if no position is opened, or replaced
        by a reconciled position on the next authoritative snapshot.
        """
        with self._lock:
            total = self._open_risk()
            count = self._market_count(market)
            zero = Decimal("0")
            if not self._ready:
                return ReservationDecision(False, "Portfolio state not reconciled", zero, total, count)
            if market not in KSE_MARKETS:
                return ReservationDecision(False, "Market is not enabled for KSE", zero, total, count)
            if not isinstance(reservation_id, str) or not reservation_id.strip():
                return ReservationDecision(False, "Reservation ID required", zero, total, count)
            if reservation_id in self._reservations or reservation_id in self._positions:
                return ReservationDecision(False, "Duplicate reservation/position ID", zero, total, count)
            try:
                risk = to_decimal(risk_usd, "risk_usd", positive=True)
            except ValidationError as exc:
                return ReservationDecision(False, str(exc), zero, total, count)
            per_position_cap = self._equity_usd * MAX_POSITION_RISK
            portfolio_cap = self._equity_usd * MAX_PORTFOLIO_RISK
            if risk > per_position_cap:
                return ReservationDecision(False, "Per-position KSE risk exceeds 0.50%", zero, total, count)
            if count >= MAX_POSITIONS_PER_MARKET:
                return ReservationDecision(False, "Maximum three open/reserved positions reached for market",
                                           zero, total, count)
            if total + risk > portfolio_cap:
                return ReservationDecision(False, "Combined KSE open-risk cap of 1.00% would be exceeded",
                                           zero, total, count)
            self._reservations[reservation_id] = Reservation(reservation_id, market, risk)
            return ReservationDecision(True, "Reserved", risk, total + risk, count + 1)

    def release(self, reservation_id: str) -> bool:
        with self._lock:
            return self._reservations.pop(reservation_id, None) is not None

    def _open_risk(self) -> Decimal:
        return (sum((p.stop_risk_usd for p in self._positions.values()), Decimal("0"))
                + sum((r.risk_usd for r in self._reservations.values()), Decimal("0")))

    def _market_count(self, market: Market) -> int:
        return (sum(p.market is market for p in self._positions.values())
                + sum(r.market is market for r in self._reservations.values()))

    @property
    def ready(self) -> bool:
        with self._lock:
            return self._ready

    def snapshot(self) -> dict:
        """Auditable state view; values are strings to remain JSON serializable."""
        with self._lock:
            return {
                "ready": self._ready,
                "equity_usd": str(self._equity_usd),
                "open_risk_usd": str(self._open_risk()),
                "portfolio_risk_cap_usd": str(self._equity_usd * MAX_PORTFOLIO_RISK),
                "positions": [{"id": p.position_id, "market": p.market.value, "risk_usd": str(p.stop_risk_usd)}
                              for p in self._positions.values()],
                "reservations": [{"id": r.reservation_id, "market": r.market.value, "risk_usd": str(r.risk_usd)}
                                 for r in self._reservations.values()],
            }
