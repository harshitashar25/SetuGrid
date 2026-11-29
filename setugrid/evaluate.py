"""Phase 4/5 - paired scenario evaluation, two separate run sets, confidence intervals.

Run set A  'scenario_weighted_main_matrix' : B0, B2H(90), SetuGrid(30), SetuGrid(90); scenario weights 0.3/0.3/0.2/0.2.
Run set B  'pooled_battery_size_sweep'     : B0, SetuGrid and B2H at 30/45/60/90/120 kWh; four scenarios pooled with
                                             equal weight; DIFFERENT random seeds from set A.
The two sets are never merged: the same configuration (e.g. 90 kWh) gives slightly different numbers in each.

Paired design: inside one set, every configuration of (scenario, run r) sees the identical synthetic weather,
demand, interruptions (same seed) and the same learned risk model.
"""
from __future__ import annotations
import argparse, json, os, time, sys
import numpy as np
from multiprocessing import Pool
from scipy import stats as sps

from .config import SCENARIOS, BATTERY_SIZES, RN1, VOLL, VOLL_CONSERVATIVE
from . import sim, datagen, economics

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
N_WARM = 20
METRICS = ["unserved_kwh", "tier_crit_kwh", "tier_ess_kwh", "tier_comf_kwh", "crit_outage_min", "hrs_above_80",
           "hrs_above_90", "peak_kw", "batt_throughput_kwh", "flex_out_kwh", "served_kwh", "load_kwh",
           "n_rules", "n_safe", "n_override", "solve_ms"]

SET_A = dict(name="scenario_weighted_main_matrix", seed_base=1000, know_seed=9000,
             weights={k: SCENARIOS[k].weight for k in SCENARIOS},
             configs={"B0": None, "B2H_90": dict(kind="B2H", battery_kwh=90), "SG_30": dict(kind="SG", battery_kwh=30),
                      "SG_90": dict(kind="SG", battery_kwh=90)})
SET_B = dict(name="pooled_battery_size_sweep", seed_base=5000, know_seed=9500,
             weights={k: 0.25 for k in SCENARIOS},
             configs={**{"B0": None}, **{f"SG_{b}": dict(kind="SG", battery_kwh=b) for b in BATTERY_SIZES},
                      **{f"B2H_{b}": dict(kind="B2H", battery_kwh=b) for b in (30, 90)}})


def _unit(args):
    set_def, skey, r, n_eval = args
    sc = SCENARIOS[skey]
    si = list(SCENARIOS).index(skey)
    seed = set_def["seed_base"] + 100 * si + r
    data = datagen.build_scenario_days(sc, seed, N_WARM + n_eval)
    kn = sim.make_knowledge(sc, set_def["know_seed"] + si)
    out = {}
    for name, cfg in set_def["configs"].items():
        ms = sim.run_b0(data, N_WARM, n_eval) if cfg is None else sim.simulate(data, N_WARM, n_eval, cfg, kn, seed=seed)["metrics"]
        row = {m: float(np.mean([x.get(m, 0.0) for x in ms])) for m in METRICS}
        row["vmin"] = float(min(x.get("vmin", 1.0) for x in ms)) if cfg else 1.0
        row["energy_err_max"] = float(max(x.get("energy_err", 0.0) for x in ms)) if cfg else 0.0
        out[name] = row
    return skey, r, out


def run_set(set_def, n_runs, n_eval, procs=None, log=print):
    jobs = [(set_def, k, r, n_eval) for k in SCENARIOS for r in range(n_runs)]
    res = {k: {} for k in SCENARIOS}
    t0 = time.time()
    with Pool(procs or os.cpu_count()) as p:
        for i, (k, r, out) in enumerate(p.imap_unordered(_unit, jobs, chunksize=1)):
            res[k][r] = out
            if (i + 1) % 10 == 0:
                log(f"  [{set_def['name']}] {i+1}/{len(jobs)} units, {time.time()-t0:.0f}s")
    # arrays [n_runs] per scenario/config/metric
    arr = {k: {c: {m: np.array([res[k][r][c][m] for r in range(n_runs)]) for m in list(res[k][0][c].keys())}
               for c in set_def["configs"]} for k in SCENARIOS}
    return arr


