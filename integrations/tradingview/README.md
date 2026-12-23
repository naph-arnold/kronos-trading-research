# TradingView → Kronos paper integration

This integration is deliberately separate from SMR-1 and from the read-only Command Center API.

## Architecture

TradingView → Railway HTTPS webhook → persistent JSONL paper inbox → authenticated polling from the local Windows PC → independent MT5 validation → paper simulation only.

The cloud gateway does not connect to MT5, import broker connectors, or expose order-routing functions. The Windows machine makes outbound HTTPS polling requests; do not open an inbound port on the PC or expose the MT5 terminal.

## Deploy the gateway on Railway

Use a dedicated Railway project/service connected to branch `integration/tradingview-smc-vwap-paper` in this repository.

- Build command: `pip install -r integrations/tradingview/requirements.txt`
- Start command: `uvicorn integrations.tradingview.gateway:app --host 0.0.0.0 --port $PORT --workers 1`
- Health check: `/health`
- Attach a persistent Railway volume at `/data`.
- Set `KRONOS_TV_INBOX=/data/inbox.jsonl`.
- Set `KRONOS_TV_WEBHOOK_SECRET` to a random secret of at least 32 characters.
- Set `KRONOS_TV_CONSUMER_TOKEN` to a separate random token of at least 32 characters.
- Generate a Railway HTTPS domain on port 8080 only if the app is configured to listen on that port; otherwise use Railway's assigned `$PORT` routing.

Run one worker initially. The inbox uses a process-local lock and JSONL append file; multiple replicas/workers are not supported.

## TradingView alert setup

1. Apply `smc_vwap_h4_m15_m5.pine` to an XAUUSD 5-minute chart.
2. Enter the same `KRONOS_TV_WEBHOOK_SECRET` value in the Pine indicator's webhook-secret input.
3. Create a TradingView alert using **Any alert() function call**.
4. Set the webhook URL to `https://YOUR-RAILWAY-DOMAIN/webhook/tradingview`.

TradingView webhook alerts require two-factor authentication. Never put the consumer token, broker credentials, or API keys in Pine Script.

## Local Windows consumer

The Windows PC polls `GET https://YOUR-RAILWAY-DOMAIN/paper/signals` with:

`Authorization: Bearer <KRONOS_TV_CONSUMER_TOKEN>`

Use `after_event_id` to continue after the last event processed and `limit` (1–200) to bound each batch. The consumer must persist its cursor locally and handle duplicate delivery idempotently. It must re-check every candidate against fresh MT5 bars/quotes, symbol mapping, spread, session, freshness and the central risk engine before creating a paper simulation. No live orders.

## Security and execution boundary

- The gateway accepts XAUUSD candidate events on 5m only, validates the shared secret and payload, rejects stale/future timestamps and duplicate event IDs, and removes the webhook secret before persistence.
- The local polling endpoint requires a separate bearer token and returns only paper candidates.
- HTTP 202 means a candidate was stored; it does not mean a trade was approved.
- Never expose the Command Center API or MT5 terminal publicly.
- The Pine calculations are an independent approximation, not the canonical Python strategy.

## Known strategy limitations

- Pine's M15 gate is EMA direction only; it does not reproduce Python's full M15 BOS/CHOCH logic.
- The Pine OB fallback is a simple preceding-candle candidate.
- TradingView session VWAP may not match MT5 session VWAP.
- Broker suffixes must be deliberately added to the gateway allow-list.
- Keep the integration paper-only until validation and historical reconciliation are complete.

## Dependencies and tests

Install `integrations/tradingview/requirements.txt` and run:

`pytest -q tests/test_tradingview_gateway.py`

A GitHub Actions workflow also runs these focused tests on relevant pushes and pull requests.
