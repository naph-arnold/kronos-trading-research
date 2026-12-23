"""SMR-1 V1.1 dedicated M1 read-only MT5 demo shadow runner.

This runner is deliberately separate from the M15 Phase 2D runner. It uses the
existing ShadowEngine/risk engine and an MT5 allowlist connector; it has no
order-routing interface. New entries remain blocked unless broker session
verification, market health, calendar coverage, and demo-mode checks pass.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from trading.audit import to_jsonable
from trading.breaker import CircuitBreaker
from trading.clock import ServerTimeZone
from trading.common import Market, ValidationError
from trading.config import load_demo_environment
from trading.daily import DailyLossLedger, DayBoundary
from trading.health import MarketHealthMonitor
from trading.marketcal.events import EventStore
from trading.marketcal.service import CalendarService, official_providers, structured_file_provider
from trading.marketdata import Bar, Quote
from trading.sessions import TradingCalendar
from trading.shadow.costs import SwapSpec
from trading.shadow.engine import BookSpec, EngineSettings, ShadowEngine
from trading.shadow.store import ShadowStore
from trading.strategies.smr1_v11 import SMR1V11Shadow

MARKET = Market.XAUUSD_MT5
log = logging.getLogger("research.smr1_v11_shadow")


def _utc(value: str) -> datetime:
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        raise ValueError("timestamps must include a timezone")
    return moment.astimezone(timezone.utc)


def _server_tz(name: str) -> ServerTimeZone:
    from research.phase2_xauusd import server_tz_from_args
    return server_tz_from_args(name)


class M1Mt5Feed:
    """Closed M1 bars and ticks through the read-only MT5 connector."""

    def __init__(self, config: dict):
        from trading.connectors.mt5 import Mt5ReadOnlyConnector
        login = os.environ.get("MT5_DEMO_LOGIN")
        self.conn = Mt5ReadOnlyConnector(
            server_tz=_server_tz(config["server_tz"]),
            terminal_path=os.environ.get("MT5_TERMINAL_PATH"),
            login=int(login) if login else None,
            password=os.environ.get("MT5_DEMO_PASSWORD"),
            server=os.environ.get("MT5_DEMO_SERVER"),
        )
        self.name: str | None = None

    def connect(self) -> dict:
        summary = self.conn.connect()
        self.name = self.conn.discover_xauusd()
        return summary

    def reconnect(self) -> dict:
        try:
            self.conn.shutdown()
        except Exception:  # already disconnected
            pass
        return self.connect()

    def specification(self):
        return self.conn.symbol_specification(self.name)

    def symbol_info(self) -> dict:
        from trading.connectors.mt5 import _as_dict
        return _as_dict(self.conn._require().symbol_info(self.name))

    def account_state(self) -> dict:
        from trading.connectors.mt5 import _as_dict
        mt5 = self.conn._require()
        account = _as_dict(mt5.account_info())
        return {
            "balance": account.get("balance"),
            "equity": account.get("equity"),
            "trade_mode": account.get("trade_mode"),
            "positions_total": mt5.positions_total(),
            "orders_total": mt5.orders_total(),
        }

    def verify_clock(self) -> dict:
        return self.conn.verify_server_time(self.name)

    def closed_bars(self, start: datetime, end: datetime) -> list[Bar]:
        return [item.bar for item in self.conn.history(self.name, "1m", start, end)]

    def ticks(self, start: datetime, end: datetime) -> list[Quote]:
        from trading.connectors.mt5 import read_ticks
        return [
            Quote.create(symbol="XAUUSD", bid=bid, ask=ask, time=stamp)
            for stamp, bid, ask in read_ticks(
                self.conn, self.name, start, end, chunk=timedelta(hours=1)
            )
        ]

    def shutdown(self) -> None:
        self.conn.shutdown()


class SMR1V11Runner:
    def __init__(self, config: dict, state_dir: Path):
        self.config = config
        self.state_dir = state_dir
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.server_tz = _server_tz(config["server_tz"])
        self.feed = M1Mt5Feed(config)
        self.store = ShadowStore(state_dir / "shadow.sqlite")
        self.breaker = CircuitBreaker(
            MARKET, kill_file=state_dir / "KILL", state_path=state_dir / "breaker.json"
        )
        self.engine: ShadowEngine | None = None
        self.calendar_service: CalendarService | None = None
        self.event_guard = lambda _now: "event calendar not initialized (fail closed)"
        self.coverage_end: datetime | None = None
        self.last_calendar_refresh: datetime | None = None
        self.account_baseline: dict | None = None
        self.last_tick_cursor: datetime | None = None

    def _refresh_event_calendar(self, now: datetime) -> None:
        cal = self.config["calendar"]
        if self.calendar_service is None:
            providers = official_providers()
            providers.append(
                structured_file_provider(
                    Path(cal["cpi_nfp_file"]),
                    provider=cal["cpi_nfp_provider"],
                    series={"US_CPI", "US_NFP"},
                )
            )
            self.calendar_service = CalendarService(
                EventStore(self.state_dir / "calendar.sqlite"), providers
            )
        results = self.calendar_service.refresh(now)
        failures = {key: value.get("error") for key, value in results.items() if not value.get("ok")}
        self.store.event(now, "event_calendar_refresh", results=results, failures=failures)
        events = self.calendar_service.store.between(
            now - timedelta(days=1), now + timedelta(days=800)
        )
        relevant = [event.scheduled_at for event in events if event.series in ("US_CPI", "US_NFP")]
        self.coverage_end = max(relevant) if relevant else None
        self.event_guard = self.calendar_service.guard(MARKET)
        self.last_calendar_refresh = now

    def _guard(self, now: datetime) -> str | None:
        if self.coverage_end is None or now > self.coverage_end - timedelta(days=7):
            return "US CPI/NFP calendar coverage missing or expiring (fail closed)"
        return self.event_guard(now)

    def _provisional_calendar(self, now: datetime) -> TradingCalendar:
        from trading.marketcal.holidays import build_xauusd_calendar
        from trading.sessions import XAUUSD_NY_MARKET_HOURS
        calendar, _ = build_xauusd_calendar(
            XAUUSD_NY_MARKET_HOURS,
            (now - timedelta(days=120)).date(),
            (now + timedelta(days=120)).date(),
        )
        return calendar

    def _build_engine(self, now: datetime, bars: list[Bar]) -> None:
        from trading.marketcal.holidays import broker_xauusd_calendar, mark_broker_verified
        from trading.risk import RiskLimits
        from trading.shadow.costs import WEEKDAYS

        spec_cfg = self.config["instrument"]
        discovery = self.feed.specification()
        commissions = [Decimal(value) for value in self.config["commission_scenarios_usd_per_lot_round_trip"]]
        instruments = {
            commission: discovery.to_instrument_spec(commission_assumption=commission)
            for commission in commissions
        }
        instrument = instruments[commissions[0]]
        info = self.feed.symbol_info()
        point = Decimal(str(discovery.fields["point"]))
        usd_per_point = instrument.tick_value_loss / instrument.tick_size * point
        swap_info = info
        rollover = swap_info.get("swap_rollover3days")
        if swap_info.get("swap_mode") == 1 and rollover is not None and 0 <= int(rollover) <= 6:
            weekday = WEEKDAYS[(int(rollover) - 1) % 7]
            swap = SwapSpec(
                Decimal(str(swap_info["swap_long"])),
                Decimal(str(swap_info["swap_short"])),
                usd_per_point,
                weekday,
                self.server_tz,
                "MT5 symbol_info (read-only)",
                True,
            )
        else:
            fallback = self.config["swap_fallback"]
            swap = SwapSpec(
                Decimal(fallback["long_points_per_lot_night"]),
                Decimal(fallback["short_points_per_lot_night"]),
                Decimal(fallback["usd_per_point_per_lot"]),
                fallback["triple_weekday_server"],
                self.server_tz,
                f"unverified fallback: {fallback['source']}",
                False,
            )
        swap.validate()
        risk_cfg = self.config["risk"]
        limits = RiskLimits(
            market=MARKET,
            max_spread=Decimal(risk_cfg["max_spread"]),
            slippage_allowance=Decimal(risk_cfg["slippage_allowance"]),
            risk_fraction=Decimal(risk_cfg["max_risk_fraction"]),
            daily_loss_halt_fraction=Decimal(risk_cfg["daily_loss_halt_fraction"]),
            aggregate_risk_fraction=Decimal(risk_cfg["aggregate_risk_fraction"]),
        )
        limits.validate()
        health_cfg = self.config["health"]
        health = MarketHealthMonitor(
            MARKET,
            max_quote_age=timedelta(seconds=health_cfg["max_quote_age_s"]),
            max_quote_gap=timedelta(seconds=health_cfg["max_quote_gap_s"]),
            abnormal_spread_multiple=Decimal(health_cfg["abnormal_spread_multiple"]),
        )
        calendar = self._provisional_calendar(now)
        daily = DailyLossLedger(
            self.state_dir / "daily.sqlite",
            market=MARKET,
            boundary=DayBoundary.server(calendar.server_tz, calendar.risk_day_shift),
            halt_fraction=limits.daily_loss_halt_fraction,
        )
        equity = Decimal(str(self.account_baseline["balance"]))
        books = [
            BookSpec(
                book_id=f"smr1v11.e{equity}.c{commission}",
                strategy_key="smr1v11",
                initial_equity=equity,
                commission=commission,
            )
            for commission in commissions
        ]
        strategy_cfg = self.config["shadow_engine"]
        def strategy_factory(_key: str):
            return SMR1V11Shadow(
                tick_size=instrument.tick_size,
                dataset_id=strategy_cfg["dataset_id"],
            )
        self.engine = ShadowEngine(
            store=self.store,
            books=books,
            strategy_factory=strategy_factory,
            instruments=instruments,
            spec_retrieved_at=now,
            limits=limits,
            environment=load_demo_environment(),
            breaker=self.breaker,
            daily=daily,
            calendar=calendar,
            event_guard=self._guard,
            swap=swap,
            settings=EngineSettings(
                unseen_start=now,
                max_decision_latency=timedelta(seconds=self.config["runner"]["max_decision_latency_s"]),
                market=MARKET,
                interval="1m",
            ),
            health=health,
        )
        # Warm-up is processed as history only. EngineSettings.unseen_start prevents
        # any pre-start historical signal from becoming a simulated entry.
        if bars:
            self.engine.process(bars, [], now)
        if len(bars) >= 1000:
            broker_calendar, provenance = broker_xauusd_calendar(
                bars,
                server_tz=self.server_tz,
                start=(now - timedelta(weeks=self.config["calendar"]["session_weeks"] + 1)).date(),
                end=(now + timedelta(days=60)).date(),
                weeks=self.config["calendar"]["session_weeks"],
            )
            try:
                clock = self.feed.verify_clock()
                offset_ok = True
            except Exception as exc:  # market closed/stale tick: fail closed
                clock, offset_ok = {"error": type(exc).__name__}, False
            try:
                broker_calendar = mark_broker_verified(
                    broker_calendar, bars[-max(1000, len(bars)):],
                    offset_verified=offset_ok, min_bars=1000,
                )
            except ValidationError as exc:
                self.store.event(now, "broker_calendar_unverified", error=str(exc))
            self.engine.calendar = broker_calendar
            self.store.event(
                now, "broker_calendar_check",
                verification=broker_calendar.verification,
                clock=clock,
                broker_profile=provenance.get("broker_profile", {}).get("differences_vs_server_day"),
            )
        self.store.event(
            now, "smr1v11_engine_started",
            interval="1m", warmup_bars=len(bars), broker_spec=discovery.to_record(),
            swap_verified=swap.verified, commission_scenarios=[str(x) for x in commissions],
            risk_fraction=str(limits.risk_fraction),
        )

    def start(self) -> dict:
        environment = load_demo_environment()
        now = datetime.now(timezone.utc)
        summary = self.feed.connect()
        baseline = self.feed.account_state()
        if not summary.get("is_demo") or environment.execution_mode != "demo":
            raise ValidationError("Refusing to start: MT5 account and environment must both be demo")
        if baseline.get("positions_total") or baseline.get("orders_total"):
            raise ValidationError("Refusing to start while the MT5 demo account has open positions or orders")
        self.account_baseline = baseline
        self.store.event(now, "demo_account_baseline", account=summary, state=baseline)
        self._refresh_event_calendar(now)
        warmup_start = now - timedelta(days=int(self.config["runner"]["warmup_days"]))
        warmup = self.feed.closed_bars(warmup_start, now - timedelta(minutes=1))
        self._build_engine(now, warmup)
        return {
            "demo_verified": True,
            "warmup_bars": len(warmup),
            "engine": self.engine.status(),
            "calendar": self.engine.calendar.verification,
        }

    def poll(self) -> dict:
        assert self.engine is not None
        now = datetime.now(timezone.utc)
        symbol_info = self.feed.symbol_info()
        self.engine.health.record_mt5_trade_mode(int(symbol_info.get("trade_mode", -1)), now)
        start = self.engine.last_bar_close or (now - timedelta(minutes=5))
        end_limit = now - timedelta(seconds=self.config["runner"]["tick_settle_seconds"])
        bars = self.feed.closed_bars(start, end_limit)
        cursor = self.last_tick_cursor or (self.engine.last_tick.time if self.engine.last_tick else start)
        cursor = max(cursor, now - timedelta(hours=self.config["runner"]["max_tick_backfill_hours"]))
        totals = {"bars": 0, "ticks": 0, "deferred_ticks": 0, "signals": 0, "entries": 0, "exits": 0}
        pending = sorted(bars, key=lambda item: item.open_time)
        while cursor < end_limit:
            chunk_end = min(cursor + timedelta(minutes=self.config["runner"]["tick_chunk_minutes"]), end_limit)
            ticks = self.feed.ticks(cursor, chunk_end) if chunk_end > cursor else []
            release = [bar for bar in pending if bar.close_time <= max(chunk_end, cursor)]
            pending = pending[len(release):]
            counts = self.engine.process(release, ticks, now)
            for key in totals:
                totals[key] += counts[key]
            if counts["deferred_ticks"]:
                break
            cursor = max(cursor, chunk_end)
        self.last_tick_cursor = cursor
        self.store.set_meta("tick_cursor", cursor.isoformat())
        if self.last_calendar_refresh is None or now - self.last_calendar_refresh >= timedelta(hours=self.config["calendar"]["refresh_hours"]):
            self._refresh_event_calendar(now)
        state = self.feed.account_state()
        if self.account_baseline and any(
            state.get(key) != self.account_baseline.get(key)
            for key in ("balance", "positions_total", "orders_total")
        ):
            self.breaker.trip("MT5 account changed during read-only shadow test")
            self.store.event(now, "demo_account_changed", baseline=self.account_baseline, current=state)
        return totals

    def run(self, *, once: bool = False, max_minutes: float | None = None) -> dict:
        started = datetime.now(timezone.utc)
        try:
            result = self.start()
            while not (self.state_dir / "STOP").exists():
                if (self.state_dir / "KILL").exists():
                    self.store.event(datetime.now(timezone.utc), "kill_file")
                try:
                    result = {"poll": self.poll(), "status": self.engine.status()}
                except Exception as exc:
                    self.store.event(datetime.now(timezone.utc), "poll_error", error=f"{type(exc).__name__}: {str(exc)[:180]}")
                    log.exception("M1 shadow poll failed")
                    try:
                        self.feed.reconnect()
                    except Exception:
                        log.exception("MT5 reconnect failed")
                if once or (max_minutes is not None and datetime.now(timezone.utc) - started >= timedelta(minutes=max_minutes)):
                    break
                time.sleep(self.config["runner"]["poll_seconds"])
            self.store.event(datetime.now(timezone.utc), "runner_stopped")
            return result
        finally:
            try:
                self.feed.shutdown()
            except Exception:
                pass
            self.store.close()


def load_config(path: Path) -> dict:
    config = json.loads(path.read_text(encoding="utf-8"))
    required = ("server_tz", "instrument", "risk", "health", "calendar", "runner",
                "shadow_engine", "swap_fallback", "commission_scenarios_usd_per_lot_round_trip")
    missing = [key for key in required if key not in config]
    if missing:
        raise ValueError(f"SMR-1 runner config missing: {missing}")
    if config.get("execution_mode") != "paper_only" or config.get("simulation_only") is not True:
        raise ValueError("SMR-1 runner only accepts paper_only/simulation_only configuration")
    if config.get("live_trading_enabled") is not False:
        raise ValueError("Live trading must remain explicitly disabled")
    if config["shadow_engine"].get("interval") != "1m":
        raise ValueError("SMR-1 shadow engine must use M1 bars")
    if config["risk"].get("max_risk_fraction") != "0.005":
        raise ValueError("SMR-1 risk must remain capped at 0.5%")
    if config["risk"].get("daily_loss_halt_fraction") != "0.015":
        raise ValueError("Daily loss halt must remain 1.5%")
    if config["risk"].get("aggregate_risk_fraction") != "0.01":
        raise ValueError("Aggregate open risk must remain 1.0%")
    return config


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="research/configs/smr1_v11_xauusd_m5_m1.json")
    parser.add_argument("--state-dir", default=None)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--max-minutes", type=float, default=None)
    args = parser.parse_args()
    config = load_config(Path(args.config))
    state_dir = Path(args.state_dir or config["state_dir"])
    runner = SMR1V11Runner(config, state_dir)
    print(json.dumps(to_jsonable(runner.run(once=args.once, max_minutes=args.max_minutes)), indent=2, default=str))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
