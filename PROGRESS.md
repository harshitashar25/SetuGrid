# Part A progress

Branch `feature/part-a`, cut from `feature/real-outage-replay` (85a2a7a). Not pushed.

## Status

| Phase | State |
|---|---|
| 0 Read and baseline | done |
| 1 Quick bugs | done |
| 2 Risk forecast | tune-split choice made; test confirmation waits for Phase 3's single run |
| 3 Controller vs rules | in progress |
| 4-8 | not started |

## Phase 0: baseline on unchanged code

* `python -m unittest discover -s tests`: 71 tests, OK, 4 skipped. With `SETUSHARE_DB_TESTS=1`: OK, 1 skipped.
* `python -m setugrid.replay`: reproduces the committed figures. SG_value_wear 32.91 kWh unserved, 11.16 essential, Rs 891.0;
  B1_value 32.92, 11.19, Rs 890.4; B1_cautious Rs 928.1; risk calibration identical. A few LP-driven configurations
  (B2*, SG_before, SG_solar, SG_new) differ from the committed file in the third or fourth digit (LP solver versions).
* Environment: Python 3.13, a scratch virtualenv with requirements.txt and LightGBM 4.7.0; private PostgreSQL 16 and Redis 7
  containers on ports 55433 and 56379.

### Questions

* **Does `control.outage_survival` depend on `RiskModel`?** Yes, through its input: `sim.py` passes `kn.risk.durations()`
  (every cut length in the training record) to it. The function itself is independent (`control.py:60`).
* **Same LP live and in replay?** Yes: `live/worker.py` runs `sim.simulate_iter`, which calls `optimizer.solve_plan`.
  λ(t) is the dual of the power-balance equalities, the first 36 equality rows, divided by the period length
  (`optimizer.py:194-199`, read in `sim.py:_price_for_action`). Under the rationing rule, island steps replace it with the value
  of the best unmet tier.
* **`cycles_yr`:** `365 * batt_throughput_kwh / 2 / BatterySpec.usable` (`stress.py`, `replay.py` summarise). Throughput is
  |battery kW| both ways, so dividing by 2 gives one-way energy. A "cycle" is one **usable** window: 25.5 kWh of 30 (85%).
* **Does `carbon` subtract charging emissions?** Yes, for the share of energy served in cuts that solar did not cover:
  `CO2_GRID / eta_one_way**2` (round trip 95%, not 90%). Grid-connected shifting is not counted.
* **Days used so far:** days 8-14 (July-March) for evaluation and the stress study; days 22-28 for designing the rationing
  rule. No tuning or evaluation on days 15-21 appears in the code, history or notes. Whole-year figures (supply facts,
  simulator inputs) include them, and they are training history for later weeks. Unrecorded experiments cannot be ruled out.

### Where the code differs from the brief

1. The PRD (FR-*, §, Appendix A.1) is not in the repository or anywhere found on this machine. Requirements are taken from
   the brief; ACI is the standard Gibbs and Candès update.
2. λ(t) is **not** zero without a shortfall on the old code: with the grid up it equals the LP's tariff weight (0.3-3.0).
   Zero live credits come from nothing being settled. Phase 3 prices λ from shortfall alone.
3. The login form already had `name="username" autocomplete="username"` and `current-password`; git history shows no
   `autocomplete=off`. Nothing to fix.
4. Battery round trip in code is 95%, so grid-charged energy is about 0.71 kg/kWh at 0.675 (brief says 0.75 at 90%).
5. `cycles_yr` is in usable-window cycles, so the life conversion differs slightly from "multiply the rating by 0.8".
6. The repository's CLAUDE.md asks for commits to be pushed to a pull request; the brief says not to push. The brief wins.

## Phase 1

WebSocket ping timer cleared (one per neighbourhood after 21 simulated reconnects), clock `ts` in IST (naive values read as
IST; all database values are aware), site builder uses `with open(..., encoding="utf-8")`. Built site unchanged.

## Phase 2: outage forecast, tune split (days 22-28, 378 site-days)

`python -m setugrid.replay --split tune --risk-only` -> `out/tune/risk_tune.json`. Pinball loss (kWh) / coverage.

| Forecaster | p50 | p80 | p90 | mean pinball |
|---|---|---|---|---|
| 60-day history of daily gap kWh (reference, not a mask model) | 18.74 / 58.7% | 19.37 / 79.4% | 15.53 / 88.9% | **17.88** |
| RiskModel, fitted once per week (as published) | 19.67 / 58.5% | 21.18 / 85.2% | 17.19 / 92.6% | 19.35 |
| RiskModel, refitted daily | 19.64 / 58.7% | 21.09 / 85.2% | 17.01 / 92.1% | 19.25 |
| rolling 60 days, whole past days | 18.98 / 58.5% | 19.63 / 79.1% | 16.10 / 89.2% | 18.24 |
| rolling 60 days, 6-hour blocks (time of day) | 19.64 / 60.6% | 19.39 / 79.9% | 15.42 / 88.9% | 18.15 |
| rolling 60 days + ACI, step 0.005 | 18.95 / 58.5% | 19.65 / 78.6% | 16.28 / 88.9% | 18.29 |
| rolling 60 days + ACI, step 0.02 | 18.85 / 57.4% | 19.23 / 78.6% | 16.99 / 88.4% | 18.36 |

**Chosen and frozen: `rolling60_tod`** (`outage_models.DEFAULT`). It has lower mean pinball than the plain rolling model and
p80 coverage inside 77-83%, which is the selection rule. Read it with two caveats: the margin is 0.5% (noise-sized), and the
plain kWh history rule still scores better than any model that can produce the cut masks the controller needs.

Decisions: the rolling models are refitted for every forecast day on days <= d-2 (a first run froze them at the start of the
week, which was not "rolling"). Short history: all days available; none at all: only announced cuts, empty durations.
The model is now the default in the replay, stress study, batch simulations (`sim.make_knowledge`) and LIVE-1. The one
exception is `phase2.py`, RiskModel's own regime-conditioned worked example. RiskModel stays as an ablation row.
