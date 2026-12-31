"""The neighbourhood that runs on the real clock with live weather.

  LIVE  weather : sunshine and temperature now at the site, from the Open-Meteo API every 15 minutes. These are weather-model
                  estimates for the area (hourly in India, interpolated), not an instrument on site. No key or personal data is sent.
                  Free for non-commercial use, CC BY 4.0, https://open-meteo.com
  REAL  cuts    : supply on/off recorded at the same site on the same date in 2017-18 (Prayas ESMI). There is no public live feed of
                  supply for one transformer.
  MODEL demand  : modelled from the day's temperature. Solar output is modelled from the live sunshine. Battery and control are simulated.

An epoch is one real day. The weather known at its start (20 past days and the day's forecast) is stored in live_days, and each reading keeps
the weather it used, so a restarted worker replays exactly the same steps.
"""
from __future__ import annotations
import json, urllib.parse, urllib.request
from datetime import date, datetime, timedelta
import numpy as np

from setugrid import datagen, forecast as F, outage_models, sim, stored_value
from setugrid.config import RN1, SLOTS_PER_DAY as N
from setugrid.fetch_real import N_DAYS, SITES, START
from setugrid.replay import load_site, pv_kw
from . import db, settings

API = "https://api.open-meteo.com/v1/forecast"
SOURCE = "Open-Meteo"
DAY0 = date(2026, 1, 1)                      # epoch 0 of the live neighbourhood


class WeatherUnavailable(RuntimeError):
    pass


def fetch(site, past_days=0, timeout=15):
    """{local time 'YYYY-MM-DDTHH:MM': (sunshine W/m2, temperature C)} in 15-minute steps, up to the end of today."""
    lat, lon = SITES[site][3:5]
    q = dict(latitude=lat, longitude=lon, minutely_15="shortwave_radiation,temperature_2m", timezone="Asia/Kolkata", past_days=past_days, forecast_days=1)
    try:
        with urllib.request.urlopen(urllib.request.Request(f"{API}?{urllib.parse.urlencode(q)}", headers={"User-Agent": "python"}), timeout=timeout) as r:
            return parse(json.load(r))
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise WeatherUnavailable(f"{SOURCE}: {e.__class__.__name__}") from e


def parse(body):
    m = body["minutely_15"]
    out = {t: (float(g), float(c)) for t, g, c in zip(m["time"], m["shortwave_radiation"], m["temperature_2m"], strict=True)
           if g is not None and c is not None and 0 <= g <= 1500 and -30 <= c <= 60}
    if not out:
        raise ValueError("no usable values")
    return out


def origin_of(epoch):
    d = DAY0 + timedelta(days=epoch)
    return datetime(d.year, d.month, d.day, tzinfo=settings.IST)


def epoch_of(ts):
    return (ts.astimezone(settings.IST).date() - DAY0).days


def recorded_index(d):
    """Day in the 2017-18 record with the same date (29 February uses the 28th)."""
    d = d.replace(day=28) if (d.month, d.day) == (2, 29) else d
    return (date(2017 if d.month >= 4 else 2018, d.month, d.day) - START.date()).days


def recorded_date(d):
    return (START + timedelta(days=recorded_index(d))).date()


def clear_sky(lat, lon, day):
    """Clear-sky sunshine (W/m2) at 15-minute steps in Indian time; same formula as datagen.clearsky_kw, at the site's own position."""
    doy = day.timetuple().tm_yday
    decl, la = np.deg2rad(23.45) * np.sin(2 * np.pi * (284 + doy) / 365), np.deg2rad(lat)
    solar_h = np.arange(N) / 4 + (lon - 82.5) / 15
    s = np.sin(la) * np.sin(decl) + np.cos(la) * np.cos(decl) * np.cos(np.deg2rad(15 * (solar_h - 12)))
    return 1050 * np.clip(s, 0, None) ** 1.15


