"""Phase 5 - cost model, grant model and benefit-cost ratio (all inputs are ASSUMPTIONS, tagged ASM)."""
from __future__ import annotations
from .config import VOLL, VOLL_CONSERVATIVE

ASSUMPTIONS = dict(
    n_connections=250,                 # 220 households + 25 shops + 5 critical nodes
    battery_rs_per_kwh=35_000,         # installed, C&I price for 100-500 kWh (range 30-40k)
    switchgear_rs=300_000,             # priority-lane switchgear (ATS)
    gateway_rs=25_000,                 # edge-gateway kit
    plugs_rs=24_000,                   # smart plugs on pumps / chargers (Tier 1)
    islanding_kit_rs=200_000,          # solar islanding: loss-of-mains relay, second isolation point, earthing, engineering and tests. No quote yet
    capacitor_rs=15_000,               # 15 kvar LT capacitor installed (units listed online at about Rs 2,500-16,000, Dec 2026)
    cost_of_capital=0.12,
    cycle_life=6000,                   # full cycles to end of life for LFP (typical supplier claim, ASM); used to price wear
    battery_life_y=10, electronics_life_y=7,
    om_frac=0.01,                      # ESCO/vendor SLA, 1 % of capex per year
    insurance_frac=0.004,              # 0.4 % per year
    platform_opex_rs_yr=63_577,        # Tier-0/1 platform & incentive opex, calibrated so 'Lite' = Rs25/connection/month
    grant_battery=0.70, grant_hardware=0.50,
    household_fee_month=25, shop_fee_month=150, critical_node_fee_month=800,
    discom_retained_sales_rs_kwh=7.0,
)


def crf(rate, years):
    return rate * (1 + rate) ** years / ((1 + rate) ** years - 1)


def wear_rs_per_kwh(a=ASSUMPTIONS):
    """Battery price spread over every kWh it can move in and out before it wears out."""
    return a["battery_rs_per_kwh"] / (2 * 0.85 * a["cycle_life"])


def cost_model(battery_kwh: float, a=ASSUMPTIONS, extra_hw_rs: float = 0.0) -> dict:
    n = a["n_connections"]
    has_batt = battery_kwh > 0
    hw = a["gateway_rs"] + a["plugs_rs"] + (a["switchgear_rs"] if has_batt else 0) + extra_hw_rs
    batt = battery_kwh * a["battery_rs_per_kwh"]
    capex = batt + hw
    ann_batt = batt * crf(a["cost_of_capital"], a["battery_life_y"])
    ann_hw = hw * crf(a["cost_of_capital"], a["electronics_life_y"])
    om = a["om_frac"] * capex
    ins = a["insurance_frac"] * capex
    gross = ann_batt + ann_hw + om + ins + a["platform_opex_rs_yr"]
    grant = a["grant_battery"] * ann_batt + a["grant_hardware"] * ann_hw
    grant_batt_only = a["grant_battery"] * ann_batt
    pcm = lambda x: x / (n * 12)
    return dict(
        battery_kwh=battery_kwh, capex_rs=capex, capex_lakh=capex / 1e5, annual_gross_rs=gross,
        annual_gross_lakh=gross / 1e5,
        rs_per_connection_month_gross=pcm(gross),
        rs_per_connection_month_with_grant=pcm(gross - grant),
        rs_per_connection_month_with_70pct_battery_grant_only=pcm(gross - grant_batt_only),
        annual_grant_rs=grant, annual_net_of_grant_rs=gross - grant,
        components_annual_rs=dict(battery_capital=ann_batt, electronics_capital=ann_hw, om=om, insurance=ins,
                                  platform_opex=a["platform_opex_rs_yr"]))


def funding_stack(cost: dict, retained_kwh_day: float, a=ASSUMPTIONS) -> dict:
    gross = cost["annual_gross_rs"]
    grant = cost["annual_grant_rs"]
    discom = retained_kwh_day * 365 * a["discom_retained_sales_rs_kwh"]
    to_raise = gross - grant - discom
    coll = dict(households=a["household_fee_month"] * 220 * 12, shops=a["shop_fee_month"] * 25 * 12,
                critical=a["critical_node_fee_month"] * 5 * 12)
    return dict(gross_annual=gross, capital_grant=-grant, discom_performance_payment=-discom, still_to_raise=to_raise,
                collected=coll, collected_total=sum(coll.values()), collected_pct_of_need=100 * sum(coll.values()) / max(to_raise, 1))


def benefit_rs_day(tier_reduction_kwh: dict, voll=VOLL) -> float:
    """tier_reduction_kwh: avoided unserved energy per day by tier {critical, essential, comfort}."""
    return sum(voll[t] * tier_reduction_kwh[t] for t in ("critical", "essential", "comfort"))


def bcr(benefit_day_rs: float, annual_cost_rs: float) -> float:
    return benefit_day_rs * 365.0 / annual_cost_rs
