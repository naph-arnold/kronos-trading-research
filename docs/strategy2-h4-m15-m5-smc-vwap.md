# Strategy 2 — H4 → M15 → M5 SMC + VWAP

Status: research specification v0.1.0. XAUUSD only. Paper/research only. This is an independent strategy; it must not modify SMR-1, the frozen ORB, existing Strategy A/B, or any live/shadow runner.

## 1. Timeframe responsibilities

- H4: establish directional context from completed H4 candles, confirmed swing structure, major support/resistance, and meaningful external liquidity.
- M15: confirm the setup direction with completed-candle structure (BOS/CHOCH), identify the liquidity pool/sweep context, and map valid OB/FVG zones.
- M5: execute only after a qualifying sweep and structural displacement; entry is on a retest, never on the initial displacement candle.

All timestamps are UTC internally. Only completed candles may be used. Higher-timeframe values become available only after their candle closes. Broker H4 candle boundaries must be verified from MT5 history; do not assume UTC-aligned H4 bars.

## 2. Required concepts and definitions

### Market structure
- Confirm swing highs/lows with a configurable fractal confirmation lag. A pivot cannot be used before its confirmation candle closes.
- BOS: candle body-close through the last confirmed swing in the direction of the established structure.
- CHOCH: first body-close through the opposing confirmed swing against the immediately preceding structure trend.
- Wick-only breaks do not qualify. The strategy records whether the qualifying break is BOS or CHOCH.

### Liquidity sweep
- Bullish setup: price trades below a previously confirmed sell-side liquidity level (e.g. confirmed swing low / equal lows / prior session low) and the M5 candle closes back above that level.
- Bearish setup: price trades above buy-side liquidity and the M5 candle closes back below it.
- A sweep is not an entry. It must be followed by qualifying M5 displacement and a structure break.

### Displacement
- The structure-break candle must close beyond the relevant confirmed swing and satisfy configurable body-to-range and ATR expansion thresholds.
- The candle that creates displacement is never itself an entry.

### Fair Value Gap (FVG)
- Bullish three-candle gap: current low > high two candles earlier.
- Bearish three-candle gap: current high < low two candles earlier.
- Only gaps created by the qualifying displacement leg are eligible. The gap must exceed a configurable minimum size (ATR fraction / ticks).
- Entry is considered only when a later M5 candle retests the eligible FVG and closes with rejection/continuation in the setup direction.

### Order block (OB)
- Candidate bullish OB: last bearish M5 candle immediately preceding the qualifying bullish displacement leg.
- Candidate bearish OB: last bullish M5 candle immediately preceding the qualifying bearish displacement leg.
- Use a configurable zone definition (default full candle range; record body-only as an optional research variant).
- Entry may use a retest of the displacement-created OB instead of the FVG. OB and FVG are alternative retest zones, not two independent reasons to enter.

### VWAP
- Use session VWAP calculated from HLC3 weighted by tick volume (MT5 tick volume), resetting at the configured session boundary.
- VWAP is a directional filter: longs require price above VWAP or a documented reclaim; shorts require price below VWAP or a documented rejection.
- Session definitions must be explicit and DST-aware. Do not inherit SMR-1's Tokyo/New York-only session restriction without separate approval.
- Missing/zero volume or undefined session boundary means VWAP filter is unavailable and the setup is rejected (no silent fallback).

## 3. Entry decision (strict confluence)

Long:
1. H4 bias is bullish; price is not entering directly into a nearer opposing H4 resistance/liquidity obstacle that makes the minimum target impossible.
2. M15 confirms bullish structure or a bullish CHOCH following a valid sell-side sweep; setup remains valid at the M5 trigger time.
3. M5 sweeps a mapped sell-side liquidity level and closes back above it.
4. After the sweep, an M5 displacement candle body-closes through a confirmed swing high, qualifying as bullish CHOCH or BOS.
5. Displacement creates a valid bullish FVG and/or a qualifying bullish OB.
6. VWAP filter passes (above VWAP or valid reclaim).
7. Wait for a later M5 retest of the FVG or OB. Require a directional rejection/continuation close; no entry on the displacement candle or first touch without confirmation.
8. Stop goes beyond the sweep extreme / invalidation structure with configurable buffer. Target the next opposing liquidity or mapped H4/M15 level. Reject if minimum net reward-to-risk after estimated costs is not met.

