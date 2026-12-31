"""One cut, step by step, with the real control functions. Reference for the website's outage simulator (dashboard/assets/island.js).

The same daily profile is used as forecast and as actual demand; the length of the cut is what the controller does not know.
"""
from __future__ import annotations
import numpy as np

from . import control as C, datagen
from .config import RN1, BatterySpec, VOLL, SLOTS_PER_DAY as N, DT_H

TIERS = ("crit", "ess", "comf", "flex")


def run(day, start, length, durations, kwh=30, soc_frac=0.95, controller="setugrid", solar=True, crit_weight=1.0, feeder=RN1):
    """day: 96-slot kW profiles for TIERS and pv. controller: setugrid | rules | safe (controller lost) | none (no battery)."""
    bat, share = BatterySpec(kwh), np.array(feeder.lane_share)
    soc, hist, rows = max(bat.cap_kwh * soc_frac, bat.e_min), np.zeros(4), []
    frac, pmax = datagen.critical_voll_fraction(feeder), bat.p_max
    at = lambda k, i: float(day[k][i % N])
    for i in range(length):
        g, s = start + i, (start + i) % N
        now = {k: at(k, g) for k in TIERS}
        surv = C.outage_survival(durations, i + 1)
        if controller == "none":
            rows.append(dict(slot=s, load=sum(now.values()), crit=0.0, ess=0.0, comf=0.0, soc=0.0, pv=0.0, lanes=[0, 0, 0, 0], crit_min=15, on_1h=float(surv[4])))
            continue
        cap = min(pmax, bat.island_pv_max_kw) if solar else 0.0
        pv = min(at("pv", g), cap) * (2 / 3 if i == 0 else 1.0)
        if controller == "setugrid":
            cf = frac[s]
            v = dict(priority=cf * VOLL["critical"] + (1 - cf) * VOLL["essential"], essential=VOLL["essential"], comfort=VOLL["comfort"])
            ahead = {k: np.array([at(k, g + h) for h in range(1, 72)]) for k in TIERS}
            pv_ahead = np.minimum([at("pv", g + h) for h in range(1, 72)], cap)
            a = C.value_island_action(feeder, bat, soc, pmax, now, ahead, pv, pv_ahead, surv[1:], hist, v, crit_weight)
        elif controller == "rules":
            a = C.rule_based_action(feeder, bat, soc, s * DT_H, False, 0.0, now["crit"], pmax, 0.0, hist, now, max(3, 6 - i - 1) * DT_H, pv_island_kw=pv)
        else:
            a = C.safe_default_action(False)
        r = C.island_dispatch(feeder, bat, soc, pmax, now["crit"], now, a["shed"], a["curtail"], a["flex_curtail"], hist, pv_kw=pv)
        shed, cur = r["shed"], r["curtail"]
        ess = float((share * now["ess"] * (1 - shed)).sum())
        comf = float((share * now["comf"] * np.clip(1 - shed - cur, 0, 1)).sum()) + max(now["flex"] - min(r["flex_curtail"], now["flex"]), 0.0)
        b = r["crit_served"] + ess + comf - pv
        if b < 0:
            b = -min(-b, pmax, max(bat.e_max - soc, 0) / (bat.eta_one_way * DT_H))
        soc = min(max(soc - (b * DT_H / bat.eta_one_way if b > 0 else b * bat.eta_one_way * DT_H), bat.e_min), bat.e_max)
        hist = hist + ((now["ess"] + now["comf"]) * shed + now["comf"] * cur) * DT_H
        rows.append(dict(slot=s, load=sum(now.values()), crit=r["crit_served"], ess=ess, comf=comf, soc=soc, pv=r["crit_served"] + ess + comf - b,
                         lanes=[int(x < 0.5) for x in shed], crit_min=15 if now["crit"] - r["crit_served"] > 1e-6 else 0, on_1h=float(surv[4])))
    return rows


def inputs():
    """What the simulator page needs for each site: past cut lengths (measured) and an average day of demand and solar (modelled)."""
    from .fetch_real import SITES
    from .replay import load_site
    out = {}
    for key in SITES:
        d = load_site(key)
        dur, n = np.unique([e["dur"] for e in d["events"]], return_counts=True)
        out[key] = dict(name=SITES[key][1], cuts=[[int(a), int(b)] for a, b in zip(dur, n)], day={k: [round(float(x), 2) for x in d[k].mean(0)] for k in (*TIERS, "pv")})
    return dict(sites=out, crit_frac=[round(float(x), 4) for x in datagen.critical_voll_fraction(RN1)], lane_share=list(RN1.lane_share), voll=VOLL,
                note="Cut lengths are measured (Prayas ESMI 2017-18). Demand and solar are the modelled average day of that year.")


if __name__ == "__main__":
    import json, os
    from .replay import ROOT
    with open(os.path.join(ROOT, "out", "island_inputs.json"), "w") as f:
        json.dump(inputs(), f, separators=(",", ":"))
    print("wrote out/island_inputs.json")
