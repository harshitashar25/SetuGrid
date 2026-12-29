"""Password hashing with scrypt. The parameters are stored with each hash, so they can be raised later without breaking old ones."""
from __future__ import annotations

import hashlib
import hmac
import secrets

N, R, P, KEY_LEN = 2**14, 8, 5, 32           # about 16 MB and a fraction of a second per check; larger n exceeds Python's default maxmem


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P, dklen=KEY_LEN)
    return f"scrypt${N}${R}${P}${salt.hex()}${key.hex()}"


def verify(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, key = stored.split("$")
        if scheme != "scrypt":
            return False
        got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=len(key) // 2)
    except (ValueError, OverflowError, MemoryError):
        return False
    return hmac.compare_digest(got, bytes.fromhex(key))


# checked against when the username does not exist, so that answer takes as long as a wrong password
DUMMY = hash_password(secrets.token_hex(16))
