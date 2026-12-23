import json
import time
from fastapi.testclient import TestClient

from integrations.tradingview import gateway


def payload(**changes):
    row = {
        "secret": "a-long-test-secret-value",
        "strategy_id": "XAUUSD_H4_M15_M5_SMC_VWAP",
        "event_id": f"XAUUSD-5m-{int(time.time() * 1000)}-long",
        "symbol": "XAUUSD",
        "timeframe": "5m",
        "side": "long",
        "event_type": "candidate",
        "bar_close_ms": int(time.time() * 1000),
        "close": 2000.0,
        "stop_reference": 1995.0,
        "vwap": 1998.0,
        "zone_type": "FVG",
        "zone_low": 1997.0,
        "zone_high": 1998.0,
    }
    row.update(changes)
    return row


def test_gateway_health_is_paper_only():
    client = TestClient(gateway.app)
    result = client.get("/health")
    assert result.status_code == 200
    assert result.json()["orders_possible"] is False


def test_gateway_rejects_missing_secret(monkeypatch, tmp_path):
    monkeypatch.setenv("KRONOS_TV_WEBHOOK_SECRET", "a-long-test-secret-value")
    monkeypatch.setattr(gateway, "INBOX", tmp_path / "inbox.jsonl")
    gateway._seen.clear()
    row = payload(secret="wrong-secret-value")
    result = TestClient(gateway.app).post("/webhook/tradingview", json=row)
    assert result.status_code == 401
    assert not gateway.INBOX.exists()


def test_gateway_appends_candidate_without_secret(monkeypatch, tmp_path):
    monkeypatch.setenv("KRONOS_TV_WEBHOOK_SECRET", "a-long-test-secret-value")
    monkeypatch.setattr(gateway, "INBOX", tmp_path / "inbox.jsonl")
    gateway._seen.clear()
    row = payload()
    result = TestClient(gateway.app).post("/webhook/tradingview", json=row)
    assert result.status_code == 202
    stored = json.loads(gateway.INBOX.read_text().strip())
    assert stored["status"] == "unreviewed_paper_candidate"
    assert "secret" not in stored
    assert "orders_possible" not in stored or stored["orders_possible"] is False


def test_gateway_rejects_non_gold_and_bad_stop(monkeypatch, tmp_path):
    monkeypatch.setenv("KRONOS_TV_WEBHOOK_SECRET", "a-long-test-secret-value")
    monkeypatch.setattr(gateway, "INBOX", tmp_path / "inbox.jsonl")
    gateway._seen.clear()
    client = TestClient(gateway.app)
    assert client.post("/webhook/tradingview", json=payload(symbol="BTCUSDT")).status_code == 422
    assert client.post("/webhook/tradingview", json=payload(stop_reference=2001.0)).status_code == 422
    assert not gateway.INBOX.exists()
