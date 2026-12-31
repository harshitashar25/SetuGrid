"""Build the per-DT "day bundle" the console renders, from the database (never from a static file).

The shape is exactly what the batch dashboard's views already consume (setugrid.export.build_demo_bundle), with two
differences that make it live: trace arrays are length 96 but hold null for slots that have not happened yet, and
there is a `clock` block saying where the simulated day currently is. WebSocket `step` events carry one slot's worth
of the same fields, so the client just fills in index `slot`.
"""
from __future__ import annotations
import json
from datetime import timedelta
import numpy as np
from . import settings, common
from setugrid.config import BATTERY_SIZES, SLOTS_PER_DAY as N, EVENING_START as W0, EVENING_END as W1, DT_H
from setugrid import export

SIZES = list(BATTERY_SIZES)


def _arr(n=N):
    return [None] * n


def _ist(ts):
    """The same instant in Indian time. PostgreSQL returns timestamptz values aware, in whatever zone the session uses; the only
    naive times in this project are the simulator's Indian wall-clock times (see migrate_static), so a naive one is read as IST."""
    return ts.replace(tzinfo=settings.IST) if ts.tzinfo is None else ts.astimezone(settings.IST)


def current_window(conn, dt_id):
    """Start of the DT's current simulated day and where we are in it. Falls back to the migrated batch demo day when
    the simulator has not produced anything yet (so a freshly deployed console still has something truthful to show)."""
    r = conn.execute("select ts, epoch, day_idx, slot from readings where dt_id=%s and source='simulator' order by ts desc limit 1", (dt_id,)).fetchone()
    if r:
        ts, epoch, day_idx, slot = r
        return ts - timedelta(minutes=settings.SLOT_MIN * slot), dict(live=True, epoch=epoch, day=day_idx, slot=slot, ts=_ist(ts).isoformat(),
                                                                     clock=f"{slot // 4:02d}:{(slot % 4) * 15:02d}", source="simulator")
    return settings.BATCH_DEMO_DAY, dict(live=False, epoch=-2, day=0, slot=N - 1, ts=None, clock="23:45", source="batch_demo")


def _health(conn, dt_id, size):
    """Battery account over every day on record: the last running total of each day (Indian time)."""
    day = "(ts at time zone 'Asia/Kolkata')::date"
    totals = [r[0] for r in conn.execute(f"select distinct on ({day}) day_metrics from battery_state where dt_id=%s and battery_kwh=%s and day_metrics is not null and ts >= %s "
                                         f"order by {day}, ts desc", (dt_id, size, settings.BATCH_DEMO_DAY)).fetchall()]
    steps = conn.execute("select count(*) from battery_state where dt_id=%s and battery_kwh=%s and ts >= %s", (dt_id, size, settings.BATCH_DEMO_DAY)).fetchone()[0]
    return export._health(totals, steps, size)


def dt_row(conn, dt_id):
    r = conn.execute("select dt_id,name,kva,n_households,n_shops,pv_kwp,scenario,battery_kwh,blurb,feeder,config from dts where dt_id=%s", (dt_id,)).fetchone()
    if not r:
        return None
    return dict(dt_id=r[0], name=r[1], kva=r[2], n_households=r[3], n_shops=r[4], pv_kwp=r[5], scenario=r[6], battery_kwh=r[7], blurb=r[8], feeder=r[9], config=r[10])


def _forecast(conn, dt_id, day_start, readings):
    day = day_start.astimezone(settings.IST).date()
    f = conn.execute("select issued_ts,bands,regime_kc_hat,prob_any_gap,curtailment from forecasts where dt_id=%s and target_day=%s", (dt_id, day)).fetchone()
    if not f:
        return None
    issued, bands, kc, pany, curt = f
    g = conn.execute("select likely_kwh,p80_kwh,p90_kwh,net_of_battery,n_samples from gap_at_risk where dt_id=%s and ts=%s and kind='day_ahead'", (dt_id, issued)).fetchone()
    out = dict(n_samples=bands.get("n_samples"), load=bands["load"], solar=bands["solar"], gar_hourly=bands["gar_hourly"],
               forecast_trust=bands.get("forecast_trust"),
               prob_any_gap=pany, curtailment=curt, regime_kc_hat=kc, issued_ts=issued.isoformat(),
               load_actual=[r["load_kw"] for r in readings], solar_actual=[r["solar_kw"] for r in readings])
    if g:
        out["gar_window_gross_kwh"] = dict(likely=g[0], p80=g[1], p90=g[2])
        out["gar_window_net_of_battery_kwh"] = g[3]
    return out


