# Kronos Gold Scalping Engine — XAUUSD research specification

Status: **design and risk-control foundation only; signal rules are not approved or enabled**.
Branch: `research/kse-dual-market-foundation-20261224`
Base: `feat/smr1-v11-m5-m1-fvg`.

## 1. Purpose and isolation

KSE is a standalone XAUUSD scalping research engine. It must not import, mutate, or share strategy state with SMR-1. The engine is restricted to gold; BTC/USDT and all other markets are out of scope.

- Market: XAUUSD on the existing MT5 demo/read-only data path.
- Direction: BUY and SELL.
- Direction timeframe: fully closed M5 candles.
- Entry timeframe: fully closed M1 candles.
- Sessions: no strategy session whitelist. Evaluate Tokyo, London, New York, overlaps, and other tradeable periods only when the broker's verified XAUUSD calendar, data-health checks, spread limits, and event guards permit.
- If M5 direction is absent, ambiguous, stale, or conflicting, emit no candidate.
- M1 must independently confirm the entry; an M5 bias alone is never an entry.
- Close a position when its setup is structurally invalidated or a confirmed opposite M5 direction appears. A temporary unrealized loss alone is not an exit condition. Any opposite-side entry requires fresh M1 confirmation and fresh risk approval.

## 2. Risk contract

All limits are ceilings, not targets or guarantees.

| Control | XAUUSD KSE limit |
|---|---:|
| Maximum intended risk per position | 0.50% of account equity |
| Maximum aggregate open stop risk | 1.00% of account equity |
| Maximum open positions | 3 |
| Direction | Long and short |
| Execution mode | Research / paper only |

Three positions is a hard count ceiling, not permission to use three full-risk positions. Two positions at 0.50% each consume the entire 1.00% aggregate budget; any further position must fit within remaining risk room or be rejected.

A durable SQLite-backed XAUUSD reservation gate is implemented in `trading/kse/risk.py`. It uses SQLite write transactions to serialize reservations and persists open-position risk and pending reservations. The coordinator now provides atomic reservation promotion into a tracked paper position and confirmed-close removal methods. Each process must reconcile a complete authoritative account snapshot before it can reserve. The database must be on a single host with reliable local filesystem locking; do not put SQLite on an unsupported network filesystem or treat it as a distributed database.

**Integration blocker:** the coordinator is not yet wired into every KSE pre-trade approval and paper-position lifecycle path. KSE must remain disabled until approval, reservation, open-position recording, rejection release, close reconciliation, restart recovery, and risk-engine checks are integrated and tested end to end.

SMR-1's separately approved 1.00% per-trade setting must not raise KSE's 0.50% per-position ceiling. Risk permissions remain strategy-scoped.

## 3. Market and data safeguards

- Verify the broker's XAUUSD contract size, tick value, tick size, commission, spread, stop distance, margin, and session calendar before venue-specific simulation.
- Use closed M5 and M1 candles only; no lookahead or intrabar signal confirmation.
- Partial M5 aggregates are excluded from direction context; a structural M1 stop requires five consecutive one-minute candles.
- Reject stale, missing, duplicated, out-of-order, or inconsistent market data.
- Require a verified XAUUSD trading calendar and deterministic economic-event blackout data.
- Include spread, round-trip fees, slippage allowance, and contract-value conversion in every simulated result.
- No trade if costs, account equity, open-position stop risk, or broker state are unknown.

## 4. Candidate signal hypotheses — not selected

The approved framework is M5 direction confirmation plus M1 entry confirmation. Three causal candidate generators are now implemented in `trading/kse/signals.py`; they return independent candidate sets and do not select, rank, combine, or execute them.

### Candidate A — swing-break continuation

- M5 uses confirmed fractal swings with two bars on each side; a swing is unavailable until the right-side confirmation bars have closed.
- A bullish/bearish M5 close must cross the last previously confirmed swing level, have a body at least 0.60 ATR(14), and close in the outer 25% of the candle range.
- Within the next 12 completed M1 candles, require a retest within 0.20 M1 ATR of the broken level and a directional M1 close back beyond it.
- Stop reference: the extreme of the current and prior four completed M1 candles, buffered by 0.10 ATR.

### Candidate B — trend-regime pullback

- M5 direction requires EMA(20)/EMA(50) alignment, a rising/falling EMA(20) over three M5 bars, price on the correct side of EMA(20), and confirmed higher-high/higher-low or lower-high/lower-low structure (two-bar fractal confirmation).
- M1 requires a pullback to within 0.20 ATR(14) of EMA(21), then a directional candle close back across EMA(21).
- Stop reference: the extreme of the current and prior four completed M1 candles, buffered by 0.10 ATR.

### Candidate C — range expansion and retest

- M5 compression requires the median range of the prior six candles to be no more than 75% of the median range of the preceding 24 candles.
- The breakout candle must close beyond the prior 12-candle high/low, have range at least 1.20 ATR(14), body at least 0.70 ATR(14), and close in the outer 25% of its range.
- Within the next 12 completed M1 candles, require a retest within 0.20 M1 ATR of the breakout level and a directional close back beyond it.
- Stop reference: the extreme of the current and prior four completed M1 candles, buffered by 0.10 ATR.

### Shared provisional assumptions

All candidates currently use a 1.5R gross target, 1.0 minimum net reward-to-risk filter, 60-minute maximum hold, 0.5 ATR minimum stop distance, and closed-candle-only inputs. These are experiment defaults, not approved live rules. Costs and actual broker contract specifications must be applied in the simulator. Candidate parameters must be pre-registered before historical comparison.


