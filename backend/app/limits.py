"""Rate limits (per IP and per API key) and daily detection quotas (FR-BL-1).

Rate limits are kept in process memory: enough for one server process. With several
processes or machines, move the counters to Redis (PRD §9.1).
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta

from fastapi import HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import settings
from .models import Detection, User, now

_lock = threading.Lock()
_hits: dict[str, deque[float]] = defaultdict(deque)


def hit(bucket: str, limit: int, window: float = 60.0) -> None:
    t = time.monotonic()
    with _lock:
        q = _hits[bucket]
        while q and q[0] <= t - window:
            q.popleft()
        if len(q) >= limit:
            retry = int(q[0] + window - t) + 1
            raise HTTPException(429, f"Too many requests. Try again in {retry} s.", headers={"Retry-After": str(retry)})
        q.append(t)


def reset() -> None:
    with _lock:
        _hits.clear()


def ip_limit(request: Request) -> None:
    ip = request.client.host if request.client else "unknown"
    hit(f"ip:{ip}", settings().ip_rate_per_minute)


def day_start() -> datetime:
    n = now()
    return n.replace(hour=0, minute=0, second=0, microsecond=0)


def used_today(db: Session, *, user: User | None = None, ip_hash: str | None = None) -> int:
    q = select(func.count()).select_from(Detection).where(Detection.created_at >= day_start(), Detection.source == "web")
    q = q.where(Detection.user_id == user.id) if user else q.where(Detection.user_id.is_(None), Detection.ip_hash == ip_hash)
    return db.scalar(q) or 0


def quota_for(user: User | None) -> int | None:
    return settings().user_daily_quota if user else settings().anon_daily_quota


def check_quota(db: Session, user: User | None, ip_hash: str) -> dict:
    limit = quota_for(user)
    used = used_today(db, user=user, ip_hash=ip_hash)
    if limit is not None and used >= limit:
        reset_in = day_start() + timedelta(days=1) - now()
        hours = max(1, round(reset_in.total_seconds() / 3600))
        if user:
            raise HTTPException(429, f"You've run {limit} detections today, the fair-use limit that keeps FontLens free. "
                                     f"It resets in about {hours} h.")
        raise HTTPException(429, f"Without an account you can run {limit} detections a day. It resets in about {hours} h. "
                                 "Create a free account for more, plus history across devices.")
    return {"used": used, "limit": limit}
