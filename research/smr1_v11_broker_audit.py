"""Read-only Exness/MT5 broker audit for SMR-1 V1.1.

Collects broker-reported contract data, historical M1 spread fields, recent bid/ask
ticks, observed data gaps, server-clock verification and account-history commission
evidence. It never places, modifies or closes orders.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from trading.connectors.mt5 import (
    Mt5ReadOnlyConnector,
    commission_evidence,
    read_ticks,
    spread_statistics,
)
from trading.marketdata import validate_series


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * (len(ordered) - 1)))]


def session_name(moment: datetime) -> str | None:
    local = moment.astimezone(ZoneInfo("America/New_York"))
    minute = local.hour * 60 + local.minute
    if 19 * 60 <= minute < 22 * 60:
        return "tokyo"
    if 8 * 60 <= minute < 11 * 60:
        return "newyork"
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weeks", type=int, default=8)
    parser.add_argument("--tick-days", type=int, default=3)
    parser.add_argument("--symbol", default=os.environ.get("SMR1_MT5_SYMBOL", "XAUUSD"))
    args = parser.parse_args()
    if not 2 <= args.weeks <= 26 or not 1 <= args.tick_days <= 14:
        parser.error("--weeks must be 2..26 and --tick-days must be 1..14")

    from research.phase2_xauusd import server_tz_from_args

    config = json.loads(Path("research/configs/smr1_v11_xauusd_m5_m1.json").read_text(encoding="utf-8"))
    server_tz = server_tz_from_args(config["server_tz"])
    login = os.environ.get("MT5_DEMO_LOGIN")
    conn = Mt5ReadOnlyConnector(
        server_tz=server_tz,
        terminal_path=os.environ.get("MT5_TERMINAL_PATH"),
        login=int(login) if login else None,
        password=os.environ.get("MT5_DEMO_PASSWORD"),
        server=os.environ.get("MT5_DEMO_SERVER"),
    )
    report: dict = {"generated_at_utc": datetime.now(timezone.utc).isoformat(),
                    "requested_symbol": args.symbol, "read_only": True}
    try:
        connected = conn.connect()
        if not connected.get("is_demo"):
            raise RuntimeError("Refusing audit: connected MT5 account is not demo")
        name = args.symbol
        mt5 = conn._require()
        if not mt5.symbol_select(name, True):
            name = conn.discover_xauusd()
        info = conn.symbol_specification(name)
        report["account"] = {"is_demo": True, "server": connected.get("server"),
                             "currency": connected.get("currency")}
        report["instrument"] = info.to_record()
        raw_symbol = mt5.symbol_info(name)
        raw_symbol = raw_symbol._asdict() if hasattr(raw_symbol, "_asdict") else dict(raw_symbol)
        report["commission_evidence"] = commission_evidence(conn, name)

        now = datetime.now(timezone.utc)
        start = now - timedelta(weeks=args.weeks)
        bars = conn.history(name, "1m", start, now - timedelta(minutes=1))
        if not bars:
            raise RuntimeError("No M1 history returned for the requested audit period")
        raw_bars = [item.bar for item in bars]
        gaps = validate_series(raw_bars, allow_gaps=True)
        point = Decimal(str(info.fields.get("point") or 0))
        report["history"] = {
            "bars": len(bars), "from_utc": raw_bars[0].open_time.isoformat(),
            "to_utc": raw_bars[-1].close_time.isoformat(),
            "spread_from_m1_bar_fields": spread_statistics(bars, point) if point > 0 else None,
            "gap_count": len(gaps),
            "gaps_over_2_minutes": [
                {"start_utc": a.isoformat(), "end_utc": b.isoformat(),
                 "minutes": round((b - a).total_seconds() / 60, 2)}
                for a, b in gaps if (b - a) > timedelta(minutes=2)
            ][:250],
        }

        tick_start = now - timedelta(days=args.tick_days)
        ticks = read_ticks(conn, name, tick_start, now, chunk=timedelta(hours=6))
        by_session: dict[str, list[float]] = {"tokyo": [], "newyork": []}
        all_spreads = []
        for stamp, bid, ask in ticks:
            spread = ask - bid
            if spread < 0:
                continue
            all_spreads.append(spread)
            session = session_name(stamp)
            if session:
                by_session[session].append(spread)
        def spread_summary(values: list[float]) -> dict:
            return {"ticks": len(values), "median": percentile(values, .50),
                    "p90": percentile(values, .90), "p95": percentile(values, .95),
                    "p99": percentile(values, .99), "max": max(values) if values else None,
                    "mean": statistics.fmean(values) if values else None}
        report["tick_spreads_price_units"] = {
            "period_days": args.tick_days, "all": spread_summary(all_spreads),
            "tokyo_19_to_22_new_york": spread_summary(by_session["tokyo"]),
            "new_york_08_to_11_new_york": spread_summary(by_session["newyork"]),
        }
        try:
            report["server_clock"] = conn.verify_server_time(name)
        except Exception as exc:
            report["server_clock"] = {"verified": False, "error": f"{type(exc).__name__}: {exc}"}
        report["swap"] = {
            "mode": raw_symbol.get("swap_mode"),
            "long": raw_symbol.get("swap_long"),
            "short": raw_symbol.get("swap_short"),
            "triple_rollover_day": raw_symbol.get("swap_rollover3days"),
            "note": "MT5 symbol values are broker-reported; verify units and actual rollover booking with Exness. Tick-spread windows are the configured 3-hour Tokyo (19:00-22:00 New York) and New York (08:00-11:00 New York) strategy windows.",
        }
        report["read_only_guarantee"] = (
            "The connector exposes an allowlist of read-only MT5 functions; no order-send or "
            "position-modification function is available."
        )
    finally:
        conn.shutdown()
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
