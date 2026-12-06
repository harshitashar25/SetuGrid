"""Minimal JWT auth with three hard-coded DEMO accounts (see settings.DEMO_USERS). Not production auth:
no user store, no password reset, no rate limiting, plain-text demo passwords (override via PW_* env vars).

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
    tok = ws.query_params.get("token", "")
    try:
        return decode(tok)
    except HTTPException:
        return None
