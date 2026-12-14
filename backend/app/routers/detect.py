"""Detection for the web app, history, feedback and share links."""
from __future__ import annotations

import base64
import io
import secrets
from datetime import timedelta

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import detection, storage
from ..config import settings
from ..db import get_db
from ..engine.catalogue import catalogue
from ..engine.matcher import DetectError
from ..limits import check_quota, hit, ip_limit, quota_for, used_today
from ..models import Detection, DetectionRegion, Feedback, User, WorkspaceMember, now
from ..security import current_user, ip_hash, optional_user

router = APIRouter(tags=["detection"])


def member_role(db: Session, user: User, workspace_id: str) -> str:
    m = db.get(WorkspaceMember, (workspace_id, user.id))
    if not m:
        raise HTTPException(404, "Workspace not found.")
    return m.role


def _turnstile(token: str | None, request: Request) -> None:
    secret = settings().turnstile_secret
    if not secret:
        return
    if not token:
        raise HTTPException(428, "Please complete the human check to keep detecting without an account.")
    r = httpx.post("https://challenges.cloudflare.com/turnstile/v0/siteverify",
                   data={"secret": secret, "response": token, "remoteip": request.client.host if request.client else ""}, timeout=10)
    if not r.json().get("success"):
        raise HTTPException(428, "The human check failed. Try again.")


@router.post("/api/detect")
async def detect_web(
    request: Request,
    file: UploadFile | None = File(None),
    image_url: str | None = Form(None),
    text: str | None = Form(None, max_length=2000),
    regions: str = Form("single"),
    top_k: int = Form(5),
    workspace_id: str | None = Form(None),
    captcha: str | None = Form(None),
    user: User | None = Depends(optional_user),
    db: Session = Depends(get_db),
):
    ip_limit(request)
    iph = ip_hash(request)
    quota = check_quota(db, user, iph)
    if not user and quota["used"] >= settings().anon_captcha_after:
        _turnstile(captcha, request)
    if workspace_id:
        if not user:
            raise HTTPException(401, "Sign in to use a workspace.")
        member_role(db, user, workspace_id)
    data = await file.read(detection.MAX_BYTES + 1) if file else (
        await run_in_threadpool(detection.image_from_url, image_url) if image_url else None)
    if not data:
        raise HTTPException(400, "Upload an image or give an image address.")
    if detection.is_pdf(data):
        raise HTTPException(400, "For PDFs, open the PDF first and pick a page (Pro plan).")
    img = detection.load_image(data)
    try:  # CPU-bound: run off the event loop
        out = await run_in_threadpool(detection.run, db, img, text=text, regions="auto" if regions == "auto" else "single",
                                      top_k=top_k, user=user, ip_hash=iph, workspace_id=workspace_id, specimens=True)
    except DetectError as e:
        raise HTTPException(400, str(e)) from e
    limit = quota["limit"]
    out["quota"] = {"used": quota["used"] + 1, "limit": limit}
    out["image_url"] = f"/api/images/{out['id']}"
    return out


class FetchImageIn(BaseModel):
    url: str = Field(max_length=2000)


@router.post("/api/fetch-image")
async def fetch_image(body: FetchImageIn, request: Request):
    """Downloads an image for the browser (most sites don't allow cross-origin reads). SSRF-guarded."""
    ip_limit(request)
    hit(f"fetchimg:{ip_hash(request)}", 30, 3600)
    data = await run_in_threadpool(detection.image_from_url, body.url)
    img = detection.load_image(data)  # validates type and size
    buf = io.BytesIO(); img.convert("RGB").save(buf, "PNG")
    return Response(buf.getvalue(), media_type="image/png")


@router.post("/api/ocr")
async def ocr_web(request: Request, file: UploadFile = File(...), user: User | None = Depends(optional_user)):
    """Reads the text in a crop so the user can check it before matching (FR-DT-3)."""
    ip_limit(request)
    hit(f"ocr:{request.client.host if request.client else ''}", 30)
    img = detection.load_image(await file.read(detection.MAX_BYTES + 1))
    from ..engine import ocr
    lines = await run_in_threadpool(ocr.read_lines, img)
    return {"lines": lines, "text": "\n".join(ln["text"] for ln in lines)}


