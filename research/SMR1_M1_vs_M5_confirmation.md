# SMR-1 M1 vs M5 comparison runner

The research implementation lives in `research/smr1_m1_m5_comparison.py`.
It deliberately leaves the canonical strategy and execution engine unchanged.

## Input contract
The caller supplies the first eligible M1 MSB and its later baseline M1 retest
for each candidate, plus the common realized R outcome from a single chronological
M1 replay. It also supplies the corresponding completed XAUUSD M5 bars.

## Arms
- A: include every supplied M1 candidate.
- B: include the same candidate only if a completed M5 candle closes through a
  confirmed same-direction M5 swing before the M1 retest. Opposite-direction
  confirmation rejects it. Confirmation expires after four completed M5 bars.

## Important boundary
This is an event-driven comparison component, not yet a historical data loader
or a full replay adapter. The repository's canonical execution class does not
currently expose MSB events, so a replay adapter must produce the input contract
without changing that class. No historical performance claim is made until that
adapter, realistic costs, chronological splits, and holdout evaluation are run.

Run focused tests with:
`pytest -q tests/test_smr1_m1_m5_comparison.py`

Research only. No broker connection, order routing, or live trading.
