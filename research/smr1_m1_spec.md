# SMR-1 — XAUUSD M1 Research Specification

Status: research implementation / paper signals only. No live order routing.

## Timeframes
- H4: identify manipulation through a sweep of the immediately preceding completed H4 high/low, followed by a close back inside that prior range.
- M15: confirm a directional market-structure shift using a completed close beyond the preceding configurable M15 range.
- M1: create a three-candle fair-value gap (FVG), then wait for a later completed M1 candle to retest the zone and close back out in the trade direction.

## Session
- New York session filter: 08:00–11:00 America/New_York, Monday–Friday.
- All bar timestamps remain UTC. IANA timezone conversion handles EST/EDT automatically.
- The existing NY ORB implementation and its session parameters are not modified.

## Risk and execution
- Default research target: 2R. Stop is beyond the H4 sweep extreme with a configurable price buffer.
- Existing project risk cap remains 0.5% per trade when this signal engine is connected to a shadow book.
- Signal reference price is the M1 close; it is not a fill price. A paper executor must use the first eligible quote after the signal close and model spread/slippage.
- No broker order methods, MT5 trade calls, MQL5 EA, or Binance integration are included.

## Causality / limitations
- Only completed H4, M15 and M1 bars are accepted.
- H4/M15 inputs must be no later than the M1 close.
- This initial version uses a rolling M15 range break as a transparent MSS proxy, not a discretionary swing-point interpretation. It needs validation against confirmed-pivot alternatives.
- FVG is a three-candle price gap. The M1 retest must occur after the FVG creation candle closes.
- Broker H4 bar boundaries must be verified against actual MT5 history before any backtest or forward test. Do not assume UTC-aligned H4 buckets for the broker feed.
- The engine emits at most one signal per H4 sweep. It does not manage positions.

## Validation required before any performance claim
1. Unit tests for H4 sweep direction, M15 close confirmation, M1 FVG and retest, session DST, duplicate bars and unfinished HTF bars.
2. Historical replay with spread, commission, slippage, realistic next-quote fills and session gaps.
3. Out-of-sample and walk-forward testing, plus Monte Carlo robustness checks.
4. Compare against matched baseline and report trade count, expectancy, drawdown, adverse/favourable excursion and regime breakdown.
