"""Questions a sceptical engineer would ask, answered on the same measured cuts as the replay.

  python -m setugrid.stress      -> out/stress.json

* sizing       : what a bigger battery buys at each site, and the size with the best net benefit
* wrong_history: the ration rule fed cut lengths 3x too long or 3x too short
* demand       : the modelled demand 25 % lower or higher (demand is the main thing we have not measured)
* availability : the kit out of service for part of the year
* battery_life : the benefit-cost ratio at 5, 7 and 10 years, and at the life this much cycling allows an LFP battery
* carbon       : net CO2 during cuts (against diesel) and from shifting solar-hour energy to the evening, kept separate
The sweeps use the ration rule with rule-based charging, which matches the full controller on value lost and solves no LP, so they are quick.
Emissions are those of the LP controller SetuGrid runs (one extra run), because only it moves energy while the grid is up.
Supply on/off and weather are measured; demand, solar, battery and network are modelled; costs and value of lost load are assumptions.
"""
from __future__ import annotations
import json, os, sys, time
from multiprocessing import Pool
import numpy as np

from . import economics, forecast as F, outage_models as OM, replay as R, sim, sustainability as SU
from .config import RN1, BatterySpec, BATTERY_SIZES, VOLL
from .fetch_real import SITES

TIERS = tuple(R.TIER)
KEEP = ("unserved_kwh", "crit_outage_min", *TIERS, "batt_throughput_kwh", "pv_island_kwh", "energy_err",
        "cut_solar_kwh", "cut_grid_kwh", "shift_kwh", "other_dis_kwh")
DEMAND = (0.75, 1.0, 1.25)
LIFE_YEARS = (5, 7, 10)
HISTORY = {"3x_too_short": 1 / 3, "3x_too_long": 3.0}


def cfg(kwh=30, value=True, **kw):
    c = dict(kind="RULES", battery_kwh=kwh, island_pv=True, island_pv_max_kw=BatterySpec(kwh).island_pv_max_kw, cap_kvar=15, **kw)
    return dict(c, island_policy="value") if value else c


def _unit(job):
    key, d0 = job
    data = R.load_site(key)
    kn = sim.Knowledge(OM.fit_default(data["events"], data["regime"], d0 - 1), F.residual_library(data, max(F.LAG + 3, d0 - 71), d0 - 1, feeder=RN1), rolls_daily=True)
    avg = lambda rows: {k: float(np.mean([x.get(k, 0.0) for x in rows])) for k in KEEP}
    fc, out = {}, {}
    run = lambda c, dat=data, cache=fc: avg(sim.simulate(dat, d0, R.BLOCK_DAYS, c, kn, seed=d0, fc_cache=cache, bank_cache={})["metrics"])
    for kwh in BATTERY_SIZES:
        out[f"size_{kwh}"] = run(cfg(kwh))
    out["controller_30"] = run(R.CONFIGS[R.HEADLINE], cache={})                # the frozen LP controller, for what it does with the battery
    for name, x in HISTORY.items():
        out[f"history_{name}"] = run(cfg(cut_length_scale=x))
    for m in DEMAND:
        dat = dict(data, **{c: data[c] * m for c in sim.COMPS})
        cache = {}
        out[f"b0_{m}"] = avg(sim.run_b0(dat, d0, R.BLOCK_DAYS))
        out[f"demand_{m}"] = run(cfg(), dat, cache)
        out[f"rules_{m}"] = run(cfg(value=False), dat, cache)
    return key, d0, out


def replay_at_cycle_life(replay):
    """The replay's own payback figures, restated for the life its own cycling allows (pays the battery off sooner; nothing else changes)."""
    usable, out = BatterySpec(30).usable, {}
    for k, s in replay["sites"].items():
        cycles = s["sustainability"]["battery_cycles_yr"]
        out[k] = dict(cycles_yr=cycles)
        for case, rating in SU.LFP_CYCLE_LIFE.items():
            years = SU.life_years(cycles, 30, usable, rating)
            by_price = {}
            for price, value_ in s["bcr_central_by_kit_price_rs"].items():
                extra = R.extra_hardware_rs(R.CONFIGS[R.HEADLINE], float(price))
                yearly = lambda life: economics.cost_model(30, dict(economics.ASSUMPTIONS, battery_life_y=life), extra)["annual_gross_rs"]
                by_price[price] = value_ * yearly(economics.ASSUMPTIONS["battery_life_y"]) / yearly(years)
            out[k][case] = dict(life_y=years, bcr_by_kit_price_rs=by_price)
    return out


