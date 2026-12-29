"""Signed actuator commands: HMAC-SHA256 over feeder, setpoint, mode, timestamp and sequence number.

Protection ENDS AT THE ADAPTER: Modbus has no place to carry a signature, so whatever can reach the device's Modbus port can command
it. Keep that port on an isolated network."""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import datetime, timezone


def signature(key: bytes, feeder: str, batt_kw, island_mode, issued_ts: datetime, seq: int) -> str:
    message = json.dumps([feeder, float(batt_kw), island_mode, issued_ts.isoformat(), seq], separators=(",", ":"))
    return hmac.new(key, message.encode(), hashlib.sha256).hexdigest()


def command(key: bytes, feeder: str, batt_kw, island_mode) -> dict:
    """Keyword arguments for write_setpoint. The sequence number is the clock in nanoseconds, so it keeps rising across restarts."""
    issued, seq = datetime.now(timezone.utc), time.time_ns()
    return dict(batt_kw=float(batt_kw), island_mode=island_mode, issued_ts=issued, seq=seq,
                signature=signature(key, feeder, batt_kw, island_mode, issued, seq))
