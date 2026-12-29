# SetuGrid: runnable prototype

Yuva Yodha Energy Tech Hackathon 2026, Challenge 03 (grid reliability and renewable intermittency).
A synthetic-data simulation of a 160 kVA rural distribution transformer ("RN-1") with a shared battery, flexible
loads and a protected critical lane, plus a public website and an operator console. It now also runs as a **continuously running, persisted, real-time application** (below).

**Two kinds of evidence, never mixed.** The live feed and scenarios S1-S4 are synthetic, except LIVE-1 (below). The replay on the website's *Evidence* page uses **measured** Indian
supply interruptions (Prayas ESMI) and satellite-based weather estimates for the same days (NASA POWER) against a **modelled** neighbourhood. No hardware has been tested on a real feeder.

![SetuGrid architecture: data, electricity and money flows](dashboard/assets/architecture.svg)

## Real-outage replay

```bash
python -m setugrid.replay --blocks 1 --out /tmp/quick.json   # quick check, about 1 minute
python -m setugrid.replay                                    # full run, 378 site-days, several minutes -> out/replay.json
python -m setugrid.stress                                    # battery sizes, wrong history, demand, battery life, carbon -> out/stress.json
python -m setugrid.island                                    # inputs for the website's outage simulator -> out/island_inputs.json
python -m setugrid.validate_ac                               # power flow against a full AC solver (pip install pandapower)
python -m setugrid.fetch_real                                # optional: re-download the data, about 1 minute
```

### How the controller decides, and why

* **Grid on:** a linear programme charges the battery and holds a reserve. Battery wear is priced at what the battery costs per kWh it can ever move
  (`economics.wear_rs_per_kwh`). An earlier version priced it more than eight times too low and cycled the battery about twice as hard for no gain.
* **Grid off:** `control.value_island_action` gives each kWh to the use worth most, after weighting later uses by the chance that the cut is still on. That
  chance comes from past cuts at the same site (`control.outage_survival`). It is a short deterministic rule, not a trained model.
* **If either fails:** fixed rules, then a safe default that supplies only the priority lane.

The rationing rule, the outage model and the controller settings were chosen on days 22-28 of each month, frozen, and then run once on the published test
weeks (days 8-14). The need for this came from earlier results on those test weeks, so they were not entirely unseen when the work began. Days 15-21 had not
been used for anything and are a confirmation set.

```bash
python -m setugrid.replay --split tune               # days 22-28: where every choice is made  -> out/tune/
python -m setugrid.replay --split extra              # days 15-21: confirmation                -> out/replay_extra.json
python -m setugrid.replay --split test --load-scale 1.4   # SYNTHETIC busier feeder            -> out/replay_load1.4.json
```

`dashboard/assets/island.js` is a port of the same rules for the browser. `tests/test_island_sim.py` runs both on 120 random cuts and fails if they differ.

