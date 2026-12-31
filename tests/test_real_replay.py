import subprocess, sys, unittest
from unittest import mock
import numpy as np

from setugrid import control, datagen, economics, network, replay, sim
from setugrid.config import RN1, SCENARIOS, BatterySpec, SLOTS_PER_DAY as N


class SolarIslandingTests(unittest.TestCase):
    """Seam: sim.simulate. One clear day with a single planted outage."""

    @classmethod
    def setUpClass(cls):
        sc = SCENARIOS["S1"]
        cls.kn = sim.make_knowledge(sc, 9000)
        cls.data = datagen.build_scenario_days(sc, 7, 22)

    def run_day(self, first, last, kind="SG", **opts):
        data = dict(self.data, events=[], grid_up=np.ones_like(self.data["grid_up"]))
        data["grid_up"][20, first:last] = False
        out = sim.simulate(data, 20, 1, dict(kind=kind, battery_kwh=30, **opts), self.kn, trace=True)
        return out["metrics"][0], out["trace"]

    def test_ledger_records_capped_island_solar_only_when_enabled(self):
        data = dict(self.data, events=[], grid_up=np.ones_like(self.data["grid_up"]))
        data["grid_up"][20, 40:60] = False
        def rows(**opts):
            led = control.Ledger()
            sim.simulate(data, 20, 1, dict(kind="SG", battery_kwh=30, **opts), self.kn, ledger=led)
            return [x["executed"] for x in led.rows]
        on = [x["island_pv_kw"] for x in rows(island_pv=True, island_pv_max_kw=BatterySpec(30).island_pv_max_kw)]
        self.assertEqual(BatterySpec(30).island_pv_max_kw, 9.375)
        self.assertGreater(max(on[40:60]), 5)
        self.assertLessEqual(max(on), 9.38)
        self.assertEqual(sum(on[:40] + on[60:]), 0)
        self.assertFalse(any("island_pv_kw" in x for x in rows()))

    def test_daytime_outage_is_served_better_with_solar_on(self):
        for kind in ("SG", "RULES"):
            off, _ = self.run_day(40, 60, kind)
            on, _ = self.run_day(40, 60, kind, island_pv=True)
            self.assertLess(on["unserved_kwh"], 0.7 * off["unserved_kwh"])
            self.assertLess(on["energy_err"], 1e-9)

    def test_night_outage_is_unchanged(self):
        off, _ = self.run_day(84, 92)
        on, _ = self.run_day(84, 92, island_pv=True)
        self.assertAlmostEqual(on["unserved_kwh"], off["unserved_kwh"], places=6)
        self.assertEqual(on["pv_island_kwh"], 0)

    def test_solar_never_exceeds_inverter_rating_and_battery_stays_in_window(self):
        _, tr = self.run_day(40, 60, island_pv=True)
        bat = BatterySpec(30)
        self.assertLessEqual(max(tr["pv"][40:60]), bat.p_max + 1e-9)
        self.assertGreater(max(tr["pv"][40:60]), 5)
        self.assertGreaterEqual(min(tr["soc"]), bat.e_min - 1e-5)
        self.assertLessEqual(max(tr["soc"]), bat.e_max + 1e-5)


class LossTests(unittest.TestCase):
    def test_capacitor_lowers_loss_and_lifts_voltage(self):
        lane = np.full(4, 25.0)
        a = network.lindistflow(RN1, lane, np.zeros(4))
        b = network.lindistflow(RN1, lane, np.zeros(4), bus_q_inj_kvar=15)
        self.assertLess(b["loss_kw"], a["loss_kw"])
        self.assertGreater(b["v_min"], a["v_min"])

    def test_agrees_with_full_ac_solver(self):
        try:
            import pandapower  # noqa: F401
        except ImportError:
            self.skipTest("pandapower not installed")
        from setugrid.validate_ac import ac_flow
        lane = np.array(RN1.lane_share) * 100
        ac, fast = ac_flow(RN1, lane, np.zeros(4), 8, 0), network.lindistflow(RN1, lane, np.zeros(4), 8, 0)
        self.assertAlmostEqual(fast["v_min"], ac["v_min"], delta=0.003)
        self.assertAlmostEqual(fast["loss_kw"], ac["loss_kw"], delta=0.05 * ac["loss_kw"])


