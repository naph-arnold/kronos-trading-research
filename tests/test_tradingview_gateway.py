import json
import time

from fastapi.testclient import TestClient

from integrations.tradingview import gateway

TEST_SECRET = "a-long-test-secret-value-1234567890"
TEST_CONSUMER_TOKEN = "a-long-local-consumer-token-value-1234567890"


def payload(**changes):
    row = {
        "secret": TEST_SECRET,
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


def setup_gateway(monkeypatch, tmp_path):
    monkeypatch.setenv("KRONOS_TV_WEBHOOK_SECRET", TEST_SECRET)
    monkeypatch.setenv("KRONOS_TV_CONSUMER_TOKEN", TEST_CONSUMER_TOKEN)
    monkeypatch.setattr(gateway, "INBOX", tmp_path / "inbox.jsonl")
    gateway._seen.clear()


def test_gateway_health_is_paper_only():
    result = TestClient(gateway.app).get("/health")
    assert result.status_code == 200
    assert result.json()["orders_possible"] is False


def test_gateway_rejects_wrong_secret(monkeypatch, tmp_path):
    setup_gateway(monkeypatch, tmp_path)
    result = TestClient(gateway.app).post(
        "/webhook/tradingview", json=payload(secret="wrong-secret-value-123456789012345")
    )
    assert result.status_code == 401
    assert not gateway.INBOX.exists()


def test_gateway_appends_candidate_without_secret(monkeypatch, tmp_path):
    setup_gateway(monkeypatch, tmp_path)
    result = TestClient(gateway.app).post("/webhook/tradingview", json=payload())
    assert result.status_code == 202
    stored = json.loads(gateway.INBOX.read_text().strip())
    assert stored["status"] == "unreviewed_paper_candidate"
    assert "secret" not in stored


def test_gateway_rejects_non_gold_and_bad_stop(monkeypatch, tmp_path):
    setup_gateway(monkeypatch, tmp_path)
    client = TestClient(gateway.app)
    assert client.post("/webhook/tradingview", json=payload(symbol="BTCUSDT")).status_code == 422
    assert client.post("/webhook/tradingview", json=payload(stop_reference=2001.0)).status_code == 422
    assert not gateway.INBOX.exists()


def test_local_consumer_requires_token_and_can_poll(monkeypatch, tmp_path):
    setup_gateway(monkeypatch, tmp_path)
    client = TestClient(gateway.app)
    accepted = client.post("/webhook/tradingview", json=payload())
    assert accepted.status_code == 202

    assert client.get("/paper/signals").status_code == 401
    result = client.get(
        "/paper/signals",
        headers={"Authorization": f"Bearer {TEST_CONSUMER_TOKEN}"},
    )
    assert result.status_code == 200
    body = result.json()
    assert len(body["signals"]) == 1
    assert body["signals"][0]["status"] == "unreviewed_paper_candidate"
    assert body["orders_possible"] is False
