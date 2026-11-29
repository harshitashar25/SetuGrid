"""Phase 2 - day-ahead forecasting with empirical-residual bootstrap, and Gap-at-Risk.

HONESTY NOTE: every number produced here is tested on SYNTHETIC data only.
The forecaster is a seasonal-naive load forecast and a persistence/climatology solar forecast
with an empirical-residual bootstrap for uncertainty. It is NOT the gradient-boosted
quantile model named in the PRD (that is a [SPEC] item, not built or tested here).
"""
from __future__ import annotations
import numpy as np
from .config import SLOTS_PER_DAY as N, DT_H, EVENING_START as W0, EVENING_END as W1, REGIME_POOR_KC, REGIME_HEAT_TMAX

COMPS = ("crit", "ess", "comf", "flex")
QUANTILES = (0.10, 0.50, 0.80, 0.90)
LAG = 2   # forecast for day d is issued at 12:00 on D-1, so only complete days <= D-2 are used (no leakage)


# ------------------------------------------------------------------ point forecasts
def fc_load_components(data, d):
    """Seasonal-naive: mean of the last 3 same-day-type days at the same slot."""
    wk = data["weekend"]
    idx = [j for j in range(d - LAG, max(-1, d - 16 - LAG), -1) if wk[j] == wk[d]][:3] or [max(d - LAG, 0)]
    return {c: data[c][idx].mean(0) for c in COMPS}


def day_kc_ratio(data, j):
    return float(data["pv"][j].sum() / max(data["pv_clear"][j].sum(), 1e-6))


def fc_kc_hat(data, d):
    """Persistence + climatology blend of the clear-sky index (day-ahead, made at noon D-1)."""
    hi = max(d - LAG, 0)
    ratios = np.array([day_kc_ratio(data, j) for j in range(max(0, hi - 13), hi + 1)])
    return float(0.5 * ratios[-1] + 0.5 * ratios.mean())


def fc_solar(data, d):
    return data["pv_clear"][d] * fc_kc_hat(data, d)


def fc_total_load(data, d):
    return sum(fc_load_components(data, d).values())


# ------------------------------------------------------------------ residual libraries
def residual_library(data, d_lo, d_hi):
    """Residuals of the point forecasts for days [d_lo, d_hi): load ratio and kc delta, both [n,96]."""
    lr, dk = [], []
    for j in range(max(d_lo, LAG + 3), d_hi):
        f = fc_total_load(data, j)
        a = data["crit"][j] + data["ess"][j] + data["comf"][j] + data["flex"][j]
        lr.append(np.clip(a / np.maximum(f, 1e-6), 0.4, 2.5))
        khat = fc_kc_hat(data, j)
        day = data["pv_clear"][j] > 1.0
        kc = np.where(day, data["pv"][j] / np.maximum(data["pv_clear"][j], 1e-6), khat)
        dk.append(np.where(day, kc - khat, 0.0))
    return np.array(lr), np.array(dk)


def bootstrap_paths(data, d, lib, S, rng):
    """S joint sample paths of (total load, solar) for day d from the residual library."""
    lr, dk = lib
    f_load = fc_total_load(data, d)
    khat = fc_kc_hat(data, d)
    i = rng.integers(0, len(lr), S)
    load = f_load[None, :] * lr[i]
    pv = data["pv_clear"][d][None, :] * np.clip(khat + dk[rng.integers(0, len(dk), S)], 0, 1.05)
    return load, pv


def band(samples, qs=QUANTILES):
    return {f"q{int(q*100)}": np.quantile(samples, q, axis=0) for q in qs}


# ------------------------------------------------------------------ evaluation (Phase 2)
def evaluate_forecaster(data, train_window=120, first_test=120, S=None, seed=0):
    """Rolling-origin evaluation: for test day d use residuals from the preceding `train_window` days."""
    n_days = data["pv"].shape[0]
    rows = []
    cov = {"load": [], "solar": []}
    pin = {"load": {q: [] for q in QUANTILES}, "solar": {q: [] for q in QUANTILES}}
    mae = {"load_fc": [], "solar_fc": [], "load_persist": [], "solar_persist": []}
    ev_cov = {"load": [], "solar": []}
    below80 = {"load": [], "solar": []}
    for d in range(first_test, n_days):
        lib = residual_library(data, d - train_window, d - LAG + 1)
        f_load = fc_total_load(data, d)
        khat = fc_kc_hat(data, d)
        pv_clear = data["pv_clear"][d]
        # bands straight from the residual library (equivalent to bootstrap with S -> infinity)
        L = f_load[None, :] * lib[0]
        P = pv_clear[None, :] * np.clip(khat + lib[1], 0, 1.05)
        a_load = data["crit"][d] + data["ess"][d] + data["comf"][d] + data["flex"][d]
        a_pv = data["pv"][d]
        for name, samp, act in (("load", L, a_load), ("solar", P, a_pv)):
            qv = {q: np.quantile(samp, q, axis=0) for q in QUANTILES}
            inside = (act >= qv[0.10]) & (act <= qv[0.90])
            mask = slice(None) if name == "load" else (pv_clear > 1.0)
            cov[name].append(inside[mask].mean())
            ev_cov[name].append(inside[W0:W1].mean() if name == "load" else np.nan)
            below80[name].append((act <= qv[0.80])[mask].mean())
            for q in QUANTILES:
                diff = act - qv[q]
                pin[name][q].append(np.mean(np.maximum(q * diff, (q - 1) * diff)[mask]))
        mae["load_fc"].append(np.abs(a_load - f_load).mean())
        mae["solar_fc"].append(np.abs(a_pv - pv_clear * khat)[pv_clear > 1].mean())
        mae["load_persist"].append(np.abs(a_load - (data["crit"][d-LAG] + data["ess"][d-LAG] + data["comf"][d-LAG] + data["flex"][d-LAG])).mean())
        mae["solar_persist"].append(np.abs(a_pv - data["pv"][d - LAG])[pv_clear > 1].mean())
    res = {
        "n_test_days": n_days - first_test, "train_window_days": train_window,
        "interval_q10_q90_coverage_nominal_0.80": {k: float(np.mean(v)) for k, v in cov.items()},
        "q80_coverage_nominal_0.80": {k: float(np.mean(v)) for k, v in below80.items()},
        "evening_load_interval_coverage": float(np.nanmean(ev_cov["load"])),
        "pinball_loss_kw": {k: {f"q{int(q*100)}": float(np.mean(v)) for q, v in d_.items()} for k, d_ in pin.items()},
        "mae_kw": {k: float(np.mean(v)) for k, v in mae.items()},
        "label": "Tested on SYNTHETIC data only. Seasonal-naive/persistence + empirical-residual bootstrap.",
    }
    return res


