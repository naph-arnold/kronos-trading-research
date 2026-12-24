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
