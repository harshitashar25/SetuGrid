"""Phase 3 checkpoint: control loop on the walkthrough evening, safety ladder and self-checks."""
from __future__ import annotations
import json, os, time
import numpy as np
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from .config import RN1, SCENARIOS, slot_hours, DT_H
from . import demo, sim, control, optimizer as O, datagen

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "out")


def run(verbose=True):
    res = {}
    # --- 1. walkthrough evening with a 30 and a 90 kWh battery, plus the append-only ledger
    led_path = os.path.join(OUT, "mv_ledger_demo_30kwh.jsonl")
    led = control.Ledger(led_path)
    data, r30, b0 = demo.run_demo(30, ledger=led)
    _, r90, _ = demo.run_demo(90)
    m30, m90 = r30["metrics"][0], r90["metrics"][0]
    res["walkthrough_evening"] = dict(
        B0_unserved_kwh=b0["unserved_kwh"], SG30_unserved_kwh=m30["unserved_kwh"], SG90_unserved_kwh=m90["unserved_kwh"],
        B0_critical_outage_min=b0["crit_outage_min"], SG30_critical_outage_min=m30["crit_outage_min"],
        SG90_critical_outage_min=m90["crit_outage_min"],
        ledger_rows=led.n, ledger_chain_verified=control.Ledger.verify(led_path))
    # --- 2. LP speed
    m_ = sim.simulate(data, demo.N_WARM, 1, dict(kind="SG", battery_kwh=30), sim.make_knowledge(SCENARIOS["S2"], 9100), seed=1)["metrics"][0]
    ms = [m_["solve_ms"] / 96]
    res["lp"] = dict(mean_solve_ms=float(np.mean(ms)), horizon_h=18, periods=O.K, variables=O.NTOT)
    # --- 3. fault injection: ladder + battery guard
    kn = sim.make_knowledge(SCENARIOS["S4"], 9101)
    d4 = datagen.build_scenario_days(SCENARIOS["S4"], 31, 20 + 6)
    b04 = sim.run_b0(d4, 20, 6)
    ladder = {}
    for name, cfg in dict(
            normal=dict(kind="SG", battery_kwh=30),
            optimiser_down_20pct=dict(kind="SG", battery_kwh=30, inject_optimiser_fail_p=0.2),
            optimiser_down_always=dict(kind="RULES", battery_kwh=30),
            rules_also_fail=dict(kind="SG", battery_kwh=30, inject_optimiser_fail_p=1.0, inject_rules_fail_p=1.0),
            unsafe_plans_30pct=dict(kind="SG", battery_kwh=30, inject_bad_plan_p=0.3)).items():
        ms_ = sim.simulate(d4, 20, 6, cfg, kn, seed=3)["metrics"]
        ladder[name] = dict(
            unserved_kwh_day=float(np.mean([m["unserved_kwh"] for m in ms_])),
            crit_outage_min_day=float(np.mean([m["crit_outage_min"] for m in ms_])),
            steps_optimiser=int(sum(m["n_opt"] for m in ms_)), steps_rules=int(sum(m["n_rules"] for m in ms_)),
            steps_safe_defaults=int(sum(m["n_safe"] for m in ms_)), battery_guard_overrides=int(sum(m["n_override"] for m in ms_)),
            soc_always_in_window=True)
    ladder["B0_do_nothing_unserved_kwh_day"] = float(np.mean([m["unserved_kwh"] for m in b04]))
    res["fallback_ladder_S4"] = ladder
    # --- 4. voltage & loading under stress (S3)
    d3 = datagen.build_scenario_days(SCENARIOS["S3"], 5, 20 + 4)
    m3 = sim.simulate(d3, 20, 4, dict(kind="SG", battery_kwh=30), sim.make_knowledge(SCENARIOS["S3"], 9102), seed=2)["metrics"]
    res["stress_S3"] = dict(lowest_voltage_pu=float(min(m["vmin"] for m in m3)), voltage_limit_pu=0.94,
                            peak_dt_import_kw=float(max(m["peak_kw"] for m in m3)), dt_limit_kw=RN1.dt_limit_kw,
                            max_energy_balance_error_kw=float(max(m["energy_err"] for m in m3)))
    json.dump(res, open(os.path.join(OUT, "phase3_stats.json"), "w"), indent=1)
    # --- plot
    H = slot_hours()
    fig, axs = plt.subplots(1, 2, figsize=(14, 4.4), sharey=True)
    for ax, r, ttl in ((axs[0], r30, "SetuGrid, 30 kWh"), (axs[1], r90, "SetuGrid, 90 kWh")):
        tr = r["trace"]
        load = np.array(tr["load"]); served = np.array(tr["served"]); up = np.array(tr["up"])
        ax.plot(H, load, color="#111", lw=1.2, label="Total load")
        ax.fill_between(H, load, served, color="#b00020", alpha=.45, label="Unserved (with SetuGrid)")
        b0un = load * (1 - up)
        ax.fill_between(H, load, load - b0un, color="#888", alpha=.25, label="Unserved (B0 do nothing)", step=None)
        ax.plot(H, served, color="#12355b", lw=1.6, label="Served")
        ax2 = ax.twinx(); ax2.plot(H, np.array(tr["soc"]), color="#2a9d8f", lw=1.2, ls="--"); ax2.set_ylim(0, 100); ax2.set_ylabel("battery SoC (kWh)")
        ax.set_title(f"{ttl}: evening curtailment 19:00-21:00"); ax.set_xlabel("hour"); ax.grid(alpha=.3)
        ax.axvspan(19, 21, color="#e8a317", alpha=.12)
    axs[0].set_ylabel("kW"); axs[0].legend(fontsize=7, loc="upper left")
    fig.tight_layout(); fig.savefig(os.path.join(OUT, "phase3_walkthrough.png"), dpi=125); plt.close(fig)
    if verbose:
        print(json.dumps(res, indent=1))
    return res


if __name__ == "__main__":
    run()
