"""Deterministic, explicitly synthetic SetuShare entitlement calculations."""
from __future__ import annotations

import hashlib
import itertools
import math
import random
from setugrid.config import VOLL


CALCULATION_VERSION = "setushare-entitlements-v1"
SETTLEMENT_VERSION = "setushare-settlement-v1"
ALLOCATION_VERSION = "setushare-allocation-v1"
ARCHETYPES = ("high_need", "essential_need", "standard_need", "flexible_need")
EVIDENCE_MULTIPLIERS = {"E0": 0.5, "E1": 0.8, "E2": 1.0}
SETTLEMENT_ASSUMPTIONS = {
    "version": SETTLEMENT_VERSION,
    "beta_budget_fraction": 0.5,
    "value_per_routed_kwh_rs": VOLL["comfort"],
    "value_basis": "existing simulated comfort VOLL proxy",
    "per_household_credit_cap_rs": 50.0,
    "per_household_credit_cap_scope": "per settlement period",
    "holdout_fraction": 0.10,
    "hardship_window_days": 7,
    "hardship_min_days": 3,
    "hardship_underuse_fraction": 0.80,
    "claim_overage_tolerance_fraction": 0.10,
    "evidence_multipliers": EVIDENCE_MULTIPLIERS,
    "payments_enabled": False,
}
ALLOCATION_ASSUMPTIONS = {
    "version": ALLOCATION_VERSION,
    "nash_floor_fraction": 0.40,
    "nash_weight_source": "sum of synthetic household need weights by archetype",
    "shapley_method": "exact Shapley value from a complete archetype coalition-value table",
    "coalition_value_source": "additive routed comfort value; cross-archetype synergy is not modeled",
    "zero_shapley_fallback": "need-weight-proportional top-up",
    "vnm_rule": "pro-rata by synthetic cohort essential plus comfort entitlement kWh",
    "vnm_value_source": "valid authoritative Rs/kWh dual times simulated community PV and battery discharge kWh",
    "unpriced_vnm_intervals": "excluded from eligible community value",
    "real_meter_netting": False,
}
ASSUMPTIONS = {
    "version": CALCULATION_VERSION,
    "synthetic": True,
    "budget_source": "forecast_q50_load_energy_times_household_budget_share",
    "household_budget_share": 0.75,
    "essential_floor_kwh_per_household_day": 1.0,
    "essential_topup_base_kwh_per_household_day": 1.0,
    "essential_topup_need_kwh_per_score_day": 1.5,
    "comfort_base_kwh_per_household_day": 0.5,
    "comfort_flex_kwh_per_household_day": 2.5,
    "holdout_fraction": SETTLEMENT_ASSUMPTIONS["holdout_fraction"],
    "need_score_range": [0.0, 1.0],
    # Comfort use differs between homes for reasons unrelated to their allowance: log-normal spread, no survey behind the figure.
    "comfort_habit_log_sd": 0.6,
    "archetype_distribution": {
        "high_need": 0.15,
        "essential_need": 0.35,
        "standard_need": 0.35,
        "flexible_need": 0.15,
    },
}


def forecast_household_budget_kwh(q50_load_kw, slot_hours=0.25):
    """Return the versioned synthetic household share of day-ahead median feeder energy."""
    if not math.isfinite(slot_hours) or slot_hours <= 0:
        raise ValueError("slot_hours must be finite and positive")
    load = [float(value) for value in q50_load_kw]
    if not all(math.isfinite(value) and value >= 0 for value in load):
        raise ValueError("forecast load must contain finite, non-negative kW values")
    return sum(load) * slot_hours * ASSUMPTIONS["household_budget_share"]


