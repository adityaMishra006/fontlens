"""Accounts: email + password, Google OAuth, verification and password reset (FR-AC-1, FR-AC-2)."""
from __future__ import annotations

import secrets
from datetime import timedelta
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import emailer
from ..config import settings
from ..db import get_db
from ..limits import hit, ip_limit
from ..models import EmailToken, User, now
from ..security import (check_password_strength, clear_session, current_user, hash_password, new_token,
                        set_session, sha256, verify_password)

router = APIRouter(prefix="/api/auth", tags=["account"])


class SignupIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)
    name: str = Field("", max_length=120)


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(max_length=200)


class EmailIn(BaseModel):
    email: EmailStr


class TokenIn(BaseModel):
    token: str = Field(max_length=100)


class ResetIn(BaseModel):
    token: str = Field(max_length=100)
    password: str = Field(max_length=200)


class ChangePasswordIn(BaseModel):
    current_password: str = Field("", max_length=200)
    new_password: str = Field(max_length=200)


class ProfileIn(BaseModel):
    name: str | None = Field(None, max_length=120)
    training_consent: bool | None = None
    country: str | None = Field(None, min_length=2, max_length=2)


def user_view(u: User) -> dict:
    return {
        "id": u.id, "email": u.email, "name": u.name, "email_verified": u.email_verified, "is_admin": u.is_admin,
        "auth_provider": u.auth_provider, "has_password": bool(u.password_hash),
        "plan": {"id": u.plan.id, "name": u.plan.name, "daily_quota": settings().user_daily_quota,
                 "history_limit": u.plan.history_limit, "features": u.plan.features_json},
        "training_consent": u.training_consent, "country": u.country,
        "created_at": u.created_at.isoformat() + "Z",
    }


def _normalise(email: str) -> str:
    return email.strip().lower()


def _apply_admin(u: User) -> None:
    if u.email in {e.lower() for e in settings().admin_emails}:
        u.is_admin = True


def send_token(db: Session, user: User, purpose: str) -> None:
    db.query(EmailToken).filter(EmailToken.user_id == user.id, EmailToken.purpose == purpose,
                                EmailToken.used_at.is_(None)).delete()
    token, h = new_token()
    hours = 48 if purpose == "verify" else 1
    db.add(EmailToken(user_id=user.id, purpose=purpose, token_hash=h, expires_at=now() + timedelta(hours=hours)))
    db.commit()
    base = settings().public_url.rstrip("/")
    if purpose == "verify":
        emailer.send(user.email, "Confirm your FontLens email",
                     f"Hi {user.name or 'there'},\n\nConfirm your email address to finish setting up FontLens:\n"
                     f"{base}/#/verify?token={token}\n\nThe link works for 48 hours. If you didn't sign up, ignore this email.")
    else:
        emailer.send(user.email, "Reset your FontLens password",
                     f"Someone asked to reset the password for this FontLens account.\n\nChoose a new password:\n"
                     f"{base}/#/reset?token={token}\n\nThe link works for 1 hour. If it wasn't you, ignore this email: "
                     "your password hasn't changed.")


def use_token(db: Session, token: str, purpose: str) -> User:
    row = db.scalar(select(EmailToken).where(EmailToken.token_hash == sha256(token), EmailToken.purpose == purpose))
    if not row or row.used_at or row.expires_at < now():
        raise HTTPException(400, "This link has expired or was already used. Request a new one.")
    row.used_at = now()
    return db.get(User, row.user_id)


@router.post("/signup", status_code=201)
def signup(body: SignupIn, request: Request, response: Response, db: Session = Depends(get_db)):
    ip_limit(request)
    hit(f"signup:{request.client.host if request.client else ''}", 10, 3600)
    email = _normalise(body.email)
    check_password_strength(body.password)
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(409, "An account with this email already exists. Log in instead.")
    user = User(email=email, name=body.name.strip(), password_hash=hash_password(body.password))
    _apply_admin(user)
    db.add(user)
    db.commit()
    send_token(db, user, "verify")
    set_session(response, user)
    return {"user": user_view(user)}


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    ip_limit(request)
    email = _normalise(body.email)
    hit(f"login:{email}", 10, 900)  # slows password guessing against one account
    user = db.scalar(select(User).where(User.email == email))
    if not verify_password(body.password, user.password_hash if user else None):
        raise HTTPException(401, "Email or password is incorrect.")
    if user.suspended_at:
        raise HTTPException(403, "This account is suspended. Contact support.")
    _apply_admin(user)
    db.commit()
    set_session(response, user)
    return {"user": user_view(user)}


@router.post("/logout")
def logout(response: Response):
    clear_session(response)
    return {"ok": True}


