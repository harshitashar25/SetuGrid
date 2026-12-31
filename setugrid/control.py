"""Phase 3 - safety layer, fallback ladder and the append-only M&V ledger.

Fallback ladder:  1) LP optimiser  ->  2) rule-based time-of-day schedule  ->  3) hard-coded safe defaults.
Battery protection (`battery_guard`) is the FINAL, non-negotiable step: it runs after the ladder and
cannot be switched off by the optimiser.
"""
from __future__ import annotations
import hashlib, json, os
import numpy as np
from .config import BatterySpec, Feeder, DT_H, VOLL
from . import network


# ------------------------------------------------------------------ action container
def new_action(source="optimiser"):
    return dict(source=source, batt_kw=0.0, shed=np.zeros(4), curtail=np.zeros(4), flex_out=0.0, flex_in=0.0,
                flex_curtail=0.0, overrides=[], violations=[])


# ------------------------------------------------------------------ rung 2: rule-based schedule
def rule_based_action(feeder, bat, soc, hour, grid_up, net_kw, crit_kw, p_max, static_floor, lane_hist,
                      loads, out_remaining_h, pv_island_kw=0.0):
    """Time-of-day rules: charge 10:00-16:00, hold a static reserve, shave only above 80 % DT loading."""
    a = new_action("rules")
    eta = bat.eta_one_way
    if grid_up:
        if soc < bat.e_max - 0.5 and not (17.5 <= hour < 22.5 and soc >= static_floor):
            head = max(feeder.dt_stress_kw - net_kw, 0)
            a["batt_kw"] = -min(p_max, (bat.e_max - soc) / (eta * DT_H), head)
        elif 17.5 <= hour < 23 and soc > static_floor:
            a["batt_kw"] = min(p_max, max(net_kw - feeder.dt_stress_kw, 0), (soc - static_floor) * eta / DT_H)
    else:
        # island: ration what the battery can give over the assumed remaining outage
        ess, comf, flex = loads["ess"], loads["comf"], loads["flex"]
        share = np.array(feeder.lane_share)
        e_rem = max(soc - bat.e_min, 0) * eta
        e_nc = max(e_rem - crit_kw * 1.0, 0.0)            # keep 1 h of critical energy back
        allowed = min(p_max, crit_kw + e_nc / max(out_remaining_h, 0.25)) + pv_island_kw
        budget = allowed - crit_kw
        if budget >= ess + comf + flex:
            pass
        else:
            a["flex_curtail"] = flex                      # pumps / chargers first (smart plugs)
            if budget >= ess + comf:
                pass
            elif budget >= ess:
                a["curtail"][:] = 1.0 - (budget - ess) / max(comf, 1e-9)      # comfort devices next
            else:
                a["curtail"][:] = 1.0
                served = ess
                for l in np.argsort(lane_hist):           # then whole lanes, least-shed lane first
                    if served <= budget:
                        break
                    a["shed"][l] = 1.0; a["curtail"][l] = 0.0
                    served -= share[l] * ess
    return a


# ------------------------------------------------------------------ island ration: spend stored energy by expected value
def outage_survival(durations, elapsed, horizon=72, prior_weight=3.0):
    """P(the cut is still on h slots from now | it has already lasted `elapsed` slots), h = 0..horizon-1.

    durations: past cut lengths (slots) at this site. A small prior, 'a cut that lasted t lasts another t half the time',
    keeps the estimate sensible when few or no past cuts were this long."""
    el, h = max(int(elapsed), 1), np.arange(horizon)
    dur = np.sort(np.asarray(durations, float))
    at_risk = len(dur) - np.searchsorted(dur, el)
    still_on = len(dur) - np.searchsorted(dur, el + h)
    return (still_on + prior_weight * el / (el + h)) / (at_risk + prior_weight)


