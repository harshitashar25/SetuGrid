"""The three states of a sharing day, the seeded example and automatic settlement."""
import os
import unittest
from datetime import date, datetime, timedelta

try:
    from live import api, settings, setushare
except ImportError:                                         # the live stack's packages are optional
    api = None


class _Conn:
    def __init__(self, row):
        self.row = row

    def execute(self, *_):
        return self

    def fetchone(self):
        return self.row


@unittest.skipIf(api is None, "live dependencies are not installed")
class DayState(unittest.TestCase):
    def test_each_state(self):
        target = (date(2026, 5, 2), 1.0)
        self.assertEqual(api._day_status(_Conn(None), "RN-1", target, True), "settled")
        self.assertEqual(api._day_status(_Conn(None), "RN-1", None, False), "in_progress")     # nothing released yet
        self.assertEqual(api._day_status(_Conn(None), "RN-1", target, False), "in_progress")   # routed, but that day is not over
        self.assertEqual(api._day_status(_Conn((1,)), "RN-1", target, False), "ready")
        self.assertEqual(api._day_status(_Conn(None), "RN-1", (None, 0.0), False), "ready")

    def test_a_day_with_no_shortfall_is_priced_at_zero_not_unpriced(self):
        releases = [dict(household_id="hh-a", routed_kwh=1.0, holdout=False)]
        zero, none = setushare.settle_credits(releases, [], 0.0), setushare.settle_credits(releases, [], None)
        self.assertEqual((zero["status"], zero["credits_total_rs"]), ("settled", 0))
        self.assertEqual(none["status"], "unpriced")


@unittest.skipUnless(os.environ.get("SETUSHARE_DB_TESTS") == "1", "requires the PostgreSQL app container")
class SeededExample(unittest.TestCase):
    def test_seed_is_settled_once_and_stays_out_of_live_totals(self):
        import psycopg

        from live import seed_example, settlement, worker
        from setugrid import export

        with psycopg.connect(settings.DATABASE_URL) as conn:
            rows = lambda: conn.execute("select count(*),sum(credits_total_rs) from share_settlements where dt_id='RN-1' and source='synthetic_seed'").fetchone()
            before = rows()
            self.assertEqual(before[0], 1, "run python -m live.migrate_static first")
            self.assertGreater(before[1], 0)
            cfg = worker.controller_cfg(conn, "RN-1", 30, settings.BATCH_DEMO_DAY - timedelta(days=30))
            self.assertIsNone(seed_example.seed(conn, export.DTS[0], cfg))                      # a second migration adds nothing
            self.assertEqual(rows(), before)
            with self.assertRaises(settlement.SettlementError) as again:                       # one settlement per feeder and day
                settlement.settle(conn, "RN-1", seed_example.SOURCE_DAY, "another-key-123", [], "system", "system")
            self.assertEqual(again.exception.status, 409)
            live = conn.execute("select coalesce(sum(j.credit_rs),0) from share_credit_journal j join share_settlements s on s.id=j.settlement_id "
                                "where j.dt_id='RN-1' and s.source<>'synthetic_seed' and s.settlement_period=%s", (seed_example.SOURCE_DAY,)).fetchone()[0]
            self.assertEqual(live, 0)

    def test_automatic_settlement_repeats_safely_and_never_raises(self):
        import psycopg

        from live import seed_example, worker

        class Runner:
            dt = dict(dt_id="RN-1")

        with psycopg.connect(settings.DATABASE_URL, autocommit=True) as conn:
            count = lambda: conn.execute("select count(*) from share_settlements where dt_id='RN-1'").fetchone()[0]
            before = count()
            worker.DtRunner._auto_settle(Runner(), conn, seed_example.SOURCE_DAY + timedelta(days=1))   # already settled: ignored
            worker.DtRunner._auto_settle(Runner(), conn, date(2001, 1, 2))                             # nothing released: ignored
            self.assertEqual(count(), before)
        worker.DtRunner._auto_settle(Runner(), None, date(2001, 1, 2))                                 # a broken connection is logged, not raised


if __name__ == "__main__":
    unittest.main()
