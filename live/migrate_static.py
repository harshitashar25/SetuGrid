"""One-off (idempotent) migration: load the batch prototype's outputs into PostgreSQL so nothing is lost.

    python -m live.migrate_static

Sources (all produced by run_all.py):
  results.json                      -> static_results (meta, targets, limitations, assumptions, phase outputs, ...)
  out/evaluation.json               -> run_results + run_comparisons (every scenario x config x metric, with CIs)
  dashboard/data.js                 -> battery_sweep (per-size benefit/cost), demo-day bundle for RN-1/2/3
  data/rn1_year_15min.csv           -> readings (RN-1, a full year of 15-minute synthetic load/solar)
  out/mv_ledger_demo_30kwh.jsonl    -> mv_ledger (RN-1, 30 kWh demo evening, full hash chain, verified on load)
Everything migrated is SYNTHETIC. Rows are tagged (readings.source = batch_phase1 | batch_demo) so the live
services can tell them apart from the continuously produced simulator data.
"""
from __future__ import annotations
import csv, io, json, os, sys
from datetime import datetime, timedelta

from . import db, settings, seed_example, worker, passwords
from .db import J
from setugrid import export
from setugrid.config import RN1
from setugrid.control import Ledger

ROOT = os.path.dirname(db.HERE)
STATIC_KEYS = ["meta", "feeder", "scenarios", "sizes_list", "main_matrix", "phase1", "forecast_eval", "gar_example",
               "phase3", "voll", "assumptions", "targets", "limitations", "dt_ids"]
LIVE_DT_CONFIG = {   # where each live feeder starts in its simulated day (staggered so they visibly run independently)
    "RN-1": dict(start_slot=40, battery_kwh=30),
    "RN-2": dict(start_slot=66, battery_kwh=30),
    "RN-3": dict(start_slot=8, battery_kwh=30),
}


def load_bundle():
    s = open(os.path.join(ROOT, "dashboard", "data.js")).read()
    return json.loads(s[s.index("{"): s.rindex("}") + 1])


def slot_time(day0, i):
    return day0 + timedelta(minutes=settings.SLOT_MIN * i)