def synthetic_households(dt_id, n_households, seed):
    """Build stable pseudonymous household profiles without storing personal data."""
    if not isinstance(n_households, int) or n_households < 0:
        raise ValueError("n_households must be a non-negative integer")
    profiles = []
    for ordinal in range(n_households):
        identity = hashlib.sha256(f"setushare-id-v1:{dt_id}:{ordinal}".encode()).hexdigest()[:16]
        profile_digest = hashlib.sha256(f"setushare-profile-v1:{seed}:{dt_id}:{ordinal}".encode()).digest()
        profile_seed = int.from_bytes(profile_digest[:7], "big")
        rng = random.Random(profile_seed)
        holdout_hash = hashlib.sha256(f"setushare-holdout-v1:{seed}:{dt_id}:{ordinal}".encode()).digest()
        holdout = int.from_bytes(holdout_hash[:8], "big") / (2 ** 64) < SETTLEMENT_ASSUMPTIONS["holdout_fraction"]
        bucket = rng.random()
        if bucket < 0.15:
            archetype, need_score = "high_need", rng.uniform(0.72, 1.0)
        elif bucket < 0.50:
            archetype, need_score = "essential_need", rng.uniform(0.45, 0.82)
        elif bucket < 0.85:
            archetype, need_score = "standard_need", rng.uniform(0.18, 0.58)
        else:
            archetype, need_score = "flexible_need", rng.uniform(0.0, 0.38)
        profiles.append({
            "household_id": f"hh-{identity}",
            "archetype": archetype,
            "cohort": archetype,
            "need_score": need_score,
            "need_weight": 0.75 + 0.75 * need_score,
            "profile_seed": profile_seed,
            "comfort_habit": rng.lognormvariate(0.0, ASSUMPTIONS["comfort_habit_log_sd"]),
            "holdout": holdout,
            "is_synthetic": True,
        })
    return profiles


def _capped_weighted_allocation(pool_kwh, capacities, weights):
    """Allocate a pool proportionally to weights without exceeding any capacity."""
    allocation = [0.0] * len(capacities)
    remaining = min(max(float(pool_kwh), 0.0), sum(capacities))
    active = [i for i, capacity in enumerate(capacities) if capacity > 0 and weights[i] > 0]
    while remaining > 1e-10 and active:
        weight_total = sum(weights[i] for i in active)
        capped = []
        for i in active:
            share = remaining * weights[i] / weight_total
            room = capacities[i] - allocation[i]
            if share >= room - 1e-12:
                allocation[i] += room
                remaining -= room
                capped.append(i)
        if capped:
            active = [i for i in active if i not in capped]
            continue
        for i in active:
            allocation[i] += remaining * weights[i] / weight_total
        remaining = 0.0
    return allocation


def generate_entitlements(households, target_day, available_budget_kwh, eligible_forecast_gap_kwh=0.0):
    """Allocate essential floors first, then fuzzy essential and comfort allowances."""
    budget = float(available_budget_kwh)
    if not math.isfinite(budget) or budget < 0:
        raise ValueError("available_budget_kwh must be finite and non-negative")
    eligible_gap = float(eligible_forecast_gap_kwh)
    if not math.isfinite(eligible_gap) or eligible_gap < 0:
        raise ValueError("eligible_forecast_gap_kwh must be finite and non-negative")
    ordered = sorted(households, key=lambda profile: profile["household_id"])
    if len({profile["household_id"] for profile in ordered}) != len(ordered):
        raise ValueError("household_id values must be unique within a cohort")
    for profile in ordered:
        score = float(profile["need_score"])
        if not math.isfinite(score) or not 0 <= score <= 1:
            raise ValueError("need_score must be finite and between 0 and 1")

    floor = ASSUMPTIONS["essential_floor_kwh_per_household_day"]
    floor_total = floor * len(ordered)
    if budget + 1e-9 < floor_total:
        raise ValueError(
            f"cohort budget ({budget:.6f} kWh) cannot fund essential floors ({floor_total:.6f} kWh)"
        )

    essential_capacity = [
        ASSUMPTIONS["essential_topup_base_kwh_per_household_day"]
        + ASSUMPTIONS["essential_topup_need_kwh_per_score_day"] * profile["need_score"]
        for profile in ordered
    ]
    essential_weights = [profile["need_weight"] for profile in ordered]
    essential_extra = _capped_weighted_allocation(
        budget - floor_total, essential_capacity, essential_weights
    )
    essential_allocated = floor_total + sum(essential_extra)

    comfort_capacity = [
        ASSUMPTIONS["comfort_base_kwh_per_household_day"]
        + ASSUMPTIONS["comfort_flex_kwh_per_household_day"] * (1.0 - profile["need_score"])
        for profile in ordered
    ]
    comfort_weights = [1.5 - profile["need_score"] for profile in ordered]
    comfort = _capped_weighted_allocation(
        max(0.0, budget - essential_allocated), comfort_capacity, comfort_weights
    )
    comfort_allocated = sum(comfort)
    entitlements = [
        {
            "household_id": profile["household_id"],
            "archetype": profile["archetype"],
            "essential_floor_kwh": floor,
            "essential_kwh": floor + essential_extra[index],
            "comfort_kwh": comfort[index],
            "is_synthetic": True,
            "calculation_version": CALCULATION_VERSION,
        }
        for index, profile in enumerate(ordered)
    ]
    used = essential_allocated + comfort_allocated
    summary = {
        "target_day": target_day.isoformat() if hasattr(target_day, "isoformat") else str(target_day),
        "household_count": len(ordered),
        "available_budget_kwh": budget,
        "eligible_forecast_gap_kwh": eligible_gap,
        "routed_released_kwh": 0.0,
        "essential_allocated_kwh": essential_allocated,
        "comfort_allocated_kwh": comfort_allocated,
        "unallocated_budget_kwh": max(0.0, budget - used),
        "assumptions": dict(ASSUMPTIONS),
        "calculation_version": CALCULATION_VERSION,
        "is_synthetic": True,
    }
    return {"summary": summary, "entitlements": entitlements}


