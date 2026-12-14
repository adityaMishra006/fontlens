"""Batch jobs (FR-BT-1..3, FR-API-6): up to 100 images per job, brand audit against an approved
font list, CSV and PDF reports, and a signed webhook when the job finishes.

Jobs run on a small thread pool inside the API process. For several servers, move this to a
queue worker (Celery + Redis, PRD §9.1): the job table already holds everything a worker needs.
"""
from __future__ import annotations

import csv
from html import escape as _esc
import io
import json
import logging
from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import detection, storage
from .db import SessionLocal
from .models import BatchJob, Detection, User, WorkspaceMember, now
from .netfetch import FetchError, check_url, fetch
from .security import sign

log = logging.getLogger("fontlens.batch")
MAX_IMAGES = 100
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="batch")


def _approved(raw) -> list[str]:
    if isinstance(raw, str):
        raw = raw.split(",")
    return [s.strip() for s in (raw or []) if s and s.strip()][:200]


async def create_from_request(request: Request, db: Session, user: User, *, api_key_id: str | None = None,
                              workspace_id: str | None = None) -> BatchJob:
    feats = user.plan.features_json
    if not api_key_id and not feats.get("batch"):
        raise HTTPException(402, "Batch jobs are part of the Team plan.")
    inputs: list[dict] = []
    ctype = request.headers.get("content-type", "")
    if ctype.startswith("multipart/"):
        form = await request.form()
        files = form.getlist("files")
        approved = _approved(form.get("approved_fonts"))
        webhook = form.get("webhook_url") or None
        workspace_id = form.get("workspace_id") or workspace_id
        texts = form.getlist("texts")
        if len(files) > MAX_IMAGES:
            raise HTTPException(400, f"A batch can have up to {MAX_IMAGES} images.")
        for i, f in enumerate(files):
            data = await f.read(detection.MAX_BYTES + 1)
            img = detection.load_image(data)
            inputs.append({"name": (f.filename or f"image-{i + 1}")[:120], "image_key": storage.put_image(img, "batch"),
                           "text": (texts[i] if i < len(texts) else "") or None})
    else:
        body = await request.json()
        images = body.get("images") or []
        if len(images) > MAX_IMAGES:
            raise HTTPException(400, f"A batch can have up to {MAX_IMAGES} images.")
        approved, webhook = _approved(body.get("approved_fonts")), body.get("webhook_url")
        for i, it in enumerate(images):
            if not isinstance(it, dict) or not it.get("image_url"):
                raise HTTPException(400, "Each image needs an image_url.")
            inputs.append({"name": str(it.get("name") or it["image_url"])[:120], "image_url": it["image_url"],
                           "text": it.get("text")})
    if not inputs:
        raise HTTPException(400, "Add at least one image.")
    if webhook:
        try:
            check_url(webhook)
        except FetchError as e:
            raise HTTPException(400, f"Webhook URL: {e}") from e
    if workspace_id and not db.get(WorkspaceMember, (workspace_id, user.id)):
        raise HTTPException(404, "Workspace not found.")
    job = BatchJob(user_id=user.id, workspace_id=workspace_id, api_key_id=api_key_id, total=len(inputs),
                   approved_fonts=approved, webhook_url=webhook, inputs_json=inputs)
    db.add(job)
    db.commit()
    submit(job.id)
    return job


def submit(job_id: str) -> None:
    _pool.submit(_run, job_id)


def resume_pending() -> None:
    with SessionLocal() as db:
        for job in db.scalars(select(BatchJob).where(BatchJob.status.in_(("queued", "running")))):
            submit(job.id)


def audit(approved: list[str], top: dict | None) -> str:
    if not approved:
        return ""
    if not top:
        return "no text"
    ok = {a.lower() for a in approved}
    names = {top["family"].lower(), *(v.lower() for v in top.get("variants", []))}
    if names & ok:
        return "approved"
    return "unsure" if top["confidence"] < 0.3 else "off-brand"


def _run(job_id: str) -> None:
    with SessionLocal() as db:
        job = db.get(BatchJob, job_id)
        if not job or job.status in ("done", "failed"):
            return
        user = db.get(User, job.user_id)
        job.status = "running"
        db.commit()
        done = set(db.scalars(select(Detection.batch_index).where(Detection.batch_id == job.id)))
        for i, it in enumerate(job.inputs_json):
            if i in done:
                continue  # resumed after a restart
            try:
                data = storage.get(it["image_key"]) if it.get("image_key") else detection.image_from_url(it["image_url"])
                img = detection.load_image(data)
                detection.run(db, img, text=it.get("text"), regions="auto", top_k=5, user=user, source="batch",
                              api_key_id=job.api_key_id, workspace_id=job.workspace_id, batch_id=job.id, batch_index=i,
                              keep_image=False)
            except Exception as e:  # noqa: BLE001 - one bad image must not stop the job
                msg = e.detail if isinstance(e, HTTPException) else str(e)
                db.rollback()
                db.add(Detection(user_id=user.id, batch_id=job.id, batch_index=i, source="batch", status="failed",
                                 error=str(msg)[:300], model_version="-", workspace_id=job.workspace_id))
            job.completed = i + 1
            db.commit()
        job.status = "done"
        job.finished_at = now()
        job.report_key = storage.put("reports", report_csv(db, job).encode(), "csv")
        db.commit()
        if job.webhook_url:
            _webhook(db, job, user)