Pre-register definitions, parameter ranges, stops, exits, expiry, and acceptance thresholds before testing. Select only on training data, freeze parameters, and evaluate once on untouched out-of-sample data. Report trade count, expectancy in R, profit factor, max drawdown, exposure, MAE/MFE, costs, and results by session and volatility regime. Reject candidates that fail the pre-registered criteria; do not tune on the holdout.

## 5. Position lifecycle

`NO_DIRECTION → M5_DIRECTION_CONFIRMED → WAITING_FOR_M1_CONFIRMATION → CANDIDATE → RISK_APPROVED / RISK_REJECTED → PAPER_OPEN → INVALIDATED / OPPOSITE_DIRECTION / TARGET / STOP / EXPIRED`

- Deduplicate by strategy/version/side/source M1 close.
- Record source candle timestamps, direction and entry evidence, stop rationale, strategy version, and cost assumptions.
- Never reverse automatically. Close or mark the existing paper position first; require a new M5 direction and M1 confirmation for the opposite side.
- Stops are structural and fixed at candidate creation; never widen a stop.
- Risk sizing rounds down to venue increments. Reject if minimum volume exceeds the approved risk budget.

## 6. Implementation gates

1. Complete the XAUUSD-only risk gate and unit tests.
2. Integrate atomic risk reservation into every KSE approval and paper-ledger path.
3. Implement the isolated M5/M1 candidate generators and deterministic synthetic tests. (Initial three-hypothesis implementation is now committed.)
4. Run causal, cost-aware historical tests for each pre-registered candidate.
5. Freeze the selected candidate and evaluate on untouched holdout data.
6. Only after separate explicit approval, consider a read-only/demo forward-test harness.

No live orders, production credentials, MQL5 EA, production deployment, or forward test are authorized by this specification.

## 7. Acceptance criteria

- KSE only accepts `Market.XAUUSD_MT5`; all other markets are rejected.
- Per-position intended risk never exceeds 0.50%.
- Aggregate open stop risk never exceeds 1.00%.
- At most three XAUUSD positions/reservations are counted.
- Unreconciled state, duplicate reservations, unknown stop risk, stale data, missing costs, or unavailable risk state fail closed.
- Concurrent reservations cannot exceed the aggregate cap.
- Restart requires authoritative reconciliation before new reservations.
- SMR-1 strategy logic and state remain isolated and unchanged.
- KSE remains disabled until all integration and validation gates pass.


## 8. Simulator event-exit support

The shared MTF research simulator now accepts an optional `direction_events` DataFrame with `time_ns` and `side` columns. Events are sorted and processed causally at the first M1 execution open at or after the event timestamp:

- `side=1`: confirmed bullish M5 direction; close open short research positions.
- `side=-1`: confirmed bearish M5 direction; close open long research positions.
- `side=0`: setup invalidation; close all open research positions.

An event exit uses the executable bid/ask side plus the configured slippage allowance. It can close positions even when no new entry candidate occurs at that time. At a shared execution open, event exits are processed before any candidate entry. The latest event also fences entries: a candidate timestamped before that event is stale, a candidate opposing the latest confirmed direction is rejected, and an invalidation event (side 0) blocks entries until a fresh directional event arrives. This event interface is optional and leaves existing strategies on their previous behavior when omitted.

The simulator also exposes an opt-in `AccountRules.allow_same_tag` flag. Its default remains false for backward compatibility. KSE research may set it true to permit multiple same-hypothesis positions, but the normal position-count and aggregate-risk approval checks still apply. This is simulator support only; it does not replace the durable KSE reservation coordinator. KSE remains disabled until the coordinator is integrated into the full paper-position lifecycle and independently tested.


## 9. Verified MT5 XAUUSD specification (user-supplied)

The supplied MT5 specification screenshots confirm `Digits=3`, so one broker point is `0.001` in XAUUSD price units. They show a contract size of `100 XAU` per lot, USD profit currency, XAU margin currency, floating spread, Fill-or-Kill filling, minimum volume `0.01`, maximum volume `200`, and volume step `0.01`. A read-only MetaTrader5 Python probe on the user's logged-in terminal subsequently returned `trade_tick_size=0.001`, `trade_tick_value=0.10`, `trade_tick_value_profit=0.10`, and `trade_tick_value_loss=0.10` USD per lot per tick. This is consistent with contract-size arithmetic: a `$1.00` XAUUSD price move corresponds to approximately `$100` gross P/L per standard lot. The same specification showed indicative margin of about `$909.21` per lot for market buys and `$909.18` for market sells; margin is not a risk measure. Commission remains unknown.

The historical M1 export's `<SPREAD>` field has a median of `168` points, minimum `116`, and maximum `406`. Interpreting those values using the confirmed three-digit point size gives a median spread of `$0.168` per ounce, with a range of `$0.116`–`$0.406`. Use the per-candle recorded spread in simulation, not a fixed median. This conversion assumes the export's `<SPREAD>` field is denominated in MT5 broker points, consistent with the symbol's Digits setting; verify against a contemporaneous MT5 quote before treating it as execution-certified.

The user's probe also captured a contemporaneous quote of bid `3636.712`, ask `3636.852`, and spread `140` points (`$0.140`); this is a snapshot only, not a fixed spread assumption. Commission and realized slippage remain unresolved. Historical results can now use the verified tick and contract values plus each M1 candle's recorded spread, but any net-performance claim must disclose the missing commission and slippage schedule.
