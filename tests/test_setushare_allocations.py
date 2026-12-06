import unittest

from live import setushare


class SetuShareAllocationTests(unittest.TestCase):
    def test_hybrid_allocation_preserves_nash_floor_and_distributes_topup(self):
        contributions = {"high_need": 75.0, "standard_need": 50.0, "flexible_need": 25.0}
        result = setushare.hybrid_nash_shapley_allocation(
            150.0,
            {"high_need": 3.0, "standard_need": 2.0, "flexible_need": 1.0},
            setushare.additive_coalition_values(contributions),
        )

        rows = result["allocations"]
        self.assertAlmostEqual(result["distributed_value_rs"], 150.0)
        self.assertAlmostEqual(result["unallocated_value_rs"], 0.0)
        self.assertAlmostEqual(result["nash_floor_rs"], 150.0 * setushare.ALLOCATION_ASSUMPTIONS["nash_floor_fraction"])
        for row in rows.values():
            self.assertGreaterEqual(row["total_rs"], row["nash_floor_rs"])
        self.assertAlmostEqual(sum(result["shapley_values_rs"].values()), sum(contributions.values()))

    def test_exact_shapley_accounts_for_coalition_synergy(self):
        coalitions = {
            "": 0.0,
            "high_need": 0.0,
            "standard_need": 0.0,
            "high_need,standard_need": 100.0,
        }
        result = setushare.hybrid_nash_shapley_allocation(
            100.0, {"high_need": 1.0, "standard_need": 1.0}, coalitions
        )

        self.assertEqual(result["shapley_values_rs"], {"high_need": 50.0, "standard_need": 50.0})
        self.assertEqual(result["topup_method"], "shapley")
        self.assertAlmostEqual(result["distributed_value_rs"], 100.0)

    def test_allocation_rejects_incomplete_or_nonmonotonic_coalition_games(self):
        with self.assertRaisesRegex(ValueError, "every archetype coalition"):
            setushare.hybrid_nash_shapley_allocation(10.0, {"a": 1.0, "b": 1.0}, {"": 0.0, "a": 1.0})
        with self.assertRaisesRegex(ValueError, "non-negative Shapley"):
            setushare.hybrid_nash_shapley_allocation(
                10.0, {"a": 1.0, "b": 1.0}, {"": 0.0, "a": 10.0, "b": 0.0, "a,b": 5.0}
            )

    def test_vnm_split_conserves_value_or_reports_unallocated_remainder(self):
        split = setushare.virtual_net_metering_allocation(100.0, {"high_need": 3.0, "standard_need": 1.0})
        empty = setushare.virtual_net_metering_allocation(25.0, {"high_need": 0.0, "standard_need": 0.0})

        self.assertEqual(split["allocations_rs"], {"high_need": 75.0, "standard_need": 25.0})
        self.assertAlmostEqual(split["distributed_value_rs"] + split["unallocated_value_rs"], 100.0)
        self.assertEqual(empty["distributed_value_rs"], 0.0)
        self.assertEqual(empty["unallocated_value_rs"], 25.0)


if __name__ == "__main__":
    unittest.main()