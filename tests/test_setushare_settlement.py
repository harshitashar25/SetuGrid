import unittest

from live import setushare


class SetuShareSettlementTests(unittest.TestCase):
    def test_evidence_tiers_apply_configured_multipliers(self):
        releases = [
            {"household_id": "hh-a", "routed_kwh": 1.0, "holdout": False},
            {"household_id": "hh-b", "routed_kwh": 1.0, "holdout": False},
            {"household_id": "hh-c", "routed_kwh": 1.0, "holdout": False},
        ]
        evidence = [
            {"household_id": "hh-a", "evidence_tier": "E0"},
            {"household_id": "hh-b", "evidence_tier": "E1"},
            {"household_id": "hh-c", "evidence_tier": "E2"},
        ]

        result = setushare.settle_credits(releases, evidence, 1.0)
        credits = {row["household_id"]: row["credit_rs"] for row in result["households"]}

        self.assertEqual(credits, {"hh-a": 0.5, "hh-b": 0.8, "hh-c": 1.0})
        self.assertEqual(result["status"], "settled")
        self.assertFalse(result["payments_enabled"])

    def test_household_cap_and_beta_value_budget_are_both_enforced(self):
        capped = setushare.settle_credits(
            [{"household_id": "hh-cap", "routed_kwh": 10.0, "holdout": False}], [], 100.0
        )
        self.assertEqual(capped["households"][0]["credit_rs"], setushare.SETTLEMENT_ASSUMPTIONS["per_household_credit_cap_rs"])

        guarded = setushare.settle_credits(
            [{"household_id": "hh-budget", "routed_kwh": 1.0, "holdout": False}],
            [{"household_id": "hh-budget", "evidence_tier": "E2"}],
            100.0,
        )
        self.assertLessEqual(guarded["credits_total_rs"], guarded["beta"] * guarded["value_rs"])
        self.assertEqual(guarded["credits_total_rs"], guarded["payout_budget_rs"])
        self.assertGreaterEqual(guarded["budget_remaining_rs"], 0.0)

    def test_holdout_hardship_and_overclaim_flags_are_applied(self):
        result = setushare.settle_credits(
            [
                {"household_id": "hh-hardship", "routed_kwh": 2.0, "holdout": False},
                {"household_id": "hh-holdout", "routed_kwh": 2.0, "holdout": True},
            ],
            [
                {"household_id": "hh-hardship", "evidence_tier": "E2", "claimed_released_kwh": 4.0},
                {"household_id": "hh-holdout", "evidence_tier": "E2"},
            ],
            1.0,
            hardship={"hh-hardship": True},
        )
        rows = {row["household_id"]: row for row in result["households"]}

        self.assertEqual(rows["hh-hardship"]["accepted_kwh"], 2.0)
        self.assertEqual(rows["hh-hardship"]["rejected_kwh"], 2.0)
        self.assertIn("claim_exceeds_persisted_release", rows["hh-hardship"]["anomaly_flags"])
        self.assertTrue(rows["hh-hardship"]["hardship_protected"])
        self.assertGreater(rows["hh-hardship"]["credit_rs"], 0.0)
        self.assertTrue(rows["hh-holdout"]["holdout"])
        self.assertEqual(rows["hh-holdout"]["accepted_kwh"], 0.0)
        self.assertEqual(rows["hh-holdout"]["credit_rs"], 0.0)

    def test_hardship_requires_multiple_days_of_underuse(self):
        history = {
            "hh-chronic": [
                {"target_day": f"2030-01-0{day}", "essential_used_kwh": 0.5, "essential_floor_kwh": 1.0}
                for day in (1, 2, 3)
            ],
            "hh-normal": [
                {"target_day": f"2030-01-0{day}", "essential_used_kwh": 1.0, "essential_floor_kwh": 1.0}
                for day in (1, 2, 3)
            ],
            "hh-short-history": [
                {"target_day": "2030-01-03", "essential_used_kwh": 0.0, "essential_floor_kwh": 1.0}
            ],
        }
        flags = setushare.hardship_flags(history)
        self.assertTrue(flags["hh-chronic"])
        self.assertFalse(flags["hh-normal"])
        self.assertFalse(flags["hh-short-history"])

    def test_missing_shadow_price_is_unpriced(self):
        result = setushare.settle_credits(
            [{"household_id": "hh-a", "routed_kwh": 3.0, "holdout": False}], [], None
        )
        self.assertEqual(result["status"], "unpriced")
        self.assertIsNone(result["applied_rate_rs_per_kwh"])
        self.assertEqual(result["credits_total_rs"], 0.0)

    def test_rejects_duplicate_or_unknown_evidence_records(self):
        release = [{"household_id": "hh-a", "routed_kwh": 1.0, "holdout": False}]
        with self.assertRaisesRegex(ValueError, "unique"):
            setushare.settle_credits(release, [
                {"household_id": "hh-a"}, {"household_id": "hh-a"}
            ], 1.0)
        with self.assertRaisesRegex(ValueError, "without persisted"):
            setushare.settle_credits(release, [{"household_id": "hh-b"}], 1.0)


if __name__ == "__main__":
    unittest.main()