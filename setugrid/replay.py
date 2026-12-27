"""Replay the controller on REAL Indian supply interruptions and REAL weather.

  python -m setugrid.replay [--blocks N] [--procs N]      -> out/replay.json

REAL     : when the grid was up or down (Prayas ESMI minute-wise voltage, FY2017-18); irradiance, clear-sky irradiance and
           air temperature (NASA POWER, hourly, satellite/reanalysis) for the same places and hours; the calendar.
MODELLED : the neighbourhood's load (RN-1 archetypes driven by the real temperature and calendar), the PV system, the battery and
           the LV network. No public Indian DT-level load overlapping these sites was available.

No look-ahead: for each test week the outage-risk model and the forecaster are fitted only on days before that week.
Test weeks are fixed in advance: days 8-14 of every month from July 2017 to March 2018, at every site.
"""
from __future__ import annotations
import argparse, json, os, time
from datetime import datetime, timedelta
from multiprocessing import Pool
import numpy as np

from . import datagen, economics, forecast as F, network, sim
from .config import RN1, BatterySpec, VOLL, VOLL_CONSERVATIVE, SLOTS_PER_DAY as N, DT_H
from .fetch_real import SITES, START, N_DAYS, OUT as REAL_DIR

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NO_SUPPLY_V = 130                 # Prayas' own definition of "no supply"
LOW_V = 207                       # 230 V - 10 %
BLOCK_DAYS = 7
FESTIVALS = ["2017-10-18", "2017-10-19", "2017-10-20", "2018-03-01", "2018-03-02"]      # Diwali 2017, Holi 2018
KWH = 30
CAP = BatterySpec(KWH).island_pv_max_kw
CONFIGS = {
    "B1_rules": dict(kind="RULES", battery_kwh=KWH),
    "B2_det": dict(kind="B2H", battery_kwh=KWH, static_reserve=0.0),
    "B2H_static": dict(kind="B2H", battery_kwh=KWH),
    "SG_before": dict(kind="SG", battery_kwh=KWH),
    "B1_rules_solar": dict(kind="RULES", battery_kwh=KWH, island_pv=True),
    "SG_solar": dict(kind="SG", battery_kwh=KWH, island_pv=True),
    "SG_new": dict(kind="SG", battery_kwh=KWH, island_pv=True, risk_window="all", cap_kvar=15),
    "SG_cautious": dict(kind="SG", battery_kwh=KWH, island_pv=True, island_pv_max_kw=CAP, risk_window="all", cap_kvar=15),
    "B1_cautious": dict(kind="RULES", battery_kwh=KWH, island_pv=True, island_pv_max_kw=CAP, cap_kvar=15),
    # Rationing by the chance that a cut goes on. Designed on days 22-28 of each month, then run once on the test weeks (days 8-14).
    "SG_value": dict(kind="SG", battery_kwh=KWH, island_pv=True, island_pv_max_kw=CAP, risk_window="all", cap_kvar=15, island_policy="value"),
    "SG_value_wear": dict(kind="SG", battery_kwh=KWH, island_pv=True, island_pv_max_kw=CAP, risk_window="all", cap_kvar=15, island_policy="value", wear_rs=economics.wear_rs_per_kwh()),
    "SG_value_crit": dict(kind="SG", battery_kwh=KWH, island_pv=True, island_pv_max_kw=CAP, risk_window="all", cap_kvar=15, island_policy="value", crit_weight=1.5, wear_rs=economics.wear_rs_per_kwh()),
    "B1_value": dict(kind="RULES", battery_kwh=KWH, island_pv=True, island_pv_max_kw=CAP, cap_kvar=15, island_policy="value"),
}
HEADLINE = "SG_value_wear"
LABELS = {
    "B0": "Do nothing (today)", "B1_rules": "Battery, simple rules", "B2_det": "Battery, LP, point forecast, no risk reserve", "B2H_static": "Battery, LP, fixed 70% reserve",
    "SG_before": "SetuGrid, earlier version (no solar in outages)", "B1_rules_solar": "Simple rules + solar islanding up to 30 kW",
    "SG_solar": "SetuGrid + solar islanding up to 30 kW", "SG_new": "As above + all-hours risk + 15 kvar capacitor",
    "SG_cautious": "SetuGrid, earlier rationing, solar islanding capped at 9.4 kW",
    "SG_value_wear": "SetuGrid (headline case)", "SG_value": "SetuGrid with battery wear under-priced", "SG_value_crit": "SetuGrid, set to protect critical services more",
    "B1_value": "SetuGrid rationing without the optimiser",
    "B1_cautious": "Simple rules + the same solar islanding, 9.4 kW",
}
METRICS = ("unserved_kwh", "crit_outage_min", "tier_crit_kwh", "tier_ess_kwh", "tier_comf_kwh", "load_kwh", "served_kwh",
           "loss_kwh", "pv_island_kwh", "hrs_above_80", "batt_throughput_kwh", "energy_err", "n_safe")
