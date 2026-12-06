import unittest

from live import setushare


class SetuShareEntitlementTests(unittest.TestCase):
    def setUp(self):
        self.households = setushare.synthetic_households("RN-TEST", 24, 2026)

    def test_profiles_and_day_ahead_entitlements_are_reproducible(self):
        other_profiles = setushare.synthetic_households("RN-TEST", 24, 2026)
        first = setushare.generate_entitlements(self.households, "2030-01-02", 180.0)
        second = setushare.generate_entitlements(other_profiles, "2030-01-02", 180.0)

        self.assertEqual(self.households, other_profiles)
        self.assertEqual(first, second)
        self.assertTrue(all(profile["household_id"].startswith("hh-") for profile in self.households))
        self.assertTrue(all(profile["is_synthetic"] for profile in self.households))

    def test_entitlements_preserve_essential_floors_and_budget(self):
        result = setushare.generate_entitlements(self.households, "2030-01-02", 120.0)
        summary = result["summary"]
        entitlements = result["entitlements"]
        floor = setushare.ASSUMPTIONS["essential_floor_kwh_per_household_day"]

        self.assertEqual(len(entitlements), len(self.households))
        self.assertTrue(all(e["essential_kwh"] >= floor for e in entitlements))
        allocated = summary["essential_allocated_kwh"] + summary["comfort_allocated_kwh"]
        self.assertLessEqual(allocated, summary["available_budget_kwh"] + 1e-9)
        self.assertAlmostEqual(allocated + summary["unallocated_budget_kwh"], summary["available_budget_kwh"])
        self.assertTrue(summary["is_synthetic"])
        self.assertIn("household_budget_share", summary["assumptions"])

    def test_rejects_budget_that_cannot_fund_essential_floor(self):
        floor = setushare.ASSUMPTIONS["essential_floor_kwh_per_household_day"]
        with self.assertRaisesRegex(ValueError, "cannot fund essential floors"):
            setushare.generate_entitlements(self.households, "2030-01-02", len(self.households) * floor - 0.01)

    def test_forecast_budget_uses_quarter_hour_energy_and_declared_share(self):
        budget = setushare.forecast_household_budget_kwh([10.0, 20.0], slot_hours=0.25)
        expected = 30.0 * 0.25 * setushare.ASSUMPTIONS["household_budget_share"]
        self.assertAlmostEqual(budget, expected)


if __name__ == "__main__":
    unittest.main()