def value_island_action(feeder, bat, soc, p_max, now, ahead, pv_now, pv_ahead, survival, lane_hist, values, crit_weight=1.0):
    """Ration one 15-minute island step. Energy goes to a lower tier now only when that is worth more than keeping it for a
    higher tier later, weighted by the chance that the cut lasts that long (a newsvendor rule per tier).

    now: loads kW this slot; ahead: forecast loads kW [h >= 1]; survival: outage_survival()[1:]; values: Rs/kWh by tier,
    where values['priority'] is the blended value of the priority lane. crit_weight > 1 keeps more back for that lane."""
    a = new_action("optimiser")
    share = np.array(feeder.lane_share)
    v_crit, v_ess, v_comf = values["priority"] * crit_weight, values["essential"], values["comfort"]
    keep = lambda need: float(np.maximum(need - pv_ahead, 0).sum() * DT_H)
    keep_ess = keep(ahead["crit"] * (survival * v_crit >= v_ess))
    keep_comf = keep(ahead["crit"] * (survival * v_crit >= v_comf) + ahead["ess"] * (survival * v_ess >= v_comf))
    e_now = max(soc - bat.e_min, 0) * bat.eta_one_way + (pv_now - now["crit"]) * DT_H     # left after this slot's priority lane
    p_now = p_max + pv_now - now["crit"]
    room = max(min(p_now, (e_now - keep_ess) / DT_H), 0.0)
    # essential load: the set of lanes that uses the room best; near-ties go to the lanes that have waited longest
    sets = [np.array([(i >> l) & 1 for l in range(4)], float) for i in range(16)]
    kw = np.array([(share * x).sum() * now["ess"] for x in sets])
    best = kw[kw <= room + 1e-9].max()
    on = max((x for x, k in zip(sets, kw) if best - 0.08 * now["ess"] - 1e-9 <= k <= room + 1e-9), key=lambda x: (float((x * lane_hist).sum()), float((x * share).sum())))
    ess_kw, comf_kw = float((share * on).sum() * now["ess"]), float((share * on).sum() * now["comf"])
    a["shed"] = 1.0 - on
    room = max(min(p_now, (e_now - keep_comf) / DT_H) - ess_kw, 0.0)
    a["curtail"] = on * (1.0 - min(room / max(comf_kw, 1e-9), 1.0))
    a["flex_curtail"] = max(now["flex"] - max(room - comf_kw, 0.0), 0.0)
    a["batt_kw"] = now["crit"] + ess_kw + min(room, comf_kw + now["flex"]) - pv_now
    return a


# ------------------------------------------------------------------ what one more kWh is worth right now
def shortfall_price(un_crit, un_ess, un_comf, crit_fraction):
    """Rs/kWh that one more kWh in this step would have saved: the value of the highest-valued demand left unmet, 0 when
    nothing was. This is the dual of the one-step problem "serve the most valuable demand with the energy supplied", so it
    holds shortfall alone, unlike the dual of the planning LP, which also carries the tariff, wear and reserve terms."""
    blend = crit_fraction * VOLL["critical"] + (1 - crit_fraction) * VOLL["essential"]
    return float(next((v for v, u in ((blend, un_crit), (VOLL["essential"], un_ess), (VOLL["comfort"], un_comf)) if u > 1e-6), 0.0))


