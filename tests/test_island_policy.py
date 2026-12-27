"""Rationing stored energy during a cut by the chance that the cut goes on."""
import unittest
import numpy as np

from setugrid import control as C
from setugrid.config import RN1, BatterySpec

LOAD = dict(crit=8.0, ess=25.0, comf=20.0, flex=5.0)
VALUES = dict(priority=130.0, essential=40.0, comfort=15.0)


def act(soc, survival, pv=0.0, hist=(0, 0, 0, 0), weight=1.0):
    ahead = {k: np.full(71, v) for k, v in LOAD.items()}
    return C.value_island_action(RN1, BatterySpec(30), soc, 30.0, LOAD, ahead, pv, np.full(71, pv), survival, np.array(hist, float), VALUES, weight)


class SurvivalTests(unittest.TestCase):
    def test_starts_at_one_and_never_rises(self):
        s = C.outage_survival([1, 2, 2, 5, 40], 2)
        self.assertAlmostEqual(s[0], 1.0); self.assertTrue((np.diff(s) <= 1e-12).all())

    def test_works_without_history(self):
        self.assertAlmostEqual(C.outage_survival([], 4)[4], 0.5)

    def test_long_cuts_in_the_past_raise_the_chance(self):
        self.assertGreater(C.outage_survival([30] * 10, 1)[8], C.outage_survival([2] * 10, 1)[8])


class RationTests(unittest.TestCase):
    ENDS, LASTS = np.zeros(71), np.ones(71)

    def test_serves_homes_when_the_cut_is_about_to_end_and_saves_when_it_is_not(self):
        self.assertLess(act(15, self.ENDS)["shed"].sum(), 4)
        self.assertEqual(act(15, self.LASTS)["shed"].sum(), 4)

    def test_never_plans_more_than_the_inverter_can_supply(self):
        for soc in (3, 8, 15, 28.5):
            for pv in (0.0, 9.4):
                self.assertLessEqual(act(soc, self.ENDS, pv)["batt_kw"], 30.0 + 1e-9)

    def test_lane_that_waited_longest_is_served_first(self):
        # the ration fits only some lanes; the one with the longest wait must be on
        for lane in range(4):
            hist = np.zeros(4); hist[lane] = 10
            a = act(9, self.ENDS, hist=hist)
            if 0 < a["shed"].sum() < 4 and a["shed"][lane]:
                self.fail(f"lane {lane} waited longest but was left off: {a['shed']}")

    def test_higher_weight_never_serves_more_homes(self):
        s = C.outage_survival([1, 1, 2, 4, 8, 30], 1)[1:]
        for soc in (8, 12, 16, 20, 28):
            self.assertGreaterEqual(act(soc, s, weight=3.0)["shed"].sum(), act(soc, s)["shed"].sum())


if __name__ == "__main__":
    unittest.main()
