# SMR-1 Live-Market Forward Test Plan

Status: implementation workspace; forward test NOT YET RUNNING.

## Objective
Compare two paper-only variants on incoming Exness demo XAUUSD data. Do not run historical backtests.

- Arm A: canonical M1 MSB -> M1 retest.
- Arm B: the same M1 MSB -> same-direction M5 confirmation -> M1 retest.

The M1 MSB remains the direction-setting event in both arms. M5 is an optional filter in Arm B, not a replacement for M1 structure.

## Frozen constraints
- Market: XAUUSD only; use the verified visible broker symbol `XAUUSD`, not `XAUUSD247`.
- Feed: local Windows MT5 terminal, Exness demo account, read-only connector.
- No broker orders, position modifications, or live execution.
- Tokyo and New York sessions only; London excluded.
- Opening range: first 60 minutes of each session; execution window: following 120 minutes.
- First clean M1 MSB must body-close strictly inside ORH/ORL. Wick sweep/reclaim is permitted.
- Entry requires a later M1 retest with directional candle-close confirmation.
- Minimum target: 2.3R, using the canonical execution rules.
- Risk budget for paper sizing: maximum 0.5% of the configured paper equity per trade.
- Maximum one trade per session and two per New York calendar day, consistent with the current execution module.
- No backtesting, historical performance claims, or strategy merges.

## Data and clock
The user's terminal diagnostic showed a fresh XAUUSD tick and a tick timestamp approximately one second behind PC UTC at the time of verification. The broker server-time offset must still be verified by the connector using a fresh tick before any bar timestamps are consumed. Do not infer the offset from a single `datetime.fromtimestamp(tick.time)` check alone; MT5's raw bar times are broker server wall time and must be converted with the configured `ServerTimeZone`.

Use completed M1, M5, M15 and H4 bars only. Never use a forming bar. Reject stale quotes, missing/overlapping bars, ambiguous time conversion, and reconnect gaps for new entries. Record all data gaps.

## Arm B M5 confirmation definition
After an eligible M1 MSB, Arm B waits up to four completed M5 bars for a confirmed M5 swing break in the same direction, with a body-close beyond the confirmed swing. A failed or expired confirmation rejects the setup for Arm B only. Arm A remains eligible under its own M1 retest rules. This definition must be unit-tested before forward use.

## Required live paper runner
The implementation must be a local Windows process because the MetaTrader5 Python package attaches to the local terminal. It must:
1. Re-check demo mode, terminal connectivity, exact XAUUSD symbol and fresh quote at startup and after reconnect.
2. Use the existing read-only MT5 connector allowlist; do not add any order-routing API.
3. Process newly completed bars once, in strict chronological order, and maintain independent strategy state for A and B.
4. Keep a persistent SQLite event log on the user's Windows machine. Store UTC timestamps, raw server timestamps, OHLC, bid/ask, spread, signals, M5 confirmations/rejections, simulated entries/exits, costs, R results, heartbeat and data interruptions.
5. Simulate entry on the first eligible executable quote after the retest bar closes; use bid/ask sides correctly for long/short entries and exits. Apply explicit adverse slippage and commission assumptions, visibly labelled as assumptions until verified.
6. Apply stop-first handling if stop and target are both touched within an unresolved price interval. Prefer tick-by-tick exit evaluation; never claim exact intrabar ordering from OHLC alone.
7. Enforce 0.5% paper-risk cap and session/day trade limits. Do not use broker equity for live sizing; use a separately configured paper equity.
8. On restart, restore state from SQLite or fail closed if state cannot be reconciled. Never silently start a new empty test database.
9. Emit a daily report with counts, win rate, net R, drawdown, spread/cost assumptions, data uptime, rejected setups and arm-by-arm comparison.

## Pre-registration and acceptance
Before the first eligible session, record the runner version, strategy parameters, symbol, timezone, cost assumptions, paper equity, and start timestamp in the database. Do not change parameters mid-test; changes require a new test ID and fresh forward-test period.

Do not claim either arm is superior until there are enough completed observations and both arms have comparable eligible setups. A suggested first review point is 30 eligible M1 MSBs per arm; this is an operational checkpoint, not proof of statistical significance.

## Current implementation status
This branch currently contains this specification only. The live polling adapter, independent A/B state machines, SQLite forward simulator, tests, and Windows launch instructions still need to be implemented and validated. The forward test must not be started until those checks pass.
