"""Phase 1 - synthetic 15-minute solar / load / outage traces for RN-1.

Everything here is SYNTHETIC. It is a plausible-looking generator, not a measured data set.
"""
from __future__ import annotations
import numpy as np
from scipy.signal import lfilter
from scipy.stats import beta as beta_dist, norm

from .config import (RN1, Feeder, Scenario, SLOTS_PER_DAY as N, DT_H, slot_hours,
                     REGIME_POOR_KC, REGIME_HEAT_TMAX)

LAT = 26.4  # deg N, north-Indian plains
H = slot_hours()

# ------------------------------------------------------------------ helpers
def bump(h, mu, sig):
    d = (h - mu + 12.0) % 24.0 - 12.0
    return np.exp(-0.5 * (d / sig) ** 2)


def smooth_window(h, a, b, k=0.6):
    return 1.0 / (1 + np.exp(-(h - a) / k)) * 1.0 / (1 + np.exp((h - b) / k))


def kw_from_shape(shape: np.ndarray, kwh_day) -> np.ndarray:
    """shape [96], kwh_day scalar or [n_days,1] -> kW array with that daily energy."""
    s = shape / (shape.sum() * DT_H)
    return np.asarray(kwh_day)[..., None] * s if np.ndim(kwh_day) else kwh_day * s


def ar1(rng, shape, rho, sigma):
    """AR(1) noise along the last axis with stationary std = sigma."""
    e = rng.standard_normal(shape) * sigma * np.sqrt(1 - rho ** 2)
    return lfilter([1.0], [1.0, -rho], e, axis=-1)


# ------------------------------------------------------------------ shapes
SHAPE_ESS = 0.45 + 0.8 * bump(H, 7.0, 1.3) + 0.30 * bump(H, 13.0, 2.5) + 1.1 * bump(H, 20.2, 1.9)
SHAPE_COOL = 0.35 * bump(H, 15.0, 3.0) + 0.65 * bump(H, 22.0, 3.5)
SHAPE_HEAT_MORN = bump(H, 7.0, 1.2)
SHAPE_PUMP = 0.5 * bump(H, 6.8, 1.0) + 0.5 * bump(H, 18.0, 1.3)
SHAPE_CHARGER = 0.85 * bump(H, 19.8, 2.2) + 0.15 * bump(H, 2.0, 2.0)
SHAPE_SHOP = (0.08 + 0.55 * bump(H, 11.0, 2.6) + 1.0 * bump(H, 19.3, 1.9)) * smooth_window(H, 8.5, 21.7, 0.4) \
    + 0.03


def critical_profile(feeder: Feeder, tier=None) -> np.ndarray:
    """Deterministic kW profile [96] for the priority lane; optionally only nodes of a given VoLL tier."""
    day = smooth_window(H, 7.5, 17.5, 0.5)
    total = np.zeros(N)
    for n in feeder.critical_nodes:
        if tier is not None and n.voll_tier != tier:
            continue
        if n.name == "Streetlights":
            on = 1.0 - smooth_window(H, 6.0, 18.5, 0.3)
            total += n.night_kw * on
        elif n.name == "Anganwadi":
            total += n.night_kw + (n.day_kw - n.night_kw) * smooth_window(H, 9.5, 16.0, 0.4)
        elif n.name == "Pump house":
            runs = np.clip(smooth_window(H, 5.5, 8.5, 0.3) + smooth_window(H, 17.0, 22.5, 0.3), 0, 1)
            total += 0.5 + (n.night_kw - 0.5) * runs + 0.8 * day
        else:
            total += n.night_kw + (n.day_kw - n.night_kw) * day
    return total


def critical_voll_fraction(feeder: Feeder) -> np.ndarray:
    """Share of priority-lane load valued at the 'critical' VoLL (clinic, pump house, streetlights)."""
    return critical_profile(feeder, "critical") / np.maximum(critical_profile(feeder), 1e-9)


