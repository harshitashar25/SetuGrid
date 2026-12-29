"""Battery life from cycling and the CO2 account."""
import unittest
from unittest import mock

from setugrid import sustainability as SU
from setugrid.config import BatterySpec

BAT = BatterySpec(30)
ETA = BAT.eta_one_way ** 2


class Life(unittest.TestCase):
    def test_rating_is_restated_in_usable_window_cycles(self):
        # 3000 cycles x 80 % of 30 kWh = 72 MWh, which is 72000 / usable cycles of the window we count in
        self.assertAlmostEqual(SU.life_years(1000, 30, BAT.usable, 3000), 3000 * 0.8 * 30 / (1000 * BAT.usable))

    def test_life_is_capped_and_survives_an_idle_battery(self):
        self.assertEqual(SU.life_years(100, 30, BAT.usable, 4000), 10.0)
        self.assertEqual(SU.life_years(0, 30, BAT.usable, 3000), 10.0)

    def test_health_reaches_end_of_life_at_the_rating(self):
        full = SU.rated_window_cycles(3000, 30, BAT.usable)
        self.assertEqual(SU.estimated_soh(0, 30, BAT.usable, 3000), 1.0)
        self.assertAlmostEqual(SU.estimated_soh(full, 30, BAT.usable, 3000), 0.8)


class Emissions(unittest.TestCase):
    def test_grid_charged_energy_is_dirtier_than_diesel_after_losses(self):
        c = SU.cut_co2(100.0, 30.0, ETA)
        self.assertEqual((c["solar_kwh"], c["grid_kwh"]), (30.0, 70.0))
        self.assertAlmostEqual(c["kg_emitted"], 70 * 0.675 / ETA)
        self.assertAlmostEqual(c["kg_net"], c["kg_net_solar"] + c["kg_net_grid"])
        self.assertLess(c["kg_net_grid"], 0)

    def test_shift_includes_losses_and_can_be_negative(self):
        solar, evening = SU.SHIFT_EF["central"]
        self.assertAlmostEqual(SU.shift_co2(10, ETA), 10 * evening - 10 / ETA * solar)
        self.assertLess(SU.shift_co2(10, ETA, "low"), SU.shift_co2(10, ETA, "central"))
        self.assertLess(SU.shift_co2(10, ETA, "central"), SU.shift_co2(10, ETA, "high"))
        with mock.patch.dict(SU.SHIFT_EF, flat=(0.675, 0.675)):     # no cleaner hours: only the losses are left
            self.assertLess(SU.shift_co2(10, ETA, "flat"), 0)
        self.assertLess(SU.other_discharge_co2(10, ETA), 0)

    def test_no_kwh_is_counted_in_two_categories(self):
        o = SU.StoredOrigin(10.0)
        o.charge(3.0, 4.0, 11.0, BAT.eta_one_way)
        o.charge(0.0, 2.0, 2.0, BAT.eta_one_way)
        before = sum(o.kwh.values())
        out = o.discharge(5.0, BAT.eta_one_way)
        self.assertAlmostEqual(sum(out.values()), 5.0)
        self.assertAlmostEqual(before - sum(o.kwh.values()), 5.0 / BAT.eta_one_way)

    def test_simulated_days_split_delivered_energy_once(self):
        from setugrid import replay as R, sim, forecast as F, outage_models as OM
        from setugrid.config import RN1
        data, d0 = R.load_site("saharsa"), R.week_blocks("tune")[1]
        kn = sim.Knowledge(OM.fit_default(data["events"], data["regime"], d0 - 1),
                           F.residual_library(data, d0 - 71, d0 - 1, feeder=RN1), rolls_daily=True)
        r = sim.simulate(data, d0, 2, dict(kind="RULES", battery_kwh=30, island_pv=True, island_pv_max_kw=BAT.island_pv_max_kw), kn, seed=d0, fc_cache={}, bank_cache={})
        for m in r["metrics"]:
            discharged_up = m["shift_kwh"] + m["other_dis_kwh"]
            self.assertLessEqual(discharged_up, m["batt_throughput_kwh"] + 1e-6)
            self.assertGreaterEqual(min(m["cut_solar_kwh"], m["cut_grid_kwh"], m["shift_kwh"], m["other_dis_kwh"]), -1e-9)


class ConsoleCard(unittest.TestCase):
    def health(self, rows, steps):
        return SU.battery_health(rows, steps, 30, BAT.usable, ETA)

    def test_fresh_start_gives_nothing_rather_than_nan(self):
        self.assertIsNone(self.health([], 0))
        self.assertIsNone(self.health([None, {}], 4))

    def test_totals_add_over_days(self):
        day = dict(batt_throughput_kwh=BAT.usable * 2, pv_island_kwh=1.0, cut_solar_kwh=4.0, cut_grid_kwh=6.0, shift_kwh=2.0, other_dis_kwh=1.0)
        h = self.health([day, day], 192)
        self.assertAlmostEqual(h["cycles"], 2.0)
        self.assertAlmostEqual(h["cycles_per_year"], 365.0)
        self.assertAlmostEqual(h["co2_kg"]["net"], SU.cut_co2(20, 8, ETA)["kg_net"] + SU.shift_co2(4, ETA) + SU.other_discharge_co2(2, ETA))

    def test_older_rows_without_the_account_give_no_co2_figure(self):
        h = self.health([dict(batt_throughput_kwh=10.0)], 96)
        self.assertIsNone(h["co2_kg"])
        self.assertGreater(h["cycles"], 0)


if __name__ == "__main__":
    unittest.main()
