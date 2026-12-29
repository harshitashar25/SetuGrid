"""Control-loop worker: Sense -> Forecast & Risk -> Decide -> Check -> Act -> Report, on every new reading.

This is PACKAGING. The loop itself is setugrid.sim.simulate_iter() - the batch prototype's controller, unchanged (a
regression test shows the refactor reproduces the batch results byte for byte). Per DT it subscribes to the Redis
stream `readings:<dt_id>` written by the (simulated) telemetry service and, for each reading:
  * SENSE      the stream reading is the observed state handed to the controller (observe hook);
  * FORECAST   strictly-past days from the epoch dataset (LAG=2, as in the batch prototype) + the DISCOM day-ahead
               curtailment announcements (simulated);
  * DECIDE     18 h LP, re-solved every step; fallback ladder optimiser -> rules -> safe defaults;
  * CHECK      LinDistFlow + DT loading; battery protection is the final override;
  * ACT        the physical response (SoC, island dispatch, grid import) is SIMULATED here - there is no real actuator;
  * SOLAR      a capped share of rooftop solar keeps running during a cut (settings.ISLAND_PV; the batch results do not use it);
  * REPORT     rows to optimizer_decisions / battery_state / gap_at_risk / mv_ledger, plus a WebSocket event.
The DT's installed battery (dts.battery_kwh) and the other sizes of the sweep run side by side as "shadow" configs on
the same measured stream, so the console's battery selector keeps working live. All five write to the same tables.

Idempotent: every insert is ON CONFLICT DO NOTHING and the ledger verifies replayed rows against stored hashes, so a
restarted worker replays the epoch deterministically up to the current reading without forking the chain.

Run:  python -m live.worker
"""
from __future__ import annotations
import json, secrets, signal, sys, time, traceback
from datetime import timedelta
import numpy as np
import redis
from . import settings, db, common, bundle, live_feed, setushare, sharing, settlement, audit
from .adapters import signing
from .adapters.base import ActuatorError
from .db import J
from .ledger import PgLedger, LedgerDiverged
from setugrid import sim, export
from setugrid.economics import wear_rs_per_kwh
from setugrid.config import BatterySpec, BATTERY_SIZES, SCENARIOS, SLOTS_PER_DAY as N, EVENING_START as W0, EVENING_END as W1

DM_KEYS = ["unserved_kwh", "tier_crit_kwh", "tier_ess_kwh", "tier_comf_kwh", "crit_outage_min", "hrs_above_80", "hrs_above_90", "peak_kw",
           "served_kwh", "load_kwh", "batt_throughput_kwh", "n_opt", "n_rules", "n_safe", "n_override", "n_viol", "vmin", "flex_out_kwh",
           "pv_island_kwh", "cut_solar_kwh", "cut_grid_kwh", "shift_kwh", "other_dis_kwh"]
SIZES = list(BATTERY_SIZES)
STOP = False


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def controller_cfg(conn, dt_id, size, origin):
    """Controller options for one battery size in the epoch starting at origin.

    The ledger refuses a replay that differs from what it stored, so an epoch that already has rows keeps the settings it
    started with (solar in cuts, rationing rule); the current settings apply from the next epoch."""
    row = conn.execute("select record->'executed' ? 'island_pv_kw', record->'executed' ? 'policy' from mv_ledger where dt_id=%s and battery_kwh=%s and chain='live' and ts>=%s "
                       "order by seq limit 1", (dt_id, size, origin)).fetchone()
    cfg = dict(kind="SG", battery_kwh=size)
    if settings.ISLAND_PV if row is None else row[0]:
        cfg.update(island_pv=True, island_pv_max_kw=BatterySpec(size).island_pv_max_kw)
    if row is None or row[1]:
        cfg.update(island_policy="value", wear_rs=wear_rs_per_kwh())
    return cfg


