# SMR-1 forward-test feed collector (Phase 1)

This is a read-only MT5 market-data collector. It does not evaluate strategies or place orders.

## Requirements

- Windows machine with the Exness MT5 terminal installed, open and logged in to the demo account.
- Python environment used by the Kronos repository.
- `MetaTrader5` Python package installed in that same environment.
- Repository root as the current working directory.

## Start

From PowerShell at the repository root:

```powershell
py -m research.smr1_forward.mt5_feed --database data/smr1_forward/feed.sqlite3
```

The collector:
- refuses non-demo accounts;
- requires the exact `XAUUSD` symbol;
- verifies the configured UTC+0 server offset against a fresh tick at startup and reconnect;
- collects completed M1, M5, M15 and H4 candles plus bid/ask quotes;
- writes to SQLite with WAL and full synchronous commits;
- marks initial context as `warmup` and later bars as `forward`;
- records connection, feed-error and stop events;
- resumes the same test when the same database path is used again.

Stop cleanly with Ctrl+C. Keep the terminal and computer running for the intended sessions.

## Start a genuinely new test

Use a new database path for a new pre-registered test, for example:

```powershell
py -m research.smr1_forward.mt5_feed --database data/smr1_forward/run_002.sqlite3
```

Do not delete or overwrite an existing test database.

## Current scope and limitations

Phase 1 only. This collector does not yet create A/B strategy signals, simulate entries/exits, size paper positions, or generate performance reports. Do not interpret the collected candles as test trades. The runner must pass the repository test suite and a supervised local connection check before the strategy engine is integrated.


## Phase 2: paired strategy signal processors

The streaming strategy processors are in `research/smr1_forward/arms.py`.

- Arm A: first qualifying M1 MSB inside the opening range, then M1 retest and directional close.
- Arm B: the same M1 MSB, then a same-direction completed M5 body close beyond the latest confirmed M5 swing (maximum four completed M5 bars), then the same M1 retest.
- M1 direction is authoritative in both arms; M5 is only an Arm B filter.
- Both arms maintain independent session, pending-setup and trade-limit state.
- The H4/M15 prerequisite is passed as `h4_m15_gate_passed`; when false, neither arm processes the bar.
- Tokyo and New York session times use the America/New_York timezone and therefore handle DST.
- Both arms enforce the first-MSB rule, 20-M1-bar retest expiry, minimum 2.3R target and two-trades-per-New-York-day cap.

Focused tests:
```powershell
py -m pytest tests/test_smr1_forward_arms.py tests/test_smr1_forward_feed.py -v
```

This phase emits paper-signal descriptions and events only. It does not simulate fills, compute P&L, connect to MT5, or place orders. It is not ready for forward collection until the focused tests pass and Phase 3 paper execution is implemented.


## Phase 3: persistent paper execution

Paper execution is implemented in `research/smr1_forward/execution.py`.

- No MT5 order API is imported or called.
- Entries use the first supplied XAUUSD quote at or after the signal timestamp: ask for long, bid for short, plus adverse entry slippage.
- The actual simulated fill must still offer at least 2.3R to the signal target after spread and slippage.
- Position sizing uses a separate fixed paper equity, 1.0% maximum risk budget, the configured contract value, lot step and minimum lot. If the minimum lot would exceed the risk cap, the entry is rejected.
- Exits use executable bid for long positions and ask for short positions, plus adverse exit slippage.
- Stop is evaluated before target. Tick quotes determine order when available. If only OHLC fallback is available and both levels are touched, stop-first is assumed.
- SQLite stores open/closed paper trades and event records. Open trades are restored after restart.
- Commission defaults to zero only as an explicit unverified assumption; slippage and spread limits are configurable and frozen in the test database. Use a new test database if assumptions change.

Focused tests:
```powershell
py -m pytest tests/test_smr1_forward_execution.py tests/test_smr1_forward_arms.py tests/test_smr1_forward_feed.py -v
```

This module is not yet wired into the MT5 feed polling loop. Do not start the live collector for strategy testing until Phase 4 integration, end-to-end tests, and supervised dry-run are complete.


### Demo-account starting equity

`PaperExecution.from_verified_demo_account(...)` accepts the account summary returned by the read-only MT5 connector. It requires `is_demo=True` and `trade_mode=0`, then snapshots the demo balance and account currency into the test's frozen execution configuration. The paper ledger's equity thereafter changes only by simulated net P&L. Reusing the same database with a different starting balance/configuration is rejected. No account credentials are read or stored and no order API is called.


## Modular strategy-provider architecture

The shared strategy interface and router are in `trading/strategies/provider_api.py`.

Design rules:

1. Every strategy registers under its own stable `strategy_id` and declares the bar intervals it consumes.
2. Each provider owns its strategy state, entry/exit rules, filters and context.
3. Context is passed by matching strategy ID only. No strategy's filter is implicitly reused by another.
4. The router distributes completed bars and tags signals; it does not combine or rank strategy conditions.
5. A provider exception is recorded as a `ProviderFailure` and does not suppress other providers' outputs.
6. The shared paper ledger must retain `strategy_id` attribution for every simulated trade; strategy-specific execution settings remain separately registered.

Planned independent providers:
- `smr1_m1_retest`: SMR-1 M1 MSB/retest experiment, with Arm A and Arm B as its internal comparison variants.
- `smc_vwap_h4_m15_m5`: separate H4/M15/M5 SMC + VWAP strategy. It must not be used as an SMR-1 prerequisite.
- Future providers can be registered without modifying existing providers.

