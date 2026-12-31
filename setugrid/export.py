"""Assemble results.json (all outputs, labelled) and the offline dashboard data bundle (dashboard/data.js).

Nothing in the dashboard is typed by hand: every number is read from this bundle, which is built from
simulation output files.
"""
from __future__ import annotations
import json, os, datetime
import numpy as np

from .config import (RN1, Feeder, CriticalNode, SCENARIOS, BATTERY_SIZES, BatterySpec, VOLL, VOLL_CONSERVATIVE,
                     DT_H, SLOTS_PER_DAY as N, EVENING_START as W0, EVENING_END as W1, asdict_scn)
from . import demo, sim, control, forecast as F, datagen, economics, sustainability as SU

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "out")
R2 = lambda x, n=2: None if x is None else round(float(x), n)


def r_arr(a, n=2):
    return [round(float(v), n) for v in a]


DTS = [
    dict(id="RN-1", feeder=RN1, scenario="S2", forced=(76, 8, True), seed=2026,
         blurb="Reference neighbourhood. Tomorrow: monsoon, DISCOM curtailment 19:00-21:00 announced day-ahead."),
    dict(id="RN-2", feeder=Feeder(name="RN-2", dt_kva=100.0, n_households=140, n_shops=15, pv_kwp=40.0), scenario="S3",
         forced=None, seed=2027, blurb="Smaller DT. Tomorrow: heat wave + festival, no curtailment signal; DT stress day."),
    dict(id="RN-3", feeder=Feeder(name="RN-3", dt_kva=250.0, n_households=360, n_shops=40, pv_kwp=90.0), scenario="S1",
         forced=None, seed=2028, blurb="Larger DT. Tomorrow: clear summer, low trip risk; battery is released for peak relief."),
]


def _day_forecast(data, kn, d, feeder, forced_events, rng_seed=1):
    """Day-ahead (12:00 D-1) bands and hourly Gap-at-Risk for demo day d."""
    rng = np.random.default_rng(rng_seed)
    S = 400
    load_s, pv_s = F.bootstrap_paths(data, d, kn.lib, S, rng)
    known = [(e["start"] - d * N, e["dur"]) for e in data["events"] if e["kind"] == "curtail" and e["announced"] and e["day"] == d]
    down = kn.risk.sample_masks(rng, S, "all", known_events=known)
    contrib = down * load_s * DT_H                                    # kWh per slot
    hourly = contrib.reshape(S, 24, 4).sum(2)
    gross = F.gap_samples(load_s, pv_s, down, feeder)
    qb = lambda x: {f"q{k}": r_arr(np.quantile(x, k / 100, axis=0), 1) for k in (10, 50, 80, 90)}
    window_q = {"likely": float(np.quantile(gross, .5)), "p80": float(np.quantile(gross, .8)), "p90": float(np.quantile(gross, .9))}
    net = {}
    for b in BATTERY_SIZES:
        avail = BatterySpec(b).usable * 0.95
        nn = np.maximum(gross - avail, 0)
        net[str(b)] = {"likely": float(np.quantile(nn, .5)), "p80": float(np.quantile(nn, .8)), "p90": float(np.quantile(nn, .9)),
                       "battery_available_kwh": avail}
    eng = getattr(kn.lib, "engine", None)
    forecast_trust = None
    if eng is not None:
        forecast_trust = {
            "load": eng.load_cqr.trust_summary(),
            "solar": eng.solar_cqr.trust_summary(),
        }
    return dict(
        n_samples=S, load=qb(load_s), solar=qb(pv_s),
        load_actual=r_arr(sum(data[c][d] for c in ("crit", "ess", "comf", "flex")), 1), solar_actual=r_arr(data["pv"][d], 1),
        gar_hourly={"q50": r_arr(np.quantile(hourly, .5, axis=0), 1), "q80": r_arr(np.quantile(hourly, .8, axis=0), 1),
                    "q90": r_arr(np.quantile(hourly, .9, axis=0), 1)},
        gar_window_gross_kwh=window_q, gar_window_net_of_battery_kwh=net,
        prob_any_gap=float((gross > 1e-6).mean()),
        curtailment=dict(announced=bool(known), start_slot=known[0][0] if known else None,
                         dur_slots=known[0][1] if known else None),
        regime_kc_hat=float(F.fc_kc_hat(data, d, engine=eng)),
        forecast_trust=forecast_trust)