@router.post("/logout-all")
def logout_all(response: Response, user: User = Depends(current_user), db: Session = Depends(get_db)):
    user.session_version += 1
    db.commit()
    clear_session(response)
    return {"ok": True}


@router.get("/me")
def me(request: Request, db: Session = Depends(get_db)):
    from ..security import _session_user
    user = _session_user(request, db)
    return {"user": user_view(user) if user and not user.suspended_at else None,
            "google": bool(settings().google_client_id)}


@router.patch("/me")
def update_me(body: ProfileIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(user, k, v.strip() if isinstance(v, str) else v)
    db.commit()
    return {"user": user_view(user)}


@router.post("/verify")
def verify(body: TokenIn, db: Session = Depends(get_db)):
    user = use_token(db, body.token, "verify")
    user.email_verified = True
    db.commit()
    return {"ok": True}


@router.post("/resend-verification")
def resend(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    hit(f"resend:{user.id}", 3, 3600)
    if user.email_verified:
        return {"ok": True}
    send_token(db, user, "verify")
    return {"ok": True}


@router.post("/forgot")
def forgot(body: EmailIn, request: Request, db: Session = Depends(get_db)):
    ip_limit(request)
    email = _normalise(body.email)
    hit(f"forgot:{email}", 3, 3600)
    user = db.scalar(select(User).where(User.email == email))
    if user and not user.suspended_at:
        send_token(db, user, "reset")
    return {"ok": True}  # same answer either way, so the form doesn't reveal who has an account


@router.post("/reset")
def reset(body: ResetIn, response: Response, db: Session = Depends(get_db)):
    check_password_strength(body.password)
    user = use_token(db, body.token, "reset")
    user.password_hash = hash_password(body.password)
    user.email_verified = True  # they proved they read this inbox
    user.session_version += 1   # sign out everywhere else
    db.commit()
    set_session(response, user)
    return {"user": user_view(user)}


@router.post("/password")
def change_password(body: ChangePasswordIn, response: Response, user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    if user.password_hash and not verify_password(body.current_password, user.password_hash):
        raise HTTPException(400, "Your current password is incorrect.")
    check_password_strength(body.new_password)
    user.password_hash = hash_password(body.new_password)
    user.session_version += 1
    db.commit()
    set_session(response, user)
    return {"ok": True}


# ---------- Google OAuth ----------

@router.get("/google/start")
def google_start():
    s = settings()
    if not s.google_client_id:
        raise HTTPException(503, "Google sign-in isn't configured on this server.")
    state = secrets.token_urlsafe(24)
    q = urlencode({"client_id": s.google_client_id, "redirect_uri": f"{s.public_url.rstrip('/')}/api/auth/google/callback",
                   "response_type": "code", "scope": "openid email profile", "state": state, "prompt": "select_account"})
    r = RedirectResponse(f"https://accounts.google.com/o/oauth2/v2/auth?{q}")
    r.set_cookie("fl_oauth_state", state, max_age=600, httponly=True, samesite="lax", secure=s.production)
    return r


@router.get("/google/callback")
def google_callback(request: Request, code: str = "", state: str = "", db: Session = Depends(get_db)):
    s = settings()
    if not state or state != request.cookies.get("fl_oauth_state"):
        raise HTTPException(400, "Sign-in expired. Try again.")
    with httpx.Client(timeout=15) as c:
        tok = c.post("https://oauth2.googleapis.com/token", data={
            "code": code, "client_id": s.google_client_id, "client_secret": s.google_client_secret,
            "redirect_uri": f"{s.public_url.rstrip('/')}/api/auth/google/callback", "grant_type": "authorization_code"})
        if tok.status_code != 200:
            raise HTTPException(400, "Google sign-in failed. Try again.")
        info = c.get("https://oauth2.googleapis.com/tokeninfo", params={"id_token": tok.json()["id_token"]}).json()
    if info.get("aud") != s.google_client_id or info.get("email_verified") not in ("true", True):
        raise HTTPException(400, "Google didn't confirm this email address.")
    email = _normalise(info["email"])
    user = db.scalar(select(User).where((User.google_sub == info["sub"]) | (User.email == email)))
    if user is None:
        user = User(email=email, name=info.get("name", ""), auth_provider="google", google_sub=info["sub"],
                    email_verified=True)
        db.add(user)
    else:
        user.google_sub = user.google_sub or info["sub"]
        user.email_verified = True
    if user.suspended_at:
        raise HTTPException(403, "This account is suspended.")
    _apply_admin(user)
    db.commit()
    r = RedirectResponse(f"{s.public_url.rstrip('/')}/#/account")
    r.delete_cookie("fl_oauth_state")
    set_session(r, user)
    return r
