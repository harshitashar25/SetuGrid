"""Phase 2 checkpoint: forecast evaluation + Gap-at-Risk worked example."""
from __future__ import annotations
import json, os, numpy as np
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from .config import RN1, slot_hours, BatterySpec, EVENING_START as W0, EVENING_END as W1
from . import datagen, forecast as F

OUT = os.path.join(os.path.dirname(os.path.dirname(__file__)), "out")
H = slot_hours()


def worked_example(y, seed=11, verbose=True):
    """Monsoon evening: Gap-at-Risk from forecast bands + outage risk learned from the year history."""
    n = 365
    hist = datagen.build_history()
    rm = F.RiskModel.fit(hist["events"], hist["regime"], hist["n_days"])
    # pick a representative monsoon day (poor-solar forecast) in the test period
    cand = [d for d in range(130, n) if 190 <= y["doy"][d] <= 250 and not y["weekend"][d]
            and F.fc_kc_hat(y, d) < REGIME_POOR]
    d = cand[len(cand) // 2]
    lib = F.residual_library(y, d - 120, d - F.LAG + 1)
    out = {"day_index": int(d), "regime_forecast": "poor",
           "risk_params_poor": {k: (float(v) if np.isscalar(v) else float(np.mean(v)) * 15)
                                for k, v in rm.rates("poor").items() if k in ("trip_rate", "curtail_p", "trip_dur", "curtail_dur")}}
    bat = BatterySpec(30)
    avail = bat.usable * 0.95        # PRD energy check: 25.5 kWh usable x 0.95
    for S in (80, 400, 4000):
        rng = np.random.default_rng(seed)
        load_s, pv_s = F.bootstrap_paths(y, d, lib, S, rng)
        down = rm.sample_masks(rng, S, "poor")
        g = F.gap_samples(load_s, pv_s, down, RN1)
        out[f"S={S}"] = F.gar_summary(g, avail)
    if verbose:
        print(json.dumps(out, indent=1))
    return out, rm, d, lib


REGIME_POOR = 0.45


def run(y=None, verbose=True):
    if y is None:
        y = datagen.build_year()
    ev = F.evaluate_forecaster(y)
    if verbose:
        print(json.dumps(ev, indent=1))
    ex, rm, d, lib = worked_example(y, verbose=verbose)
    json.dump({"forecast_eval": ev, "gar_worked_example": ex}, open(os.path.join(OUT, "phase2_stats.json"), "w"), indent=1)
    # plot: bands for a monsoon day and a clear day + GaR histogram
    rng = np.random.default_rng(3)
    fig, axs = plt.subplots(1, 3, figsize=(16, 4.3))
    for ax, dd, ttl in [(axs[0], d, "Monsoon day: load & solar bands"), (axs[1], 141, "Clear day: load & solar bands")]:
        lb = F.bootstrap_paths(y, dd, F.residual_library(y, dd - 120, dd - F.LAG + 1), 600, rng)
        for samp, col, lab, act in ((lb[0], "#12355b", "Load", datagen.total_load(y)[dd]), (lb[1], "#e8a317", "Solar", y["pv"][dd])):
            q = F.band(samp)
            ax.fill_between(H, q["q10"], q["q90"], color=col, alpha=.18)
            ax.fill_between(H, q["q50"], q["q80"], color=col, alpha=.25)
            ax.plot(H, q["q50"], color=col, lw=1.5, label=f"{lab} q50 (bands q10/q80/q90)")
            ax.plot(H, act, color=col, lw=1, ls=":", label=f"{lab} actual")
        ax.axvspan(17.5, 23.5, color="#888", alpha=.1); ax.set_title(ttl); ax.set_xlabel("hour"); ax.set_ylabel("kW"); ax.grid(alpha=.3)
    axs[0].legend(fontsize=7)
    g = None
    rng = np.random.default_rng(11)
    load_s, pv_s = F.bootstrap_paths(y, d, lib, 4000, rng)
    g = F.gap_samples(load_s, pv_s, rm.sample_masks(rng, 4000, "poor"), RN1)
    ax = axs[2]
    ax.hist(g, bins=40, color="#12355b", alpha=.8)
    for q, c in ((.5, "g"), (.8, "orange"), (.9, "r")):
        ax.axvline(np.quantile(g, q), color=c, label=f"{int(q*100)}%: {np.quantile(g,q):.0f} kWh")
    ax.set_title("Monsoon-evening shortfall distribution (gross, 17:30-23:30)"); ax.set_xlabel("kWh"); ax.legend(); ax.grid(alpha=.3)
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "phase2_forecast_gar.png"), dpi=125); plt.close(fig)
    return ex


if __name__ == "__main__":
    run()
