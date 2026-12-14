"""Periodic jobs: privacy retention (PRD §8) for anonymous uploads and fonts, and token cleanup."""
from __future__ import annotations

import logging
import threading
from datetime import timedelta

from sqlalchemy import delete, select, update

from . import storage
from .db import SessionLocal
from .models import BatchJob, Detection, DetectionRegion, EmailToken, WorkspaceInvite, now

log = logging.getLogger("fontlens.maintenance")
INTERVAL = 600


def purge_anonymous(db) -> int:
    """Anonymous uploads are deleted after 24 h; only counts stay, for metrics."""
    cutoff = now() - timedelta(hours=24)
    dets = db.scalars(select(Detection).where(Detection.user_id.is_(None), Detection.created_at < cutoff,
                                              (Detection.image_key.is_not(None)) | (Detection.ip_hash.is_not(None)))).all()
    for d in dets:
        storage.delete(d.image_key)
        d.image_key = None
        d.ip_hash = None
        d.share_token = None
        db.execute(update(DetectionRegion).where(DetectionRegion.detection_id == d.id)
                   .values(recognised_text="", corrected_text=None))
    db.commit()
    return len(dets)


def cleanup(db) -> None:
    db.execute(delete(EmailToken).where(EmailToken.expires_at < now() - timedelta(days=7)))
    db.execute(delete(WorkspaceInvite).where(WorkspaceInvite.accepted_at.is_(None), WorkspaceInvite.expires_at < now() - timedelta(days=7)))
    for job in db.scalars(select(BatchJob).where(BatchJob.finished_at < now() - timedelta(days=30))):
        changed = False
        for it in job.inputs_json:
            if it.get("image_key"):
                storage.delete(it["image_key"])
                changed = True
        if changed:
            job.inputs_json = [{**it, "image_key": None} for it in job.inputs_json]
    db.commit()


def run_once() -> dict:
    with SessionLocal() as db:
        from .routers.fontgen import purge_anonymous_fonts
        return {"anonymous": purge_anonymous(db), "anonymous_fonts": purge_anonymous_fonts(db), "cleanup": cleanup(db) or True}


def start() -> threading.Event:
    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            try:
                log.info("maintenance %s", run_once())
            except Exception:  # noqa: BLE001
                log.exception("maintenance failed")
            stop.wait(INTERVAL)
    threading.Thread(target=loop, daemon=True, name="maintenance").start()
    return stop