def disaggregate_household_usage(households, entitlements, essential_kwh, comfort_kwh, flex_kwh):
    """Apportion synthetic aggregate tier energy exactly across pseudonymous households."""
    ordered = sorted(households, key=lambda profile: profile["household_id"])
    entitlement_by_id = {row["household_id"]: row for row in entitlements}
    if set(entitlement_by_id) != {profile["household_id"] for profile in ordered}:
        raise ValueError("entitlements must match the synthetic household profiles")
    totals = {name: float(value) for name, value in (
        ("essential_kwh", essential_kwh), ("comfort_kwh", comfort_kwh), ("flex_kwh", flex_kwh)
    )}
    if any(not math.isfinite(value) or value < 0 for value in totals.values()):
        raise ValueError("aggregate usage must be finite and non-negative")
    if not ordered and any(value > 0 for value in totals.values()):
        raise ValueError("cannot apportion non-zero aggregate usage to an empty cohort")

    def split(total, weights):
        if not weights:
            return []
        weight_total = sum(weights)
        if weight_total <= 0:
            weights = [1.0] * len(weights)
            weight_total = float(len(weights))
        parts = [total * weight / weight_total for weight in weights]
        parts[-1] += total - sum(parts)
        return parts

    ess = split(totals["essential_kwh"], [entitlement_by_id[p["household_id"]]["essential_kwh"] for p in ordered])
    comf = split(totals["comfort_kwh"], [p.get("comfort_habit", 1.0) for p in ordered])
    flex = split(totals["flex_kwh"], [p["need_weight"] for p in ordered])
    return [
        {
            "household_id": profile["household_id"],
            "essential_kwh": ess[index],
            "comfort_kwh": comf[index],
            "flex_kwh": flex[index],
            "is_synthetic": True,
        }
        for index, profile in enumerate(ordered)
    ]