# ------------------------------------------------------------------ outage / curtailment risk model
class RiskModel:
    """Empirical feeder-interruption model learned from an outage history (events + regimes)."""

    def __init__(self):
        self.params = {}

    @staticmethod
    def fit(events, regimes, n_days):
        m = RiskModel()
        regimes = np.asarray(regimes)
        starts = np.array([e["start"] % N for e in events if e["kind"] == "trip"] or [76])
        hist = np.bincount(starts, minlength=N).astype(float) + 0.5      # smoothed start histogram
        hist = np.convolve(np.r_[hist[-3:], hist, hist[:3]], np.ones(7) / 7, "same")[3:-3]
        m.trip_start_p = hist / hist.sum()
        all_trip_dur = np.array([e["dur"] for e in events if e["kind"] == "trip"] or [4])
        all_cur_dur = np.array([e["dur"] for e in events if e["kind"] == "curtail"] or [8])
        cur_starts = np.array([e["start"] % N for e in events if e["kind"] == "curtail"] or [76])
        ann = [e["announced"] for e in events if e["kind"] == "curtail"]
        m.p_announced = float(np.mean(ann)) if ann else 0.6
        m.cur_start_choices, m.cur_dur_all = cur_starts, all_cur_dur
        for r in ("poor", "heat", "normal", "all"):
            days = np.where(regimes == r)[0] if r != "all" else np.arange(n_days)
            nd = max(len(days), 1)
            ev = [e for e in events if (e["day"] in set(days.tolist()))]
            trips = [e for e in ev if e["kind"] == "trip"]
            curt = [e for e in ev if e["kind"] == "curtail"]
            m.params[r] = dict(
                n_days=len(days), trip_rate=len(trips) / nd,
                trip_dur=np.array([e["dur"] for e in trips]) if len(trips) >= 8 else all_trip_dur,
                curtail_p=len(curt) / nd,
                curtail_dur=np.array([e["dur"] for e in curt]) if len(curt) >= 4 else all_cur_dur)
        return m

    def rates(self, regime):
        p = self.params.get(regime) if self.params.get(regime, {}).get("n_days", 0) >= 5 else self.params["all"]
        return p

    def sample_masks(self, rng, S, regime, known_events=None):
        """Return down-mask [S, N] (True = grid unavailable) for one target day.

        known_events: list of (start_slot, dur_slots) that are announced day-ahead (certain). When given,
        only the *unannounced* curtailment probability is sampled on top.
        """
        p = self.rates(regime)
        mask = np.zeros((S, N + 24), bool)
        for s in range(S):
            for _ in range(rng.poisson(p["trip_rate"])):
                st = rng.choice(N, p=self.trip_start_p)
                du = int(rng.choice(p["trip_dur"]))
                mask[s, st:st + du] = True
            pc = p["curtail_p"] * ((1 - self.p_announced) if known_events is not None else 1.0)
            if rng.random() < pc:
                st = int(rng.choice(self.cur_start_choices))
                du = int(rng.choice(p["curtail_dur"]))
                mask[s, st:st + du] = True
            if known_events:
                for st, du in known_events:
                    mask[s, st:st + du] = True
        return mask[:, :N]


# ------------------------------------------------------------------ Gap-at-Risk
def gap_samples(load_s, pv_s, down, feeder, window=(W0, W1)):
    """Per-sample evening shortfall in kWh.

    gross = demand the feeder cannot serve from the grid + DT-overload excess (before any battery).
    Solar does not count as supply during an interruption (anti-islanding; rooftop PV trips off).
    """
    a, b = window
    served_by_grid = ~down[:, a:b]
    gap_out = (down[:, a:b] * load_s[:, a:b]).sum(1) * DT_H
    over = np.clip(load_s[:, a:b] - pv_s[:, a:b] - feeder.dt_limit_kw, 0, None) * served_by_grid
    return gap_out + over.sum(1) * DT_H


def gar_summary(gross, battery_available_kwh=0.0, confidences=(0.5, 0.8, 0.9)):
    net = np.maximum(gross - battery_available_kwh, 0)
    lab = {0.5: "likely", 0.8: "p80", 0.9: "p90"}
    return {
        "gross_kwh": {lab[c]: float(np.quantile(gross, c)) for c in confidences},
        "net_of_battery_kwh": {lab[c]: float(np.quantile(net, c)) for c in confidences},
        "prob_any_gap": float((gross > 1e-6).mean()), "n_samples": int(len(gross)),
        "battery_available_kwh": float(battery_available_kwh),
    }
