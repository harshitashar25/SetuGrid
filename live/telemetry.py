"""SIMULATED DT-meter feed.  >>> This is a simulator, not hardware. <<<

Stands in for the DT meter / edge gateway that would be installed during the pilot phase described in the PRD. It
turns the batch prototype's synthetic generator (same models, same scenarios) into a long-running async process that
emits ONE reading per DT per simulated 15-minute step on a configurable demo clock, writes each reading to the
`readings` table, and publishes it to a Redis stream keyed by dt_id (`readings:<dt_id>`) plus a pub/sub event.

What real hardware would add (not faked here): a metering/comms stack, real telemetry quality problems (gaps, drift,
clock skew), authenticated device identity, and a data-sharing agreement with the DISCOM for the DT meter feed.
The DISCOM curtailment announcements the controller consumes are likewise simulated.

Run:  python -m live.telemetry
"""
from __future__ import annotations
import asyncio, json, signal, sys, time
from datetime import datetime, timedelta
import psycopg
import redis.asyncio as aredis
from . import settings, db, common, live_feed
from setugrid.config import SLOTS_PER_DAY as N, EVENING_START, EVENING_END

STOP = asyncio.Event()


def tick_seconds(slot):
    return settings.TICK_SECONDS if EVENING_START <= slot < EVENING_END else settings.OFFPEAK_TICK_SECONDS


async def next_epoch_state(conn, dt_id):
    """Epoch number and origin (simulated midnight) for a (re)start: continue after whatever the DB already holds."""
    cur = await conn.execute("select coalesce(max(epoch),-1), max(ts) from readings where dt_id=%s and source='simulator'", (dt_id,))
    last_epoch, last_ts = await cur.fetchone()
    if last_ts is None:
        return 0, settings.SIM_ORIGIN
    nxt_midnight = (last_ts.astimezone(settings.IST).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1))
    return last_epoch + 1, max(nxt_midnight, settings.SIM_ORIGIN)


async def run_dt(dt, aconn, r):
    dt_id = dt["dt_id"]
    epoch, origin = await next_epoch_state(aconn, dt_id)
    first = True
    while not STOP.is_set():
        t0 = time.time()
        data = await asyncio.to_thread(common.build_epoch_data, dt, epoch)
        print(f"[{dt_id}] epoch {epoch}: dataset built in {time.time() - t0:.1f}s, origin {origin.isoformat()}", flush=True)
        for d in range(settings.EPOCH_DAYS):
            for s in range(N):
                if STOP.is_set():
                    return
                backfill = first and d == 0 and s < dt["start_slot"]
                rd = common.reading_from_data(dt, data, d, s)
                ts = db.slot_ts(origin, d, s)
                comps_json = json.dumps(rd["components"])
                await aconn.execute(
                    "insert into readings(dt_id,ts,load_kw,solar_kw,voltage_pu,grid_up,components,epoch,day_idx,slot,source) "
                    "values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'simulator') on conflict (dt_id,ts) do nothing",
                    (dt_id, ts, rd["load_kw"], rd["solar_kw"], rd["voltage_pu"], rd["grid_up"], comps_json, epoch, d, s))
                msg = dict(type="reading", dt_id=dt_id, epoch=epoch, day=d, slot=s, ts=ts.isoformat(),
                           origin=origin.isoformat(), clock=f"{s // 4:02d}:{(s % 4) * 15:02d}", backfill=backfill, **rd)
                payload = json.dumps(msg)
                await r.xadd(common.STREAM.format(dt=dt_id), {"d": payload}, maxlen=20000, approximate=True)
                if not backfill:
                    await r.publish(common.EVENTS.format(dt=dt_id), payload)
                    print(f"[{dt_id}] e{epoch} d{d} {msg['clock']}  load={rd['load_kw']:7.1f} kW  solar={rd['solar_kw']:6.1f} kW  "
                          f"V={'  out ' if rd['voltage_pu'] is None else format(rd['voltage_pu'], '.4f')}  grid={'up ' if rd['grid_up'] else 'OUT'}  -> readings + {common.STREAM.format(dt=dt_id)}", flush=True)
                    speed = float(await r.get(common.CLOCK_SPEED) or 1.0)
                    while speed <= 0 and not STOP.is_set():          # paused from the operator console
                        await asyncio.sleep(0.5)
                        speed = float(await r.get(common.CLOCK_SPEED) or 1.0)
                    await asyncio.sleep(tick_seconds(s) / max(speed, 1e-3))
                else:
                    await asyncio.sleep(0)
        first = False
        epoch += 1
        origin = origin + timedelta(days=settings.EPOCH_DAYS)


async def wait_until(ts):
    """False if the service is stopping."""
    while not STOP.is_set():
        left = (ts - datetime.now(settings.IST)).total_seconds()
        if left <= 0:
            return True
        await asyncio.sleep(min(left, 1.0))
    return False


