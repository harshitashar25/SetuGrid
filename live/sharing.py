"""Writes for the simulated sharing records: day-ahead allowances, what homes used, and where unused comfort energy was routed.
Used by the worker and by the seeded example day, so both go through the same statements."""
from __future__ import annotations

from . import db
from .db import J


def save_entitlements(conn, dt_id, households, tday, allocation):
    summary = allocation["summary"]
    with conn.transaction():
        db.executemany(conn,
            "insert into share_households(dt_id,household_id,archetype,cohort,need_score,need_weight,profile_seed,holdout,is_synthetic) "
            "values (%s,%s,%s,%s,%s,%s,%s,%s,true) on conflict (dt_id,household_id) do update set "
            "archetype=excluded.archetype,cohort=excluded.cohort,need_score=excluded.need_score,need_weight=excluded.need_weight,"
            "profile_seed=excluded.profile_seed,holdout=excluded.holdout",
            [(dt_id, p["household_id"], p["archetype"], p["cohort"], p["need_score"], p["need_weight"], p["profile_seed"], p["holdout"])
             for p in households],
        )
        conn.execute(
            "insert into share_entitlement_days(dt_id,target_day,household_count,available_budget_kwh,eligible_forecast_gap_kwh,routed_released_kwh,"
            "essential_allocated_kwh,comfort_allocated_kwh,unallocated_budget_kwh,assumptions,calculation_version,is_synthetic) "
            "values (%s,%s,%s,%s,%s,0,%s,%s,%s,%s,%s,true) "
            "on conflict (dt_id,target_day) do update set household_count=excluded.household_count,available_budget_kwh=excluded.available_budget_kwh,"
            "eligible_forecast_gap_kwh=excluded.eligible_forecast_gap_kwh,routed_released_kwh=0,"
            "essential_allocated_kwh=excluded.essential_allocated_kwh,comfort_allocated_kwh=excluded.comfort_allocated_kwh,"
            "unallocated_budget_kwh=excluded.unallocated_budget_kwh,assumptions=excluded.assumptions,calculation_version=excluded.calculation_version",
            (dt_id, tday, summary["household_count"], summary["available_budget_kwh"], summary["eligible_forecast_gap_kwh"],
             summary["essential_allocated_kwh"], summary["comfort_allocated_kwh"], summary["unallocated_budget_kwh"],
             J(summary["assumptions"]), summary["calculation_version"]),
        )
        db.executemany(conn,
            "insert into share_entitlements(dt_id,target_day,household_id,essential_floor_kwh,essential_kwh,comfort_kwh,calculation_version,is_synthetic) "
            "values (%s,%s,%s,%s,%s,%s,%s,true) on conflict (dt_id,target_day,household_id) do update set "
            "essential_floor_kwh=excluded.essential_floor_kwh,essential_kwh=excluded.essential_kwh,comfort_kwh=excluded.comfort_kwh,"
            "calculation_version=excluded.calculation_version",
            [(dt_id, tday, e["household_id"], e["essential_floor_kwh"], e["essential_kwh"], e["comfort_kwh"], e["calculation_version"])
             for e in allocation["entitlements"]],
        )


def save_usage(conn, dt_id, ts, target_day, usage):
    db.executemany(conn,
        "insert into share_usage(dt_id,ts,target_day,household_id,essential_kwh,comfort_kwh,flex_kwh,is_synthetic) "
        "values (%s,%s,%s,%s,%s,%s,%s,true) on conflict (dt_id,ts,household_id) do update set "
        "essential_kwh=excluded.essential_kwh,comfort_kwh=excluded.comfort_kwh,flex_kwh=excluded.flex_kwh,is_synthetic=true",
        [(dt_id, ts, target_day, row["household_id"], row["essential_kwh"], row["comfort_kwh"], row["flex_kwh"])
         for row in usage],
    )


def save_route(conn, dt_id, source_day, target_day, route):
    """target_day is None when no allowance exists for the following day."""
    conn.execute(
        "insert into share_release_days(dt_id,source_day,target_day,eligible_gap_kwh,released_kwh,routed_kwh,unrouted_kwh,"
        "physical_supply_added_kwh,calculation_version,is_synthetic) values (%s,%s,%s,%s,%s,%s,%s,0,%s,true) "
        "on conflict (dt_id,source_day) do update set target_day=excluded.target_day,eligible_gap_kwh=excluded.eligible_gap_kwh,"
        "released_kwh=excluded.released_kwh,routed_kwh=excluded.routed_kwh,unrouted_kwh=excluded.unrouted_kwh,"
        "physical_supply_added_kwh=0,calculation_version=excluded.calculation_version,is_synthetic=true",
        (dt_id, source_day, target_day, route["eligible_gap_kwh"], route["released_kwh"],
         route["routed_kwh"], route["unrouted_kwh"], route["calculation_version"]),
    )
    db.executemany(conn,
        "insert into share_released_energy(dt_id,source_day,target_day,household_id,released_kwh,routed_kwh,calculation_version,is_synthetic) "
        "values (%s,%s,%s,%s,%s,%s,%s,true) on conflict (dt_id,source_day,household_id) do update set "
        "target_day=excluded.target_day,released_kwh=excluded.released_kwh,routed_kwh=excluded.routed_kwh,"
        "calculation_version=excluded.calculation_version,is_synthetic=true",
        [(dt_id, source_day, target_day, row["household_id"], row["released_kwh"],
          row["routed_kwh"], route["calculation_version"])
         for row in route["households"]],
    )
    if target_day:
        conn.execute(
            "update share_entitlement_days set routed_released_kwh=%s where dt_id=%s and target_day=%s",
            (route["routed_kwh"], dt_id, target_day),
        )
