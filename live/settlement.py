"""Settle one feeder's released comfort energy for one day. The API, the worker's automatic settlement and the seeded example all
come through `settle`, so there is one set of rules. Simulated credits only; no payment is made."""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, time as dtime, timedelta

from . import settings, db, setushare, audit


class SettlementError(Exception):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status, self.detail = status, detail


def hardship_flags(conn, dt_id, end_day):
    start_day = end_day - timedelta(days=setushare.SETTLEMENT_ASSUMPTIONS["hardship_window_days"] - 1)
    rows = conn.execute(
        "select u.household_id,u.target_day,sum(u.essential_kwh),e.essential_floor_kwh "
        "from share_usage u join share_entitlements e on e.dt_id=u.dt_id and e.target_day=u.target_day and e.household_id=u.household_id "
        "where u.dt_id=%s and u.target_day between %s and %s "
        "group by u.household_id,u.target_day,e.essential_floor_kwh order by u.household_id,u.target_day",
        (dt_id, start_day, end_day),
    ).fetchall()
    history = {}
    for household_id, target_day, essential_used, floor in rows:
        history.setdefault(household_id, []).append({
            "target_day": target_day.isoformat(),
            "essential_used_kwh": float(essential_used),
            "essential_floor_kwh": float(floor),
        })
    return setushare.hardship_flags(history)