def route_released_comfort(entitlements, daily_usage, eligible_gap_kwh, target_day=None):
    """Route unused comfort allowances up to forecast gaps, without adding physical supply."""
    gap = float(eligible_gap_kwh)
    if not math.isfinite(gap) or gap < 0:
        raise ValueError("eligible_gap_kwh must be finite and non-negative")
    releases = []
    for entitlement in sorted(entitlements, key=lambda row: row["household_id"]):
        household_id = entitlement["household_id"]
        used = float(daily_usage.get(household_id, {}).get("comfort_kwh", 0.0))
        if not math.isfinite(used) or used < 0:
            raise ValueError("daily comfort usage must be finite and non-negative")
        released = max(0.0, float(entitlement["comfort_kwh"]) - used)
        releases.append({"household_id": household_id, "released_kwh": released})
    released_total = sum(row["released_kwh"] for row in releases)
    routed_total = min(released_total, gap)
    ratio = routed_total / released_total if released_total > 0 else 0.0
    for row in releases:
        row["routed_kwh"] = row["released_kwh"] * ratio
    if releases and routed_total > 0:
        residual = routed_total - sum(row["routed_kwh"] for row in releases)
        # Rounding can leave a tiny negative residual; the database rejects a negative share.
        releases[-1]["routed_kwh"] = max(0.0, releases[-1]["routed_kwh"] + residual)
    return {
        "source_day": None,
        "target_day": target_day.isoformat() if hasattr(target_day, "isoformat") else target_day,
        "eligible_gap_kwh": gap,
        "released_kwh": released_total,
        "routed_kwh": routed_total,
        "unrouted_kwh": released_total - routed_total,
        "physical_supply_added_kwh": 0.0,
        "is_synthetic": True,
        "calculation_version": CALCULATION_VERSION,
        "households": releases,
    }


def hardship_flags(essential_history):
    """Flag chronic synthetic essential under-use without treating it as misconduct."""
    flags = {}
    window = SETTLEMENT_ASSUMPTIONS["hardship_window_days"]
    minimum = SETTLEMENT_ASSUMPTIONS["hardship_min_days"]
    threshold = SETTLEMENT_ASSUMPTIONS["hardship_underuse_fraction"]
    for household_id, days in essential_history.items():
        recent = sorted(days, key=lambda row: row["target_day"])[-window:]
        if len(recent) < minimum:
            flags[household_id] = False
            continue
        floor = sum(float(row["essential_floor_kwh"]) for row in recent) / len(recent)
        used = sum(float(row["essential_used_kwh"]) for row in recent) / len(recent)
        flags[household_id] = used < floor * threshold
    return flags


