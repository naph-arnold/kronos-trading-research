"""Isolated TradingView webhook inbox. This service accepts candidate alerts only.

It does not import MT5, broker connectors, or order-routing code. It appends validated
messages to a paper inbox for a separate consumer/reconciliation process.
"""
from __future__ import annotations

import hmac
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

INBOX = Path(os.environ.get("KRONOS_TV_INBOX", "runtime/tradingview/inbox.jsonl"))
SECRET_ENV = "KRONOS_TV_WEBHOOK_SECRET"
STRATEGY_ID = "XAUUSD_H4_M15_M5_SMC_VWAP"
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
    if len(expected) < 16 or not hmac.compare_digest(data.secret, expected):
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
