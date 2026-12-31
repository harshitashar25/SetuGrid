"""Replaying stored steps after a restart: identical records are accepted, changed ones are refused."""
import unittest
from datetime import datetime, timezone

from live.ledger import LedgerDiverged, PgLedger


class Rows(list):
    def fetchone(self):
        return self[0] if self else None


class Conn:
    def __init__(self): self.inserts = []

    def execute(self, sql, params=()):
        if sql.startswith("insert"): self.inserts.append(params)
        return Rows()


class LedgerReplayTests(unittest.TestCase):
    TS = datetime(2026, 6, 19, tzinfo=timezone.utc)

    def replay(self, rec):
        first = PgLedger(Conn(), "RN-1", 30); stored = first.append({"kw": 1.0}, self.TS)
        again = PgLedger(Conn(), "RN-1", 30); again._known[self.TS] = (0, stored["hash"], stored["prev"])
        return again, again.append(rec, self.TS), stored

    def test_same_step_is_accepted_without_a_second_row(self):
        led, rec, stored = self.replay({"kw": 1.0})
        self.assertEqual(rec["hash"], stored["hash"]); self.assertEqual(led.conn.inserts, [])

    def test_changed_step_raises_instead_of_forking_the_chain(self):
        with self.assertRaises(LedgerDiverged): self.replay({"kw": 2.0})


if __name__ == "__main__":
    unittest.main()