def derived_life(option, kwh, extra):
    """Life this much cycling allows, and the benefit-cost ratio if the battery is paid off over that life."""
    out = dict(cycles_yr=option["cycles_yr"])
    for case, rating in SU.LFP_CYCLE_LIFE.items():
        years = SU.life_years(option["cycles_yr"], kwh, BatterySpec(kwh).usable, rating)
        cost = economics.cost_model(kwh, dict(economics.ASSUMPTIONS, battery_life_y=years), extra)["annual_gross_rs"]
        out[case] = dict(life_y=years, annual_cost_rs=cost, bcr=option["annual_benefit_rs"] / cost)
    return out


def carbon_account(m, b0, eta_rt):
    """A year of the 30 kWh system's CO2, by category (positive = avoided). No kWh is counted twice."""
    served = 365 * (b0["unserved_kwh"] - m["unserved_kwh"])
    delivered = m["cut_solar_kwh"] + m["cut_grid_kwh"]
    cuts = SU.cut_co2(served, served * m["cut_solar_kwh"] / delivered if delivered > 0 else 0.0, eta_rt)
    shifted, other = 365 * m["shift_kwh"], 365 * m["other_dis_kwh"]
    shift = {case: SU.shift_co2(shifted, eta_rt, case) for case in SU.SHIFT_EF}
    losses = SU.other_discharge_co2(other, eta_rt)
    return dict(served_in_cuts_kwh_yr=served, cuts=cuts, shifted_kwh_yr=shifted, kg_shift=shift, other_discharge_kwh_yr=other,
                kg_other_discharge=losses, kg_net={case: cuts["kg_net"] + shift[case] + losses for case in SU.SHIFT_EF})


def value(m):
    return sum(VOLL[v] * m[k] for k, v in R.TIER.items())


def derive(out):
    """Figures that follow from the simulated averages. `python -m setugrid.stress --derive` refreshes them without simulating again."""
    a30, bat = economics.cost_model(30, extra_hw_rs=R.extra_hardware_rs(cfg()))["annual_gross_rs"], BatterySpec(30)
    out["bcr_30kwh_by_demand"] = {k: {str(m): 365 * (s[f"b0_{m}"]["value_lost_rs"] - s[f"demand_{m}"]["value_lost_rs"]) / a30 for m in DEMAND} for k, s in out["sites"].items()}
    crit = R.load_site(next(iter(SITES)))["crit"]
    extra = R.extra_hardware_rs(cfg())
    for s in out["sizing"].values():
        for o in s["options"]:
            o["at_cycle_life"] = derived_life(o, o["battery_kwh"], extra)
        best = max(s["options"], key=lambda o: o["annual_benefit_rs"] - o["at_cycle_life"]["low"]["annual_cost_rs"])
        s["best_kwh_at_cycle_life"] = best["battery_kwh"] if best["annual_benefit_rs"] > best["at_cycle_life"]["low"]["annual_cost_rs"] else None
    with open(os.path.join(R.ROOT, "out", "replay.json"), encoding="utf-8") as f:
        out["replay_at_cycle_life"] = replay_at_cycle_life(json.load(f))
    out["crit_peak_kw"] = float(crit.max())
    out["priority_hold_h"] = float(bat.usable * bat.eta_one_way / crit.mean())
    return out


def save(out):
    with open(os.path.join(R.ROOT, "out", "stress.json"), "w") as f:
        json.dump(derive(out), f, indent=1)


