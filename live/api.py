"""SetuGrid API: REST + WebSocket + the website and console static files.   uvicorn live.api:app

* Every route is keyed by dt_id and filtered by the caller's role.
* History / bundle / ledger / sweep / economics / results are read from PostgreSQL (no static file).
* WebSocket /ws/dts/{dt_id} pushes each `step` / `forecast` event the instant the worker publishes it (Redis pub/sub).
* Data origin: the DT-meter feed is a SIMULATOR (live/telemetry.py), not hardware - /api/health says so and so does the UI.
"""
from __future__ import annotations
import asyncio, json, os, time
from contextlib import asynccontextmanager
from datetime import date, datetime, time as dtime, timedelta
import hashlib
import redis.asyncio as aredis
from fastapi import Request, Depends, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from typing import Literal
from . import settings, db, common, auth, bundle, setushare
from .ledger import verify_chain

ROOT = os.path.dirname(db.HERE)
DASH = os.path.join(ROOT, "dashboard")
DATA_NOTICE = ("SIMULATED DATA. The DT-meter feed is produced by a simulator standing in for pilot-phase hardware; the DISCOM curtailment "
               "signal is simulated too. No real hardware or DISCOM system is connected. LIVE-1 uses live weather estimates (Open-Meteo) and cuts "
               "recorded at Saharsa in 2017-18; its demand, solar output and battery are modelled.")


class Hub:
    """Fan-out of Redis pub/sub events to the WebSocket clients of each DT."""

    def __init__(self):
        self.subs: dict[str, set[asyncio.Queue]] = {}
        self.last_event_at: dict[str, float] = {}

    def add(self, dt_id):
        q = asyncio.Queue(maxsize=200)
        self.subs.setdefault(dt_id, set()).add(q)
        return q

    def remove(self, dt_id, q):
        self.subs.get(dt_id, set()).discard(q)

    async def run(self, r):
        ps = r.pubsub()
        await ps.psubscribe("events:*")
        async for m in ps.listen():
            if m["type"] != "pmessage":
                continue
            dt_id = m["channel"].split(":", 1)[1]
            self.last_event_at[dt_id] = time.time()
            for q in list(self.subs.get(dt_id, ())):
                if q.full():
                    try:
                        q.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                q.put_nowait(m["data"])


@asynccontextmanager
async def lifespan(app):
    app.state.pool = db.pool()
    app.state.redis = aredis.from_url(settings.REDIS_URL, decode_responses=True)
    app.state.hub = Hub()
    task = asyncio.create_task(app.state.hub.run(app.state.redis))
    yield
    task.cancel()
    app.state.pool.close()


app = FastAPI(title="SetuGrid API", lifespan=lifespan)


def q(fn):
    """Run a DB function with a pooled connection."""
    def run(*a, **k):
        with app.state.pool.connection() as c:
            return fn(c, *a, **k)
    return run


# ------------------------------------------------------------------ auth
class Login(BaseModel):
    username: str
    password: str


class ShareEvidence(BaseModel):
    household_id: str = Field(..., min_length=4, max_length=64)
    evidence_tier: Literal["E0", "E1", "E2"] = "E0"
    claimed_released_kwh: float | None = Field(default=None, ge=0)


class ShareSettlementRequest(BaseModel):
    settlement_period: date
    idempotency_key: str = Field(..., min_length=8, max_length=128)
    evidence: list[ShareEvidence] = Field(default_factory=list)


@app.post("/api/auth/login")
def login(body: Login, request: Request):
    key = (body.username[:64], request.client.host if request.client else "")
    wait = auth.limiter.wait_s(key)
    if wait:
        raise HTTPException(429, "too many wrong passwords", headers={"Retry-After": str(wait)})
    r = auth.authenticate(body.username, body.password)
    if not r:
        auth.limiter.fail(key)
        raise HTTPException(401, "wrong username or password")
    name, u = r
    return dict(token=auth.make_token(name, u), user=dict(username=name, name=u["name"], role=u["role"], dts=u["dts"]))


@app.get("/api/me")
def me(user=Depends(auth.current_user)):
    return dict(username=user["sub"], name=user["name"], role=user["role"], dts=user["dts"])


