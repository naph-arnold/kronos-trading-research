"""Read-only SQLite adapter for causal SMR-1 forward dispatch.

This module does not connect to MT5 and cannot place orders. It reads completed
bars persisted by mt5_feed, validates session history, and prepares provider
contexts. The caller owns durable dispatch cursors and paper-ledger routing.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from research.smr1_forward.session_context import (
    build_smr1_session_context,
    preceding_session_window,
)
from trading.marketdata import Bar, Quote, validate_series

UTC = timezone.utc


class FeedHistoryError(RuntimeError):
    """Feed history is missing, stale, or unsuitable for strategy evaluation."""


class SQLiteFeedAdapter:
    """Typed read-only view over the collector's SQLite database."""

    def __init__(self, database: Path):
        if not database.exists():
            raise FileNotFoundError(database)
        self.db = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
        self.db.row_factory = sqlite3.Row

    def close(self) -> None:
        self.db.close()

    @staticmethod
    def _bar(row: sqlite3.Row) -> Bar:
        return Bar.create(
            symbol="XAUUSD",
            interval=str(row["interval"]),
            open_time=datetime.fromisoformat(row["open_time_utc"]),
            open=row["open"], high=row["high"], low=row["low"],
            close=row["close"], volume=row["tick_volume"],
        )

    def bars(self, interval: str, *, start: datetime, end: datetime,
             forward_only: bool = True) -> list[Bar]:
        if interval not in {"1m", "5m", "15m", "4h"}:
            raise ValueError("Unsupported SMR-1 feed interval")
        if start.tzinfo is None or end.tzinfo is None or start >= end:
            raise ValueError("start/end must be timezone-aware and start < end")
        sql = """SELECT * FROM bars
                 WHERE interval=? AND open_time_utc>=? AND close_time_utc<=?"""
        args: list[object] = [interval, start.astimezone(UTC).isoformat(),
                              end.astimezone(UTC).isoformat()]
        if forward_only:
            sql += " AND record_class='forward'"
        sql += " ORDER BY open_time_utc"
        rows = self.db.execute(sql, args).fetchall()
        result = [self._bar(row) for row in rows]
        if result:
            validate_series(result, allow_gaps=True)
        return result

    def quotes(self, *, start: datetime, end: datetime) -> list[Quote]:
        rows = self.db.execute(
            """SELECT quote_time_utc,bid,ask FROM quotes
               WHERE quote_time_utc>=? AND quote_time_utc<=?
               ORDER BY quote_time_utc""",
            (start.astimezone(UTC).isoformat(), end.astimezone(UTC).isoformat()),
        ).fetchall()
        return [Quote.create(
            symbol="XAUUSD", bid=row["bid"], ask=row["ask"],
            time=datetime.fromisoformat(row["quote_time_utc"]),
        ) for row in rows]

    def session_context(self, signal_time: datetime) -> dict:
        """Build context only when the session and intervening M1 history are complete."""
        if signal_time.tzinfo is None or signal_time.utcoffset() is None:
            raise FeedHistoryError("Signal timestamp must be timezone-aware")
        signal_time = signal_time.astimezone(UTC)
        window = preceding_session_window(signal_time)
        # Include all rows needed by the context builder, but never use warmup
        # rows as forward evidence. Warmup is used only to initialise indicators.
        rows = self.db.execute(
            """SELECT * FROM bars
               WHERE interval='1m' AND open_time_utc>=? AND close_time_utc<=?
               ORDER BY open_time_utc""",
            (window.start_utc.isoformat(), signal_time.isoformat()),
        ).fetchall()
        bars = [self._bar(row) for row in rows]
        try:
            context = build_smr1_session_context(bars, signal_time)
        except (ValueError, AssertionError) as exc:
            raise FeedHistoryError(str(exc)) from exc

        # The prior session's 180 minutes are explicitly checked by the
        # context builder. Also require every expected post-session minute:
        # gaps are rejected conservatively, including maintenance gaps, until
        # a broker-session calendar is configured and independently tested.
        after = [bar for bar in bars if bar.open_time >= window.end_utc]
        if after:
            expected = window.end_utc
            for bar in after:
                if bar.open_time != expected:
                    raise FeedHistoryError(
                        f"Incomplete post-session M1 history at {expected.isoformat()}"
                    )
                expected = bar.close_time
            if expected != signal_time:
                raise FeedHistoryError(
                    f"Post-session M1 history ends at {expected.isoformat()}, "
                    f"not signal time {signal_time.isoformat()}"
                )
        elif signal_time > window.end_utc:
            raise FeedHistoryError("No post-session M1 history available")
        return context
