"""What a kWh in the battery is worth while the grid is up: the expected rupees it would save in a cut that starts next.

For a start time t and charge E, L_t(E) is the expected value of demand lost if a cut starts at t with E stored, when the
cut is then rationed by control.value_island_action on forecast demand and solar. Each step of the cut is weighted by the
chance, from past cuts, that it is still on. A_t(E) = L_t(E_min) - L_t(E) is the loss avoided; its upper concave envelope
gives the linear programme segment values m[t, k] that never rise with k, and the chance h[t] that the first cut starts in
period t turns them into an expectation.
"""
from __future__ import annotations
import numpy as np

from . import control as C
from .config import BatterySpec, Feeder, VOLL, SLOTS_PER_DAY as N, DT_H

SEGMENTS = 8                      # charge levels between the minimum and maximum (ASM)
START_EVERY = 4                   # a loss curve is computed for each hour of start time (ASM)
HORIZON = 72                      # slots of a cut that are followed (18 h)
MIN_WEIGHT = 0.02                 # stop once the chance the cut is still on is below this (ASM)


def cut_loss(feeder: Feeder, bat: BatterySpec, p_max, start, soc0, fc, durations, crit_frac, island_pv_cap):
    """Expected Rs lost in a cut starting at slot `start` of the forecast `fc` (arrays of at least start + 2 * HORIZON)."""
    share = np.array(feeder.lane_share)
    soc, hist, total = float(soc0), np.zeros(4), 0.0
    weight = C.outage_survival(durations, 1)
    for h in range(HORIZON):
        if weight[h] < MIN_WEIGHT:
            break
        i = start + h
        now = {k: float(fc[k][i]) for k in ("crit", "ess", "comf", "flex")}
        pv = min(float(fc["pv"][i]), island_pv_cap) * (2 / 3 if h == 0 else 1.0)
        cf = crit_frac[i % N]
        v = dict(priority=cf * VOLL["critical"] + (1 - cf) * VOLL["essential"], essential=VOLL["essential"], comfort=VOLL["comfort"])
        ahead = {k: fc[k][i + 1:i + HORIZON] for k in ("crit", "ess", "comf", "flex")}
        a = C.value_island_action(feeder, bat, soc, p_max, now, ahead, pv, np.minimum(fc["pv"][i + 1:i + HORIZON], island_pv_cap),
                                  C.outage_survival(durations, h + 1)[1:], hist, v)
        r = C.island_dispatch(feeder, bat, soc, p_max, now["crit"], now, a["shed"], a["curtail"], a["flex_curtail"], hist, pv_kw=pv)
        shed, cur, fcur = r["shed"], r["curtail"], min(r["flex_curtail"], now["flex"])
        lost_crit = now["crit"] - r["crit_served"]
        lost_ess = float((share * now["ess"] * shed).sum())
        lost_comf = float((share * now["comf"] * np.clip(shed + cur, 0, 1)).sum()) + fcur
        total += weight[h] * DT_H * (lost_crit * v["priority"] + lost_ess * VOLL["essential"] + lost_comf * VOLL["comfort"])
        b = r["served_kw"] - pv
        if b < 0:
            b = -min(-b, p_max, max(bat.e_max - soc, 0) / (bat.eta_one_way * DT_H))
        soc = min(max(soc - (b * DT_H / bat.eta_one_way if b > 0 else b * bat.eta_one_way * DT_H), bat.e_min), bat.e_max)
        hist = hist + ((now["ess"] + now["comf"]) * shed + now["comf"] * cur) * DT_H
    return total


def concave_slopes(x, y):
    """Slopes, segment by segment, of the upper concave envelope of the points (x, y); x increasing."""
    hull = [0]
    for i in range(1, len(x)):
        while len(hull) > 1:
            a, b = hull[-2], hull[-1]
            if (y[b] - y[a]) * (x[i] - x[a]) <= (y[i] - y[a]) * (x[b] - x[a]):
                hull.pop()                                        # b lies on or under the chord a-i
            else:
                break
        hull.append(i)
    env = np.interp(x, np.asarray(x)[hull], np.asarray(y)[hull])
    return np.diff(env) / np.diff(x)


def day_curves(feeder, bat, p_max, fc, durations, crit_frac, island_pv_cap):
    """Segment values [start hours, SEGMENTS] in Rs per stored kWh, for cuts starting at each hour of one day."""
    levels = np.linspace(bat.e_min, bat.e_max, SEGMENTS + 1)
    out = np.zeros((N // START_EVERY, SEGMENTS))
    for j in range(N // START_EVERY):
        loss = np.array([cut_loss(feeder, bat, p_max, j * START_EVERY, e, fc, durations, crit_frac, island_pv_cap) for e in levels])
        out[j] = concave_slopes(levels - bat.e_min, loss[0] - loss)
    return out


def start_rate(events, n_days, window=60):
    """Cuts starting per 15-minute slot of the day, from the last `window` days before n_days (hourly counts, smoothed)."""
    lo = max(n_days - window, 0)
    starts = [e["start"] % N for e in events if lo * N <= e["start"] < n_days * N]
    hourly = np.bincount(np.array(starts, int) // 4, minlength=24).astype(float)
    hourly = (np.roll(hourly, 1) + hourly + np.roll(hourly, -1)) / 3
    return np.repeat(hourly, 4) / 4 / max(n_days - lo, 1)


def first_cut_probability(rate, s, period_slots):
    """h[t]: chance that the first cut from slot s on starts inside each period (cuts arrive as a Poisson process)."""
    horizon = period_slots[-1][1]
    cum = np.r_[0, np.cumsum(rate[(s + np.arange(horizon)) % N])]
    return np.array([np.exp(-cum[a]) - np.exp(-cum[b]) for a, b in period_slots])
