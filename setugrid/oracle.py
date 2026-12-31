"""Perfect-foresight bound: the least rupees any controller could lose, knowing every cut, load and ray of sunshine.

One linear programme over the warm-up day and the test week, with the simulator's battery, inverter and island-solar
limits, starting from the simulator's starting charge. Shedding is continuous and the half-hour priority reserve is not
imposed, so this is a relaxation: the true best is no better than this, and the gap to it is an upper limit on any gain.
"""
from __future__ import annotations
import numpy as np
from scipy.optimize import linprog
from scipy.sparse import coo_matrix

from . import datagen
from .config import RN1, BatterySpec, VOLL, SLOTS_PER_DAY as N, DT_H


def run(data, n_warm, n_eval, kwh=30, island_pv_max_kw=None, feeder=RN1):
    """Returns per-day averages of the tier energies lost (kWh) and value_lost_rs over the n_eval days."""
    bat = BatterySpec(kwh)
    cap = bat.island_pv_max_kw if island_pv_max_kw is None else island_pv_max_kw
    span = slice(n_warm - 1, n_warm + n_eval)
    flat = lambda k: data[k][span].ravel()
    up, tamb = flat("grid_up").astype(bool), flat("tamb")
    T = len(up)
    p_max = bat.p_max * np.where(tamb > 42.0, 0.8, 1.0)
    crit, ess = flat("crit"), flat("ess")
    comf = flat("comf") + flat("flex")
    pv = np.where(~up, np.minimum(np.minimum(flat("pv"), p_max), cap), 0.0)
    first = ~up & np.r_[True, up[:-1]]
    pv = pv * np.where(first, 2 / 3, 1.0)                                   # reconnection delay
    cf = np.tile(datagen.critical_voll_fraction(feeder), n_eval + 1)
    counted = np.arange(T) >= N                                            # the warm-up day is not scored
    eta = bat.eta_one_way

    # variables, T each: charge c, discharge d, charge level e, solar used s, unmet crit / ess / comfort
    C_, D, E, S, UC, UE, UF = (i * T for i in range(7))
    n = 7 * T
    lb, ub, cost = np.zeros(n), np.zeros(n), np.zeros(n)
    t = np.arange(T)
    ub[C_ + t] = p_max
    ub[D + t] = np.where(up, 0.0, p_max)
    lb[E + t], ub[E + t] = bat.e_min, bat.e_max
    ub[S + t] = pv
    ub[UC + t], ub[UE + t], ub[UF + t] = (np.where(up, 0.0, x) for x in (crit, ess, comf))
    value_crit = cf * VOLL["critical"] + (1 - cf) * VOLL["essential"]
    cost[UC + t] = value_crit * DT_H * counted + 1e-4
    cost[UE + t] = VOLL["essential"] * DT_H * counted + 1e-4
    cost[UF + t] = VOLL["comfort"] * DT_H * counted + 1e-4
    cost[C_ + t] = cost[D + t] = 1e-6

    # battery: e[t] - e[t-1] - eta c dt + d dt / eta = 0
    r = np.r_[t, t[1:], t, t]
    col = np.r_[E + t, E + t[:-1], C_ + t, D + t]
    val = np.r_[np.ones(T), -np.ones(T - 1), np.full(T, -eta * DT_H), np.full(T, DT_H / eta)]
    rhs = np.zeros(T)
    rhs[0] = bat.e_max * 0.9
    # island balance in the slots without grid: s + d - c + unmet = demand
    out = np.flatnonzero(~up)
    rows = T + np.arange(len(out))
    for column, sign in ((S, 1.0), (D, 1.0), (C_, -1.0), (UC, 1.0), (UE, 1.0), (UF, 1.0)):
        r, col, val = np.r_[r, rows], np.r_[col, column + out], np.r_[val, np.full(len(out), sign)]
    rhs = np.r_[rhs, (crit + ess + comf)[out]]
    A = coo_matrix((val, (r, col)), shape=(len(rhs), n)).tocsr()
    res = linprog(cost, A_eq=A, b_eq=rhs, bounds=np.c_[lb, ub], method="highs")
    if res.status != 0:
        raise RuntimeError(res.message)
    x = res.x
    uc, ue, uf = (x[i + t] * counted for i in (UC, UE, UF))
    tiers = dict(tier_crit_kwh=float((uc * cf).sum() * DT_H / n_eval),
                 tier_ess_kwh=float((ue + uc * (1 - cf)).sum() * DT_H / n_eval),
                 tier_comf_kwh=float(uf.sum() * DT_H / n_eval))
    tiers["value_lost_rs"] = VOLL["critical"] * tiers["tier_crit_kwh"] + VOLL["essential"] * tiers["tier_ess_kwh"] + VOLL["comfort"] * tiers["tier_comf_kwh"]
    return tiers
