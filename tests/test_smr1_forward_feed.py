from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from research.smr1_forward.mt5_feed import FeedConfig, FeedStore, LiveFeedCollector
from trading.clock import fixed_offset
from trading.connectors.mt5 import Mt5Bar
from trading.marketdata import Bar, Quote

UTC = timezone.utc


class FakeConnector:
    def __init__(self, *, demo=True, symbol="XAUUSD"):
        self.server_tz = fixed_offset(0, "test_utc")
        self.connected = False
        self.demo = demo
        self.symbol = symbol
        self.closed = False

    def connect(self):
        self.connected = True
        return {"is_demo": self.demo, "trade_mode": 0 if self.demo else 2}

    def shutdown(self):
        self.connected = False
        self.closed = True

    def discover_xauusd(self):
        return self.symbol

    def verify_server_time(self, name, *, now=None):
        assert name == "XAUUSD"
        return {"offset_hours": 0.0}

    def history(self, name, interval, start, end):
        assert name == "XAUUSD"
        return []

    def quote(self, name, *, now=None, max_age=timedelta(seconds=30)):
        return Quote.create(symbol="XAUUSD", bid="2000.0", ask="2000.2",
                            time=now or datetime.now(UTC))


def test_store_is_idempotent_for_bars_and_quotes(tmp_path):
    store = FeedStore(tmp_path / "feed.sqlite3")
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    bar = Bar.create(symbol="XAUUSD", interval="1m", open_time=now,
                     open="2000", high="2001", low="1999", close="2000.5")
    wrapped = Mt5Bar(bar, int(now.timestamp()), 20, 100)
    assert store.add_bar(wrapped, forward_start=now + timedelta(minutes=1))
    assert not store.add_bar(wrapped, forward_start=now + timedelta(minutes=1))
    quote = Quote.create(symbol="XAUUSD", bid="2000", ask="2000.2", time=now)
    assert store.add_quote(quote, raw_server_time=now.replace(tzinfo=None).isoformat())
    assert not store.add_quote(quote, raw_server_time=now.replace(tzinfo=None).isoformat())
    assert store.counts()["bars"]["1m"] == 1
    assert store.counts()["quotes"] == 1
    store.close()


def test_collector_requires_demo_account(tmp_path):
    connector = FakeConnector(demo=False)
    store = FeedStore(tmp_path / "feed.sqlite3")
    collector = LiveFeedCollector(connector, FeedConfig(tmp_path / "feed.sqlite3"), store)
    with pytest.raises(RuntimeError, match="not verified demo"):
        collector.connect_and_verify(initial=True)
    assert connector.closed
    store.close()


def test_collector_requires_exact_xauusd_symbol(tmp_path):
    connector = FakeConnector(symbol="XAUUSD247")
    store = FeedStore(tmp_path / "feed.sqlite3")
    collector = LiveFeedCollector(connector, FeedConfig(tmp_path / "feed.sqlite3"), store)
    with pytest.raises(RuntimeError, match="Expected exact symbol XAUUSD"):
        collector.connect_and_verify(initial=True)
    assert connector.closed
    store.close()


def test_forward_start_survives_reconnect(tmp_path):
    connector = FakeConnector()
    store = FeedStore(tmp_path / "feed.sqlite3")
    collector = LiveFeedCollector(connector, FeedConfig(tmp_path / "feed.sqlite3"), store)
    collector.connect_and_verify(initial=True)
    original = store.get_meta("forward_start_utc")
    connector.shutdown()
    collector.connect_and_verify(initial=False)
    assert store.get_meta("forward_start_utc") == original
    store.close()
    connector.shutdown()
