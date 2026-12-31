-- SetuGrid live schema. Every time-series table is keyed by dt_id. All data is simulated, except the live
-- weather in live_days and readings.live and the recorded cuts used with it (see live/live_feed.py).
CREATE TABLE IF NOT EXISTS dts (
    dt_id        text PRIMARY KEY,
    name         text NOT NULL,
    kva          real NOT NULL,
    n_households int  NOT NULL,
    n_shops      int  NOT NULL,
    pv_kwp       real NOT NULL,
    scenario     text NOT NULL,
    battery_kwh  int  NOT NULL,              -- the "installed" (operating) shared battery; other sizes run as shadow configs
    blurb        text,
    feeder       jsonb NOT NULL,
    config       jsonb NOT NULL DEFAULT '{}',-- seed, start_slot, forced event, ...
    is_simulated boolean NOT NULL DEFAULT true
);

-- DT-meter readings. source = 'simulator' (live), 'batch_phase1' (migrated year), 'batch_demo' (migrated demo day).
CREATE TABLE IF NOT EXISTS readings (
    dt_id       text NOT NULL REFERENCES dts(dt_id),
    ts          timestamptz NOT NULL,
    load_kw     real NOT NULL,
    solar_kw    real NOT NULL,
    voltage_pu  real,
    grid_up     boolean NOT NULL DEFAULT true,
    components  jsonb,                        -- crit/ess/comf/flex split (simulator ground truth; a real meter would not give this)
    epoch       int NOT NULL DEFAULT 0,
    day_idx     int,
    slot        int,
    source      text NOT NULL DEFAULT 'simulator',
    PRIMARY KEY (dt_id, ts)
);
-- Live-weather neighbourhood only: the weather behind the reading, where it came from, and the exact values the controller used.
ALTER TABLE readings ADD COLUMN IF NOT EXISTS live jsonb;
CREATE TABLE IF NOT EXISTS live_days (
    dt_id    text NOT NULL REFERENCES dts(dt_id),
    epoch    int NOT NULL,
    origin   timestamptz NOT NULL,
    weather  jsonb NOT NULL,                  -- past days and the day's forecast as known when first fetched
    source   text NOT NULL,
    PRIMARY KEY (dt_id, epoch)
);
CREATE INDEX IF NOT EXISTS readings_epoch_idx ON readings (dt_id, epoch, ts);

-- SetuShare's household records and entitlements are deterministic synthetic demo data, never real meters or identities.
CREATE TABLE IF NOT EXISTS share_households (
    dt_id             text NOT NULL REFERENCES dts(dt_id),
    household_id      text NOT NULL,
    archetype         text NOT NULL,
    cohort            text NOT NULL,
    need_score        real NOT NULL CHECK (need_score >= 0 AND need_score <= 1),
    need_weight       real NOT NULL CHECK (need_weight > 0),
    profile_seed      bigint NOT NULL,
    holdout           boolean NOT NULL DEFAULT false,
    is_synthetic      boolean NOT NULL DEFAULT true CHECK (is_synthetic),
    PRIMARY KEY (dt_id, household_id)
);

CREATE TABLE IF NOT EXISTS share_entitlement_days (
    dt_id                     text NOT NULL REFERENCES dts(dt_id),
    target_day                date NOT NULL,
    household_count           int NOT NULL CHECK (household_count >= 0),
    available_budget_kwh      real NOT NULL CHECK (available_budget_kwh >= 0),
    eligible_forecast_gap_kwh real NOT NULL DEFAULT 0 CHECK (eligible_forecast_gap_kwh >= 0),
    routed_released_kwh       real NOT NULL DEFAULT 0 CHECK (routed_released_kwh >= 0),
    essential_allocated_kwh   real NOT NULL CHECK (essential_allocated_kwh >= 0),
    comfort_allocated_kwh     real NOT NULL CHECK (comfort_allocated_kwh >= 0),
    unallocated_budget_kwh    real NOT NULL CHECK (unallocated_budget_kwh >= 0),
    assumptions               jsonb NOT NULL,
    calculation_version       text NOT NULL,
    is_synthetic              boolean NOT NULL DEFAULT true CHECK (is_synthetic),
    CHECK (essential_allocated_kwh + comfort_allocated_kwh <= available_budget_kwh + 0.001),
    CHECK (routed_released_kwh <= eligible_forecast_gap_kwh + 0.001),
    PRIMARY KEY (dt_id, target_day)
);

