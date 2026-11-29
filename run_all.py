#!/usr/bin/env python3
"""Regenerate every SetuGrid result from scratch: python3 run_all.py [--quick]

Stages: phase 1 (data) -> phase 2 (forecast + Gap-at-Risk) -> phase 3 (control loop)
        -> phase 4/5 (scenario evaluation, battery sweep, economics) -> export results.json + dashboard/data.js
--quick uses 3 runs per scenario (about 3 minutes) instead of 20 (about 15-20 minutes).
"""
import argparse, subprocess, sys, time

ap = argparse.ArgumentParser()
ap.add_argument("--quick", action="store_true", help="3 runs per scenario instead of 20")
args = ap.parse_args()
runs = "3" if args.quick else "20"
stages = [
    ("Phase 1: feeder data model + synthetic year", ["-m", "setugrid.phase1"]),
    ("Phase 2: forecaster + Gap-at-Risk", ["-m", "setugrid.phase2"]),
    ("Phase 3: control loop, fallback ladder, ledger", ["-m", "setugrid.phase3"]),
    (f"Phase 4/5: scenarios, baselines, battery sweep, economics ({runs} runs)", ["-m", "setugrid.evaluate", "--runs", runs]),
    ("Phase 6: export results.json + dashboard/data.js", ["-m", "setugrid.export"]),
]
t0 = time.time()
for name, a in stages:
    print(f"\n=== {name} ===", flush=True)
    r = subprocess.run([sys.executable] + a)
    if r.returncode:
        sys.exit(f"stage failed: {name}")
print(f"\nDone in {time.time() - t0:.0f}s. Launch the dashboard with: python3 serve_dashboard.py")