class RealDataTests(unittest.TestCase):
    def test_matches_the_portals_own_monthly_total(self):
        # portal's summary for Baijnathpur-Saharsa, June 2017: 8,723 of 43,200 minutes without supply
        june = replay.load_site("saharsa")["down_min"][61 * 1440:91 * 1440]
        self.assertAlmostEqual(june.sum(), 8723, delta=0.01 * 8723)

    def test_missing_minutes_are_not_outages(self):
        real = np.load
        def all_missing(path):
            z = dict(real(path)); z["volts"] = np.full_like(z["volts"], -1); return z
        with mock.patch.object(replay.np, "load", all_missing):
            self.assertTrue(replay.load_site("agra")["grid_up"].all())

    def test_sun_is_up_at_noon_ist(self):
        pv = replay.load_site("agra")["pv_clear"].mean(0)
        self.assertAlmostEqual(np.average(np.arange(N) / 4, weights=pv), 12.4, delta=0.4)

    def test_results_do_not_depend_on_the_future(self):
        d0 = replay.test_blocks()[0]
        load = replay.load_site
        def changed_future(key):
            d = load(key); cut = d0 + replay.BLOCK_DAYS + 1
            d["grid_up"][cut:] = ~d["grid_up"][cut:]
            d["events"] = [e for e in d["events"] if e["day"] < cut]
            return d
        a = replay._unit(("udaipur", d0, ["B1_rules_solar"]))[2]
        with mock.patch.object(replay, "load_site", changed_future):
            b = replay._unit(("udaipur", d0, ["B1_rules_solar"]))[2]
        self.assertEqual(a, b)


class RecommendationTests(unittest.TestCase):
    Q = dict(low_voltage_evening_pct=0, interruptions_per_day=0.5, longest_interruption_h=2)

    def test_tiers(self):
        tier = lambda c, k: replay.recommend(self.Q, dict(central=c, conservative=k))["tier"]
        self.assertEqual([tier(3, 1.2), tier(1.4, .6), tier(.7, .3)], ["Deploy", "Pilot", "Monitor"])

    def test_solar_islanding_is_charged_for_its_equipment(self):
        a = economics.ASSUMPTIONS
        self.assertEqual(replay.extra_hardware_rs(replay.CONFIGS["SG_before"]), 0)
        extra = replay.extra_hardware_rs(replay.CONFIGS[replay.HEADLINE])
        self.assertEqual(extra, a["islanding_kit_rs"] + a["capacitor_rs"])
        self.assertEqual(extra, replay.extra_hardware_rs(replay.CONFIGS["B1_cautious"]))     # same equipment, fair comparison
        plain, full = economics.cost_model(30), economics.cost_model(30, extra_hw_rs=extra)
        self.assertEqual(full["capex_rs"] - plain["capex_rs"], extra)
        better = dict(tier_crit_kwh=0, tier_ess_kwh=0, tier_comf_kwh=0); worse = dict(tier_crit_kwh=5, tier_ess_kwh=5, tier_comf_kwh=5)
        self.assertLess(replay.bcr(worse, better, extra)["central"], replay.bcr(worse, better)["central"])

    def test_weak_feeder_is_told_to_fix_voltage(self):
        acts = replay.recommend(dict(self.Q, low_voltage_evening_pct=30), dict(central=3, conservative=2))["actions"]
        self.assertTrue(any("voltage first" in a for a in acts))


class MissingOpenMpTests(unittest.TestCase):
    def test_import_survives_a_broken_lightgbm(self):
        code = ("import sys, importlib.abc, importlib.machinery\n"
                "class F(importlib.abc.MetaPathFinder, importlib.abc.Loader):\n"
                "    def find_spec(s, n, p, t=None): return importlib.machinery.ModuleSpec(n, s) if n == 'lightgbm' else None\n"
                "    def create_module(s, x): return None\n"
                "    def exec_module(s, m): raise OSError('libomp.dylib not loaded')\n"
                "sys.meta_path.insert(0, F())\n"
                "from setugrid import forecast; assert forecast.lgb is None\n")
        self.assertEqual(subprocess.run([sys.executable, "-c", code]).returncode, 0)


if __name__ == "__main__":
    unittest.main()
