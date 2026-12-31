"""Phase 3 - 18-hour-horizon linear programme, re-solved every 15 minutes.

Time grid: 24 x 15-min periods (next 6 h) + 12 x 60-min periods (to +18 h) = 36 periods.
Objective: minimise tier-weighted unserved energy (critical ~ hard, essential, comfort) plus small
costs for DT stress, reserve shortfall, battery wear, imports and unfair lane rotation.
"""
from __future__ import annotations
import time
from dataclasses import dataclass, field
import numpy as np
from scipy.optimize import linprog
from scipy.sparse import coo_matrix

from .config import BatterySpec, Feeder, W_OPT, DT_H, SLOTS_PER_DAY as N

N_FINE, N_COARSE = 24, 12
K = N_FINE + N_COARSE
DT_K = np.r_[np.full(N_FINE, 0.25), np.full(N_COARSE, 1.0)]
HORIZON_SLOTS = N_FINE + 4 * N_COARSE          # 72 slots = 18 h
# slot ranges covered by each period (relative to now)
_ends = np.r_[np.arange(1, N_FINE + 1), N_FINE + 4 * np.arange(1, N_COARSE + 1)]
_starts = np.r_[0, _ends[:-1]]
PERIOD_SLOTS = list(zip(_starts, _ends))

# variable layout (var-major: index = var * K + k)
V = {n: i for i, n in enumerate(["c", "d", "e", "g", "p", "uc", "uf", "fo", "fi",
                                 "s0", "s1", "s2", "s3", "r0", "r1", "r2", "r3", "rs", "hs", "o80", "o90"])}
NV = len(V)
IZ = NV * K            # fairness variable z
IB = IZ + 1            # flex-backlog slack
NTOT = IB + 1

LAMBDA = dict(wear=0.4, peak80=6.0, peak90=12.0, reserve=30.0, hard_floor=400.0, fair=1.0,
              flex_incentive=2.5, backlog=5.0, hold_bonus=0.35)


def agg(x, how="mean"):
    """Aggregate a 72-slot array to the 36 LP periods."""
    return np.array([x[a:b].mean() for a, b in PERIOD_SLOTS])


@dataclass
class PlanInput:
    dt: np.ndarray = field(default_factory=lambda: DT_K.copy())
    crit: np.ndarray = None
    ess: np.ndarray = None
    comf: np.ndarray = None
    flex: np.ndarray = None
    pv: np.ndarray = None
    avail: np.ndarray = None           # 1 = grid available
    price: np.ndarray = None
    floor_soft: np.ndarray = None      # kWh absolute SoC levels (GaR reserve)
    floor_hard: np.ndarray = None      # kWh absolute SoC levels (critical hold)
    flex_in_mask: np.ndarray = None
    soc0: float = 0.0
    battery: BatterySpec = None
    feeder: Feeder = None
    p_max: float = None                # derated inverter limit
    lane_hist: np.ndarray = None
    flex_backlog: float = 0.0
    flex_alpha: float = 0.6
    island_pv_kw: float = 0.0          # most rooftop PV that may run in island periods (0 = PV trips off)
    wear_rs: float = None              # Rs per kWh moved in or out of the battery (None = LAMBDA['wear'])
    seg_width: np.ndarray = None       # [J] kWh in each charge segment above e_min (stored_value); with seg_value it replaces
    seg_value: np.ndarray = None       # [K, J] expected Rs saved per kWh held in that segment at the end of each period


@dataclass
class PlanOutput:
    ok: bool
    status: str
    solve_ms: float
    obj: float = np.nan
    c: np.ndarray = None; d: np.ndarray = None; e: np.ndarray = None; g: np.ndarray = None
    p: np.ndarray = None; uc: np.ndarray = None; uf: np.ndarray = None
    fo: np.ndarray = None; fi: np.ndarray = None
    s: np.ndarray = None; r: np.ndarray = None      # [4,K]
    rs: np.ndarray = None; hs: np.ndarray = None; o80: np.ndarray = None; o90: np.ndarray = None
    shadow_price_rs_per_kwh: np.ndarray = None
    shadow_price_status: str = "unavailable"


