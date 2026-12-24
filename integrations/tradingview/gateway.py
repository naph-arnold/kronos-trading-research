"""Isolated TradingView webhook inbox. Paper candidates only; no broker execution."""
from __future__ import annotations

import hmac
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

INBOX = Path(os.environ.get("KRONOS_TV_INBOX", "runtime/tradingview/inbox.jsonl"))
SECRET_ENV = "KRONOS_TV_WEBHOOK_SECRET"
CONSUMER_SECRET_ENV = "KRONOS_TV_CONSUMER_TOKEN"
MAX_BODY = 8192
_LOCK = threading.Lock()
_EVENT_RE = re.compile(r"^[A-Za-z0-9_.:-]{8,180}$")


class Alert(BaseModel):
    model_config = ConfigDict(extra="forbid")
    secret: str = Field(min_length=16, max_length=256)
    strategy_id: Literal["XAUUSD_H4_M15_M5_SMC_VWAP"]
    event_id: str = Field(min_length=8, max_length=180)
    symbol: str = Field(min_length=3, max_length=32)
    timeframe: Literal["5m"]
    side: Literal["long", "short"]
    event_type: Literal["candidate"]
    bar_close_ms: int = Field(gt=0)
    close: float = Field(gt=0)
    stop_reference: float = Field(gt=0)
    vwap: float = Field(gt=0)
    zone_type: Literal["FVG", "OB_CANDIDATE"]
    zone_low: float = Field(gt=0)
    zone_high: float = Field(gt=0)



class SMR1Alert(BaseModel):
    """OANDA TradingView SMR-1 analysis event. Research candidates only."""
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1]
    secret: str = Field(min_length=16, max_length=256)
    strategy_id: Literal["SMR1_OANDA_M1"]
    source: Literal["tradingview"]
    source_symbol: Literal["OANDA:XAUUSD"]
    symbol: Literal["XAUUSD"]
    timeframe: Literal["1m"]
    session: Literal["New York", "Tokyo"]
    session_date: str = Field(min_length=8, max_length=16)
    event_id: str = Field(min_length=8, max_length=180)
    event_type: Literal["opening_range_locked", "m1_msb", "m1_retest_candidate"]
    bar_close_ms: int = Field(gt=0)
    side: Literal["long", "short"] | None = None
    close: float | None = Field(default=None, gt=0)
    orh: float = Field(gt=0)
    orl: float = Field(gt=0)
    broken_level: float | None = Field(default=None, gt=0)


app = FastAPI(title="Kronos TradingView Paper Inbox", docs_url=None, redoc_url=None)
_seen: set[str] = set()


def _load_seen() -> None:
    if not INBOX.exists():
        return
    try:
        with INBOX.open("r", encoding="utf-8") as f:
            for line in f:
                try:
                    row = json.loads(line)
                    if isinstance(row.get("event_id"), str):
                        _seen.add(row["event_id"])
                except (json.JSONDecodeError, AttributeError):
                    continue
    except OSError:
        return


def _check_consumer_token(authorization: str | None) -> None:
    expected = os.environ.get(CONSUMER_SECRET_ENV, "")
    supplied = authorization.removeprefix("Bearer ").strip() if authorization else ""
    if len(expected) < 32 or not hmac.compare_digest(supplied, expected):
        raise HTTPException(401, "invalid consumer token")


_load_seen()


@app.get("/health")
def health():
    return {"service": "kronos-tradingview-paper-inbox", "status": "ok",
            "paper_only": True, "orders_possible": False}