Focused router tests:
```powershell
py -m pytest tests/test_strategy_provider_api.py -v
```

The provider API and fault-isolated router are implemented and tested separately. The concrete SMR-1 adapter, H4/M15/M5 SMC+VWAP provider, MT5 dispatcher and strategy-attributed shared paper ledger are still integration work. No live strategy collection should start until those components are connected and end-to-end tested.


## Concrete SMR-1 provider adapter

`research/smr1_forward/provider.py` adapts the paired M1/M5 forward engine to the independent provider API.

- Provider ID: `smr1_m1_retest`
- Subscriptions: completed `1m` and `5m` XAUUSD bars.
- M1 MSB remains the sole direction-setting signal.
- Arm A: M1 MSB then M1 retest.
- Arm B: same M1 MSB, own M5 confirmation filter, then M1 retest.
- It does not consume an H4/M15 gate or SMC+VWAP context.
- It requires its own prior-session high/low context for target validation.
- Strategy events and paper-signal candidates are tagged with this provider ID.

Focused tests:
```powershell
py -m pytest tests/test_smr1_provider.py tests/test_strategy_provider_api.py tests/test_smr1_forward_execution.py tests/test_smr1_forward_arms.py tests/test_smr1_forward_feed.py -v
```

The adapter is not yet connected to the MT5 SQLite feed or paper execution ledger. The separate H4/M15/M5 SMC+VWAP provider is not registered here; it must be ported from its own approved implementation/specification as an independent provider. Do not invent or merge its rules into SMR-1. No forward collection should start until feed dispatch, context provenance, strategy-attributed execution, restart recovery and end-to-end tests are implemented.


## SMR-1 target liquidity rule — frozen clarification

The target is the **immediately preceding completed trading session's high or low, only while that level remains untaken**:

- Long setups target the previous session high, only if no completed bar after that session closed has touched or exceeded it before the signal.
- Short setups target the previous session low, only if no completed bar after that session closed has touched or fallen below it before the signal.
- A touch counts as taken; do not use a level again once touched.
- The level source session ID, high/low, validation interval and untouched flags must be logged with every candidate.
- If the relevant side's level has already been taken, reject the setup; do not silently fall back to an older session or another target.
- Apply the existing 2.3R minimum against the validated untouched level after the M1 retest signal.

Implementation: `research/smr1_forward/liquidity.py` provides the causal validator. The SMR-1 provider now requires both prior-session untouched flags in its own context. The feed-to-context builder must identify the immediately preceding completed session using the SMR-1 session calendar and validate the level using all completed bars between that session close and the candidate signal time.

Focused tests:
```powershell
py -m pytest tests/test_smr1_forward_liquidity.py tests/test_smr1_provider.py -v
```


## Automatic prior-session context service

`research/smr1_forward/session_context.py` selects the immediately preceding completed SMR-1 strategy session using the New York timezone and DST-aware session boundaries. It uses the strategy's defined windows (Tokyo 19:00-22:00 ET and New York 08:00-11:00 ET), computes the completed window's M1 high/low, and checks supplied completed post-session M1 bars for touches before the signal timestamp.

The returned context includes:
- source session ID/name and UTC start/end;
- high and low;
- independent untouched flags;
- validation timestamp.

The SMR-1 provider requires the provenance fields and both untouched flags. Missing or invalid context fails closed. No older-session fallback is permitted.

Focused tests:
```powershell
py -m pytest tests/test_smr1_forward_session_context.py tests/test_smr1_forward_liquidity.py tests/test_smr1_provider.py -v
```

Important integration boundary: the session-context builder currently consumes an in-memory chronological M1 bar sequence. It has not yet been wired to query the live feed SQLite database, and it does not yet establish that every expected post-session minute is present across broker maintenance gaps. Before production of live signals, add a session-calendar-aware data-completeness check and feed-store adapter. If history is incomplete, the context must fail closed rather than claim a level is untouched.


## Strict first-MSB opening-range rule

During the 120-minute execution window, the engine identifies only the first structural M1 MSB. Its **closing price** must satisfy the strict inequality:

`ORL < MSB close < ORH`

- A close above ORH, below ORL, or exactly equal to either boundary is rejected.
- A wick may extend beyond an OR boundary and still qualify if the candle closes strictly back inside the range.
- The first structural MSB consumes the session's one-MSB opportunity even when rejected for closing outside the range. Later MSBs are ignored; the engine does not substitute a later structure break.
- A rejected first MSB emits `m1_msb_rejected` with reason `msb_close_outside_opening_range`.

Boundary and wick-reclaim tests are in `tests/test_smr1_forward_arms.py`. This rule applies independently to Arms A and B; M5 confirmation cannot override an invalid M1 MSB.


## Phase 4: read-only SQLite feed adapter (partial)

`research/smr1_forward/feed_adapter.py` provides a read-only typed adapter over
the collector database. It reads persisted completed bars and quotes and builds
SMR-1 prior-session context. It rejects missing prior-session data and, for
now, conservatively rejects any missing post-session M1 minute. This may reject
valid periods containing broker maintenance gaps; a verified broker-session
calendar is required before relaxing that check.

Focused tests:
```powershell
py -m pytest tests/test_smr1_forward_feed_adapter.py -v
```

This is not yet the end-to-end dispatcher. Durable per-provider bar cursors,
quote-to-paper-execution routing, strategy-state persistence, and restart
recovery still need implementation and tests. Do not treat this adapter as
permission to start strategy forward collection.