def results(db: Session, job: BatchJob) -> list[dict]:
    dets = db.scalars(select(Detection).where(Detection.batch_id == job.id).order_by(Detection.created_at)).all()
    by_input = {d.batch_index: d for d in dets}
    out = []
    for i, it in enumerate(job.inputs_json):
        d = by_input.get(i)
        if d is None:
            out.append({"index": i, "name": it["name"], "status": "pending"})
            continue
        if d.status == "failed":
            out.append({"index": i, "name": it["name"], "status": "failed", "error": d.error})
            continue
        ser = detection.serialize(d)
        regions = [{"bbox": r["bbox"], "text": r["text"],
                    "matches": [{k: m[k] for k in ("family", "style", "score", "confidence", "licence", "is_free", "source_url", "variants")}
                                for m in r["matches"]],
                    "audit": audit(job.approved_fonts, r["matches"][0] if r["matches"] else None)} for r in ser["regions"]]
        out.append({"index": i, "name": it["name"], "status": "done", "detection_id": d.id, "regions": regions})
    return out


def job_view(job: BatchJob, results: Session | None = None) -> dict:
    v = {"id": job.id, "status": job.status, "total": job.total, "completed": job.completed,
         "approved_fonts": job.approved_fonts, "webhook_url": job.webhook_url, "webhook_status": job.webhook_status,
         "created_at": job.created_at.isoformat() + "Z",
         "finished_at": job.finished_at and job.finished_at.isoformat() + "Z", "workspace_id": job.workspace_id}
    if results is not None:
        v["results"] = globals()["results"](results, job)
        if job.approved_fonts:
            counts: dict[str, int] = {}
            for r in v["results"]:
                for reg in r.get("regions", []):
                    counts[reg["audit"]] = counts.get(reg["audit"], 0) + 1
            v["audit_summary"] = counts
    return v


def report_csv(db: Session, job: BatchJob) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["image", "status", "region", "text", "rank", "font", "style", "confidence", "licence", "free", "audit", "error"])
    for r in results(db, job):
        if r["status"] != "done":
            w.writerow([r["name"], r["status"], "", "", "", "", "", "", "", "", "", r.get("error", "")])
            continue
        for n, reg in enumerate(r["regions"], 1):
            for rank, m in enumerate(reg["matches"], 1):
                w.writerow([r["name"], "done", n, reg["text"].replace("\n", " / "), rank, m["family"], m["style"],
                            f"{m['confidence']:.0%}", m["licence"], "yes" if m["is_free"] else "no",
                            reg["audit"] if rank == 1 else "", ""])
    return buf.getvalue()


def report_pdf(db: Session, job: BatchJob) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, title=f"FontLens batch report {job.id}", leftMargin=36, rightMargin=36)
    ss = getSampleStyleSheet()
    res = results(db, job)
    story = [Paragraph("FontLens batch report", ss["Title"]),
             Paragraph(f"Job {job.id} · {job.total} images · finished {job.finished_at or '-'} UTC", ss["Normal"])]
    if job.approved_fonts:
        counts = job_view(job, db).get("audit_summary", {})
        story += [Spacer(1, 8), Paragraph("Brand audit against: " + _esc(", ".join(job.approved_fonts)), ss["Normal"]),
                  Paragraph(_esc(" · ".join(f"{k}: {v}" for k, v in counts.items())) or "No text found", ss["Normal"])]
    rows = [["Image", "Text", "Top match", "Conf.", "Licence", "Audit"]]
    cell = ss["BodyText"]
    cell.fontSize = 8
    cell.leading = 10
    for r in res:
        if r["status"] != "done":
            rows.append([Paragraph(_esc(r["name"]), cell), Paragraph(_esc(r.get("error") or r["status"]), cell), "", "", "", ""])
            continue
        for reg in r["regions"]:
            top = reg["matches"][0] if reg["matches"] else None
            rows.append([Paragraph(_esc(r["name"]), cell), Paragraph(_esc(reg["text"][:80].replace("\n", " / ")), cell),
                         Paragraph(_esc(f"{top['family']} {top['style']}") if top else "-", cell),
                         f"{top['confidence']:.0%}" if top else "", (top or {}).get("licence", ""), reg["audit"]])
    t = Table(rows, colWidths=[90, 150, 110, 40, 70, 60], repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1d1b4b")),
                           ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("FONTSIZE", (0, 0), (-1, -1), 8),
                           ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#cccccc")), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story += [Spacer(1, 12), t]
    doc.build(story)
    return buf.getvalue()


def report_response(db: Session, job: BatchJob, fmt: str) -> Response:
    if job.status != "done":
        raise HTTPException(409, "The job hasn't finished yet.")
    if fmt == "csv":
        return Response(report_csv(db, job), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="fontlens-{job.id}.csv"'})
    if fmt == "pdf":
        return Response(report_pdf(db, job), media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="fontlens-{job.id}.pdf"'})
    raise HTTPException(404, "Use .csv or .pdf.")


def _webhook(db: Session, job: BatchJob, user: User) -> None:
    payload = json.dumps({"event": "batch.completed", "job": job_view(job, db)}, separators=(",", ":"), default=str)
    ts = str(int(now().timestamp()))
    sig = sign(f"{ts}.{payload}", user.webhook_secret)
    status = "failed"
    for _attempt in range(3):
        try:
            r = fetch(job.webhook_url, max_bytes=100_000, timeout=10, method="POST", content=payload.encode(),
                      headers={"Content-Type": "application/json", "X-FontLens-Signature": f"t={ts},v1={sig}",
                               "X-FontLens-Event": "batch.completed"})
            status = f"HTTP {r.status_code}"
            if r.status_code < 300:
                break
        except Exception as e:  # noqa: BLE001
            status = f"error: {str(e)[:60]}"
    job.webhook_status = status
    db.commit()