def snapshot(dt, epoch, n_warm=settings.N_WARM):
    """Weather known at the start of the epoch; fetched and stored once, then always read back."""
    q = "select weather from live_days where dt_id=%s and epoch=%s"
    with db.connect(autocommit=True) as conn:
        row = conn.execute(q, (dt["dt_id"], epoch)).fetchone()
        if row is None:
            first = origin_of(epoch) - timedelta(days=n_warm)
            ago = (datetime.now(settings.IST).date() - first.date()).days
            got = fetch(dt["live"]["site"], past_days=ago, timeout=30)
            keys = [(first + timedelta(minutes=15 * i)).strftime("%Y-%m-%dT%H:%M") for i in range((n_warm + 1) * N)]
            have = [i for i, k in enumerate(keys) if k in got]
            if len(have) < 0.9 * len(keys) or sum(i >= n_warm * N for i in have) < 0.9 * N:      # just after midnight the new day may not be served yet
                raise WeatherUnavailable(f"{SOURCE}: only {len(have)} of {len(keys)} values")
            w = {k: [round(float(x), 2) for x in np.interp(range(len(keys)), have, [got[keys[i]][j] for i in have])] for j, k in enumerate(("ghi", "temp"))}
            w["fetched_at"] = datetime.now(settings.IST).isoformat(timespec="seconds")
            conn.execute("insert into live_days(dt_id,epoch,origin,weather,source) values (%s,%s,%s,%s,%s) on conflict do nothing",
                         (dt["dt_id"], epoch, origin_of(epoch), db.J(w), SOURCE))
            row = conn.execute(q, (dt["dt_id"], epoch)).fetchone()
    return row[0]


def build(dt, epoch, weather=None, n_warm=settings.N_WARM):
    """The epoch's data in the simulator's format. Today's sunshine here is only the morning forecast; readings replace it as they arrive."""
    w, f, site = weather or snapshot(dt, epoch, n_warm), dt["feeder"], dt["live"]["site"]
    days = [(origin_of(epoch) + timedelta(days=i - n_warm)).date() for i in range(n_warm + 1)]
    ghi, tamb = (np.array(w[k], float).reshape(n_warm + 1, N) for k in ("ghi", "temp"))
    clear = np.stack([clear_sky(*SITES[site][3:5], d) for d in days])
    pv, pv_clear, tmax = pv_kw(f, ghi, tamb), pv_kw(f, clear, tamb), tamb.max(1)
    weekend, festival = np.array([d.weekday() >= 5 for d in days]), np.zeros(n_warm + 1, bool)
    parts = [datagen.gen_loads(f, np.random.default_rng(d.toordinal()), tmax[i:i + 1], weekend[i:i + 1], festival[i:i + 1]) for i, d in enumerate(days)]
    grid_up = load_site(site)["grid_up"][[recorded_index(d) for d in days]].copy()
    edge = np.diff(np.r_[0, (~grid_up).ravel().astype(int), 0])
    events = [dict(day=int(a // N), start=int(a), dur=int(b - a), kind="trip", announced=False) for a, b in zip(np.where(edge == 1)[0], np.where(edge == -1)[0])]
    kc = np.clip(pv.sum(1) / np.maximum(pv_clear.sum(1), 1e-6), 0.03, 1.05)
    return dict(feeder=f, doy=np.array([d.timetuple().tm_yday for d in days]), tmax=tmax, kc=kc, weekend=weekend, festival=festival, tamb=tamb.copy(), pv=pv, pv_clear=pv_clear,
                regime=datagen.day_regime(kc, tmax), grid_up=grid_up, events=events, **{k: np.concatenate([p[k] for p in parts]) for k in parts[0]})


def knowledge(dt, day):
    """Cut statistics and forecast errors learned from the site's 2017-18 record, only from days before the replayed date where there are enough."""
    data, d0 = load_site(dt["live"]["site"]), recorded_index(day)
    d0 = d0 if d0 >= 80 else N_DAYS                       # April to mid-June: too little record before the date, so the whole year is used
    return sim.Knowledge(outage_models.fit_default(data["events"], data["regime"], d0 - 1), F.residual_library(data, max(F.LAG + 3, d0 - 71), d0 - 1, feeder=RN1),
                         stored_value.start_rate(data["events"], d0 - 1))


def weather_for(got, ts, w, slot, n_warm=settings.N_WARM):
    """(sunshine, temperature, status) for one slot: the live value, or the morning forecast when the API has nothing for it."""
    v = (got or {}).get(ts.strftime("%Y-%m-%dT%H:%M"))
    if v:
        return *v, "live"
    i = n_warm * N + slot
    return w["ghi"][i], w["temp"][i], "forecast"
