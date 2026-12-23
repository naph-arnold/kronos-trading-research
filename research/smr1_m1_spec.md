# SMR-1 — XAUUSD M1 Research Specification

Status: research / paper only. No live order routing.

## Setup and session rules
- H4: sweep the immediately preceding completed H4 high/low and close back inside that prior range.
- M15: confirm directional structure shift using a completed close beyond the preceding configurable M15 range.
- Allowed sessions only: Tokyo and New York. London is blocked.
- Session clock uses America/New_York with DST-aware conversion; timestamps are stored in UTC.
- Tokyo reference open: 19:00 New York time. New York reference open: 08:00 New York time.
- Opening range: first 60 minutes from the session open. Record ORH and ORL.
- Execution window: the next 120 minutes only. If no valid M1 MSB forms and retests within this window, no trade.

## M1 execution
- Wait for the first clean M1 MSB: a candle body close beyond a confirmed local M1 swing level. A wick alone is not an MSB.
- The MSB candle close must be strictly inside ORH/ORL. A wick may sweep beyond ORH or ORL and reclaim inside before the MSB close. If the structure break forms wholly outside the range, skip it.
- After the first valid MSB, wait for a retest of the broken MSB level or the displacement-leg OB/BB zone. No market entry on the displacement candle.
- The execution module's current OB/BB zone is a transparent displacement-body proxy combined with the broken level; it must be reviewed against the intended candle-based OB/BB definition before performance testing.
- Prior-session high/low is the liquidity target. Reject a setup unless that target offers at least 2.3R.
- Maximum one trade per session and two trades per New York calendar day.

## Risk and execution
- Existing intended risk ceiling: 0.5% per trade, enforced by the shadow risk engine when integrated.
- Signal reference is the closed M1 candle; it is not a fill. Paper fills must use the first eligible quote after signal close and model spread, commission and slippage.
- No MT5 order calls, live execution, MQL5 EA, or Binance integration.

## Validation and limitations
- The current M15 MSS is a rolling range-break proxy; compare it with confirmed-pivot MSS in testing.
- Broker H4 candle boundaries must be verified against actual MT5 history.
- Add tests for session opening-range boundaries, two-hour expiry, MSB strictly inside range, wick sweep/reclaim, outside-range rejection, retest-only entry, daily/session trade caps, DST transitions, and missing bars.
- Run historical replay, out-of-sample and walk-forward tests, Monte Carlo robustness checks, and matched-baseline comparisons before making any profitability claim.
