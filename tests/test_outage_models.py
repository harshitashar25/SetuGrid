import unittest

import numpy as np

from setugrid import outage_models as OM
from setugrid.control import outage_survival
from setugrid.config import SLOTS_PER_DAY as N

MODELS = (OM.RollingOutageModel, OM.TimeOfDayOutageModel)


def cut(day, slot, dur, **kw):
    return dict(dict(day=day, start=day * N + slot, dur=dur, kind="trip", announced=False), **kw)


def masks(model, **kw):
    return model.sample_masks(np.random.default_rng(1), 500, "all", **kw)


class NoLookAheadTests(unittest.TestCase):
    PAST = [cut(d, 40, 4) for d in range(0, 80, 3)]
    FUTURE = [cut(d, 8, 30) for d in range(80, 120)]

    def test_events_after_the_forecast_time_change_nothing(self):
        for cls in MODELS:
            a, b = cls.fit(self.PAST, None, 80), cls.fit(self.PAST + self.FUTURE, None, 80)
            np.testing.assert_array_equal(masks(a), masks(b))
            np.testing.assert_array_equal(a.durations(), b.durations())

    def test_a_cut_still_running_at_the_boundary_is_cut_off_there(self):
        m = OM.RollingOutageModel.fit([cut(79, 90, 50)], None, 80)
        self.assertEqual(m.durations().tolist(), [6])                   # the 6 slots seen before midnight, not 50
        self.assertEqual(int(m.all_days.sum()), 6)

    def test_only_the_last_sixty_days_are_used(self):
        old = [cut(d, 0, 96) for d in range(0, 40)]
        for cls in MODELS:
            m = cls.fit(old, None, 100)
            self.assertEqual(m.history_days, 60)
            self.assertFalse(masks(m).any())
            self.assertEqual(len(m.durations()), 0)


class ShortHistoryTests(unittest.TestCase):
    def test_with_less_than_sixty_days_every_day_is_used(self):
        for cls in MODELS:
            m = cls.fit([cut(0, 10, 4), cut(1, 10, 4), cut(2, 10, 4)], None, 3)
            self.assertEqual(m.history_days, 3)
            self.assertEqual(masks(m).sum(1).tolist(), [4] * 500)

    def test_with_no_history_only_announced_cuts_are_sampled(self):
        for cls in MODELS:
            m = cls.fit([], None, 0)
            self.assertFalse(masks(m).any())
            self.assertEqual(masks(m, known_events=[(70, 8)]).sum(1).tolist(), [8] * 500)
            self.assertEqual(len(m.durations()), 0)
            self.assertAlmostEqual(outage_survival(m.durations(), 4)[4], 0.5)

    def test_announced_history_is_not_replayed_on_top_of_the_day_ahead_list(self):
        events = [cut(d, 70, 8, kind="curtail", announced=True) for d in range(10)]
        m = OM.RollingOutageModel.fit(events, None, 10)
        self.assertEqual(int(masks(m).sum()), 500 * 8)
        self.assertFalse(masks(m, known_events=[]).any())


class AciTests(unittest.TestCase):
    def test_level_rises_after_a_miss_and_falls_after_a_hit(self):
        self.assertGreater(OM.aci_level(0.8, 0.8, False, 0.05), 0.8)
        self.assertLess(OM.aci_level(0.8, 0.8, True, 0.05), 0.8)
        self.assertEqual(OM.aci_level(0.99, 0.9, False, 0.5), 1.0)


if __name__ == "__main__":
    unittest.main()
