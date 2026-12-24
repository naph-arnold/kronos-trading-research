from datetime import datetime, timedelta, timezone

import pytest

from research.smr1_forward.feed_adapter import FeedHistoryError, SQLiteFeedAdapter
from research.smr1_forward.mt5_feed import FeedStore
from trading.connectors.mt5 import Mt5Bar
from trading.marketdata import Bar

UTC = timezone.utc


def _add_m1(store, when, *, price="2000"):
    bar = Bar.create(
        symbol="XAUUSD", interval="1m", open_time=when,
        open=price, high=str(float(price) + 1), low=str(float(price) - 1),
        close=price, volume=10,
    )
    store.add_bar(Mt5Bar(bar, int(when.timestamp()), 10, 10),
                  forward_start=when - timedelta(days=10))


def test_adapter_reads_completed_bars_in_chronological_order(tmp_path):
    path = tmp_path / "feed.sqlite3"
    store = FeedStore(path)
    start = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
    _add_m1(store, start)
    _add_m1(store, start + timedelta(minutes=1))
    store.db.commit()
    store.close()

    adapter = SQLiteFeedAdapter(path)
    result = adapter.bars("1m", start=start, end=start + timedelta(minutes=2))
    adapter.close()
    assert len(result) == 2
    assert result[0].open_time == start
    assert result[1].open_time == start + timedelta(minutes=1)


def test_adapter_rejects_missing_prior_session_history(tmp_path):
    path = tmp_path / "feed.sqlite3"
    store = FeedStore(path)
    store.close()

    adapter = SQLiteFeedAdapter(path)
    with pytest.raises(FeedHistoryError):
        adapter.session_context(datetime(2026, 12, 21, 15, 0, tzinfo=UTC))
    adapter.close()


def test_adapter_is_read_only(tmp_path):
    path = tmp_path / "feed.sqlite3"
    store = FeedStore(path)
    store.close()

    adapter = SQLiteFeedAdapter(path)
    with pytest.raises(Exception):
        adapter.db.execute("INSERT INTO metadata(key,value) VALUES('x','y')")
    adapter.close()
