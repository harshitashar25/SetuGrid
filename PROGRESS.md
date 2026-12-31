# Part A progress

Branch `feature/part-a`, cut from `feature/real-outage-replay` (85a2a7a). Not pushed.

## Status

| Phase | State |
|---|---|
| 0 Read and baseline | done |
| 1 Quick bugs | done |
| 2 Risk forecast | done (tune choice, confirmed in the single test run) |
| 3 Controller vs rules | done |
| 4 Carbon and battery life | done (card checked in a browser) |
| 5 SetuShare credits | done |
| 6 Modbus adapter and events | done against the mock only |
| 7 Security | done |
| 8 Final verification | done |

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

## Phase 3 result: the single test run (days 8-14, from commit 6b253cf)

`out/replay.json`, 378 site-days. Per site-day; difference from `B1_value` in Rs lost, paired by site-week, 95% bootstrap by site.
Earlier results on these weeks motivated this work, so the test set is not fully untouched.

| Config | Rs lost | essential kWh | total kWh unserved | energy Rs | wear Rs | LP ms | vs B1_value |
|---|---|---|---|---|---|---|---|
| B0 | 2661.9 | 26.28 | 58.93 | 10815 | 0 | | |
| B1_rules | 1250.3 | 16.01 | 41.70 | 10986 | 121 | | loses, +370 [+98, +818] |
| B1_value | 880.1 | 10.94 | 32.61 | 11002 | 131 | | reference |
| SG_value_wear | 878.2 | 10.89 | 32.56 | 10191 | 132 | 10.3 | **ties**, -2.0 [-8.7, +2.7] |
| SG_survival | 897.1 | 11.11 | 32.97 | 10181 | 128 | 13.1 | loses, +17.0 [+3.4, +30.6] |
| SG_hybrid | 880.1 | 10.94 | 32.61 | 11002 | 131 | | identical (gate never opened) |

Days 15-21 (`out/replay_extra.json`): SG_value_wear beats B1_value, -6.4 [-13.6, -0.6]. Synthetic 1.4x demand on test weeks
(`out/replay_load1.4.json`): beats, -16.5 [-28.9, -5.8], essential kWh -0.15. On the tune weeks of the same synthetic case it tied,
so the busier-feeder advantage is real on this run but about 1% and not seen on every set. hrs_above_80 there: 0.47 -> 0.10.

The energy saving (about 7%) is from moving flexible pump load to cheaper hours. The battery never discharges with the grid up.
Perfect-foresight headroom over B1_value on test: 15% (Saharsa) to 34% (Udaipur).

Forecast calibration on test (p50/p80/p90 coverage): rolling60_tod 59.0/80.2/89.7%, mean pinball 17.87; old RiskModel
55.0/85.4/92.3%, 18.73; 60-day kWh history 56.1/79.6/88.4%, 17.65. Better than RiskModel except at p50 coverage, still not
better than the plain history.

Against the published figures: SG_value_wear total unserved 32.91 -> 32.56 kWh, critical minutes 11.16 -> 10.08, Rs lost
891.0 -> 878.2; B1_value 890.45 -> 880.1; B1_cautious unchanged at 928.1. The "holds back more" setting's critical-minute gain
over the rules fell from 7.4% (clear) to 7.0% (not clear: 90% range -13.7 to +2.1); website wording and its test changed.

## Phase 4: battery life and emissions (`out/stress.json`)

* Life = min(10, LFP cycles x 0.8 x 30 kWh / (usable-window cycles a year x 25.5 kWh)), cycles 3,000-4,000 [ASM]. The task's
  2.7-3.6 years treats usable-window cycles as nameplate cycles; matching units gives 3.1-4.2 at Saharsa. Only Saharsa is
  under 10 years. Its 30 kWh BCR goes 6.0 -> 3.8 (3,000) / 4.4 (4,000).
* No double counting: the yearly cost annualises the battery once; `wear_rs_per_kwh` (6,000 cycles, unchanged) is used only in
  control and replay reporting, never added to the BCR cost.
* Grid factor 0.675 kg/kWh, CEA User Guide v22.0 (August 2026), FY 2025-26, read from the official PDF. v22 has no small-DG
  default, so diesel 0.70 is now tagged [ASM].
