from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from research.smr1_forward.arms import PaperSignal
from research.smr1_forward.execution import ExecutionConfig, PaperExecution
from trading.marketdata import Bar, Quote

UTC = timezone.utc


def signal(arm="A", side="long"):
    t = datetime(2026, 12, 1, 14, 0, tzinfo=UTC)
    if side == "long":
        return PaperSignal(arm, "newyork", side, t, 2000.0, 1998.0, 2006.0,
                           2002.0, 1998.0, 2000.0, (2000.0, 2001.0))
    return PaperSignal(arm, "newyork", side, t, 2000.0, 2002.0, 1994.0,
                       2002.0, 1998.0, 2000.0, (1999.0, 2000.0))


def quote(t, bid, ask):
    return Quote.create(symbol="XAUUSD", bid=str(bid), ask=str(ask), time=t)


def test_entry_sizing_respects_one_percent_risk_cap_and_persists(tmp_path):
    db = tmp_path / "paper.sqlite3"
    engine = PaperExecution(db)
    assert engine.config.risk_fraction == D("0.01")
    t = datetime(2026, 12, 1, 14, 1, tzinfo=UTC)
    assert engine.on_signal(signal(), quote(t, 2000.0, 2000.2))
    trade = next(iter(engine.open_trades.values()))
    assert D(str(trade["risk_cash"])) <= D("100")
    assert D(str(trade["lots"])) >= D("0.01")
    engine.close()
    resumed = PaperExecution(db)
    assert len(resumed.open_trades) == 1
    resumed.close()


def test_duplicate_signal_cannot_open_second_trade(tmp_path):
    engine = PaperExecution(tmp_path / "paper.sqlite3")
    t = datetime(2026, 12, 1, 14, 1, tzinfo=UTC)
    q = quote(t, 2000, 2000.2)
    assert engine.on_signal(signal(), q)
    assert not engine.on_signal(signal(), q)
    assert len(engine.open_trades) == 1
    engine.close()


def test_long_and_short_exits_use_executable_quote_side(tmp_path):
    engine = PaperExecution(tmp_path / "paper.sqlite3")
    t = datetime(2026, 12, 1, 14, 1, tzinfo=UTC)
    assert engine.on_signal(signal("A", "long"), quote(t, 2000, 2000.2))
    assert engine.on_quote(quote(t + timedelta(seconds=1), 1997.9, 1998.0)) == 1
    assert engine.db.execute("SELECT exit_reason FROM paper_trades").fetchone()[0] == "stop"

    short = signal("B", "short")
    assert engine.on_signal(short, quote(t, 1999.8, 2000.0))
    assert engine.on_quote(quote(t + timedelta(seconds=2), 2002.1, 2002.2)) == 1
    assert engine.db.execute("SELECT COUNT(*) FROM paper_trades WHERE status='closed'").fetchone()[0] == 2
    engine.close()


def test_spread_limit_and_invalid_levels_reject_entry(tmp_path):
    engine = PaperExecution(tmp_path / "paper.sqlite3")
    t = datetime(2026, 12, 1, 14, 1, tzinfo=UTC)
    assert not engine.on_signal(signal(), quote(t, 1999, 2001))
    bad = PaperSignal("A", "newyork", "long", t, 2000, 2001, 2005,
                      2002, 1998, 2000, (2000, 2001))
    assert not engine.on_signal(bad, quote(t, 2000, 2000.2))
    engine.close()


def test_stop_first_when_bar_touches_stop_and_target(tmp_path):
    engine = PaperExecution(tmp_path / "paper.sqlite3")
    t = datetime(2026, 12, 1, 14, 1, tzinfo=UTC)
    assert engine.on_signal(signal(), quote(t, 2000, 2000.2))
    bar = Bar.create(symbol="XAUUSD", interval="1m", open_time=t + timedelta(minutes=1),
                     open=2000, high=2006, low=1997, close=2002)
    assert engine.on_bar_fallback(bar) == 1
    row = engine.db.execute("SELECT exit_reason,net_pnl FROM paper_trades").fetchone()
    assert row[0] == "stop_bar_fallback"
    assert row[1] < 0
    engine.close()


def test_config_is_frozen_for_existing_test_database(tmp_path):
    db = tmp_path / "paper.sqlite3"
    first = PaperExecution(db)
    first.close()
    changed = ExecutionConfig(slippage_per_side=D("0.05"))
    with pytest.raises(RuntimeError, match="differs from the registered test"):
        PaperExecution(db, changed)

def test_demo_balance_initializes_paper_equity_once(tmp_path):
    account = {"is_demo": True, "trade_mode": 0, "balance": 2500.0, "currency": "USD"}
    engine = PaperExecution.from_verified_demo_account(
        tmp_path / "demo_equity.sqlite3", account,
        contract_value_per_price_unit_per_lot=D("100"),
        lot_step=D("0.01"), min_lot=D("0.01"), max_lot=D("100"))
    assert engine.config.paper_equity == D("2500.0")
    assert engine.config.currency == "USD"
    engine.close()


def test_live_account_cannot_initialize_paper_equity(tmp_path):
    account = {"is_demo": False, "trade_mode": 2, "balance": 2500.0, "currency": "USD"}
    with pytest.raises(RuntimeError, match="verified MT5 demo"):
        PaperExecution.from_verified_demo_account(
            tmp_path / "live_rejected.sqlite3", account,
            contract_value_per_price_unit_per_lot=D("100"),
            lot_step=D("0.01"), min_lot=D("0.01"), max_lot=D("100"))


def test_demo_equity_and_currency_cannot_be_overridden(tmp_path):
    account = {"is_demo": True, "trade_mode": 0, "balance": 2500.0, "currency": "USD"}
    with pytest.raises(ValueError, match="directly from the verified demo account"):
        PaperExecution.from_verified_demo_account(
            tmp_path / "override_rejected.sqlite3", account,
            contract_value_per_price_unit_per_lot=D("100"),
            lot_step=D("0.01"), min_lot=D("0.01"), max_lot=D("100"),
            config_overrides={"paper_equity": D("10000")})
