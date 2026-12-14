"""Public API v2 (PRD §12): POST /v1/detect, POST /v1/inspect, GET /v1/usage, batch jobs.
Every call needs `Authorization: Bearer <api_key>`. Key management lives under /api/keys."""
from __future__ import annotations

import base64
import binascii
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from .. import batch, detection, inspector
from ..db import get_db
from ..engine.matcher import DetectError
from ..config import settings
from ..limits import day_start, hit
from ..models import ApiKey, ApiUsage, BatchJob, SiteInspection, User, now
from ..security import api_key_auth, current_user, make_api_key, verified_user

router = APIRouter(prefix="/v1", tags=["api"])
keys_router = APIRouter(prefix="/api/keys", tags=["api keys"])



class DetectIn(BaseModel):
    image_url: str | None = Field(None, max_length=2000, description="Public image or PDF address")
    image_base64: str | None = Field(None, description="Image or PDF bytes, base64-encoded (max 10 MB)")
    text: str | None = Field(None, max_length=2000, description="Text in the image. Leave out to read it with OCR")
    top_k: int = Field(5, ge=1, le=20)
    include_alternatives: bool = True
    regions: str = Field("auto", pattern="^(auto|single)$", description="auto: every text block; single: whole image")


class InspectIn(BaseModel):
    url: str = Field(max_length=2000)


def _calls_since(db: Session, user_id: str, since: datetime) -> int:
    return db.scalar(select(func.coalesce(func.sum(ApiUsage.cost_units), 0)).where(
        ApiUsage.user_id == user_id, ApiUsage.created_at >= since, ApiUsage.status_code < 400)) or 0


def _limit(request: Request, key: ApiKey, db: Session | None = None) -> None:
    """The API is free. A per-minute rate and a daily fair-use cap stop runaway scripts."""
    hit(f"key:{key.id}", key.rate_per_minute)
    if db is not None:
        cap = settings().api_daily_quota
        if _calls_since(db, key.user_id, day_start()) >= cap:
            raise HTTPException(429, f"You've used today's fair-use limit of {cap} API calls. It resets at midnight UTC. "
                                     "Need more? Contact us: higher limits are free for reasonable use.")


def _meter(db: Session, key: ApiKey, endpoint: str, status: int = 200, units: int = 1) -> None:
    db.add(ApiUsage(api_key_id=key.id, user_id=key.user_id, endpoint=endpoint, status_code=status, cost_units=units))
    db.commit()


def month_start(d: datetime | None = None) -> datetime:
    d = d or now()
    return d.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def usage_summary(db: Session, user_id: str) -> dict:
    cap = settings().api_daily_quota
    today = _calls_since(db, user_id, day_start())
    start = month_start()
    by_endpoint = dict(db.execute(select(ApiUsage.endpoint, func.sum(ApiUsage.cost_units)).where(
        ApiUsage.user_id == user_id, ApiUsage.created_at >= start, ApiUsage.status_code < 400).group_by(ApiUsage.endpoint)).all())
    return {"today": today, "daily_limit": cap, "remaining_today": max(0, cap - today),
            "month_start": start.date().isoformat(), "calls_this_month": _calls_since(db, user_id, start),
            "by_endpoint": by_endpoint, "price": "free"}


def _api_shape(out: dict, include_alternatives: bool) -> dict:
    """Trims the internal result to the documented response (PRD §12)."""
    regions = []
    for r in out["regions"]:
        matches = [{k: m[k] for k in ("family", "style", "weight", "score", "confidence", "licence", "is_free",
                                      "source", "source_url", "css", "variants")} for m in r["matches"]]
        reg = {"bbox": r["bbox"], "text": r["text"], "matches": matches}
        if "page" in r:
            reg["page"] = r["page"]
        if include_alternatives:
            reg["free_alternatives"] = r["free_alternatives"]
        regions.append(reg)
    return {"id": out["id"], "regions": regions, "model_version": out["model_version"], "processing_ms": out["processing_ms"]}


