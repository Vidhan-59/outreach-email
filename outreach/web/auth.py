"""Login for the online dashboard: one shared password and a signed session cookie. Stdlib only.

The password is the DASHBOARD_PASSWORD setting in Vercel (or DASHBOARD_PASSWORD_HASH, made with
"python -m outreach hash-password", if you'd rather not store it as typed). The cookie is signed with
SESSION_SECRET if set, else with a random key the app creates once and keeps in the database, so nothing else
needs setting up. Too many wrong passwords from one address are refused for a while."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time

from .. import paths, storage

COOKIE = "so_session"
SESSION_DAYS = 30
ITERATIONS = 310_000
MAX_FAILURES, FAILURE_WINDOW = 8, 15 * 60          # 8 wrong passwords in 15 minutes -> wait
FAILURES_FILE = paths.RUNS / "login-failures.json"
SECRET_BLOB = "auth/session-key"
_db_secret: bytes | None = None


class LockedOut(Exception):
    """Too many wrong passwords from this address recently."""


class NotConfigured(Exception):
    """DASHBOARD_PASSWORD_HASH or SESSION_SECRET is missing: nobody can log in (fail closed)."""


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def hash_password(password: str, salt: bytes | None = None, iterations: int = ITERATIONS) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, iterations, salt, digest = stored.strip().split("$")
        if scheme != "pbkdf2_sha256":
            return False
        got = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), _unb64(salt), int(iterations))
        return hmac.compare_digest(got, _unb64(digest))
    except (ValueError, TypeError):
        return False


def _secret() -> bytes:
    secret = os.environ.get("SESSION_SECRET", "")
    if secret:
        if len(secret) < 32:
            raise NotConfigured("SESSION_SECRET is shorter than 32 characters (or remove it: the app makes its own).")
        return secret.encode()
    return _database_secret()


def _database_secret() -> bytes:
    """A random signing key, created once and kept in the database (the first instance to save it wins)."""
    global _db_secret
    if _db_secret is None:
        store = storage.blobs()
        found = store.get(SECRET_BLOB)
        if found is None:
            store.put(SECRET_BLOB, secrets.token_bytes(48), expect=0)
            found = store.get(SECRET_BLOB)
        _db_secret = bytes(found.data)
    return _db_secret


def _check_password(password: str) -> bool:
    stored = os.environ.get("DASHBOARD_PASSWORD_HASH", "").strip()
    if stored:
        return verify_password(password, stored)
    plain = os.environ.get("DASHBOARD_PASSWORD", "")
    return bool(plain) and hmac.compare_digest(hashlib.sha256(password.encode()).digest(),
                                               hashlib.sha256(plain.encode()).digest())


def check_config() -> None:
    if 0 < len(os.environ.get("SESSION_SECRET", "")) < 32:
        raise NotConfigured("SESSION_SECRET is shorter than 32 characters (or remove it: the app makes its own).")
    hashed = os.environ.get("DASHBOARD_PASSWORD_HASH", "").strip()
    if hashed and not hashed.startswith("pbkdf2_sha256$"):
        raise NotConfigured("DASHBOARD_PASSWORD_HASH is not valid (make it with: python -m outreach hash-password).")
    if not hashed and len(os.environ.get("DASHBOARD_PASSWORD", "")) < 8:
        raise NotConfigured("add DASHBOARD_PASSWORD (8+ characters) in Vercel > Settings > Environment Variables, "
                            "then redeploy.")


def make_token(now: float | None = None) -> str:
    body = _b64(json.dumps({"exp": int((now or time.time()) + SESSION_DAYS * 86400),
                            "n": secrets.token_hex(8)}).encode())
    sig = _b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def valid_token(token: str | None, now: float | None = None) -> bool:
    if not token or "." not in token:
        return False
    body, sig = token.rsplit(".", 1)
    want = _b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, want):
        return False
    try:
        return json.loads(_unb64(body))["exp"] > (now or time.time())
    except (ValueError, KeyError, TypeError):
        return False


def cookie_header(token: str, max_age: int = SESSION_DAYS * 86400) -> str:
    return f"{COOKIE}={token}; Path=/; Max-Age={max_age}; HttpOnly; Secure; SameSite=Strict"


def token_from(cookie_header_value: str | None) -> str | None:
    for part in (cookie_header_value or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == COOKIE:
            return value
    return None


# --------------------------------------------------------------------------- wrong-password limit
def _failures() -> dict:
    try:
        data = json.loads(storage.read_text(FAILURES_FILE) or "{}")
    except (ValueError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def locked_out(ip: str, now: float | None = None) -> bool:
    now = now or time.time()
    recent = [t for t in _failures().get(ip, []) if now - t < FAILURE_WINDOW]
    return len(recent) >= MAX_FAILURES


def record_failure(ip: str, now: float | None = None) -> None:
    now = now or time.time()
    data = {k: [t for t in v if now - t < FAILURE_WINDOW] for k, v in _failures().items()}
    data[ip] = data.get(ip, []) + [now]
    storage.write_text(FAILURES_FILE, json.dumps({k: v for k, v in data.items() if v}))


def login(password: str, ip: str) -> str | None:
    """A session token for the right password, else None. Raises LockedOut while locked out."""
    if locked_out(ip):
        raise LockedOut("Too many wrong passwords. Try again in 15 minutes.")
    if _check_password(password or ""):
        return make_token()
    record_failure(ip)
    return None