def settle_credits(releases, evidence_records, rate_rs_per_kwh, hardship=None):
    """Calculate simulated credits against persisted routed energy and versioned safeguards."""
    evidence = {row["household_id"]: row for row in evidence_records}
    release_ids = {row["household_id"] for row in releases}
    if len(evidence) != len(evidence_records):
        raise ValueError("evidence household_id values must be unique")
    if not set(evidence).issubset(release_ids):
        raise ValueError("evidence contains a household without persisted released energy")
    hardship = hardship or {}
    valid_rate = rate_rs_per_kwh is not None
    if valid_rate:
        rate = float(rate_rs_per_kwh)
        valid_rate = math.isfinite(rate) and rate >= 0
    else:
        rate = 0.0
    if not valid_rate:
        rate = None

    rows = []
    for release in sorted(releases, key=lambda row: row["household_id"]):
        household_id = release["household_id"]
        available = float(release["routed_kwh"])
        if not math.isfinite(available) or available < 0:
            raise ValueError("persisted routed energy must be finite and non-negative")
        record = evidence.get(household_id, {})
        tier = record.get("evidence_tier", "E0")
        if tier not in EVIDENCE_MULTIPLIERS:
            raise ValueError(f"unsupported evidence tier: {tier}")
        claimed = record.get("claimed_released_kwh")
        requested = available if claimed is None else float(claimed)
        if not math.isfinite(requested) or requested < 0:
            raise ValueError("claimed_released_kwh must be finite and non-negative")
        flags = []
        if requested > available * (1.0 + SETTLEMENT_ASSUMPTIONS["claim_overage_tolerance_fraction"]) + 1e-9:
            flags.append("claim_exceeds_persisted_release")
        holdout = bool(release.get("holdout", False))
        accepted = min(requested, available)
        rejected = max(requested - available, 0.0)
        if holdout:
            accepted = 0.0
            rejected = requested
        multiplier = EVIDENCE_MULTIPLIERS[tier]
        raw_credit = accepted * (rate or 0.0) * multiplier if not holdout else 0.0
        capped_credit = min(raw_credit, SETTLEMENT_ASSUMPTIONS["per_household_credit_cap_rs"])
        rows.append({
            "household_id": household_id,
            "requested_kwh": requested,
            "accepted_kwh": accepted,
            "rejected_kwh": rejected,
            "applied_rate_rs_per_kwh": rate,
            "evidence_tier": tier,
            "verification_multiplier": multiplier,
            "holdout": holdout,
            "hardship": bool(hardship.get(household_id, False)),
            "hardship_protected": bool(hardship.get(household_id, False)),
            "anomaly_flags": flags,
            "credit_rs_before_budget_guard": capped_credit,
        })

    routed_total = sum(float(row["routed_kwh"]) for row in releases)
    value_rs = routed_total * SETTLEMENT_ASSUMPTIONS["value_per_routed_kwh_rs"]
    payout_budget_rs = value_rs * SETTLEMENT_ASSUMPTIONS["beta_budget_fraction"]
    candidate_total = sum(row["credit_rs_before_budget_guard"] for row in rows)
    scale = min(1.0, payout_budget_rs / candidate_total) if candidate_total > 0 else 0.0
    for row in rows:
        row["credit_rs"] = math.floor(row["credit_rs_before_budget_guard"] * scale * 100 + 1e-9) / 100
        del row["credit_rs_before_budget_guard"]
    credits_total = sum(row["credit_rs"] for row in rows)
    return {
        "status": "settled" if valid_rate else "unpriced",
        "rate_status": "valid" if valid_rate else "unpriced",
        "applied_rate_rs_per_kwh": rate,
        "accepted_kwh": sum(row["accepted_kwh"] for row in rows),
        "rejected_kwh": sum(row["rejected_kwh"] for row in rows),
        "value_rs": value_rs,
        "beta": SETTLEMENT_ASSUMPTIONS["beta_budget_fraction"],
        "payout_budget_rs": payout_budget_rs,
        "credits_total_rs": credits_total,
        "budget_remaining_rs": max(0.0, payout_budget_rs - credits_total),
        "assumptions": dict(SETTLEMENT_ASSUMPTIONS),
        "calculation_version": SETTLEMENT_VERSION,
        "is_synthetic": True,
        "payments_enabled": False,
        "households": rows,
    }


def additive_coalition_values(marginal_values):
    """Build a complete additive characteristic function from archetype contributions."""
    names = sorted(marginal_values)
    values = {name: float(marginal_values[name]) for name in names}
    if any(not math.isfinite(value) or value < 0 for value in values.values()):
        raise ValueError("marginal_values must be finite and non-negative")
    game = {}
    for mask in range(1 << len(names)):
        coalition = [names[i] for i in range(len(names)) if mask & (1 << i)]
        game[",".join(coalition)] = sum(values[name] for name in coalition)
    return game