@router.post("/detect", summary="Identify fonts in an image or PDF")
async def v1_detect(request: Request, key: ApiKey = Depends(api_key_auth), db: Session = Depends(get_db)):
    """Send JSON (`image_url` or `image_base64`) or multipart form data (`file` plus the same fields).
    PDFs: the first 10 pages are read; each page counts as one call."""
    _limit(request, key, db)
    ctype = request.headers.get("content-type", "")
    if ctype.startswith("multipart/"):
        form = await request.form()
        f = form.get("file")
        fields = {k: v for k, v in form.items() if k != "file" and isinstance(v, str)}
        if "include_alternatives" in fields:
            fields["include_alternatives"] = fields["include_alternatives"].lower() not in ("false", "0", "no")
        body = DetectIn(**fields)
        data = await f.read(detection.MAX_BYTES + 1) if f is not None and hasattr(f, "read") else None
    else:
        try:
            body = DetectIn(**(await request.json()))
        except ValueError as e:
            raise HTTPException(400, "Send JSON with image_url or image_base64, or multipart form data with a file.") from e
        data = None
        if body.image_base64:
            try:
                data = base64.b64decode(body.image_base64.split(",")[-1], validate=True)
            except binascii.Error as e:
                raise HTTPException(400, "image_base64 isn't valid base64.") from e
    if data is None and body.image_url:
        data = await run_in_threadpool(detection.image_from_url, body.image_url)
    if not data:
        raise HTTPException(400, "Provide an image: file, image_url or image_base64.")
    user: User = request.state.api_user
    try:
        if detection.is_pdf(data):
            pages = await run_in_threadpool(detection.pdf_pages, data)
            merged, total_ms = None, 0
            for n, page in enumerate(pages, 1):
                try:
                    out = await run_in_threadpool(detection.run, db, page, text=None, regions="auto", top_k=body.top_k,
                                                  user=user, source="api", api_key_id=key.id, keep_image=False)
                except DetectError:
                    continue
                for r in out["regions"]:
                    r["page"] = n
                total_ms += out["processing_ms"]
                if merged is None:
                    merged = out
                else:
                    merged["regions"] += out["regions"]
            if merged is None:
                raise DetectError("No text found in the first 10 pages of this PDF.")
            merged["processing_ms"] = total_ms
            _meter(db, key, "detect", units=len(pages))
            return _api_shape(merged, body.include_alternatives)
        img = detection.load_image(data)
        out = await run_in_threadpool(detection.run, db, img, text=body.text, regions=body.regions, top_k=body.top_k,
                                      user=user, source="api", api_key_id=key.id, keep_image=False)
    except DetectError as e:
        _meter(db, key, "detect", 400, 0)
        raise HTTPException(400, str(e)) from e
    _meter(db, key, "detect")
    return _api_shape(out, body.include_alternatives)


@router.post("/inspect", summary="List the fonts a website uses")
async def v1_inspect(body: InspectIn, request: Request, key: ApiKey = Depends(api_key_auth), db: Session = Depends(get_db)):
    _limit(request, key, db)
    try:
        res = await run_in_threadpool(inspector.inspect, body.url)
    except inspector.InspectError as e:
        _meter(db, key, "inspect", 400, 0)
        raise HTTPException(400, str(e)) from e
    db.add(SiteInspection(user_id=key.user_id, url=res["url"], result_json=res))
    _meter(db, key, "inspect")
    return res


@router.get("/usage", summary="Calls used today and this month, and today's fair-use limit")
def v1_usage(request: Request, key: ApiKey = Depends(api_key_auth), db: Session = Depends(get_db)):
    _limit(request, key, db)
    return usage_summary(db, key.user_id)


@router.post("/batch", status_code=202, summary="Start a batch job (up to 100 images)")
async def v1_batch(request: Request, key: ApiKey = Depends(api_key_auth), db: Session = Depends(get_db)):
    """Multipart: `files` (repeat up to 100), optional `approved_fonts` (comma-separated) and
    `webhook_url`. JSON: {"images": [{"image_url": ..., "text": ...}], "approved_fonts": [...], "webhook_url": ...}.
    The webhook gets a POST signed with X-FontLens-Signature: HMAC-SHA256 of the body with your webhook secret."""
    _limit(request, key, db)
    user: User = request.state.api_user
    job = await batch.create_from_request(request, db, user, api_key_id=key.id)
    _meter(db, key, "batch", units=job.total)
    return batch.job_view(job)