def settle(conn, dt_id: str, settlement_period: date, idempotency_key: str, evidence, actor: str, role: str, source: str = "live"):
    """Idempotent by key; at most one settlement per feeder and day (a database constraint). Returns the stored response."""
    evidence = [dict(row) for row in evidence]
    if len({row["household_id"] for row in evidence}) != len(evidence):
        raise SettlementError(422, "evidence household_id values must be unique")
    evidence.sort(key=lambda row: row["household_id"])
    request_payload = dict(settlement_period=settlement_period.isoformat(), evidence=evidence)
    request_hash = hashlib.sha256(json.dumps(request_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    with conn.transaction():
        c = conn
        inserted = c.execute(
            "insert into share_settlements(dt_id,settlement_period,idempotency_key,request_hash,requested_by,requested_role,calculation_version,source) "
            "values (%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing returning id",
            (dt_id, settlement_period, idempotency_key, request_hash, actor, role, setushare.SETTLEMENT_VERSION, source),
        ).fetchone()
        if not inserted:
            previous = c.execute(
                "select idempotency_key,request_hash,response from share_settlements where dt_id=%s "
                "and (idempotency_key=%s or settlement_period=%s) order by (idempotency_key=%s) desc limit 1",
                (dt_id, idempotency_key, settlement_period, idempotency_key),
            ).fetchone()
            if not previous:
                raise SettlementError(409, "idempotency key is being processed")
            if previous[0] != idempotency_key:
                raise SettlementError(409, "settlement_period was already settled with another idempotency key")
            if previous[1] != request_hash:
                raise SettlementError(409, "idempotency key was already used with a different request")
            return previous[2]
        settlement_id = inserted[0]
        audit.record(c, actor, role, "settlement", dict(dt_id=dt_id, idempotency_key=idempotency_key, source=source, **request_payload))
        release_summary = c.execute(
            "select target_day,eligible_gap_kwh,released_kwh,routed_kwh,unrouted_kwh from share_release_days "
            "where dt_id=%s and source_day=%s",
            (dt_id, settlement_period),
        ).fetchone()
        if not release_summary:
            raise SettlementError(404, "no released-energy record for settlement_period")
        target_day, eligible_gap, released_kwh, routed_kwh, unrouted_kwh = release_summary
        releases = c.execute(
            "select r.household_id,r.routed_kwh,h.holdout from share_released_energy r "
            "join share_households h on h.dt_id=r.dt_id and h.household_id=r.household_id "
            "where r.dt_id=%s and r.source_day=%s order by r.household_id",
            (dt_id, settlement_period),
        ).fetchall()
        release_records = [dict(household_id=row[0], routed_kwh=float(row[1]), holdout=bool(row[2])) for row in releases]
        unknown = {row["household_id"] for row in evidence} - {row["household_id"] for row in release_records}
        if unknown:
            raise SettlementError(422, "evidence references a household without persisted released energy")
        rate = None
        rate_observations = 0
        if target_day is not None:
            price_start = datetime.combine(target_day, dtime(17, 30), tzinfo=settings.IST)
            price_end = datetime.combine(target_day, dtime(23, 30), tzinfo=settings.IST)
            price_row = c.execute(
                "select avg(shadow_price_rs_per_kwh),count(*) from share_price_intervals where dt_id=%s and is_authoritative=true "
                "and status='valid' and source='optimiser' and shadow_price_rs_per_kwh is not null and ts >= %s and ts < %s",
                (dt_id, price_start, price_end),
            ).fetchone()
            rate, rate_observations = price_row[0], price_row[1]
        hardship = hardship_flags(c, dt_id, settlement_period)
        result = setushare.settle_credits(release_records, evidence, rate, hardship)
        archetype_rows = c.execute(
            "select h.archetype,sum(h.need_weight),coalesce(sum(r.routed_kwh),0) from share_households h "
            "left join share_released_energy r on r.dt_id=h.dt_id and r.household_id=h.household_id and r.source_day=%s "
            "where h.dt_id=%s group by h.archetype order by h.archetype",
            (settlement_period, dt_id),
        ).fetchall()
        need_weights = {row[0]: float(row[1]) for row in archetype_rows}
        marginal_values = {
            row[0]: float(row[2]) * setushare.SETTLEMENT_ASSUMPTIONS["value_per_routed_kwh_rs"]
            for row in archetype_rows
        }
        hybrid_allocation = setushare.hybrid_nash_shapley_allocation(
            result["value_rs"], need_weights, setushare.additive_coalition_values(marginal_values)
        )
        entitlement_weights = {}
        community_value_rs = 0.0
        if target_day is not None:
            weight_rows = c.execute(
                "select h.archetype,sum(e.essential_kwh+e.comfort_kwh) from share_entitlements e "
                "join share_households h on h.dt_id=e.dt_id and h.household_id=e.household_id "
                "where e.dt_id=%s and e.target_day=%s group by h.archetype order by h.archetype",
                (dt_id, target_day),
            ).fetchall()
            entitlement_weights = {row[0]: float(row[1]) for row in weight_rows}
            target_start = datetime.combine(target_day, dtime.min, tzinfo=settings.IST)
            target_end = target_start + timedelta(days=1)
            installed_battery = c.execute("select battery_kwh from dts where dt_id=%s", (dt_id,)).fetchone()[0]
            community_value_rs = c.execute(
                "select coalesce(sum((b.pv_used_kw+greatest(b.batt_kw,0))*%s*p.shadow_price_rs_per_kwh),0) "
                "from battery_state b join share_price_intervals p on p.dt_id=b.dt_id and p.battery_kwh=b.battery_kwh and p.ts=b.ts "
                "where b.dt_id=%s and b.battery_kwh=%s and b.ts >= %s and b.ts < %s and p.is_authoritative=true "
                "and p.status='valid' and p.source='optimiser' and p.shadow_price_rs_per_kwh >= 0",
                (settings.SLOT_MIN / 60, dt_id, installed_battery, target_start, target_end),
            ).fetchone()[0]
        vnm_allocation = setushare.virtual_net_metering_allocation(community_value_rs, entitlement_weights)
        allocations = {
            "hybrid_nash_shapley": hybrid_allocation,
            "virtual_net_metering": vnm_allocation,
        }
        response = dict(
            dt_id=dt_id, settlement_id=settlement_id, idempotency_key=idempotency_key,
            settlement_period=settlement_period.isoformat(), target_day=target_day.isoformat() if target_day else None,
            released_kwh=released_kwh, routed_kwh=routed_kwh, unrouted_kwh=unrouted_kwh,
            eligible_forecast_gap_kwh=eligible_gap, rate_observations=rate_observations,
            allocations=allocations, **result,
        )
        db.executemany(c,
            "insert into share_credit_journal(dt_id,settlement_id,settlement_period,target_day,household_id,requested_kwh,accepted_kwh,rejected_kwh,"
            "applied_rate_rs_per_kwh,evidence_tier,verification_multiplier,credit_rs,holdout,hardship,anomaly_flags,idempotency_key,calculation_version,is_synthetic) "
            "values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true)",
            [(dt_id, settlement_id, settlement_period, target_day, row["household_id"], row["requested_kwh"], row["accepted_kwh"],
              row["rejected_kwh"], row["applied_rate_rs_per_kwh"], row["evidence_tier"], row["verification_multiplier"], row["credit_rs"],
              row["holdout"], row["hardship"], db.J(row["anomaly_flags"]), idempotency_key, result["calculation_version"])
             for row in result["households"]],
        )
        for allocation_type, allocation in allocations.items():
            c.execute(
                "insert into share_value_allocations(settlement_id,dt_id,source_day,target_day,allocation_type,input_value_rs,distributed_value_rs,"
                "unallocated_value_rs,allocations,assumptions,calculation_version,is_synthetic) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true) "
                "on conflict (settlement_id,allocation_type) do update set target_day=excluded.target_day,input_value_rs=excluded.input_value_rs,"
                "distributed_value_rs=excluded.distributed_value_rs,unallocated_value_rs=excluded.unallocated_value_rs,allocations=excluded.allocations,"
                "assumptions=excluded.assumptions,calculation_version=excluded.calculation_version,is_synthetic=true",
                (settlement_id, dt_id, settlement_period, target_day, allocation_type, allocation["input_value_rs"],
                 allocation["distributed_value_rs"], allocation["unallocated_value_rs"], db.J(allocation),
                 db.J(allocation["assumptions"]), allocation["calculation_version"]),
            )
        c.execute(
            "update share_settlements set target_day=%s,status=%s,rate_status=%s,applied_rate_rs_per_kwh=%s,accepted_kwh=%s,rejected_kwh=%s,"
            "value_rs=%s,payout_budget_rs=%s,credits_total_rs=%s,budget_remaining_rs=%s,response=%s where id=%s",
            (target_day, result["status"], result["rate_status"], result["applied_rate_rs_per_kwh"], result["accepted_kwh"], result["rejected_kwh"],
             result["value_rs"], result["payout_budget_rs"], result["credits_total_rs"], result["budget_remaining_rs"], db.J(response), settlement_id),
        )
    return response