# ------------------------------------------------------------------ statistics
T90 = lambda n: sps.t.ppf(0.95, n - 1)


def mean_ci(x):
    x = np.asarray(x, float)
    m = x.mean()
    h = T90(len(x)) * x.std(ddof=1) / np.sqrt(len(x)) if len(x) > 1 else 0.0
    return dict(mean=float(m), ci90=[float(m - h), float(m + h)])


def wmean(vals_by_s, w):
    return sum(w[k] * np.mean(v) for k, v in vals_by_s.items())


def boot_ratio(num_by_s, den_by_s, w, B=4000, seed=0, minus_one=True):
    """Bootstrap (paired: same resampled runs for num and den) of  sum_s w_s mean(num_s) / sum_s w_s mean(den_s) - 1."""
    rng = np.random.default_rng(seed)
    n = len(next(iter(num_by_s.values())))
    num = np.zeros(B); den = np.zeros(B)
    for k in num_by_s:
        idx = rng.integers(0, n, (B, n))
        num += w[k] * num_by_s[k][idx].mean(1)
        den += w[k] * den_by_s[k][idx].mean(1)
    r = num / np.maximum(den, 1e-12) - (1 if minus_one else 0)
    pt = wmean(num_by_s, w) / max(wmean(den_by_s, w), 1e-12) - (1 if minus_one else 0)
    return dict(point=float(pt), ci90=[float(np.quantile(r, 0.05)), float(np.quantile(r, 0.95))])


def weighted_mean_ci(vals_by_s, w, B=4000, seed=1):
    rng = np.random.default_rng(seed)
    n = len(next(iter(vals_by_s.values())))
    acc = np.zeros(B)
    for k, v in vals_by_s.items():
        acc += w[k] * v[rng.integers(0, n, (B, n))].mean(1)
    return dict(mean=float(wmean(vals_by_s, w)), ci90=[float(np.quantile(acc, 0.05)), float(np.quantile(acc, 0.95))])


def summarise_set(arr, set_def, n_runs, n_eval):
    w = set_def["weights"]
    cfgs = list(set_def["configs"])
    out = {"name": set_def["name"], "n_runs_per_scenario_per_config": n_runs, "eval_days_per_run": n_eval,
           "warmup_days": N_WARM, "seed_base": set_def["seed_base"], "scenario_weights": w, "configs": {},
           "comparisons": {}}
    report_metrics = ["unserved_kwh", "crit_outage_min", "hrs_above_80", "hrs_above_90", "tier_crit_kwh",
                      "tier_ess_kwh", "tier_comf_kwh", "peak_kw", "batt_throughput_kwh", "served_kwh", "load_kwh",
                      "n_override", "n_rules", "n_safe"]
    for c in cfgs:
        d = {"per_scenario": {}, "weighted": {}}
        for k in SCENARIOS:
            d["per_scenario"][k] = {m: mean_ci(arr[k][c][m]) for m in report_metrics}
        for m in report_metrics:
            d["weighted"][m] = weighted_mean_ci({k: arr[k][c][m] for k in SCENARIOS}, w)
        d["min_voltage_pu"] = float(min(arr[k][c]["vmin"].min() for k in SCENARIOS))
        d["max_energy_balance_error_kw"] = float(max(arr[k][c]["energy_err_max"].max() for k in SCENARIOS))
        out["configs"][c] = d

    def cmp(a, b, m):
        """Change of config a relative to config b (paired)."""
        per = {k: boot_ratio({k: arr[k][a][m]}, {k: arr[k][b][m]}, {k: 1.0}) for k in SCENARIOS}
        return dict(weighted=boot_ratio({k: arr[k][a][m] for k in SCENARIOS}, {k: arr[k][b][m] for k in SCENARIOS}, w),
                    per_scenario=per)
    for a in cfgs:
        if a == "B0":
            continue
        out["comparisons"][f"{a}_vs_B0"] = {m: cmp(a, "B0", m) for m in ("unserved_kwh", "crit_outage_min", "hrs_above_80")}
        out["comparisons"][f"{a}_vs_B0"]["critical_outage_min_B0_to_config"] = [
            out["configs"]["B0"]["weighted"]["crit_outage_min"]["mean"], out["configs"][a]["weighted"]["crit_outage_min"]["mean"]]
        sz = a.split("_")[1]
        b = f"B2H_{sz}"
        if a.startswith("SG") and b in cfgs:
            out["comparisons"][f"{a}_vs_{b}"] = {m: cmp(a, b, m) for m in ("unserved_kwh", "crit_outage_min", "hrs_above_80")}
    return out