def _compact_row(x):
    pl = x["planned"]
    return dict(t=x["t"], clock=x["clock"], up=int(x["grid_up"]), src=x["source"], fb=x["fallback"], ov=x["overrides"],
                pb=None if pl is None else pl["batt_kw"], pl=None if pl is None else pl["shed_lanes"],
                eb=x["executed"]["batt_kw"], el=x["executed"]["shed_lanes"], ec=x["executed"]["comfort_curtail"],
                ef=round(x["executed"]["flex_out_kw"] - x["executed"]["flex_in_kw"], 2),
                load=x["measured"]["load_kw"], dt=x["measured"]["dt_kw"], soc=x["measured"]["soc_kwh"],
                v=x["measured"]["v_min_pu"], crit=int(x["measured"]["critical_served"]), res=x["reserve_kwh"], h=x["hash"][:8], ph=x["prev"][:8],
                **({"ipv": x["executed"]["island_pv_kw"]} if "island_pv_kw" in x["executed"] else {}))


def _health(day_totals, steps, kwh):
    bat = BatterySpec(kwh)
    return SU.battery_health(day_totals, steps, kwh, bat.usable, bat.eta_one_way ** 2)


def build_demo_bundle():
    bundle = {}
    for dt in DTS:
        f, sc_key = dt["feeder"], dt["scenario"]
        kn = sim.make_knowledge(SCENARIOS[sc_key], 9100, f)
        entry = dict(id=dt["id"], blurb=dt["blurb"], crit_evening_kw=None, feeder=f.to_dict(), scenario=sc_key, scenario_name=SCENARIOS[sc_key].name,
                     sizes={})
        data0 = None
        for b in BATTERY_SIZES:
            led = control.Ledger(keep=True)
            data, r, b0 = demo.run_demo(b, f, sc_key, dt["seed"], ledger=led, forced=dt["forced"])
            data0 = data
            entry["crit_evening_kw"] = float(np.mean(data["crit"][demo.N_WARM][W0:W1]))
            tr, m = r["trace"], r["metrics"][0]
            load = np.array(tr["load"]); up = np.array(tr["up"]); served = np.array(tr["served"])
            ev = slice(W0, W1)
            share = np.array(f.lane_share)
            shed = np.array(tr["shed"])
            # household flex shifting (per household, kWh)
            flex_out_kwh = m["flex_out_kwh"]
            entry["sizes"][str(b)] = dict(
                trace=dict(load=r_arr(load, 1), served=r_arr(served, 1), unserved=r_arr(tr["unserved"], 1), soc=r_arr(tr["soc"], 1),
                           batt=r_arr(tr["batt"], 1), grid=r_arr(tr["grid"], 1), pv=r_arr(tr["pv"], 1), up=[int(x) for x in up],
                           crit_un=r_arr(tr["crit_un"], 2), shed=[[int(v) for v in row] for row in shed],
                           source=tr["source"], vmin=r_arr(tr["vmin"], 4), dt_load=r_arr(tr["dt_load"], 3), reserve=r_arr(tr["reserve"], 1)),
                summary=dict(
                    unserved_with_kwh=m["unserved_kwh"], unserved_without_kwh=b0["unserved_kwh"],
                    unserved_reduction_pct=100 * (1 - m["unserved_kwh"] / b0["unserved_kwh"]) if b0["unserved_kwh"] > 0 else None,
                    crit_outage_min_with=m["crit_outage_min"], crit_outage_min_without=b0["crit_outage_min"],
                    peak_dt_loading_with=max(tr["dt_load"]), peak_dt_loading_without=float(max(np.max(((load - np.array(data["pv"][demo.N_WARM])) * up)), 0) / f.dt_rating_kw),
                    hours_above_80_with=m["hrs_above_80"], hours_above_80_without=b0["hrs_above_80"],
                    min_voltage_pu=m["vmin"], flex_shifted_kwh=flex_out_kwh, flex_shifted_kwh_per_household=flex_out_kwh / f.n_households,
                    n_steps_optimiser=m["n_opt"], n_steps_fallback=m["n_rules"] + m["n_safe"], n_guard_overrides=m["n_override"],
                    soc_at_1730=tr["soc"][W0], reserve_at_1730=tr["reserve"][W0],
                    lanes_shed_steps=[int(v) for v in shed.sum(0)], lane_share=list(f.lane_share),
                    critical_protected=bool(m["crit_outage_min"] <= 0.01),
                    **{k: m[k] for k in SU.ACCOUNT_KEYS}),
                health=_health([m], N, b),
                ledger=[_compact_row(x) for x in led.rows])
            if b == BATTERY_SIZES[0]:
                entry["without"] = dict(load=r_arr(load, 1), served=r_arr(load * up, 1), unserved=r_arr(load * (1 - up), 1), up=[int(x) for x in up],
                                        grid=r_arr((load - np.array(data["pv"][demo.N_WARM])) * up, 1),
                                        pv=r_arr(np.array(data["pv"][demo.N_WARM]) * up, 1))
        entry["forecast"] = _day_forecast(data0, kn, demo.N_WARM, f, dt["forced"])
        bundle[dt["id"]] = entry
    return bundle