def _compact_ledger(conn, dt_id, size, day_start, live):
    end = day_start + timedelta(days=1)
    chain = "live" if live else "batch_demo"
    rows = conn.execute("select record, hash from mv_ledger where dt_id=%s and battery_kwh=%s and chain=%s and ts>=%s and ts<%s order by ts",
                        (dt_id, size, chain, day_start, end)).fetchall()
    if rows:
        return [export._compact_row(dict(rec, hash=h)) for rec, h in rows]
    # migrated batch demo for sizes/DTs that have no verifiable ledger: rebuild compact rows from the decision + state tables
    out = []
    q = conn.execute(
        "select b.slot, b.grid_up, d.source, d.fallback, d.overrides, d.planned, d.executed, b.soc_kwh, b.grid_kw, b.v_min_pu, b.crit_unserved_kw, d.reserve_kwh, b.served_kw "
        "from battery_state b join optimizer_decisions d using (dt_id,battery_kwh,ts) where b.dt_id=%s and b.battery_kwh=%s and b.ts>=%s and b.ts<%s order by b.ts",
        (dt_id, size, day_start, end))
    for slot, up, src, fb, ov, pl, ex, soc, grid, v, cu, res, served in q:
        out.append(dict(t=slot, clock=f"{slot // 4:02d}:{(slot % 4) * 15:02d}", up=int(bool(up)), src=src, fb=fb or "", ov=ov or [],
                        pb=None if not pl else pl.get("batt_kw"), pl=None if not pl else pl.get("shed_lanes"), eb=ex.get("batt_kw"), el=ex.get("shed_lanes"),
                        ec=ex.get("comfort_curtail"), ef=ex.get("flex_net_kw", 0), load=None, dt=grid, soc=soc, v=v, crit=int((cu or 0) <= 1e-6),
                        res=res, h="", ph=""))
    return out


def day_bundle(conn, dt_id):
    dt = dt_row(conn, dt_id)
    if dt is None:
        return None
    day_start, clock = current_window(conn, dt_id)
    end = day_start + timedelta(days=1)
    live = clock["live"]
    src = "simulator" if live else "batch_demo"
    feeder = dt["feeder"]
    share = feeder["lane_share"]
    rd = conn.execute("select slot, load_kw, solar_kw, voltage_pu, grid_up from readings where dt_id=%s and source=%s and ts>=%s and ts<%s order by ts", (dt_id, src, day_start, end)).fetchall()
    readings = [None] * N
    for slot, load, pv, v, up in rd:
        readings[slot] = dict(load_kw=load, solar_kw=pv, voltage_pu=v, grid_up=bool(up))
    full = [r or dict(load_kw=None, solar_kw=None, voltage_pu=None, grid_up=None) for r in readings]
    have = [i for i, r in enumerate(readings) if r]
    # ---- B0 'do nothing' (computed from the readings, same arithmetic as the batch baseline)
    load = [x["load_kw"] for x in full]; pvv = [x["solar_kw"] for x in full]; upv = [x["grid_up"] for x in full]
    wo = dict(load=load, served=[None if u is None else (l if u else 0.0) for l, u in zip(load, upv)],
              unserved=[None if u is None else (0.0 if u else l) for l, u in zip(load, upv)], up=[None if u is None else int(u) for u in upv],
              grid=[None if u is None else ((l - p) if u else 0.0) for l, p, u in zip(load, pvv, upv)], pv=[None if u is None else (p if u else 0.0) for p, u in zip(pvv, upv)])
    wsum = None
    if have:
        wsum = common.b0_summary(_feeder_obj(dt), [load[i] for i in have], [pvv[i] for i in have], [upv[i] for i in have])
    # ---- per battery size
    sizes = {}
    crit_kw = None
    for size in SIZES:
        bs = conn.execute(
            "select slot,soc_kwh,batt_kw,reserve_kwh,grid_kw,served_kw,unserved_kw,crit_unserved_kw,pv_used_kw,dt_loading,v_min_pu,grid_up,shed,source,day_metrics "
            "from battery_state where dt_id=%s and battery_kwh=%s and ts>=%s and ts<%s order by ts", (dt_id, size, day_start, end)).fetchall()
        tr = {k: _arr() for k in ("load", "served", "unserved", "soc", "batt", "grid", "pv", "up", "crit_un", "shed", "source", "vmin", "dt_load", "reserve")}
        last_dm = None
        for slot, soc, bk, res, grid, served, un, cu, pvu, dl, vm, up, shed, source, dm in bs:
            tr["load"][slot] = load[slot]; tr["served"][slot] = served; tr["unserved"][slot] = un; tr["soc"][slot] = soc; tr["batt"][slot] = bk
            tr["grid"][slot] = grid; tr["pv"][slot] = pvu; tr["up"][slot] = int(bool(up)); tr["crit_un"][slot] = cu; tr["shed"][slot] = shed
            tr["source"][slot] = source; tr["vmin"][slot] = vm; tr["dt_load"][slot] = dl; tr["reserve"][slot] = res
            if dm:
                last_dm = dm
        sizes[str(size)] = dict(trace=tr, summary=_summary(tr, last_dm, wsum, feeder, share), health=_health(conn, dt_id, size),
                                ledger=_compact_ledger(conn, dt_id, size, day_start, live))
    entry = dict(id=dt_id, blurb=dt["blurb"], feeder=feeder, scenario=dt["scenario"], scenario_name=_scn_name(dt["scenario"]), installed_battery_kwh=dt["battery_kwh"],
                 sizes=sizes, without=wo, forecast=_forecast(conn, dt_id, day_start, full), clock=clock, day_start=day_start.astimezone(settings.IST).isoformat(), data_source=src,
                 crit_evening_kw=None)
    cr = conn.execute("select components->'crit' from readings where dt_id=%s and source=%s and ts>=%s and ts<%s and slot>=%s and slot<%s",
                      (dt_id, src, day_start, end, W0, W1)).fetchall()
    vals = [float(x[0]) for x in cr if x[0] is not None]
    entry["crit_evening_kw"] = float(np.mean(vals)) if vals else (feeder["critical_nodes"] and sum(n["night_kw"] for n in feeder["critical_nodes"]))
    if dt["config"].get("live"):
        r = conn.execute("select live from readings where dt_id=%s and live is not null order by ts desc limit 1", (dt_id,)).fetchone()
        entry["live"] = r and r[0]
    entry["gar_remaining"] = _gar_remaining(conn, dt_id, day_start, end)
    return entry


