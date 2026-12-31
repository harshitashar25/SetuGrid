"""Check the fast LinDistFlow model against a full AC power flow (pandapower Newton-Raphson) on the same feeder.

  python -m setugrid.validate_ac     -> out/ac_validation.json      (needs: pip install pandapower)
"""
from __future__ import annotations
import json, os
import numpy as np
from . import network as net
from .config import RN1

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VN = 0.415                                             # kV


def ac_flow(feeder, lane_load, lane_pv, bus_load, bus_inj):
    import pandapower as pp
    zb = VN ** 2 / (feeder.dt_kva / 1000)
    n = pp.create_empty_network(sn_mva=feeder.dt_kva / 1000)
    line = lambda a, b, r, x: pp.create_line_from_parameters(n, a, b, 1, r * zb, x * zb, 0, 10)
    src, bus = pp.create_bus(n, VN), pp.create_bus(n, VN)
    pp.create_ext_grid(n, src, vm_pu=net.V_SRC)
    line(src, bus, net.R_DT, net.X_DT)                 # DT series impedance
    pp.create_load(n, bus, bus_load / 1e3, bus_load * net.Q_PER_P / 1e3)
    pp.create_sgen(n, bus, bus_inj / 1e3)
    for ld, pv in zip(lane_load, lane_pv):
        up = bus
        for _ in range(net.N_NODES):
            b = pp.create_bus(n, VN); line(up, b, net.R_SEG, net.X_SEG)
            pp.create_load(n, b, ld / net.N_NODES / 1e3, ld * net.Q_PER_P / net.N_NODES / 1e3)
            pp.create_sgen(n, b, pv / net.N_NODES / 1e3)
            up = b
    pp.runpp(n, numba=False)
    v = n.res_bus.vm_pu.values[1:]
    return dict(v_min=float(v.min()), v_max=float(v.max()), loss_kw=float(n.res_line.pl_mw.sum() * 1e3))


def main(n=60, seed=1):
    rng, rows, sh = np.random.default_rng(seed), [], np.array(RN1.lane_share)
    for _ in range(n):
        load, pv, crit, batt = rng.uniform(10, 130), rng.uniform(0, 60) * (rng.random() < .6), rng.uniform(3, 11), rng.uniform(-30, 30)
        a = net.lindistflow(RN1, sh * load, sh * pv, crit, batt)
        b = ac_flow(RN1, sh * load, sh * pv, crit, batt)
        rows.append([a["v_min"] - b["v_min"], a["v_max"] - b["v_max"], a["loss_kw"] - b["loss_kw"], b["loss_kw"], b["v_min"]])
    r = np.array(rows)
    out = dict(n_cases=n, max_abs_vmin_error_pu=float(np.abs(r[:, 0]).max()), max_abs_vmax_error_pu=float(np.abs(r[:, 1]).max()),
               mean_loss_kw_ac=float(r[:, 3].mean()), mean_abs_loss_error_kw=float(np.abs(r[:, 2]).mean()),
               mean_loss_bias_pct=float(100 * r[:, 2].sum() / r[:, 3].sum()), lowest_v_tested_pu=float(r[:, 4].min()),
               label="LinDistFlow vs pandapower Newton-Raphson AC power flow, same synthetic RN-1 network, random operating points.")
    json.dump(out, open(os.path.join(ROOT, "out", "ac_validation.json"), "w"), indent=1)
    return out


if __name__ == "__main__":
    print(json.dumps(main(), indent=1))
