"""Small psycopg3 helpers shared by the migration, telemetry, worker and API."""
import json, os, time
from datetime import timedelta
import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from . import settings

HERE = os.path.dirname(os.path.abspath(__file__))


def connect(**kw):
    return psycopg.connect(settings.DATABASE_URL, **kw)


def executemany(conn, query, params):
    with conn.cursor() as cur:
        return cur.executemany(query, params)


def wait_for_db(timeout=60):
    t0 = time.time()
    while True:
        try:
            with connect() as c:
                c.execute("select 1")
            return
        except Exception as e:                       # noqa: BLE001
            if time.time() - t0 > timeout:
                raise
            time.sleep(1.0)


def apply_schema(conn):
    conn.execute(open(os.path.join(HERE, "schema.sql")).read())
    conn.commit()


def pool(min_size=1, max_size=8):
    return ConnectionPool(settings.DATABASE_URL, min_size=min_size, max_size=max_size, open=True, kwargs={"autocommit": True})


def slot_ts(origin, day_idx, slot):
    """Simulated wall-clock time of (day, slot) given an epoch origin (midnight of the epoch's first day)."""
    return origin + timedelta(days=day_idx, minutes=settings.SLOT_MIN * slot)


def J(x):
    # numpy scalars/arrays (e.g. int64 from the forecaster) are not JSON-serialisable by default; use the shared encoder
    return Jsonb(x, dumps=dumps)


def dumps(o):
    return json.dumps(o, default=_jd, separators=(",", ":"))


def _jd(o):
    import numpy as np
    if isinstance(o, (np.floating, np.integer)):
        return o.item()
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, (np.bool_,)):
        return bool(o)
    return str(o)
