import unittest

from live import setushare


class SetuShareUsageTests(unittest.TestCase):
    def setUp(self):
        self.households = setushare.synthetic_households("RN-TEST", 16, 2026)
        self.allocation = setushare.generate_entitlements(self.households, "2030-01-02", 150.0)

    def test_synthetic_disaggregation_reconciles_every_aggregate_tier(self):
        aggregate = {"essential_kwh": 4.25, "comfort_kwh": 2.75, "flex_kwh": 0.875}
        usage = setushare.disaggregate_household_usage(
            self.households, self.allocation["entitlements"], **aggregate
        )

        for tier, value in aggregate.items():
            with self.subTest(tier=tier):
                self.assertAlmostEqual(sum(row[tier] for row in usage), value, places=10)
        self.assertTrue(all(row["is_synthetic"] for row in usage))

    def test_released_energy_is_conserved_and_capped_by_forecast_gap(self):
        actual = setushare.disaggregate_household_usage(
            self.households, self.allocation["entitlements"], essential_kwh=0.0,
            comfort_kwh=1.25, flex_kwh=0.0,
        )
        usage = {row["household_id"]: {"comfort_kwh": row["comfort_kwh"]} for row in actual}
        expected_release = sum(row["comfort_kwh"] for row in self.allocation["entitlements"]) - 1.25
        route = setushare.route_released_comfort(
            self.allocation["entitlements"], usage, eligible_gap_kwh=3.5, target_day="2030-01-03"
        )

        self.assertAlmostEqual(route["released_kwh"], expected_release)
        self.assertAlmostEqual(route["routed_kwh"], min(expected_release, 3.5))
        self.assertAlmostEqual(route["released_kwh"], route["routed_kwh"] + route["unrouted_kwh"])
        self.assertEqual(route["physical_supply_added_kwh"], 0.0)
        self.assertTrue(all(row["routed_kwh"] <= row["released_kwh"] + 1e-12 for row in route["households"]))

    def test_homes_have_their_own_habits(self):
        """Use must not simply follow the allowance, or no home could ever have anything to share."""
        homes = setushare.synthetic_households("DT-9", 220, 5)
        ent = setushare.generate_entitlements(homes, "2030-01-02", 750.0, 20.0)["entitlements"]
        allowed = {e["household_id"]: e["comfort_kwh"] for e in ent}
        used = setushare.disaggregate_household_usage(homes, ent, 300.0, sum(allowed.values()), 50.0)
        route = setushare.route_released_comfort(ent, {u["household_id"]: u for u in used}, 20.0)
        self.assertGreater(route["routed_kwh"], 0)
        self.assertTrue(0 < sum(h["released_kwh"] > 0 for h in route["households"]) < len(homes))
        self.assertAlmostEqual(sum(u["comfort_kwh"] for u in used), sum(allowed.values()))

    def test_rounding_never_gives_a_negative_share(self):
        """The database rejects a negative share, which stopped the worker when the last home released nothing."""
        for count in range(3, 60):
            with self.subTest(count=count):
                ent = [{"household_id": f"hh-{i:03d}", "comfort_kwh": 0.1 + 0.07 * i} for i in range(count)]
                last = ent[-1]
                usage = {last["household_id"]: {"comfort_kwh": last["comfort_kwh"]}}
                route = setushare.route_released_comfort(ent, usage, eligible_gap_kwh=count * 0.31)
                self.assertGreaterEqual(min(h["routed_kwh"] for h in route["households"]), 0.0)

    def test_no_forecast_gap_means_no_routing(self):
        route = setushare.route_released_comfort(
            self.allocation["entitlements"], {}, eligible_gap_kwh=0.0
        )
        self.assertEqual(route["routed_kwh"], 0.0)
        self.assertAlmostEqual(route["unrouted_kwh"], route["released_kwh"])


if __name__ == "__main__":
    unittest.main()