import unittest
import numpy as np

from setugrid import datagen, forecast as F
from setugrid.config import RN1, SCENARIOS, SLOTS_PER_DAY as N


class ForecastCalibrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = datagen.build_scenario_days(SCENARIOS["S2"], seed=42, n_days=45, feeder=RN1)

    def test_lgbm_quantiles_and_hierarchical_reconciliation(self):
        eng = F.ForecastEngine(feeder=RN1).fit(self.data, 0, 35)
        self.assertIsNotNone(eng.load_models.get("total"))
        self.assertIsNotNone(eng.solar_models)

        lp = eng.predict_load(self.data, 37)
        sp = eng.predict_solar(self.data, 37)

        # Monotonic quantiles for load and solar
        for q_lo, q_hi in ((0.10, 0.50), (0.50, 0.80), (0.80, 0.90)):
            self.assertTrue(np.all(lp["total"][q_lo] <= lp["total"][q_hi] + 1e-9))
            self.assertTrue(np.all(sp[q_lo] <= sp[q_hi] + 1e-9))

        # Hierarchical reconciliation identity: sum(components) == total at all 96 slots & quantiles
        for q in F.QUANTILES:
            comp_sum = sum(lp["components"][c][q] for c in F.COMPS)
            self.assertLess(np.max(np.abs(comp_sum - lp["total"][q])), 1e-9)

    def test_tobit_suppressed_demand_imputation_and_nll(self):
        # Construct data with forced curtailment on days 25..29 in evening slots 70..90
        d = {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in self.data.items()}
        d["grid_up"] = np.ones_like(self.data["grid_up"], dtype=bool)
        d["grid_up"][25:30, 70:90] = False

        cens = F.detect_curtailed_mask(d)
        self.assertTrue(np.all(cens[25:30, 70:90]))

        res = F.impute_suppressed_demand(d, 0, 30, RN1)
        true_tot = F._total_load_day(d, 27)[70:90]
        naive_tot = res["served"]["total"][27, 70:90]
        imp_tot = res["imputed"]["total"][27, 70:90]

        self.assertTrue(np.allclose(naive_tot, 0.0))
        self.assertLess(np.mean(np.abs(true_tot - imp_tot)), 0.25 * np.mean(np.abs(true_tot - naive_tot)))

        nll = F.tobit_nll(np.array([20.0, 20.0]), np.array([5.0, 5.0]), np.array([20.0, 0.0]), np.array([False, True]))
        self.assertTrue(np.isfinite(nll) and nll > 0.0)

    def test_cold_start_archetype_blending_up_to_7_days(self):
        prior_0 = F.fc_load_components(self.data, 0)
        tot_0 = sum(prior_0[c] for c in F.COMPS)
        self.assertEqual(tot_0.shape, (N,))
        self.assertTrue(np.all(tot_0 > 0.0))

        # Day 5 has n_avail = 4 < 7 -> cold-start blend differs from pure prior and pure lag
        blend_4 = F.fc_load_components(self.data, 5)
        pure_prior = F.archetype_prior(self.data, 5, RN1)
        self.assertFalse(np.allclose(blend_4["ess"], pure_prior["ess"]))

        eng_short = F.ForecastEngine(feeder=RN1).fit(self.data, 0, 4)
        pred_short = eng_short.predict_load(self.data, 5)
        self.assertEqual(pred_short["total"][0.50].shape, (N,))
        self.assertTrue(np.all(np.isfinite(pred_short["total"][0.50])))

    def test_cqr_online_adaptive_alpha_and_forecast_trust(self):
        cal = F.CQRCalibrator(alpha_target=0.20, gamma=0.10, cal_window=20)
        y_true = np.full(96, 50.0)
        lo_raw = np.full(96, 48.0)
        hi_raw = np.full(96, 52.0)
        cal.calibrate_batch([y_true] * 2, [lo_raw] * 2, [hi_raw] * 2)

        alpha_before = cal.alpha_t
        # Inject miscoverage: actuals far outside raw interval -> alpha_t must decrease (tighten) and margin widen
        y_miss = np.full(96, 65.0)
        cov = cal.update(y_miss, lo_raw, hi_raw)
        self.assertEqual(cov, 0.0)
        self.assertLess(cal.alpha_t, alpha_before)
        self.assertGreater(cal.margin, 0.0)

        # Feed well-calibrated days to build rolling trust history
        for _ in range(14):
            cal.update(np.linspace(44.0, 56.0, 96), lo_raw, hi_raw)
        trust = cal.trust_summary(window=14)
        self.assertEqual(trust["n_days"], 14)
        self.assertIn(trust["status"], ("trusted", "watch"))
        self.assertIsNotNone(trust["trust_score"])

    def test_correlated_joint_bootstrap_preserves_pairing_and_regime(self):
        lib = F.residual_library(self.data, F.LAG + 3, 35, feeder=RN1)
        # Inject known positive correlation between load ratio and solar kc delta on matching regime
        lib.lr[:, :] = 1.0
        lib.dk[:, :] = 0.0
        half = len(lib.lr) // 2
        lib.lr[:half, 40:60] = 0.85
        lib.dk[:half, 40:60] = -0.15
        lib.lr[half:, 40:60] = 1.15
        lib.dk[half:, 40:60] = 0.15
        lib.corr_ls = 0.75

        rng = np.random.default_rng(7)
        load_s, pv_s = F.bootstrap_paths(self.data, 37, lib, S=300, rng=rng)
        self.assertEqual(load_s.shape, (300, N))
        self.assertEqual(pv_s.shape, (300, N))

        # Joint samples should exhibit positive correlation between daytime load & solar deviations
        l_mid = load_s[:, 48]
        p_mid = pv_s[:, 48]
        r = float(np.corrcoef(l_mid, p_mid)[0, 1])
        self.assertGreater(r, 0.35)


if __name__ == "__main__":
    unittest.main()