@router.get("/batch/{job_id}", summary="Batch job status and results")
def v1_batch_status(job_id: str, request: Request, key: ApiKey = Depends(api_key_auth), db: Session = Depends(get_db)):
    job = db.get(BatchJob, job_id)
    if not job or job.user_id != key.user_id:
        raise HTTPException(404, "Job not found.")
    return batch.job_view(job, results=db)


@router.get("/batch/{job_id}/report.{fmt}", summary="Batch report as CSV or PDF")
def v1_batch_report(job_id: str, fmt: str, key: ApiKey = Depends(api_key_auth), db: Session = Depends(get_db)):
    job = db.get(BatchJob, job_id)
    if not job or job.user_id != key.user_id:
        raise HTTPException(404, "Job not found.")
    return batch.report_response(db, job, fmt)


# ---------- key management for signed-in users (FR-API-1, FR-API-4) ----------

class KeyIn(BaseModel):
    name: str = Field("Default", max_length=80)


def key_view(k: ApiKey) -> dict:
    return {"id": k.id, "name": k.name, "prefix": k.prefix, "rate_per_minute": k.rate_per_minute,
            "created_at": k.created_at.isoformat() + "Z", "last_used_at": k.last_used_at and k.last_used_at.isoformat() + "Z",
            "revoked_at": k.revoked_at and k.revoked_at.isoformat() + "Z"}


@keys_router.get("")
def list_keys(user: User = Depends(current_user), db: Session = Depends(get_db)):
    keys = db.scalars(select(ApiKey).where(ApiKey.user_id == user.id).order_by(ApiKey.created_at.desc())).all()
    daily = db.execute(select(func.date(ApiUsage.created_at), func.sum(ApiUsage.cost_units)).where(
        ApiUsage.user_id == user.id, ApiUsage.created_at >= month_start()).group_by(func.date(ApiUsage.created_at))).all()
    return {"keys": [key_view(k) for k in keys], "usage": usage_summary(db, user.id),
            "daily": [{"date": str(d), "calls": int(c)} for d, c in daily], "webhook_secret": user.webhook_secret}


@keys_router.post("", status_code=201)
def create_key(body: KeyIn, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    if db.scalar(select(func.count()).select_from(ApiKey).where(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None))) >= 10:
        raise HTTPException(400, "You can have up to 10 active keys. Revoke one first.")
    full, h, prefix = make_api_key()
    k = ApiKey(user_id=user.id, name=body.name.strip() or "Default", key_hash=h, prefix=prefix)
    db.add(k)
    db.commit()
    return {**key_view(k), "key": full}


@keys_router.post("/{key_id}/rotate")
def rotate_key(key_id: str, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    k = db.get(ApiKey, key_id)
    if not k or k.user_id != user.id or k.revoked_at:
        raise HTTPException(404, "Key not found.")
    k.revoked_at = now()
    full, h, prefix = make_api_key()
    nk = ApiKey(user_id=user.id, name=k.name, key_hash=h, prefix=prefix, rate_per_minute=k.rate_per_minute)
    db.add(nk)
    db.commit()
    return {**key_view(nk), "key": full}


@keys_router.delete("/{key_id}")
def revoke_key(key_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    k = db.get(ApiKey, key_id)
    if not k or k.user_id != user.id:
        raise HTTPException(404, "Key not found.")
    k.revoked_at = k.revoked_at or now()
    db.commit()
    return {"ok": True}


@keys_router.post("/webhook-secret")
def rotate_webhook_secret(user: User = Depends(current_user), db: Session = Depends(get_db)):
    import secrets
    user.webhook_secret = secrets.token_hex(24)
    db.commit()
    return {"webhook_secret": user.webhook_secret}
