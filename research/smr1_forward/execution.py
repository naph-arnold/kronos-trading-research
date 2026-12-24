"""SQLite-backed paper execution for SMR-1 forward signals.

No MT5 order API is imported or called. Prices are simulated from incoming quotes.
Commission and slippage are explicit assumptions until verified with broker data.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from pathlib import Path

from trading.marketdata import Bar, Quote
from research.smr1_forward.arms import PaperSignal

D = Decimal
UTC = timezone.utc


@dataclass(frozen=True)
class ExecutionConfig:
    paper_equity: Decimal = D("10000")
    risk_fraction: Decimal = D("0.005")
    contract_value_per_price_unit_per_lot: Decimal = D("100")
    lot_step: Decimal = D("0.01")
    min_lot: Decimal = D("0.01")
    max_lot: Decimal = D("100")
    slippage_per_side: Decimal = D("0.02")
    commission_per_lot_round_trip: Decimal = D("0")
    max_spread: Decimal = D("1.00")
    minimum_reward_to_risk: Decimal = D("2.3")
    currency: str = "USD"

    def validate(self):
        if self.paper_equity <= 0 or not (D("0") < self.risk_fraction <= D("0.005")):
            raise ValueError("Paper equity must be positive and risk fraction cannot exceed 0.5%")
        for name in ("contract_value_per_price_unit_per_lot", "lot_step", "min_lot",
                     "max_lot", "slippage_per_side", "commission_per_lot_round_trip", "max_spread",
                     "minimum_reward_to_risk"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} cannot be negative")
        if self.contract_value_per_price_unit_per_lot <= 0 or self.lot_step <= 0 or self.min_lot <= 0:
            raise ValueError("Contract value, lot step and minimum lot must be positive")


class PaperExecution:
    """Paired arm paper simulator with persistent positions and stop-first bar fallback."""

    def __init__(self, database: Path, config: ExecutionConfig = ExecutionConfig()):
        config.validate()
        self.config = config
        database.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(database), timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS paper_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS paper_trades(
          trade_id TEXT PRIMARY KEY, arm TEXT NOT NULL, session TEXT NOT NULL, side TEXT NOT NULL,
          signal_time TEXT NOT NULL, entry_time TEXT, entry REAL, stop REAL NOT NULL, target REAL NOT NULL,
          lots REAL, risk_cash REAL, entry_spread REAL, status TEXT NOT NULL,
          exit_time TEXT, exit_price REAL, exit_reason TEXT, gross_pnl REAL, commission REAL,
          net_pnl REAL, r_multiple REAL, config_json TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS paper_events(
          id INTEGER PRIMARY KEY AUTOINCREMENT, event_time TEXT NOT NULL, trade_id TEXT,
          kind TEXT NOT NULL, detail TEXT NOT NULL
        );
        """)
        self.db.commit()
        self._register_config()
        self._restore_open_positions()

    def _register_config(self):
        encoded = json.dumps({k: str(v) if isinstance(v, Decimal) else v
                              for k, v in asdict(self.config).items()}, sort_keys=True)
        existing = self.db.execute("SELECT value FROM paper_meta WHERE key='execution_config'").fetchone()
        if existing and existing[0] != encoded:
            raise RuntimeError("Execution config differs from the registered test; use a new database/test ID")
        self.db.execute("INSERT OR IGNORE INTO paper_meta VALUES('execution_config',?)", (encoded,))
        self.db.commit()

    def _restore_open_positions(self):
        # Open positions are durable rows; subsequent quotes can continue evaluating them.
        self.open_trades = {row["trade_id"]: dict(row) for row in self.db.execute(
            "SELECT * FROM paper_trades WHERE status='open'")}

    def _event(self, when, trade_id, kind, detail):
        self.db.execute("INSERT INTO paper_events(event_time,trade_id,kind,detail) VALUES(?,?,?,?)",
                        (when.isoformat(), trade_id, kind, json.dumps(detail, sort_keys=True, default=str)))
        self.db.commit()

    def _size(self, entry: Decimal, stop: Decimal) -> tuple[Decimal, Decimal]:
        distance = abs(entry - stop) + self.config.slippage_per_side * 2
        per_lot_loss = distance * self.config.contract_value_per_price_unit_per_lot + self.config.commission_per_lot_round_trip
        budget = self.config.paper_equity * self.config.risk_fraction
        raw = budget / per_lot_loss
        lots = (raw / self.config.lot_step).to_integral_value(rounding=ROUND_DOWN) * self.config.lot_step
        if lots < self.config.min_lot:
            raise ValueError("Minimum lot would exceed the 0.5% paper risk cap")
        lots = min(lots, self.config.max_lot)
        planned_risk = lots * per_lot_loss
        if planned_risk > budget:
            raise ValueError("Calculated paper risk exceeds configured risk cap")
        return lots, planned_risk

    @classmethod
    def from_verified_demo_account(cls, database: Path, account: dict, *,
                                   contract_value_per_price_unit_per_lot: Decimal,
                                   lot_step: Decimal, min_lot: Decimal, max_lot: Decimal,
                                   config_overrides: dict | None = None) -> "PaperExecution":
        """Create a paper ledger from the verified demo balance; never reads credentials or places orders.

        The balance is captured once for this test ID. Subsequent equity changes come only from
        this ledger's simulated net P&L, not from demo-account trading activity.
        """
        if account.get("is_demo") is not True or account.get("trade_mode") != 0:
            raise RuntimeError("Paper equity may only be initialized from a verified MT5 demo account")
        if not account.get("currency") or not account.get("balance") or float(account["balance"]) <= 0:
            raise RuntimeError("Demo account balance/currency unavailable; refusing paper-test initialization")
        overrides = dict(config_overrides or {})
        if "paper_equity" in overrides or "currency" in overrides:
            raise ValueError("Paper equity and currency must come directly from the verified demo account")
        config = ExecutionConfig(
            paper_equity=D(str(account["balance"])),
            currency=str(account["currency"]),
            contract_value_per_price_unit_per_lot=D(str(contract_value_per_price_unit_per_lot)),
            lot_step=D(str(lot_step)), min_lot=D(str(min_lot)), max_lot=D(str(max_lot)),
            **overrides,
        )
        return cls(database, config)

    @staticmethod
    def _trade_id(signal: PaperSignal) -> str:
        return f"{signal.arm}:{signal.session}:{signal.signal_time.isoformat()}"

    def on_signal(self, signal: PaperSignal, quote: Quote) -> bool:
        quote.validate()
        if quote.symbol != "XAUUSD" or quote.time < signal.signal_time:
            return False
        trade_id = self._trade_id(signal)
        if self.db.execute("SELECT 1 FROM paper_trades WHERE trade_id=?", (trade_id,)).fetchone():
            return False
        if quote.spread > self.config.max_spread:
            self._event(quote.time, trade_id, "entry_rejected", {"reason": "spread_limit", "spread": quote.spread})
            return False
        side = signal.side
        raw_entry = quote.ask if side == "long" else quote.bid
        entry = raw_entry + self.config.slippage_per_side if side == "long" else raw_entry - self.config.slippage_per_side
        stop, target = D(str(signal.stop)), D(str(signal.target))
        if (side == "long" and not stop < entry < target) or (side == "short" and not target < entry < stop):
            self._event(quote.time, trade_id, "entry_rejected", {"reason": "invalid_levels", "entry": entry,
                                                                 "stop": stop, "target": target})
            return False
        risk_distance = abs(entry - stop)
        reward_distance = (target - entry) if side == "long" else (entry - target)
        if risk_distance <= 0 or reward_distance / risk_distance < self.config.minimum_reward_to_risk:
            self._event(quote.time, trade_id, "entry_rejected", {"reason": "actual_fill_rr_below_minimum",
                         "actual_rr": (reward_distance / risk_distance if risk_distance else D("0")),
                         "minimum_rr": self.config.minimum_reward_to_risk})
            return False
        try:
            lots, risk_cash = self._size(entry, stop)
        except ValueError as exc:
            self._event(quote.time, trade_id, "entry_rejected", {"reason": str(exc)})
            return False
        row = (trade_id, signal.arm, signal.session, side, signal.signal_time.isoformat(),
               quote.time.isoformat(), float(entry), float(stop), float(target), float(lots),
               float(risk_cash), float(quote.spread), "open", None, None, None, None, None, None, None,
               json.dumps({k: str(v) if isinstance(v, Decimal) else v
                           for k, v in asdict(self.config).items()}, sort_keys=True))
        self.db.execute("INSERT INTO paper_trades VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
        self.db.commit()
        self.open_trades[trade_id] = dict(zip(
            [x[1] for x in self.db.execute("PRAGMA table_info(paper_trades)")], row))
        self._event(quote.time, trade_id, "entry", {"raw_quote": raw_entry, "fill": entry,
                     "slippage": self.config.slippage_per_side, "spread": quote.spread,
                     "lots": lots, "planned_risk": risk_cash})
        return True

    def on_quote(self, quote: Quote) -> int:
        quote.validate()
        if quote.symbol != "XAUUSD":
            raise ValueError("Paper execution accepts XAUUSD quotes only")
        closed = 0
        for trade_id, p in list(self.open_trades.items()):
            side = p["side"]
            exit_quote = quote.bid if side == "long" else quote.ask
            stop, target = D(str(p["stop"])), D(str(p["target"]))
            hit_stop = exit_quote <= stop if side == "long" else exit_quote >= stop
            hit_target = exit_quote >= target if side == "long" else exit_quote <= target
            if hit_stop:
                fill = exit_quote - self.config.slippage_per_side if side == "long" else exit_quote + self.config.slippage_per_side
                self._close(trade_id, quote.time, fill, "stop")
                closed += 1
            elif hit_target:
                fill = target - self.config.slippage_per_side if side == "long" else target + self.config.slippage_per_side
                self._close(trade_id, quote.time, fill, "take_profit")
                closed += 1
        return closed

    def on_bar_fallback(self, bar: Bar, *, half_spread: Decimal = D("0.07")) -> int:
        """Conservative stop-first fallback when a whole completed bar has no ticks."""
        if bar.symbol != "XAUUSD":
            raise ValueError("Paper execution accepts XAUUSD bars only")
        closed = 0
        for trade_id, p in list(self.open_trades.items()):
            side = p["side"]
            stop, target = D(str(p["stop"])), D(str(p["target"]))
            stop_hit = (bar.low - half_spread <= stop) if side == "long" else (bar.high + half_spread >= stop)
            target_hit = (bar.high - half_spread >= target) if side == "long" else (bar.low + half_spread <= target)
            if stop_hit:
                raw = min(stop, bar.open - half_spread) if side == "long" else max(stop, bar.open + half_spread)
                fill = raw - self.config.slippage_per_side if side == "long" else raw + self.config.slippage_per_side
                self._close(trade_id, bar.close_time, fill, "stop_bar_fallback")
                closed += 1
            elif target_hit:
                raw = target if side == "long" else target
                fill = raw - self.config.slippage_per_side if side == "long" else raw + self.config.slippage_per_side
                self._close(trade_id, bar.close_time, fill, "take_profit_bar_fallback")
                closed += 1
        return closed

    def _close(self, trade_id: str, when: datetime, fill: Decimal, reason: str):
        p = self.open_trades.pop(trade_id)
        side = p["side"]
        direction = D("1") if side == "long" else D("-1")
        entry = D(str(p["entry"]))
        lots = D(str(p["lots"]))
        multiplier = self.config.contract_value_per_price_unit_per_lot
        gross = (fill - entry) * direction * multiplier * lots
        commission = self.config.commission_per_lot_round_trip * lots
        net = gross - commission
        risk = D(str(p["risk_cash"]))
        r = net / risk if risk else D("0")
        self.db.execute("""UPDATE paper_trades SET status='closed',exit_time=?,exit_price=?,exit_reason=?,
                        gross_pnl=?,commission=?,net_pnl=?,r_multiple=? WHERE trade_id=?""",
                        (when.isoformat(), float(fill), reason, float(gross), float(commission),
                         float(net), float(r), trade_id))
        self.db.commit()
        self._event(when, trade_id, "exit", {"fill": fill, "reason": reason, "gross_pnl": gross,
                     "commission": commission, "net_pnl": net, "r_multiple": r})

    def summary(self) -> dict:
        rows = self.db.execute("SELECT arm,status,COUNT(*) n,COALESCE(SUM(net_pnl),0) pnl FROM paper_trades GROUP BY arm,status").fetchall()
        return {"by_arm": [dict(r) for r in rows],
                "open_positions": len(self.open_trades),
                "commission_assumption_per_lot_round_trip": str(self.config.commission_per_lot_round_trip),
                "slippage_per_side": str(self.config.slippage_per_side),
                "risk_fraction": str(self.config.risk_fraction)}

    def close(self):
        self.db.commit()
        self.db.close()