@app.post("/webhook/tradingview", status_code=202)
async def receive(request: Request):
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise HTTPException(413, "payload too large")
    try:
        data = Alert.model_validate_json(raw)
    except Exception:
        raise HTTPException(422, "invalid TradingView candidate payload") from None

    expected = os.environ.get(SECRET_ENV, "")
    if len(expected) < 32 or not hmac.compare_digest(data.secret, expected):
        raise HTTPException(401, "invalid webhook secret")
    if not _EVENT_RE.fullmatch(data.event_id):
        raise HTTPException(422, "invalid event_id")
    if data.symbol.upper() not in {"XAUUSD", "XAUUSD.", "GOLD"}:
        raise HTTPException(422, "symbol is not allow-listed")
    if data.zone_low > data.zone_high:
        raise HTTPException(422, "zone_low exceeds zone_high")
    if data.side == "long" and data.stop_reference >= data.close:
        raise HTTPException(422, "long stop reference must be below close")
    if data.side == "short" and data.stop_reference <= data.close:
        raise HTTPException(422, "short stop reference must be above close")
    now_ms = int(time.time() * 1000)
    if data.bar_close_ms > now_ms + 60_000 or data.bar_close_ms < now_ms - 24 * 60 * 60 * 1000:
        raise HTTPException(422, "alert timestamp outside accepted window")

    record = data.model_dump(exclude={"secret"})
    record.update({"received_at_ms": now_ms, "source": "tradingview", "status": "unreviewed_paper_candidate"})
    with _LOCK:
        if data.event_id in _seen:
            return {"accepted": True, "duplicate": True, "paper_only": True}
        INBOX.parent.mkdir(parents=True, exist_ok=True)
        with INBOX.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, separators=(",", ":"), allow_nan=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        _seen.add(data.event_id)
    return {"accepted": True, "duplicate": False, "paper_only": True, "orders_possible": False}



@app.post("/webhook/tradingview/smr1", status_code=202)
async def receive_smr1(request: Request):
    """Accept OANDA XAUUSD SMR-1 chart-analysis events; never creates orders."""
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise HTTPException(413, "payload too large")
    try:
        data = SMR1Alert.model_validate_json(raw)
    except Exception:
        raise HTTPException(422, "invalid SMR-1 TradingView payload") from None

    expected = os.environ.get(SECRET_ENV, "")
    if len(expected) < 32 or not hmac.compare_digest(data.secret, expected):
        raise HTTPException(401, "invalid webhook secret")
    if not _EVENT_RE.fullmatch(data.event_id):
        raise HTTPException(422, "invalid event_id")
    if data.orl >= data.orh:
        raise HTTPException(422, "opening range low must be below opening range high")
    if data.event_type == "opening_range_locked":
        if data.side is not None or data.close is not None or data.broken_level is not None:
            raise HTTPException(422, "opening range event contains unexpected signal fields")
    else:
        if data.side is None or data.close is None or data.broken_level is None:
            raise HTTPException(422, "MSB/retest event requires side, close and broken_level")
        if not data.orl < data.close < data.orh:
            raise HTTPException(422, "MSB/retest close must be strictly inside opening range")
        if data.side == "long" and data.broken_level >= data.close:
            raise HTTPException(422, "long broken level must be below close")
        if data.side == "short" and data.broken_level <= data.close:
            raise HTTPException(422, "short broken level must be above close")

    now_ms = int(time.time() * 1000)
    if data.bar_close_ms > now_ms + 60_000 or data.bar_close_ms < now_ms - 24 * 60 * 60 * 1000:
        raise HTTPException(422, "alert timestamp outside accepted window")

    record = data.model_dump(exclude={"secret"})
    record.update({"received_at_ms": now_ms, "source": "tradingview",
                   "status": "unreviewed_smr1_analysis_event", "paper_only": True})
    with _LOCK:
        if data.event_id in _seen:
            return {"accepted": True, "duplicate": True, "paper_only": True, "orders_possible": False}
        INBOX.parent.mkdir(parents=True, exist_ok=True)
        with INBOX.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, separators=(",", ":"), allow_nan=False) + "\\n")
            f.flush()
            os.fsync(f.fileno())
        _seen.add(data.event_id)
    return {"accepted": True, "duplicate": False, "paper_only": True, "orders_possible": False}


@app.get("/paper/signals")
def list_paper_signals(
    after_event_id: str | None = None,
    limit: int = 50,
    authorization: str | None = Header(default=None),
):
    """Outbound-only polling endpoint for the user's local Windows paper consumer."""
    _check_consumer_token(authorization)
    if not 1 <= limit <= 200:
        raise HTTPException(422, "limit must be between 1 and 200")
    rows = []
    found_cursor = after_event_id is None
    if not INBOX.exists():
        return {"signals": [], "paper_only": True, "orders_possible": False}
    with _LOCK, INBOX.open("r", encoding="utf-8") as f:
        for line in f:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not found_cursor:
                if row.get("event_id") == after_event_id:
                    found_cursor = True
                continue
            if after_event_id is not None and row.get("event_id") == after_event_id:
                continue
            rows.append(row)
            if len(rows) >= limit:
                break
    if not found_cursor:
        raise HTTPException(404, "cursor event_id not found")
    return {"signals": rows, "paper_only": True, "orders_possible": False}
