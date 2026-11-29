"""SetuGrid API: REST + WebSocket + the console's static files.   uvicorn live.api:app

* Every route is keyed by dt_id and filtered by the caller's role.
* History / bundle / ledger / sweep / economics / results are read from PostgreSQL (no static file).
* WebSocket /ws/dts/{dt_id} pushes each `step` / `forecast` event the instant the worker publishes it (Redis pub/sub).
* Data origin: the DT-meter feed is a SIMULATOR (live/telemetry.py), not hardware - /api/health says so and so does the UI.
"""
from __future__ import annotations
import asyncio, json, os, time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
import redis.asyncio as aredis
from fastapi import Depends, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from . import settings, db, common, auth, bundle
from .ledger import verify_chain

ROOT = os.path.dirname(db.HERE)
DASH = os.path.join(ROOT, "dashboard")
DATA_NOTICE = ("SIMULATED DATA. The DT-meter feed is produced by a simulator standing in for pilot-phase hardware; the DISCOM curtailment "
               "signal is simulated too. No real hardware or DISCOM system is connected.")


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


@app.post("/api/auth/login")
def login(body: Login):
    r = auth.authenticate(body.username, body.password)
    if not r:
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
    await ws.accept()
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
