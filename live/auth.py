"""Minimal JWT auth with three hard-coded DEMO accounts (see settings.DEMO_USERS). Not production auth:
no user store, no password reset, plain-text demo passwords (override via PW_* env vars).

Roles
  discom_operator     all DTs; may also change the demo clock speed
  community_operator  only the DT(s) listed on the account (RN-1 for the demo account)
  viewer              public read-only demo: all DTs, no write/admin endpoints
"""
from __future__ import annotations
import hmac, time
import jwt
from fastapi import Depends, HTTPException, Request, WebSocket
from . import settings

ALGO = "HS256"


def authenticate(username: str, password: str):
    u = settings.DEMO_USERS.get(username)
    if not u or not hmac.compare_digest(u["password"], password):
        return None
    return username, u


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


limiter = LoginLimiter()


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
