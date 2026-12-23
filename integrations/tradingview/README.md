# TradingView → Kronos paper integration

This integration is deliberately separate from SMR-1 and from the read-only Command Center API. It is paper-only.

## Architecture

TradingView → Render HTTPS webhook → temporary JSONL paper inbox → authenticated polling from the local Windows PC → independent MT5 validation → paper simulation only.

The cloud gateway does not connect to MT5, import broker connectors, or expose order-routing functions. The Windows machine makes outbound HTTPS polling requests; do not open an inbound port on the PC or expose the MT5 terminal.

## Current free Render deployment

- Service: `kronos-tradingview-paper`
- URL: `https://kronos-tradingview-paper.onrender.com`
- Health check: `https://kronos-tradingview-paper.onrender.com/health`
- Webhook: `https://kronos-tradingview-paper.onrender.com/webhook/tradingview`
- Polling: `https://kronos-tradingview-paper.onrender.com/paper/signals`
- Branch: `integration/tradingview-smc-vwap-paper`
- Region: Singapore
- Plan: Render Free (no paid disk)

The free service has temporary filesystem storage. It can spin down or restart, and inbox data can be lost. Use this deployment for connectivity and paper tests only; do not rely on it for durable signal history. Keep one worker. The inbox uses a process-local lock and JSONL append file; multiple replicas/workers are not supported.

## Render environment variables

In the Render dashboard, open this service → Environment. Configure:
- `KRONOS_TV_WEBHOOK_SECRET`: random secret of at least 32 characters.
- `KRONOS_TV_CONSUMER_TOKEN`: a different random token of at least 32 characters.

The deployed service has these two variables configured. Treat them as passwords. Copy their values from the Render dashboard when configuring TradingView and the local Windows consumer. Do not commit them to GitHub or share the consumer token in Pine Script.

## TradingView alert setup

1. Open `integrations/tradingview/smc_vwap_h4_m15_m5.pine` in the repository and copy it into TradingView Pine Editor.
2. Apply it to an XAUUSD 5-minute chart.
3. In the indicator settings, enter the Render `KRONOS_TV_WEBHOOK_SECRET` value in the webhook-secret input.
4. Create an alert using **Any alert() function call**.
5. Set the webhook URL to `https://kronos-tradingview-paper.onrender.com/webhook/tradingview`.

TradingView webhook alerts require two-factor authentication. Never put the consumer token, broker credentials, or API keys in Pine Script. First send only a controlled test alert; do not treat alerts as approved trades.

## Local Windows consumer

The Windows PC polls:
`GET https://kronos-tradingview-paper.onrender.com/paper/signals`

with:
`Authorization: Bearer <KRONOS_TV_CONSUMER_TOKEN>`

Use `after_event_id` to continue after the last event processed and `limit` (1–200) to bound each batch. The consumer must persist its cursor locally and handle duplicate delivery idempotently. It must re-check every candidate against fresh MT5 bars/quotes, symbol mapping, spread, session, freshness and the central risk engine before creating a paper simulation. No live orders.

The local Windows polling client is a separate remaining implementation task; the gateway alone does not complete end-to-end forwarding.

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
