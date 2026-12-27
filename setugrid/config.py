"""RN-1 feeder data model, scenarios and global assumptions for SetuGrid.

Tags used throughout the project (mirrored in the dashboard):
  SIM = produced by the simulator   ASM = assumption   TGT = target (not measured)
"""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
import numpy as np

SLOTS_PER_DAY = 96            # 15-minute resolution
DT_H = 0.25                   # hours per slot
EVENING_START = 70            # slot index of 17:30
EVENING_END = 94              # slot index of 23:30 (exclusive)


def slot_hours() -> np.ndarray:
    """Hour-of-day at the centre of each slot."""
    return (np.arange(SLOTS_PER_DAY) + 0.5) * DT_H


@dataclass
class CriticalNode:
    name: str
    day_kw: float           # typical daytime demand
    night_kw: float         # typical evening/night demand (17:30-06:00)
    shield: bool = True     # shown with a protection icon in the UI
    voll_tier: str = "critical"   # tier used for value-of-lost-load: critical | essential


@dataclass
class Feeder:
    """Synthetic test feeder RN-1 (PRD values)."""
    name: str = "RN-1"
    dt_kva: float = 160.0
    pf: float = 0.9
    overload_frac: float = 0.90          # DT 'overloaded' above 90 % of rating
    stress_frac: float = 0.80            # 'stressed' above 80 % (metric)
    n_households: int = 220
    n_shops: int = 25
    pv_kwp: float = 60.0
    n_lanes: int = 4
    lane_share: tuple = (0.28, 0.26, 0.24, 0.22)   # share of non-critical load per LV lane
    critical_nodes: list = field(default_factory=lambda: [
        CriticalNode("Clinic", 3.5, 2.5, True, "critical"),
        CriticalNode("Anganwadi", 1.5, 0.5, False, "essential"),
        CriticalNode("Pump house", 3.0, 2.5, True, "critical"),
        CriticalNode("RO plant", 2.5, 0.5, False, "essential"),
        CriticalNode("Streetlights", 0.0, 3.0, True, "critical"),
    ])

    @property
    def dt_rating_kw(self) -> float:          # kVA x pf
        return self.dt_kva * self.pf

    @property
    def dt_limit_kw(self) -> float:           # 129.6 kW for RN-1
        return self.dt_rating_kw * self.overload_frac

    @property
    def dt_stress_kw(self) -> float:          # 115.2 kW for RN-1
        return self.dt_rating_kw * self.stress_frac

    def to_dict(self) -> dict:
        d = asdict(self)
        d.update(dt_rating_kw=self.dt_rating_kw, dt_limit_kw=self.dt_limit_kw,
                 dt_stress_kw=self.dt_stress_kw)
        return d


RN1 = Feeder()

# --------------------------------------------------------------------------- #
# Value of lost load (ASM) and tiers
VOLL = {"critical": 150.0, "essential": 40.0, "comfort": 15.0}   # Rs/kWh
VOLL_CONSERVATIVE = {"critical": 60.0, "essential": 16.0, "comfort": 6.0}  # ASM sensitivity
W_OPT = {"critical": 3000.0, "essential": 40.0, "comfort": 15.0}  # optimiser weights (critical ~ hard)


# --------------------------------------------------------------------------- #
# Battery (ASM)
@dataclass
class BatterySpec:
    cap_kwh: float = 30.0
    soc_min_frac: float = 0.10
    soc_max_frac: float = 0.95            # usable = 85 % -> 25.5 kWh at 30 kWh
    eta_one_way: float = 0.975            # round-trip ~0.95
    c_rate: float = 0.5                   # inverter kW = 0.5 x kWh ...
    inv_kw_min: float = 30.0              # ... but never below a standard 30 kW hybrid inverter (ASM)

    @property
    def e_min(self): return self.cap_kwh * self.soc_min_frac
    @property
    def e_max(self): return self.cap_kwh * self.soc_max_frac
    @property
    def usable(self): return self.e_max - self.e_min
    @property
    def p_max(self): return max(self.cap_kwh * self.c_rate, self.inv_kw_min)
    @property
    def island_pv_max_kw(self):
        """Most rooftop PV to run while islanded: a battery maker's guideline of 4.8 kWh of lithium per 1.5 kW of AC-coupled PV."""
        return self.cap_kwh * 1.5 / 4.8


BATTERY_SIZES = [30, 45, 60, 90, 120]


# --------------------------------------------------------------------------- #
# Scenarios
@dataclass
class Scenario:
    key: str
    name: str
    desc: str
    kc_beta: tuple            # Beta(a,b) for the daily clear-sky index
    tmax_mean: float
    tmax_sd: float
    load_mult: float          # global demand multiplier
    festival: bool
    trip_rate: float          # feeder trips per day (Poisson)
    trip_dur: tuple           # minutes (lo, hi)
    curtail_prob: float       # P(DISCOM evening curtailment on a day)
    curtail_dur: tuple        # minutes
    weight: float             # weight in the scenario-weighted main matrix
    doy: int = 150            # nominal day-of-year for the sun geometry
    announced_frac: float = 0.6


SCENARIOS = {
    "S1": Scenario("S1", "Clear summer", "High solar, low trip risk", (9.0, 1.3), 37.0, 1.5, 1.00,
                   False, 0.50, (30, 90), 0.03, (60, 120), 0.30, 120),
    "S2": Scenario("S2", "Monsoon", "Low solar, higher trip risk", (2.2, 4.0), 33.0, 1.5, 0.95,
                   False, 0.62, (30, 90), 0.06, (60, 90), 0.30, 210),
    "S3": Scenario("S3", "Heat wave + festival", "High demand, DT stress", (7.0, 2.0), 45.0, 1.5, 1.05,
                   True, 0.85, (30, 120), 0.15, (60, 120), 0.20, 150),
    "S4": Scenario("S4", "Frequent feeder trips", "More and longer interruptions", (4.0, 2.2), 36.0, 2.5, 1.00,
                   False, 1.50, (40, 120), 0.10, (60, 120), 0.20, 180),
}

# Risk-model regime thresholds (used by forecast.py)
REGIME_POOR_KC = 0.45
REGIME_HEAT_TMAX = 42.0


def asdict_scn(s: Scenario) -> dict:
    return asdict(s)
