"""JWT sign-in for the three accounts in the users table (scrypt hashes). No self-service: no sign-up, no password reset.

Roles
  discom_operator     all DTs; may also change the demo clock speed and send utility events
  community_operator  only the DT(s) listed on the account (RN-1 for the demo account)
  viewer              public read-only demo: all DTs, no write/admin endpoints
"""
from __future__ import annotations
import hashlib, logging, time
import jwt
import redis
from fastapi import Depends, HTTPException, Request, WebSocket
from . import settings, passwords

log = logging.getLogger("uvicorn.error")

ALGO = "HS256"


def authenticate(conn, username: str, password: str):
    """(username, user) or None. An unknown name costs the same work as a wrong password."""
    row = conn.execute("select role,dts,name,pw_hash from users where username=%s", (username,)).fetchone()
    if not passwords.verify(password, row[3] if row else passwords.DUMMY) or not row:
        return None
    return username, dict(role=row[0], dts=row[1], name=row[2])


class LoginLimiter:
    """Slows password guessing: after `most` failures for one account from one address, refuse until the window passes. In memory, per process."""

    def __init__(self, most=8, window_s=300, clock=time.monotonic):
        self.most, self.window, self.clock, self.failed = most, window_s, clock, {}

    def wait_s(self, key):
        now = self.clock()
        recent = [t for t in self.failed.get(key, []) if now - t < self.window]
        if recent:
            self.failed[key] = recent
        else:
            self.failed.pop(key, None)
        return int(self.window - (now - recent[0])) + 1 if len(recent) >= self.most else 0

    def fail(self, key):
        if len(self.failed) > 10_000:                      # a flood of made-up names must not fill the memory
            self.failed.clear()
        self.failed.setdefault(key, []).append(self.clock())


class SharedLimiter:
    """The same rule kept in Redis, so it holds across processes and restarts. Counts every attempt before the password is checked
    (parallel guesses cannot slip past) and forgets the count on success. Falls back to this process's memory if Redis is down."""

    # INCR and EXPIRE in one script, so a counter can never be left without an expiry
    SCRIPT = "local n = redis.call('INCR', KEYS[1]) if n == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end return {n, redis.call('TTL', KEYS[1])}"

    def __init__(self, client, most=8, window_s=300):
        self.r, self.most, self.window, self.local = client, most, window_s, LoginLimiter(most, window_s)

    @staticmethod
    def _key(username, address):
        return "login:" + hashlib.sha256(f"{username}\x00{address}".encode()).hexdigest()

    def attempt(self, username, address) -> int:
        """0 if the attempt may go ahead, otherwise the seconds to wait."""
        key = self._key(username, address)
        try:
            n, ttl = self.r.eval(self.SCRIPT, 1, key, self.window)
            return max(int(ttl), 1) if n > self.most else 0
        except redis.RedisError as e:
            log.warning("login limiter: Redis unavailable (%s); counting in this process only", type(e).__name__)
            wait = self.local.wait_s(key)
            if not wait:
                self.local.fail(key)
            return wait

    def clear(self, username, address):
        key = self._key(username, address)
        self.local.failed.pop(key, None)
        try:
            self.r.delete(key)
        except redis.RedisError as e:
            log.warning("login limiter: Redis unavailable (%s); could not clear a count", type(e).__name__)


limiter = SharedLimiter(redis.Redis.from_url(settings.REDIS_URL, socket_timeout=0.5, socket_connect_timeout=0.5))


def make_token(username: str, u: dict) -> str:
    now = int(time.time())
    return jwt.encode(dict(sub=username, role=u["role"], dts=u["dts"], name=u["name"], iat=now, exp=now + 3600 * settings.JWT_TTL_HOURS),
                      settings.JWT_SECRET, algorithm=ALGO)


def decode(token: str) -> dict:
    try:
        return jwt.decode(token, settings.JWT_SECRET, algorithms=[ALGO])
    except jwt.PyJWTError as e:
        raise HTTPException(401, f"invalid or expired token ({e.__class__.__name__})")


def current_user(request: Request) -> dict:
    h = request.headers.get("authorization", "")
    if not h.lower().startswith("bearer "):
        raise HTTPException(401, "missing bearer token")
    return decode(h[7:])


def can_see(user: dict, dt_id: str) -> bool:
    return user["dts"] == "*" or dt_id in user["dts"]


def require_dt(dt_id: str, user: dict = Depends(current_user)) -> dict:
    if not can_see(user, dt_id):
        raise HTTPException(403, f"role {user['role']} has no access to {dt_id}")
    return user


def require_operator_dt(dt_id: str, user: dict = Depends(current_user)) -> dict:
    if user["role"] not in ("community_operator", "discom_operator"):
        raise HTTPException(403, "operator role required")
    if not can_see(user, dt_id):
        raise HTTPException(403, f"role {user['role']} has no access to {dt_id}")
    return user


def require_discom(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "discom_operator":
        raise HTTPException(403, "DISCOM operator role required")
    return user


async def ws_user(ws: WebSocket) -> dict | None:
    """The token travels as a WebSocket subprotocol ("bearer", token): in the address it would end up in server and proxy logs."""
    offered = ws.scope.get("subprotocols") or []
    tok = offered[1] if len(offered) == 2 and offered[0] == "bearer" else ""
    try:
        return decode(tok)
    except HTTPException:
        return None