def migrate(conn, log=print):
    db.apply_schema(conn)
    # accounts: re-hashed on every run, so a changed PW_* takes effect at the next deploy
    for username, a in settings.ACCOUNTS.items():
        conn.execute("insert into users(username,role,dts,name,pw_hash) values (%s,%s,%s,%s,%s) on conflict (username) do update "
                     "set role=excluded.role,dts=excluded.dts,name=excluded.name,pw_hash=excluded.pw_hash",
                     (username, a["role"], db.J(a["dts"]), a["name"], passwords.hash_password(os.environ.get(a["env"]) or a["demo"])))
    D = load_bundle()
    res = json.load(open(os.path.join(ROOT, "results.json")))
    ev = json.load(open(os.path.join(ROOT, "out", "evaluation.json")))
    n = {}

    # ---- dts (the three simulated feeders; battery size = the installed config, others run as shadow configs)
    for dt in export.DTS:
        f = dt["feeder"]
        cfg = dict(seed=dt["seed"], forced=dt["forced"], **LIVE_DT_CONFIG[dt["id"]])
        conn.execute(
            """insert into dts (dt_id,name,kva,n_households,n_shops,pv_kwp,scenario,battery_kwh,blurb,feeder,config,is_simulated)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true)
               on conflict (dt_id) do update set name=excluded.name, kva=excluded.kva, n_households=excluded.n_households,
                 n_shops=excluded.n_shops, pv_kwp=excluded.pv_kwp, scenario=excluded.scenario, battery_kwh=excluded.battery_kwh,
                 blurb=excluded.blurb, feeder=excluded.feeder, config=excluded.config""",
            (dt["id"], f.name, f.dt_kva, f.n_households, f.n_shops, f.pv_kwp, dt["scenario"], cfg["battery_kwh"], dt["blurb"],
             J(f.to_dict()), J(cfg)))
    f = RN1                                    # same modelled neighbourhood as the replay, on the real clock (live/live_feed.py)
    conn.execute("insert into dts (dt_id,name,kva,n_households,n_shops,pv_kwp,scenario,battery_kwh,blurb,feeder,config,is_simulated) "
                 "values ('LIVE-1',%s,%s,%s,%s,%s,'LIVE',30,%s,%s,%s,true) on conflict (dt_id) do update set blurb=excluded.blurb, feeder=excluded.feeder, config=excluded.config",
                 (f.name, f.dt_kva, f.n_households, f.n_shops, f.pv_kwp, "Live weather at Saharsa, cuts recorded there on the same date in 2017-18, modelled demand.",
                  J(f.to_dict()), J(dict(seed=4000, live=dict(site="saharsa")))))
    n["dts"] = len(export.DTS) + 1

    # ---- static results blobs, served by /api/results
    for k in STATIC_KEYS:
        conn.execute("insert into static_results(key,value) values (%s,%s) on conflict (key) do update set value=excluded.value", (k, J(D[k])))
    conn.execute("insert into static_results(key,value) values ('results_json_sections',%s) on conflict (key) do update set value=excluded.value",
                 (J(list(res.keys())),))
    for k in ("replay", "ac_validation"):                  # real-outage replay (setugrid.replay) and AC power-flow check
        with open(os.path.join(ROOT, "out", f"{k}.json")) as fh:
            conn.execute("insert into static_results(key,value) values (%s,%s) on conflict (key) do update set value=excluded.value", (k, J(json.load(fh))))
    n["static_results"] = len(STATIC_KEYS) + 3

    # ---- battery sweep + economics per size (what the Economics tab reads)
    for b, v in D["sizes"].items():
        conn.execute("insert into battery_sweep(battery_kwh,data) values (%s,%s) on conflict (battery_kwh) do update set data=excluded.data", (int(b), J(v)))
    n["battery_sweep"] = len(D["sizes"])

    # ---- every evaluation run-set cell (scenario x config) and every comparison, with CIs
    nr = nc = 0
    for rs_key, rs in ((k, v) for k, v in ev.items() if k in ("scenario_weighted_main_matrix", "pooled_battery_size_sweep")):
        for cfg_name, c in rs["configs"].items():
            for scen, m in list(c["per_scenario"].items()) + [("weighted", c["weighted"])]:
                conn.execute("insert into run_results(run_set,config,scenario,metrics) values (%s,%s,%s,%s) "
                             "on conflict (run_set,config,scenario) do update set metrics=excluded.metrics", (rs_key, cfg_name, scen, J(m)))
                nr += 1
        for name, cmp_ in rs["comparisons"].items():
            conn.execute("insert into run_comparisons(run_set,name,data) values (%s,%s,%s) on conflict (run_set,name) do update set data=excluded.data",
                         (rs_key, name, J(cmp_)))
            nc += 1
        conn.execute("insert into static_results(key,value) values (%s,%s) on conflict (key) do update set value=excluded.value",
                     (f"run_set_info:{rs_key}", J({k: v for k, v in rs.items() if k not in ("configs", "comparisons")})))
    conn.execute("insert into static_results(key,value) values ('economics_by_size',%s) on conflict (key) do update set value=excluded.value",
                 (J(ev["battery_size_economics"]),))
    n["run_results"], n["run_comparisons"] = nr, nc

    # ---- RN-1: a full year of 15-minute synthetic readings (Phase 1 output)
    day0y = None
    buf = io.StringIO()
    rows = 0
    with open(os.path.join(ROOT, "data", "rn1_year_15min.csv")) as fh:
        for r in csv.DictReader(fh):
            ts = datetime.fromisoformat(r["timestamp"]).replace(tzinfo=settings.IST)
            comps = json.dumps(dict(crit=float(r["load_critical_kw"]), ess=float(r["load_essential_kw"]),
                                    comf=float(r["load_comfort_kw"]), flex=float(r["load_flexible_kw"])))
            w = csv.writer(buf)
            w.writerow(["RN-1", ts.isoformat(), r["load_total_kw"], r["solar_kw"], "", "t" if r["grid_up"] == "1" else "f", comps, -1, "", "", "batch_phase1"])
            rows += 1
    buf.seek(0)
    conn.execute("delete from readings where dt_id='RN-1' and source='batch_phase1'")
    with conn.cursor().copy("copy readings (dt_id,ts,load_kw,solar_kw,voltage_pu,grid_up,components,epoch,day_idx,slot,source) from stdin with (format csv, null '')") as cp:
        cp.write(buf.read())
    n["readings_year_rn1"] = rows

    # ---- demo evening of each DT (traces + forecast + GaR + decisions)
    day0 = settings.BATCH_DEMO_DAY
    nd = 0
    for dt_id, e in D["dts"].items():
        tr30 = e["sizes"]["30"]["trace"]
        conn.execute("delete from readings where dt_id=%s and source='batch_demo'", (dt_id,))
        wo = e["without"]
        for i in range(96):
            conn.execute(
                "insert into readings(dt_id,ts,load_kw,solar_kw,voltage_pu,grid_up,components,epoch,day_idx,slot,source) values (%s,%s,%s,%s,%s,%s,%s,-2,0,%s,'batch_demo') "
                "on conflict (dt_id,ts) do nothing",
                (dt_id, slot_time(day0, i), tr30["load"][i], wo["pv"][i] if wo["up"][i] else tr30["pv"][i], tr30["vmin"][i], bool(tr30["up"][i]), None, i))
        fc = e["forecast"]
        conn.execute(
            "insert into forecasts(dt_id,issued_ts,target_day,bands,regime_kc_hat,prob_any_gap,curtailment) values (%s,%s,%s,%s,%s,%s,%s) "
            "on conflict (dt_id,target_day) do update set bands=excluded.bands, issued_ts=excluded.issued_ts",
            (dt_id, day0 - timedelta(hours=12), day0.date(),
             J(dict(load=fc["load"], solar=fc["solar"], load_actual=fc["load_actual"], solar_actual=fc["solar_actual"], gar_hourly=fc["gar_hourly"], n_samples=fc["n_samples"])),
             fc["regime_kc_hat"], fc["prob_any_gap"], J(fc["curtailment"])))
        g = fc["gar_window_gross_kwh"]
        conn.execute(
            "insert into gap_at_risk(dt_id,ts,kind,likely_kwh,p80_kwh,p90_kwh,net_of_battery,prob_any_gap,n_samples) values (%s,%s,'day_ahead',%s,%s,%s,%s,%s,%s) "
            "on conflict (dt_id,ts,kind) do update set likely_kwh=excluded.likely_kwh, p80_kwh=excluded.p80_kwh, p90_kwh=excluded.p90_kwh",
            (dt_id, day0 - timedelta(hours=12), g["likely"], g["p80"], g["p90"], J(fc["gar_window_net_of_battery_kwh"]), fc["prob_any_gap"], fc["n_samples"]))
        for b, sz in e["sizes"].items():
            tr, led = sz["trace"], sz["ledger"]
            for i in range(96):
                ts = slot_time(day0, i)
                conn.execute(
                    """insert into battery_state(dt_id,battery_kwh,ts,slot,soc_kwh,batt_kw,reserve_kwh,grid_kw,served_kw,unserved_kw,crit_unserved_kw,
                          pv_used_kw,dt_loading,v_min_pu,grid_up,shed,source,day_metrics) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       on conflict (dt_id,battery_kwh,ts) do nothing""",
                    (dt_id, int(b), ts, i, tr["soc"][i], tr["batt"][i], tr["reserve"][i], tr["grid"][i], tr["served"][i], tr["unserved"][i], tr["crit_un"][i],
                     tr["pv"][i], tr["dt_load"][i], tr["vmin"][i], bool(tr["up"][i]), J(tr["shed"][i]), tr["source"][i], J(sz["summary"]) if i == 95 else None))
                r = led[i]
                conn.execute(
                    "insert into optimizer_decisions(dt_id,battery_kwh,ts,source,fallback,overrides,planned,executed,solve_ms,reserve_kwh) values (%s,%s,%s,%s,%s,%s,%s,%s,NULL,%s) "
                    "on conflict (dt_id,battery_kwh,ts) do nothing",
                    (dt_id, int(b), ts, r["src"], r["fb"], J(r["ov"]), J(None if r["pb"] is None else dict(batt_kw=r["pb"], shed_lanes=r["pl"])),
                     J(dict(batt_kw=r["eb"], shed_lanes=r["el"], comfort_curtail=r["ec"], flex_net_kw=r["ef"])), r["res"]))
                nd += 1
    n["demo_day_decision_rows"] = nd

    # ---- RN-1 / 30 kWh demo-evening ledger: verbatim hash chain from the batch run, verified before loading
    path = os.path.join(ROOT, "out", "mv_ledger_demo_30kwh.jsonl")
    ok = Ledger.verify(path)
    have = conn.execute("select count(*) from mv_ledger where dt_id='RN-1' and battery_kwh=30 and chain='batch_demo'").fetchone()[0]
    if ok and have == 0:
        for seq, line in enumerate(open(path)):
            rec = json.loads(line)
            h = rec.pop("hash")
            payload = json.dumps(rec, sort_keys=True)          # identical text to what control.Ledger hashed
            conn.execute("insert into mv_ledger(dt_id,battery_kwh,chain,seq,ts,payload,record,prev_hash,hash) values ('RN-1',30,'batch_demo',%s,%s,%s,%s,%s,%s)",
                         (seq, slot_time(day0, seq), payload, J(rec), rec["prev"], h))
        n["ledger_rows_rn1_demo"] = 96
    else:
        n["ledger_rows_rn1_demo"] = f"skipped (already loaded={have > 0}, jsonl chain ok={ok})"
    n["ledger_jsonl_chain_verified"] = ok

    # ---- one settled example sharing day per demo feeder, made by the real sharing functions (see seed_example)
    for dt in export.DTS:
        size = LIVE_DT_CONFIG[dt["id"]]["battery_kwh"]
        cfg = worker.controller_cfg(conn, dt["id"], size, settings.BATCH_DEMO_DAY - timedelta(days=30))
        done = seed_example.seed(conn, dt, cfg)
        n[f"example_credits_rs_{dt['id']}"] = "already seeded" if done is None else round(done["credits_total_rs"], 2)
    conn.commit()
    for k, v in n.items():
        log(f"  {k:32s} {v}")
    return n


if __name__ == "__main__":
    db.wait_for_db()
    with db.connect() as conn:
        print("Migrating batch outputs into PostgreSQL ...")
        migrate(conn)
        print("done.")