class SizeEngine:
    """One controller instance (one battery size) stepping on the measured stream."""

    def __init__(self, conn, dt, epoch, origin, data, kn, size, caches, primary):
        self.size, self.primary, self.dt, self.epoch, self.origin = size, primary, dt, epoch, origin
        self.reading = None
        self.ledger = PgLedger(conn, dt["dt_id"], size)
        self.ledger.epoch = epoch
        self.ledger.seek_before(origin)
        self.ledger.preload_known(origin)
        n_warm = settings.N_WARM
        self.gen = sim.simulate_iter(
            data, n_warm, dt["epoch_days"], controller_cfg(conn, dt["dt_id"], size, origin), kn, seed=common.epoch_seed(dt, epoch), feeder=dt["feeder"],
            ledger=self.ledger, trace=False, observe=lambda g: self.reading if g >= n_warm * N else None,
            fc_cache=caches["fc"], bank_cache=caches["bank"], want_gar=primary)
        self.g = (n_warm - 1) * N                       # next global step the generator will execute
        for _ in range(N):                              # pre-roll: the day before the first playable day (history, not persisted)
            next(self.gen); self.g += 1

    def step(self, reading, ts):
        self.reading = reading
        self.ledger.cur_ts = ts
        rec = next(self.gen)
        self.g += 1
        return rec


ACTUATOR_KEY = settings.ACTUATOR_KEY.encode() or secrets.token_bytes(32)    # signer and checker share this process


def make_actuator(dt):
    """The equipment behind this feeder's installed battery, or None when it lives inside the simulator."""
    if settings.ACTUATOR == "sim":
        return None
    if settings.ACTUATOR != "modbus":
        raise SystemExit(f"ACTUATOR must be 'sim' or 'modbus', not {settings.ACTUATOR!r}")
    if dt["dt_id"] != settings.MODBUS_DT:
        return None
    from .adapters.modbus_bess import ModbusBess                  # optional dependency
    bat = BatterySpec(dt["battery_kwh"])
    return ModbusBess(settings.MODBUS_HOST, settings.MODBUS_PORT, bat.cap_kwh, bat.p_max, bat.eta_one_way, key=ACTUATOR_KEY, feeder=dt["dt_id"])