* Emissions are for the LP controller. Net 0.17 (Agra) to 6.93 t/yr (Saharsa); the old figures were 0.11 to 6.00 (rule
  charging, older factors). Grid-charged energy used in cuts is slightly negative against diesel. Solar-hours-to-evening shift is
  zero because the battery discharges only in cuts.
* Battery Waste rules text read: 2022 rules, 2023, March and June 2024, 2025 amendments. The 3 December 2024 amendment
  (S.O. 5210(E)) is only known from a reference in the 2025 text.

## Phase 5: SetuShare credits

- Settlement moved to `live/settlement.py` and the sharing writes to `live/sharing.py`, so the API, the worker and the seed use the same functions.
- Example day (source 2026-05-01, settled, `source='synthetic_seed'`), fresh database: RN-1 Rs 42.31, RN-2 Rs 92.65, RN-3 Rs 108.02. A second migration added nothing. LIVE-1 has no example; the console shows a neighbour's, labelled.
- `AUTO_SETTLE=1` checked on a local run at 50x: live days settled once each after their target day ended. Many settled at Rs 0 (lambda 0: no shortfall in the target evening). The last day of a simulator epoch has no following day to route into and is stored as unpriced.
- Automatic settlement attaches no evidence, and a day can be settled only once, so evidence cannot be added to it afterwards.
- The console opens the example until a neighbourhood has earned credits.
- Seen, not changed: after a fast-clock run the console redraws many times a second while the worker catches up.

## Phase 6: Modbus adapter and events

- The prompt says to move the worker's battery simulation into `sim.py`; the worker had none. It lives in the controller loop (`setugrid/sim.py`), which the batch runs share, so only the charge arithmetic was factored out (`next_soc`) and `live/adapters/sim.py` uses it.
- Default path unchanged: 144 worker steps on a fresh database gave identical `battery_state` and ledger digests before and after.
- `tests/test_modbus_adapter.py` over real TCP: accept, clip, reject, island interlock, timeout, dropped link and recovery, revert timer, a full worker day with a four-step link loss (safe rung, then recovery; zero breaches recorded by the mock), and a replay that matches the ledger.
- Derate thresholds (45 C half power, 55 C none) and the ramp default (the rating, per step) are assumptions.
- Not verified on any real inverter. Command signing is added in Phase 7 and ends at the adapter.

## Phase 7: security

- Passwords: scrypt hashes in `users`; `DEMO_USERS` removed. The viewer password stays public on purpose (demo button).
- `ENV=prod` checks; set in `render.yaml` and `fly.toml`. `docker-compose.yml` is the local demo and leaves it unset.
- The launcher used to trust `X-Forwarded-For` from anyone (`--forwarded-allow-ips "*"`); now only from `TRUSTED_PROXY`. **Decision needed:** the right value for Render/Fly is not known to us and was not guessed; until set, the sign-in limit is per account across all visitors behind the proxy.
- Audit log, signed commands, headers. Inventory before writing the policy: no inline scripts (one `onsubmit` attribute on the simulator page, moved into its script), inline `style` attributes on most pages and in console templates, `data:` icons, no external resources.
- Checked in the browser: console sign-in, live clocks, five screens and the website pages with no policy violations; API, worker and telemetry logs hold no `Authorization`, `Bearer`, token or `Sec-WebSocket-Protocol` text at the default log level.
- Seen, not changed: closing a console tab logs a harmless "Task exception was never retrieved (WebSocketDisconnect)" in the API.

## Phase 8: final verification (clean checkout of this branch, fresh database)

- `python -m unittest discover -s tests`: 132 tests, OK (10 skipped without the database). With `SETUSHARE_DB_TESTS=1`: OK (1 skipped).
- `python -m setugrid.stress` and `python -m website.build`: completed; no tracked file changed.
- The test split was not rerun.
- Full stack (worker, telemetry, API as local processes): `/api/health` `ok`, five console screens and the two linked website pages, no policy violations, no worker errors.
- Not run: `docker compose --profile app` or an image build, any real Modbus device, a hosted deployment.