# ------------------------------------------------------------------ solar
def clearsky_kw(feeder: Feeder, doy: np.ndarray, tamb: np.ndarray) -> np.ndarray:
    """Clear-sky PV output [n_days,96] for the feeder's rooftop fleet."""
    decl = np.deg2rad(23.45) * np.sin(2 * np.pi * (284 + doy) / 365.0)
    lat = np.deg2rad(LAT)
    ha = np.deg2rad(15.0 * (H - 12.0))
    sin_el = np.sin(lat) * np.sin(decl)[:, None] + np.cos(lat) * np.cos(decl)[:, None] * np.cos(ha)[None, :]
    sin_el = np.clip(sin_el, 0, None)
    ghi = 1050.0 * sin_el ** 1.15                       # W/m2, clear sky
    tcell = tamb + 0.03 * ghi
    pv = feeder.pv_kwp * 0.85 * ghi / 1000.0 * (1 - 0.004 * (tcell - 25.0))
    return np.clip(pv, 0, None), ghi


# ------------------------------------------------------------------ weather
MONTH_TMAX = [22, 26, 33, 39, 42, 40, 34, 33, 33, 32, 28, 23]


def tmax_series(rng, n_days, start_doy=0):
    mid = np.array([15 + 30.4 * i for i in range(12)])
    doy = (np.arange(n_days) + start_doy) % 365
    base = np.interp(doy, np.r_[mid - 365, mid, mid + 365], np.r_[MONTH_TMAX, MONTH_TMAX, MONTH_TMAX])
    return base + ar1(rng, n_days, 0.7, 1.8), doy


def kc_series(rng, doy, persistence=0.55):
    """Daily clear-sky index with day-to-day weather persistence."""
    n = len(doy)
    z = np.zeros(n)
    eps = rng.standard_normal(n)
    z[0] = eps[0]
    for i in range(1, n):
        z[i] = persistence * z[i - 1] + np.sqrt(1 - persistence ** 2) * eps[i]
    u = norm.cdf(z)
    monsoon = (doy >= 176) & (doy <= 263)
    winter = (doy < 60) | (doy > 335)
    a = np.where(monsoon, 2.2, np.where(winter, 6.0, 9.0))
    b = np.where(monsoon, 4.0, np.where(winter, 2.0, 1.3))
    kc = beta_dist.ppf(np.clip(u, 1e-4, 1 - 1e-4), a, b)
    return np.clip(kc, 0.08, 1.0)


def intraday_kc(rng, kc_day):
    """Slot-level clear-sky index: daily mean modulated by passing clouds."""
    n = len(kc_day)
    vol = 0.04 + 1.1 * kc_day * (1 - kc_day) * 0.9
    noise = ar1(rng, (n, N), 0.88, 1.0) * vol[:, None]
    return np.clip(kc_day[:, None] * (1 + noise), 0.03, 1.05)


# ------------------------------------------------------------------ loads
def gen_loads(feeder: Feeder, rng, tmax, weekend, festival, load_mult=1.0):
    """Return dict of [n_days,96] load components (kW): crit, ess, comf, shops, flex."""
    n = len(tmax)
    nh, ns = feeder.n_households, feeder.n_shops
    crit = np.tile(critical_profile(feeder), (n, 1))

    def dayf(sig):
        return np.exp(rng.standard_normal(n) * sig)

    # household components, kWh/hh/day
    ess_kwh = 1.7 * nh * dayf(0.04) * np.where(weekend, 1.04, 1.0)
    ess_kwh = ess_kwh * np.where(festival, 1.12, 1.0)
    cool = 0.15 + 0.0060 * np.clip(tmax - 27.0, 0, None) ** 2.0
    heat = np.where(tmax < 24, 0.35, 0.0)
    comf_cool = cool * nh * dayf(0.05)
    comf_heat = heat * nh * dayf(0.05)
    flex_pump = 0.36 * nh * dayf(0.05)
    flex_chg = 0.45 * nh * dayf(0.06) * np.where(festival, 1.1, 1.0)
    shop_kwh = 6.0 * ns * dayf(0.05) * np.where(festival, 1.25, 1.0) * np.where(weekend, 1.05, 1.0)

    def noisy(base):
        return base * np.exp(ar1(rng, base.shape, 0.85, 0.035) + rng.standard_normal(base.shape) * 0.02)

    ess = noisy(kw_from_shape(SHAPE_ESS, ess_kwh))
    comf_hh = noisy(kw_from_shape(SHAPE_COOL, comf_cool) + kw_from_shape(SHAPE_HEAT_MORN, comf_heat))
    flex = noisy(kw_from_shape(SHAPE_PUMP, flex_pump) + kw_from_shape(SHAPE_CHARGER, flex_chg))
    shops = noisy(kw_from_shape(SHAPE_SHOP, shop_kwh))
    crit = crit * np.exp(ar1(rng, crit.shape, 0.9, 0.02))
    m = load_mult
    return dict(crit=crit * 1.0, ess=ess * m, comf=(comf_hh + shops) * m, flex=flex * m,
                comf_hh=comf_hh * m, shops=shops * m)