Short is the exact inverse.

All signal conditions are mandatory, with FVG or OB as the alternative zone condition. A setup with only some of the concepts is not a trade. The engine must emit explicit rejection reasons.

## 4. Risk, execution and controls

- Research/paper only. No MT5 order functions, no MQL5 EA, no live routing.
- Intended risk ceiling: 0.5% of equity per trade, subject to the existing central risk engine.
- Every candidate must pass the existing risk engine and instrument specification checks.
- Simulated fill must use the first eligible quote after the retest confirmation candle closes, with spread, slippage, commission and swap modeled. Never fill at the signal candle close.
- Stop checked before target when both are touched within one bar unless tick data resolves ordering.
- No look-ahead, no partial/incomplete HTF candles, no stale levels.
- One open position per strategy by default; trade/session caps and exact sessions remain configurable and must be pre-registered before testing.
- No assumed 2.3R rule from SMR-1. This strategy's minimum net RR is an independent research parameter.

## 5. Required ablations and validation

Test each feature's incremental value without changing the primary frozen specification:
- Full strict confluence.
- Without VWAP (ablation only).
- FVG retest only vs OB retest only.
- BOS-only vs CHOCH-only vs either qualifying break.
- Sweep source variants (confirmed swing, equal highs/lows, prior session high/low).
- Long and short separately; session and volatility regimes separately.

Use chronological walk-forward splits, a fresh untouched holdout, realistic costs, matched random baselines, and prefix-invariance tests. Report trade count, net expectancy in R, confidence intervals, profit factor, max drawdown, losing streaks, exposure, costs, and parameter sensitivity. Do not promote based on in-sample profitability alone.

## 6. Implementation boundaries

- New module/config/tests only for this strategy.
- Reuse generic market-data, feature, risk and simulation infrastructure where safe.
- Do not change trading/strategies/smr1.py, smr1_execution.py, SMR-1 config/spec, frozen ORB, Phase 2D runner, existing MTF Strategy A/B, or Binance pipeline.
- Before using this strategy for historical tests, verify MT5 H4 boundaries and M5 data completeness. Any incomplete or missing M5 interval must be handled explicitly.
- Version all strategy parameters and persist the full configuration with each candidate/trade.


## 7. Implementation progress (2026-12-23)

A first causal candidate generator now exists at `trading/mtf/smc_vwap.py`. It consumes completed H4, M15 and M5 frames, uses close-time alignment for higher-timeframe gates, records a sweep, requires a later displacement candle and confirmed M5 swing break, then waits for a subsequent FVG/OB retest candle with VWAP alignment. It emits the shared MTF simulator candidate schema and contains no order-routing code.

Session VWAP requires caller-supplied explicit session keys for every M5 candle. The caller must construct these with the pre-registered DST-aware session calendar. The module rejects missing/non-positive tick volume rather than silently substituting another volume source.

Tests added: explicit VWAP reset, invalid volume rejection, session-key length validation, VWAP prefix invariance, deterministic output and simulator schema. These tests have **not yet been executed** in this environment; no GitHub Actions run is currently visible for this branch.

Known research limitations before any performance claim:
- H4/M15 direction filters and M5 break classification are initial mechanical definitions, not yet validated against chart-labelled examples.
- The OB rule is the immediately preceding opposite-colour candle; it needs stricter impulse-leg / mitigation validation.
- FVG/OB retest confirmation and target construction remain simplified. Simulator target uses a configurable R multiple; opposing liquidity target selection is not yet implemented.
- This module expects broker-validated H4 bars and explicit session keys. It does not fetch MT5 data or run a shadow loop.
- Minimum net RR, sessions, risk/day caps and cost profile must be frozen before historical testing.