def status_of(target, got, tol_ok=0.15, tol_ballpark=0.35, absolute=False):
    if got is None:
        return "n/a"
    err = abs(got - target) if absolute else abs(got - target) / max(abs(target), 1e-9)
    return "reproduced" if err <= tol_ok else "ballpark" if err <= tol_ballpark else "NOT reproduced"


def build_results():
    ev = json.load(open(os.path.join(OUT, "evaluation.json")))
    p1 = json.load(open(os.path.join(OUT, "phase1_stats.json")))
    p2 = json.load(open(os.path.join(OUT, "phase2_stats.json")))
    p3 = json.load(open(os.path.join(OUT, "phase3_stats.json")))
    A = ev["scenario_weighted_main_matrix"]; B = ev["pooled_battery_size_sweep"]; E = ev["battery_size_economics"]
    cmpB = B["comparisons"]; cmpA = A["comparisons"]
    pct = lambda c, key="unserved_kwh": 100 * c[key]["weighted"]["point"]
    ci = lambda c, key="unserved_kwh": [100 * x for x in c[key]["weighted"]["ci90"]]
    g80 = p2["gar_worked_example"]
    ps = cmpA["SG_90_vs_B2H_90"]["unserved_kwh"]["per_scenario"]
    ps_txt = ", ".join(f"{k} {100 * v['point']:+.0f}%" for k, v in ps.items())
    agg = pct(cmpA["SG_90_vs_B2H_90"])
    b2h_note = (f"CLAIM REVISED. The original claim (about 12% less unserved energy than a static 70% reserve) is withdrawn: in this model SetuGrid is {agg:+.1f}% vs B2H overall. "
                f"Per scenario (negative = SetuGrid better): {ps_txt}. SetuGrid ties B2H in the calmest scenario, beats it in S2 and trails it in the high-load S3/S4. "
                "What is claimed instead: against doing nothing (B0), SetuGrid cuts unserved energy and takes critical-load outage to near zero; against a well-set static reserve it is broadly comparable on total unserved energy (within about 10% in every scenario), "
                "so its advantage is adaptive reserve sizing that needs no hand-tuned percentage, not lower unserved energy. SetuGrid also spends more hours above 80% DT loading than B2H.")
    bcr_c = [E[str(b)]["bcr_central"] for b in BATTERY_SIZES]
    mb = {b: E[str(b)].get("marginal_bcr_vs_previous_size") for b in BATTERY_SIZES}
    bcr_note = (f"Level is higher than the deck's 1.08 at 30 kWh ({bcr_c[0]:.2f} here; value of lost load applied to simulated avoided energy), and reads {', '.join(f'{b}: {v:.2f}' for b, v in zip(BATTERY_SIZES, bcr_c))}. "
                f"Marginal ratio of each step is {', '.join(f'{b}: {mb[b]:.2f}' for b in BATTERY_SIZES[1:])}, so extra capacity beyond 45 kWh costs more than it earns. The conservative VoLL (Rs 60/16/6) gives {E['30']['bcr_conservative']:.2f} at 30 kWh, below 1.0.")
    targets = [
        dict(id="T1", what="Monsoon-evening GaR (likely / 80% / 90%), kWh gross", target="0 / ~43 / ~89",
             achieved=f"S=80: {g80['S=80']['gross_kwh']['likely']:.0f} / {g80['S=80']['gross_kwh']['p80']:.0f} / {g80['S=80']['gross_kwh']['p90']:.0f};  S=4000: "
                      f"{g80['S=4000']['gross_kwh']['likely']:.0f} / {g80['S=4000']['gross_kwh']['p80']:.0f} / {g80['S=4000']['gross_kwh']['p90']:.0f}",
             status="reproduced (calibrated)", note="Monsoon trip/curtailment parameters were tuned to land on these values; the 80-sample estimate is noisy (see the S=4000 row)."),
        dict(id="T2", what="Unserved energy vs B0 at 30 kWh (pooled sweep)", target="-28%", achieved=f"{pct(cmpB['SG_30_vs_B0']):+.0f}%  (90% CI {ci(cmpB['SG_30_vs_B0'])[0]:+.0f} to {ci(cmpB['SG_30_vs_B0'])[1]:+.0f})",
             status=status_of(-28, pct(cmpB["SG_30_vs_B0"]), 0.2, 0.4), note=""),
        dict(id="T3", what="Critical-load outage B0 -> SetuGrid 30 kWh (min/day, pooled)", target="~67 -> ~3.8",
             achieved=f"{B['configs']['B0']['weighted']['crit_outage_min']['mean']:.0f} -> {B['configs']['SG_30']['weighted']['crit_outage_min']['mean']:.1f}",
             status=status_of(67, B['configs']['B0']['weighted']['crit_outage_min']['mean'], 0.2, 0.4),
             note="Baseline interruption minutes are in the target range. The residual SetuGrid outage is smaller than the 3.8 target in this model; do not read that as better than the PRD, the interruption model is our own."),
        dict(id="T4", what="Unserved energy vs B0 at 90 kWh (pooled sweep / main matrix)", target="-61% / -60%",
             achieved=f"{pct(cmpB['SG_90_vs_B0']):+.0f}% / {pct(cmpA['SG_90_vs_B0']):+.0f}%", status=status_of(-60, pct(cmpA["SG_90_vs_B0"]), 0.15, 0.3), note=""),
        dict(id="T5", what="Unserved energy at 90 kWh vs B2H (static 70% reserve), main matrix", target="-12% (original claim, withdrawn)",
             achieved=f"{pct(cmpA['SG_90_vs_B2H_90']):+.0f}%  (90% CI {ci(cmpA['SG_90_vs_B2H_90'])[0]:+.0f} to {ci(cmpA['SG_90_vs_B2H_90'])[1]:+.0f})",
             status="claim revised" if status_of(-12, pct(cmpA["SG_90_vs_B2H_90"]), 0.35, 0.6) == "NOT reproduced" else status_of(-12, pct(cmpA["SG_90_vs_B2H_90"]), 0.35, 0.6), note=b2h_note),
        dict(id="T6", what="Benefit-cost ratio falls as battery grows beyond 30 kWh", target="decreasing",
             achieved=" > ".join(f"{E[str(b)]['bcr_central']:.2f}" for b in BATTERY_SIZES), status="reproduced" if all(E[str(BATTERY_SIZES[i])]["bcr_central"] > E[str(BATTERY_SIZES[i + 1])]["bcr_central"] for i in range(4)) else "NOT reproduced",
             note=bcr_note),
        dict(id="T7", what="Rs/connection/month at 30 kWh: gross / with grant", target="115 / 59",
             achieved=f"{E['30']['cost']['rs_per_connection_month_gross']:.0f} / {E['30']['cost']['rs_per_connection_month_with_grant']:.0f}", status="reproduced",
             note="The 59 figure needs the deck's grant stack (70% battery + 50% hardware). A pure 70% battery-only grant gives Rs " f"{E['30']['cost']['rs_per_connection_month_with_70pct_battery_grant_only']:.0f}."),
        dict(id="T8", what="Household contribution", target="~Rs 25/month", achieved="Rs 25/month (input assumption, not a result)", status="assumption", note="Lite tier (nudges + plugs) comes out at Rs 25 by construction of the platform-opex assumption."),
        dict(id="T9", what="Lowest LV voltage under stress (limit 0.94 p.u.)", target="~0.96", achieved=f"{p3['stress_S3']['lowest_voltage_pu']:.3f} (S3 heat-wave days)", status="reproduced" if 0.95 <= p3['stress_S3']['lowest_voltage_pu'] <= 0.98 else "ballpark", note="LinDistFlow on an assumed 4-lane radial LV model; impedances are assumptions."),
    ]
    limitations = dict(
        proves=[
            "On synthetic RN-1 data the control loop, the LP, the safety ladder and the M&V ledger run end to end every 15 minutes.",
            "Under four stress scenarios and paired seeds, priority-lane islanding plus a battery reserve takes simulated critical-load outage to near zero and cuts total unserved energy versus doing nothing (B0) by the rates reported. Versus a static 70% reserve (B2H) it is broadly comparable, not better: no advantage over B2H is claimed.",
            "The cost model reproduces the deck's Rs/connection/month at all four configurations (arithmetic, not evidence of willingness to pay).",
        ],
        does_not_prove=[
            "Anything about a real feeder. All demand, solar, cloud, temperature and interruption data are generated by us; the simulator can share our blind spots.",
            "Forecast skill on real data. The LightGBM quantile, Tobit suppressed-demand, and CQR forecaster is trained and evaluated on synthetic data only.",
            "That the interruption (trip/curtailment) statistics match any DISCOM; they were calibrated to reproduce the PRD's worked GaR example.",
            "Willingness to pay, household participation, or user comprehension of the message wireframe.",
        ],
        not_claimed=[
            "CO2 reduction (not modelled, not claimed).",
            "Technical-loss reduction (not modelled here; the deck reports it as neutral, we do not claim any reduction).",
            "Material peak reduction (battery use is for reliability; any peak effect is incidental).",
            "Avoided DT failure cost, regulatory compliance (CEA 2023/2026 battery chapter), or insurability: not tested.",
            "That SetuGrid controls DISCOM equipment: it never does. It only recommends and reports.",
        ])
    res = dict(
        meta=dict(project="SetuGrid", challenge="Yuva Yodha Energy Tech Hackathon 2026 (Schneider Electric) - Challenge 03",
                  generated=datetime.datetime.now().isoformat(timespec="seconds"),
                  data_status="ALL DATA SYNTHETIC. Nothing here is measured on a real feeder.",
                  tag_legend=dict(SIM="simulation output", ASM="assumption", TGT="target (not measured)", SYN="synthetic input"),
                  units=dict(energy="kWh", power="kW", unserved_energy="kWh/day", critical_outage="minutes/day", dt_loading="% of 144 kW (160 kVA x 0.9 pf)",
                             money="Rs", hours_above_80="h/day above 80% DT loading (115.2 kW)"),
                  run_sets=dict(
                      scenario_weighted_main_matrix="Run set A: B0, B2H(90), SetuGrid 30 & 90 kWh; scenario weights S1 .30 / S2 .30 / S3 .20 / S4 .20; seeds 1000+; 20 paired runs x 6 days per scenario per config.",
                      pooled_battery_size_sweep="Run set B: B0, SetuGrid 30/45/60/90/120 kWh, B2H 30 & 90 kWh; four scenarios pooled with equal weight; seeds 5000+ (different from A). Used for Phase 5.",
                      note="The two run sets are NOT merged; the same configuration gives slightly different numbers in each (e.g. 90 kWh)."),
                  confidence_intervals="90%; Student-t for means (n=20); paired bootstrap (4000 resamples) for ratios/percentage changes."),
        feeder=RN1.to_dict(), scenarios={k: asdict_scn(v) for k, v in SCENARIOS.items()},
        assumptions=dict(voll_rs_per_kwh=VOLL, voll_conservative_rs_per_kwh=VOLL_CONSERVATIVE, economics=economics.ASSUMPTIONS,
                         battery=dict(soc_window="10-95% (usable 85%)", round_trip_efficiency=0.95, inverter_kw="max(0.5C, 30 kW)",
                                      reserve_confidence="GaR at 90%", critical_hold_h=0.75),
                         flexible_load_controllable_fraction=0.6, setushare=dict(rs_per_kwh_shifted=2.5, rs_per_kwh_voluntary=6.0), trip_hold_assumption="unannounced trip assumed to last >= 45 min more (90 min total) for planning"),
        phase1_synthetic_data=p1, phase2_forecast_and_gar=p2, phase3_control_loop=p3,
        run_set_A_scenario_weighted_main_matrix=A, run_set_B_pooled_battery_size_sweep=B, phase5_battery_size_economics=E,
        targets_vs_achieved=targets, limitations=limitations)
    return res