async def run_live(dt, aconn, r):
    """One reading every real 15 minutes with live weather. After a break, the missed slots of today are filled in from the same source."""
    dt_id = dt["dt_id"]
    while not STOP.is_set():
        epoch = live_feed.epoch_of(datetime.now(settings.IST))
        origin = live_feed.origin_of(epoch)
        try:
            weather = await asyncio.to_thread(live_feed.snapshot, dt, epoch)
        except live_feed.WeatherUnavailable as e:
            print(f"[{dt_id}] {e}; trying again in a minute", flush=True)
            await wait_until(datetime.now(settings.IST) + timedelta(seconds=60)); continue
        data = await asyncio.to_thread(live_feed.build, dt, epoch, weather)
        cuts_from = live_feed.recorded_date(origin.date()).isoformat()
        cur = await aconn.execute("select coalesce(max(slot),-1) from readings where dt_id=%s and epoch=%s and source='simulator'", (dt_id, epoch))
        got, got_at = None, None
        for s in range((await cur.fetchone())[0] + 1, N):
            ts = db.slot_ts(origin, 0, s)
            if not await wait_until(ts):
                return
            late = datetime.now(settings.IST) - ts >= timedelta(minutes=settings.SLOT_MIN)
            if got is None or not late:
                try:
                    got = await asyncio.to_thread(live_feed.fetch, dt["live"]["site"]); got_at = datetime.now(settings.IST).isoformat(timespec="seconds")
                except live_feed.WeatherUnavailable as e:
                    got = {}; print(f"[{dt_id}] {e}; using this morning's forecast", flush=True)
            ghi, temp, status = live_feed.weather_for(got, ts, weather, s)
            d = settings.N_WARM
            data["tamb"][d][s], data["pv"][d][s] = temp, live_feed.pv_kw(dt["feeder"], ghi, temp)
            rd = common.reading_from_data(dt, data, 0, s)
            info = dict(sun_w_m2=ghi, temp_c=temp, status=status, fetched_at=got_at if status == "live" else weather["fetched_at"], source=live_feed.SOURCE,
                        cuts_from=cuts_from, solar_kw=rd["solar_kw"])
            await aconn.execute(
                "insert into readings(dt_id,ts,load_kw,solar_kw,voltage_pu,grid_up,components,epoch,day_idx,slot,source,live) "
                "values (%s,%s,%s,%s,%s,%s,%s,%s,0,%s,'simulator',%s) on conflict (dt_id,ts) do nothing",
                (dt_id, ts, rd["load_kw"], rd["solar_kw"], rd["voltage_pu"], rd["grid_up"], json.dumps(rd["components"]), epoch, s, json.dumps(info)))
            payload = json.dumps(dict(type="reading", dt_id=dt_id, epoch=epoch, day=0, slot=s, ts=ts.isoformat(), origin=origin.isoformat(),
                                      clock=f"{s // 4:02d}:{(s % 4) * 15:02d}", backfill=late, live=info, **rd))
            await r.xadd(common.STREAM.format(dt=dt_id), {"d": payload}, maxlen=20000, approximate=True)
            if not late:
                await r.publish(common.EVENTS.format(dt=dt_id), payload)
                print(f"[{dt_id}] {ts:%d %b %H:%M} sun={ghi:.0f} W/m2 temp={temp:.1f} C ({status}, {live_feed.SOURCE}) load={rd['load_kw']:.1f} solar={rd['solar_kw']:.1f} grid={'up' if rd['grid_up'] else 'OUT'}", flush=True)
        if not await wait_until(origin + timedelta(days=1)):
            return


async def main():
    await asyncio.to_thread(db.wait_for_db)
    r = aredis.from_url(settings.REDIS_URL, decode_responses=True)
    with db.connect() as c:
        dts = common.load_dts(c)
    if not dts:
        sys.exit("no DTs in the database - run `python -m live.migrate_static` first")
    if not settings.LIVE_WEATHER:
        dts = {k: v for k, v in dts.items() if not v["live"]}
    only = [x for x in (sys.argv[1:] or []) if x in dts]
    ids = only or list(dts)
    print(f"SIMULATED DT-meter feed (not hardware) for {ids}; tick {settings.TICK_SECONDS}s evening / {settings.OFFPEAK_TICK_SECONDS}s off-peak", flush=True)
    conns = {i: await psycopg.AsyncConnection.connect(settings.DATABASE_URL, autocommit=True) for i in ids}
    loop = asyncio.get_running_loop()
    for sg in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sg, STOP.set)
        except NotImplementedError:
            pass
    await asyncio.gather(*((run_live if dts[i]["live"] else run_dt)(dts[i], conns[i], r) for i in ids))


if __name__ == "__main__":
    asyncio.run(main())
