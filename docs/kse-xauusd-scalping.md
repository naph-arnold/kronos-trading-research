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

A durable SQLite-backed XAUUSD reservation gate is implemented in `trading/kse/risk.py`. It uses SQLite write transactions to serialize reservations and persists open-position risk and pending reservations. Each process must reconcile a complete authoritative account snapshot before it can reserve. The database must be on a single host with reliable local filesystem locking; do not put SQLite on an unsupported network filesystem or treat it as a distributed database.

**Integration blocker:** the coordinator is not yet wired into every KSE pre-trade approval and paper-position lifecycle path. KSE must remain disabled until approval, reservation, open-position recording, rejection release, close reconciliation, restart recovery, and risk-engine checks are integrated and tested end to end.

SMR-1's separately approved 1.00% per-trade setting must not raise KSE's 0.50% per-position ceiling. Risk permissions remain strategy-scoped.

## 3. Market and data safeguards

- Verify the broker's XAUUSD contract size, tick value, tick size, commission, spread, stop distance, margin, and session calendar before venue-specific simulation.
- Use closed M5 and M1 candles only; no lookahead or intrabar signal confirmation.
- Reject stale, missing, duplicated, out-of-order, or inconsistent market data.
- Require a verified XAUUSD trading calendar and deterministic economic-event blackout data.
- Include spread, round-trip fees, slippage allowance, and contract-value conversion in every simulated result.
- No trade if costs, account equity, open-position stop risk, or broker state are unknown.

## 4. Candidate signal hypotheses — not selected

The approved framework is M5 direction confirmation plus M1 entry confirmation. Exact signal definitions have not yet been approved. Research these alternatives without silently enabling one:

1. **M5 swing-structure continuation:** confirmed M5 swing break with body-close displacement; M1 pullback/retest and directional close.
2. **M5 trend-regime pullback:** M5 EMA slope/alignment plus confirmed swing structure; M1 pullback to a pre-defined structure/average zone and directional close.
3. **M5 range expansion / breakout retest:** M5 volatility compression then confirmed range break; M1 retest and close in the breakout direction.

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
3. Implement the isolated M5/M1 candidate generators and deterministic synthetic tests.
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
