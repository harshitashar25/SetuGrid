"""Download the REAL data used by setugrid.replay and store it compactly in data/real/.

  python -m setugrid.fetch_real            (about 1-2 minutes; needs internet; results are committed, so this is optional)

Sources
  Supply voltage : Prayas (Energy Group), Electricity Supply Monitoring Initiative (ESMI), minute-wise voltage at consumer
                   locations, FY2017-18, from the public portal https://watchyourpower.org/reports.php
                   Terms: free for non-commercial, academic and research use with acknowledgement.
                   Full archive: https://doi.org/10.7910/DVN/CLLZZM
  Irradiance/temp: NASA POWER hourly API (satellite/reanalysis, CERES SYN1deg + MERRA-2), https://power.larc.nasa.gov

Site rule (fixed before any result was computed): every location the portal offers in Uttar Pradesh, Bihar, Madhya Pradesh
and Rajasthan, i.e. the north-Indian-plains belt the RN-1 reference feeder is modelled on. No site was dropped for its result.
"""
from __future__ import annotations
import json, os, re, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import calendar
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "real")
START = datetime(2017, 4, 1)
N_DAYS = 365
# key: (portal location id, label, state, lat, lon) - coordinates are the town's, enough for a ~0.5-1 degree weather grid
SITES = {
    "saharsa": (402, "Baijnathpur, Saharsa", "Bihar", 25.88, 86.60),
    "ghaziabad": (224, "Indirapuram, Ghaziabad", "Uttar Pradesh", 28.64, 77.37),
    "jhansi": (541, "Jhar Pahar, Jhansi", "Uttar Pradesh", 25.45, 78.57),
    "agra": (515, "Sikandra, Agra", "Uttar Pradesh", 27.22, 77.95),
    "hoshangabad": (596, "Nyas Colony, Hoshangabad", "Madhya Pradesh", 22.75, 77.73),
    "udaipur": (451, "Mavli, Udaipur", "Rajasthan", 24.78, 73.98),
}
POINT = re.compile(r'\{"date":"\w{3} (\w{3} \d{2} \d{4} \d{2}:\d{2}):\d{2}","voltage":"?(-?[\d.]+|null)?"?\}')


def _get(url, tries=3):
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "student-research-script"})
            return urllib.request.urlopen(req, timeout=60).read().decode("utf-8", "ignore")
        except OSError:
            if k == tries - 1:
                raise
            time.sleep(2 * (k + 1))


def fetch_month(loc_id, y, m):
    """{minute index from START: volts}. Minutes the portal does not list stay missing (never counted as an outage)."""
    q = dict(category_id="", state="", district="", location_id=loc_id, from_date=f"01/{m:02d}/{y}",
             to_date=f"{calendar.monthrange(y, m)[1]:02d}/{m:02d}/{y}")
    html = _get("https://watchyourpower.org/reports.php?" + urllib.parse.urlencode(q))
    out = {}
    for ts, v in POINT.findall(html):
        if v in ("", "null"):
            continue
        i = int((datetime.strptime(ts, "%b %d %Y %H:%M") - START).total_seconds() // 60)
        out[i] = float(v)
    return out


def fetch_site(key):
    loc_id = SITES[key][0]
    volts = np.full(N_DAYS * 1440, -1, dtype=np.int16)              # -1 = no data
    months = [(2017, m) for m in range(4, 13)] + [(2018, m) for m in range(1, 4)]
    for y, m in months:
        for i, v in fetch_month(loc_id, y, m).items():
            if 0 <= i < len(volts):
                volts[i] = int(round(v))
    return volts


def fetch_weather(key):
    _, _, _, lat, lon = SITES[key]
    end = START + timedelta(days=N_DAYS - 1)
    q = dict(parameters="ALLSKY_SFC_SW_DWN,CLRSKY_SFC_SW_DWN,T2M", community="RE", longitude=lon, latitude=lat,
             start=START.strftime("%Y%m%d"), end=end.strftime("%Y%m%d"), format="JSON")
    q["time-standard"] = "UTC"
    p = json.loads(_get("https://power.larc.nasa.gov/api/temporal/hourly/point?" + urllib.parse.urlencode(q)))
    p = p["properties"]["parameter"]
    return {k: np.array([p[k][h] for h in sorted(p[k])], dtype=np.float32) for k in p}


def main():
    os.makedirs(OUT, exist_ok=True)
    with ThreadPoolExecutor(3) as ex:                                # gentle on a small NGO server
        volts = dict(zip(SITES, ex.map(fetch_site, SITES)))
        wx = dict(zip(SITES, ex.map(fetch_weather, SITES)))
    for key in SITES:
        w = wx[key]
        np.savez_compressed(os.path.join(OUT, f"{key}.npz"), volts=volts[key], ghi=w["ALLSKY_SFC_SW_DWN"],
                            ghi_clear=w["CLRSKY_SFC_SW_DWN"], t2m=w["T2M"])
        v = volts[key]
        print(f"{key:12s} data {100 * (v >= 0).mean():5.1f}%  zero-volt {100 * (v == 0).sum() / max((v >= 0).sum(), 1):5.2f}%  "
              f"weather hours {len(w['T2M'])}  missing wx {(w['ALLSKY_SFC_SW_DWN'] < -900).sum()}")


if __name__ == "__main__":
    main()
