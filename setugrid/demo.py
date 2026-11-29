"""Demo evening: one monsoon day with an announced DISCOM curtailment 19:00-21:00 (the PRD walkthrough)."""
from __future__ import annotations
import numpy as np
from .config import SCENARIOS, RN1, SLOTS_PER_DAY as N
from . import datagen, sim

N_WARM = 20


def demo_data(sc_key="S2", seed=2026, feeder=RN1, forced=(76, 8, True), n_warm=N_WARM, force_poor=True):
    """One evaluation day after the warm-up; all random events of that day replaced by the forced one."""
    sc = SCENARIOS[sc_key]
    data = datagen.build_scenario_days(sc, seed, n_warm + 1, feeder)
    d = n_warm
    data["events"] = [e for e in data["events"] if e["day"] != d]
    data["grid_up"][d] = True
    if forced:
        st, du, ann = forced
        data["grid_up"][d, st:st + du] = False
        data["events"].append(dict(day=d, start=d * N + st, dur=du, kind="curtail", announced=ann))
    return data


def run_demo(battery_kwh, feeder=RN1, sc_key="S2", seed=2026, ledger=None, kind="SG", forced=(76, 8, True), **cfgx):
    data = demo_data(sc_key, seed, feeder, forced)
    kn = sim.make_knowledge(SCENARIOS[sc_key], 9100, feeder)
    cfg = dict(kind=kind, battery_kwh=battery_kwh, **cfgx)
    r = sim.simulate(data, N_WARM, 1, cfg, kn, seed=seed, feeder=feeder, ledger=ledger, trace=True)
    b0 = sim.run_b0(data, N_WARM, 1, feeder)[0]
    return data, r, b0