@router.post("/api/pdf/pages")
async def pdf_to_pages(request: Request, file: UploadFile = File(...), user: User = Depends(current_user)):
    """Rasterises a PDF's first 10 pages so the user can crop one (FR-IN-4, Pro and Team)."""
    ip_limit(request)
    if not user.plan.features_json.get("pdf"):
        raise HTTPException(402, "PDF input is part of Pro. Upgrade to use it.")
    data = await file.read(detection.MAX_BYTES + 1)
    if not detection.is_pdf(data):
        raise HTTPException(400, "That file isn't a PDF.")
    pages = []
    for p in await run_in_threadpool(detection.pdf_pages, data):
        buf = io.BytesIO()
        p.save(buf, "PNG", optimize=True)
        pages.append("data:image/png;base64," + base64.b64encode(buf.getvalue()).decode())
    return {"pages": pages}


@router.get("/api/fonts")
def search_fonts(q: str = "", limit: int = 20):
    """Font lookup for previews, collections and brand lists."""
    cat = catalogue()
    q = q.strip().lower()
    fams = cat.popular(len(cat.families)) + [f for f in cat.families if f.style0 < 0]
    hits = [f for f in fams if q in f.name.lower()] if q else fams
    hits.sort(key=lambda f: (not f.name.lower().startswith(q), f.popularity))
    return {"fonts": [f.info() for f in hits[:max(1, min(limit, 100))]], "stats": cat.stats()}