CREATE TABLE IF NOT EXISTS share_entitlements (
    dt_id                     text NOT NULL,
    target_day                date NOT NULL,
    household_id              text NOT NULL,
    essential_floor_kwh       real NOT NULL CHECK (essential_floor_kwh >= 0),
    essential_kwh             real NOT NULL CHECK (essential_kwh >= essential_floor_kwh),
    comfort_kwh               real NOT NULL CHECK (comfort_kwh >= 0),
    calculation_version       text NOT NULL,
    is_synthetic              boolean NOT NULL DEFAULT true CHECK (is_synthetic),
    PRIMARY KEY (dt_id, target_day, household_id),
    FOREIGN KEY (dt_id, household_id) REFERENCES share_households(dt_id, household_id),
    FOREIGN KEY (dt_id, target_day) REFERENCES share_entitlement_days(dt_id, target_day)
);
CREATE INDEX IF NOT EXISTS share_entitlements_day_idx ON share_entitlements (dt_id, target_day, household_id);

ALTER TABLE share_entitlement_days ADD COLUMN IF NOT EXISTS eligible_forecast_gap_kwh real NOT NULL DEFAULT 0;
ALTER TABLE share_entitlement_days ADD COLUMN IF NOT EXISTS routed_released_kwh real NOT NULL DEFAULT 0;
ALTER TABLE share_households ADD COLUMN IF NOT EXISTS holdout boolean NOT NULL DEFAULT false;

CREATE TABLE IF NOT EXISTS share_usage (
    dt_id             text NOT NULL,
    ts                timestamptz NOT NULL,
    target_day        date NOT NULL,
    household_id      text NOT NULL,
    essential_kwh     real NOT NULL CHECK (essential_kwh >= 0),
    comfort_kwh       real NOT NULL CHECK (comfort_kwh >= 0),
    flex_kwh          real NOT NULL CHECK (flex_kwh >= 0),
    is_synthetic      boolean NOT NULL DEFAULT true CHECK (is_synthetic),
    PRIMARY KEY (dt_id, ts, household_id),
    FOREIGN KEY (dt_id, household_id) REFERENCES share_households(dt_id, household_id),
    FOREIGN KEY (dt_id, target_day, household_id) REFERENCES share_entitlements(dt_id, target_day, household_id)
);
ALTER TABLE share_usage ADD COLUMN IF NOT EXISTS target_day date;
UPDATE share_usage SET target_day = (ts AT TIME ZONE 'Asia/Kolkata')::date WHERE target_day IS NULL;
ALTER TABLE share_usage ALTER COLUMN target_day SET NOT NULL;
CREATE INDEX IF NOT EXISTS share_usage_day_idx ON share_usage (dt_id, ts, household_id);

CREATE TABLE IF NOT EXISTS share_release_days (
    dt_id                       text NOT NULL REFERENCES dts(dt_id),
    source_day                  date NOT NULL,
    target_day                  date,
    eligible_gap_kwh            real NOT NULL CHECK (eligible_gap_kwh >= 0),
    released_kwh                real NOT NULL CHECK (released_kwh >= 0),
    routed_kwh                  real NOT NULL CHECK (routed_kwh >= 0),
    unrouted_kwh                real NOT NULL CHECK (unrouted_kwh >= 0),
    physical_supply_added_kwh   real NOT NULL DEFAULT 0 CHECK (physical_supply_added_kwh = 0),
    calculation_version         text NOT NULL,
    is_synthetic                boolean NOT NULL DEFAULT true CHECK (is_synthetic),
    CHECK (routed_kwh <= eligible_gap_kwh + 0.001),
    CHECK (abs(released_kwh - routed_kwh - unrouted_kwh) <= 0.001),
    PRIMARY KEY (dt_id, source_day)
);

CREATE TABLE IF NOT EXISTS share_released_energy (
    dt_id                 text NOT NULL,
    source_day            date NOT NULL,
    target_day            date,
    household_id          text NOT NULL,
    released_kwh          real NOT NULL CHECK (released_kwh >= 0),
    routed_kwh            real NOT NULL CHECK (routed_kwh >= 0 AND routed_kwh <= released_kwh + 0.001),
    calculation_version   text NOT NULL,
    is_synthetic          boolean NOT NULL DEFAULT true CHECK (is_synthetic),
    PRIMARY KEY (dt_id, source_day, household_id),
    FOREIGN KEY (dt_id, source_day) REFERENCES share_release_days(dt_id, source_day),
    FOREIGN KEY (dt_id, household_id) REFERENCES share_households(dt_id, household_id)
);
CREATE INDEX IF NOT EXISTS share_released_energy_target_idx ON share_released_energy (dt_id, target_day, household_id);

