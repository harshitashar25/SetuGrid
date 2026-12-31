"""Who did what: an append-only table (the database refuses updates and deletes). Call it inside the action's own transaction."""
from __future__ import annotations

import hashlib
import json


def payload_hash(payload) -> str:
    """SHA-256 of the canonical JSON: sorted keys, no spaces."""
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def record(conn, username: str, role: str, action: str, payload) -> None:
    conn.execute("insert into audit_log(username,role,action,payload_hash) values (%s,%s,%s,%s)", (username, role, action, payload_hash(payload)))
