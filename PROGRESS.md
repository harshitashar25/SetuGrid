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

## Phase 3: controller comparison, tune split (days 22-28)

`python -m setugrid.replay --split tune --oracle --configs B1_rules,B1_cautious,B1_value,SG_value_wear,SG_survival,SG_hybrid`
-> `out/tune/replay_tune.json`. 54 site-weeks. Demand is modelled; supply on/off is measured.

| Config | Rs lost | essential kWh unserved | total kWh unserved | energy Rs | battery wear Rs | vs B1_value, Rs lost [95%] |
|---|---|---|---|---|---|---|
| B0 (no system) | 2347.5 | 23.34 | 52.03 | 10821 | 0 | |
| B1_rules | 1117.0 | 13.79 | 36.62 | 10976 | 108 | loses, +370.4 [+129.8, +722.3] |
| B1_cautious | 794.7 | 9.98 | 29.48 | 10973 | 107 | loses, +48.0 [+18.0, +90.7] |
| B1_value | 746.7 | 9.16 | 27.60 | 10994 | 121 | reference |
| SG_value_wear (LP) | 744.1 | 9.16 | 27.59 | 10174 | 121 | ties, -2.6 [-10.3, +2.4] |
| SG_survival (LP + outage value) | 756.7 | 9.36 | 28.06 | 10163 | 117 | ties, +10.1 [-4.8, +25.6] |
| SG_hybrid | 746.7 | 9.16 | 27.60 | 10994 | 121 | identical: the gate never opened |

All figures are means per site-day. LP solve about 10-12 ms. hrs_above_80 is zero everywhere.

Perfect-foresight headroom over B1_value (3a): Saharsa 17.8%, Ghaziabad 14.5%, Jhansi 20.2%, Agra 23.5%, Hoshangabad 23.7%,
Udaipur 14.5%. No site is under the 2% "effectively optimal" line. The bound knows outages in advance, so most of this is
not available to any controller.

The stored-energy value (3b) did not help on tune: it is slightly worse than the LP without it.

### Synthetic congested feeder (tune split)

Same command with `--load-scale 1.4` (SYNTHETIC: modelled demand multiplied by 1.4; time-of-day tariff as before)
-> `out/tune/replay_tune_load1.4.json`. Per site-day.

| Config | Rs lost | essential kWh | energy Rs | battery wear Rs | h above 80% | vs B1_value, Rs lost [95%] |
|---|---|---|---|---|---|---|
| B1_value | 1363.5 | 17.45 | 15707 | 138 | 0.45 | reference |
| SG_value_wear | 1358.3 | 17.36 | 14582 | 125 | 0.10 | ties, -5.2 [-15.0, +1.3] |
| SG_survival | 1366.7 | 17.55 | 14573 | 123 | 0.07 | ties, +3.2 [-11.1, +16.6] |
| SG_hybrid (LP on 96% of steps) | 1364.7 | 17.50 | 14615 | 124 | 0.08 | ties, +1.2 [-12.1, +11.6] |

### Gate decision (frozen before the test run)

No gate earns its place. On tune the ungated LP is never worse than `B1_value` on Rs lost, at either loading, and it costs
about 7% less in energy under the (assumed) time-of-day tariff. The loading gate (`SG_hybrid`: 7-day peak net demand >= 0.8 of
the transformer rating) never opens at the six replay sites, so it only gives up that saving; on the scaled feeder it opens
96% of the time and gains nothing. So the controller stays `SG_value_wear`, without the stored-energy value, and the case for
the LP is energy cost and transformer hours under a time-of-day tariff, not supply reliability. A flat tariff was not tested.
`SG_hybrid` stays in the test run as an ablation row, with its threshold unchanged.

Frozen: forecaster `rolling60_tod`; LP horizon, weights and terminal terms as in `SG_value_wear`; no stored-energy value;
gate threshold 0.8 over 7 days (ablation row only).