@app.get("/api/demo-accounts")
def demo_accounts():
    """Listed on the login screen on purpose: these are public DEMO accounts (hard-coded, read-only or scoped)."""
    return [dict(username=k, name=v["name"], role=v["role"], hint=("password shown on the login screen" if k == "viewer" else "see README")) for k, v in settings.DEMO_USERS.items()]


@app.get("/api/health")
async def health():
    out = dict(status="ok", data_origin="simulator", notice=DATA_NOTICE, tick_seconds=settings.TICK_SECONDS, offpeak_tick_seconds=settings.OFFPEAK_TICK_SECONDS)
    try:
        with app.state.pool.connection() as c:
            out["db"] = c.execute("select 1").fetchone()[0] == 1
    except Exception as e:                                       # noqa: BLE001
        out.update(status="degraded", db=False, error=str(e))
    try:
        out["redis"] = bool(await app.state.redis.ping())
        out["clock_speed"] = float(await app.state.redis.get(common.CLOCK_SPEED) or 1.0)
    except Exception:                                            # noqa: BLE001
        out.update(status="degraded", redis=False)
    out["seconds_since_last_event"] = {k: round(time.time() - v, 1) for k, v in app.state.hub.last_event_at.items()}
    return out


# ------------------------------------------------------------------ DT discovery + per-DT data
def _live_stamp(c, dt_id):
    _, clock = bundle.current_window(c, dt_id)
    return clock


@app.get("/api/dts")
def list_dts(user=Depends(auth.current_user)):
    with app.state.pool.connection() as c:
        ids = [r[0] for r in c.execute("select dt_id from dts order by dt_id")]
        out = []
        for i in ids:
            if not auth.can_see(user, i):
                continue
            row = bundle.dt_row(c, i)
            if row["config"].get("live") and not c.execute("select 1 from readings where dt_id=%s limit 1", (i,)).fetchone():
                continue                                       # no weather received yet, so there is nothing to show
            out.append(dict(dt_id=i, name=row["name"], kva=row["kva"], n_households=row["n_households"], n_shops=row["n_shops"], pv_kwp=row["pv_kwp"],
                            scenario=row["scenario"], installed_battery_kwh=row["battery_kwh"], blurb=row["blurb"], clock=_live_stamp(c, i), simulated=True))
        return out


@app.get("/api/dts/{dt_id}/bundle")
def get_bundle(dt_id: str, user=Depends(auth.require_dt)):
    with app.state.pool.connection() as c:
        b = bundle.day_bundle(c, dt_id)
    if b is None:
        raise HTTPException(404, "unknown dt_id")
    return b


@app.get("/api/dts/{dt_id}/history")
def history(dt_id: str, ts_from: datetime | None = Query(None, alias="from"), ts_to: datetime | None = Query(None, alias="to"),
            size: int | None = None, limit: int = Query(2000, le=20000), source: str = "simulator", user=Depends(auth.require_dt)):
    """Readings (and, if size is given, battery state) for a DT and time range - used for the initial chart load."""
    with app.state.pool.connection() as c:
        if ts_to is None:
            r = c.execute("select max(ts) from readings where dt_id=%s and source=%s", (dt_id, source)).fetchone()[0]
            if r is None:
                raise HTTPException(404, f"no {source} readings for {dt_id}")
            ts_to = r
        if ts_from is None:
            ts_from = ts_to - timedelta(hours=24)
        rows = c.execute("select ts,load_kw,solar_kw,voltage_pu,grid_up,slot,epoch from readings where dt_id=%s and source=%s and ts>=%s and ts<=%s order by ts limit %s",
                         (dt_id, source, ts_from, ts_to, limit)).fetchall()
        out = dict(dt_id=dt_id, source=source, ts_from=ts_from.isoformat(), ts_to=ts_to.isoformat(),
                   readings=[dict(ts=r[0].isoformat(), load_kw=r[1], solar_kw=r[2], voltage_pu=r[3], grid_up=r[4], slot=r[5], epoch=r[6]) for r in rows])
        if size is not None:
            bs = c.execute("select ts,soc_kwh,batt_kw,reserve_kwh,grid_kw,unserved_kw,crit_unserved_kw,dt_loading,v_min_pu,source from battery_state "
                           "where dt_id=%s and battery_kwh=%s and ts>=%s and ts<=%s order by ts limit %s", (dt_id, size, ts_from, ts_to, limit)).fetchall()
            out["battery_state"] = [dict(ts=r[0].isoformat(), soc_kwh=r[1], batt_kw=r[2], reserve_kwh=r[3], grid_kw=r[4], unserved_kw=r[5], crit_unserved_kw=r[6],
                                         dt_loading=r[7], v_min_pu=r[8], source=r[9]) for r in bs]
        return out


