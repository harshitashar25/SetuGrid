"""Phase 3/4 - day simulator: the 15-minute control loop (Sense -> Forecast & Risk -> Decide -> Check -> Act ->
Report) plus the B0 'do nothing' baseline and the B2H static-reserve baseline.

Everything runs on SYNTHETIC data.
"""
from __future__ import annotations
import time
import numpy as np
from dataclasses import dataclass

from .config import (RN1, Feeder, BatterySpec, Scenario, SLOTS_PER_DAY as N, DT_H, EVENING_START as W0,
                     EVENING_END as W1, VOLL)
from . import forecast as F, datagen, optimizer as O, control as C, network, outage_models as OM, stored_value as SV, sustainability as SU

COMPS = ("crit", "ess", "comf", "flex")
PRICE_TOD = np.array([1.0] * 24)
PRICE_TOD[6:10] = 1.5; PRICE_TOD[10:15] = 0.3; PRICE_TOD[15:17] = 1.5; PRICE_TOD[17:23] = 3.0
PRICE_TOD[15] = 0.9
CAP_LOSS_KW_PER_KVAR = 0.0005  # dielectric + discharge-resistor loss of an LT capacitor (ASM)
TARIFF_RS = 7.0               # Rs/kWh that PRICE_TOD multiplies, for the reported energy cost (ASM)
RISK_LOOK = 24                # slots (6 h) of look-ahead when risk_window='all'


def _price_for_action(plan, source):
    """Use a balance dual only for an accepted optimizer action; fallbacks are unpriced."""
    if source != "optimiser":
        return None, "unpriced_fallback"
    if plan is None or not plan.ok:
        return None, "unpriced_solver"
    prices = plan.shadow_price_rs_per_kwh
    if plan.shadow_price_status != "valid" or prices is None or len(prices) == 0:
        return None, "unpriced_dual"
    value = float(prices[0])
    if not np.isfinite(value):
        return None, "unpriced_dual"
    return value, "valid"


@dataclass
class Knowledge:
    """What the edge gateway has learned about its feeder before the test period (P0 shadow-mode analogue)."""
    risk: F.RiskModel                # any outage model with sample_masks() and durations(); see outage_models
    lib: tuple
    start_rate: np.ndarray = None    # cuts starting per 15-minute slot of the day; needed only by cfg["reserve"]
    rolls_daily: bool = False        # True when the outage model's record shares day numbers with the data being run


def make_knowledge(sc: Scenario, seed: int, feeder: Feeder = RN1) -> Knowledge:
    hist = datagen.build_scenario_days(sc, seed, 70, feeder)
    lib = F.residual_library(hist, F.LAG + 3, 70, feeder=feeder)
    oh = datagen.build_scenario_history(sc, seed + 1)
    return Knowledge(OM.fit_default(oh["events"], oh["regime"], oh["n_days"]), lib, SV.start_rate(oh["events"], oh["n_days"]))


# --------------------------------------------------------------------------- baselines
def run_b0(data, n_warm, n_eval, feeder=RN1):
    """B0: do nothing. No battery, rooftop PV trips off in an outage -> supply = grid only."""
    crit_frac = datagen.critical_voll_fraction(feeder)
    out = []
    for i in range(n_eval):
        d = n_warm + i
        tot = sum(data[c][d] for c in COMPS)
        up = data["grid_up"][d]
        net = (tot - data["pv"][d]) * up
        un_crit = data["crit"][d] * ~up * DT_H
        m = dict(
            unserved_kwh=float((tot * ~up).sum() * DT_H),
            tier_crit_kwh=float((un_crit * crit_frac).sum()),
            tier_ess_kwh=float((data["ess"][d] * ~up * DT_H).sum() + (un_crit * (1 - crit_frac)).sum()),
            tier_comf_kwh=float(((data["comf"][d] + data["flex"][d]) * ~up * DT_H).sum()),
            crit_outage_min=float((~up).sum() * 15), hrs_above_80=float((net > feeder.dt_stress_kw).sum() * DT_H),
            hrs_above_90=float((net > feeder.dt_limit_kw).sum() * DT_H), peak_kw=float(net.max()),
            served_kwh=float((tot * up).sum() * DT_H), load_kwh=float(tot.sum() * DT_H),
            energy_cost_rs=float((np.maximum(net, 0) * np.repeat(PRICE_TOD, 4)).sum() * DT_H * TARIFF_RS))
        out.append(m)
    return out


