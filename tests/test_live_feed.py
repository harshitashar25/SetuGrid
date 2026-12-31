"""The neighbourhood on the real clock: live weather, recorded cuts, modelled demand. No test needs the internet."""
import io, json, unittest
from datetime import date, datetime, timedelta
from unittest import mock
import numpy as np

from live import live_feed as L, settings
from setugrid import sim
from setugrid.config import RN1
from setugrid.replay import load_site

DT = dict(dt_id="LIVE-1", feeder=RN1, live=dict(site="saharsa"))
EPOCH = (date(2026, 12, 27) - L.DAY0).days


def weather():
    sun = np.concatenate([0.7 * L.clear_sky(25.88, 86.6, date(2026, 12, 7) + timedelta(days=i)) for i in range(21)])
    return dict(ghi=sun.tolist(), temp=np.tile(17 + 5 * np.sin(np.arange(96) / 96 * 2 * np.pi - 2), 21).tolist(), fetched_at="2026-12-27T00:00:05+05:30")


class LiveFeedTests(unittest.TestCase):
    def test_dates_match_the_record(self):
        self.assertEqual(L.recorded_date(date(2026, 12, 27)), date(2017, 12, 27))
        self.assertEqual(L.recorded_date(date(2027, 2, 3)), date(2018, 2, 3))
        self.assertEqual(L.recorded_date(date(2028, 2, 29)), date(2018, 2, 28))
        self.assertEqual(L.origin_of(EPOCH), datetime(2026, 12, 27, tzinfo=settings.IST))
        self.assertEqual(L.epoch_of(datetime(2026, 12, 27, 23, 59, tzinfo=settings.IST)), EPOCH)

    def test_cuts_are_the_recorded_ones(self):
        got, rec = L.build(DT, EPOCH, weather()), load_site("saharsa")["grid_up"]
        np.testing.assert_array_equal(got["grid_up"][-1], rec[L.recorded_index(date(2026, 12, 27))])
        self.assertTrue((~got["grid_up"]).any())

    def test_same_weather_gives_the_same_day(self):
        a, b = L.build(DT, EPOCH, weather()), L.build(DT, EPOCH, weather())
        for k in ("pv", "crit", "ess", "comf", "flex"):
            np.testing.assert_array_equal(a[k], b[k])

    def test_solar_noon_is_early_in_the_east(self):
        self.assertLess(int(np.argmax(L.clear_sky(25.88, 86.6, date(2026, 12, 27)))), 48)

    def test_controller_never_uses_todays_unseen_sunshine(self):
        w = weather(); other = dict(w, ghi=w["ghi"][:20 * 96] + [0.0] * 96)
        kn, out = L.knowledge(DT, date(2026, 12, 27)), []
        for x in (w, other):
            data = L.build(DT, EPOCH, x); seen = {c: data[c][20] for c in ("crit", "ess", "comf", "flex")}
            obs = lambda g, seen=seen: dict(loads={c: seen[c][g % 96] for c in seen}, pv=5.0, up=g % 96 not in range(40, 48), tamb=20.0) if g >= 20 * 96 else None
            steps = [r for r in sim.simulate_iter(data, 20, 1, dict(kind="SG", battery_kwh=30, island_pv=True, island_policy="value"), kn, seed=1, observe=obs) if r["live"]]
            out.append([(r["executed_batt_kw"], r["soc"], r["shed"]) for r in steps])
        self.assertEqual(*out)

    def test_bad_answers_are_refused(self):
        self.assertEqual(L.parse(dict(minutely_15=dict(time=["a", "b", "c"], shortwave_radiation=[5, None, 9999], temperature_2m=[20, 20, 20]))), {"a": (5.0, 20.0)})
        for body in (b"<html>", b"{}", json.dumps(dict(minutely_15=dict(time=["a"], shortwave_radiation=[None], temperature_2m=[1]))).encode()):
            with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(body)), self.assertRaises(L.WeatherUnavailable):
                L.fetch("saharsa")
        with mock.patch("urllib.request.urlopen", side_effect=OSError), self.assertRaises(L.WeatherUnavailable):
            L.fetch("saharsa")

    def test_a_day_the_service_does_not_have_yet_is_not_stored(self):
        conn = mock.MagicMock(); conn.__enter__.return_value = conn; conn.execute.return_value.fetchone.return_value = None
        first = L.origin_of(EPOCH) - timedelta(days=20)
        got = {(first + timedelta(minutes=15 * i)).strftime("%Y-%m-%dT%H:%M"): (0.0, 15.0) for i in range(20 * 96)}
        with mock.patch.object(L.db, "connect", return_value=conn), mock.patch.object(L, "fetch", return_value=got), self.assertRaises(L.WeatherUnavailable):
            L.snapshot(DT, EPOCH)
        self.assertEqual(conn.execute.call_count, 1)

    def test_missing_value_falls_back_to_the_forecast_and_says_so(self):
        ts, w = L.origin_of(EPOCH) + timedelta(hours=12), weather()
        self.assertEqual(L.weather_for({ts.strftime("%Y-%m-%dT%H:%M"): (300.0, 21.0)}, ts, w, 48), (300.0, 21.0, "live"))
        self.assertEqual(L.weather_for({}, ts, w, 48), (w["ghi"][20 * 96 + 48], w["temp"][20 * 96 + 48], "forecast"))


if __name__ == "__main__":
    unittest.main()