def _gar_remaining(conn, dt_id, day_start, end):
    out = dict(likely=_arr(), p80=_arr(), p90=_arr())
    for ts, a, b, c in conn.execute("select ts,likely_kwh,p80_kwh,p90_kwh from gap_at_risk where dt_id=%s and kind='remaining' and ts>=%s and ts<%s order by ts", (dt_id, day_start, end)):
        slot = int((ts - day_start).total_seconds() // (60 * settings.SLOT_MIN))
        out["likely"][slot], out["p80"][slot], out["p90"][slot] = a, b, c
    return out


def _scn_name(k):
    from setugrid.config import SCENARIOS
    if k == "LIVE":
        return "Live weather, Saharsa"
    return SCENARIOS[k].name


def _feeder_obj(dt):
    return common.feeder_from_row(dict(name=dt["name"], kva=dt["kva"], n_households=dt["n_households"], n_shops=dt["n_shops"], pv_kwp=dt["pv_kwp"]))


def _summary(tr, dm, wsum, feeder, share):
    """Per-size summary from a day's trace arrays (REST path). Same keys as the batch bundle's summary."""
    if dm is None:
        return None
    if "unserved_with_kwh" in dm:            # migrated batch-demo rows already store the finished summary
        return dm
    present = [i for i, x in enumerate(tr["soc"]) if x is not None]
    shed = np.array([tr["shed"][i] for i in present], float) if present else np.zeros((0, 4))
    dtl = [tr["dt_load"][i] for i in present]
    return summary_from(dm, wsum, max(dtl) if dtl else 0.0, [int(v) for v in shed.sum(0)] if len(shed) else [0, 0, 0, 0],
                        tr["soc"][W0], tr["reserve"][W0], len(present), feeder, share)


def summary_from(dm, wsum, peak_loading, lanes_shed, soc1730, reserve1730, steps, feeder, share):
    """THE summary function: used by the REST bundle (from arrays) and by the worker's step events (from running
    accumulators), so the live console and a page reload always agree."""
    un_with = dm["unserved_kwh"]
    un_wo = wsum["unserved_kwh"] if wsum else None
    return dict(
        unserved_with_kwh=un_with, unserved_without_kwh=un_wo,
        unserved_reduction_pct=(100 * (1 - un_with / un_wo)) if un_wo and un_wo > 0 else None,
        crit_outage_min_with=dm["crit_outage_min"], crit_outage_min_without=wsum["crit_outage_min"] if wsum else None,
        peak_dt_loading_with=peak_loading, peak_dt_loading_without=wsum["peak_dt_loading"] if wsum else None,
        hours_above_80_with=dm["hrs_above_80"], hours_above_80_without=wsum["hrs_above_80"] if wsum else None,
        min_voltage_pu=dm["vmin"], flex_shifted_kwh=dm["flex_out_kwh"], flex_shifted_kwh_per_household=dm["flex_out_kwh"] / feeder["n_households"],
        n_steps_optimiser=dm["n_opt"], n_steps_fallback=(dm["n_rules"] or 0) + (dm["n_safe"] or 0), n_guard_overrides=dm["n_override"],
        soc_at_1730=soc1730, reserve_at_1730=reserve1730, lanes_shed_steps=list(lanes_shed), lane_share=list(share),
        critical_protected=bool(dm["crit_outage_min"] <= 0.01), steps_so_far=steps)