def economics_block(arr, set_def, summary):
    """Benefit-cost ratio and Rs/connection/month for each battery size (pooled sweep set)."""
    w = set_def["weights"]
    rows = {}
    for b in BATTERY_SIZES:
        c = f"SG_{b}"
        red = {}
        for tier in ("crit", "ess", "comf"):
            m = f"tier_{tier}_kwh"
            red[tier] = {k: arr[k]["B0"][m] - arr[k][c][m] for k in SCENARIOS}
        def benefit(voll, boot=False):
            per_run = {k: voll["critical"] * red["crit"][k] + voll["essential"] * red["ess"][k] + voll["comfort"] * red["comf"][k] for k in SCENARIOS}
            return weighted_mean_ci(per_run, w) if boot else wmean(per_run, w), per_run
        cm = economics.cost_model(b)
        cost = cm["annual_gross_rs"]
        ben_c, per_run_c = benefit(VOLL)
        ben_k, _ = benefit(VOLL_CONSERVATIVE)
        # CI on BCR via paired bootstrap over runs
        rng = np.random.default_rng(3); n = len(next(iter(per_run_c.values())))
        acc = np.zeros(4000)
        for k, v in per_run_c.items():
            acc += w[k] * v[rng.integers(0, n, (4000, n))].mean(1)
        bc = lambda x: x * 365 / cost
        retained = wmean({k: arr[k]["B0"]["unserved_kwh"] - arr[k][c]["unserved_kwh"] for k in SCENARIOS}, w)
        rows[str(b)] = dict(
            battery_kwh=b, cost=cm,
            avoided_unserved_kwh_day=retained,
            benefit_rs_day_central=ben_c, benefit_rs_day_conservative=ben_k,
            bcr_central=bc(ben_c), bcr_central_ci90=[bc(float(np.quantile(acc, .05))), bc(float(np.quantile(acc, .95)))],
            bcr_conservative=bc(ben_k),
            funding_stack=economics.funding_stack(cm, retained))
    # marginal BCR between consecutive sizes
    sizes = BATTERY_SIZES
    for i in range(1, len(sizes)):
        a, b = rows[str(sizes[i - 1])], rows[str(sizes[i])]
        db = (b["benefit_rs_day_central"] - a["benefit_rs_day_central"]) * 365
        dc = b["cost"]["annual_gross_rs"] - a["cost"]["annual_gross_rs"]
        b["marginal_bcr_vs_previous_size"] = db / dc
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=20)
    ap.add_argument("--eval-days", type=int, default=6)
    ap.add_argument("--sets", default="A,B")
    ap.add_argument("--procs", type=int, default=None)
    a = ap.parse_args(argv)
    out = {}
    raw = {}
    for tag, sd in (("A", SET_A), ("B", SET_B)):
        if tag not in a.sets:
            continue
        print(f"Running set {tag}: {sd['name']}  ({a.runs} runs x 4 scenarios x {len(sd['configs'])} configs, {a.eval_days} days/run)")
        arr = run_set(sd, a.runs, a.eval_days, a.procs)
        out[sd["name"]] = summarise_set(arr, sd, a.runs, a.eval_days)
        raw[sd["name"]] = {k: {c: {m: v.tolist() for m, v in d.items()} for c, d in cs.items()} for k, cs in arr.items()}
        if tag == "B":
            out["battery_size_economics"] = economics_block(arr, sd, out[sd["name"]])
    os.makedirs(os.path.join(ROOT, "data"), exist_ok=True)
    json.dump(out, open(os.path.join(ROOT, "out", "evaluation.json"), "w"), indent=1)
    json.dump(raw, open(os.path.join(ROOT, "data", "run_level_metrics.json"), "w"))
    return out


if __name__ == "__main__":
    main()