@app.get("/api/dts/{dt_id}/forecast")
def forecast(dt_id: str, day: str | None = None, user=Depends(auth.require_dt)):
    with app.state.pool.connection() as c:
        if day is None:
            row = c.execute("select issued_ts,target_day,bands,regime_kc_hat,prob_any_gap,curtailment from forecasts where dt_id=%s order by target_day desc limit 1", (dt_id,)).fetchone()
        else:
            row = c.execute("select issued_ts,target_day,bands,regime_kc_hat,prob_any_gap,curtailment from forecasts where dt_id=%s and target_day=%s", (dt_id, day)).fetchone()
        if not row:
            raise HTTPException(404, "no forecast")
        g = c.execute("select likely_kwh,p80_kwh,p90_kwh,net_of_battery from gap_at_risk where dt_id=%s and ts=%s and kind='day_ahead'", (dt_id, row[0])).fetchone()
        return dict(issued_ts=row[0].isoformat(), target_day=str(row[1]), bands=row[2], regime_kc_hat=row[3], prob_any_gap=row[4], curtailment=row[5],
                    gap_at_risk=None if not g else dict(likely=g[0], p80=g[1], p90=g[2], net_of_battery=g[3]))


def _share_hardship_flags(conn, dt_id, end_day):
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


@app.get("/api/dts/{dt_id}/entitlements")
def entitlements(dt_id: str, target_day: date = Query(...), user=Depends(auth.require_dt)):
    """Read simulated household entitlements, usage and safeguards for an authorized DT."""
    day_start = datetime.combine(target_day, dtime.min, tzinfo=settings.IST)
    day_end = day_start + timedelta(days=1)
    hardship_end = target_day - timedelta(days=1)
    with app.state.pool.connection() as c:
        summary = c.execute(
            "select household_count,available_budget_kwh,eligible_forecast_gap_kwh,routed_released_kwh,essential_allocated_kwh,"
            "comfort_allocated_kwh,unallocated_budget_kwh,assumptions,calculation_version "
            "from share_entitlement_days where dt_id=%s and target_day=%s",
            (dt_id, target_day),
        ).fetchone()
        if not summary:
            raise HTTPException(404, "no entitlement set for target_day")
        households = c.execute(
            "select h.household_id,h.archetype,h.cohort,h.need_score,h.holdout,e.essential_floor_kwh,e.essential_kwh,e.comfort_kwh,"
            "coalesce(u.essential_used_kwh,0),coalesce(u.comfort_used_kwh,0),coalesce(u.flex_used_kwh,0),"
            "coalesce(r.released_kwh,0),coalesce(r.routed_kwh,0),coalesce(b.credit_balance_rs,0) "
            "from share_entitlements e join share_households h on h.dt_id=e.dt_id and h.household_id=e.household_id "
            "left join (select household_id,sum(essential_kwh) essential_used_kwh,sum(comfort_kwh) comfort_used_kwh,sum(flex_kwh) flex_used_kwh "
            "from share_usage where dt_id=%s and target_day=%s group by household_id) u on u.household_id=e.household_id "
            "left join (select household_id,sum(released_kwh) released_kwh,sum(routed_kwh) routed_kwh from share_released_energy "
            "where dt_id=%s and source_day=%s group by household_id) r on r.household_id=e.household_id "
            "left join (select household_id,sum(credit_rs) credit_balance_rs from share_credit_journal where dt_id=%s group by household_id) b "
            "on b.household_id=e.household_id where e.dt_id=%s and e.target_day=%s order by h.household_id",
            (dt_id, target_day, dt_id, target_day, dt_id, dt_id, target_day),
        ).fetchall()
        hardship = _share_hardship_flags(c, dt_id, hardship_end) if households else {}
        anomaly_rows = c.execute(
            "select household_id,anomaly_flags from share_credit_journal where dt_id=%s and settlement_period=%s and anomaly_flags <> '[]'::jsonb",
            (dt_id, target_day),
        ).fetchall()
        anomalies = {}
        for household_id, flags in anomaly_rows:
            anomalies.setdefault(household_id, []).extend(flags or [])
        rates = c.execute(
            "select ts,shadow_price_rs_per_kwh,status from share_price_intervals where dt_id=%s and is_authoritative=true "
            "and ts >= %s and ts < %s order by ts",
            (dt_id, day_start, day_end),
        ).fetchall()
        allocation_rows = c.execute(
            "select allocation_type,input_value_rs,distributed_value_rs,unallocated_value_rs,allocations,assumptions,calculation_version "
            "from share_value_allocations where dt_id=%s and source_day=%s order by allocation_type",
            (dt_id, target_day),
        ).fetchall()
        release = c.execute(
            "select target_day,eligible_gap_kwh,released_kwh,routed_kwh,unrouted_kwh,physical_supply_added_kwh "
            "from share_release_days where dt_id=%s and source_day=%s",
            (dt_id, target_day),
        ).fetchone()
        settlement = c.execute(
            "select id,status,rate_status,applied_rate_rs_per_kwh,accepted_kwh,rejected_kwh,credits_total_rs,budget_remaining_rs "
            "from share_settlements where dt_id=%s and settlement_period=%s",
            (dt_id, target_day),
        ).fetchone()
        evidence_rows = c.execute(
            "select distinct on (household_id) household_id,evidence_tier from share_credit_journal "
            "where dt_id=%s and settlement_period=%s order by household_id,created_at desc",
            (dt_id, target_day),
        ).fetchall()
        evidence_by_id = {row[0]: row[1] for row in evidence_rows}
    household_rows = [
        dict(
            household_id=row[0], archetype=row[1], cohort=row[2], need_score=row[3], holdout=row[4],
            hardship=bool(hardship.get(row[0], False)), essential_floor_kwh=row[5], essential_entitlement_kwh=row[6],
            comfort_entitlement_kwh=row[7], essential_used_kwh=row[8], comfort_used_kwh=row[9], flex_used_kwh=row[10],
            released_comfort_kwh=row[11], routed_comfort_kwh=row[12], credit_balance_rs=row[13],
            evidence_tier=evidence_by_id.get(row[0]), anomaly_flags=anomalies.get(row[0], []), is_synthetic=True,
        )
        for row in households
    ]
    return dict(
        dt_id=dt_id, target_day=target_day.isoformat(), simulated=True, assumptions=summary[7],
        calculation_version=summary[8],
        budget=dict(available_kwh=summary[1], essential_allocated_kwh=summary[4], comfort_allocated_kwh=summary[5],
                    unallocated_kwh=summary[6]),
        routing=dict(eligible_forecast_gap_kwh=summary[2], routed_released_kwh=summary[3], physical_supply_added_kwh=0.0),
        shadow_price_intervals=[dict(ts=row[0].isoformat(), rs_per_kwh=row[1], status=row[2]) for row in rates],
        allocation={row[0]: dict(input_value_rs=row[1], distributed_value_rs=row[2], unallocated_value_rs=row[3],
                                 allocations=row[4], assumptions=row[5], calculation_version=row[6])
                    for row in allocation_rows},
        release=None if not release else dict(target_day=release[0].isoformat() if release[0] else None,
            eligible_gap_kwh=release[1], released_kwh=release[2], routed_kwh=release[3], unrouted_kwh=release[4],
            physical_supply_added_kwh=release[5]),
        settlement=None if not settlement else dict(id=settlement[0], status=settlement[1], rate_status=settlement[2],
            applied_rate_rs_per_kwh=settlement[3], accepted_kwh=settlement[4], rejected_kwh=settlement[5],
            credits_total_rs=settlement[6], budget_remaining_rs=settlement[7]),
        safeguards=dict(hardship_households=sum(bool(row["hardship"]) for row in household_rows),
                        holdout_households=sum(bool(row["holdout"]) for row in household_rows),
                        anomaly_households=sum(bool(row["anomaly_flags"]) for row in household_rows)),
        households=household_rows,
    )


