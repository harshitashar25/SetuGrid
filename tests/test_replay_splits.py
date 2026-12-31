"""The three sets of replay weeks must not overlap, and side runs must not overwrite the headline file."""
import os
import unittest
from datetime import timedelta

from setugrid import replay as R


class Splits(unittest.TestCase):
    def test_no_day_is_in_two_splits(self):
        days = {s: {b + j for b in R.week_blocks(s) for j in range(R.BLOCK_DAYS)} for s in R.FIRST_DAY}
        self.assertFalse(days["test"] & days["tune"])
        self.assertFalse(days["test"] & days["extra"])
        self.assertFalse(days["tune"] & days["extra"])
        self.assertEqual({(R.START + timedelta(days=d)).day for d in days["extra"]}, set(range(15, 22)))

    def test_only_the_real_test_run_writes_replay_json(self):
        headline = os.path.join(R.ROOT, "out", "replay.json")
        self.assertEqual(R.default_out("test"), headline)
        for other in (R.default_out("extra"), R.default_out("tune"), R.default_out("test", load_scale=1.4),
                      R.default_out("test", risk_only=True)):
            self.assertNotEqual(other, headline)


if __name__ == "__main__":
    unittest.main()
