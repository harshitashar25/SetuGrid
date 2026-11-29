"""Phase 1 checkpoint: generate the synthetic year and plot the evening gap."""
from __future__ import annotations
import numpy as np, json, os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from .config import RN1, SCENARIOS, slot_hours, DT_H, SLOTS_PER_DAY as N
from .datagen import build_year, build_scenario_days, total_load

OUT = os.path.join(os.path.dirname(os.path.dirname(__file__)), "out")
DATA = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")


def run(seed=2026, verbose=True):
    os.makedirs(OUT, exist_ok=True); os.makedirs(DATA, exist_ok=True)
    y = build_year(seed)
    tot = total_load(y)
    np.savez_compressed(os.path.join(DATA, "rn1_year_15min.npz"), **{k: v for k, v in y.items()
                        if isinstance(v, np.ndarray)})
    # CSV (long format) for transparency
    import pandas as pd
    t = pd.date_range("2025-01-01", periods=365 * N, freq="15min")
    df = pd.DataFrame(dict(timestamp=t, solar_kw=y["pv"].ravel(), load_total_kw=tot.ravel(),
                           load_critical_kw=y["crit"].ravel(), load_essential_kw=y["ess"].ravel(),
                           load_comfort_kw=y["comf"].ravel(), load_flexible_kw=y["flex"].ravel(),
                           grid_up=y["grid_up"].ravel().astype(int)))
    df.round(3).to_csv(os.path.join(DATA, "rn1_year_15min.csv"), index=False)

    H = slot_hours()
    ev = slice(70, 94)
    stats = {
        "days": 365, "slots": 365 * N,
        "mean_load_kw": float(tot.mean()), "peak_load_kw": float(tot.max()),
        "evening_peak_median_kw": float(np.median(tot[:, 70:94].max(1))),
        "solar_kwh_day_mean": float(y["pv"].sum(1).mean() * DT_H),
        "solar_kwh_day_clear_median": float(np.median(y["pv"].sum(1)[y["kc"] > 0.75]) * DT_H),
        "solar_kwh_day_monsoon_mean": float(y["pv"].sum(1)[(y["doy"] >= 176) & (y["doy"] <= 263)].mean() * DT_H),
        "hh_kwh_month": float((y["ess"] + y["comf_hh"] + y["flex"]).sum(1).mean() * DT_H * 30 / RN1.n_households),
        "critical_evening_kw": float(y["crit"][:, 76].mean()),
        "evening_solar_1730_kw": float(y["pv"][:, 70].mean()), "evening_solar_1900_kw": float(y["pv"][:, 76].mean()),
        "outage_min_per_day": float((~y["grid_up"]).sum() * 15 / 365),
        "n_poor_solar_days(kc<0.45)": int((y["kc"] < 0.45).sum()), "n_clear_days(kc>0.75)": int((y["kc"] > 0.75).sum()),
        "dt_limit_kw": RN1.dt_limit_kw,
        "hours_above_80pct_dt_per_day": float(((tot - y["pv"]) > RN1.dt_stress_kw).sum() * DT_H / 365),
    }
    # pick typical days
    clear = np.where((y["kc"] > 0.8) & (y["doy"] > 100) & (y["doy"] < 170) & (~y["weekend"]))[0]
    mons = np.where((y["kc"] < 0.35) & (y["doy"] >= 190) & (y["doy"] <= 250) & (~y["weekend"]))[0]
    dc, dm = int(clear[len(clear) // 2]), int(mons[len(mons) // 2])
    fig, axs = plt.subplots(1, 2, figsize=(13, 4.4), sharey=True)
    for ax, d, ttl in [(axs[0], dc, "Clear summer day"), (axs[1], dm, "Monsoon day (poor solar)")]:
        ax.fill_between(H, y["pv"][d], color="#e8a317", alpha=.55, label="Solar (60 kWp)")
        ax.plot(H, tot[d], color="#12355b", lw=2, label="Demand")
        ax.axhline(RN1.dt_limit_kw, color="#b00020", ls="--", lw=1, label="DT 90% limit (129.6 kW)")
        ax.axvspan(17.5, 23.5, color="#888", alpha=.12, label="Evening window 17:30-23:30")
        ax.set_xlim(6, 24); ax.set_xlabel("hour of day"); ax.set_title(f"{ttl} (day {d}, kc={y['kc'][d]:.2f})")
        ax.grid(alpha=.3)
    axs[0].set_ylabel("kW"); axs[0].legend(loc="upper left", fontsize=8)
    fig.suptitle("RN-1 synthetic evening: solar collapses while demand peaks  [SYNTHETIC DATA]")
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "phase1_evening.png"), dpi=130); plt.close(fig)

    # scenario summary (load levels, outage minutes)
    scn = {}
    for k, sc in SCENARIOS.items():
        s = build_scenario_days(sc, 7, 60)
        tl = total_load(s)
        net = tl - s["pv"] * s["grid_up"]
        scn[k] = dict(evening_peak_kw=float(tl[:, 70:94].max(1).mean()),
                      daily_kwh=float(tl.sum(1).mean() * DT_H),
                      b0_outage_min=float((~s["grid_up"]).sum() * 15 / 60),
                      b0_unserved_kwh=float((tl * ~s["grid_up"]).sum() * DT_H / 60),
                      solar_kwh=float(s["pv"].sum(1).mean() * DT_H),
                      hrs_above_80=float(((net * s["grid_up"]) > RN1.dt_stress_kw).sum() * DT_H / 60))
    stats["scenario_preview_60d"] = scn
    json.dump(stats, open(os.path.join(OUT, "phase1_stats.json"), "w"), indent=1)
    if verbose:
        print(json.dumps(stats, indent=1))
    return y


if __name__ == "__main__":
    run()