CREATE TABLE IF NOT EXISTS share_price_intervals (
    dt_id                       text NOT NULL REFERENCES dts(dt_id),
    battery_kwh                 int NOT NULL,
    ts                          timestamptz NOT NULL,
    shadow_price_rs_per_kwh     real,
    status                      text NOT NULL,
    source                      text NOT NULL,
    is_authoritative            boolean NOT NULL DEFAULT false,
    is_synthetic                boolean NOT NULL DEFAULT true CHECK (is_synthetic),
    PRIMARY KEY (dt_id, battery_kwh, ts)
);
CREATE INDEX IF NOT EXISTS share_price_intervals_time_idx ON share_price_intervals (dt_id, ts);

CREATE TABLE IF NOT EXISTS share_settlements (
    id                       bigserial PRIMARY KEY,
    dt_id                    text NOT NULL REFERENCES dts(dt_id),
    settlement_period        date NOT NULL,
    target_day               date,
    idempotency_key          text NOT NULL,
    request_hash             text NOT NULL,
    requested_by             text NOT NULL,
    requested_role           text NOT NULL,
    status                   text NOT NULL DEFAULT 'pending',
    rate_status              text NOT NULL DEFAULT 'unpriced',
    applied_rate_rs_per_kwh  real,
    accepted_kwh             real NOT NULL DEFAULT 0,
    rejected_kwh             real NOT NULL DEFAULT 0,
    value_rs                 real NOT NULL DEFAULT 0,
    payout_budget_rs         real NOT NULL DEFAULT 0,
    credits_total_rs         real NOT NULL DEFAULT 0,
    budget_remaining_rs      real NOT NULL DEFAULT 0,
    response                 jsonb NOT NULL DEFAULT '{}',
    calculation_version      text NOT NULL,
    is_synthetic             boolean NOT NULL DEFAULT true CHECK (is_synthetic),
    created_at               timestamptz NOT NULL DEFAULT now(),
    UNIQUE (dt_id, idempotency_key)
);
CREATE UNIQUE INDEX IF NOT EXISTS share_settlements_period_idx ON share_settlements (dt_id, settlement_period);
-- What was fed into a control step from outside the model (the equipment's SoC or fault, a utility event) and what the equipment
-- did with the command. A replay reads the same values back, so the ledger reproduces exactly. No rows in the default setup.
CREATE TABLE IF NOT EXISTS step_inputs (
  dt_id text NOT NULL, ts timestamptz NOT NULL, soc_kwh double precision, fault text, limit_kw double precision, shed_lanes int,
  requested_kw double precision, applied_kw double precision, status text, reason text, PRIMARY KEY (dt_id, ts));
CREATE TABLE IF NOT EXISTS dr_events (
  event_id text PRIMARY KEY, dt_id text NOT NULL, start_ts timestamptz NOT NULL, duration_min int NOT NULL,
  load_limit_kw double precision, shed_lanes int, received_by text NOT NULL, received_at timestamptz NOT NULL DEFAULT now());

-- 'live': settled from the running application. 'synthetic_seed': the made-up example day, kept out of live totals.
ALTER TABLE share_settlements ADD COLUMN IF NOT EXISTS source text NOT NULL DEFAULT 'live';

CREATE TABLE IF NOT EXISTS share_credit_journal (
    id                       bigserial PRIMARY KEY,
    dt_id                    text NOT NULL REFERENCES dts(dt_id),
    settlement_id            bigint NOT NULL REFERENCES share_settlements(id),
    settlement_period        date NOT NULL,
    target_day               date,
    household_id             text NOT NULL,
    requested_kwh            real NOT NULL CHECK (requested_kwh >= 0),
    accepted_kwh             real NOT NULL CHECK (accepted_kwh >= 0),
    rejected_kwh             real NOT NULL CHECK (rejected_kwh >= 0),
    applied_rate_rs_per_kwh  real,
    evidence_tier            text NOT NULL CHECK (evidence_tier IN ('E0','E1','E2')),
    verification_multiplier real NOT NULL CHECK (verification_multiplier >= 0),
    credit_rs                real NOT NULL CHECK (credit_rs >= 0),
    holdout                  boolean NOT NULL DEFAULT false,
    hardship                 boolean NOT NULL DEFAULT false,
    anomaly_flags            jsonb NOT NULL DEFAULT '[]',
    idempotency_key          text NOT NULL,
    calculation_version      text NOT NULL,
    is_synthetic             boolean NOT NULL DEFAULT true CHECK (is_synthetic),
    created_at               timestamptz NOT NULL DEFAULT now(),
    UNIQUE (settlement_id, household_id),
    FOREIGN KEY (dt_id, household_id) REFERENCES share_households(dt_id, household_id)
);
CREATE INDEX IF NOT EXISTS share_credit_journal_household_idx ON share_credit_journal (dt_id, household_id, settlement_period);

CREATE OR REPLACE FUNCTION share_credit_journal_block() RETURNS trigger AS $$
BEGIN RAISE EXCEPTION 'share_credit_journal is append-only (% blocked)', TG_OP; END; $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS share_credit_journal_no_update ON share_credit_journal;
CREATE TRIGGER share_credit_journal_no_update BEFORE UPDATE OR DELETE ON share_credit_journal FOR EACH ROW EXECUTE FUNCTION share_credit_journal_block();
DROP TRIGGER IF EXISTS share_credit_journal_no_truncate ON share_credit_journal;
CREATE TRIGGER share_credit_journal_no_truncate BEFORE TRUNCATE ON share_credit_journal FOR EACH STATEMENT EXECUTE FUNCTION share_credit_journal_block();

CREATE TABLE IF NOT EXISTS share_value_allocations (
    settlement_id          bigint NOT NULL REFERENCES share_settlements(id),
    dt_id                  text NOT NULL REFERENCES dts(dt_id),
    source_day             date NOT NULL,
    target_day             date,
    allocation_type        text NOT NULL CHECK (allocation_type IN ('hybrid_nash_shapley','virtual_net_metering')),
    input_value_rs         real NOT NULL CHECK (input_value_rs >= 0),
    distributed_value_rs   real NOT NULL CHECK (distributed_value_rs >= 0),
    unallocated_value_rs   real NOT NULL CHECK (unallocated_value_rs >= 0),
    allocations            jsonb NOT NULL,
    assumptions            jsonb NOT NULL,
    calculation_version    text NOT NULL,
    is_synthetic           boolean NOT NULL DEFAULT true CHECK (is_synthetic),
    PRIMARY KEY (settlement_id, allocation_type)
);
CREATE INDEX IF NOT EXISTS share_value_allocations_day_idx ON share_value_allocations (dt_id, source_day, allocation_type);

-- Day-ahead forecast bands issued at 12:00 on D-1 for target day D.
CREATE TABLE IF NOT EXISTS forecasts (
    id           bigserial PRIMARY KEY,
    dt_id        text NOT NULL REFERENCES dts(dt_id),
    issued_ts    timestamptz NOT NULL,
    target_day   date NOT NULL,
    bands        jsonb NOT NULL,              -- load/solar q10,q50,q80,q90 per slot + hourly GaR bands
    regime_kc_hat real,
    prob_any_gap real,
    curtailment  jsonb,
    UNIQUE (dt_id, target_day)
);

-- Gap-at-Risk for the 17:30-23:30 window: 'day_ahead' (gross, and net of each battery size) and 'remaining' (live, per step).
CREATE TABLE IF NOT EXISTS gap_at_risk (
    id            bigserial PRIMARY KEY,
    dt_id         text NOT NULL REFERENCES dts(dt_id),
    ts            timestamptz NOT NULL,
    kind          text NOT NULL,
    likely_kwh    real,
    p80_kwh       real,
    p90_kwh       real,
    net_of_battery jsonb,
    prob_any_gap  real,
    n_samples     int,
    UNIQUE (dt_id, ts, kind)
);

-- One row per control step per battery configuration (the DT's installed size and the four shadow sizes).
CREATE TABLE IF NOT EXISTS optimizer_decisions (
    dt_id       text NOT NULL REFERENCES dts(dt_id),
    battery_kwh int  NOT NULL,
    ts          timestamptz NOT NULL,
    source      text NOT NULL,                -- optimiser | rules | safe  (fallback ladder rung that produced the action)
    fallback    text,
    overrides   jsonb,                        -- battery-protection overrides applied after the ladder
    planned     jsonb,
    executed    jsonb,
    solve_ms    real,
    reserve_kwh real,
    PRIMARY KEY (dt_id, battery_kwh, ts)
);

CREATE TABLE IF NOT EXISTS battery_state (
    dt_id            text NOT NULL REFERENCES dts(dt_id),
    battery_kwh      int  NOT NULL,
    ts               timestamptz NOT NULL,
    slot             int,
    soc_kwh          real,
    batt_kw          real,                    -- + discharge, - charge
    reserve_kwh      real,
    grid_kw          real,
    served_kw        real,
    unserved_kw      real,
    crit_unserved_kw real,
    pv_used_kw       real,
    dt_loading       real,
    v_min_pu         real,
    grid_up          boolean,
    shed             jsonb,
    source           text,
    day_metrics      jsonb,                   -- running totals for the simulated day as of this step
    PRIMARY KEY (dt_id, battery_kwh, ts)
);

-- Append-only, hash-chained M&V ledger (planned vs executed). One chain per (dt_id, battery_kwh, chain).
--   chain = 'live' (written by the worker) or 'batch_demo' (the migrated batch demo evening).
--   payload is the exact canonical JSON text that was hashed (it includes "prev"); record is the same content as jsonb
--   for querying. hash = sha256(payload)[:16]. Verification recomputes hashes from payload, so jsonb normalisation
--   (e.g. -0.0 -> 0.0) can never break the chain.
CREATE TABLE IF NOT EXISTS mv_ledger (
    id          bigserial PRIMARY KEY,
    dt_id       text NOT NULL REFERENCES dts(dt_id),
    battery_kwh int  NOT NULL,
    chain       text NOT NULL DEFAULT 'live',
    seq         int  NOT NULL,
    ts          timestamptz NOT NULL,
    payload     text NOT NULL,
    record      jsonb NOT NULL,
    prev_hash   text NOT NULL,
    hash        text NOT NULL,
    UNIQUE (dt_id, battery_kwh, chain, seq)
);
CREATE OR REPLACE FUNCTION mv_ledger_block() RETURNS trigger AS $$
BEGIN RAISE EXCEPTION 'mv_ledger is append-only (% blocked)', TG_OP; END; $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS mv_ledger_no_update ON mv_ledger;
CREATE TRIGGER mv_ledger_no_update BEFORE UPDATE OR DELETE ON mv_ledger FOR EACH ROW EXECUTE FUNCTION mv_ledger_block();
DROP TRIGGER IF EXISTS mv_ledger_no_truncate ON mv_ledger;
CREATE TRIGGER mv_ledger_no_truncate BEFORE TRUNCATE ON mv_ledger FOR EACH STATEMENT EXECUTE FUNCTION mv_ledger_block();

-- Phase 4/5 outputs, served by the API from the database instead of a static file.
CREATE TABLE IF NOT EXISTS static_results (key text PRIMARY KEY, value jsonb NOT NULL);       -- meta, feeder, targets, limitations, assumptions, phase1..3, main_matrix, ...
CREATE TABLE IF NOT EXISTS battery_sweep  (battery_kwh int PRIMARY KEY, data jsonb NOT NULL);  -- per-size sweep + economics (what the Economics tab reads)
CREATE TABLE IF NOT EXISTS run_results (
    run_set text NOT NULL, config text NOT NULL, scenario text NOT NULL, metrics jsonb NOT NULL,
    PRIMARY KEY (run_set, config, scenario));
CREATE TABLE IF NOT EXISTS run_comparisons (run_set text NOT NULL, name text NOT NULL, data jsonb NOT NULL, PRIMARY KEY (run_set, name));

-- Accounts (seeded by live.migrate_static from PW_*; only scrypt hashes are kept) and the append-only record of who did what.
CREATE TABLE IF NOT EXISTS users (
  username text PRIMARY KEY, role text NOT NULL, dts jsonb NOT NULL, name text NOT NULL, pw_hash text NOT NULL);
CREATE TABLE IF NOT EXISTS audit_log (
  id bigserial PRIMARY KEY, ts timestamptz NOT NULL DEFAULT now(), username text NOT NULL, role text NOT NULL, action text NOT NULL,
  payload_hash text NOT NULL);
CREATE OR REPLACE FUNCTION audit_log_block() RETURNS trigger AS $$
BEGIN RAISE EXCEPTION 'audit_log is append-only (% blocked)', TG_OP; END; $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS audit_log_no_change ON audit_log;
CREATE TRIGGER audit_log_no_change BEFORE UPDATE OR DELETE ON audit_log FOR EACH ROW EXECUTE FUNCTION audit_log_block();
DROP TRIGGER IF EXISTS audit_log_no_truncate ON audit_log;
CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log FOR EACH STATEMENT EXECUTE FUNCTION audit_log_block();

