import unittest
from types import SimpleNamespace

import numpy as np

from setugrid import optimizer, sim
from setugrid.config import BatterySpec, RN1


class OptimizerShadowPriceTests(unittest.TestCase):
    def make_input(self):
        battery = BatterySpec(30)
        zeros = np.zeros(optimizer.K)
        return optimizer.PlanInput(
            dt=optimizer.DT_K.copy(),
            crit=np.full(optimizer.K, 2.0),
            ess=zeros.copy(),
            comf=zeros.copy(),
            flex=zeros.copy(),
            pv=zeros.copy(),
            avail=np.ones(optimizer.K),
            price=np.full(optimizer.K, 12.0),
            floor_soft=zeros.copy(),
            floor_hard=zeros.copy(),
            flex_in_mask=zeros.copy(),
            soc0=battery.e_min,
            battery=battery,
            feeder=RN1,
            p_max=battery.p_max,
            lane_hist=np.zeros(4),
        )

    def test_normalized_dual_matches_finite_difference_for_fine_and_coarse_periods(self):
        for period in (0, optimizer.N_FINE):
            with self.subTest(period=period):
                base_input = self.make_input()
                base = optimizer.solve_plan(base_input)
                self.assertTrue(base.ok, base.status)
                self.assertEqual(base.shadow_price_status, "valid")
                self.assertTrue(np.all(np.isfinite(base.shadow_price_rs_per_kwh)))

                delta_kw = 1e-4
                perturbed_input = self.make_input()
                perturbed_input.crit[period] += delta_kw
                perturbed = optimizer.solve_plan(perturbed_input)
                finite_difference = (perturbed.obj - base.obj) / (delta_kw * optimizer.DT_K[period])
                self.assertAlmostEqual(base.shadow_price_rs_per_kwh[period], finite_difference, places=4)
                self.assertGreater(base.shadow_price_rs_per_kwh[period], 0.0)

    def test_solver_and_fallback_intervals_are_unpriced(self):
        valid = SimpleNamespace(
            ok=True, shadow_price_status="valid", shadow_price_rs_per_kwh=np.array([7.5])
        )
        invalid = SimpleNamespace(
            ok=True, shadow_price_status="unavailable_dual", shadow_price_rs_per_kwh=None
        )
        failed = SimpleNamespace(
            ok=False, shadow_price_status="unavailable", shadow_price_rs_per_kwh=None
        )

        self.assertEqual(sim._price_for_action(valid, "optimiser"), (7.5, "valid"))
        self.assertEqual(sim._price_for_action(valid, "rules"), (None, "unpriced_fallback"))
        self.assertEqual(sim._price_for_action(invalid, "optimiser"), (None, "unpriced_dual"))
        self.assertEqual(sim._price_for_action(failed, "optimiser"), (None, "unpriced_solver"))


if __name__ == "__main__":
    unittest.main()