def main():
    t0, sites, blocks = time.time(), list(SITES), R.test_blocks()
    with Pool(min(5, os.cpu_count() or 2)) as p:
        rows = p.map(_unit, [(k, d) for d in blocks for k in sites], chunksize=1)
    names = list(rows[0][2])
    site = {k: {n: {m: float(np.mean([o[n][m] for s, _, o in rows if s == k])) for m in KEEP} for n in names} for k in sites}
    pooled = {n: {m: float(np.mean([site[k][n][m] for k in sites])) for m in KEEP} for n in names}
    for t in (*site.values(), pooled):
        for m in t.values():
            m["value_lost_rs"] = value(m)
    extra = R.extra_hardware_rs(cfg())
    sizing = {}
    for k in sites:
        b0, opts = site[k]["b0_1.0"], []
        for kwh in BATTERY_SIZES:
            m, cost = site[k][f"size_{kwh}"], economics.cost_model(kwh, extra_hw_rs=extra)
            gain = 365 * (b0["value_lost_rs"] - m["value_lost_rs"])
            opts.append(dict(battery_kwh=kwh, annual_cost_rs=cost["annual_gross_rs"], capex_rs=cost["capex_rs"], annual_benefit_rs=gain, bcr=gain / cost["annual_gross_rs"],
                             net_benefit_rs=gain - cost["annual_gross_rs"], **{q: m[q] for q in ("unserved_kwh", "crit_outage_min", "pv_island_kwh")},
                             cycles_yr=365 * m["batt_throughput_kwh"] / 2 / BatterySpec(kwh).usable))
        best = max(opts, key=lambda o: o["net_benefit_rs"])
        sizing[k] = dict(name=SITES[k][1], options=opts, best_kwh=best["battery_kwh"] if best["net_benefit_rs"] > 0 else None)
    avail = {k: {str(a): (a * sizing[k]["options"][0]["annual_benefit_rs"]) / sizing[k]["options"][0]["annual_cost_rs"] for a in (1.0, 0.95, 0.9, 0.8)} for k in sites}
    life = {k: {str(y): sizing[k]["options"][0]["annual_benefit_rs"] / economics.cost_model(30, dict(economics.ASSUMPTIONS, battery_life_y=y), extra)["annual_gross_rs"]
                for y in LIFE_YEARS} for k in sites}
    derived = {k: derived_life(sizing[k]["options"][0], 30, extra) for k in sites}
    eta_rt = BatterySpec(30).eta_one_way ** 2
    carbon = {k: carbon_account(site[k]["controller_30"], site[k]["b0_1.0"], eta_rt) for k in sites}                 # the controller SetuGrid runs
    carbon_rules = {k: carbon_account(site[k]["size_30"], site[k]["b0_1.0"], eta_rt) for k in sites}                # ration rule, rule-based charging
    out = dict(carbon=carbon, carbon_rule_charging=carbon_rules, bcr_30kwh_by_battery_life=life, bcr_30kwh_at_cycle_life=derived, pooled=pooled, sites=site, sizing=sizing, bcr_30kwh_by_availability=avail,
               meta=dict(n_site_days=len(rows) * R.BLOCK_DAYS, grid_ef=SU.GRID_EF, diesel_kg_per_kwh=SU.DIESEL_KG_PER_KWH,
                         lfp_cycle_life=SU.LFP_CYCLE_LIFE, rated_dod=SU.RATED_DOD, shift_ef=SU.SHIFT_EF, note="Measured cuts and weather; modelled demand, solar, battery and network; assumed costs and value of lost load."))
    save(out)
    for n in names:
        print(f"{n:24}" + "  ".join(f"{q} {pooled[n][q]:8.1f}" for q in ("unserved_kwh", "crit_outage_min", "tier_ess_kwh", "value_lost_rs")))
    for k, v in sizing.items():
        print(k, "best", v["best_kwh"], [(o["battery_kwh"], round(o["bcr"], 2), round(o["net_benefit_rs"] / 1e5, 2), round(o["crit_outage_min"], 1)) for o in v["options"]])
    print(f"wrote out/stress.json in {time.time() - t0:.0f}s, worst energy-balance error {max(m['energy_err'] for m in pooled.values()):.1e} kWh")


if __name__ == "__main__":
    if "--derive" in sys.argv:
        save(json.load(open(os.path.join(R.ROOT, "out", "stress.json"))))
    else:
        main()