# ------------------------------------------------------------------ outages
def hazard_weights():
    w = 1.0 + 0.9 * bump(H, 20.0, 2.5)
    return w / w.sum()


def gen_outages(rng, n_days, trip_rate, trip_dur, curtail_prob, curtail_dur, announced_frac,
                per_day_params=None):
    """Return grid_up [n_days*96] (bool) and an event list.

    per_day_params (optional) = list of dict overriding the four rates per day.
    """
    total = n_days * N + 4 * N
    down = np.zeros(total, dtype=bool)
    events = []
    w = hazard_weights()
    for d in range(n_days):
        p = dict(trip_rate=trip_rate, trip_dur=trip_dur, curtail_prob=curtail_prob, curtail_dur=curtail_dur)
        if per_day_params is not None:
            p.update(per_day_params[d])
        for _ in range(rng.poisson(p["trip_rate"])):
            s = rng.choice(N, p=w)
            lo, hi = p["trip_dur"]
            dur = max(2, int(round(rng.triangular(lo, lo + 0.3 * (hi - lo), hi) / 15.0)))
            events.append(dict(day=d, start=d * N + s, dur=dur, kind="trip", announced=False))
        if rng.random() < p["curtail_prob"]:
            s = 76 + rng.integers(-1, 3)                       # ~19:00
            dur = max(2, int(round(rng.uniform(*p["curtail_dur"]) / 15.0)))
            events.append(dict(day=d, start=d * N + s, dur=dur, kind="curtail",
                               announced=bool(rng.random() < announced_frac)))
    for e in events:
        down[e["start"]:e["start"] + e["dur"]] = True
    return ~down[: n_days * N], events


# ------------------------------------------------------------------ top-level builders
def build_year(seed=2026, feeder: Feeder = RN1, n_days=365):
    rng = np.random.default_rng(seed)
    tmax, doy = tmax_series(rng, n_days)
    # May heat-wave episode
    tmax[125:132] += 4.0
    kc = kc_series(rng, doy)
    wd = (np.arange(n_days) + 2) % 7                 # 2025-01-01 was a Wednesday
    weekend = wd >= 5
    festival = np.zeros(n_days, bool)
    for c, w in [(73, 0), (89, 0), (275, 0), (292, 2)]:
        festival[max(0, c - w):c + w + 1] = True
    tmean = tmax - 7.0
    tamb = tmean[:, None] + 7.0 * (-np.cos(2 * np.pi * (H - 5.0) / 24.0))[None, :]
    pv_clear, ghi = clearsky_kw(feeder, doy, tamb)
    kc_slot = intraday_kc(rng, kc)
    pv = pv_clear * kc_slot
    loads = gen_loads(feeder, rng, tmax, weekend, festival)
    # per-day outage regime: monsoon/poor-solar -> S2-like; heat -> S3-like; else S1-like
    from .config import SCENARIOS as S
    regimes = day_regime(kc, tmax)
    pdp = []
    for r in regimes:
        sc = S["S2"] if r == "poor" else S["S3"] if r == "heat" else S["S1"]
        pdp.append(dict(trip_rate=sc.trip_rate, trip_dur=sc.trip_dur,
                        curtail_prob=sc.curtail_prob, curtail_dur=sc.curtail_dur))
    grid_up, events = gen_outages(rng, n_days, 0, (30, 90), 0, (60, 120), 0.6, per_day_params=pdp)
    return dict(feeder=feeder, doy=doy, tmax=tmax, kc=kc, weekend=weekend, festival=festival,
                tamb=tamb, pv=pv, pv_clear=pv_clear, regime=regimes, grid_up=grid_up.reshape(n_days, N),
                events=events, **loads)


