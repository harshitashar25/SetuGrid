"""One made-up, already settled sharing day per demo feeder, so the Sharing view has something to show before a live day ends.

Nothing here is typed in by hand: a simulated day with an evening cut goes through the same forecast, allowance, usage, routing,
pricing and settlement functions as the running application. It is marked source='synthetic_seed' and kept out of live totals.
"""
from __future__ import annotations

from datetime import datetime, time as dtime, timedelta

from . import db, settings, settlement, setushare, sharing
from setugrid import demo, export, sim
from setugrid.config import SCENARIOS, SLOTS_PER_DAY as N, EVENING_START as W0, EVENING_END as W1

SOURCE = "synthetic_seed"
SOURCE_DAY = (settings.BATCH_DEMO_DAY - timedelta(days=30)).date()       # well before anything the application writes itself
CUTS = ((76, 8, True), (72, 16, True), (68, 28, False))                  # (start slot, slots, announced); longer until there is a shortfall


def _simulate(dt, cut, cfg, kn):
    data = demo.demo_data(dt["scenario"], dt["seed"], dt["feeder"], cut)
    steps = [s for s in sim.simulate_iter(data, demo.N_WARM, 1, cfg, kn, seed=dt["seed"], feeder=dt["feeder"]) if s["live"]]
    prices = [s["shadow_price_rs_per_kwh"] for s in steps[W0:W1] if s["source"] == "optimiser" and s["shadow_price_status"] == "valid"]
    return data, steps, (sum(prices) / len(prices) if prices else 0.0)


def seed(conn, dt, cfg):
    """dt: dict(id, feeder, scenario, seed); cfg: the controller options for its installed battery. Returns the settlement, or None."""
    dt_id, feeder, size = dt["id"], dt["feeder"], cfg["battery_kwh"]
    if conn.execute("select 1 from share_settlements where dt_id=%s and source=%s", (dt_id, SOURCE)).fetchone():
        return None
    kn = sim.make_knowledge(SCENARIOS[dt["scenario"]], 9100, feeder)
    for cut in CUTS:
        data, steps, rate = _simulate(dt, cut, cfg, kn)
        forecast = export._day_forecast(data, kn, demo.N_WARM, feeder, cut, rng_seed=dt["seed"])
        gap = max(0.0, float(forecast["gar_window_net_of_battery_kwh"].get(str(size), {}).get("p80", 0.0)))
        if rate > 0 and gap > 0:
            break
    households = setushare.synthetic_households(dt_id, feeder.n_households, dt["seed"])
    budget = setushare.forecast_household_budget_kwh(forecast["load"]["q50"], slot_hours=settings.SLOT_MIN / 60)
    days = (SOURCE_DAY, SOURCE_DAY + timedelta(days=1))                  # released on the first, routed into the second
    with conn.transaction():
        allowances = {}
        for day in days:
            allowances[day] = setushare.generate_entitlements(households, day, budget, eligible_forecast_gap_kwh=gap)
            sharing.save_entitlements(conn, dt_id, households, day, allowances[day])
            start = datetime.combine(day, dtime.min, tzinfo=settings.IST)
            for i, step in enumerate(steps):
                ts = start + timedelta(minutes=settings.SLOT_MIN * i)
                conn.execute("insert into share_price_intervals(dt_id,battery_kwh,ts,shadow_price_rs_per_kwh,status,source,is_authoritative,is_synthetic) "
                             "values (%s,%s,%s,%s,%s,%s,true,true) on conflict do nothing",
                             (dt_id, size, ts, step["shadow_price_rs_per_kwh"], step["shadow_price_status"], step["source"]))
                conn.execute("insert into battery_state(dt_id,battery_kwh,ts,slot,soc_kwh,batt_kw,pv_used_kw,grid_up,source) values (%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                             "on conflict do nothing", (dt_id, size, ts, i, step["soc"], step["executed_batt_kw"], step["pv_used"], step["up"], step["source"]))
        used = {}
        for i, step in enumerate(steps):
            ts = datetime.combine(SOURCE_DAY, dtime.min, tzinfo=settings.IST) + timedelta(minutes=settings.SLOT_MIN * i)
            loads = step["loads"]
            usage = setushare.disaggregate_household_usage(households, allowances[SOURCE_DAY]["entitlements"],
                                                           **{f"{k}_kwh": max(0.0, float(loads[v])) * settings.SLOT_MIN / 60
                                                              for k, v in (("essential", "ess"), ("comfort", "comf"), ("flex", "flex"))})
            sharing.save_usage(conn, dt_id, ts, SOURCE_DAY, usage)
            for row in usage:
                used.setdefault(row["household_id"], {"comfort_kwh": 0.0})["comfort_kwh"] += row["comfort_kwh"]
        route = setushare.route_released_comfort(allowances[SOURCE_DAY]["entitlements"], used, gap, target_day=days[1])
        sharing.save_route(conn, dt_id, SOURCE_DAY, days[1], route)
        return settlement.settle(conn, dt_id, SOURCE_DAY, f"seed-{dt_id}-{SOURCE_DAY.isoformat()}", [], "system", "system", source=SOURCE)
