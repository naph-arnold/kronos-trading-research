# Kronos Scalping Engine (KSE) — research specification

Status: **design scaffold only; strategy hypotheses are not approved or enabled**.
Branch: `research/kse-dual-market-foundation-20261224`
Base: `feat/smr1-v11-m5-m1-fvg` at `c8ce06918a044540cac56fde9fc71325aea9d7f0`.

## 1. Purpose and isolation

KSE is a separate, session-independent scalping research engine for XAUUSD and BTC/USDT. It must not import, mutate, or share strategy state with SMR-1. Shared deterministic risk checks may be reused only after the portfolio-risk boundary described below is implemented and tested.

- Markets: XAUUSD (MT5) and BTC/USDT (Binance).
- Direction: BUY and SELL candidates.
- Direction timeframe: closed M5 candles.
- Entry timeframe: closed M1 candles.
- Sessions: no session whitelist; trade only when the relevant venue is open and all market-health/event guards pass.
- If M5 direction is absent, ambiguous, stale, or conflicting, KSE emits no candidate.
- M1 must independently confirm the entry; an M5 bias alone is never an entry.
- Positions are exited when the originating setup is structurally invalidated or a confirmed opposite M5 direction is present. A temporary unrealized loss alone is not an exit condition. Any opposite-side entry requires a fresh M1 confirmation and a fresh risk approval.

## 2. Risk contract

All limits are ceilings, not targets or guarantees.

| Control | KSE limit |
|---|---:|
| Intended risk per position | 0.50% of equity maximum |
| Aggregate open KSE stop risk | 1.00% of KSE portfolio equity maximum |
| Maximum open positions per market | 3 |
| Maximum theoretical position count | 3 XAUUSD + 3 BTC/USDT |
| Execution mode | Research / paper only |

The aggregate 1.00% cap applies across both markets, not separately to each account. Two positions each sized at the full 0.50% consume the entire KSE risk budget. Any additional position must be sized from the remaining portfolio risk room; otherwise it is rejected. The three-per-market limit is only a position-count ceiling and does not authorize six full-risk positions.

**Implementation status:** a thread-safe, in-memory KSE portfolio reservation component and unit tests have been added in `trading/kse/risk.py`. It is not yet connected to the pre-trade evaluator or paper ledgers, and it is not a durable/distributed lock: it is safe only as a single-process component. A durable, cross-process coordinator with atomic persistence, restart reconciliation, and integration into every KSE approval path is still required before KSE candidates can be approved. Until then, KSE entries remain disabled.

SMR-1's separately approved 1.00% per-trade setting must not be implemented by raising a global ceiling that silently permits KSE to exceed 0.50%. Risk permissions must be strategy-scoped, validated by the central deterministic risk authority, and covered by regression tests. The overall KSE aggregate cap remains 1.00%.

## 3. Venue constraints

- XAUUSD remains on the existing MT5 demo/read-only data path. Verify the broker's contract, tick value, commission, spread, stop distance, and session calendar before any simulation uses venue-specific assumptions.
- The existing BTC/USDT adapter is Binance Spot and long/flat only. It cannot represent a short-to-open trade. KSE SELL research may be simulated in a venue-neutral paper ledger, but Binance Spot Testnet must reject short candidates. Do not pretend a Spot sell is a short. A separately approved short-capable demo instrument/venue is required before venue-specific short testing.
- No production credentials, live order routes, broker concealment, MQL5 EA, or production deployment.

## 4. Candidate strategy hypotheses (not selected)

The user has approved the M5-direction/M1-entry framework, but has not approved exact definitions for confirmed direction, M1 trigger, stop placement, target, or expiry. Therefore these alternatives are research candidates only:

1. **M5 swing-structure continuation:** M5 confirmed swing break with body-close displacement establishes direction; M1 pullback/retest plus directional close confirms entry.
2. **M5 trend-regime pullback:** M5 EMA slope/alignment and confirmed swing structure establish direction; M1 pullback to a pre-defined moving-average/structure zone plus directional close confirms entry.
3. **M5 range expansion / breakout retest:** M5 volatility compression followed by a confirmed range break establishes direction; M1 retest and close back in the breakout direction confirms entry.

No candidate is enabled by this document. Each must be fully specified and pre-registered before development/holdout evaluation. Candidate selection must use training data only, then frozen parameters and untouched out-of-sample evaluation. Compare net-of-cost results against matched controls and report trade count, expectancy in R, profit factor, drawdown, exposure, adverse/favourable excursion, spread, fees, slippage, and performance by market/regime. Reject candidates that do not meet pre-registered criteria; do not tune on the holdout.

## 5. Required signal and lifecycle states

A KSE candidate lifecycle should be explicit and auditable:

`NO_DIRECTION → M5_DIRECTION_CONFIRMED → WAITING_FOR_M1_CONFIRMATION → CANDIDATE → RISK_APPROVED / RISK_REJECTED → PAPER_OPEN → INVALIDATED / OPPOSITE_DIRECTION / TARGET / STOP / EXPIRED`

- Use only fully closed M5/M1 candles; no lookahead.
- Record source timestamps, candle IDs, direction evidence, entry evidence, stop rationale, strategy version, and cost assumptions.
- Deduplicate by strategy/version/market/side/source M1 close.
- Never reverse automatically. Close/mark the existing paper position first; require a new direction and M1 entry confirmation for a new opposite position.
- Unknown open-position stop risk, stale market data, unreconciled books, missing instrument costs, or unavailable portfolio-risk state must fail closed.

## 6. Position sizing and exits

- Stop must be structural and fixed at candidate creation; no stop widening.
- Position size is rounded down to venue increments. Reject if the venue minimum exceeds the approved risk budget.
- Risk sizing must include spread, fees/commission, slippage allowance, and instrument contract values.
- No fixed reward:risk value is selected yet. Compare a small pre-registered set of exit hypotheses in training data, then freeze one for holdout evaluation.
- Close conditions are setup invalidation or a confirmed opposite M5 direction. A temporary negative P&L is not sufficient by itself.

## 7. Implementation gates

1. Implement the isolated KSE signal research module and tests without enabling trading.
2. Add the strategy-scoped risk permissions and cross-market portfolio-risk coordinator; test concurrent reservations, restart/reconciliation, unknown risk, and race conditions.
3. Implement separate XAUUSD and BTC/USDT paper ledgers. Keep BTC Spot SELL-to-open rejected.
4. Build candidate generators and run deterministic synthetic tests plus causal historical backtests.
5. Pre-register the winning candidate and untouched holdout criteria.
6. Only after explicit approval, consider a read-only/demo forward-test harness. This specification does not authorize starting any runner or sending orders.

## 8. Acceptance criteria

- SMR-1 tests and frozen strategy files remain unchanged by KSE changes.
- KSE max intended per-position risk never exceeds 0.50%.
- KSE combined open stop risk across both markets never exceeds 1.00%.
- At most three open positions per market.
- Ambiguous M5 direction, missing M1 confirmation, stale data, unverified costs, and unknown portfolio risk all produce no trade.
- BTC/USDT Spot rejects short-to-open candidates.
- No live order capability is introduced.