# --------------------------------------------------------------------------- SetuGrid / B2H controller loop
def simulate(*args, **kwargs):
    """Batch entry point (unchanged behaviour): run every step and return the result dict."""
    gen = simulate_iter(*args, **kwargs)
    while True:
        try:
            next(gen)
        except StopIteration as stop:
            return stop.value


def next_soc(soc, batt_kw, battery, hours=DT_H):
    """Stored energy (kWh) after `batt_kw` for one step: + discharges, - charges, with the one-way efficiency."""
    eta = battery.eta_one_way
    return soc - batt_kw * hours / eta if batt_kw > 0 else soc - batt_kw * eta * hours


def simulate_iter(data, n_warm, n_eval, cfg, kn: Knowledge, seed=0, feeder: Feeder = RN1, ledger=None, trace=False,
                  observe=None, fc_cache=None, bank_cache=None, want_gar=False):
    """Generator form of the control loop: executes ONE 15-minute step per next() and yields a per-step record; the
    final result dict is the generator's return value. The loop body is the batch prototype's, unchanged.

    cfg: kind in {'SG','B2H','RULES'}, battery_kwh, conf (GaR level), hold_h, static_reserve.
    Options added for the real-outage replay (all default off, which reproduces earlier results exactly):
      island_pv   : solar-assisted islanding. The battery inverter forms the local grid behind the open transfer switch and
                    rooftop PV reconnects, capped at the inverter rating, after a 5-minute reconnection delay.
      island_pv_max_kw : tighter cap on that PV (e.g. a vendor's battery-per-kWp guideline).
      risk_window : 'evening' (17:30-23:30 only) or 'all' (gap over the next 6 h, at every hour of the day).
      island_policy : 'plan' (the LP's first step) or 'value' (control.value_island_action: ration by the chance the cut goes on,
                    learned from past cuts). crit_weight scales what is kept for the priority lane.
      wear_rs     : battery wear in Rs per kWh moved (None = the optimiser's old 0.4, which is far below replacement cost; see economics.wear_rs_per_kwh).
      reserve     : how the LP values charge kept back. None = the reserve floor (kind SG: gap quantile, B2H: fixed share).
                    "survival" = expected rupees saved in a cut that starts next (stored_value), with no reserve floor.
                    "hybrid" = "survival" on days when the gate is open, the time-of-day rules otherwise. The gate opens when
                    the transformer's highest load over the last gate_days (7) reached gate_loading (0.8) of its rating.
      cap_kvar    : fixed LT capacitor at the DT (loss reduction). Not the battery inverter: at roughly 1 % converter loss,
                    supplying 20-30 kvar all day would cost more energy than it saves on a feeder this size.
    Live-service hooks (all optional; None reproduces the batch behaviour exactly):
      observe(g) -> None | dict(loads=..., pv=..., up=..., tamb=...)   the measured state for global step g (Sense)
      fc_cache / bank_cache : dicts shared between engines that use the same data/knowledge/seed (pure caches)
      want_gar : include the remaining-gap quantiles from the day-ahead risk bank in each yielded record
    """
    kind = cfg["kind"]
    bat = BatterySpec(cfg.get("battery_kwh", 30), c_rate=cfg.get("c_rate", 0.5))
    conf = cfg.get("conf", 0.9)
    hold_h = cfg.get("hold_h", 0.75)
    static_res = cfg.get("static_reserve", 0.70)
    alpha = cfg.get("flex_alpha", 0.6)
    island_pv = bool(cfg.get("island_pv", False))
    island_pv_max = float(cfg.get("island_pv_max_kw", np.inf))
    risk_all = cfg.get("risk_window", "evening") == "all"
    cap_kvar = float(cfg.get("cap_kvar", 0.0))
    value_policy = cfg.get("island_policy", "plan") == "value"
    reserve_mode = cfg.get("reserve")
    gate_loading, gate_days = float(cfg.get("gate_loading", 0.8)), int(cfg.get("gate_days", 7))
    crit_weight = float(cfg.get("crit_weight", 1.0))
    past_cuts = kn.risk.durations() * float(cfg.get("cut_length_scale", 1.0)) if value_policy or reserve_mode else None    # scale: stress test of a wrong history
    n_days = n_warm + n_eval
    share = np.array(feeder.lane_share)
    eta = bat.eta_one_way
    crit_frac = datagen.critical_voll_fraction(feeder)
    ann = [e for e in data["events"] if e["kind"] == "curtail" and e["announced"]]
    gu = data["grid_up"].ravel()
    rng_seed = 10_000 + seed

    # per-day caches
    fc_cache = {} if fc_cache is None else fc_cache
    bank_cache = {} if bank_cache is None else bank_cache

    eng = getattr(kn.lib, "engine", None)

    def get_fc(d):
        d = min(d, n_days - 1)
        if d not in fc_cache:
            f = F.fc_load_components(data, d, engine=eng)
            f["pv"] = F.fc_solar(data, d, engine=eng)
            f["khat"] = F.fc_kc_hat(data, d, engine=eng)
            fc_cache[d] = f
        return fc_cache[d]

    def get_bank(d):
        """Day-ahead (12:00 D-1) risk bank for day d: remaining-window gap quantile curve G[t]."""
        if d not in bank_cache:
            rng = np.random.default_rng(rng_seed * 1000 + d)
            load_s, pv_s = F.bootstrap_paths(data, d, kn.lib, 120, rng)
            known = [(e["start"] - d * N, e["dur"]) for e in ann if e["day"] == d]
            risk = kn.risk.as_of(d - 1) if getattr(kn, "rolls_daily", False) else kn.risk
            down = risk.sample_masks(rng, 120, "all", known_events=known)
            if risk_all:                                   # gap over the next RISK_LOOK slots, any hour, net of island PV
                net = load_s - (np.minimum(pv_s, min(bat.p_max, island_pv_max)) if island_pv else 0.0)
                gap = down * np.maximum(net, 0.0) * DT_H
                cs = np.cumsum(np.c_[np.zeros(120), gap, gap[:, :RISK_LOOK + 1]], axis=1)
                rem = cs[:, RISK_LOOK:RISK_LOOK + N + 1] - cs[:, :N + 1]
                bank_cache[d] = dict(G={q: np.quantile(rem, q, axis=0) for q in (0.5, 0.8, 0.9)}, known=known)
                return bank_cache[d]
            contrib = np.zeros((120, N + 1))
            contrib[:, W0:W1] = down[:, W0:W1] * load_s[:, W0:W1] * DT_H
            rem = np.cumsum(contrib[:, ::-1], axis=1)[:, ::-1]           # remaining gap from slot t
            G = {q: np.quantile(rem, q, axis=0) for q in (0.5, 0.8, 0.9)}
            bank_cache[d] = dict(G=G, known=known)
        return bank_cache[d]

    def get_values(d):
        """Segment values of stored energy for a cut starting at each hour of day d, on day-ahead forecasts."""
        key = ("value", d)
        if key not in bank_cache:
            days = [get_fc(d + i) for i in range(3)]
            fc = {c: np.concatenate([f[c] for f in days]) for c in (*COMPS, "pv")}
            cap = min(bat.p_max, island_pv_max) if island_pv else 0.0
            bank_cache[key] = SV.day_curves(feeder, bat, bat.p_max, fc, past_cuts, crit_frac, cap)
        return bank_cache[key]

    gate_cache = {}

    def gate_open(d):
        """Known in operation before the day starts: the transformer's highest demand on the previous days."""
        if reserve_mode != "hybrid":
            return True
        if d not in gate_cache:
            lo = max(d - gate_days, 0)
            demand = sum(data[c][lo:d] for c in COMPS) - data["pv"][lo:d]
            peak = float((demand * data["grid_up"][lo:d]).max(initial=0.0))
            gate_cache[d] = peak >= gate_loading * feeder.dt_rating_kw
        return gate_cache[d]

    inj = np.random.default_rng(777 + seed)
    p_fail, p_rules_fail, p_bad = cfg.get("inject_optimiser_fail_p", 0.0), cfg.get("inject_rules_fail_p", 0.0), cfg.get("inject_bad_plan_p", 0.0)
    soc = bat.e_max * 0.9
    origin = SU.StoredOrigin(soc)
    lane_hist = np.zeros(4)
    credit = np.zeros(4)
    flex_backlog = 0.0
    out_el = 0
    last_day = -1
    start_g = (n_warm - 1) * N
    end_g = n_days * N
    metrics = [dict(unserved_kwh=0.0, tier_crit_kwh=0.0, tier_ess_kwh=0.0, tier_comf_kwh=0.0, crit_outage_min=0.0,
                    hrs_above_80=0.0, hrs_above_90=0.0, peak_kw=0.0, served_kwh=0.0, load_kwh=0.0,
                    batt_throughput_kwh=0.0, energy_cost_rs=0.0, n_lp=0, n_opt=0, n_rules=0, n_safe=0, n_override=0, n_viol=0, solve_ms=0.0,
                    vmin=9.0, flex_out_kwh=0.0, energy_err=0.0, loss_kwh=0.0, pv_island_kwh=0.0,
                    cut_solar_kwh=0.0, cut_grid_kwh=0.0, shift_kwh=0.0, other_dis_kwh=0.0, reasons={}) for _ in range(n_eval)]
    tr = {k: [] for k in ("g", "load", "served", "unserved", "soc", "batt", "grid", "pv", "up", "crit_un", "shed",
                          "source", "vmin", "dt_load", "plan_batt", "reserve")} if trace else None
    daily_gar = {}
    n_viol_checked = 0

    for g in range(start_g, end_g):
        d, s = divmod(g, N)
        hour = s * DT_H
        loads = {c: float(data[c][d][s]) for c in COMPS}
        pvk = float(data["pv"][d][s]); up = bool(gu[g]); tamb = float(data["tamb"][d][s])
        if observe is not None:                                  # SENSE: measured state supplied by the live feed
            ob = observe(g)
            if ob is not None:
                loads = {c: float(ob["loads"][c]) for c in COMPS}
                pvk = float(ob["pv"]); up = bool(ob["up"]); tamb = float(ob["tamb"])
        else:
            ob = None
        if ob is not None and ob.get("soc_kwh") is not None:          # real equipment: plan from what it reports, not from our model
            soc = min(max(float(ob["soc_kwh"]), 0.0), bat.cap_kwh)
        act_fault = None if ob is None else ob.get("actuator_fault")
        limit_kw, shed_min = (None, 0) if ob is None else (ob.get("limit_kw"), int(ob.get("shed_lanes") or 0))
        out_el = 0 if up else out_el + 1
        if d != last_day:
            lane_hist *= 0.7; last_day = d
        p_max = bat.p_max * (0.8 if tamb > 42.0 else 1.0)

        # ---------------- FORECAST & RISK
        f0, f1 = get_fc(d), get_fc(d + 1)
        arr = {c: np.r_[f0[c][s:], f1[c]][:72].copy() for c in COMPS}
        pv72 = np.r_[f0["pv"][s:], f1["pv"]][:72].copy()
        for c in COMPS:
            arr[c][0] = loads[c]
        pv72[0] = pvk
        avail72 = np.ones(72)
        for e in ann:
            if g >= (e["day"] - 1) * N + 48 and e["start"] + e["dur"] > g:
                a0, a1 = max(e["start"] - g, 0), min(e["start"] + e["dur"] - g, 72)
                if a1 > a0:
                    avail72[a0:a1] = 0
        if not up and avail72[0] == 1:
            avail72[: max(3, 6 - out_el)] = 0       # unannounced trip: assume >= 45 min more, 90 min total
        if not up:
            avail72[0] = 0
        av_k = O.agg(avail72).round()

        crit_k = O.agg(arr["crit"])
        tcum = np.r_[0, np.cumsum(O.DT_K)]
        # critical-hold floor (hard-ish): energy to carry the priority lane to outage end + hold_h
        ccum = np.r_[0, np.cumsum(crit_k * O.DT_K)]
        def crit_energy(t0, t1):
            t0 = min(t0, tcum[-1]); t1 = min(t1, tcum[-1])
            return np.interp(t1, tcum, ccum) - np.interp(t0, tcum, ccum)
        floor_hard = np.zeros(O.K)
        for k in range(O.K):
            tend = tcum[k + 1]
            if av_k[k] == 0:
                kk = k
                while kk < O.K and av_k[kk] == 0:
                    kk += 1
                tt = tcum[kk]
            else:
                tt = tend
            floor_hard[k] = bat.e_min + crit_energy(tend, tt + hold_h) / eta
        floor_hard = np.minimum(floor_hard, bat.e_max)

        # evening reserve floor
        floor_soft = np.full(O.K, bat.e_min)
        ends = np.array([g + b for _, b in O.PERIOD_SLOTS])
        for dd in (d, d + 1):
            if dd >= n_days:
                continue
            w0, w1 = (dd * N, (dd + 1) * N) if risk_all else (dd * N + W0, dd * N + W1)
            idx = np.where((ends >= w0) & (ends < w1 + 1))[0]
            if len(idx) == 0:
                continue
            for k in idx:
                if kind == "B2H":
                    need = static_res * bat.usable
                else:
                    G = get_bank(dd)["G"][conf]
                    t_in = int(ends[k] - dd * N) if risk_all else max(int(ends[k] - dd * N), W0)
                    need = min(bat.usable, G[min(t_in, N)] / eta)
                floor_soft[k] = max(floor_soft[k], bat.e_min + need)
        if g % N == 48 or g == start_g:
            pass
        reserve_now = float(max(floor_soft.max() - bat.e_min, 0))

        # ---------------- DECIDE / CHECK ladder
        t_solve = 0.0
        plan = None
        a_opt = None
        use_lp = kind != "RULES" and gate_open(d)
        seg = {}
        if use_lp and reserve_mode:                             # value stored energy instead of holding a fixed floor
            if kn.start_rate is None:
                raise ValueError("cfg['reserve'] needs Knowledge.start_rate")
            chance = SV.first_cut_probability(kn.start_rate, s, O.PERIOD_SLOTS)
            values = np.array([get_values((g + a) // N)[((g + a) % N) // SV.START_EVERY] for a, _ in O.PERIOD_SLOTS])
            seg = dict(seg_width=np.full(SV.SEGMENTS, (bat.e_max - bat.e_min) / SV.SEGMENTS), seg_value=chance[:, None] * values)
            floor_soft = np.full(O.K, bat.e_min)
            reserve_now = 0.0
        if use_lp:
            pi = O.PlanInput(crit=crit_k, ess=O.agg(arr["ess"]), comf=O.agg(arr["comf"]), flex=O.agg(arr["flex"]),
                             pv=O.agg(pv72), avail=av_k,
                             price=PRICE_TOD[((s + np.array([a for a, _ in O.PERIOD_SLOTS])) % N) // 4] + 0.0,
                             floor_soft=floor_soft, floor_hard=floor_hard,
                             flex_in_mask=np.array([1.0 if (11 <= ((s + a) % N) / 4 < 14 or ((s + a) % N) / 4 < 5.5) else 0.0
                                                    for a, _ in O.PERIOD_SLOTS]),
                             soc0=soc, battery=bat, feeder=feeder, p_max=p_max, lane_hist=lane_hist.copy(),
                             flex_backlog=flex_backlog, flex_alpha=alpha, island_pv_kw=min(p_max, island_pv_max) if island_pv else 0.0, wear_rs=cfg.get("wear_rs"), **seg)
            plan = O.solve_plan(pi)
            t_solve = plan.solve_ms
            if plan.ok and p_fail and inj.random() < p_fail:       # fault injection: solver failure
                plan.ok = False
            if plan.ok:
                a_opt = C.new_action("optimiser")
                a_opt["batt_kw"] = float(plan.d[0] - plan.c[0])
                credit += plan.s[:, 0]
                shed = (credit >= 0.999).astype(float)
                credit = credit - shed
                a_opt["shed"] = shed
                a_opt["curtail"] = np.clip(plan.r[:, 0], 0, 1) * (1 - shed)
                a_opt["flex_out"] = float(plan.fo[0]); a_opt["flex_in"] = float(plan.fi[0])
                a_opt["flex_curtail"] = float(plan.uf[0])
                if p_bad and inj.random() < p_bad:                    # fault injection: unsafe battery command
                    a_opt["batt_kw"] = 10.0 * p_max if up else a_opt["batt_kw"]
        static_floor = bat.e_min + static_res * bat.usable
        net_kw = sum(loads.values()) - pvk
        out_rem_h = max(3, 6 - out_el) * DT_H if not up else 1.5
        # island PV: never above the grid-forming inverter's rating; first slot loses 5 of 15 min to the reconnection delay
        pv_isl = min(pvk, p_max, island_pv_max) * (2 / 3 if out_el == 1 else 1.0) if (island_pv and not up) else 0.0

        rationed = value_policy and not up and (a_opt is not None or not use_lp)
        if rationed:
            surv = C.outage_survival(past_cuts, out_el)
            for e in ann:                                               # an announced cut has a known end
                if e["start"] <= g < e["start"] + e["dur"]:
                    surv = (np.arange(72) < e["start"] + e["dur"] - g).astype(float)
            cf = crit_frac[s]
            v = dict(priority=cf * VOLL["critical"] + (1 - cf) * VOLL["essential"], essential=VOLL["essential"], comfort=VOLL["comfort"])
            pv_ahead = np.minimum(pv72[1:], min(p_max, island_pv_max)) if island_pv else np.zeros(71)
            a_opt = C.value_island_action(feeder, bat, soc, p_max, loads, {c: arr[c][1:] for c in COMPS}, pv_isl, pv_ahead,
                                          surv[1:], lane_hist, v, crit_weight)

        def realize(a):
            """Apply guard + island physics to an action; return executed values and check result."""
            if up and (limit_kw is not None or shed_min):
                a = C.apply_demand_event(a, bat, soc, p_max, loads, pvk, share, lane_hist, limit_kw, shed_min, hold_h)
            a, _ = C.battery_guard(a, bat, soc, p_max, loads["crit"], up, hold_h=hold_h)
            shed, cur, fcur = a["shed"].copy(), a["curtail"].copy(), a["flex_curtail"]
            ex = dict(a=a, shed=shed, cur=cur, fcur=min(fcur, loads["flex"]), reasons=list(a["overrides"]))
            if up:
                bkw = a["batt_kw"]
                ex.update(bkw=bkw, crit_served=loads["crit"], island=None)
                flow, viol = C.check_action(feeder, loads, pvk, a, True, bkw, shed, cur, ex["fcur"], q_inj_kvar=cap_kvar)
            else:
                a_i = dict(a); a_i["flex_in"] = 0.0                       # no catch-up load while islanded
                loads_i = dict(loads); loads_i["flex"] = max(loads["flex"] - a_i["flex_out"], 0.0)
                isl = C.island_dispatch(feeder, bat, soc, p_max, loads["crit"], loads_i, shed, cur, fcur, lane_hist,
                                        pv_kw=pv_isl)
                ex.update(a=a_i, shed=isl["shed"], cur=isl["curtail"], fcur=min(isl["flex_curtail"], loads_i["flex"]),
                          bkw=isl["served_kw"], crit_served=isl["crit_served"], island=isl)
                ex["reasons"] += isl["reasons"]
                flow, viol = C.check_action(feeder, loads, pvk, a_i, False, isl["served_kw"] - pv_isl, ex["shed"], ex["cur"], ex["fcur"],
                                               pv_island_kw=pv_isl)
            ex["flow"], ex["viol"] = flow, viol
            return ex

        source = "optimiser"; ex = None; fall_reason = ""
        if act_fault:                                               # the equipment cannot be trusted this step
            ex = realize(C.safe_default_action(up, soc, bat, p_max)); source = "safe"; fall_reason = "actuator:" + str(act_fault)
        elif a_opt is not None:
            ex = realize(a_opt)
            if ex["viol"]:
                fall_reason = "optimiser:" + ",".join(ex["viol"]); ex = None
        elif use_lp or kind == "RULES" or reserve_mode is None:
            fall_reason = "optimiser:" + ("service_down" if kind == "RULES" else "no_solution")
        if ex is None:
            a_r = C.rule_based_action(feeder, bat, soc, hour, up, net_kw, loads["crit"], p_max, static_floor,
                                      lane_hist, loads, out_rem_h, pv_island_kw=pv_isl)
            ex = realize(a_r); source = "rules"
            if p_rules_fail and inj.random() < p_rules_fail:        # fault injection: rules also fail
                ex["viol"] = list(ex["viol"]) + ["injected"]
            if ex["viol"]:
                fall_reason += "; rules:" + ",".join(ex["viol"])
                ex = realize(C.safe_default_action(up, soc, bat, p_max)); source = "safe"
        guard_reasons = [r for r in ex["reasons"]]
        exa = ex["a"]

        # ---------------- ACT (apply to the 'physical' feeder)
        shed, cur, fcur, bkw = ex["shed"], ex["cur"], ex["fcur"], ex["bkw"]
        fo = exa["flex_out"]; fi = exa["flex_in"]
        flex_served = max(loads["flex"] - fcur - fo + fi, 0.0)
        ess_served = float((share * loads["ess"] * (1 - shed)).sum())
        comf_served = float((share * loads["comf"] * np.clip(1 - shed - cur, 0, 1)).sum())
        crit_served = ex["crit_served"]
        served_kw = crit_served + ess_served + comf_served + flex_served
        if up:
            soc_new = next_soc(soc, bkw, bat)
            grid_kw = served_kw - pvk - bkw
            used_pv = pvk
        else:
            bkw = served_kw - pv_isl                                  # battery covers what island PV does not ...
            if bkw < 0:                                               # ... and stores the surplus; the rest is curtailed
                bkw = -min(-bkw, p_max, max(bat.e_max - soc, 0) / (eta * DT_H))
            soc_new = next_soc(soc, bkw, bat)
            grid_kw = 0.0; used_pv = served_kw - bkw
        soc_new = min(max(soc_new, bat.e_min - 1e-6), bat.e_max + 1e-6)
        flex_backlog += (fo - fi) * DT_H
        lane_hist += ((loads["ess"] + loads["comf"]) * shed + loads["comf"] * cur) * DT_H
        # unserved accounting
        un_crit = (loads["crit"] - crit_served) * DT_H
        un_ess = float((share * loads["ess"] * shed).sum() * DT_H)
        un_comf = float((share * loads["comf"] * np.clip(shed + cur, 0, 1)).sum() * DT_H) + fcur * DT_H
        # energy balance check (kWh): served + charge = grid + pv_used + discharge
        if up:
            lhs = served_kw + max(-bkw, 0); rhs = grid_kw + used_pv + max(bkw, 0)
        else:
            lhs = served_kw + max(-bkw, 0); rhs = used_pv + max(bkw, 0)
        err = abs(lhs - rhs)

        # where the delivered energy came from, for the emissions account (runs through the warm-up too)
        chg_kwh, dis_kwh = max(-bkw, 0.0) * DT_H, max(bkw, 0.0) * DT_H
        solar_chg = chg_kwh if not up else min(chg_kwh, max(pvk - served_kw, 0.0) * DT_H)
        origin.charge(solar_chg, chg_kwh - solar_chg, hour, eta)
        out_of = origin.discharge(dis_kwh, eta)
        cut_solar = cut_grid = shifted = other_dis = 0.0
        if not up:
            direct_pv = max(min(used_pv, served_kw), 0.0) * DT_H
            cut_solar, cut_grid = direct_pv + out_of["solar"], out_of["day"] + out_of["other"]
        elif SU.EVENING_HOURS[0] <= hour < SU.EVENING_HOURS[1]:
            shifted, other_dis = out_of["solar"] + out_of["day"], out_of["other"]
        else:
            other_dis = dis_kwh

        if g >= n_warm * N:
            m = metrics[d - n_warm]
            m["unserved_kwh"] += un_crit + un_ess + un_comf
            m["tier_crit_kwh"] += un_crit * crit_frac[s]
            m["tier_ess_kwh"] += un_ess + un_crit * (1 - crit_frac[s])
            m["tier_comf_kwh"] += un_comf
            m["crit_outage_min"] += 15.0 if un_crit > 1e-6 else 0.0
            m["hrs_above_80"] += DT_H if (up and grid_kw > feeder.dt_stress_kw) else 0.0
            m["hrs_above_90"] += DT_H if (up and grid_kw > feeder.dt_limit_kw) else 0.0
            m["peak_kw"] = max(m["peak_kw"], grid_kw if up else 0.0)
            m["served_kwh"] += served_kw * DT_H
            m["load_kwh"] += sum(loads.values()) * DT_H
            m["batt_throughput_kwh"] += abs(bkw) * DT_H
            m["energy_cost_rs"] += max(grid_kw, 0.0) * DT_H * TARIFF_RS * PRICE_TOD[int(hour)]
            m["n_lp"] += plan is not None
            m["n_opt"] += source == "optimiser"; m["n_rules"] += source == "rules"; m["n_safe"] += source == "safe"
            m["n_override"] += len(guard_reasons) > 0
            for r_ in guard_reasons:
                m["reasons"][r_] = m["reasons"].get(r_, 0) + 1
            m["n_viol"] += 1 if fall_reason else 0
            m["solve_ms"] += t_solve
            m["vmin"] = min(m["vmin"], ex["flow"]["v_min"])
            m["flex_out_kwh"] += fo * DT_H
            m["loss_kwh"] += (ex["flow"]["loss_kw"] + (CAP_LOSS_KW_PER_KVAR * cap_kvar if up else 0.0)) * DT_H
            m["pv_island_kwh"] += 0.0 if up else used_pv * DT_H
            m["energy_err"] = max(m["energy_err"], err)
            m["cut_solar_kwh"] += cut_solar; m["cut_grid_kwh"] += cut_grid
            m["shift_kwh"] += shifted; m["other_dis_kwh"] += other_dis
        if trace and g >= n_warm * N:
            for k_, v_ in (("g", g - n_warm * N), ("load", sum(loads.values())), ("served", served_kw),
                           ("unserved", (un_crit + un_ess + un_comf) / DT_H), ("soc", soc_new), ("batt", bkw),
                           ("grid", grid_kw), ("pv", used_pv), ("up", int(up)), ("crit_un", un_crit / DT_H),
                           ("shed", shed.tolist()), ("source", source), ("vmin", ex["flow"]["v_min"]),
                           ("dt_load", ex["flow"]["loading_frac"] if up else 0.0),
                           ("plan_batt", float(a_opt["batt_kw"]) if a_opt is not None else 0.0), ("reserve", reserve_now)):
                tr[k_].append(v_)

        # ---------------- REPORT (append-only M&V ledger)
        if ledger is not None and g >= n_warm * N:
            planned = None
            if a_opt is not None:
                planned = dict(batt_kw=round(a_opt["batt_kw"], 2), shed_lanes=[int(x > 0.5) for x in a_opt["shed"]],
                               comfort_curtail=[round(float(x), 2) for x in a_opt["curtail"]],
                               flex_out_kw=round(a_opt["flex_out"], 2), flex_in_kw=round(a_opt["flex_in"], 2))
            isl = dict(island_pv_kw=round(0.0 if up else float(used_pv), 2)) if island_pv else {}    # key present only when the option is on
            if value_policy:
                isl["policy"] = "ration" if rationed and source == "optimiser" else "plan"
            ledger.append(dict(
                t=int(g - n_warm * N), clock=f"{int(hour):02d}:{int((hour % 1) * 60):02d}", day=int(d - n_warm),
                grid_up=up, source=source, fallback=fall_reason, overrides=guard_reasons,
                planned=planned,
                executed=dict(batt_kw=round(float(bkw), 2),
                              shed_lanes=[int(x > 0.5) for x in shed],
                              comfort_curtail=[round(float(x), 2) for x in cur],
                              flex_out_kw=round(fo, 2), flex_in_kw=round(fi, 2), flex_curtail_kw=round(float(fcur), 2), **isl),
                measured=dict(load_kw=round(sum(loads.values()), 1), pv_kw=round(pvk, 1), dt_kw=round(grid_kw, 1),
                              soc_kwh=round(soc_new, 2), v_min_pu=round(ex["flow"]["v_min"], 4),
                              critical_served=bool(un_crit <= 1e-6)),
                reserve_kwh=round(reserve_now, 1)))
        shadow_price, shadow_price_status = _price_for_action(plan, source)
        if source == "optimiser" and (rationed or shadow_price_status == "valid"):      # priced from shortfall alone
            shadow_price = C.shortfall_price(un_crit, un_ess, un_comf, crit_frac[s])
            shadow_price_status = "valid"
        soc = soc_new
        yield dict(g=g, d=d, s=s, live=g >= n_warm * N, loads=loads, pv=pvk, up=up, tamb=tamb, source=source,
                   fallback=fall_reason, overrides=guard_reasons, planned_batt_kw=None if a_opt is None else float(a_opt["batt_kw"]),
                   shadow_price_rs_per_kwh=shadow_price, shadow_price_status=shadow_price_status,
                   executed_batt_kw=float(bkw), shed=[float(x) for x in shed], curtail=[float(x) for x in cur],
                   flex_out=float(fo), flex_in=float(fi), flex_curtail=float(fcur), soc=float(soc_new), grid_kw=float(grid_kw),
                   served_kw=float(served_kw), pv_used=float(used_pv), unserved_kw=float((un_crit + un_ess + un_comf) / DT_H),
                   crit_unserved_kw=float(un_crit / DT_H), flow=ex["flow"], reserve=float(reserve_now), solve_ms=float(t_solve),
                   day_metrics=(metrics[d - n_warm] if g >= n_warm * N else None),
                   gar=(None if not want_gar else {str(q): float(get_bank(d)["G"][q][min(s, N)]) for q in (0.5, 0.8, 0.9)}))

    for i in range(n_eval):
        metrics[i]["n_steps"] = N
    out = dict(metrics=metrics, trace=tr, soc_end=soc)
    return out


def _fix(metrics):
    return metrics
