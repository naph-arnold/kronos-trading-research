"""Read-only live MT5 feed collector for the SMR-1 forward-test workspace.

Phase 1 only: collect completed candles and bid/ask quotes into SQLite.
This module deliberately contains no strategy evaluation or order-routing code.
Run on the Windows machine hosting the logged-in Exness demo terminal.
"""
from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol

from trading.clock import fixed_offset
from trading.connectors.mt5 import Mt5ReadOnlyConnector
from trading.marketdata import INTERVALS

UTC = timezone.utc
INTERVALS_TO_COLLECT = ("1m", "5m", "15m", "4h")
LOG = logging.getLogger("kronos.smr1_forward.feed")


class FeedConnector(Protocol):
    server_tz: object
    connected: bool

    def connect(self) -> dict: ...
    def shutdown(self) -> None: ...
    def discover_xauusd(self) -> str: ...
    def verify_server_time(self, name: str, *, now: datetime | None = None) -> dict: ...
    def quote(self, name: str, *, now: datetime | None = None,
              max_age: timedelta = timedelta(seconds=30)): ...
    def history(self, name: str, interval: str, start: datetime, end: datetime): ...


@dataclass(frozen=True)
class FeedConfig:
    database: Path
    symbol: str = "XAUUSD"
    poll_seconds: float = 2.0
    quote_max_age_seconds: int = 30
    warmup_days: int = 5


class FeedStore:
    """Append-only SQLite store; duplicate bars/quotes are idempotently ignored."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), timeout=30)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS metadata (
            key TEXT PRIMARY KEY, value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS bars (
            interval TEXT NOT NULL, open_time_utc TEXT NOT NULL, close_time_utc TEXT NOT NULL,
            raw_server_time INTEGER NOT NULL, open REAL NOT NULL, high REAL NOT NULL,
            low REAL NOT NULL, close REAL NOT NULL, tick_volume INTEGER NOT NULL,
            spread_points INTEGER NOT NULL, record_class TEXT NOT NULL,
            PRIMARY KEY(interval, open_time_utc)
        );
        CREATE TABLE IF NOT EXISTS quotes (
            quote_time_utc TEXT PRIMARY KEY, raw_server_time TEXT NOT NULL,
            bid REAL NOT NULL, ask REAL NOT NULL, spread REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, event_time_utc TEXT NOT NULL,
            kind TEXT NOT NULL, detail TEXT NOT NULL
        );
        """)
        self.db.commit()

    def get_meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
        return None if row is None else row[0]

    def set_meta(self, key: str, value: str) -> None:
        self.db.execute("INSERT INTO metadata(key,value) VALUES(?,?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
        self.db.commit()

    def last_bar_close(self, interval: str) -> datetime | None:
        row = self.db.execute("SELECT close_time_utc FROM bars WHERE interval=? "
                              "ORDER BY close_time_utc DESC LIMIT 1", (interval,)).fetchone()
        return None if row is None else datetime.fromisoformat(row[0])

    def add_bar(self, item, *, forward_start: datetime) -> bool:
        wrapped = item
        bar = wrapped.bar
        record_class = "forward" if bar.close_time >= forward_start else "warmup"
        cur = self.db.execute(
            "INSERT OR IGNORE INTO bars VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (bar.interval, bar.open_time.isoformat(), bar.close_time.isoformat(),
             int(wrapped.server_time), float(bar.open), float(bar.high), float(bar.low),
             float(bar.close), int(wrapped.tick_volume), int(wrapped.spread_points), record_class))
        return cur.rowcount == 1

    def add_quote(self, quote, *, raw_server_time: str) -> bool:
        cur = self.db.execute(
            "INSERT OR IGNORE INTO quotes VALUES(?,?,?,?,?)",
            (quote.time.isoformat(), raw_server_time, float(quote.bid), float(quote.ask),
             float(quote.spread)))
        return cur.rowcount == 1

    def event(self, kind: str, detail: str, at: datetime | None = None) -> None:
        self.db.execute("INSERT INTO events(event_time_utc,kind,detail) VALUES(?,?,?)",
                        ((at or datetime.now(UTC)).isoformat(), kind, detail))
        self.db.commit()

    def counts(self) -> dict:
        bars = {row[0]: row[1] for row in self.db.execute(
            "SELECT interval,COUNT(*) FROM bars GROUP BY interval")}
        quotes = self.db.execute("SELECT COUNT(*) FROM quotes").fetchone()[0]
        return {"bars": bars, "quotes": quotes}

    def close(self) -> None:
        self.db.commit()
        self.db.close()