def hybrid_nash_shapley_allocation(value_pool_rs, nash_weights, coalition_values):
    """Allocate a value pool with a need-weighted Nash floor and exact Shapley top-up."""
    pool = float(value_pool_rs)
    if not math.isfinite(pool) or pool < 0:
        raise ValueError("value_pool_rs must be finite and non-negative")
    names = sorted(nash_weights)
    weights = {name: float(nash_weights[name]) for name in names}
    if any(not math.isfinite(value) or value < 0 for value in weights.values()):
        raise ValueError("nash_weights must be finite and non-negative")
    weight_total = sum(weights.values())
    if not names or weight_total <= 0:
        return {
            "input_value_rs": pool,
            "distributed_value_rs": 0.0,
            "unallocated_value_rs": pool,
            "nash_floor_rs": 0.0,
            "shapley_topup_rs": 0.0,
            "shapley_values_rs": {},
            "allocations": {},
            "assumptions": dict(ALLOCATION_ASSUMPTIONS),
            "calculation_version": ALLOCATION_VERSION,
            "is_synthetic": True,
        }

    required = set()
    for mask in range(1 << len(names)):
        coalition = [names[i] for i in range(len(names)) if mask & (1 << i)]
        required.add(",".join(coalition))
    if set(coalition_values) != required:
        raise ValueError("coalition_values must define every archetype coalition exactly once")
    game = {key: float(value) for key, value in coalition_values.items()}
    if any(not math.isfinite(value) or value < 0 for value in game.values()):
        raise ValueError("coalition values must be finite and non-negative")
    if abs(game[""]) > 1e-9:
        raise ValueError("empty-coalition value must be zero")

    n = len(names)
    shapley = {name: 0.0 for name in names}
    factorial_n = math.factorial(n)
    for name in names:
        others = [other for other in names if other != name]
        for size in range(n):
            coefficient = math.factorial(size) * math.factorial(n - size - 1) / factorial_n
            for subset in itertools.combinations(others, size):
                before = ",".join(sorted(subset))
                after = ",".join(sorted((*subset, name)))
                shapley[name] += coefficient * (game[after] - game[before])
    if any(value < -1e-9 for value in shapley.values()):
        raise ValueError("coalition game must have non-negative Shapley contributions")
    shapley = {name: max(0.0, value) for name, value in shapley.items()}

    floor_pool = pool * ALLOCATION_ASSUMPTIONS["nash_floor_fraction"]
    topup_pool = pool - floor_pool
    shapley_total = sum(shapley.values())
    use_need_fallback = shapley_total <= 1e-12 and topup_pool > 0
    topup_weights = weights if use_need_fallback else shapley
    topup_weight_total = sum(topup_weights.values())
    allocations = {}
    for name in names:
        floor_share = floor_pool * weights[name] / weight_total
        topup_share = topup_pool * topup_weights[name] / topup_weight_total if topup_weight_total > 0 else 0.0
        allocations[name] = {
            "nash_floor_rs": floor_share,
            "shapley_topup_rs": topup_share,
            "total_rs": floor_share + topup_share,
            "need_weight": weights[name],
            "shapley_value_rs": shapley[name],
        }
    distributed = sum(row["total_rs"] for row in allocations.values())
    return {
        "input_value_rs": pool,
        "distributed_value_rs": distributed,
        "unallocated_value_rs": max(0.0, pool - distributed),
        "nash_floor_rs": sum(row["nash_floor_rs"] for row in allocations.values()),
        "shapley_topup_rs": sum(row["shapley_topup_rs"] for row in allocations.values()),
        "shapley_values_rs": shapley,
        "topup_method": "need_weight_fallback" if use_need_fallback else "shapley",
        "allocations": allocations,
        "assumptions": dict(ALLOCATION_ASSUMPTIONS),
        "calculation_version": ALLOCATION_VERSION,
        "is_synthetic": True,
    }


def virtual_net_metering_allocation(value_pool_rs, entitlement_weights_kwh):
    """Split synthetic community PV/battery value by each archetype's entitlement energy."""
    pool = float(value_pool_rs)
    if not math.isfinite(pool) or pool < 0:
        raise ValueError("value_pool_rs must be finite and non-negative")
    weights = {name: float(value) for name, value in entitlement_weights_kwh.items()}
    if any(not math.isfinite(value) or value < 0 for value in weights.values()):
        raise ValueError("entitlement_weights_kwh must be finite and non-negative")
    total_weight = sum(weights.values())
    if total_weight <= 0:
        shares = {name: 0.0 for name in sorted(weights)}
        distributed = 0.0
    else:
        names = sorted(weights)
        shares = {name: pool * weights[name] / total_weight for name in names}
        if names:
            shares[names[-1]] += pool - sum(shares.values())
        distributed = sum(shares.values())
    return {
        "input_value_rs": pool,
        "distributed_value_rs": distributed,
        "unallocated_value_rs": max(0.0, pool - distributed),
        "entitlement_weights_kwh": weights,
        "allocations_rs": shares,
        "assumptions": dict(ALLOCATION_ASSUMPTIONS),
        "calculation_version": ALLOCATION_VERSION,
        "is_synthetic": True,
    }