# TradingView → Kronos paper integration

This integration is deliberately separate from SMR-1 and from the read-only Command Center API.

## Data flow

1. Apply `smc_vwap_h4_m15_m5.pine` to an XAUUSD 5-minute TradingView chart.
2. Create a TradingView alert using **Any alert() function call** and the webhook URL `https://YOUR-HOST/webhook/tradingview`.
3. Set a strong random secret (at least 16 characters) in the Pine indicator input and as `KRONOS_TV_WEBHOOK_SECRET` in the gateway environment.
4. Run the gateway as its own process: `uvicorn integrations.tradingview.gateway:app --host 127.0.0.1 --port 8787`.
5. Expose it only through an HTTPS reverse proxy with request-size limits and rate limiting. Do not expose the Command Center API or MT5 terminal.
6. Inspect the append-only JSONL inbox at `runtime/tradingview/inbox.jsonl`. Every record is an unreviewed paper candidate. A future consumer must re-check the setup against MT5 bars/quotes, central risk limits, session calendar, spread and freshness before simulating any fill.

## Security and execution boundary

- The gateway accepts only XAUUSD candidate events on 5m, validates the shared secret and payload, rejects stale/future timestamps and duplicate event IDs, and never imports broker or order-routing modules.
- The secret is removed before persistence. Do not put broker credentials or API keys in Pine Script or alert payloads.
- The gateway has no trade execution endpoint. HTTP 202 means only that a candidate was safely written to the paper inbox.
- Keep the service behind HTTPS. TradingView webhooks require 2FA and support ports 80/443; configure the public reverse proxy on 443 and forward internally to 127.0.0.1:8787.
- TradingView's Pine calculations are an independent approximation, not the canonical Python strategy. The receiver must treat them as candidate notifications, not approved signals.

## Important limitations before use

- The Pine script is a chart/alert companion. Its M15 gate is EMA direction only; it does not yet reproduce Python's full M15 BOS/CHOCH structure logic.
- The Pine OB fallback is a simple preceding candle candidate. The Python strategy remains canonical.
- Pine's session VWAP follows TradingView's chart session definition. It is not guaranteed to match a separately configured MT5 session VWAP.
- Configure the same intended XAUUSD symbol mapping on TradingView and MT5. Broker suffixes are accepted only if added to the gateway allow-list deliberately.
- Do not connect this inbox to an execution consumer. Paper-only validation and historical reconciliation come first.

## Environment

```bash
KRONOS_TV_WEBHOOK_SECRET=<long-random-secret>
KRONOS_TV_INBOX=runtime/tradingview/inbox.jsonl
```

Install the existing Command Center dependencies, which include FastAPI and Pydantic via FastAPI. Run tests with `pytest tests/test_tradingview_gateway.py`.
