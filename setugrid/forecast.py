"""Phase 2 - LightGBM quantile forecasting, Tobit suppressed-demand correction,
Conformalized Quantile Regression (CQR), correlated copula scenarios, and Gap-at-Risk.

HONESTY NOTE: every number produced here is tested on SYNTHETIC data only.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import numpy as np
from scipy.stats import norm

try:
    import lightgbm as lgb
except (ImportError, OSError):  # OSError: installed but its OpenMP library is missing (clean macOS)
    lgb = None

from .config import (
    RN1,
    SLOTS_PER_DAY as N,
    DT_H,
    EVENING_START as W0,
    EVENING_END as W1,
    REGIME_POOR_KC,
    REGIME_HEAT_TMAX,
    slot_hours,
)
from . import datagen

COMPS = ("crit", "ess", "comf", "flex")
QUANTILES = (0.10, 0.50, 0.80, 0.90)
LAG = 2   # forecast for day d is issued at 12:00 on D-1, so only complete days <= D-2 are used (no leakage)
COLD_START_DAYS = 7

H = slot_hours()
SIN_H = np.sin(2.0 * np.pi * H / 24.0)
COS_H = np.cos(2.0 * np.pi * H / 24.0)


def _day_regime_scalar(kc_val: float, tmax_val: float) -> str:
    if kc_val < REGIME_POOR_KC:
        return "poor"
    if tmax_val >= REGIME_HEAT_TMAX:
        return "heat"
    return "normal"


def _total_load_day(data: dict, j: int) -> np.ndarray:
    return data["crit"][j] + data["ess"][j] + data["comf"][j] + data["flex"][j]


def day_kc_ratio(data: dict, j: int) -> float:
    return float(data["pv"][j].sum() / max(data["pv_clear"][j].sum(), 1e-6))


# ------------------------------------------------------------------ Tobit suppressed-demand correction & cold-start prior
def detect_curtailed_mask(data: dict) -> np.ndarray:
    """Detect censored/curtailed intervals from grid supply status and voltage flags."""
    grid_up = np.asarray(data["grid_up"], dtype=bool)
    censored = ~grid_up
    if "voltage_pu" in data and data["voltage_pu"] is not None:
        v = np.asarray(data["voltage_pu"], dtype=float)
        if v.shape == grid_up.shape:
            censored = censored | np.isnan(v) | (v < 0.85)
    return censored


def archetype_prior(data: dict, d: int, feeder=None) -> dict[str, np.ndarray]:
    """Deterministic cold-start archetype load prior [96] per component using feeder metadata + weather."""
    fd = feeder or data.get("feeder") or RN1
    nh, ns = fd.n_households, fd.n_shops
    tmax = float(data["tmax"][d]) if "tmax" in data else 33.0
    weekend = bool(data["weekend"][d]) if "weekend" in data else False
    festival = bool(data["festival"][d]) if "festival" in data else False

    ess_kwh = 1.7 * nh * (1.04 if weekend else 1.0) * (1.12 if festival else 1.0)
    cool = 0.15 + 0.0060 * max(tmax - 27.0, 0.0) ** 2.0
    heat = 0.35 if tmax < 24.0 else 0.0
    comf_hh = datagen.kw_from_shape(datagen.SHAPE_COOL, cool * nh) + datagen.kw_from_shape(
        datagen.SHAPE_HEAT_MORN, heat * nh
    )
    shops = datagen.kw_from_shape(
        datagen.SHAPE_SHOP, 6.0 * ns * (1.25 if festival else 1.0) * (1.05 if weekend else 1.0)
    )
    flex = datagen.kw_from_shape(datagen.SHAPE_PUMP, 0.36 * nh) + datagen.kw_from_shape(
        datagen.SHAPE_CHARGER, 0.45 * nh * (1.1 if festival else 1.0)
    )
    return {
        "crit": datagen.critical_profile(fd).copy(),
        "ess": datagen.kw_from_shape(datagen.SHAPE_ESS, ess_kwh),
        "comf": comf_hh + shops,
        "flex": flex,
    }


def tobit_nll(mu: np.ndarray, sigma: np.ndarray, y_obs: np.ndarray, censored: np.ndarray) -> float:
    """Negative log-likelihood of a Tobit left-censored Gaussian model (uncensored pdf, censored 1-Phi)."""
    sigma = np.maximum(np.asarray(sigma, float), 1e-3)
    z = (np.asarray(y_obs, float) - np.asarray(mu, float)) / sigma
    uncens = ~np.asarray(censored, bool)
    ll = np.zeros_like(z, dtype=float)
    if np.any(uncens):
        ll[uncens] = norm.logpdf(z[uncens]) - np.log(sigma[uncens])
    if np.any(censored):
        # Under left-censoring at served load y_obs (true demand >= y_obs), survival prob is 1 - Phi(z)
        ll[censored] = norm.logsf(z[censored])
    return float(-np.mean(ll))


def tobit_impute_component(
    values: np.ndarray,
    censored: np.ndarray,
    tmax: np.ndarray,
    weekend: np.ndarray,
    d_lo: int,
    d_hi: int,
    prior_fn=None,
) -> np.ndarray:
    """Impute true component demand on censored intervals via Tobit truncated-normal expectation.

    Uncensored intervals use observed values; curtailed intervals use same-day-type, weather-weighted
    (mu, sigma) from uncensored history plus E[D | D >= y_obs] = mu + sigma * phi(z) / (1 - Phi(z)).
    """
    out = np.array(values, dtype=float, copy=True)
    lo = max(0, int(d_lo))
    hi = min(len(values), int(d_hi))
    if hi <= lo or not np.any(censored[lo:hi]):
        return out

    hist_idx = np.arange(lo, hi)
    for d in hist_idx:
        if not np.any(censored[d]):
            continue
        same_wk = (weekend[hist_idx] == weekend[d]) & np.any(~censored[hist_idx], axis=1)
        pool = hist_idx[same_wk] if np.sum(same_wk) >= 3 else hist_idx
        w_day = np.exp(-0.5 * ((tmax[pool] - tmax[d]) / 5.0) ** 2)
        prior_d = prior_fn(d) if prior_fn is not None else None
        for s in range(N):
            if not censored[d, s]:
                continue
            unc = ~censored[pool, s]
            if np.sum(unc) >= 3:
                w = w_day[unc]
                w = w / np.maximum(w.sum(), 1e-9)
                vals = values[pool[unc], s]
                mu = float(np.sum(w * vals))
                var = float(np.sum(w * (vals - mu) ** 2))
                sigma = max(np.sqrt(var), 0.05 * max(mu, 1.0), 0.25)
            elif prior_d is not None:
                mu = float(prior_d[s])
                sigma = max(0.10 * mu, 0.25)
            else:
                mu = float(np.mean(values[lo:hi, s]))
                sigma = max(float(np.std(values[lo:hi, s])), 0.25)
            y_obs = float(max(values[d, s], 0.0)) if not censored[d, s] else 0.0
            z = (y_obs - mu) / sigma
            sf = max(float(norm.sf(z)), 1e-6)
            mills = float(norm.pdf(z)) / sf
            out[d, s] = max(y_obs, mu + sigma * mills)
    return out


def impute_suppressed_demand(data: dict, d_lo: int, d_hi: int, feeder=None) -> dict:
    """Detect curtailed intervals and reconstruct uncensored demand from served DT readings."""
    censored = detect_curtailed_mask(data)
    n_days = censored.shape[0]
    tmax = np.asarray(data["tmax"], float)
    weekend = np.asarray(data["weekend"], bool)
    served = {c: np.where(censored, 0.0, data[c]) for c in COMPS}
    imputed = {}
    for c in COMPS:
        imputed[c] = tobit_impute_component(
            served[c],
            censored,
            tmax,
            weekend,
            d_lo,
            d_hi,
            prior_fn=lambda j, comp=c: archetype_prior(data, j, feeder)[comp],
        )
    imputed["total"] = sum(imputed[c] for c in COMPS)
    served["total"] = sum(served[c] for c in COMPS)
    return {
        "censored": censored[:n_days],
        "served": served,
        "imputed": imputed,
        "n_censored_slots": int(censored[max(0, d_lo):min(n_days, d_hi)].sum()),
    }


# ------------------------------------------------------------------ LightGBM feature builders & quantile trainers
def _solar_features_day(data: dict, d: int, kc_series_hist: np.ndarray | None = None) -> np.ndarray:
    """Causal [96, 12] solar feature matrix for target day d (uses only kc <= d - LAG)."""
    doy = int(data["doy"][d]) if "doy" in data else d % 365
    tmax = float(data["tmax"][d]) if "tmax" in data else 33.0
    pv_clear = np.asarray(data["pv_clear"][d], float)
    pv_scale = max(float(np.max(pv_clear)), 1.0)

    hi = max(d - LAG, 0)
    lo14 = max(0, hi - 13)
    if kc_series_hist is not None and len(kc_series_hist) > hi:
        hist_win = kc_series_hist[lo14 : hi + 1]
    else:
        hist_win = np.array([day_kc_ratio(data, j) for j in range(lo14, hi + 1)])
    if len(hist_win) == 0:
        hist_win = np.array([0.65])
    kc_lag2 = float(hist_win[-1])
    kc_lag3 = float(hist_win[-2]) if len(hist_win) > 1 else kc_lag2
    kc_mean7 = float(np.mean(hist_win[-7:]))
    kc_mean14 = float(np.mean(hist_win))
    kc_blend = 0.5 * kc_lag2 + 0.5 * kc_mean14
    kc_std14 = float(np.std(hist_win)) if len(hist_win) > 1 else 0.12

    doy_rad = 2.0 * np.pi * doy / 365.0
    X = np.column_stack(
        [
            SIN_H,
            COS_H,
            np.full(N, np.sin(doy_rad)),
            np.full(N, np.cos(doy_rad)),
            np.full(N, tmax),
            pv_clear / pv_scale,
            np.full(N, kc_lag2),
            np.full(N, kc_lag3),
            np.full(N, kc_mean7),
            np.full(N, kc_mean14),
            np.full(N, kc_blend),
            np.full(N, kc_std14),
        ]
    )
    return X


def _load_features_day(
    data: dict,
    d: int,
    series: np.ndarray,
    prior_total: np.ndarray | None = None,
) -> np.ndarray:
    """Causal [96, 10] load feature matrix for target day d using history <= d - LAG."""
    tmax = float(data["tmax"][d]) if "tmax" in data else 33.0
    weekend = bool(data["weekend"][d]) if "weekend" in data else False
    festival = bool(data["festival"][d]) if "festival" in data else False

    hi = max(d - LAG, 0)
    if hi >= 0 and len(series) > hi:
        lag2 = np.asarray(series[hi], float)
        wk = np.asarray(data["weekend"], bool)
        same = [j for j in range(hi, max(-1, hi - 16), -1) if wk[j] == weekend][:3]
        same_mean = np.mean(series[same], axis=0) if same else lag2
        roll7 = np.mean(series[max(0, hi - 6) : hi + 1], axis=0)
    elif prior_total is not None:
        lag2 = prior_total
        same_mean = prior_total
        roll7 = prior_total
    else:
        lag2 = np.zeros(N)
        same_mean = np.zeros(N)
        roll7 = np.zeros(N)

    cool_deg = max(tmax - 27.0, 0.0) ** 2
    heat_flag = 1.0 if tmax < 24.0 else 0.0
    X = np.column_stack(
        [
            SIN_H,
            COS_H,
            np.full(N, float(weekend)),
            np.full(N, float(festival)),
            np.full(N, tmax),
            np.full(N, cool_deg),
            np.full(N, heat_flag),
            lag2,
            same_mean,
            roll7,
        ]
    )
    return X


def _fit_lgbm_quantile_bundle(
    X: np.ndarray,
    y: np.ndarray,
    quantiles=QUANTILES,
    sample_weight: np.ndarray | None = None,
    max_depth: int = 5,
    num_leaves: int = 23,
    min_data_in_leaf: int = 12,
    num_boost_round: int = 75,
    lambda_l2: float = 0.0,
) -> dict | None:
    if lgb is None or len(X) < 192:
        return None
    ds = lgb.Dataset(X, label=y, weight=sample_weight, free_raw_data=False)
    models = {}
    for q in quantiles:
        params = {
            "objective": "quantile",
            "alpha": float(q),
            "max_depth": max_depth,
            "num_leaves": num_leaves,
            "learning_rate": 0.06,
            "min_data_in_leaf": min_data_in_leaf,
            "lambda_l2": lambda_l2,
            "feature_fraction": 0.9,
            "num_threads": 1,
            "verbose": -1,
            "seed": 42,
        }
        models[q] = lgb.train(params, ds, num_boost_round=num_boost_round)
    return models


def _predict_lgbm_quantile_bundle(models: dict, X: np.ndarray, quantiles=QUANTILES) -> dict[float, np.ndarray]:
    raw = np.vstack([models[q].predict(X) for q in quantiles])
    mono = np.maximum.accumulate(raw, axis=0)
    return {q: mono[i] for i, q in enumerate(quantiles)}


def reconcile_hierarchy(
    comp_preds: dict[str, dict[float, np.ndarray]],
    total_pred: dict[float, np.ndarray],
    quantiles=QUANTILES,
    total_weight: float = 0.5,
) -> tuple[dict[str, dict[float, np.ndarray]], dict[float, np.ndarray]]:
    """Hierarchical load reconciliation: ensures sum(components) == total at every slot and quantile."""
    rec_comps = {c: {} for c in COMPS}
    rec_total = {}
    for q in quantiles:
        comp_stack = np.vstack([np.maximum(comp_preds[c][q], 0.0) for c in COMPS])
        comp_sum = comp_stack.sum(axis=0)
        tot_q = np.maximum(total_pred[q], 0.0)
        blended = total_weight * tot_q + (1.0 - total_weight) * comp_sum
        scale = np.where(comp_sum > 1e-6, blended / np.maximum(comp_sum, 1e-6), 0.0)
        rec_total[q] = blended
        for i, c in enumerate(COMPS):
            rec_comps[c][q] = np.where(comp_sum > 1e-6, comp_stack[i] * scale, blended / len(COMPS))

    # Re-enforce quantile non-crossing after reconciliation
    tot_mono = np.maximum.accumulate(np.vstack([rec_total[q] for q in quantiles]), axis=0)
    for i, q in enumerate(quantiles):
        rec_total[q] = tot_mono[i]
    for c in COMPS:
        c_mono = np.maximum.accumulate(np.vstack([rec_comps[c][q] for q in quantiles]), axis=0)
        for i, q in enumerate(quantiles):
            rec_comps[c][q] = c_mono[i]
    # Exact sum adjustment on crit/ess/comf/flex after monotonicity
    for i, q in enumerate(quantiles):
        s_now = sum(rec_comps[c][q] for c in COMPS)
        rec_total[q] = s_now
    return rec_comps, rec_total


# ------------------------------------------------------------------ Conformalized Quantile Regression (CQR + Online ACI)
@dataclass
class CQRCalibrator:
    """Conformalized Quantile Regression with online Adaptive Conformal Inference (ACI)."""

    alpha_target: float = 0.20
    gamma: float = 0.05
    cal_window: int = 30
    alpha_t: float = 0.20
    margin: float = 0.0
    score_history: list[np.ndarray] = field(default_factory=list)
    cov_history: list[float] = field(default_factory=list)

    def _compute_margin(self) -> float:
        if not self.score_history:
            return 0.0
        scores = np.concatenate(self.score_history[-self.cal_window:])
        n = len(scores)
        if n == 0:
            return 0.0
        level = float(np.clip(np.ceil((1.0 - self.alpha_t) * (n + 1)) / n, 0.0, 1.0))
        return float(np.quantile(scores, level))

    def calibrate_batch(
        self,
        y_list: list[np.ndarray],
        lo_list: list[np.ndarray],
        hi_list: list[np.ndarray],
        mask_list: list[np.ndarray] | None = None,
    ) -> None:
        self.score_history.clear()
        self.cov_history.clear()
        self.alpha_t = self.alpha_target
        for idx, (y, lo, hi) in enumerate(zip(y_list, lo_list, hi_list)):
            m = np.ones_like(y, dtype=bool) if mask_list is None else np.asarray(mask_list[idx], bool)
            if not np.any(m):
                continue
            if self.score_history:
                self.margin = self._compute_margin()
                lo_c, hi_c = self.apply(lo[m], hi[m])
                cov = float(np.mean((y[m] >= lo_c) & (y[m] <= hi_c)))
                self.cov_history.append(cov)
                miss = 1.0 - cov
                self.alpha_t = float(np.clip(self.alpha_t + self.gamma * (self.alpha_target - miss), 0.02, 0.50))
            scores = np.maximum(lo[m] - y[m], y[m] - hi[m])
            self.score_history.append(scores)
        self.margin = self._compute_margin()

    def apply(self, q_lo: np.ndarray, q_hi: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        lo = np.maximum(np.asarray(q_lo, float) - self.margin, 0.0)
        hi = np.maximum(np.asarray(q_hi, float) + self.margin, lo)
        return lo, hi

    def update(
        self,
        y_obs: np.ndarray,
        q_lo_raw: np.ndarray,
        q_hi_raw: np.ndarray,
        mask: np.ndarray | None = None,
    ) -> float:
        m = np.ones_like(y_obs, dtype=bool) if mask is None else np.asarray(mask, bool)
        if not np.any(m):
            return float("nan")
        lo_c, hi_c = self.apply(q_lo_raw[m], q_hi_raw[m])
        cov = float(np.mean((y_obs[m] >= lo_c) & (y_obs[m] <= hi_c)))
        self.cov_history.append(cov)
        miss = 1.0 - cov
        self.alpha_t = float(np.clip(self.alpha_t + self.gamma * (self.alpha_target - miss), 0.02, 0.50))
        scores = np.maximum(q_lo_raw[m] - y_obs[m], y_obs[m] - q_hi_raw[m])
        self.score_history.append(scores)
        if len(self.score_history) > self.cal_window:
            self.score_history = self.score_history[-self.cal_window:]
        self.margin = self._compute_margin()
        return cov

    def trust_summary(self, window: int = 14) -> dict:
        recent = self.cov_history[-window:]
        if not recent:
            return {
                "rolling_14d_coverage": None,
                "nominal_coverage": 1.0 - self.alpha_target,
                "current_alpha": float(self.alpha_t),
                "conformal_margin": float(self.margin),
                "trust_score": None,
                "status": "calibrating",
                "n_days": 0,
            }
        cov = float(np.mean(recent))
        nominal = 1.0 - self.alpha_target
        err = abs(cov - nominal)
        trust = float(np.clip(1.0 - err / 0.25, 0.0, 1.0))
        if len(recent) < 7:
            status = "calibrating"
        elif 0.77 <= cov <= 0.83:
            status = "trusted"
        else:
            status = "watch"
        return {
            "rolling_14d_coverage": cov,
            "nominal_coverage": nominal,
            "current_alpha": float(self.alpha_t),
            "conformal_margin": float(self.margin),
            "trust_score": trust,
            "status": status,
            "n_days": len(recent),
        }


# ------------------------------------------------------------------ Unified Forecast Engine
class ForecastEngine:
    """LightGBM quantile forecaster + Tobit imputation + hierarchical reconciliation + CQR."""

    def __init__(self, feeder=None):
        self.feeder = feeder
        self.load_models: dict[str, dict | None] = {}
        self.solar_models: dict | None = None
        self.load_cqr = CQRCalibrator(alpha_target=0.20, gamma=0.08)
        self.solar_cqr = CQRCalibrator(alpha_target=0.20, gamma=0.08)
        self.imputed_cache: dict | None = None
        self.imputed_hi: int = 0
        self.imputed_data_id: int = 0
        self.kc_hist: np.ndarray = np.array([])
        self.kc_data_id: int = 0
        self.n_train_days: int = 0

    def _get_imputed(self, data: dict, d: int) -> dict[str, np.ndarray]:
        need_hi = max(d - LAG + 1, 1)
        did = id(data)
        if self.imputed_cache is not None and self.imputed_data_id == did and self.imputed_hi >= need_hi:
            return self.imputed_cache["imputed"]
        imp = impute_suppressed_demand(data, 0, need_hi, self.feeder)
        self.imputed_cache = imp
        self.imputed_hi = need_hi
        self.imputed_data_id = did
        return imp["imputed"]

    def fit(self, data: dict, d_lo: int, d_hi: int) -> "ForecastEngine":
        lo = max(0, int(d_lo))
        hi = min(len(data["pv"]), int(d_hi))
        self.n_train_days = max(0, hi - lo)
        self.imputed_cache = impute_suppressed_demand(data, 0, hi, self.feeder)
        self.imputed_hi = hi
        self.imputed_data_id = id(data)
        imputed = self.imputed_cache["imputed"]

        n_all = len(data["pv"])
        self.kc_hist = np.array([day_kc_ratio(data, j) for j in range(min(hi, n_all))])
        self.kc_data_id = id(data)

        train_days = [j for j in range(max(lo, LAG + 3), hi)]
        if len(train_days) >= 4:
            # Load models (per component + aggregate total)
            for key in (*COMPS, "total"):
                Xs, ys = [], []
                series = imputed[key]
                for j in train_days:
                    Xs.append(_load_features_day(data, j, series))
                    ys.append(series[j])
                self.load_models[key] = _fit_lgbm_quantile_bundle(np.vstack(Xs), np.concatenate(ys))

            # Solar model predicts residual kc_slot - kc_blend on daytime slots (extrapolates cleanly across seasons)
            Xs_s, ys_s, ws_s = [], [], []
            for j in train_days:
                day_mask = data["pv_clear"][j] > 1.0
                if not np.any(day_mask):
                    continue
                X_d = _solar_features_day(data, j, self.kc_hist)
                kc_blend = X_d[0, 10]  # 0.5 * kc_lag2 + 0.5 * kc_mean14
                kc_slot = np.clip(data["pv"][j] / np.maximum(data["pv_clear"][j], 1e-6), 0.03, 1.05)
                Xs_s.append(X_d[day_mask])
                ys_s.append(kc_slot[day_mask] - kc_blend)
                ws_s.append(data["pv_clear"][j][day_mask])
            if Xs_s:
                self.solar_models = _fit_lgbm_quantile_bundle(
                    np.vstack(Xs_s),
                    np.concatenate(ys_s),
                    sample_weight=np.concatenate(ws_s),
                    max_depth=3,
                    num_leaves=7,
                    min_data_in_leaf=45,
                    num_boost_round=45,
                    lambda_l2=5.0,
                )

            # Calibrate CQR on tail of training window (load in kW, solar in clear-sky index kc)
            cal_days = train_days[-min(28, len(train_days)):]
            y_l, lo_l, hi_l = [], [], []
            y_s, lo_s, hi_s, m_s = [], [], [], []
            for j in cal_days:
                lp = self.predict_load_raw(data, j)
                y_l.append(imputed["total"][j])
                lo_l.append(lp["total"][0.10])
                hi_l.append(lp["total"][0.90])

                sp_kc = self.predict_solar_kc_raw(data, j)
                day_mask = data["pv_clear"][j] > 1.0
                kc_act = np.where(day_mask, np.clip(data["pv"][j] / np.maximum(data["pv_clear"][j], 1e-6), 0.0, 1.05), 0.0)
                y_s.append(kc_act)
                lo_s.append(sp_kc[0.10])
                hi_s.append(sp_kc[0.90])
                m_s.append(day_mask)
            self.load_cqr.calibrate_batch(y_l, lo_l, hi_l)
            self.solar_cqr.calibrate_batch(y_s, lo_s, hi_s, m_s)
        return self

    def _cold_start_weight(self, d: int) -> float:
        """Blend factor for historical/model forecast vs archetype prior when <= 7 days exist."""
        n_avail = min(self.n_train_days, max(d - LAG + 1, 0))
        if n_avail <= 0:
            return 0.0
        if n_avail >= COLD_START_DAYS:
            return 1.0
        return float(n_avail / float(COLD_START_DAYS))

    def predict_load_raw(self, data: dict, d: int) -> dict:
        prior = archetype_prior(data, d, self.feeder)
        prior_tot = sum(prior[c] for c in COMPS)
        w = self._cold_start_weight(d)
        imputed = self._get_imputed(data, d)

        comp_preds = {}
        for c in COMPS:
            models = self.load_models.get(c)
            if models is not None and w > 0:
                X = _load_features_day(data, d, imputed[c], prior[c])
                pred = _predict_lgbm_quantile_bundle(models, X)
                if w < 1.0:
                    pred = {q: w * pred[q] + (1.0 - w) * prior[c] for q in QUANTILES}
            else:
                scales = {0.10: 0.90, 0.50: 1.00, 0.80: 1.08, 0.90: 1.13}
                pred = {q: prior[c] * scales[q] for q in QUANTILES}
            comp_preds[c] = pred

        tot_models = self.load_models.get("total")
        if tot_models is not None and w > 0:
            X_tot = _load_features_day(data, d, imputed["total"], prior_tot)
            tot_pred = _predict_lgbm_quantile_bundle(tot_models, X_tot)
            if w < 1.0:
                tot_pred = {q: w * tot_pred[q] + (1.0 - w) * prior_tot for q in QUANTILES}
        else:
            scales = {0.10: 0.90, 0.50: 1.00, 0.80: 1.08, 0.90: 1.13}
            tot_pred = {q: prior_tot * scales[q] for q in QUANTILES}

        rec_comps, rec_tot = reconcile_hierarchy(comp_preds, tot_pred)
        return {"components": rec_comps, "total": rec_tot}

    def predict_load(self, data: dict, d: int) -> dict:
        raw = self.predict_load_raw(data, d)
        lo_c, hi_c = self.load_cqr.apply(raw["total"][0.10], raw["total"][0.90])
        tot = dict(raw["total"])
        tot[0.10] = np.minimum(lo_c, tot[0.50])
        tot[0.90] = np.maximum(hi_c, tot[0.80])
        # Proportionally reconcile components to CQR-adjusted total so sum(components) == total at all quantiles
        comps = {c: dict(raw["components"][c]) for c in COMPS}
        for q in (0.10, 0.90):
            s_raw = np.maximum(sum(comps[c][q] for c in COMPS), 1e-9)
            scale = tot[q] / s_raw
            for c in COMPS:
                comps[c][q] = comps[c][q] * scale
        return {"components": comps, "total": tot, "raw_total": raw["total"]}

    def predict_solar_kc_raw(self, data: dict, d: int) -> dict[float, np.ndarray]:
        need_hi = max(d - LAG + 1, 1)
        did = id(data)
        if self.kc_data_id == did and len(self.kc_hist) >= need_hi:
            kc_hist = self.kc_hist
        else:
            kc_hist = np.array([day_kc_ratio(data, j) for j in range(need_hi)])
            self.kc_hist = kc_hist
            self.kc_data_id = did
        if self.solar_models is not None:
            X = _solar_features_day(data, d, kc_hist)
            kc_blend = X[0, 10]
            dkc_q = _predict_lgbm_quantile_bundle(self.solar_models, X)
            return {q: np.clip(kc_blend + dkc_q[q], 0.03, 1.05) for q in QUANTILES}
        khat = fc_kc_hat(data, d)
        scales = {0.10: 0.72, 0.50: 1.00, 0.80: 1.15, 0.90: 1.24}
        return {q: np.full(N, np.clip(khat * scales[q], 0.03, 1.05)) for q in QUANTILES}

    def predict_solar_raw(self, data: dict, d: int) -> dict[float, np.ndarray]:
        pv_clear = np.asarray(data["pv_clear"][d], float)
        kc_q = self.predict_solar_kc_raw(data, d)
        return {q: pv_clear * kc_q[q] for q in QUANTILES}

    def predict_solar(self, data: dict, d: int) -> dict:
        pv_clear = np.asarray(data["pv_clear"][d], float)
        day_mask = pv_clear > 1.0
        kc_raw = self.predict_solar_kc_raw(data, d)
        lo_kc, hi_kc = self.solar_cqr.apply(kc_raw[0.10], kc_raw[0.90])
        lo_kc = np.clip(lo_kc, 0.0, kc_raw[0.50])
        hi_kc = np.clip(np.maximum(hi_kc, kc_raw[0.80]), 0.0, 1.05)
        out = {q: np.where(day_mask, pv_clear * kc_raw[q], 0.0) for q in QUANTILES}
        out[0.10] = np.where(day_mask, pv_clear * lo_kc, 0.0)
        out[0.90] = np.where(day_mask, pv_clear * hi_kc, 0.0)
        out["raw"] = {q: pv_clear * kc_raw[q] for q in QUANTILES}
        out["kc_raw"] = kc_raw
        return out


# ------------------------------------------------------------------ Backwards-compatible point forecast API
def fc_load_components(data: dict, d: int, engine: ForecastEngine | None = None) -> dict[str, np.ndarray]:
    """Hierarchical LightGBM quantile median (with cold-start & Tobit correction), or seasonal-naive fallback."""
    if engine is not None:
        pred = engine.predict_load(data, d)
        return {c: pred["components"][c][0.50].copy() for c in COMPS}
    n_avail = max(d - LAG + 1, 0)
    prior = archetype_prior(data, d)
    if n_avail == 0:
        return prior
    wk = data["weekend"]
    idx = [j for j in range(d - LAG, max(-1, d - 16 - LAG), -1) if wk[j] == wk[d]][:3] or [max(d - LAG, 0)]
    imp = impute_suppressed_demand(data, max(0, d - 16 - LAG), max(d - LAG + 1, 1))["imputed"]
    hist_comp = {c: imp[c][idx].mean(0) for c in COMPS}
    if n_avail < COLD_START_DAYS:
        w = n_avail / float(COLD_START_DAYS)
        return {c: w * hist_comp[c] + (1.0 - w) * prior[c] for c in COMPS}
    return hist_comp


def fc_kc_hat(data: dict, d: int, engine: ForecastEngine | None = None) -> float:
    """Clear-sky index day-ahead point forecast (LightGBM median ratio if engine provided, else persistence blend)."""
    if engine is not None:
        pred = engine.predict_solar(data, d)
        clear_sum = max(float(data["pv_clear"][d].sum()), 1e-6)
        return float(np.clip(pred[0.50].sum() / clear_sum, 0.03, 1.05))
    hi = max(d - LAG, 0)
    ratios = np.array([day_kc_ratio(data, j) for j in range(max(0, hi - 13), hi + 1)])
    return float(0.5 * ratios[-1] + 0.5 * ratios.mean())


def fc_solar(data: dict, d: int, engine: ForecastEngine | None = None) -> np.ndarray:
    if engine is not None:
        return engine.predict_solar(data, d)[0.50].copy()
    return data["pv_clear"][d] * fc_kc_hat(data, d)


def fc_total_load(data: dict, d: int, engine: ForecastEngine | None = None) -> np.ndarray:
    return sum(fc_load_components(data, d, engine=engine).values())


# ------------------------------------------------------------------ Paired Residual Library & Correlated Copula Bootstrap
class ResidualLibrary:
    """Paired historical residual library indexed by weather regime, carrying the fitted ForecastEngine."""

    def __init__(self, lr: np.ndarray, dk: np.ndarray, regimes: np.ndarray, engine: ForecastEngine):
        self.lr = lr
        self.dk = dk
        self.regimes = regimes
        self.engine = engine
        # Estimate scalar daily correlation between mean load error and daytime solar kc error for copula sampling
        l_day = np.log(np.maximum(lr[:, W0:W1].mean(axis=1), 1e-3))
        s_day = dk[:, 32:64].mean(axis=1)
        if len(l_day) >= 4 and np.std(l_day) > 1e-6 and np.std(s_day) > 1e-6:
            self.corr_ls = float(np.clip(np.corrcoef(l_day, s_day)[0, 1], -0.85, 0.85))
        else:
            self.corr_ls = 0.0

    def __getitem__(self, idx: int) -> np.ndarray:
        if idx == 0:
            return self.lr
        if idx == 1:
            return self.dk
        raise IndexError(idx)

    def __len__(self) -> int:
        return 2


def residual_library(
    data: dict,
    d_lo: int,
    d_hi: int,
    engine: ForecastEngine | None = None,
    feeder=None,
) -> ResidualLibrary:
    """Fit LightGBM + Tobit + CQR on [d_lo, d_hi) and build paired (load ratio, kc delta, regime) vectors."""
    lo = max(0, int(d_lo))
    hi = min(len(data["pv"]), int(d_hi))
    eng = engine if engine is not None else ForecastEngine(feeder=feeder or data.get("feeder")).fit(data, lo, hi)
    imputed = eng.imputed_cache["imputed"] if eng.imputed_cache is not None else impute_suppressed_demand(data, lo, hi, feeder)["imputed"]

    lr, dk, regimes = [], [], []
    for j in range(max(lo, LAG + 3), hi):
        f_load = fc_total_load(data, j, engine=eng)
        a_load = imputed["total"][j]
        lr.append(np.clip(a_load / np.maximum(f_load, 1e-6), 0.4, 2.5))

        khat = fc_kc_hat(data, j, engine=eng)
        f_pv = fc_solar(data, j, engine=eng)
        day = data["pv_clear"][j] > 1.0
        kc_act = np.where(day, data["pv"][j] / np.maximum(data["pv_clear"][j], 1e-6), khat)
        kc_fc = np.where(day, f_pv / np.maximum(data["pv_clear"][j], 1e-6), khat)
        dk.append(np.where(day, kc_act - kc_fc, 0.0))

        kc_j = day_kc_ratio(data, j)
        tmax_j = float(data["tmax"][j]) if "tmax" in data else 33.0
        regimes.append(_day_regime_scalar(kc_j, tmax_j))

    if not lr:
        lr = [np.ones(N)]
        dk = [np.zeros(N)]
        regimes = ["normal"]
    return ResidualLibrary(np.array(lr), np.array(dk), np.array(regimes), eng)


def bootstrap_paths(
    data: dict,
    d: int,
    lib,
    S: int,
    rng,
    regime: str | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """S correlated joint sample paths of (total load, solar) for day d via regime-matched Gaussian copula."""
    lr, dk = lib[0], lib[1]
    eng = getattr(lib, "engine", None)
    regimes = getattr(lib, "regimes", None)

    if eng is not None:
        lp = eng.predict_load(data, d)
        sp = eng.predict_solar(data, d)
        f_load = lp["total"][0.50]
        f_pv = sp[0.50]
        khat = float(np.clip(f_pv.sum() / max(float(data["pv_clear"][d].sum()), 1e-6), 0.03, 1.05))
        # CQR width scaling: when adaptive CQR widens/narrows intervals relative to raw bands, reflect in path spread
        raw_w = np.maximum(lp["raw_total"][0.90] - lp["raw_total"][0.10], 1e-3)
        cqr_w = np.maximum(lp["total"][0.90] - lp["total"][0.10], 1e-3)
        load_spread_mult = np.clip(float(np.median(cqr_w / raw_w)), 0.85, 1.45)
    else:
        f_load = fc_total_load(data, d)
        khat = fc_kc_hat(data, d)
        f_pv = data["pv_clear"][d] * khat
        load_spread_mult = 1.0

    # Determine target regime from day-ahead clear-sky forecast & Tmax
    if regime is None:
        tmax_d = float(data["tmax"][d]) if "tmax" in data else 33.0
        regime = _day_regime_scalar(khat, tmax_d)

    n_lib = len(lr)
    all_idx = np.arange(n_lib)
    if regimes is not None and len(regimes) == n_lib:
        reg_idx = np.where(regimes == regime)[0]
        if len(reg_idx) >= 8:
            # 80% matching-regime paired days + 20% full library for tail diversity
            n_match = int(round(0.8 * S))
            idx_m = rng.choice(reg_idx, size=n_match, replace=True)
            idx_a = rng.choice(all_idx, size=S - n_match, replace=True)
            joint_idx = np.concatenate([idx_m, idx_a])
            rng.shuffle(joint_idx)
        else:
            joint_idx = rng.choice(all_idx, size=S, replace=True)
    else:
        joint_idx = rng.choice(all_idx, size=S, replace=True)

    # Correlated Gaussian copula perturbation preserving joint load-solar error correlation
    corr = float(getattr(lib, "corr_ls", 0.0))
    cov = np.array([[1.0, corr], [corr, 1.0]])
    z_joint = rng.multivariate_normal([0.0, 0.0], cov, size=S)

    lr_samp = lr[joint_idx]
    lr_scaled = 1.0 + (lr_samp - 1.0) * load_spread_mult
    load_jit = np.exp(0.025 * z_joint[:, 0:1])
    load = np.maximum(f_load[None, :] * lr_scaled * load_jit, 0.0)

    pv_clear_d = np.asarray(data["pv_clear"][d], float)
    kc_base = np.where(pv_clear_d > 1.0, f_pv / np.maximum(pv_clear_d, 1e-6), khat)
    dk_samp = dk[joint_idx]
    solar_jit = 0.025 * z_joint[:, 1:2]
    kc_paths = np.clip(kc_base[None, :] + dk_samp + solar_jit, 0.0, 1.05)
    pv = pv_clear_d[None, :] * kc_paths
    return load, pv


def band(samples, qs=QUANTILES):
    return {f"q{int(q*100)}": np.quantile(samples, q, axis=0) for q in qs}


# ------------------------------------------------------------------ evaluation (Phase 2)
def evaluate_forecaster(data, train_window=120, first_test=120, S=None, seed=0, refit_every=14):
    """Rolling-origin evaluation of LightGBM + Tobit + hierarchical reconciliation + online CQR."""
    n_days = data["pv"].shape[0]
    cov = {"load": [], "solar": []}
    pin = {"load": {q: [] for q in QUANTILES}, "solar": {q: [] for q in QUANTILES}}
    mae = {"load_fc": [], "solar_fc": [], "load_persist": [], "solar_persist": []}
    ev_cov = {"load": [], "solar": []}
    below80 = {"load": [], "solar": []}
    hierarchy_max_err = 0.0
    tobit_censored_mae, naive_censored_mae = [], []

    eng: ForecastEngine | None = None
    last_fit = -999
    load_cqr = CQRCalibrator(alpha_target=0.20, gamma=0.08)
    solar_cqr = CQRCalibrator(alpha_target=0.20, gamma=0.08)

    # Pre-compute full censored mask once for Tobit vs naive ablation metrics
    cens_all = detect_curtailed_mask(data)

    for d in range(first_test, n_days):
        if eng is None or (d - last_fit) >= refit_every:
            eng = ForecastEngine(feeder=data.get("feeder")).fit(data, d - train_window, d - LAG + 1)
            # Carry forward online ACI state across refits
            if last_fit >= 0:
                eng.load_cqr.alpha_t = load_cqr.alpha_t
                eng.solar_cqr.alpha_t = solar_cqr.alpha_t
                eng.load_cqr.cov_history = list(load_cqr.cov_history)
                eng.solar_cqr.cov_history = list(solar_cqr.cov_history)
            else:
                load_cqr = eng.load_cqr
                solar_cqr = eng.solar_cqr
            last_fit = d

        # Online ACI update for day (d - LAG) once its actuals are complete
        d_obs = d - LAG
        if d_obs >= first_test:
            obs_imp = impute_suppressed_demand(data, max(0, d_obs - 30), d_obs + 1, data.get("feeder"))["imputed"]["total"][d_obs]
            lp_obs = eng.predict_load_raw(data, d_obs)
            load_cqr.update(obs_imp, lp_obs["total"][0.10], lp_obs["total"][0.90])
            sp_obs = eng.predict_solar_kc_raw(data, d_obs)
            day_m_obs = data["pv_clear"][d_obs] > 1.0
            kc_obs = np.where(day_m_obs, np.clip(data["pv"][d_obs] / np.maximum(data["pv_clear"][d_obs], 1e-6), 0.0, 1.05), 0.0)
            solar_cqr.update(kc_obs, sp_obs[0.10], sp_obs[0.90], mask=day_m_obs)

        # Sync calibrated margins into engine for day d prediction
        eng.load_cqr = load_cqr
        eng.solar_cqr = solar_cqr

        lp = eng.predict_load(data, d)
        sp = eng.predict_solar(data, d)
        pv_clear = data["pv_clear"][d]
        a_load = _total_load_day(data, d)
        a_pv = data["pv"][d]

        # Track hierarchical reconciliation identity sum(components) == total
        for q in QUANTILES:
            comp_sum = sum(lp["components"][c][q] for c in COMPS)
            hierarchy_max_err = max(hierarchy_max_err, float(np.max(np.abs(comp_sum - lp["total"][q]))))

        # Evaluate Tobit imputation accuracy on censored slots of day d
        if np.any(cens_all[d]):
            imp_day = impute_suppressed_demand(data, max(0, d - 30), d + 1, data.get("feeder"))["imputed"]["total"][d]
            c_m = cens_all[d]
            tobit_censored_mae.append(float(np.mean(np.abs(a_load[c_m] - imp_day[c_m]))))
            naive_censored_mae.append(float(np.mean(a_load[c_m])))  # naive served load = 0 during outage

        for name, qv, act in (("load", lp["total"], a_load), ("solar", sp, a_pv)):
            inside = (act >= qv[0.10]) & (act <= qv[0.90])
            mask = slice(None) if name == "load" else (pv_clear > 1.0)
            cov[name].append(inside[mask].mean())
            ev_cov[name].append(inside[W0:W1].mean() if name == "load" else np.nan)
            below80[name].append((act <= qv[0.80])[mask].mean())
            for q in QUANTILES:
                diff = act - qv[q]
                pin[name][q].append(np.mean(np.maximum(q * diff, (q - 1) * diff)[mask]))

        mae["load_fc"].append(np.abs(a_load - lp["total"][0.50]).mean())
        mae["solar_fc"].append(np.abs(a_pv - sp[0.50])[pv_clear > 1].mean())
        mae["load_persist"].append(np.abs(a_load - _total_load_day(data, d - LAG)).mean())
        mae["solar_persist"].append(np.abs(a_pv - data["pv"][d - LAG])[pv_clear > 1].mean())

    load_trust = load_cqr.trust_summary()
    solar_trust = solar_cqr.trust_summary()
    return {
        "n_test_days": n_days - first_test,
        "train_window_days": train_window,
        "model": "LightGBM quantile (q10/q50/q80/q90) + Tobit suppressed-demand + hierarchical reconciliation + online CQR",
        "interval_q10_q90_coverage_nominal_0.80": {k: float(np.mean(v)) for k, v in cov.items()},
        "q80_coverage_nominal_0.80": {k: float(np.mean(v)) for k, v in below80.items()},
        "evening_load_interval_coverage": float(np.nanmean(ev_cov["load"])),
        "pinball_loss_kw": {k: {f"q{int(q*100)}": float(np.mean(v)) for q, v in d_.items()} for k, d_ in pin.items()},
        "mae_kw": {k: float(np.mean(v)) for k, v in mae.items()},
        "forecast_trust": {"load": load_trust, "solar": solar_trust},
        "hierarchical_reconciliation_max_error_kw": float(hierarchy_max_err),
        "tobit_suppressed_demand_ablation": {
            "n_curtailed_test_days": len(tobit_censored_mae),
            "naive_censored_mae_kw": float(np.mean(naive_censored_mae)) if naive_censored_mae else None,
            "tobit_imputed_mae_kw": float(np.mean(tobit_censored_mae)) if tobit_censored_mae else None,
        },
        "label": "Tested on SYNTHETIC data only. LightGBM quantile + Tobit imputation + CQR + correlated copula bootstrap.",
    }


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

    def durations(self):
        """Lengths (slots) of all past cuts seen in training, announced or not."""
        p = self.params["all"]
        n = lambda k: int(round(p[k] * p["n_days"]))
        return np.concatenate([p["trip_dur"] if n("trip_rate") else [], p["curtail_dur"] if n("curtail_p") else []])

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
