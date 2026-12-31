import unittest
from datetime import datetime, timedelta, timezone

from live import bundle, settings


class _Conn:
    def __init__(self, row):
        self.row = row

    def execute(self, *_):
        return self

    def fetchone(self):
        return self.row


class ClockTimezoneTests(unittest.TestCase):
    def window(self, ts, slot):
        return bundle.current_window(_Conn((ts, 0, 1, slot)), "RN-1")

    def test_utc_reading_is_reported_in_indian_time(self):
        day_start, clock = self.window(datetime(2026, 6, 2, 12, 0, tzinfo=timezone.utc), 70)
        self.assertEqual(clock["ts"], "2026-06-02T17:30:00+05:30")
        self.assertEqual(clock["clock"], "17:30")
        self.assertEqual(day_start, datetime(2026, 6, 2, 0, 0, tzinfo=settings.IST))

    def test_midnight_rollover_uses_the_indian_date(self):
        # 18:30 UTC on 2 June is 00:00 on 3 June in India
        day_start, clock = self.window(datetime(2026, 6, 2, 18, 30, tzinfo=timezone.utc), 0)
        self.assertEqual(clock["ts"], "2026-06-03T00:00:00+05:30")
        self.assertEqual(day_start.astimezone(settings.IST).date().isoformat(), "2026-06-03")
        _, before = self.window(datetime(2026, 6, 2, 18, 15, tzinfo=timezone.utc), 95)
        self.assertEqual(before["ts"], "2026-06-02T23:45:00+05:30")

    def test_naive_reading_is_taken_as_indian_wall_clock_time(self):
        _, clock = self.window(datetime(2026, 6, 2, 17, 30), 70)
        self.assertEqual(clock["ts"], "2026-06-02T17:30:00+05:30")


if __name__ == "__main__":
    unittest.main()