def solve_plan(pi: PlanInput) -> PlanOutput:
    t0 = time.perf_counter()
    fd, bt = pi.feeder, pi.battery
    share = np.array(fd.lane_share)
    dt = pi.dt
    eta = bt.eta_one_way
    pmax = bt.p_max if pi.p_max is None else pi.p_max
    ci = lambda name, k=None: (V[name] * K + (np.arange(K) if k is None else k))

    rows_eq, cols_eq, vals_eq, rhs_eq = [], [], [], []
    rows_ub, cols_ub, vals_ub, rhs_ub = [], [], [], []
    ne = [0]
    nu = [0]

    def add_eq(cols, vals, rhs, rows=None):
        cols = np.atleast_1d(cols); vals = np.broadcast_to(vals, cols.shape)
        r = ne[0]
        rows_eq.append(np.full(cols.shape, r)); cols_eq.append(cols); vals_eq.append(np.asarray(vals, float))
        rhs_eq.append(rhs); ne[0] += 1

    def add_ub(cols, vals, rhs):
        cols = np.atleast_1d(cols); vals = np.broadcast_to(vals, cols.shape)
        r = nu[0]
        rows_ub.append(np.full(cols.shape, r)); cols_ub.append(cols); vals_ub.append(np.asarray(vals, float))
        rhs_ub.append(rhs); nu[0] += 1

    # ---- vectorised constraint blocks ------------------------------------------------
    k = np.arange(K)
    ess_comf = pi.ess + pi.comf
    # power balance (K equality rows)
    base = ne[0]
    rows, cols, vals = [], [], []
    for name, coef in (("g", 1), ("p", 1), ("d", 1), ("c", -1), ("uc", 1), ("uf", 1), ("fo", 1), ("fi", -1)):
        rows.append(base + k); cols.append(ci(name)); vals.append(np.full(K, float(coef)))
    for l in range(4):
        rows.append(base + k); cols.append(ci(f"s{l}")); vals.append(share[l] * ess_comf)
        rows.append(base + k); cols.append(ci(f"r{l}")); vals.append(share[l] * pi.comf)
    rhs_bal = pi.crit + pi.flex + pi.ess + pi.comf
    # SoC dynamics (K equality rows)
    base2 = base + K
    rows.append(base2 + k); cols.append(ci("e")); vals.append(np.ones(K))
    rows.append(base2 + k[1:]); cols.append(ci("e", k[:-1])); vals.append(-np.ones(K - 1))
    rows.append(base2 + k); cols.append(ci("c")); vals.append(-eta * dt)
    rows.append(base2 + k); cols.append(ci("d")); vals.append(dt / eta)
    rhs_soc = np.zeros(K); rhs_soc[0] = pi.soc0
    # stored-energy segments: sum_j seg[t, j] - e[t] = -e_min (K equality rows, only when a value is given)
    J = 0 if pi.seg_value is None else len(pi.seg_width)
    ntot, neq = NTOT + K * J, 2 * K + (K if J else 0)
    if J:
        base3 = base2 + K
        rows.append(base3 + k); cols.append(ci("e")); vals.append(-np.ones(K))
        rows.append(np.repeat(base3 + k, J)); cols.append(NTOT + np.arange(K * J)); vals.append(np.ones(K * J))
    A_eq = coo_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), shape=(neq, ntot)).tocsr()
    b_eq = np.r_[rhs_bal, rhs_soc, np.full(K if J else 0, -bt.e_min)]

    # inequality blocks
    rows, cols, vals, rhs = [], [], [], []
    r0 = 0
    def blk(entries, rhs_vec):
        nonlocal r0
        n = len(rhs_vec)
        for cidx, v in entries:
            rows.append(r0 + np.arange(n)); cols.append(cidx); vals.append(np.broadcast_to(v, (n,)).astype(float))
        rhs.append(np.asarray(rhs_vec, float)); r0 += n
    blk([(ci("c"), 1.0), (ci("d"), 1.0)], np.full(K, pmax))                       # inverter limit
    for l in range(4):
        blk([(ci(f"s{l}"), 1.0), (ci(f"r{l}"), 1.0)], np.ones(K))                  # lane s+r<=1
    blk([(ci("e"), -1.0), (ci("rs"), -1.0)], -pi.floor_soft * pi.avail)            # soft reserve floor
    blk([(ci("e"), -1.0), (ci("hs"), -1.0)], -pi.floor_hard)                        # critical hold floor
    blk([(ci("g"), 1.0), (ci("o80"), -1.0)], np.full(K, fd.dt_stress_kw))           # >80 % DT
    blk([(ci("g"), 1.0), (ci("o90"), -1.0)], np.full(K, fd.dt_limit_kw))            # >90 % DT
    blk([(ci("uf"), 1.0), (ci("fo"), 1.0), (ci("fi"), -1.0)], pi.flex)              # cannot curtail more than flex
    # fairness: sum_k dt[(ess+comf) s_l + comf r_l] - z <= -hist_l
    for l in range(4):
        rows.append(np.full(K, r0)); cols.append(ci(f"s{l}")); vals.append(dt * ess_comf)
        rows.append(np.full(K, r0)); cols.append(ci(f"r{l}")); vals.append(dt * pi.comf)
        rows.append(np.array([r0])); cols.append(np.array([IZ])); vals.append(np.array([-1.0]))
        rhs.append(np.array([-pi.lane_hist[l]])); r0 += 1
    # flex balance: -sum dt (fi - fo) - slack <= -backlog
    rows.append(np.full(K, r0)); cols.append(ci("fi")); vals.append(-dt)
    rows.append(np.full(K, r0)); cols.append(ci("fo")); vals.append(dt)
    rows.append(np.array([r0])); cols.append(np.array([IB])); vals.append(np.array([-1.0]))
    rhs.append(np.array([-pi.flex_backlog])); r0 += 1
    A_ub = coo_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), shape=(r0, ntot)).tocsr()
    b_ub = np.concatenate(rhs)

    # ---- bounds & costs ---------------------------------------------------------------
    lb = np.zeros(ntot); ub = np.full(ntot, np.inf)
    def setb(name, lo, hi):
        lb[ci(name)] = lo; ub[ci(name)] = hi
    setb("c", 0, pmax); setb("d", 0, pmax); setb("e", bt.e_min, bt.e_max)
    setb("g", 0, np.maximum(pi.avail * fd.dt_rating_kw, 0)); setb("p", 0, pi.pv * pi.avail + np.minimum(pi.pv, pi.island_pv_kw) * (1 - pi.avail))
    setb("uc", 0, pi.crit); setb("uf", 0, pi.flex)
    a = pi.flex_alpha
    setb("fo", 0, a * pi.flex); setb("fi", 0, a * pi.flex_in_mask * max(pi.flex.max(), 1e-3))
    for l in range(4):
        setb(f"s{l}", 0, 1); setb(f"r{l}", 0, 1)
    ub[IZ] = np.inf
    cost = np.zeros(ntot)
    wear = LAMBDA["wear"] if pi.wear_rs is None else pi.wear_rs
    cost[ci("c")] = wear * dt; cost[ci("d")] = wear * dt
    cost[ci("g")] = pi.price * dt
    cost[ci("o80")] = LAMBDA["peak80"] * dt; cost[ci("o90")] = LAMBDA["peak90"] * dt
    cost[ci("uc")] = W_OPT["critical"] * dt
    cost[ci("uf")] = W_OPT["comfort"] * dt
    cost[ci("fo")] = LAMBDA["flex_incentive"] * dt
    for l in range(4):
        cost[ci(f"s{l}")] = dt * share[l] * (W_OPT["essential"] * pi.ess + W_OPT["comfort"] * pi.comf)
        cost[ci(f"r{l}")] = dt * share[l] * W_OPT["comfort"] * pi.comf
    cost[ci("rs")] = LAMBDA["reserve"] * dt; cost[ci("hs")] = LAMBDA["hard_floor"] * dt
    cost[ci("e")] = -LAMBDA["hold_bonus"] * dt          # value of stored energy: recharge promptly, keep it
    cost[IZ] = LAMBDA["fair"]; cost[IB] = LAMBDA["backlog"]
    if J:                                                 # the segment values replace the flat bonus for holding charge
        cost[ci("e")] = 0.0
        ub[NTOT:] = np.tile(pi.seg_width, K)
        cost[NTOT:] = -np.asarray(pi.seg_value, float).ravel()

    res = linprog(cost, A_ub=A_ub, b_ub=b_ub, A_eq=A_eq, b_eq=b_eq, bounds=np.c_[lb, ub], method="highs")
    ms = (time.perf_counter() - t0) * 1e3
    if res.status != 0:
        return PlanOutput(False, res.message, ms)
    shadow_price = None
    shadow_price_status = "unavailable_dual"
    try:
        marginals = np.asarray(res.eqlin.marginals, dtype=float)
        if marginals.shape == (neq,) and np.all(np.isfinite(marginals[:K])):
            normalized = marginals[:K] / DT_K
            if np.all(np.isfinite(normalized)):
                shadow_price = normalized
                shadow_price_status = "valid"
    except (AttributeError, TypeError, ValueError):
        pass
    x = res.x
    gv = lambda n: x[V[n] * K:(V[n] + 1) * K].copy()
    return PlanOutput(True, "optimal", ms, float(res.fun), gv("c"), gv("d"), gv("e"), gv("g"), gv("p"), gv("uc"),
                      gv("uf"), gv("fo"), gv("fi"), np.array([gv(f"s{l}") for l in range(4)]),
                      np.array([gv(f"r{l}") for l in range(4)]), gv("rs"), gv("hs"), gv("o80"), gv("o90"),
                      shadow_price, shadow_price_status)