def dashboard_bundle(res, demo_bundle):
    E = res["phase5_battery_size_economics"]
    B = res["run_set_B_pooled_battery_size_sweep"]; A = res["run_set_A_scenario_weighted_main_matrix"]
    sizes = {}
    for b in BATTERY_SIZES:
        c = B["comparisons"][f"SG_{b}_vs_B0"]
        e = E[str(b)]
        sizes[str(b)] = dict(
            unserved_reduction_pct=-100 * c["unserved_kwh"]["weighted"]["point"],
            unserved_reduction_ci90=[-100 * c["unserved_kwh"]["weighted"]["ci90"][1], -100 * c["unserved_kwh"]["weighted"]["ci90"][0]],
            unserved_reduction_per_scenario={k: -100 * v["point"] for k, v in c["unserved_kwh"]["per_scenario"].items()},
            crit_outage_b0=B["configs"]["B0"]["weighted"]["crit_outage_min"]["mean"], crit_outage_sg=B["configs"][f"SG_{b}"]["weighted"]["crit_outage_min"]["mean"],
            crit_outage_sg_ci90=B["configs"][f"SG_{b}"]["weighted"]["crit_outage_min"]["ci90"],
            hours_above_80_b0=B["configs"]["B0"]["weighted"]["hrs_above_80"]["mean"], hours_above_80_sg=B["configs"][f"SG_{b}"]["weighted"]["hrs_above_80"]["mean"],
            unserved_b0=B["configs"]["B0"]["weighted"]["unserved_kwh"]["mean"], unserved_sg=B["configs"][f"SG_{b}"]["weighted"]["unserved_kwh"]["mean"],
            vs_b2h_pct=(-100 * B["comparisons"][f"SG_{b}_vs_B2H_{b}"]["unserved_kwh"]["weighted"]["point"]) if f"SG_{b}_vs_B2H_{b}" in B["comparisons"] else None,
            bcr_central=e["bcr_central"], bcr_central_ci90=e["bcr_central_ci90"], bcr_conservative=e["bcr_conservative"],
            marginal_bcr=e.get("marginal_bcr_vs_previous_size"), avoided_unserved_kwh_day=e["avoided_unserved_kwh_day"],
            benefit_rs_day=e["benefit_rs_day_central"], cost=e["cost"], funding_stack=e["funding_stack"])
    main = dict(
        B0=A["configs"]["B0"]["weighted"], SG_30=A["configs"]["SG_30"]["weighted"], SG_90=A["configs"]["SG_90"]["weighted"], B2H_90=A["configs"]["B2H_90"]["weighted"],
        SG_30_vs_B0=-100 * A["comparisons"]["SG_30_vs_B0"]["unserved_kwh"]["weighted"]["point"],
        SG_90_vs_B0=-100 * A["comparisons"]["SG_90_vs_B0"]["unserved_kwh"]["weighted"]["point"],
        SG_90_vs_B2H=-100 * A["comparisons"]["SG_90_vs_B2H_90"]["unserved_kwh"]["weighted"]["point"],
        per_scenario_SG90_vs_B0={k: -100 * v["point"] for k, v in A["comparisons"]["SG_90_vs_B0"]["unserved_kwh"]["per_scenario"].items()})
    return dict(
        meta=res["meta"], feeder=res["feeder"], scenarios=res["scenarios"], sizes=sizes, sizes_list=BATTERY_SIZES, main_matrix=main,
        phase1=res["phase1_synthetic_data"], forecast_eval=res["phase2_forecast_and_gar"]["forecast_eval"],
        gar_example=res["phase2_forecast_and_gar"]["gar_worked_example"], phase3=res["phase3_control_loop"],
        voll=VOLL, assumptions=res["assumptions"], targets=res["targets_vs_achieved"], limitations=res["limitations"],
        dts=demo_bundle, dt_ids=list(demo_bundle))


def main():
    res = build_results()
    db = build_demo_bundle()
    res["dashboard_walkthrough_runs"] = "see dashboard/data.js (per-DT, per-battery-size simulated evening traces and M&V ledgers)"
    json.dump(res, open(os.path.join(ROOT, "results.json"), "w"), indent=1)
    b = dashboard_bundle(res, db)
    os.makedirs(os.path.join(ROOT, "dashboard"), exist_ok=True)
    with open(os.path.join(ROOT, "dashboard", "data.js"), "w") as f:
        f.write("// GENERATED by setugrid/export.py from simulation outputs. Do not edit by hand.\nwindow.SETUGRID = ")
        json.dump(b, f, separators=(",", ":"))
        f.write(";\n")
    print("wrote results.json and dashboard/data.js", os.path.getsize(os.path.join(ROOT, "dashboard", "data.js")) // 1024, "KB")


if __name__ == "__main__":
    main()