class DtRunner:
    def __init__(self, dt, kn):
        self.dt, self.kn = dt, kn
        self.epoch = None
        self.engines = {}
        self.share_households = setushare.synthetic_households(dt["dt_id"], dt["feeder"].n_households, dt["seed"])
        self.share_entitlements = {}
        self.share_daily_usage = {}
        self.day_load, self.day_pv, self.day_up = [], [], []   # for B0 running totals
        self.day_idx = None
        self.abandoned = None                                  # epoch whose stored ledger this code cannot reproduce
        self.expected = None                                    # next (day, slot) expected from the stream
        self.acc = {}                                           # per-size running accumulators for the day summary
        self.actuator = make_actuator(dt)

    # -- epoch / replay -----------------------------------------------------------------------------------------
    def ensure_epoch(self, conn, msg):
        """Create the engines for the message's epoch; if we join mid-epoch, replay deterministically up to it."""
        ep, origin = msg["epoch"], _parse(msg["origin"])
        fresh = self.epoch != ep or self.expected is None
        if not fresh and (msg["day"], msg["slot"]) == self.expected:
            return
        t0 = time.time()
        data = common.build_epoch_data(self.dt, ep)
        if self.dt["live"]:                                    # learned per day from its date, so a restart on any day learns the same
            self.kn = live_feed.knowledge(self.dt, origin.astimezone(settings.IST).date())
        self.data, self.epoch, self.origin = data, ep, origin
        caches = dict(fc={}, bank={})
        self.engines = {s: SizeEngine(conn, self.dt, ep, origin, data, self.kn, s, caches, primary=(s == self.dt["battery_kwh"])) for s in SIZES}
        self.share_entitlements = {}
        self.share_daily_usage = {}
        self.day_load, self.day_pv, self.day_up, self.day_idx = [], [], [], None
        target = msg["day"] * N + msg["slot"]
        self.expected = (0, 0)
        if ep != msg["epoch"] or target > 0:
            log(f"[{self.dt['dt_id']}] replaying epoch {ep} up to day {msg['day']} slot {msg['slot']} (restart / catch-up) ...")
        else:
            log(f"[{self.dt['dt_id']}] epoch {ep} started ({time.time() - t0:.1f}s to build data + pre-roll {len(SIZES)} controllers)")
        if target == 0 or True:
            self.issue_forecast(conn, 0, origin - timedelta(hours=12), publish=False)          # day-ahead for the first playable day
        for k in range(target):                                                                    # replay from the dataset (no stream)
            d, s = divmod(k, N)
            self.process(conn, self._replay_msg(d, s, conn), publish=False)

    def _replay_msg(self, d, s, conn):
        ts = db.slot_ts(self.origin, d, s)
        if self.dt["live"]:                                    # what was really received, not what was forecast
            comps, volts, up, info = conn.execute("select components,voltage_pu,grid_up,live from readings where dt_id=%s and ts=%s", (self.dt["dt_id"], ts)).fetchone()
            rd = dict(load_kw=sum(comps[c] for c in ("crit", "ess", "comf", "flex")), solar_kw=info["solar_kw"], voltage_pu=volts, grid_up=up, tamb=info["temp_c"], components=comps, live=info)
        else:
            rd = common.reading_from_data(self.dt, self.data, d, s)
        return dict(dt_id=self.dt["dt_id"], epoch=self.epoch, day=d, slot=s, ts=ts.isoformat(), origin=self.origin.isoformat(),
                    clock=f"{s // 4:02d}:{(s % 4) * 15:02d}", backfill=True, **rd)

    # -- forecasts ----------------------------------------------------------------------------------------------
    def issue_forecast(self, conn, target_d, issued_ts, publish=True, r=None):
        if target_d >= self.dt["epoch_days"]:
            return
        dt = self.dt
        f = export._day_forecast(self.data, self.kn, settings.N_WARM + target_d, dt["feeder"], None, rng_seed=1000 * self.epoch + target_d)
        f.pop("load_actual", None); f.pop("solar_actual", None)          # actuals do not exist yet at issue time
        tday = (self.origin + timedelta(days=target_d)).astimezone(settings.IST).date()
        conn.execute(
            "insert into forecasts(dt_id,issued_ts,target_day,bands,regime_kc_hat,prob_any_gap,curtailment) values (%s,%s,%s,%s,%s,%s,%s) "
            # a run started after a restart may land on a date the previous run had already forecast: the newest forecast wins
            "on conflict (dt_id,target_day) do update set issued_ts=excluded.issued_ts,bands=excluded.bands,regime_kc_hat=excluded.regime_kc_hat,"
            "prob_any_gap=excluded.prob_any_gap,curtailment=excluded.curtailment",
            (dt["dt_id"], issued_ts, tday, J(dict(load=f["load"], solar=f["solar"], gar_hourly=f["gar_hourly"], n_samples=f["n_samples"], forecast_trust=f.get("forecast_trust"))),
             f["regime_kc_hat"], f["prob_any_gap"], J(f["curtailment"])))
        g = f["gar_window_gross_kwh"]
        conn.execute(
            "insert into gap_at_risk(dt_id,ts,kind,likely_kwh,p80_kwh,p90_kwh,net_of_battery,prob_any_gap,n_samples) values (%s,%s,'day_ahead',%s,%s,%s,%s,%s,%s) "
            "on conflict (dt_id,ts,kind) do update set likely_kwh=excluded.likely_kwh,p80_kwh=excluded.p80_kwh,p90_kwh=excluded.p90_kwh,"
            "net_of_battery=excluded.net_of_battery,prob_any_gap=excluded.prob_any_gap,n_samples=excluded.n_samples",
            (dt["dt_id"], issued_ts, g["likely"], g["p80"], g["p90"], J(f["gar_window_net_of_battery_kwh"]), f["prob_any_gap"], f["n_samples"]))
        budget_kwh = setushare.forecast_household_budget_kwh(
            f["load"]["q50"], slot_hours=settings.SLOT_MIN / 60
        )
        installed_gap = f["gar_window_net_of_battery_kwh"].get(str(dt["battery_kwh"]), {})
        eligible_gap_kwh = max(0.0, float(installed_gap.get("p80", 0.0)))
        allocation = setushare.generate_entitlements(
            self.share_households, tday, budget_kwh, eligible_forecast_gap_kwh=eligible_gap_kwh
        )
        summary = allocation["summary"]
        self.share_entitlements[tday] = allocation
        sharing.save_entitlements(conn, dt["dt_id"], self.share_households, tday, allocation)
        if publish and r is not None:
            r.publish(common.EVENTS.format(dt=dt["dt_id"]), db.dumps(dict(type="forecast", dt_id=dt["dt_id"], epoch=self.epoch, target_day=target_d,
                      target_date=str(tday), issued_ts=issued_ts.isoformat(), forecast=f)))
        return f

    # -- one reading --------------------------------------------------------------------------------------------
    def process(self, conn, msg, publish=True, r=None):
        d, s = msg["day"], msg["slot"]
        ts = _parse(msg["ts"])
        if self.day_idx != d:
            self.day_idx, self.day_load, self.day_pv, self.day_up = d, [], [], []
            self.acc = {sz: dict(peak=0.0, lanes=[0, 0, 0, 0], soc1730=None, res1730=None, steps=0) for sz in SIZES}
        self.day_load.append(msg["load_kw"]); self.day_pv.append(msg["solar_kw"]); self.day_up.append(msg["grid_up"])
        reading = dict(loads=msg["components"], pv=msg["solar_kw"], up=msg["grid_up"], tamb=msg["tamb"])
        act = self.actuator if not msg.get("backfill") else None                  # history is never sent to equipment
        reading.update(self._step_inputs(conn, ts, msg["grid_up"], act))
        sizes_out, gar_row = {}, None
        primary_rec = None
        wo = common.b0_summary(self.dt['feeder'], self.day_load, self.day_pv, self.day_up)
        fdict = self.dt['feeder'].to_dict()
        with conn.transaction():
            for size, eng in self.engines.items():
                # the equipment holds the installed battery only: the what-if sizes keep their own modelled charge
                rec = eng.step(reading if eng.primary else {k: v for k, v in reading.items() if k not in ("soc_kwh", "actuator_fault")}, ts)
                if eng.primary:
                    primary_rec = rec
                assert rec["live"] and rec["d"] * 0 + rec["g"] == (settings.N_WARM + d) * N + s, "controller out of step with the stream"
                led = eng.ledger.last
                dm = {k: (rec["day_metrics"][k] if k in rec["day_metrics"] else None) for k in DM_KEYS}
                shed = [int(x > 0.5) for x in rec["shed"]]
                fl = rec["flow"]
                loading = fl["loading_frac"] if msg["grid_up"] else 0.0
                conn.execute(
                    "insert into battery_state(dt_id,battery_kwh,ts,slot,soc_kwh,batt_kw,reserve_kwh,grid_kw,served_kw,unserved_kw,crit_unserved_kw,pv_used_kw,"
                    "dt_loading,v_min_pu,grid_up,shed,source,day_metrics) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict (dt_id,battery_kwh,ts) do nothing",
                    (self.dt["dt_id"], size, ts, s, rec["soc"], rec["executed_batt_kw"], rec["reserve"], rec["grid_kw"], rec["served_kw"], rec["unserved_kw"],
                     rec["crit_unserved_kw"], rec["pv_used"], loading, fl["v_min"], msg["grid_up"], J(shed), rec["source"], J(dm)))
                conn.execute(
                    "insert into optimizer_decisions(dt_id,battery_kwh,ts,source,fallback,overrides,planned,executed,solve_ms,reserve_kwh) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                    "on conflict (dt_id,battery_kwh,ts) do nothing",
                    (self.dt["dt_id"], size, ts, rec["source"], rec["fallback"], J(rec["overrides"]), J(led["planned"]), J(led["executed"]), rec["solve_ms"], rec["reserve"]))
                conn.execute(
                    "insert into share_price_intervals(dt_id,battery_kwh,ts,shadow_price_rs_per_kwh,status,source,is_authoritative,is_synthetic) "
                    "values (%s,%s,%s,%s,%s,%s,%s,true) on conflict (dt_id,battery_kwh,ts) do update set "
                    "shadow_price_rs_per_kwh=excluded.shadow_price_rs_per_kwh,status=excluded.status,source=excluded.source,"
                    "is_authoritative=excluded.is_authoritative",
                    (self.dt["dt_id"], size, ts, rec["shadow_price_rs_per_kwh"], rec["shadow_price_status"], rec["source"], eng.primary),
                )
                if eng.primary and rec["gar"] is not None and W0 - 22 <= s < W1:
                    gar_row = dict(likely=rec["gar"]["0.5"], p80=rec["gar"]["0.8"], p90=rec["gar"]["0.9"])
                    conn.execute(
                        "insert into gap_at_risk(dt_id,ts,kind,likely_kwh,p80_kwh,p90_kwh) values (%s,%s,'remaining',%s,%s,%s) on conflict (dt_id,ts,kind) do nothing",
                        (self.dt["dt_id"], ts, gar_row["likely"], gar_row["p80"], gar_row["p90"]))
                a_ = self.acc[size]
                a_["peak"] = max(a_["peak"], loading); a_["steps"] += 1
                a_["lanes"] = [x + y for x, y in zip(a_["lanes"], shed)]
                if s == W0:
                    a_["soc1730"], a_["res1730"] = rec["soc"], rec["reserve"]
                summ = bundle.summary_from(dm, wo, a_["peak"], a_["lanes"], a_["soc1730"], a_["res1730"], a_["steps"], fdict, fdict["lane_share"])
                sizes_out[str(size)] = dict(summary=summ, 
                    soc=round(rec["soc"], 2), batt_kw=round(rec["executed_batt_kw"], 2), planned_batt_kw=None if rec["planned_batt_kw"] is None else round(rec["planned_batt_kw"], 2),
                    reserve=round(rec["reserve"], 1), grid_kw=round(rec["grid_kw"], 1), served_kw=round(rec["served_kw"], 1), unserved_kw=round(rec["unserved_kw"], 2),
                    crit_un=round(rec["crit_unserved_kw"], 2), pv_used=round(rec["pv_used"], 1), dt_load=round(loading, 3), vmin=round(fl["v_min"], 4), shed=shed,
                    source=rec["source"], fallback=rec["fallback"], overrides=rec["overrides"], solve_ms=round(rec["solve_ms"], 1), day_metrics=dm,
                    shadow_price_rs_per_kwh=rec["shadow_price_rs_per_kwh"], shadow_price_status=rec["shadow_price_status"],
                    ledger=export._compact_row(led))
            if act is not None and primary_rec is not None:
                self._actuate(conn, ts, act, primary_rec["executed_batt_kw"], not msg["grid_up"], reading)
            if primary_rec is not None:
                current_day = (self.origin + timedelta(days=d)).astimezone(settings.IST).date()
                self._record_share_usage(conn, current_day, ts, primary_rec)
                if s == N - 1:
                    self._route_released_comfort(conn, current_day)
            # forecast for tomorrow is issued at 12:00 (slot 48) of each live day
            if s == 48 and msg["day"] + 1 < self.dt["epoch_days"]:
                self.issue_forecast(conn, msg["day"] + 1, ts, publish=publish, r=r)
        self.expected = (d, s + 1) if s + 1 < N else (d + 1, 0)
        if s == N - 1 and settings.AUTO_SETTLE and not self.dt["live"]:
            self._auto_settle(conn, (self.origin + timedelta(days=d)).astimezone(settings.IST).date())
        if publish and r is not None:
            ev = dict(type="step", dt_id=self.dt["dt_id"], epoch=self.epoch, day=d, slot=s, ts=msg["ts"], clock=msg["clock"], primary=self.dt["battery_kwh"],
                      reading=dict(load_kw=msg["load_kw"], solar_kw=msg["solar_kw"], voltage_pu=msg["voltage_pu"], grid_up=msg["grid_up"], live=msg.get("live")),
                      sizes=sizes_out, without=wo, gar=gar_row)
            payload = db.dumps(ev)
            r.set(common.LATEST.format(dt=self.dt["dt_id"]), payload)
            r.publish(common.EVENTS.format(dt=self.dt["dt_id"]), payload)
        return sizes_out

    def _step_inputs(self, conn, ts, grid_up, act):
        """What the controllers must be told besides the meter reading. Stored before use, so a replay is told the same."""
        dt_id = self.dt["dt_id"]
        row = conn.execute("select soc_kwh,fault,limit_kw,shed_lanes from step_inputs where dt_id=%s and ts=%s", (dt_id, ts)).fetchone()
        if row is None:
            soc = fault = None
            if act is not None:
                try:
                    state = act.read_state()
                    soc, fault = state["soc"] * self.dt["battery_kwh"], state["fault"]
                except ActuatorError as e:
                    fault = f"unreachable ({e})"
            limit_kw, shed = conn.execute(
                "select min(load_limit_kw),max(shed_lanes) from dr_events where dt_id=%s and start_ts <= %s "
                "and start_ts + duration_min * interval '1 minute' > %s", (dt_id, ts, ts)).fetchone()
            row = (soc, fault, limit_kw, shed)
            if any(v is not None for v in row):
                conn.execute("insert into step_inputs(dt_id,ts,soc_kwh,fault,limit_kw,shed_lanes) values (%s,%s,%s,%s,%s,%s) on conflict do nothing",
                             (dt_id, ts, *row))
        out = dict(zip(("soc_kwh", "actuator_fault", "limit_kw", "shed_lanes"), row))
        return {k: v for k, v in out.items() if v is not None}

    def _actuate(self, conn, ts, act, batt_kw, island, reading):
        result = act.write_setpoint(**signing.command(ACTUATOR_KEY, self.dt["dt_id"], batt_kw, island))
        if result["status"] != "accepted":
            log(f"[{self.dt['dt_id']}] actuator {result['status']}: asked {batt_kw:+.1f} kW, {result['reason']}")
        with conn.transaction():
            conn.execute("insert into step_inputs(dt_id,ts,requested_kw,applied_kw,status,reason) values (%s,%s,%s,%s,%s,%s) "
                         "on conflict (dt_id,ts) do update set requested_kw=excluded.requested_kw,applied_kw=excluded.applied_kw,"
                         "status=excluded.status,reason=excluded.reason",
                         (self.dt["dt_id"], ts, float(batt_kw), result["applied_kw"], result["status"], result["reason"]))
            if result["status"] != "accepted":                   # the equipment did something other than what was asked
                audit.record(conn, "system", "system", "actuator_override", dict(dt_id=self.dt["dt_id"], ts=ts, **result))

    def _auto_settle(self, conn, ended_day):
        """The energy released the day before was routed into the day that has just ended, so that release can be priced now.
        Safe to repeat (same key, one per feeder and day); a failure is logged and never stops the control loop."""
        period = ended_day - timedelta(days=1)
        try:
            out = settlement.settle(conn, self.dt["dt_id"], period, f"auto-{self.dt['dt_id']}-{period.isoformat()}", [], "system", "system")
            log(f"[{self.dt['dt_id']}] settled {period}: Rs {out['credits_total_rs']:.2f} of simulated credits ({out['status']})")
        except settlement.SettlementError as e:
            if e.status not in (404, 409):                    # nothing released that day, or already settled by someone
                log(f"[{self.dt['dt_id']}] automatic settlement of {period} failed: {e.detail}")
        except Exception:
            log(f"[{self.dt['dt_id']}] automatic settlement of {period} failed:\n{traceback.format_exc()}")

    def _record_share_usage(self, conn, target_day, ts, rec):
        """What homes wanted to use, not what got through: a home whose lane was off has not chosen to share anything."""
        allocation = self.share_entitlements.get(target_day)
        if allocation is None:
            return
        loads = rec["loads"]
        usage = setushare.disaggregate_household_usage(
            self.share_households,
            allocation["entitlements"],
            essential_kwh=max(0.0, float(loads["ess"])) * settings.SLOT_MIN / 60,
            comfort_kwh=max(0.0, float(loads["comf"])) * settings.SLOT_MIN / 60,
            flex_kwh=max(0.0, float(loads["flex"])) * settings.SLOT_MIN / 60,
        )
        sharing.save_usage(conn, self.dt["dt_id"], ts, target_day, usage)
        daily = self.share_daily_usage.setdefault(target_day, {})
        for row in usage:
            totals = daily.setdefault(row["household_id"], {"comfort_kwh": 0.0})
            totals["comfort_kwh"] += row["comfort_kwh"]

    def _route_released_comfort(self, conn, source_day):
        allocation = self.share_entitlements.get(source_day)
        if allocation is None:
            return
        target_day = source_day + timedelta(days=1)
        target = self.share_entitlements.get(target_day)
        eligible_gap = target["summary"]["eligible_forecast_gap_kwh"] if target else 0.0
        route = setushare.route_released_comfort(
            allocation["entitlements"], self.share_daily_usage.pop(source_day, {}), eligible_gap,
            target_day=target_day if target else None,
        )
        route["source_day"] = source_day.isoformat()
        sharing.save_route(conn, self.dt["dt_id"], source_day, target_day if target else None, route)


