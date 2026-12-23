# SMR-1 V1.1 — XAUUSD M5 MSS / M1 FVG Retest

Status: research and shadow only. Live execution is disabled. This version is isolated from
master and does not modify or merge existing pull requests.

## Frozen rules
- XAUUSD through the existing read-only MT5 connector.
- Tokyo 19:00 and New York 08:00, America/New_York local time; DST-aware. London is excluded.
- First 60 minutes: observation only; calculate ORH/ORL from completed M1 bars.
- Next 120 minutes: setup and entry window; no signal after expiry.
- Require an M5 sweep beyond ORL/ORH and a close back strictly inside the opening range.
  A two-sided sweep on one candle is ambiguous and invalidates the session.
- After the sweep, confirm M5 pivots using two bars left and two right. The aligned M5 structure
  break must close beyond the confirmed swing, have body/range >= 0.55, and close strictly inside
  ORH/ORL. Wick-only breaks are invalid.
- After the M5 MSS closes, wait for a new M1 three-candle FVG in the MSS direction.
- Retest must occur after FVG creation, touch the zone, and close directionally beyond its far edge.
- Stop beyond the sweep extreme plus/minus the configured $0.20 price buffer.
- Fixed target: 2.3R from the M1 signal close and structural stop. Net R is assessed after costs.
- One trade per session, two per New York calendar day; central risk ceiling remains 0.5%.
- Existing central daily loss halt (1.5%) and aggregate open-risk ceiling (1.0%) remain in force.
- No martingale, recovery sizing, live MT5 order calls, MQL5 EA, or Binance changes.

## Shadow integration
SMR1V11Shadow is a HistoryView-compatible callable for the existing ShadowEngine with
interval="1m". It aggregates contiguous completed M1 bars into M5 bars and emits TradeSignal
candidates. The existing engine remains responsible for demo verification, central risk checks,
tick-based simulated fills, persistence, stops/targets and circuit breakers.

## Validation
1. Synthetic tests for sessions/DST, OR, sweep/reclaim, M5 pivot confirmation, displacement,
   strict in-range MSS, FVG formation/retest, directional close, data gaps and trade limits.
2. Historical replay on broker-verified XAUUSD M1 data, aggregating M5 from the same source.
   Include spread, commission, slippage and swap; retain rejected opportunities.
3. Chronological development/validation/untouched out-of-sample split. No tuning on OOS data.
4. Run 10,000 seeded Monte Carlo resamples and report drawdown, losing streaks, equity
   distributions and risk-of-ruin estimates, with seeds and input hashes.
5. Demo forward test for 8–12 weeks with no live order routing.
6. Report expectancy in R, profit factor, win rate, average win/loss, drawdown, costs,
   session breakdown and confidence intervals. Do not claim profitability before evidence.

## Dedicated M1 demo shadow runner

The dedicated runner is `research/smr1_v11_shadow.py`; it does not use the M15
Phase 2D runner. It requests closed M1 bars and ticks through the existing
`Mt5ReadOnlyConnector`, configures `ShadowEngine(interval="1m")`, and uses the
same central risk engine and persistent shadow store.

On the Windows machine with the MT5 demo terminal installed:

```powershell
$env:EXECUTION_MODE = "demo"
# Optional when the terminal is not already logged into the demo account:
$env:MT5_DEMO_LOGIN = "<demo-login>"
$env:MT5_DEMO_PASSWORD = "<demo-password>"
$env:MT5_DEMO_SERVER = "<demo-server>"
python -m research.smr1_v11_shadow --once
```

After reviewing the one-poll status and local state, run the supervised process
without `--once`. Create `state/smr1_v11_shadow/STOP` for graceful shutdown;
create `state/smr1_v11_shadow/KILL` to block new simulated entries. The runner
refuses a non-demo account, any pre-existing live positions/orders, unsafe
execution configuration, or non-M1 engine settings. It records a baseline and
trips the circuit breaker if the account balance, live positions, or live orders
change during the test. It does not place or modify broker orders.

The runner is implemented and CI-tested, but it has **not** been started against
the user's Windows MT5 terminal. Before treating it as an active forward test,
verify the broker's XAUUSD M1 history, symbol specification, spread, commission,
swap and session profile on that terminal. New entries fail closed until the
session calendar is broker-verified and CPI/NFP calendar coverage is available.


## Broker validation audit (read-only)

Run the dedicated broker audit from the repository root on the Windows machine with
the Exness MT5 **demo** terminal connected:

```powershell
$env:EXECUTION_MODE = "demo"
python -m research.smr1_v11_broker_audit --weeks 8 --tick-days 3
```

The audit reports broker-reported XAUUSD contract fields, MT5 M1-bar spread
statistics over eight weeks, recent bid/ask tick-spread percentiles split across
the configured Tokyo (19:00–22:00 New York) and New York (08:00–11:00 New York)
three-hour strategy windows, M1 history gaps, a fresh-tick server-clock check,
swap fields, and commission evidence from existing account deal history.

No trades are placed to obtain commission evidence. If the demo account has no
executed XAUUSD deals, commission remains explicitly unverified and must be
confirmed from Exness contract specifications or a written broker fee schedule.
The audit is read-only and refuses non-demo accounts. A successful report is
diagnostic evidence, not automatic approval to start forward testing.