def day_regime(kc, tmax):
    out = np.where(kc < REGIME_POOR_KC, "poor", np.where(tmax >= REGIME_HEAT_TMAX, "heat", "normal"))
    return out


def total_load(d):
    return d["crit"] + d["ess"] + d["comf"] + d["flex"]


def build_scenario_days(sc: Scenario, seed: int, n_days: int, feeder: Feeder = RN1, persistence=0.4):
    """Synthetic days drawn from a stress scenario (used by the simulator)."""
    rng = np.random.default_rng(seed)
    z = np.zeros(n_days)
    eps = rng.standard_normal(n_days)
    z[0] = eps[0]
    for i in range(1, n_days):
        z[i] = persistence * z[i - 1] + np.sqrt(1 - persistence ** 2) * eps[i]
    kc = np.clip(beta_dist.ppf(np.clip(norm.cdf(z), 1e-4, 1 - 1e-4), *sc.kc_beta), 0.08, 1.0)
    tmax = np.clip(sc.tmax_mean + sc.tmax_sd * rng.standard_normal(n_days), 15, 49)
    doy = np.full(n_days, sc.doy) + np.arange(n_days) % 3
    weekend = (np.arange(n_days) % 7) >= 5
    festival = np.full(n_days, sc.festival)
    tmean = tmax - 7.0
    tamb = tmean[:, None] + 7.0 * (-np.cos(2 * np.pi * (H - 5.0) / 24.0))[None, :]
    pv_clear, _ = clearsky_kw(feeder, doy, tamb)
    pv = pv_clear * intraday_kc(rng, kc)
    loads = gen_loads(feeder, rng, tmax, weekend, festival, sc.load_mult)
    grid_up, events = gen_outages(rng, n_days, sc.trip_rate, sc.trip_dur, sc.curtail_prob,
                                  sc.curtail_dur, sc.announced_frac)
    return dict(feeder=feeder, doy=doy, tmax=tmax, kc=kc, weekend=weekend, festival=festival,
                tamb=tamb, pv=pv, pv_clear=pv_clear, regime=day_regime(kc, tmax),
                grid_up=grid_up.reshape(n_days, N), events=events, **loads)


def build_history(n_days=1825, seed=77, feeder: Feeder = RN1):
    """Multi-year outage log used to learn the feeder risk model (outages only; cheap)."""
    from .config import SCENARIOS as S
    rng = np.random.default_rng(seed)
    tmax, doy = tmax_series(rng, n_days)
    kc = kc_series(rng, doy)
    regimes = day_regime(kc, tmax)
    pdp = []
    for r in regimes:
        sc = S["S2"] if r == "poor" else S["S3"] if r == "heat" else S["S1"]
        pdp.append(dict(trip_rate=sc.trip_rate, trip_dur=sc.trip_dur, curtail_prob=sc.curtail_prob, curtail_dur=sc.curtail_dur))
    grid_up, events = gen_outages(rng, n_days, 0, (30, 90), 0, (60, 120), 0.6, per_day_params=pdp)
    return dict(events=events, regime=regimes, n_days=n_days, kc=kc, tmax=tmax)


def build_scenario_history(sc: Scenario, seed: int, n_days=1500, persistence=0.4):
    """Outage log of a scenario's feeder (what the gateway learns its risk model from)."""
    rng = np.random.default_rng(seed)
    z = np.zeros(n_days); eps = rng.standard_normal(n_days); z[0] = eps[0]
    for i in range(1, n_days):
        z[i] = persistence * z[i - 1] + np.sqrt(1 - persistence ** 2) * eps[i]
    kc = np.clip(beta_dist.ppf(np.clip(norm.cdf(z), 1e-4, 1 - 1e-4), *sc.kc_beta), 0.08, 1.0)
    tmax = np.clip(sc.tmax_mean + sc.tmax_sd * rng.standard_normal(n_days), 15, 49)
    _, events = gen_outages(rng, n_days, sc.trip_rate, sc.trip_dur, sc.curtail_prob, sc.curtail_dur, sc.announced_frac)
    return dict(events=events, regime=day_regime(kc, tmax), n_days=n_days)