@router.get("/api/fonts/{family}/specimen.png")
def font_specimen(family: str, text: str = "", weight: int = 400, dark: bool = False):
    from ..engine.matcher import specimen_png
    fam = catalogue().get(family)
    if not fam or not fam.files:
        raise HTTPException(404, "Font not found.")
    w = weight if weight in fam.files else min(fam.files, key=lambda x: abs(x - weight))
    png = specimen_png(fam, w, (text or fam.name)[:80], dark=dark)
    return Response(png, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


# ---------- history (FR-AC-3, FR-AC-4, FR-TM-2) ----------

def can_view(db: Session, det: Detection, user: User | None) -> bool:
    if user and det.user_id == user.id:
        return True
    if user and det.workspace_id and db.get(WorkspaceMember, (det.workspace_id, user.id)):
        return True
    return False


def visible_ids(db: Session, user: User, workspace_id: str | None) -> list[str]:
    q = select(Detection.id).where(Detection.batch_id.is_(None)).order_by(Detection.created_at.desc())
    if workspace_id:
        member_role(db, user, workspace_id)
        q = q.where(Detection.workspace_id == workspace_id)
    else:
        q = q.where(Detection.user_id == user.id, Detection.source == "web")
    limit = user.plan.history_limit
    return list(db.scalars(q.limit(limit) if limit else q))


@router.get("/api/history")
def history(workspace_id: str | None = None, offset: int = 0, limit: int = 20, user: User = Depends(current_user),
            db: Session = Depends(get_db)):
    ids = visible_ids(db, user, workspace_id)
    page = ids[offset:offset + max(1, min(limit, 100))]
    dets = {d.id: d for d in db.scalars(select(Detection).where(Detection.id.in_(page)))}
    items = []
    for i in page:
        d = dets[i]
        r = d.regions[0] if d.regions else None
        top = r.matches[0] if r and r.matches else None
        items.append({"id": d.id, "created_at": d.created_at.isoformat() + "Z", "text": (r.corrected_text or r.recognised_text) if r else "",
                      "top": {"family": top.family, "score": top.score, "confidence": top.confidence} if top else None,
                      "regions": len(d.regions), "image_url": f"/api/images/{d.id}" if d.image_key else None,
                      "shared": bool(d.share_token), "by_me": d.user_id == user.id})
    return {"items": items, "total": len(ids), "limit": user.plan.history_limit,
            "used_today": used_today(db, user=user), "daily_quota": quota_for(user)}


@router.get("/api/history/{det_id}")
def history_item(det_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    det = db.get(Detection, det_id)
    if not det or not can_view(db, det, user):
        raise HTTPException(404, "Not found.")
    return detection.serialize(det, specimens=True, image_url=f"/api/images/{det.id}" if det.image_key else None)


def _delete_detection(db: Session, det: Detection) -> None:
    storage.delete(det.image_key)
    db.delete(det)


@router.delete("/api/history/{det_id}")
def delete_item(det_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    det = db.get(Detection, det_id)
    if not det or not can_view(db, det, user):
        raise HTTPException(404, "Not found.")
    if det.user_id != user.id and (not det.workspace_id or member_role(db, user, det.workspace_id) == "member"):
        raise HTTPException(403, "Only the person who ran it or a workspace admin can delete this.")
    _delete_detection(db, det)
    db.commit()
    return {"ok": True}


@router.delete("/api/history")
def clear_history(user: User = Depends(current_user), db: Session = Depends(get_db)):
    for det in db.scalars(select(Detection).where(Detection.user_id == user.id, Detection.batch_id.is_(None))):
        _delete_detection(db, det)
    db.commit()
    return {"ok": True}


@router.get("/api/images/{det_id}")
def image(det_id: str, request: Request, share: str | None = None, db: Session = Depends(get_db)):
    det = db.get(Detection, det_id)
    from ..security import _session_user
    user = _session_user(request, db)
    allowed = det and det.image_key and (
        can_view(db, det, user) or (share and det.share_token and secrets.compare_digest(share, det.share_token))
        or (det.user_id is None and det.ip_hash == ip_hash(request)))
    if not allowed:
        raise HTTPException(404, "Not found.")
    try:
        return Response(storage.get(det.image_key), media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})
    except FileNotFoundError as e:
        raise HTTPException(404, "This image has been deleted.") from e


# ---------- share links (FR-RS-8) ----------

@router.post("/api/history/{det_id}/share")
def share(det_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    det = db.get(Detection, det_id)
    if not det or not can_view(db, det, user):
        raise HTTPException(404, "Not found.")
    det.share_token = det.share_token or secrets.token_urlsafe(16)
    db.commit()
    return {"token": det.share_token, "url": f"{settings().public_url.rstrip('/')}/#/r/{det.share_token}"}


@router.delete("/api/history/{det_id}/share")
def unshare(det_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    det = db.get(Detection, det_id)
    if not det or not can_view(db, det, user):
        raise HTTPException(404, "Not found.")
    det.share_token = None
    db.commit()
    return {"ok": True}


@router.get("/api/share/{token}")
def shared(token: str, db: Session = Depends(get_db)):
    det = db.scalar(select(Detection).where(Detection.share_token == token))
    if not det:
        raise HTTPException(404, "This link was turned off or never existed.")
    out = detection.serialize(det, specimens=True)
    out["image_url"] = f"/api/images/{det.id}?share={token}" if det.image_key else None
    out.pop("share_token", None)
    return out


# ---------- feedback (FR-RS-6) ----------

class FeedbackIn(BaseModel):
    region_id: int
    family: str = Field(max_length=120)
    is_correct: bool
    correct_family: str | None = Field(None, max_length=120)


@router.post("/api/feedback")
def feedback(body: FeedbackIn, request: Request, user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    ip_limit(request)
    region = db.get(DetectionRegion, body.region_id)
    det = region.detection if region else None
    ok = det and (can_view(db, det, user) or (det.user_id is None and det.ip_hash == ip_hash(request)
                                               and det.created_at > now() - timedelta(hours=24)))
    if not ok or body.family not in {m.family for m in region.matches}:
        raise HTTPException(404, "Result not found.")
    db.execute(delete(Feedback).where(Feedback.region_id == region.id, Feedback.family == body.family,
                                      Feedback.user_id == (user.id if user else None)))
    db.add(Feedback(region_id=region.id, family=body.family, is_correct=body.is_correct,
                    user_id=user.id if user else None,
                    correct_family=body.correct_family if not body.is_correct else None))
    db.commit()
    return {"ok": True}
