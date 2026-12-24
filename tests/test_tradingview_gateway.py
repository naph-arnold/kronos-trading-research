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



def smr1_payload(**changes):
    row = {
        "schema_version": 1,
        "secret": TEST_SECRET,
        "strategy_id": "SMR1_OANDA_M1",
        "source": "tradingview",
        "source_symbol": "OANDA:XAUUSD",
        "symbol": "XAUUSD",
        "timeframe": "1m",
        "session": "New York",
        "session_date": "20261224",
        "event_id": f"SMR1-OR-{int(time.time() * 1000)}-test",
        "event_type": "opening_range_locked",
        "bar_close_ms": int(time.time() * 1000),
        "orh": 3649.189,
        "orl": 3635.852,
    }
    row.update(changes)
    return row


def test_smr1_oanda_opening_range_is_accepted_and_secret_removed(monkeypatch, tmp_path):
    setup_gateway(monkeypatch, tmp_path)
    result = TestClient(gateway.app).post(
        "/webhook/tradingview/smr1", json=smr1_payload()
    )
    assert result.status_code == 202
    stored = json.loads(gateway.INBOX.read_text().strip())
    assert stored["strategy_id"] == "SMR1_OANDA_M1"
    assert stored["source_symbol"] == "OANDA:XAUUSD"
    assert stored["event_type"] == "opening_range_locked"
    assert "secret" not in stored
    assert stored["paper_only"] is True


def test_smr1_rejects_incomplete_or_invalid_range(monkeypatch, tmp_path):
    setup_gateway(monkeypatch, tmp_path)
    client = TestClient(gateway.app)
    assert client.post(
        "/webhook/tradingview/smr1",
        json=smr1_payload(orh=3630.0, orl=3640.0),
    ).status_code == 422
    assert client.post(
        "/webhook/tradingview/smr1",
        json=smr1_payload(source_symbol="EXNESS:XAUUSD"),
    ).status_code == 422
    assert not gateway.INBOX.exists()


def test_smr1_m1_msb_requires_close_inside_opening_range(monkeypatch, tmp_path):
    setup_gateway(monkeypatch, tmp_path)
    row = smr1_payload(
        event_id=f"SMR1-MSB-{int(time.time() * 1000)}-test",
        event_type="m1_msb",
        side="long",
        close=3650.0,
        broken_level=3640.0,
    )
    result = TestClient(gateway.app).post("/webhook/tradingview/smr1", json=row)
    assert result.status_code == 422
    assert not gateway.INBOX.exists()