ALL = (*METRICS, "value_lost_rs")
TIER = {"tier_crit_kwh": "critical", "tier_ess_kwh": "essential", "tier_comf_kwh": "comfort"}


# ------------------------------------------------------------------ data
def pv_kw(feeder, ghi, tamb):
    """Rooftop solar output (kW) from sunshine (W/m2) and air temperature: 85 % system efficiency, 0.4 % loss per degree above 25 C in the cell."""
    return np.clip(feeder.pv_kwp * 0.85 * ghi / 1000 * (1 - 0.004 * (tamb + 0.03 * ghi - 25)), 0, None)


def load_site(key, feeder=RN1):
    """Year of 15-min data for one site in the simulator's own format (see datagen.build_year)."""
    z = np.load(os.path.join(REAL_DIR, f"{key}.npz"))
    volts = z["volts"].astype(int)
    ok = volts >= 0
    down_min = ok & (volts < NO_SUPPLY_V)                             # missing minutes are never counted as outage
    grid_up = down_min.reshape(N_DAYS * N, 15).sum(1) < 8             # a slot is "out" when most of its minutes are
    # weather: hourly means stamped in UTC -> 15-min IST (UTC+5:30), interpolated between hour centres
    t_h = np.arange(len(z["t2m"])) + 0.5 + 5.5
    t_s = (np.arange(N_DAYS * N) + 0.5) * DT_H
    at = lambda k: np.interp(t_s, t_h, np.maximum(z[k], 0) if k != "t2m" else z[k]).reshape(N_DAYS, N)
    ghi, ghi_c, tamb = at("ghi"), at("ghi_clear"), at("t2m")
    ghi = np.minimum(ghi, 1.05 * ghi_c)
    pv, pv_clear = pv_kw(feeder, ghi, tamb), pv_kw(feeder, ghi_c, tamb)
    days = [START + timedelta(days=i) for i in range(N_DAYS)]
    weekend = np.array([d.weekday() >= 5 for d in days])
    festival = np.array([d.strftime("%Y-%m-%d") in FESTIVALS for d in days])
    tmax = tamb.max(1)
    kc = pv.sum(1) / np.maximum(pv_clear.sum(1), 1e-6)
    rng = np.random.default_rng(SITES[key][0])                        # modelled load noise, fixed per site
    loads = datagen.gen_loads(feeder, rng, tmax, weekend, festival)
    d = np.diff(np.r_[0, (~grid_up).astype(int), 0])
    events = [dict(day=int(a // N), start=int(a), dur=int(b - a), kind="trip", announced=False)
              for a, b in zip(np.where(d == 1)[0], np.where(d == -1)[0])]
    return dict(feeder=feeder, doy=np.array([x.timetuple().tm_yday for x in days]), tmax=tmax, kc=kc, weekend=weekend,
                festival=festival, tamb=tamb, pv=pv, pv_clear=pv_clear, regime=datagen.day_regime(kc, tmax),
                grid_up=grid_up.reshape(N_DAYS, N), events=events, volts=volts, down_min=down_min, ok_min=ok, **loads)


def test_blocks(limit=None):
    out = [(datetime(y, m, 8) - START).days for y, m in [(2017, m) for m in range(7, 13)] + [(2018, m) for m in (1, 2, 3)]]
    return out[:: max(1, len(out) // limit)][:limit] if limit else out


def supply_quality(data):
    """Plain facts from the measured minutes: what a DISCOM engineer would ask first."""
    ok, dn, v = data["ok_min"], data["down_min"], data["volts"]
    m = np.arange(len(v)) % 1440
    days = ok.sum() / 1440
    d = np.diff(np.r_[0, dn.astype(int), 0])
    length = np.where(d == -1)[0] - np.where(d == 1)[0]
    sust = length[length >= 5]
    eve, sun, up = (m >= 1050) & (m < 1410), (m >= 540) & (m < 960), ok & ~dn
    return dict(data_coverage_pct=100 * ok.mean(), interruptions_per_day=len(sust) / days, outage_min_per_day=dn.sum() / days,
                median_interruption_min=float(np.median(sust)), p90_interruption_min=float(np.percentile(sust, 90)),
                longest_interruption_h=float(length.max() / 60), share_outage_evening_pct=100 * dn[eve].sum() / dn.sum(),
                share_outage_09_16_pct=100 * dn[sun].sum() / dn.sum(), low_voltage_pct=100 * float((v[up] < LOW_V).mean()),
                low_voltage_evening_pct=100 * float((v[up & eve] < LOW_V).mean()),
                outage_min_by_hour=[float(dn[m // 60 == h].sum() / days) for h in range(24)],
                slot_vs_minute_outage_ratio=float((~data["grid_up"]).sum() * 15 / max(dn.sum(), 1)))


# ------------------------------------------------------------------ one site-week
def b0_loss_kwh(data, d0, n, feeder=RN1):
    share, tot = np.array(feeder.lane_share), 0.0
    for d in range(d0, d0 + n):
        for s in np.where(data["grid_up"][d])[0]:
            lane = share * (data["ess"][d, s] + data["comf"][d, s] + data["flex"][d, s])
            tot += network.lindistflow(feeder, lane, share * data["pv"][d, s], bus_load_kw=data["crit"][d, s])["loss_kw"] * DT_H
    return tot / n


def risk_calibration(data, kn, d0, n, seed, S=300):
    """Day-ahead 24 h Gap-at-Risk against what really happened, next to a naive rule (quantile of the last 60 real days)."""
    load = datagen.total_load(data)
    gap = ((~data["grid_up"]) * load).sum(1) * DT_H
    rows = []
    for d in range(d0, d0 + n):
        rng = np.random.default_rng(seed + d)
        load_s, _ = F.bootstrap_paths(data, d, kn.lib, S, rng)
        g = (kn.risk.sample_masks(rng, S, "all") * load_s).sum(1) * DT_H
        past = gap[max(0, d - 61): d - 1]
        rows.append(dict(actual=float(gap[d]), **{f"p{int(q*100)}": float(np.quantile(g, q)) for q in (.5, .8, .9)},
                         **{f"naive{int(q*100)}": float(np.quantile(past, q)) for q in (.5, .8, .9)}))
    return rows


def solar_check(data, kn, d0, n):
    eng, r = kn.lib.engine, []
    for d in range(d0, d0 + n):
        day = data["pv_clear"][d] > 1
        r.append((np.abs(data["pv"][d] - eng.predict_solar(data, d)[0.5])[day].mean(),
                  np.abs(data["pv"][d] - data["pv"][d - F.LAG])[day].mean()))
    return np.mean(r, 0).tolist()


def _unit(job):
    key, d0, cfgs = job
    data = load_site(key)
    past = [e for e in data["events"] if e["day"] < d0 - 1]
    kn = sim.Knowledge(F.RiskModel.fit(past, data["regime"][: d0 - 1], d0 - 1),
                       F.residual_library(data, max(F.LAG + 3, d0 - 71), d0 - 1, feeder=RN1))
    caches = {}
    row = {}
    b0 = sim.run_b0(data, d0, BLOCK_DAYS)
    row["B0"] = {m: float(np.mean([x.get(m, 0.0) for x in b0])) for m in METRICS}
    row["B0"]["loss_kwh"] = b0_loss_kwh(data, d0, BLOCK_DAYS)
    example = None
    for name in cfgs:
        cfg = CONFIGS[name]
        fc = caches.setdefault("fc", {})
        bank = caches.setdefault((cfg.get("risk_window"), cfg.get("island_pv", False), cfg.get("island_pv_max_kw")), {})
        r = sim.simulate(data, d0, BLOCK_DAYS, cfg, kn, seed=d0, fc_cache=fc, bank_cache=bank, trace=name == HEADLINE)
        row[name] = {m: float(np.mean([x.get(m, 0.0) for x in r["metrics"]])) for m in METRICS}
        if name == HEADLINE:
            example = {k: [round(float(x), 2) for x in r["trace"][k]] for k in ("load", "served", "soc", "batt", "pv", "up")}
    for m in row.values():
        m["value_lost_rs"] = sum(VOLL[v] * m[k] for k, v in TIER.items())
    if example is not None:
        example["pv_available"] = [round(float(x), 2) for x in data["pv"][d0:d0 + BLOCK_DAYS].ravel()]
    return key, d0, dict(metrics=row, risk=risk_calibration(data, kn, d0, BLOCK_DAYS, 50_000), solar_mae=solar_check(data, kn, d0, BLOCK_DAYS)), example


# ------------------------------------------------------------------ statistics
def paired_change(a, b, seed=0, B=4000):
    """Relative change of mean(a) vs mean(b); a, b are [site][week]. Resamples weeks within each site (paired)."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    idx = np.random.default_rng(seed).integers(0, a.shape[1], (B, *a.shape))
    ra = np.take_along_axis(a[None].repeat(B, 0), idx, 2).mean((1, 2)); rb = np.take_along_axis(b[None].repeat(B, 0), idx, 2).mean((1, 2))
    r = 100 * (ra / np.maximum(rb, 1e-9) - 1)
    return dict(pct=float(100 * (a.mean() / max(b.mean(), 1e-9) - 1)), ci90=[float(np.quantile(r, .05)), float(np.quantile(r, .95))])


def extra_hardware_rs(cfg, kit_rs=None):
    """Equipment a configuration needs beyond the battery and transfer switch."""
    a = economics.ASSUMPTIONS
    return ((a["islanding_kit_rs"] if kit_rs is None else kit_rs) if cfg.get("island_pv") else 0) + (a["capacitor_rs"] if cfg.get("cap_kvar") else 0)


def bcr(m0, m1, extra_hw_rs=0.0):
    red = {"critical": m0["tier_crit_kwh"] - m1["tier_crit_kwh"], "essential": m0["tier_ess_kwh"] - m1["tier_ess_kwh"],
           "comfort": m0["tier_comf_kwh"] - m1["tier_comf_kwh"]}
    cost = economics.cost_model(KWH, extra_hw_rs=extra_hw_rs)["annual_gross_rs"]
    return {n: economics.bcr(economics.benefit_rs_day(red, v), cost) for n, v in (("central", VOLL), ("conservative", VOLL_CONSERVATIVE))}


KIT_PRICES = (0, 100_000, 200_000, 300_000, 400_000)    # sensitivity: nobody has quoted for the islanding protection yet


def recommend(q, b):
    """Transparent triage rule for a DISCOM engineer. Thresholds are ours (ASM), shown in the console."""
    acts = []
    if q["low_voltage_evening_pct"] >= 5:
        acts.append("Fix voltage first: check the DT tap, phase balance and feeder length. A battery does not cure a weak feeder.")
    if q["interruptions_per_day"] >= 2:
        acts.append("Send a fault-finding patrol: several interruptions a day points to a recurring cause upstream.")
    if q["longest_interruption_h"] >= 24:
        acts.append("Plan a mobile backup: the longest cut outlasts any community battery.")
    if b["conservative"] >= 1:
        tier = "Deploy"; acts.insert(0, "Install the 30 kWh solar-islanding kit: it pays back even on the conservative value of lost load.")
    elif b["central"] >= 1:
        tier = "Pilot"; acts.insert(0, "Pilot the 30 kWh kit with grant support: it pays back only on the central value of lost load.")
    else:
        tier = "Monitor"; acts.insert(0, "Do not buy a battery here. Meter the transformer and use demand response only.")
    return dict(tier=tier, actions=acts)


def summarise(res, sites, blocks, cfgs):
    names = ["B0", *cfgs]
    arr = {c: {m: [[res[k][d]["metrics"][c][m] for d in blocks] for k in sites] for m in ALL} for c in names}
    mean = lambda c, m, i: float(np.mean(arr[c][m][i]))
    best = HEADLINE if HEADLINE in cfgs else cfgs[-1]  # recommend on the case the battery vendor would accept
    out_sites = {}
    for i, k in enumerate(sites):
        q = supply_quality(load_site(k))
        met = {c: {m: mean(c, m, i) for m in ALL} for c in names}
        ratios = {c: bcr(met["B0"], met[c], extra_hardware_rs(CONFIGS[c])) for c in cfgs}
        kit = {str(rs): bcr(met["B0"], met[best], extra_hardware_rs(CONFIGS[best], rs))["central"] for rs in KIT_PRICES}
        thr = met[best]["batt_throughput_kwh"] / 2
        out_sites[k] = dict(name=SITES[k][1], state=SITES[k][2], supply=q, configs=met, bcr=ratios, recommendation=recommend(q, ratios[best]), bcr_central_by_kit_price_rs=kit,
                            sustainability=dict(solar_kept_kwh_yr=365 * met[best]["pv_island_kwh"], battery_cycles_yr=365 * thr / BatterySpec(KWH).usable),
                            unserved_change_vs_B0={c: paired_change([arr[c]["unserved_kwh"][i]], [arr["B0"]["unserved_kwh"][i]]) for c in cfgs})
    pairs = [(c, "B0") for c in cfgs] + [(a, b) for a, b in (("SG_before", "B1_rules"), ("SG_before", "B2H_static"), ("SG_solar", "SG_before"),
             ("SG_solar", "B1_rules_solar"), ("SG_new", "SG_solar"), ("SG_new", "B1_rules_solar"), ("SG_new", "SG_before"), ("SG_cautious", "SG_before"), ("SG_cautious", "B1_rules"), ("SG_cautious", "B1_cautious"), ("B1_cautious", "B1_rules"), ("SG_before", "B2_det"), ("SG_value_wear", "B1_cautious"), ("SG_value_wear", "SG_cautious"), ("SG_value_wear", "SG_value"), ("SG_value_wear", "B1_value"), ("B1_value", "B1_cautious"),
             ("SG_value_crit", "B1_cautious"), ("SG_value_crit", "SG_value_wear")) if a in cfgs and b in cfgs]
    cmp_ = {f"{a}_vs_{b}": {m: paired_change(arr[a][m], arr[b][m]) for m in ("unserved_kwh", "crit_outage_min", "tier_crit_kwh", "tier_ess_kwh", "value_lost_rs", "loss_kwh")} for a, b in pairs}
    rk = [r for k in sites for d in blocks for r in res[k][d]["risk"]]
    pin = lambda q, y, f: float(np.mean([max(q * (r[y] - r[f]), (q - 1) * (r[y] - r[f])) for r in rk]))
    risk = {f"p{q}": dict(nominal=q / 100, coverage=float(np.mean([r["actual"] <= r[f"p{q}"] + 1e-9 for r in rk])),
                          naive_coverage=float(np.mean([r["actual"] <= r[f"naive{q}"] + 1e-9 for r in rk])),
                          pinball=pin(q / 100, "actual", f"p{q}"), naive_pinball=pin(q / 100, "actual", f"naive{q}")) for q in (50, 80, 90)}
    sol = np.mean([res[k][d]["solar_mae"] for k in sites for d in blocks], 0)
    loss = {c: dict(loss_kwh_day=float(np.mean(arr[c]["loss_kwh"])), pct_of_served=100 * float(np.mean(arr[c]["loss_kwh"]) / np.mean(arr[c]["served_kwh"]))) for c in names}
    return dict(sites=out_sites, pooled=dict(configs={c: {m: float(np.mean(arr[c][m])) for m in ALL} for c in names}, comparisons=cmp_),
                risk_calibration=dict(n_site_days=len(rk), **risk), solar_forecast_mae_kw=dict(model=float(sol[0]), persistence=float(sol[1])), losses=loss)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--blocks", type=int, default=None, help="use only this many of the 9 test weeks (quick check)")
    ap.add_argument("--procs", type=int, default=min(6, os.cpu_count() or 2))
    ap.add_argument("--out", default=os.path.join(ROOT, "out", "replay.json"))
    a = ap.parse_args(argv)
    sites, blocks, cfgs = list(SITES), test_blocks(a.blocks), list(CONFIGS)
    t0, res, ex = time.time(), {k: {} for k in sites}, {}
    with Pool(a.procs) as p:
        for i, (k, d, r, e) in enumerate(p.imap_unordered(_unit, [(k, d, cfgs) for d in blocks for k in sites]), 1):
            res[k][d] = r; ex[k, d] = e
            if i % 6 == 0:
                print(f"  {i}/{len(sites) * len(blocks)} site-weeks, {time.time() - t0:.0f}s", flush=True)
    out = summarise(res, sites, blocks, cfgs)
    # illustration only: the Saharsa test day with the most daytime outage minutes
    data = load_site("saharsa")
    day = max((d + j for d in blocks for j in range(BLOCK_DAYS)), key=lambda x: int((~data["grid_up"][x, 36:64]).sum()))
    d0 = max(b for b in blocks if b <= day); o = (day - d0) * N
    out["example_day"] = dict(site="saharsa", date=(START + timedelta(days=day)).strftime("%Y-%m-%d"), chosen="test day with the most 09:00-16:00 outage at Saharsa",
                              **{k: v[o:o + N] for k, v in ex["saharsa", d0].items()})
    cost = {c: economics.cost_model(KWH, extra_hw_rs=extra_hardware_rs(CONFIGS[c])) for c in ("SG_before", HEADLINE)}
    out["cost"] = {c: {k: v[k] for k in ("capex_rs", "annual_gross_rs", "rs_per_connection_month_gross", "rs_per_connection_month_with_grant")} for c, v in cost.items()}
    out["cost"]["assumptions"] = {k: economics.ASSUMPTIONS[k] for k in ("islanding_kit_rs", "capacitor_rs", "battery_rs_per_kwh", "switchgear_rs")}
    out["meta"] = dict(battery_kwh=KWH, labels=LABELS, test_weeks=[(START + timedelta(days=b)).strftime("%Y-%m-%d") for b in blocks], block_days=BLOCK_DAYS,
                       n_site_days=len(sites) * len(blocks) * BLOCK_DAYS, real="Supply on/off and voltage: Prayas (Energy Group) ESMI, FY2017-18. Irradiance and temperature: NASA POWER.",
                       modelled="Neighbourhood load, PV system, battery and LV network. Value of lost load and costs are assumptions.",
                       caveats=["One monitor per site, at a consumer's socket: a local fault can look like a feeder outage.", "2017-18 supply; many feeders have improved since.",
                                "Six sites are not a representative sample of India.", "Satellite irradiance smooths short cloud dips."])
    json.dump(out, open(a.out, "w"), indent=1)
    print(f"wrote {a.out} in {time.time() - t0:.0f}s")
    return out


if __name__ == "__main__":
    main()
