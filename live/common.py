"""Shared by the telemetry simulator and the control-loop worker: DT registry, epoch data builder, message schema.

An EPOCH is one run of the simulator for one DT: a deterministic synthetic dataset of N_WARM history days plus
EPOCH_DAYS playable days, generated from (scenario, seed + 1000*epoch). The telemetry service plays the playable days
out slot by slot (the "live" feed); the worker rebuilds the same dataset ONLY to obtain (a) strictly-past days for the
forecaster and (b) the DISCOM day-ahead curtailment announcements - exactly the information the batch prototype's
controller used. The current-slot observation comes from the stream, not from the dataset.
"""
from __future__ import annotations
import numpy as np
from setugrid.config import Feeder, SCENARIOS, SLOTS_PER_DAY as N
from setugrid import datagen, network
from . import settings

STREAM = "readings:{dt}"          # Redis stream per DT (telemetry -> worker)
EVENTS = "events:{dt}"            # Redis pub/sub per DT (telemetry + worker -> API -> WebSocket clients)
LATEST = "latest:{dt}"            # Redis key: last event payload per DT (REST fallback + WebSocket hello)
CLOCK_SPEED = "clock:speed"       # Redis key: demo clock multiplier (0 = paused)


def feeder_from_row(row: dict) -> Feeder:
    return Feeder(name=row["name"], dt_kva=row["kva"], n_households=row["n_households"], n_shops=row["n_shops"], pv_kwp=row["pv_kwp"])


def load_dts(conn):
    """dt_id -> dict(feeder, scenario, battery_kwh, seed, forced, start_slot, ...) from the dts table."""
    out = {}
    cur = conn.execute("select dt_id,name,kva,n_households,n_shops,pv_kwp,scenario,battery_kwh,blurb,config from dts order by dt_id")
    for dt_id, name, kva, hh, shops, pv, scn, bat, blurb, cfg in cur:
        row = dict(name=name, kva=kva, n_households=hh, n_shops=shops, pv_kwp=pv)
        out[dt_id] = dict(dt_id=dt_id, feeder=feeder_from_row(row), scenario=scn, battery_kwh=bat, blurb=blurb,
                          seed=cfg["seed"], forced=tuple(cfg["forced"]) if cfg.get("forced") else None,
                          start_slot=cfg.get("start_slot", 0), live=cfg.get("live"),
                          epoch_days=1 if cfg.get("live") else settings.EPOCH_DAYS)     # live: an epoch is one real day (live/live_feed.py)
    return out


def epoch_seed(dt, epoch):
    return dt["seed"] + 1000 * epoch


def build_epoch_data(dt, epoch, n_warm=settings.N_WARM, epoch_days=settings.EPOCH_DAYS):
    """Deterministic synthetic dataset for (dt, epoch). The first playable day of every epoch is the PRD walkthrough
    day for feeders with a forced DISCOM curtailment (same construction as setugrid.demo.demo_data)."""
    if dt.get("live"):
        from . import live_feed
        return live_feed.build(dt, epoch)
    sc = SCENARIOS[dt["scenario"]]
    data = datagen.build_scenario_days(sc, epoch_seed(dt, epoch), n_warm + epoch_days, dt["feeder"])
    if dt["forced"]:
        d = n_warm
        data["events"] = [e for e in data["events"] if e["day"] != d]
        data["grid_up"][d] = True
        st, du, ann = dt["forced"]
        data["grid_up"][d, st:st + du] = False
        data["events"].append(dict(day=d, start=d * N + st, dur=du, kind="curtail", announced=ann))
    return data


def reading_from_data(dt, data, d, s, n_warm=settings.N_WARM):
    """Exogenous feeder state at playable day index d (0-based after warm-up), slot s - what the simulated DT meter
    reports. voltage_pu is the minimum LV voltage of the UN-DISPATCHED feeder (LinDistFlow, no battery action);
    the post-action voltage is computed by the worker's Check step and stored in battery_state."""
    dd = n_warm + d
    comps = {c: float(data[c][dd][s]) for c in ("crit", "ess", "comf", "flex")}
    pv = float(data["pv"][dd][s])
    up = bool(data["grid_up"][dd][s])
    share = np.array(data["feeder"].lane_share)
    v = None
    if up:
        lane = share * (comps["ess"] + comps["comf"] + comps["flex"])
        flow = network.lindistflow(data["feeder"], lane, share * pv, bus_load_kw=comps["crit"], bus_inj_kw=0.0, islanded=False)
        v = round(flow["v_min"], 4)
    # full precision on purpose: the controller must see exactly what the batch prototype saw (rounding is for display only)
    return dict(load_kw=sum(comps.values()), solar_kw=pv, voltage_pu=v, grid_up=up, tamb=float(data["tamb"][dd][s]), components=comps)


def b0_summary(feeder, load, pv, up):
    """Baseline B0 ('do nothing') running totals for the slots seen so far - same arithmetic as sim.run_b0."""
    import numpy as np
    from setugrid.config import DT_H
    load, pv, up = np.asarray(load, float), np.asarray(pv, float), np.asarray(up, bool)
    net = (load - pv) * up
    return dict(unserved_kwh=float((load * ~up).sum() * DT_H), crit_outage_min=float((~up).sum() * 15),
                hrs_above_80=float((net > feeder.dt_stress_kw).sum() * DT_H), peak_dt_loading=float(max(net.max(initial=0.0), 0.0) / feeder.dt_rating_kw),
                served_kwh=float((load * up).sum() * DT_H), load_kwh=float(load.sum() * DT_H))