# ------------------------------------------------------------------ a utility's load limit or shed request
def apply_demand_event(a, bat: BatterySpec, soc, p_max, loads, pv_kw, lane_share, lane_hist, limit_kw=None, shed_lanes=0, hold_h=1.0):
    """Fit an action under an event while the grid is up. Returns a changed copy; the priority lane is never shed.

    A shed request sheds at least that many ordinary lanes, those that have waited least first. A load limit is met by discharging
    the battery down to the critical-hold floor, then by shedding lanes until the grid import fits. The optimiser does not plan
    ahead for events: this is a constraint applied to each step as it happens."""
    a = dict(a, shed=np.array(a["shed"], float))
    order = np.argsort(lane_hist)                             # least shed so far goes first
    for i in order[:shed_lanes]:
        a["shed"][i] = 1.0
    if limit_kw is None:
        return a

    def import_kw():
        on = 1.0 - np.clip(a["shed"], 0, 1)
        served = loads["crit"] + float((lane_share * on).sum()) * (loads["ess"] + loads["comf"]) + loads["flex"]
        return served - pv_kw - a["batt_kw"]

    floor = bat.e_min + loads["crit"] * hold_h / bat.eta_one_way
    room = min(p_max, max(soc - floor, 0.0) * bat.eta_one_way / DT_H)
    a["batt_kw"] = max(a["batt_kw"], min(a["batt_kw"] + max(import_kw() - limit_kw, 0.0), room))
    for i in order:
        if import_kw() <= limit_kw + 1e-9:
            break
        a["shed"][i] = 1.0
    return a


# ------------------------------------------------------------------ rung 3: safe defaults
def safe_default_action(grid_up, soc=None, bat=None, p_max=0.0):
    """Hard-coded safe state: priority lane islanded on outage; otherwise only a gentle (0.25C) top-up charge."""
    a = new_action("safe")
    if grid_up and soc is not None and soc < bat.e_max * 0.9:
        a["batt_kw"] = -min(0.25 * p_max, 10.0)
    if not grid_up:
        a["shed"][:] = 1.0              # critical (priority) lane only
        a["flex_curtail"] = 1e9
    return a


# ------------------------------------------------------------------ final check: battery protection
def battery_guard(a, bat: BatterySpec, soc, p_max, crit_kw, grid_up, hold_h=1.0, hold_guard_h=0.5):
    """Clip any command to the battery's safe envelope. Returns (action, list_of_override_reasons).

    This is a hard override of the optimiser's output, not a preference. It enforces:
      * inverter power limit (incl. thermal derate)         * SoC window [10 %, 95 %]
      * critical-hold floor in grid-connected mode (hold_h of critical load never discharged away)
      * in island mode >= hold_guard_h of critical load energy is kept: non-critical demand is shed first
    """
    eta = bat.eta_one_way
    reasons = []
    b = a["batt_kw"]
    if grid_up:
        if b > p_max + 1e-9:
            b = p_max; reasons.append("power_limit_discharge")
        if b < -p_max - 1e-9:
            b = -p_max; reasons.append("power_limit_charge")
        if b > 0:
            floor = bat.e_min + crit_kw * hold_h / eta
            allowed = max(soc - floor, 0) * eta / DT_H
            if b > allowed + 1e-9:
                b = allowed; reasons.append("critical_hold_floor")
            if soc - b * DT_H / eta < bat.e_min - 1e-9:
                b = max((soc - bat.e_min) * eta / DT_H, 0); reasons.append("soc_min")
        if b < 0:
            room = (bat.e_max - soc) / (eta * DT_H)
            if -b > room + 1e-9:
                b = -max(room, 0); reasons.append("soc_max")
    a = dict(a); a["batt_kw"] = b
    a["overrides"] = list(a["overrides"]) + reasons
    return a, reasons


