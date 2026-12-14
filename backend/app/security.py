"""Passwords, sessions, API keys, CSRF and the request dependencies that use them."""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .db import get_db
from .models import ApiKey, AppSecret, User, now

_secret: str | None = None


def secret() -> str:
    """The key that signs sessions. Set FL_SECRET_KEY, or in production on a server database one is
    generated on first start and kept in the database, so sessions survive restarts."""
    global _secret
    if _secret:
        return _secret
    s = settings()
    if s.secret_key != "dev-only-change-me" or not s.production:
        _secret = s.secret_key
        return _secret
    from .db import SessionLocal
    with SessionLocal() as db:
        row = db.get(AppSecret, "session_key")
        if not row:
            db.add(AppSecret(name="session_key", value=secrets.token_urlsafe(48)))
            try:
                db.commit()
            except Exception:  # noqa: BLE001 - another worker made it first
                db.rollback()
            row = db.get(AppSecret, "session_key")
        _secret = row.value
    return _secret

SESSION_COOKIE = "fl_session"
SESSION_DAYS = 30
CSRF_HEADER = "x-fontlens"           # any value; a custom header forces a CORS preflight
_ph = PasswordHasher()


# ---------- passwords ----------

def hash_password(pw: str) -> str:
    return _ph.hash(pw)


def verify_password(pw: str, hashed: str | None) -> bool:
    if not hashed:
        _ph.hash(pw)  # same work either way, so timing doesn't reveal which accounts have passwords
        return False
    try:
        return _ph.verify(hashed, pw)
    except (VerifyMismatchError, InvalidHashError):
        return False


def check_password_strength(pw: str) -> None:
    if len(pw) < 10:
        raise HTTPException(400, "Use at least 10 characters for your password.")
    if len(pw) > 200:
        raise HTTPException(400, "That password is too long.")
    if pw.lower() in {"password12", "1234567890", "qwertyuiop", "fontlens123"}:
        raise HTTPException(400, "That password is too common. Pick another.")


# ---------- tokens ----------

def sha256(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def new_token() -> tuple[str, str]:
    """Returns (token for the user, hash to store)."""
    t = secrets.token_urlsafe(32)
    return t, sha256(t)


def ip_hash(request: Request) -> str:
    ip = request.client.host if request.client else "unknown"
    return hmac.new(secret().encode(), ip.encode(), hashlib.sha256).hexdigest()


def sign(payload: str, secret: str) -> str:
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


# ---------- sessions ----------

def set_session(response: Response, user: User) -> None:
    exp = datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)
    token = jwt.encode({"sub": user.id, "sv": user.session_version, "exp": exp}, secret(), "HS256")
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True,
                        secure=settings().production, samesite="lax", path="/")


def clear_session(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")


def _session_user(request: Request, db: Session) -> User | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    try:
        data = jwt.decode(token, secret(), algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    user = db.get(User, data.get("sub"))
    if not user or user.session_version != data.get("sv"):
        return None
    return user


def optional_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    user = _session_user(request, db)
    if user and request.method not in ("GET", "HEAD", "OPTIONS") and CSRF_HEADER not in request.headers:
        raise HTTPException(403, "Missing X-FontLens header.")
    if user and user.suspended_at:
        raise HTTPException(403, "This account is suspended. Contact support.")
    return user


def current_user(user: User | None = Depends(optional_user)) -> User:
    if not user:
        raise HTTPException(401, "Sign in to continue.")
    return user


def verified_user(user: User = Depends(current_user)) -> User:
    if not user.email_verified:
        raise HTTPException(403, "Verify your email address first. Check your inbox for the link.")
    return user


def admin_user(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(403, "Admins only.")
    return user


# ---------- API keys ----------

KEY_PREFIX = "fl_live_"


def make_api_key() -> tuple[str, str, str]:
    """Returns (full key shown once, stored hash, display prefix)."""
    body = secrets.token_urlsafe(30)
    key = KEY_PREFIX + body
    return key, sha256(key), key[: len(KEY_PREFIX) + 6]


def api_key_auth(request: Request, db: Session = Depends(get_db)) -> ApiKey:
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(401, "Missing API key. Send Authorization: Bearer <api_key>.")
    key = db.scalar(select(ApiKey).where(ApiKey.key_hash == sha256(auth[7:].strip())))
    if not key or key.revoked_at:
        raise HTTPException(401, "Invalid or revoked API key.")
    owner = db.get(User, key.user_id)
    if not owner or owner.suspended_at:
        raise HTTPException(403, "This API key's account is suspended.")
    key.last_used_at = now()
    db.commit()
    request.state.api_key = key
    request.state.api_user = owner
    return key
