# SMR-1 M1 vs M5 confirmation research

Status: isolated research specification; not connected to the production strategy or paper runner.

## Canonical baseline (do not edit)

Source: `trading/strategies/smr1_execution.py` on `feat/smr1-xauusd-m1-paper`.

Both variants must preserve:
- XAUUSD only; Tokyo and New York session windows.
- First hour is opening-range observation only; next two hours are execution.
- First clean M1 MSB only. Its candle body-close must break a confirmed M1 swing and close strictly inside ORH/ORL. A wick may sweep outside and reclaim.
- Entry only on a later M1 retest of the broken level or displacement-candle OB/BB proxy, with directional close confirmation.
- Existing H4 sweep and M15 structure gate remains mandatory.
- Minimum 2.3R to the prior-session liquidity target; one trade per session and two per day.
- Research/paper only; no broker order routing, no live orders.

## Experiment arms

A — Baseline:
1. Detect the first eligible M1 MSB.
2. Wait for the existing M1 retest/confirmation.
3. No M5 directional filter.

B — M5-filtered:
1. Detect the exact same first eligible M1 MSB and freeze its direction.
2. Before accepting the M1 retest, require a completed M5 candle to confirm that same direction by a close beyond the last confirmed M5 swing (body close; wick-only break is invalid).
3. The M5 confirmation must occur after the M1 MSB and before the M1 retest. If the M5 close confirms the opposite direction, the setup is invalidated. If no confirmation occurs within 4 completed M5 bars (20 minutes), expire the setup.
4. Once confirmed, use the original M1 retest and risk/target rules unchanged.

## Fair-comparison controls

- Run A and B on identical chronological XAUUSD M1/M5 data, session calendar, H4/M15 gates, spread, slippage and commission assumptions.
- Both arms receive the same M1 MSB candidates. The M5 filter may reject/delay a setup but may not create a new M1 MSB.
- No look-ahead: only completed M5 candles and confirmed swings are eligible.
- Count missed/expired setups separately; do not silently remove them from the denominator.
- Report trade count, win rate, expectancy (R), profit factor, max drawdown, average R, losing streak, session breakdown, and rejected candidates.
- Use chronological train/validation/untouched holdout periods and bootstrap confidence intervals. Do not select the winner on in-sample win rate alone.

## Acceptance criteria

Do not replace the baseline unless B improves out-of-sample net expectancy and drawdown-adjusted performance after costs, with adequate trade count and no material deterioration in either session. If inconclusive, retain A.

## Implementation boundary

This document is the experiment contract only. Implement the runner and tests as new files on `research/smr1-m1-vs-m5-confirmation`. Do not edit `trading/strategies/smr1.py`, `trading/strategies/smr1_execution.py`, frozen ORB, Strategy A/B, Phase 2D, Binance, or the separate H4/M15/M5 SMC + VWAP strategy. Do not merge without explicit approval.
