-- SetuGrid live schema. Every time-series table is keyed by dt_id. ALL DATA IS SIMULATED.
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
CREATE INDEX IF NOT EXISTS readings_epoch_idx ON readings (dt_id, epoch, ts);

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
