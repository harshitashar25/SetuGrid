"""Battery life from cycling, and net CO2, for the 30 kWh LFP battery. Plain arithmetic, standard library only.

Sign convention for every CO2 figure: positive means emissions avoided, negative means SetuGrid emits more.
A kWh delivered by the system falls in exactly one category: during a cut (compared with a diesel generator), shifted from
solar hours to the evening while the grid is up, or any other discharge while the grid is up (losses only).
[ASM] marks an assumption.
"""
from __future__ import annotations

# The one place the grid factor is kept. Weighted average of the Indian grid including renewables, adjusted for cross-border
# transfers: Table 4 and Appendix C of the user guide.
GRID_EF = dict(kg_per_kwh=0.675, source="Central Electricity Authority, CO2 Baseline Database for the Indian Power Sector, User Guide",
               version="22.0", published="August 2026", year="FY 2025-26")
# [ASM] A small diesel generator. Version 22.0 gives no default for one; its 0.59 is a station assumption for large engines.
DIESEL_KG_PER_KWH = 0.70

# [ASM] Full cycles to 80 % state of health for LFP, each cycle moving 80 % of nameplate energy.
LFP_CYCLE_LIFE = dict(low=3000, high=4000)
RATED_DOD = 0.8
END_OF_LIFE_SOH = 0.8       # [ASM] the health at which those cycle ratings count the battery as worn out
CALENDAR_CAP_Y = 10.0       # [ASM] never longer than the life the cost model already assumes

# [ASM] Hourly grid emission factors, kg/kWh: (solar hours, evening). These are not CEA figures.
SOLAR_HOURS, EVENING_HOURS = (9, 16), (17, 23)
SHIFT_EF = dict(low=(0.68, 0.72), central=(0.62, 0.80), high=(0.55, 0.88))


def equivalent_cycles(throughput_kwh, usable_kwh):
    """Charge plus discharge, expressed as cycles of the usable window."""
    return throughput_kwh / 2.0 / usable_kwh


def rated_window_cycles(cycle_life, nameplate_kwh, usable_kwh):
    """The maker's rating (80 % depth of nameplate) restated in cycles of our usable window, so the units match."""
    return cycle_life * RATED_DOD * nameplate_kwh / usable_kwh


def life_years(cycles_yr, nameplate_kwh, usable_kwh, cycle_life):
    return min(CALENDAR_CAP_Y, rated_window_cycles(cycle_life, nameplate_kwh, usable_kwh) / max(cycles_yr, 1.0))


def estimated_soh(cycles, nameplate_kwh, usable_kwh, cycle_life):
    """State of health estimated from cycles alone: no calendar ageing and no temperature, so it is optimistic."""
    worn = cycles / rated_window_cycles(cycle_life, nameplate_kwh, usable_kwh)
    return max(0.0, 1.0 - (1.0 - END_OF_LIFE_SOH) * worn)


def cut_co2(served_kwh, solar_kwh, eta_round_trip):
    """Energy delivered during cuts, against a diesel generator serving the same energy.

    Solar-charged energy carries no emissions. Grid-charged energy carries the grid factor divided by the round-trip efficiency."""
    solar = min(max(solar_kwh, 0.0), served_kwh)
    grid = served_kwh - solar
    emitted = grid * GRID_EF["kg_per_kwh"] / eta_round_trip
    return dict(solar_kwh=solar, grid_kwh=grid, kg_emitted=emitted, kg_net_solar=DIESEL_KG_PER_KWH * solar,
                kg_net_grid=DIESEL_KG_PER_KWH * grid - emitted, kg_net=DIESEL_KG_PER_KWH * served_kwh - emitted)


def shift_co2(shifted_kwh, eta_round_trip, case="central"):
    """Energy stored in solar hours and delivered in the evening, against not shifting it. Includes the battery's losses."""
    solar_ef, evening_ef = SHIFT_EF[case]
    return shifted_kwh * evening_ef - shifted_kwh / eta_round_trip * solar_ef


def other_discharge_co2(kwh, eta_round_trip):
    """Any other discharge while the grid is up: at the same grid factor both ways, only the losses remain."""
    return -kwh * (1.0 / eta_round_trip - 1.0) * GRID_EF["kg_per_kwh"]


ACCOUNT_KEYS = ("batt_throughput_kwh", "pv_island_kwh", "cut_solar_kwh", "cut_grid_kwh", "shift_kwh", "other_dis_kwh")


def battery_health(day_totals, steps, nameplate_kwh, usable_kwh, eta_round_trip, steps_per_day=96):
    """Cycles, estimated health, projected life and net CO2 from per-day running totals. None until there is anything to count.

    day_totals: one dict per simulated or live day, with any of ACCOUNT_KEYS. CO2 is None if the rows predate the account."""
    rows = [r for r in day_totals if r and r.get("batt_throughput_kwh") is not None]
    if not rows or steps <= 0:
        return None
    total = {k: sum(r.get(k) or 0.0 for r in rows) for k in ACCOUNT_KEYS}
    days = steps / steps_per_day
    cycles = equivalent_cycles(total["batt_throughput_kwh"], usable_kwh)
    per_year = cycles / days * 365.0
    out = dict(days=days, cycles=cycles, cycles_per_year=per_year, pv_island_kwh=total["pv_island_kwh"],
               soh={c: estimated_soh(cycles, nameplate_kwh, usable_kwh, n) for c, n in LFP_CYCLE_LIFE.items()},
               life_y={c: life_years(per_year, nameplate_kwh, usable_kwh, n) for c, n in LFP_CYCLE_LIFE.items()}, co2_kg=None)
    if all(r.get("cut_solar_kwh") is not None for r in rows):
        solar, grid = total["cut_solar_kwh"], total["cut_grid_kwh"]
        cuts = cut_co2(solar + grid, solar, eta_round_trip)
        shift, other = shift_co2(total["shift_kwh"], eta_round_trip), other_discharge_co2(total["other_dis_kwh"], eta_round_trip)
        out["co2_kg"] = dict(cuts_solar=cuts["kg_net_solar"], cuts_grid=cuts["kg_net_grid"], shift=shift, other=other, net=cuts["kg_net"] + shift + other)
    return out


class StoredOrigin:
    """Where the energy now in the battery came from, mixed in proportion: rooftop/island solar, grid in solar hours, other grid."""

    def __init__(self, stored_kwh):
        self.kwh = dict(solar=0.0, day=0.0, other=float(stored_kwh))

    def charge(self, solar_kwh, grid_kwh, hour, eta_one_way):
        self.kwh["solar"] += solar_kwh * eta_one_way
        self.kwh["day" if SOLAR_HOURS[0] <= hour < SOLAR_HOURS[1] else "other"] += grid_kwh * eta_one_way

    def discharge(self, out_kwh, eta_one_way):
        """Remove what it takes to deliver out_kwh; returns the delivered energy by origin."""
        total = sum(self.kwh.values())
        if total <= 1e-9 or out_kwh <= 0:
            return dict(solar=0.0, day=0.0, other=max(out_kwh, 0.0))
        out = {k: out_kwh * v / total for k, v in self.kwh.items()}
        keep = max(0.0, 1.0 - out_kwh / eta_one_way / total)
        self.kwh = {k: v * keep for k, v in self.kwh.items()}
        return out