@app.post("/api/dts/{dt_id}/share/settle")
def settle_share(dt_id: str, body: ShareSettlementRequest, user=Depends(auth.require_operator_dt)):
    """Settle simulated routed releases once; no real payments are made."""
    evidence = [row.model_dump() for row in body.evidence]
    if len({row["household_id"] for row in evidence}) != len(evidence):
        raise HTTPException(422, "evidence household_id values must be unique")
    evidence.sort(key=lambda row: row["household_id"])
    request_payload = dict(settlement_period=body.settlement_period.isoformat(), evidence=evidence)
    request_hash = hashlib.sha256(json.dumps(request_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    with app.state.pool.connection() as c:
        with c.transaction():
            inserted = c.execute(
                "insert into share_settlements(dt_id,settlement_period,idempotency_key,request_hash,requested_by,requested_role,calculation_version) "
                "values (%s,%s,%s,%s,%s,%s,%s) on conflict do nothing returning id",
                (dt_id, body.settlement_period, body.idempotency_key, request_hash, user["sub"], user["role"], setushare.SETTLEMENT_VERSION),
            ).fetchone()
            if not inserted:
                previous = c.execute(
                    "select idempotency_key,request_hash,response from share_settlements where dt_id=%s "
                    "and (idempotency_key=%s or settlement_period=%s) order by (idempotency_key=%s) desc limit 1",
                    (dt_id, body.idempotency_key, body.settlement_period, body.idempotency_key),
                ).fetchone()
                if not previous:
                    raise HTTPException(409, "idempotency key is being processed")
                if previous[0] != body.idempotency_key:
                    raise HTTPException(409, "settlement_period was already settled with another idempotency key")
                if previous[1] != request_hash:
                    raise HTTPException(409, "idempotency key was already used with a different request")
                return previous[2]
            settlement_id = inserted[0]
            release_summary = c.execute(
                "select target_day,eligible_gap_kwh,released_kwh,routed_kwh,unrouted_kwh from share_release_days "
                "where dt_id=%s and source_day=%s",
                (dt_id, body.settlement_period),
            ).fetchone()
            if not release_summary:
                raise HTTPException(404, "no released-energy record for settlement_period")
            target_day, eligible_gap, released_kwh, routed_kwh, unrouted_kwh = release_summary
            releases = c.execute(
                "select r.household_id,r.routed_kwh,h.holdout from share_released_energy r "
                "join share_households h on h.dt_id=r.dt_id and h.household_id=r.household_id "
                "where r.dt_id=%s and r.source_day=%s order by r.household_id",
                (dt_id, body.settlement_period),
            ).fetchall()
            release_records = [dict(household_id=row[0], routed_kwh=float(row[1]), holdout=bool(row[2])) for row in releases]
            unknown = {row["household_id"] for row in evidence} - {row["household_id"] for row in release_records}
            if unknown:
                raise HTTPException(422, "evidence references a household without persisted released energy")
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
            hardship = _share_hardship_flags(c, dt_id, body.settlement_period)
            result = setushare.settle_credits(release_records, evidence, rate, hardship)
            archetype_rows = c.execute(
                "select h.archetype,sum(h.need_weight),coalesce(sum(r.routed_kwh),0) from share_households h "
                "left join share_released_energy r on r.dt_id=h.dt_id and r.household_id=h.household_id and r.source_day=%s "
                "where h.dt_id=%s group by h.archetype order by h.archetype",
                (body.settlement_period, dt_id),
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
                dt_id=dt_id, settlement_id=settlement_id, idempotency_key=body.idempotency_key,
                settlement_period=body.settlement_period.isoformat(), target_day=target_day.isoformat() if target_day else None,
                released_kwh=released_kwh, routed_kwh=routed_kwh, unrouted_kwh=unrouted_kwh,
                eligible_forecast_gap_kwh=eligible_gap, rate_observations=rate_observations,
                allocations=allocations, **result,
            )
            db.executemany(c,
                "insert into share_credit_journal(dt_id,settlement_id,settlement_period,target_day,household_id,requested_kwh,accepted_kwh,rejected_kwh,"
                "applied_rate_rs_per_kwh,evidence_tier,verification_multiplier,credit_rs,holdout,hardship,anomaly_flags,idempotency_key,calculation_version,is_synthetic) "
                "values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true)",
                [(dt_id, settlement_id, body.settlement_period, target_day, row["household_id"], row["requested_kwh"], row["accepted_kwh"],
                  row["rejected_kwh"], row["applied_rate_rs_per_kwh"], row["evidence_tier"], row["verification_multiplier"], row["credit_rs"],
                  row["holdout"], row["hardship"], db.J(row["anomaly_flags"]), body.idempotency_key, result["calculation_version"])
                 for row in result["households"]],
            )
            for allocation_type, allocation in allocations.items():
                c.execute(
                    "insert into share_value_allocations(settlement_id,dt_id,source_day,target_day,allocation_type,input_value_rs,distributed_value_rs,"
                    "unallocated_value_rs,allocations,assumptions,calculation_version,is_synthetic) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true) "
                    "on conflict (settlement_id,allocation_type) do update set target_day=excluded.target_day,input_value_rs=excluded.input_value_rs,"
                    "distributed_value_rs=excluded.distributed_value_rs,unallocated_value_rs=excluded.unallocated_value_rs,allocations=excluded.allocations,"
                    "assumptions=excluded.assumptions,calculation_version=excluded.calculation_version,is_synthetic=true",
                    (settlement_id, dt_id, body.settlement_period, target_day, allocation_type, allocation["input_value_rs"],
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


@app.get("/api/dts/{dt_id}/ledger")
def ledger(dt_id: str, size: int | None = None, limit: int = Query(200, le=2000), chain: str = "live", user=Depends(auth.require_dt)):
    with app.state.pool.connection() as c:
        size = size or bundle.dt_row(c, dt_id)["battery_kwh"]
        rows = c.execute("select seq,ts,record,prev_hash,hash from mv_ledger where dt_id=%s and battery_kwh=%s and chain=%s order by seq desc limit %s",
                         (dt_id, size, chain, limit)).fetchall()
        return dict(dt_id=dt_id, battery_kwh=size, chain=chain, rows=[dict(seq=r[0], ts=r[1].isoformat(), record=r[2], prev_hash=r[3], hash=r[4]) for r in rows])


@app.get("/api/dts/{dt_id}/ledger/verify")
def ledger_verify(dt_id: str, size: int | None = None, chain: str = "live", user=Depends(auth.require_dt)):
    with app.state.pool.connection() as c:
        size = size or bundle.dt_row(c, dt_id)["battery_kwh"]
        ok, n, bad = verify_chain(c, dt_id, size, chain)
        return dict(dt_id=dt_id, battery_kwh=size, chain=chain, ok=ok, rows=n, first_bad_seq=bad)


@app.get("/api/dts/{dt_id}/state")
async def state(dt_id: str, user=Depends(auth.require_dt)):
    """Last event the worker published for this DT (REST fallback when the WebSocket is unavailable)."""
    raw = await app.state.redis.get(common.LATEST.format(dt=dt_id))
    if not raw:
        raise HTTPException(404, "no live event yet")
    return JSONResponse(json.loads(raw))


# ------------------------------------------------------------------ static results (served from the DB)
@app.get("/api/results")
def results(user=Depends(auth.current_user)):
    """Everything the old data.js held that is not per-DT: meta, targets, limitations, assumptions, main matrix, phase outputs."""
    with app.state.pool.connection() as c:
        rows = c.execute("select key, value from static_results where key not like 'run_set_info:%%' and key <> 'economics_by_size' and key <> 'results_json_sections'").fetchall()
        out = {k: v for k, v in rows}
        out["sizes"] = {str(b): d for b, d in c.execute("select battery_kwh, data from battery_sweep order by battery_kwh")}
        return out


@app.get("/api/sweep")
def sweep(user=Depends(auth.current_user)):
    with app.state.pool.connection() as c:
        return {str(b): d for b, d in c.execute("select battery_kwh, data from battery_sweep order by battery_kwh")}


@app.get("/api/economics")
def economics(battery_kwh: int | None = None, user=Depends(auth.current_user)):
    with app.state.pool.connection() as c:
        sizes = {str(b): d for b, d in c.execute("select battery_kwh, data from battery_sweep order by battery_kwh")}
        assum = c.execute("select value from static_results where key='assumptions'").fetchone()[0]
        voll = c.execute("select value from static_results where key='voll'").fetchone()[0]
        per_size = {b: dict(bcr_central=d["bcr_central"], bcr_conservative=d["bcr_conservative"], marginal_bcr=d["marginal_bcr"], cost=d["cost"], funding_stack=d["funding_stack"],
                            benefit_rs_day=d["benefit_rs_day"], avoided_unserved_kwh_day=d["avoided_unserved_kwh_day"]) for b, d in sizes.items()}
        if battery_kwh is not None:
            if str(battery_kwh) not in per_size:
                raise HTTPException(404, "battery size not in the sweep")
            per_size = {str(battery_kwh): per_size[str(battery_kwh)]}
        return dict(assumptions=assum["economics"], voll_rs_per_kwh=voll, by_battery_kwh=per_size)


@app.get("/api/runs")
def runs(run_set: str, config: str | None = None, user=Depends(auth.current_user)):
    with app.state.pool.connection() as c:
        if config:
            rows = c.execute("select config,scenario,metrics from run_results where run_set=%s and config=%s", (run_set, config)).fetchall()
        else:
            rows = c.execute("select config,scenario,metrics from run_results where run_set=%s", (run_set,)).fetchall()
        cmp_ = {n: d for n, d in c.execute("select name,data from run_comparisons where run_set=%s", (run_set,))}
        return dict(run_set=run_set, results=[dict(config=r[0], scenario=r[1], metrics=r[2]) for r in rows], comparisons=cmp_)


# ------------------------------------------------------------------ admin: demo clock (DISCOM operator only)
class Clock(BaseModel):
    speed: float


@app.get("/api/admin/clock")
async def get_clock(user=Depends(auth.current_user)):
    return dict(speed=float(await app.state.redis.get(common.CLOCK_SPEED) or 1.0))


@app.post("/api/admin/clock")
async def set_clock(body: Clock, user=Depends(auth.require_discom)):
    if not (0 <= body.speed <= 50):
        raise HTTPException(400, "speed must be between 0 (pause) and 50")
    await app.state.redis.set(common.CLOCK_SPEED, body.speed)
    return dict(speed=body.speed)


# ------------------------------------------------------------------ WebSocket
@app.websocket("/ws/dts/{dt_id}")
async def ws_dt(ws: WebSocket, dt_id: str):
    user = await auth.ws_user(ws)
    if user is None or not auth.can_see(user, dt_id):
        await ws.close(code=4401 if user is None else 4403)
        return
    await ws.accept(subprotocol="bearer")
    hub: Hub = app.state.hub
    queue = hub.add(dt_id)                                    # subscribe BEFORE reading `latest` so no event is missed
    try:
        latest = await app.state.redis.get(common.LATEST.format(dt=dt_id))
        await ws.send_text(json.dumps(dict(type="hello", dt_id=dt_id, data_origin="simulator", notice=DATA_NOTICE, latest=json.loads(latest) if latest else None)))

        async def pump():
            while True:
                await ws.send_text(await queue.get())

        async def listen():                                    # keeps the connection healthy; answers client pings
            while True:
                t = await ws.receive_text()
                if t == "ping":
                    await ws.send_text('{"type":"pong"}')

        done, pending = await asyncio.wait([asyncio.create_task(pump()), asyncio.create_task(listen())], return_when=asyncio.FIRST_COMPLETED)
        for p in pending:
            p.cancel()
    except WebSocketDisconnect:
        pass
    finally:
        hub.remove(dt_id, queue)


# ------------------------------------------------------------------ the console (static files) - mounted last
if os.path.isdir(DASH):
    app.mount("/", StaticFiles(directory=DASH, html=True), name="console")
