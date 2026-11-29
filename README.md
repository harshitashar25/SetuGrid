# SetuGrid: runnable prototype

Yuva Yodha Energy Tech Hackathon 2026, Challenge 03 (grid reliability and renewable intermittency).
A synthetic-data simulation of a 160 kVA rural distribution transformer ("RN-1") with a shared battery, flexible
loads and a protected critical lane, plus a five-tab operator console. It now also runs as a **continuously running, persisted, real-time application** (below).

**All data is synthetic. Every result is simulated. Nothing here is validated on a real feeder.**

## Live application (always-on stack)

```
 telemetry (SIMULATOR) --> readings table + Redis stream readings:{dt}
                                   |
                         worker (consumer group)   Sense -> Forecast & Risk -> Decide -> Check -> Act -> Report
                                   |   reuses setugrid/ unchanged: forecaster, Gap-at-Risk, LP, LinDistFlow, ledger
                                   v
        PostgreSQL: dts, readings, forecasts, gap_at_risk, optimizer_decisions, battery_state, mv_ledger (hash-chained, append-only)
                                   |  + Redis pub/sub events:{dt}
                                   v
              FastAPI: REST history/bundles + WebSocket per DT + static console  <--  browser (JWT login)
```

### What is real and what is simulated (read this first)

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
  time; `python -m` regression runs show byte-identical batch results, and `live` decisions equal the batch controller's step for step.
* Demo auth uses three hard-coded accounts with plain-text demo passwords and a dev JWT secret by default. It is not production auth.

### Run it locally

Needs Python 3.10+ and Docker (for PostgreSQL and Redis).

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
docker compose up -d postgres redis                 # PostgreSQL on 127.0.0.1:5433, Redis on 6379
.venv/bin/python -m live.migrate_static             # schema + one-off load of results.json / evaluation / RN-1 year / M&V ledger
.venv/bin/python -m live.worker &                   # control-loop worker
.venv/bin/python -m live.telemetry &                # simulated DT meters for RN-1, RN-2, RN-3
.venv/bin/uvicorn live.api:app --port 8000          # API + WebSocket + console  ->  http://localhost:8000
```

Everything in containers instead (postgres, redis, migrate, telemetry, worker, api):

```bash
docker compose --profile app up --build             # console at http://localhost:8000 (API_PORT, POSTGRES_PORT, REDIS_PORT override)
```

### Demo accounts

| Username | Password | Role |
|---|---|---|
| `discom` | `discom-demo` | DISCOM operator: all DTs, can change the demo clock speed |
| `community` | `community-demo` | Community operator: RN-1 only (other DTs return 403) |
| `viewer` | `viewer-demo` | Public viewer: all DTs, read-only (also the "Open the public demo" button) |

Override with `PW_DISCOM`, `PW_COMMUNITY`, `PW_VIEWER`; set `JWT_SECRET` to a long random value in any deployment.

### Environment variables

`DATABASE_URL`, `REDIS_URL`, `JWT_SECRET`, `PW_*`, `TICK_SECONDS` (default 5), `OFFPEAK_TICK_SECONDS` (default 1), `PORT`, `ROLE` (launcher only).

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
`PW_COMMUNITY` when prompted -> Apply. Render creates the web service, a PostgreSQL and a Key Value (Redis) instance and wires `DATABASE_URL`/`REDIS_URL`.
Your URL is `https://setugrid-<id>.onrender.com`. Free web services sleep when idle (the simulated clocks pause and catch up from the database on wake)
and free databases may expire; use a paid instance for a demo that must run unattended.

*Railway*: New Project -> Deploy from GitHub repo (it builds the `Dockerfile`), add the PostgreSQL and Redis plugins, set variables
`DATABASE_URL=${{Postgres.DATABASE_URL}}`, `REDIS_URL=${{Redis.REDIS_URL}}`, `JWT_SECRET`, `PW_DISCOM`, `PW_COMMUNITY`, then Settings -> Networking -> Generate Domain.

*Fly.io (`fly.toml`)*: `fly launch --no-deploy --copy-config`, create Postgres and Redis (`fly redis create`), `fly secrets set DATABASE_URL=... REDIS_URL=... JWT_SECRET=... PW_DISCOM=... PW_COMMUNITY=...`, `fly deploy`.

After deploying, open `/api/health` (should list all three DTs with small `seconds_since_last_event`) and log in as `viewer`.

### Live layout

| Path | What it is |
|---|---|
| `live/schema.sql`, `db.py`, `migrate_static.py` | Step 1: PostgreSQL schema, one-off migration of the batch output |
| `live/telemetry.py` | Step 2: async simulated DT meters, demo clock, DB + Redis stream |
| `live/worker.py`, `common.py`, `ledger.py`, `bundle.py` | Step 3: control-loop worker, Postgres-backed hash-chained ledger, dashboard bundle assembly |
| `live/api.py`, `auth.py` | Steps 4 and 6: REST, WebSocket per DT, JWT roles |
| `dashboard/live.js` | Step 5: login, REST load, WebSocket updates, REST polling fallback, cached last-known state |
| `Dockerfile`, `docker-compose.yml`, `live/launcher.py`, `render.yaml`, `fly.toml` | Step 7: packaging and deployment |

The old `serve_dashboard.py` / double-click-`index.html` static snapshot no longer works: the console now reads from the API.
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
| `dashboard/` | Offline five-tab console (vanilla JS, inline SVG) |
| `out/` | Checkpoint plots, per-phase stats, evaluation output, M&V ledger |
| `results.json` | All headline numbers with units and run-set labels |
| `SUMMARY.md` | Honest write-up: what this does and does not show |

## Two run sets (never merged)

* **Set A, scenario-weighted main matrix:** S1 30%, S2 30%, S3 20%, S4 20%. Seeds 1000+. Used for the headline
  "-28% at 30 kWh" and "-60% at 90 kWh" comparisons against B0. The original "about -12% vs B2H" claim is withdrawn:
  SetuGrid is broadly comparable to B2H in this model (about +5% unserved energy at 90 kWh), not better.
* **Set B, pooled battery-size sweep:** the four scenarios at equal weight, 30/45/60/90/120 kWh. Seeds 5000+. Used for
  the economics tab and the battery slider.

The same configuration therefore reads slightly differently in the two sets. The dashboard labels which set each
number comes from.

## Baselines

* **B0, do nothing:** no battery dispatch, no flexibility, no critical-lane islanding.
* **B2H, static 70% reserve:** the same optimiser and the same battery, but a fixed 70% evening reserve instead of
  a Gap-at-Risk-sized one. This is the strongest simple alternative, so SetuGrid is also compared against it.

## Traceability

The batch results live in `dashboard/data.js` (loaded into PostgreSQL by `live.migrate_static`), which `setugrid/export.py` builds from `out/*.json` and `data/*.json`.
Tags on every number: **SIM** simulated output, **ASM** assumption, **SYN** synthetic input, **SPEC** design
specification, **TGT** target from the brief (not a measurement).