def island_dispatch(feeder, bat, soc, p_max, crit_kw, loads, shed, curtail, flex_curtail, lane_hist, hold_guard_h=0.5,
                    pv_kw=0.0):
    """pv_kw: rooftop PV allowed to run behind the open transfer switch (0 = PV trips off, the conventional case).
    Physical island supply: battery (plus pv_kw) feeds critical + whatever else fits. Returns served power
    and the (possibly increased) shedding. Priority: flex -> comfort devices -> lanes (rotation) -> critical."""
    eta = bat.eta_one_way
    share = np.array(feeder.lane_share)
    ess, comf, flex = loads["ess"], loads["comf"], loads["flex"]
    shed = shed.copy(); curtail = curtail.copy(); flex_curtail = float(flex_curtail)
    e_avail = max(soc - bat.e_min, 0) * eta
    p_av = min(p_max, e_avail / DT_H) + pv_kw
    # protect >= hold_guard_h of critical energy beyond this step
    p_noncrit_cap = min(p_av, max(e_avail - crit_kw * hold_guard_h, 0) / DT_H + pv_kw)
    p_noncrit_cap = max(p_noncrit_cap, crit_kw)    # never plan below critical demand itself
    reasons = []

    def demand():
        fx = max(flex - flex_curtail, 0)
        lane = share * (ess * (1 - shed) + comf * np.clip(1 - shed - curtail, 0, 1))
        return crit_kw + fx + lane.sum()

    if demand() > p_noncrit_cap + 1e-9:
        flex_curtail = flex; reasons.append("island_flex_cut")
    if demand() > p_noncrit_cap + 1e-9:
        curtail = np.where(shed < 1, 1.0 - shed, 0.0); reasons.append("island_comfort_cut")
    if demand() > p_noncrit_cap + 1e-9:
        for l in np.argsort(lane_hist):       # least-shed lane is shed first (rotation)
            if demand() <= p_noncrit_cap + 1e-9:
                break
            shed[l] = 1.0; curtail[l] = 0.0
        reasons.append("island_lane_shed")
    d = demand()
    crit_served = crit_kw
    if d > p_av + 1e-9:                         # even critical does not fit: battery empty / limit
        crit_served = max(p_av - (d - crit_kw), 0.0)
        d = p_av
        reasons.append("critical_unserved")
    return dict(shed=shed, curtail=curtail, flex_curtail=flex_curtail, served_kw=d, crit_served=crit_served,
                reasons=reasons)


# ------------------------------------------------------------------ plan check (LinDistFlow + DT)
def check_action(feeder, loads, pv_kw, a, grid_up, bat_kw, shed, curtail, flex_curtail,
                 pv_island_kw=0.0, q_inj_kvar=0.0):
    share = np.array(feeder.lane_share)
    fx = max(loads["flex"] - flex_curtail - a["flex_out"] + a["flex_in"], 0)
    lane = share * (loads["ess"] * (1 - shed) + loads["comf"] * np.clip(1 - shed - curtail, 0, 1) + fx)
    pv_l = share * (pv_kw if grid_up else pv_island_kw)
    flow = network.lindistflow(feeder, lane, pv_l, bus_load_kw=loads["crit"], bus_inj_kw=bat_kw, islanded=not grid_up,
                               bus_q_inj_kvar=q_inj_kvar)
    return flow, network.check_limits(feeder, flow)


# ------------------------------------------------------------------ append-only M&V ledger
class Ledger:
    """Append-only, hash-chained log of planned vs executed actions (tamper-evident)."""

    def __init__(self, path=None, keep=True):
        self.path, self.keep, self.rows, self.prev = path, keep, [], "0" * 16
        self.n = 0
        if path:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "w").close()

    def append(self, rec: dict):
        rec = dict(rec); rec["prev"] = self.prev
        s = json.dumps(rec, sort_keys=True, default=_jd)
        self.prev = hashlib.sha256(s.encode()).hexdigest()[:16]
        rec["hash"] = self.prev
        self.n += 1
        if self.keep:
            self.rows.append(rec)
        if self.path:
            with open(self.path, "a") as f:
                f.write(json.dumps(rec, sort_keys=True, default=_jd) + "\n")
        return rec

    @staticmethod
    def verify(path):
        prev = "0" * 16
        for line in open(path):
            rec = json.loads(line); h = rec.pop("hash")
            if rec["prev"] != prev:
                return False
            if hashlib.sha256(json.dumps(rec, sort_keys=True, default=_jd).encode()).hexdigest()[:16] != h:
                return False
            prev = h
        return True


def _jd(o):
    if isinstance(o, (np.floating, np.integer)):
        return o.item()
    if isinstance(o, np.ndarray):
        return np.round(o, 3).tolist()
    return str(o)
