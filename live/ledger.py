"""PostgreSQL-backed M&V ledger. Same hash scheme as setugrid.control.Ledger (so the DISCOM View shows the same
8-character hash prefixes it always did), but rows go to the append-only mv_ledger table.

    hash_n = sha256( canonical_json(record_n + {"prev": hash_{n-1}}) )[:16]     (genesis prev = "0"*16)
"""
from __future__ import annotations
import hashlib, json
from setugrid.control import _jd
from .db import J

GENESIS = "0" * 16


class LedgerDiverged(RuntimeError):
    """A replayed step does not match the stored record, e.g. because the controller code changed since it was written."""


def canon(rec: dict) -> str:
    return json.dumps(rec, sort_keys=True, default=_jd)


class PgLedger:
    """Drop-in for control.Ledger inside sim.simulate_iter(): .append(rec) hashes, chains and inserts one row.

    Idempotent replay: if a row with this seq already exists (worker restarted and is replaying deterministic steps),
    its hash must equal the recomputed one - otherwise something diverged and we raise instead of forking the chain.
    """

    def __init__(self, conn, dt_id, battery_kwh, chain="live"):
        self.conn, self.dt_id, self.kwh, self.chain = conn, dt_id, int(battery_kwh), chain
        r = conn.execute("select seq, hash from mv_ledger where dt_id=%s and battery_kwh=%s and chain=%s order by seq desc limit 1",
                         (dt_id, self.kwh, chain)).fetchone()
        self.next_seq = 0 if r is None else r[0] + 1
        self.prev = GENESIS if r is None else r[1]
        self.base_seq = self.next_seq           # seq at construction; replayed rows are matched by (ts) below
        self.n = 0
        self.last = None
        self._known = {}
        self.cur_ts = None          # set by the worker before each step
        self.epoch = None

    def preload_known(self, since_ts):
        """Rows already stored at/after since_ts, keyed by ts, for idempotent replay."""
        for seq, ts, h, prev in self.conn.execute(
                "select seq, ts, hash, prev_hash from mv_ledger where dt_id=%s and battery_kwh=%s and chain=%s and ts>=%s order by seq",
                (self.dt_id, self.kwh, self.chain, since_ts)):
            self._known[ts] = (seq, h, prev)

    def seek_before(self, ts):
        """Position the chain so the next append continues from the last stored row strictly before ts."""
        r = self.conn.execute("select seq, hash from mv_ledger where dt_id=%s and battery_kwh=%s and chain=%s and ts<%s order by seq desc limit 1",
                              (self.dt_id, self.kwh, self.chain, ts)).fetchone()
        self.next_seq, self.prev = (0, GENESIS) if r is None else (r[0] + 1, r[1])

    def append(self, rec: dict, ts=None):
        rec = dict(rec)
        ts = ts or self.cur_ts
        rec["ts"] = ts.isoformat()                              # simulated wall-clock time of the step
        rec["epoch"] = self.epoch
        rec["prev"] = self.prev
        payload = canon(rec)
        h = hashlib.sha256(payload.encode()).hexdigest()[:16]
        if ts in self._known:                                   # replay of an already-stored step
            seq, h0, prev0 = self._known[ts]
            if h0 != h or prev0 != rec["prev"]:
                raise LedgerDiverged(f"ledger replay diverged at {self.dt_id}/{self.kwh} ts={ts}: stored {h0} != recomputed {h}")
            self.prev, self.next_seq = h, seq + 1
        else:
            self.conn.execute(
                "insert into mv_ledger(dt_id,battery_kwh,chain,seq,ts,payload,record,prev_hash,hash) values (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (self.dt_id, self.kwh, self.chain, self.next_seq, ts, payload, J(json.loads(payload)), rec["prev"], h))
            self.prev, self.next_seq = h, self.next_seq + 1
            self.n += 1
        rec["hash"] = h
        self.last = rec
        return rec


def verify_chain(conn, dt_id, battery_kwh, chain="live"):
    """Recompute every hash from the stored payload and check linkage. Returns (ok, n_rows, first_bad_seq)."""
    prev, n = GENESIS, 0
    for seq, payload, ph, h in conn.execute(
            "select seq, payload, prev_hash, hash from mv_ledger where dt_id=%s and battery_kwh=%s and chain=%s order by seq",
            (dt_id, int(battery_kwh), chain)):
        rec = json.loads(payload)
        if rec.get("prev") != prev or ph != prev:
            return False, n, seq
        if hashlib.sha256(payload.encode()).hexdigest()[:16] != h:
            return False, n, seq
        prev, n = h, n + 1
    return True, n, None
