"""Simplified AC power-flow check: LinDistFlow on a radial LV network.

DT secondary bus -> 4 LV lanes (each a chain of nodes). The priority (critical) lane and the battery
inverter sit at the DT bus. LinDistFlow: V_j^2 = V_i^2 - 2 (r P + x Q), with P,Q the downstream flows.
All quantities per-unit on the DT kVA base. This is a linearised check, not a full AC solve.
"""
from __future__ import annotations
import numpy as np
from .config import Feeder, RN1

N_NODES = 6                 # nodes per lane
R_SEG = 0.0105              # p.u. per segment (ASM, calibrated so S3 stress gives Vmin ~0.96)
X_SEG = 0.0052
R_DT, X_DT = 0.010, 0.038   # DT impedance (4 % on its own base)  (ASM)
V_SRC = 1.000
Q_PER_P = np.tan(np.arccos(0.9))
V_MIN, V_MAX = 0.94, 1.06


def lindistflow(feeder: Feeder, lane_load_kw, lane_pv_kw, bus_load_kw=0.0, bus_inj_kw=0.0, islanded=False,
                bus_q_inj_kvar=0.0):
    """Return dict(dt_kw, v_min, v_max, v_dt, loading_frac, loss_kw, q_dt_kvar).

    lane_load_kw / lane_pv_kw : length-4 arrays (kW)  | bus_load_kw: priority-lane load at the DT bus
    bus_inj_kw : battery power injected at the DT bus (discharge +, charge -)
    bus_q_inj_kvar : reactive power injected at the DT bus by the battery inverter (offsets the lagging load)
    loss_kw : I2R loss in the LV lanes plus the DT windings (series loss only; the DT's constant no-load loss is excluded)
    """
    sb = feeder.dt_kva
    lane_load = np.asarray(lane_load_kw, float) / sb
    lane_pv = np.asarray(lane_pv_kw, float) / sb
    p_bus = (bus_load_kw - bus_inj_kw) / sb
    node_p = (lane_load - lane_pv)[:, None] / N_NODES * np.ones((1, N_NODES))     # uniform spread
    node_q = lane_load[:, None] * Q_PER_P / N_NODES * np.ones((1, N_NODES))
    flow_p = np.cumsum(node_p[:, ::-1], axis=1)[:, ::-1]
    flow_q = np.cumsum(node_q[:, ::-1], axis=1)[:, ::-1]
    p_tot = node_p.sum() + p_bus
    q_tot = node_q.sum() + bus_load_kw / sb * Q_PER_P - bus_q_inj_kvar / sb
    if islanded:
        v2_bus = V_SRC ** 2                      # battery inverter holds the bus (grid-forming)
    else:
        v2_bus = V_SRC ** 2 - 2 * (R_DT * p_tot + X_DT * q_tot)
    v2 = v2_bus - 2 * np.cumsum(R_SEG * flow_p + X_SEG * flow_q, axis=1)
    v = np.sqrt(np.maximum(v2, 1e-6))
    v_dt = float(np.sqrt(max(v2_bus, 1e-6)))
    dt_kw = p_tot * sb
    loss = (R_SEG * (flow_p ** 2 + flow_q ** 2) / np.maximum(v2, 0.25)).sum()
    if not islanded:
        loss += R_DT * (p_tot ** 2 + q_tot ** 2) / V_SRC ** 2
    return dict(dt_kw=float(dt_kw), v_min=float(min(v.min(), v_dt)), v_max=float(max(v.max(), v_dt)),
                v_dt=v_dt, loading_frac=float(max(dt_kw, 0) / feeder.dt_rating_kw),
                loss_kw=float(loss * sb), q_dt_kvar=float(q_tot * sb))


def check_limits(feeder: Feeder, flow: dict, limit_frac=1.0):
    viol = []
    if flow["loading_frac"] > limit_frac:
        viol.append("dt_loading")
    if flow["v_min"] < V_MIN:
        viol.append("v_low")
    if flow["v_max"] > V_MAX:
        viol.append("v_high")
    return viol
