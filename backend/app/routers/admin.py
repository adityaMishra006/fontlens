"""Admin (FR-AD-1..4): metrics dashboard, review queue, fonts without retraining, suspensions."""
from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import storage
from ..db import get_db
from ..engine.catalogue import catalogue
from ..engine.measure import measure
from ..models import (ApiKey, ApiUsage, AuditLog, Detection, DetectionRegion, Feedback, Font, FontProject, User, now)
from ..security import admin_user

router = APIRouter(prefix="/api/admin", tags=["admin"])


def audit(db: Session, actor: User, action: str, target: str, **detail) -> None:
    db.add(AuditLog(actor_id=actor.id, action=action, target=target, detail=detail))


@router.get("/stats")
def stats(days: int = 30, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    days = max(1, min(days, 365))
    since = (now() - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    day = func.date(Detection.created_at)

    def series(q):
        return {str(d): int(n) for d, n in db.execute(q).all()}
    detections = series(select(day, func.count()).where(Detection.created_at >= since).group_by(day))
    signups = series(select(func.date(User.created_at), func.count()).where(User.created_at >= since).group_by(func.date(User.created_at)))
    api_calls = series(select(func.date(ApiUsage.created_at), func.sum(ApiUsage.cost_units)).where(
        ApiUsage.created_at >= since).group_by(func.date(ApiUsage.created_at)))
    ms = sorted(db.scalars(select(Detection.processing_ms).where(Detection.created_at >= now() - timedelta(days=1),
                                                                 Detection.status == "done")).all())
    fb = db.execute(select(Feedback.is_correct, func.count()).where(Feedback.created_at >= since).group_by(Feedback.is_correct)).all()
    fbd = {bool(k): int(v) for k, v in fb}
    dates = [str((since + timedelta(days=i)).date()) for i in range(days)]
    return {
        "days": [{"date": d, "detections": detections.get(d, 0), "signups": signups.get(d, 0),
                  "api_calls": api_calls.get(d, 0)} for d in dates],
        "totals": {"users": db.scalar(select(func.count()).select_from(User)),
                   "active_api_keys": db.scalar(select(func.count()).select_from(ApiKey).where(ApiKey.revoked_at.is_(None))),
                   "detections": db.scalar(select(func.count()).select_from(Detection)),
                   "fonts_created": db.scalar(select(func.count()).select_from(FontProject))},
        "latency_24h": {"count": len(ms), "p50": ms[len(ms) // 2] if ms else None,
                        "p95": ms[min(len(ms) - 1, int(len(ms) * 0.95))] if ms else None},
        "feedback": {"correct": fbd.get(True, 0), "incorrect": fbd.get(False, 0),
                     "top1_accuracy": round(fbd.get(True, 0) / max(1, sum(fbd.values())), 3)},
        "catalogue": catalogue().stats(),
    }


@router.get("/review")
def review_queue(status: str = "open", admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    q = select(Feedback).where(Feedback.is_correct.is_(False)).order_by(Feedback.created_at.desc()).limit(100)
    q = q.where(Feedback.reviewed_at.is_(None)) if status == "open" else q.where(Feedback.reviewed_at.is_not(None))
    items = []
    for f in db.scalars(q):
        region = db.get(DetectionRegion, f.region_id)
        det = region.detection
        owner = db.get(User, det.user_id) if det.user_id else None
        items.append({"id": f.id, "family": f.family, "suggested": f.correct_family, "created_at": f.created_at.isoformat() + "Z",
                      "text": region.corrected_text or region.recognised_text, "bbox": region.bbox_json,
                      "matches": [{"family": m.family, "confidence": m.confidence} for m in region.matches[:5]],
                      "image_url": f"/api/admin/images/{det.id}" if det.image_key else None,
                      "training_consent": bool(owner and owner.training_consent),
                      "reviewed_at": f.reviewed_at and f.reviewed_at.isoformat() + "Z"})
    return {"items": items}


@router.get("/images/{det_id}")
def admin_image(det_id: str, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    from fastapi.responses import Response
    det = db.get(Detection, det_id)
    if not det or not det.image_key:
        raise HTTPException(404, "Not found.")
    return Response(storage.get(det.image_key), media_type="image/png")


class ReviewIn(BaseModel):
    correct_family: str | None = Field(None, max_length=120)


@router.post("/review/{fb_id}")
def resolve(fb_id: int, body: ReviewIn, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    f = db.get(Feedback, fb_id)
    if not f:
        raise HTTPException(404, "Not found.")
    f.correct_family = body.correct_family or f.correct_family
    f.reviewed_at = now()
    audit(db, admin, "review", str(fb_id), correct_family=f.correct_family)
    db.commit()
    return {"ok": True}


@router.get("/users")
def users(q: str = "", admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    query = select(User).order_by(User.created_at.desc()).limit(50)
    if q:
        query = query.where(User.email.contains(q.lower()))
    return {"users": [{"id": u.id, "email": u.email, "name": u.name, "plan": u.plan_id, "verified": u.email_verified,
                       "admin": u.is_admin, "suspended": bool(u.suspended_at), "created_at": u.created_at.isoformat() + "Z",
                       "keys": [{"id": k.id, "prefix": k.prefix, "revoked": bool(k.revoked_at)}
                                for k in db.scalars(select(ApiKey).where(ApiKey.user_id == u.id))]}
                      for u in db.scalars(query)]}


class SuspendIn(BaseModel):
    suspended: bool
    reason: str = Field("", max_length=300)


@router.post("/users/{user_id}/suspend")
def suspend(user_id: str, body: SuspendIn, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found.")
    if u.id == admin.id:
        raise HTTPException(400, "You can't suspend yourself.")
    u.suspended_at = now() if body.suspended else None
    if body.suspended:
        u.session_version += 1
    audit(db, admin, "suspend" if body.suspended else "unsuspend", u.id, reason=body.reason)
    db.commit()
    return {"ok": True}


@router.post("/keys/{key_id}/revoke")
def revoke_key(key_id: str, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    k = db.get(ApiKey, key_id)
    if not k:
        raise HTTPException(404, "Key not found.")
    k.revoked_at = k.revoked_at or now()
    audit(db, admin, "revoke_key", key_id)
    db.commit()
    return {"ok": True}


@router.post("/fonts", status_code=201)
async def add_font(file: UploadFile = File(...), family: str = Form("", max_length=120),
                   category: str = Form("sans", pattern="^(sans|serif|mono|display|script)$"),
                   licence: str = Form("OFL", max_length=40), source_url: str = Form("", max_length=500),
                   foundry: str = Form("", max_length=120), is_free: bool = Form(True),
                   admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    """Adds a font file to the live index: measured now, matched from the next detection."""
    data = await file.read(20 * 1024 * 1024 + 1)
    if len(data) > 20 * 1024 * 1024:
        raise HTTPException(413, "Font files can be up to 20 MB.")
    cat = catalogue()
    try:
        metrics, profiles, info = measure(data, cat)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, "That file isn't a TrueType or OpenType font we can read.") from e
    name = family.strip() or info["family"]
    if not name:
        raise HTTPException(400, "Give the font's family name.")
    weight = info["weight"] if 100 <= info["weight"] <= 900 else 400
    ext = "otf" if data[:4] == b"OTTO" else "ttf"
    key = storage.put("fonts", data, ext)
    try:
        cat.add_custom(name=name, cat=category, licence=licence, url=source_url, foundry=foundry, weight=weight,
                       path=storage.local_path(key), metrics=metrics, profiles=profiles, is_free=is_free)
    except ValueError as e:
        storage.delete(key)
        raise HTTPException(409, str(e)) from e
    row = Font(family=name, style=info["subfamily"] or "Regular", weight=weight, foundry=foundry,
               licence_type=licence if is_free else "Proprietary", source_url=source_url, is_free=is_free,
               category=category, file_key=key)
    db.add(row)
    audit(db, admin, "add_font", name, weight=weight)
    db.commit()
    return {"id": row.id, "family": name, "weight": weight, "catalogue": cat.stats()}


@router.get("/fonts")
def custom_fonts(admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    return {"fonts": [{"id": f.id, "family": f.family, "weight": f.weight, "licence": f.licence_type,
                       "created_at": f.created_at.isoformat() + "Z"} for f in db.scalars(select(Font).order_by(Font.created_at))]}


@router.get("/audit")
def audit_log(admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    return {"items": [{"actor": a.actor_id, "action": a.action, "target": a.target, "detail": a.detail,
                       "created_at": a.created_at.isoformat() + "Z"}
                      for a in db.scalars(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(200))]}


def load_custom_fonts(db: Session) -> None:
    """Re-adds admin fonts to the in-memory catalogue at startup."""
    cat = catalogue()
    for f in db.scalars(select(Font).order_by(Font.id)):
        try:
            p = storage.local_path(f.file_key)
            metrics, profiles, _ = measure(p.read_bytes(), cat)
            cat.add_custom(name=f.family, cat=f.category, licence=f.licence_type, url=f.source_url, foundry=f.foundry,
                           weight=f.weight, path=p, metrics=metrics, profiles=profiles, is_free=f.is_free)
        except Exception:  # noqa: BLE001 - a missing file must not stop the server
            continue