class LiveFeedCollector:
    def __init__(self, connector: FeedConnector, config: FeedConfig, store: FeedStore | None = None):
        self.connector = connector
        self.config = config
        self.store = store or FeedStore(config.database)
        self.symbol: str | None = None
        self.forward_start = datetime.now(UTC)
        self.clock_verified = False

    def connect_and_verify(self, *, initial: bool = False) -> None:
        account = self.connector.connect()
        if account.get("is_demo") is not True or account.get("trade_mode") != 0:
            self.connector.shutdown()
            raise RuntimeError("Refusing to collect: MT5 account is not verified demo mode")
        symbol = self.connector.discover_xauusd()
        if symbol != self.config.symbol:
            self.connector.shutdown()
            raise RuntimeError(f"Expected exact symbol {self.config.symbol}, discovered {symbol}")
        self.connector.verify_server_time(symbol, now=datetime.now(UTC))
        self.symbol = symbol
        self.clock_verified = True
        self.store.set_meta("symbol", symbol)
        self.store.set_meta("server_timezone", self.connector.server_tz.name)
        self.store.set_meta("clock_verified_at_utc", datetime.now(UTC).isoformat())
        if initial:
            self.forward_start = datetime.now(UTC)
            self.store.set_meta("forward_start_utc", self.forward_start.isoformat())
        else:
            stored_start = self.store.get_meta("forward_start_utc")
            if stored_start is None:
                self.connector.shutdown()
                raise RuntimeError("Existing test database has no pre-registered forward start")
            self.forward_start = datetime.fromisoformat(stored_start)
        self.store.event("connected", json.dumps({"symbol": symbol, "demo": True,
                                                   "server_timezone": self.connector.server_tz.name,
                                                   "reconnect": not initial}))
        # Load indicator context until the warmup is complete. If startup was interrupted
        # part-way through, the next run safely retries; INSERT OR IGNORE prevents duplicates.
        if self.store.get_meta("warmup_complete") != "true":
            start = datetime.now(UTC) - timedelta(days=self.config.warmup_days)
            for interval in INTERVALS_TO_COLLECT:
                for item in self.connector.history(symbol, interval, start, datetime.now(UTC)):
                    self.store.add_bar(item, forward_start=self.forward_start)
            self.store.db.commit()
            self.store.set_meta("warmup_complete", "true")

    def poll_once(self) -> dict:
        if not self.connector.connected or self.symbol is None or not self.clock_verified:
            raise RuntimeError("Feed is not connected and clock-verified")
        now = datetime.now(UTC)
        counts = {"bars_added": 0, "quotes_added": 0}
        for interval in INTERVALS_TO_COLLECT:
            last = self.store.last_bar_close(interval)
            # Re-read a small overlap to tolerate a just-closed bar and make inserts idempotent.
            start = (last - INTERVALS[interval] * 2) if last else now - timedelta(days=1)
            for item in self.connector.history(self.symbol, interval, start, now):
                if item.bar.close_time <= now and self.store.add_bar(item, forward_start=self.forward_start):
                    counts["bars_added"] += 1
        quote = self.connector.quote(self.symbol, now=now,
                                     max_age=timedelta(seconds=self.config.quote_max_age_seconds))
        raw_server = self.connector.server_tz.to_server(quote.time).isoformat()
        if self.store.add_quote(quote, raw_server_time=raw_server):
            counts["quotes_added"] += 1
        self.store.db.commit()
        self.store.set_meta("last_successful_poll_utc", now.isoformat())
        self.store.set_meta("last_counts_json", json.dumps(counts))
        return counts

    def run_forever(self) -> None:
        # Reuse an existing database to resume the same test after a restart.
        # A separate database path is required to register a genuinely new test.
        initial = self.store.get_meta("forward_start_utc") is None
        self.connect_and_verify(initial=initial)
        LOG.info("Collecting %s read-only; database=%s", self.symbol, self.config.database)
        try:
            while True:
                try:
                    result = self.poll_once()
                    LOG.info("poll=%s totals=%s", result, self.store.counts())
                except Exception as exc:
                    self.store.event("feed_error", f"{type(exc).__name__}: {exc}")
                    LOG.exception("Feed poll failed; no strategy decisions are permitted during this interval")
                    self.connector.shutdown()
                    time.sleep(3)
                    self.connect_and_verify(initial=False)
                time.sleep(self.config.poll_seconds)
        except KeyboardInterrupt:
            self.store.event("stopped", "KeyboardInterrupt")
        finally:
            self.connector.shutdown()
            self.store.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Kronos SMR-1 read-only MT5 feed collector")
    parser.add_argument("--database", default="data/smr1_forward/feed.sqlite3")
    parser.add_argument("--poll-seconds", type=float, default=2.0)
    parser.add_argument("--warmup-days", type=int, default=5)
    args = parser.parse_args()
    if args.poll_seconds < 1 or args.warmup_days < 1:
        parser.error("--poll-seconds must be >=1 and --warmup-days must be >=1")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # The user's fresh Exness tick check indicated UTC+0. Connector still verifies this offset
    # against a fresh tick at startup; a mismatch fails closed.
    connector = Mt5ReadOnlyConnector(server_tz=fixed_offset(0, "exness_verified_utc_plus_0"))
    collector = LiveFeedCollector(connector, FeedConfig(Path(args.database),
                                                          poll_seconds=args.poll_seconds,
                                                          warmup_days=args.warmup_days))
    collector.run_forever()


if __name__ == "__main__":
    main()
