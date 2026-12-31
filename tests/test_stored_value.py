import unittest

import numpy as np
from scipy.optimize import linprog

from setugrid import control, datagen, optimizer, oracle, sim, stored_value as SV
from setugrid.config import BatterySpec, SCENARIOS, SLOTS_PER_DAY as N, VOLL

ISLAND = dict(kind="SG", battery_kwh=30, island_pv=True, island_pv_max_kw=9.375, island_policy="value")


class ShortfallPriceTests(unittest.TestCase):
    def test_no_unmet_demand_means_no_scarcity_value(self):
        self.assertEqual(control.shortfall_price(0, 0, 0, 0.5), 0.0)

    def test_matches_the_dual_of_the_one_step_shortfall_problem(self):
        for unmet in ((2.0, 3.0, 4.0), (0.0, 3.0, 4.0), (0.0, 0.0, 4.0)):
            values = np.array([0.5 * VOLL["critical"] + 0.5 * VOLL["essential"], VOLL["essential"], VOLL["comfort"]])
            # one step: lose as little value as possible, lost_i >= unmet_i - x_i, sum x_i <= the extra energy supplied
            res = linprog(np.r_[np.zeros(3), values], A_ub=np.vstack([np.c_[-np.eye(3), -np.eye(3)], [1, 1, 1, 0, 0, 0]]),
                          b_ub=np.r_[-np.array(unmet), 1e-3], bounds=[(0, None)] * 6, method="highs")
            self.assertAlmostEqual(-res.ineqlin.marginals[-1], control.shortfall_price(*unmet, 0.5))

    def test_is_zero_on_every_step_of_a_day_with_no_gap(self):
        sc = SCENARIOS["S1"]
        kn = sim.make_knowledge(sc, 9000)
        data = datagen.build_scenario_days(sc, 7, 22)
        data = dict(data, events=[], grid_up=np.ones_like(data["grid_up"]))
        for extra in ({}, dict(reserve="survival")):
            steps = [r for r in sim.simulate_iter(data, 20, 1, dict(ISLAND, **extra), kn) if r["live"]]
            self.assertEqual(len(steps), N)
            self.assertEqual(sum(r["unserved_kw"] for r in steps), 0)
            self.assertEqual({r["shadow_price_status"] for r in steps}, {"valid"})
            self.assertEqual({r["shadow_price_rs_per_kwh"] for r in steps}, {0.0})


class CurveTests(unittest.TestCase):
    def test_envelope_slopes_never_rise_and_lie_above_the_points(self):
        x, y = np.arange(5.0), np.array([0.0, 1.0, 1.2, 4.0, 4.1])
        m = SV.concave_slopes(x, y)
        self.assertTrue(np.all(np.diff(m) <= 1e-12))
        self.assertTrue(np.all(np.r_[0, np.cumsum(m)] >= y - 1e-9))

    def test_first_cut_probability(self):
        p = SV.first_cut_probability(np.full(N, 0.1), 0, optimizer.PERIOD_SLOTS)
        self.assertAlmostEqual(p.sum(), 1 - np.exp(-0.1 * optimizer.HORIZON_SLOTS))
        self.assertFalse(SV.first_cut_probability(np.zeros(N), 0, optimizer.PERIOD_SLOTS).any())

    def test_value_on_stored_energy_makes_the_plan_keep_it(self):
        bat = BatterySpec(30)
        z = np.zeros(optimizer.K)

        def plan(rs_per_kwh):
            return optimizer.solve_plan(optimizer.PlanInput(
                crit=z + 2, ess=z + 2, comf=z, flex=z, pv=z, avail=z + 1, price=z + 1, floor_soft=z + bat.e_min, floor_hard=z,
                flex_in_mask=z, soc0=15.0, battery=bat, feeder=sim.RN1, p_max=bat.p_max, lane_hist=np.zeros(4),
                seg_width=np.full(SV.SEGMENTS, (bat.e_max - bat.e_min) / SV.SEGMENTS), seg_value=np.full((optimizer.K, SV.SEGMENTS), rs_per_kwh)))

        worthless, valuable = plan(0.0), plan(5.0)
        self.assertTrue(worthless.ok and valuable.ok)
        self.assertAlmostEqual(worthless.e[-1], bat.e_min, places=6)      # nothing to keep it for: it offsets imports
        self.assertAlmostEqual(valuable.e[-1], bat.e_max, places=6)
        self.assertEqual(valuable.shadow_price_status, "valid")


class GateAndBoundTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sc = SCENARIOS["S4"]
        cls.kn = sim.make_knowledge(sc, 9000)
        cls.data = datagen.build_scenario_days(sc, 3, 22)

    def run_cfg(self, **kw):
        return sim.simulate(self.data, 20, 2, dict(ISLAND, **kw), self.kn)["metrics"]

    def test_closed_gate_is_the_rules_and_open_gate_is_the_optimiser(self):
        keys = ("unserved_kwh", "tier_ess_kwh", "batt_throughput_kwh", "energy_cost_rs", "n_lp")
        pick = lambda m: [[round(d[k], 9) for k in keys] for d in m]
        self.assertEqual(pick(self.run_cfg(reserve="hybrid", gate_loading=10.0)), pick(self.run_cfg(kind="RULES")))
        self.assertEqual(pick(self.run_cfg(reserve="hybrid", gate_loading=0.0)), pick(self.run_cfg(reserve="survival")))

    def test_no_controller_beats_perfect_foresight(self):
        bound = oracle.run(self.data, 20, 2, 30, 9.375)["value_lost_rs"]
        for kw in (dict(kind="RULES"), dict(), dict(reserve="survival")):
            m = self.run_cfg(**kw)
            lost = sum(VOLL["critical"] * d["tier_crit_kwh"] + VOLL["essential"] * d["tier_ess_kwh"] + VOLL["comfort"] * d["tier_comf_kwh"] for d in m) / 2
            self.assertLessEqual(bound, lost + 1e-6)


if __name__ == "__main__":
    unittest.main()