def _parse(iso):
    from datetime import datetime
    return datetime.fromisoformat(iso)


def main():
    global STOP
    settings.check_production()
    db.wait_for_db()
    r = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
    conn = db.connect(autocommit=True)
    dts = common.load_dts(conn)
    only = [x for x in sys.argv[1:] if x in dts]
    ids = only or list(dts)
    log(f"control-loop worker for {ids}; controllers per DT: battery sizes {SIZES} (installed size runs the ledger of record)")
    runners = {}
    for i in ids:
        t0 = time.time()
        kn = None if dts[i]["live"] else sim.make_knowledge(SCENARIOS[dts[i]["scenario"]], 9100, dts[i]["feeder"])      # P0 shadow-mode learning, as in the batch demo
        runners[i] = DtRunner(dts[i], kn)
        log(f"[{i}] risk model + residual library ready ({time.time() - t0:.1f}s)")
        try:
            r.xgroup_create(common.STREAM.format(dt=i), "worker", id="0", mkstream=True)
        except redis.ResponseError as e:
            if "BUSYGROUP" not in str(e):
                raise
    for sg in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sg, lambda *_: globals().__setitem__("STOP", True))
    streams = {common.STREAM.format(dt=i): ">" for i in ids}
    pending = {common.STREAM.format(dt=i): "0" for i in ids}      # first drain anything delivered-but-unacked before a crash
    while not STOP:
        resp = r.xreadgroup("worker", "w1", pending if any(v != ">" for v in pending.values()) else streams, count=20, block=1000)
        if not resp:
            pending = {k: ">" for k in pending}
            continue
        for key, entries in resp:
            dt_id = key.split(":", 1)[1]
            if not entries:
                pending[key] = ">"
            for mid, fields in entries:
                msg = json.loads(fields["d"])
                run = runners[dt_id]
                if msg["epoch"] == run.abandoned:
                    r.xack(key, "worker", mid); continue
                try:
                    run.ensure_epoch(conn, msg)
                    t0 = time.time()
                    out = run.process(conn, msg, publish=not msg["backfill"], r=r)
                    p = out[str(run.dt["battery_kwh"])]
                    log(f"[{dt_id}] e{msg['epoch']} d{msg['day']} {msg['clock']} load={msg['load_kw']:6.1f} grid={'up ' if msg['grid_up'] else 'OUT'} -> "
                        f"{p['source']:9s} batt={p['batt_kw']:+6.1f}kW soc={p['soc']:5.1f}kWh shed={''.join(map(str, p['shed']))} V={p['vmin']:.3f} "
                        f"{'CRIT-UNSERVED ' if p['crit_un'] > 0.01 else ''}solve={p['solve_ms']:.0f}ms  [{len(SIZES)} cfgs in {(time.time() - t0) * 1000:.0f}ms]  ledger {p['ledger']['h']}"
                        f"{' (backfill)' if msg['backfill'] else ''}")
                except LedgerDiverged as e:                                       # replaying again would fail the same way
                    log(f"[{dt_id}] {e}. Leaving epoch {msg['epoch']} as recorded; the controller resumes with the next epoch (restart telemetry to start one now)")
                    run.abandoned = msg["epoch"]; run.epoch = None; run.expected = None
                except Exception:                                                  # noqa: BLE001
                    log(f"[{dt_id}] ERROR processing {msg.get('ts')} - dropping controllers, will replay on next reading")
                    traceback.print_exc()
                    run.epoch = None; run.expected = None
                r.xack(key, "worker", mid)
            if pending.get(key) == "0" and len(entries) < 20:
                pending[key] = ">"


if __name__ == "__main__":
    main()