Data in `data/real/`: supply voltage from Prayas (Energy Group), Electricity Supply Monitoring Initiative, https://watchyourpower.org
(full archive https://doi.org/10.7910/DVN/CLLZZM), free for non-commercial, academic and research use with acknowledgement; Prayas asks to be told at
esmi@prayaspune.org. Weather from the NASA Langley Research Center POWER project.

## Live application (always-on stack)

```
 telemetry (SIMULATOR) --> readings table + Redis stream readings:{dt}
                                   |
                         worker (consumer group)   Sense -> Forecast & Risk -> Decide -> Check -> Act -> Report
                                   |   reuses setugrid/ unchanged: forecaster, Gap-at-Risk, LP, LinDistFlow, ledger
                                   v
        PostgreSQL: dts, readings, forecasts, gap_at_risk, optimizer_decisions, battery_state, mv_ledger + share_* simulation records
                                   |  + Redis pub/sub events:{dt}
                                   v
              FastAPI: REST history/bundles + WebSocket per DT + static console  <--  browser (JWT login)
```

### What is real and what is simulated (read this first)

* **LIVE-1 runs on the real clock with live weather** (`live/live_feed.py`): sunshine and temperature at Saharsa from the
  [Open-Meteo](https://open-meteo.com) API every 15 minutes (weather-model estimates, CC BY 4.0, free for non-commercial use, no key). Cuts are the ones
  recorded there on the same date in 2017-18, because no public live feed exists for one transformer. Demand, solar output and battery are modelled.
  If the API cannot be reached, the day's stored forecast is used and the console says so. `LIVE_WEATHER=0` turns it off. If the controller code
  changes during a day, LIVE-1 may pause until midnight, because the ledger refuses a day that no longer matches.
* **The DT-meter feed is a simulator** (`live/telemetry.py`) standing in for the meters / edge gateways of the pilot phase. It
  replays a deterministic synthetic feeder on a demo clock (one 15-minute step per 5 s in the evening window, 1 s otherwise).
  Nothing in this repository talks to real hardware or to any DISCOM system, and the console says so on every screen.
* **The DISCOM curtailment announcements are simulated too.** A real deployment needs a data agreement with the DISCOM for the signal.
* **The load split** (critical / essential / comfort / flexible) in `readings` is simulator ground truth. A real DT meter reports total
  kW only; the split needs lane-level metering or load disaggregation.
* **The Act step is simulated** inside the worker (battery state of charge, island dispatch). There is no actuator: a real deployment
  needs an ATS / islanding switch, battery PCS, and a safe command channel with protections that are outside this repo.
* The simulation science (feeder model, forecaster, Gap-at-Risk, LP, power-flow check, scenarios, baselines, economics) is the batch
  prototype's code, reused as is. `setugrid/sim.py` was refactored into a generator (`simulate_iter`) so the same loop can be driven one step at a
  time; `python -m` regression runs show byte-identical batch results, and with `ISLAND_PV=0` `live` decisions equal the batch controller's step for step.
* **Solar during a cut** is on in the live feed (simulated, `ISLAND_PV=1` by default): up to 9.4 kW of rooftop solar with a 30 kWh battery, scaled
  with battery size. Scenarios S1-S4 and the batch figures do not use it. An epoch already under way when the setting changes keeps its old setting.
* Demo auth uses three hard-coded accounts with plain-text demo passwords and a dev JWT secret by default. It is not production auth.

### Run it locally

Needs Python 3.10+ and Docker (for PostgreSQL and Redis).

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
docker compose up -d postgres redis                 # PostgreSQL on 127.0.0.1:5433, Redis on 6379
.venv/bin/python -m live.migrate_static             # schema + one-off load of results.json / evaluation / RN-1 year / M&V ledger
.venv/bin/python -m live.worker &                   # control-loop worker
.venv/bin/python -m live.telemetry &                # LIVE-1 (live weather) and simulated DT meters for RN-1, RN-2, RN-3
.venv/bin/uvicorn live.api:app --port 8000          # API + WebSocket + console  ->  http://localhost:8000
```

Everything in containers instead (postgres, redis, migrate, telemetry, worker, api):

```bash
docker compose --profile app up --build             # website at http://localhost:8000, console at /console/ (API_PORT, POSTGRES_PORT, REDIS_PORT override)
```

### Demo accounts

| Username | Password | Role |
|---|---|---|
| `discom` | `discom-demo` | DISCOM operator: all DTs, can change the demo clock speed |
| `community` | `community-demo` | Community operator: RN-1 only (other DTs return 403) |
| `viewer` | `viewer-demo` | Public viewer: all DTs, read-only (also the "Open the public demo" button) |

Override with `PW_DISCOM`, `PW_COMMUNITY`, `PW_VIEWER`. `live.migrate_static` stores only a scrypt hash of each in the `users` table, so run it again after changing one.

### Security settings

| Variable | Default | Meaning |
|---|---|---|
| `ENV` | `dev` | `prod` refuses to start unless `JWT_SECRET` is at least 32 bytes and not the development value, and `PW_DISCOM` and `PW_COMMUNITY` are set to something other than the demo passwords. `render.yaml` and `fly.toml` set it. |
| `JWT_SECRET` | `dev-only-change-me` | Signs sign-in tokens. |
| `TRUSTED_PROXY` | `127.0.0.1` | Addresses (comma separated) whose `X-Forwarded-For` the launcher believes. Behind a hosting proxy that is not listed, everyone shares the proxy's address, so eight wrong passwords for an account lock that account for everyone for 5 minutes. |
| `ACTUATOR_KEY` | random per process | Signs actuator commands (`ACTUATOR=modbus`). With `ENV=prod` it must be at least 32 bytes and differ from `JWT_SECRET`. |

* Sign-in: 8 attempts per account and address in 300 s, counted in Redis (in memory, with a warning, if Redis is down).
* `audit_log` (user, role, action, SHA-256 of the request, time) records clock changes, settlements, utility events and actuator overrides; the database refuses updates and deletes. A database owner can still drop the trigger.
* Actuator commands are HMAC signed, and the adapter rejects bad, stale or repeated ones. **The protection ends at the adapter**: Modbus carries no signature, so the device's port must be on an isolated network.
* Responses carry `X-Content-Type-Options`, `Referrer-Policy` and a `Content-Security-Policy` (own files only; inline style attributes allowed; `/docs` and `/redoc` are exempt).

### SetuShare simulation

The console's **Sharing** and **Household** views read persisted data from PostgreSQL; every household ID and household-level usage value is deterministic synthetic data apportioned from aggregate simulator tiers. These records are not household meters, real identities, or payments. The viewer can inspect data but only an authorized community/DISCOM operator can submit a settlement.

The current versioned demo assumptions are deliberately visible in the API and UI:

* The daily entitlement budget is 75% of forecast q50 feeder energy (`sum(q50 kW × slot hours)`); each synthetic household receives a 1.0 kWh essential floor first. Essential top-ups and comfort allowances use a seeded fuzzy need score; comfort is distributed only from the remaining budget.
* Under-used comfort allowance is disaggregated from simulator readings, recorded separately from physical supply, and routed up to the following day’s p80 forecast gap. The accounting record explicitly reports zero added physical supply.
* `λ(t)` is the shortfall price in Rs/kWh: what one more kWh would have saved in that interval (the value of the most important demand left unmet), and 0 when nothing was unmet. A settlement uses only valid, authoritative optimizer intervals in the target-day 17:30–23:30 window; missing/fallback prices are unpriced.
* Evidence multipliers are E0=0.5, E1=0.8, E2=1.0. The value proxy uses the existing comfort VOLL; the payout guard is `credits ≤ 0.50 × Value`, with a Rs 50 per-household/per-period cap. Holdouts are deterministically seeded at 10%; claims above 110% of persisted routed energy are flagged and accepted energy remains capped at the persisted amount.
* Hardship is a protective flag for average essential use below 80% of the essential floor over at least three observed days in a seven-day window; it is not treated as misconduct. The hybrid allocation reserves a 40% need-weighted Nash floor and distributes the remaining pool by exact Shapley values. Current coalition values are additive routed comfort value (cross-archetype synergies are not modeled). VNM allocates simulated community PV/battery value pro-rata by synthetic entitlement kWh, using valid λ intervals only; it is not real meter netting.

Read a target day’s records with `GET /api/dts/{dt_id}/entitlements?target_day=YYYY-MM-DD`. Settle a completed source day with `POST /api/dts/{dt_id}/share/settle`, for example:

```json
{
  "settlement_period": "2026-06-16",
  "idempotency_key": "demo-RN1-2026-06-16",
  "evidence": [
    {"household_id": "hh-pseudonymous-id", "evidence_tier": "E1"}
  ]
}
```

The same key and payload return the original result; a second key cannot settle the same DT/day, and changing a payload under an existing key is rejected. The journal is separate from the M&V ledger and blocks update/delete/truncate. The dashboard’s operator button uses the default E0 tier; no payment rail is connected.

Run the focused deterministic domain/access tests with:

```bash
python -m unittest discover -s tests
```

With the Compose stack running, the optional PostgreSQL/API test can be run in a disposable API container; its test fixture is transactionally rolled back:

```powershell
$tests = (Get-Location).Path + '\tests'
docker compose --profile app run --rm --build --no-deps --volume "${tests}:/app/tests:ro" -e SETUSHARE_DB_TESTS=1 api python -m unittest discover -s tests -p test_share_api_postgres.py
```

### Environment variables

`DATABASE_URL`, `REDIS_URL`, `JWT_SECRET`, `PW_*`, `ISLAND_PV` (default 1), `TICK_SECONDS` (default 5), `OFFPEAK_TICK_SECONDS` (default 1), `PORT`, `ROLE` (launcher only), `AUTO_SETTLE` (default 0; `1` makes the worker settle each demo neighbourhood's day by itself once the day its energy was routed into has ended, with no evidence attached).

`ACTUATOR` (default `sim`), `MODBUS_HOST` (127.0.0.1), `MODBUS_PORT` (5020), `MODBUS_DT` (RN-1): see "Battery equipment" below.

`live.migrate_static` also creates one settled **simulated example day** per demo neighbourhood by running the real allowance, routing, pricing and settlement functions on a simulated day with an evening cut. It is stored with `source='synthetic_seed'`, badged in the console and left out of live credit balances. Running the migration again adds nothing.

### Battery equipment (Modbus, optional)

By default the battery lives inside the simulator. `ACTUATOR=modbus` makes the worker drive one feeder's installed battery over Modbus TCP
using SunSpec models 704, 802 and 803, with register offsets read from the official model definitions in `pysunspec2`. It has only been
run against the included mock inverter, **not against any real equipment**.

```bash
pip install -r requirements-modbus.txt
python -m live.adapters.mock_inverter --port 5020 --kwh 30 --follow RN-1 &
ACTUATOR=modbus python -m live.worker
```

* Sign: battery kW is **+ discharging, - charging**. SunSpec does not define a direction for `WSet`; check a device's manual first.
* Island mode is **not** standard SunSpec: it uses a vendor block at register 50000 (command) and 50001 (transfer switch open), which a real device will replace with its own.
* A command is clipped to the power rating, temperature derating, state-of-charge window and (grid connected) ramp limit; a malformed or stale one is rejected; every write is read back; a revert timer is set.
* If the device cannot be read or reports an alarm, that step takes the safe-default rung. What was read and applied is stored in `step_inputs`, so a restarted worker replays the same day.
* The M&V ledger records the controller's command. Where the device applied something else, `step_inputs.applied_kw` has it.

### Utility events (OpenADR-style, not OpenADR compliant)

`POST /api/dts/{dt_id}/events` (DISCOM operator only) with `event_id`, `start` (simulated clock, with time zone), `duration_min` and exactly one of
`load_limit_kw` or `shed_lanes`. A repeated `event_id` is ignored. Events apply step by step while the grid is up; the optimiser does not plan ahead for them, and the priority lane is never shed.

### Useful checks

```bash
curl -s localhost:8000/api/health                                        # simulator notice, clock speed, last event age per DT
docker compose exec postgres psql -U setugrid -d setugrid -c "select dt_id, count(*), max(ts) from readings group by 1"
TOKEN=$(curl -s -XPOST localhost:8000/api/auth/login -H 'content-type: application/json' -d '{"username":"viewer","password":"viewer-demo"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
curl -s -H "authorization: Bearer $TOKEN" "localhost:8000/api/dts/RN-1/ledger/verify?size=30"   # replays the hash chain from the database
```

### Deploy to a public URL

The app is one image (`Dockerfile`). `ROLE=all` (default) runs migrate, worker, telemetry and API supervised in one container, so a host
only needs that container plus a PostgreSQL and a Redis. The services still communicate only through PostgreSQL and Redis.
**I have not deployed it for you: that needs your account, and nothing here fabricates a URL.**

*Render (blueprint in `render.yaml`)*: push the repo to GitHub, Render dashboard -> New -> Blueprint -> pick the repo -> set `PW_DISCOM` and
`PW_COMMUNITY` when prompted (not the demo values, or the service refuses to start) -> Apply. Render creates the web service, a PostgreSQL and a Key Value (Redis) instance and wires `DATABASE_URL`/`REDIS_URL`.
Your URL is `https://setugrid-<id>.onrender.com`. Free web services sleep when idle (the simulated clocks pause and catch up from the database on wake)
and free databases may expire; use a paid instance for a demo that must run unattended.

*Railway*: New Project -> Deploy from GitHub repo (it builds the `Dockerfile`), add the PostgreSQL and Redis plugins, set variables
`ENV=prod`, `DATABASE_URL=${{Postgres.DATABASE_URL}}`, `REDIS_URL=${{Redis.REDIS_URL}}`, `JWT_SECRET`, `PW_DISCOM`, `PW_COMMUNITY`, then Settings -> Networking -> Generate Domain.

*Fly.io (`fly.toml`)*: `fly launch --no-deploy --copy-config`, create Postgres and Redis (`fly redis create`), `fly secrets set DATABASE_URL=... REDIS_URL=... JWT_SECRET=... PW_DISCOM=... PW_COMMUNITY=...`, `fly deploy`.

After deploying, open `/api/health` (should list all three DTs with small `seconds_since_last_event`) and log in as `viewer`.

### Live layout

| Path | What it is |
|---|---|
| `live/schema.sql`, `db.py`, `migrate_static.py`, `setushare.py` | PostgreSQL schema, synthetic SetuShare domain, one-off migration of the batch output |
| `live/live_feed.py` | LIVE-1: live weather, recorded cuts, modelled demand |
| `live/telemetry.py` | Step 2: async simulated DT meters, demo clock, DB + Redis stream |
| `live/worker.py`, `common.py`, `ledger.py`, `bundle.py` | Step 3: control-loop worker, Postgres-backed hash-chained ledger, dashboard bundle assembly |
| `live/api.py`, `auth.py` | REST, WebSocket per DT, JWT roles, DT-scoped SetuShare read/settlement routes |
| `setugrid/island.py`, `setugrid/stress.py` | One cut step by step (reference for the outage simulator), and the sizing and stress study |
| `dashboard/console/` | Operator console: Operations, Day replay, Transformer, Household and Sharing views; sign-in, WebSocket updates with a REST polling fallback |
| `Dockerfile`, `docker-compose.yml`, `live/launcher.py`, `render.yaml`, `fly.toml` | Step 7: packaging and deployment |

## Website

The public site is plain HTML, CSS and JavaScript, served by the API at `/`. Its pages are generated from the templates in `website/pages/`,
and every figure is filled in from `out/` and `results.json`.

```bash
python -m website.build          # rewrites dashboard/**/index.html, 404.html, assets/scene.svg, icon.svg and results.json
python serve_dashboard.py        # serves the site without the live service; the console then says the service is offline
```

| Path | What it is |
|---|---|
| `website/build.py`, `scene.py`, `pages/` | Page generator, illustration and page templates. Edit these, not the generated files |
| `dashboard/assets/` | Shared styles, scripts, illustrations and console screenshots |
| `dashboard/index.html`, `problem/`, `solution/`, `how-it-works/`, `capabilities/`, `impact/`, `evidence/`, `costs/`, `platform/`, `about/` | Generated pages |
| `dashboard/console/` | The live console, kept separate from the public pages |

`tests/test_website.py` fails if a page is out of date, a link is broken or a headline figure no longer matches its result file.

`python3 run_all.py` still regenerates the batch results, which `live.migrate_static` loads.

---

## Batch prototype

### Run the batch simulation
Regenerate every result (data, forecaster, control loop, scenarios, economics, `results.json`, dashboard data):

```bash
python3 run_all.py
```

Use `python3 run_all.py --quick` for a 3-run version (a few minutes) instead of the full 20 paired runs per
scenario per configuration (about 15-20 minutes).

Requirements: Python 3.9+, `numpy`, `scipy` (HiGHS LP), `matplotlib`. Everything is seeded and reproducible.

## Layout

| Path | What it is |
|---|---|
| `setugrid/config.py` | Feeder, critical nodes, battery spec, scenarios S1-S4, value of lost load |
| `setugrid/datagen.py`, `phase1.py` | Year of 15-minute synthetic solar and load traces (Phase 1) |
| `setugrid/forecast.py`, `phase2.py` | Day-ahead forecaster (q10/q50/q80/q90), empirical outage model, Gap-at-Risk (Phase 2) |
| `setugrid/optimizer.py`, `network.py`, `control.py`, `sim.py`, `demo.py`, `phase3.py` | 18-hour LP re-solved every 15 minutes, LinDistFlow check, fallback ladder, battery protection, append-only ledger (Phase 3) |
| `setugrid/evaluate.py` | Scenarios S1-S4, baselines B0 and B2H, 20 paired runs, 90% CIs (Phase 4) |
| `setugrid/economics.py` | Battery sweep, cost model, benefit-cost ratio, funding stack (Phase 5) |
| `setugrid/export.py` | Writes `results.json` and `dashboard/data.js` |
| `website/`, `dashboard/` | Public website and operator console (vanilla JS, inline SVG) |
| `out/` | Checkpoint plots, per-phase stats, evaluation output, M&V ledger |
| `results.json` | All headline numbers with units and run-set labels |
| `SUMMARY.md` | Honest write-up: what this does and does not show |

## Two run sets (never merged)

* **Set A, scenario-weighted main matrix:** S1 30%, S2 30%, S3 20%, S4 20%. Seeds 1000+. Used for the headline
  "-28% at 30 kWh" and "-60% at 90 kWh" comparisons against B0. The original "about -12% vs B2H" claim is withdrawn:
  SetuGrid is broadly comparable to B2H in this model (about +5% unserved energy at 90 kWh), not better.
* **Set B, pooled battery-size sweep:** the four scenarios at equal weight, 30/45/60/90/120 kWh. Seeds 5000+. Used for
  the battery-size figures on the costs page and in the console.

The same configuration therefore reads slightly differently in the two sets. `results.json` labels which set each
number comes from.

## Baselines

* **B0, do nothing:** no battery dispatch, no flexibility, no critical-lane islanding.
* **B2H, static 70% reserve:** the same optimiser and the same battery, but a fixed 70% evening reserve instead of
  a Gap-at-Risk-sized one. This is the strongest simple alternative, so SetuGrid is also compared against it.

## Traceability

The batch results live in `dashboard/data.js` (loaded into PostgreSQL by `live.migrate_static`), which `setugrid/export.py` builds from `out/*.json` and `data/*.json`.
Tags on every number: **SIM** simulated output, **ASM** assumption, **SYN** synthetic input, **SPEC** design
specification, **TGT** target from the brief (not a measurement).
