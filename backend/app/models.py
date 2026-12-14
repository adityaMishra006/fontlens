"""Database tables (PRD §11), plus the tokens, invites, invoices and audit rows the flows need."""
from __future__ import annotations

import secrets
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)  # stored as naive UTC


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


class Plan(Base):
    __tablename__ = "plans"
    """FontLens is free: there is one plan, with fair-use limits that only exist to stop abuse."""
    id: Mapped[str] = mapped_column(String(20), primary_key=True)        # free
    name: Mapped[str] = mapped_column(String(40))
    daily_quota: Mapped[int | None] = mapped_column(Integer)              # None = unlimited
    history_limit: Mapped[int | None] = mapped_column(Integer)            # None = unlimited
    features_json: Mapped[dict] = mapped_column(JSON, default=dict)


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(24), primary_key=True, default=lambda: new_id("usr"))
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    password_hash: Mapped[str | None] = mapped_column(String(200))
    auth_provider: Mapped[str] = mapped_column(String(20), default="email")  # email | google
    google_sub: Mapped[str | None] = mapped_column(String(64), unique=True)
    plan_id: Mapped[str] = mapped_column(ForeignKey("plans.id"), default="free")
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime)
    session_version: Mapped[int] = mapped_column(Integer, default=1)      # bump to sign out everywhere
    training_consent: Mapped[bool] = mapped_column(Boolean, default=False)  # PRD §10.2
    country: Mapped[str] = mapped_column(String(2), default="IN")
    webhook_secret: Mapped[str] = mapped_column(String(64), default=lambda: secrets.token_hex(24))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    plan: Mapped[Plan] = relationship(lazy="joined")


class EmailToken(Base):
    """Single-use tokens for email verification and password reset (stored hashed)."""
    __tablename__ = "email_tokens"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    purpose: Mapped[str] = mapped_column(String(20))                     # verify | reset
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime)


class Workspace(Base):
    __tablename__ = "workspaces"
    id: Mapped[str] = mapped_column(String(24), primary_key=True, default=lambda: new_id("ws"))
    name: Mapped[str] = mapped_column(String(120))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    approved_fonts: Mapped[list] = mapped_column(JSON, default=list)     # brand audit list (FR-BT-3)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class WorkspaceMember(Base):
    __tablename__ = "workspace_members"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(10))                        # owner | admin | member
    user: Mapped[User] = relationship(lazy="joined")


class WorkspaceInvite(Base):
    __tablename__ = "workspace_invites"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    email: Mapped[str] = mapped_column(String(254))
    role: Mapped[str] = mapped_column(String(10))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    invited_by: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime)


class Font(Base):
    """Fonts added by admins without retraining (FR-AD-3). The bulk catalogue lives in data/."""
    __tablename__ = "fonts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    family: Mapped[str] = mapped_column(String(120), index=True)
    style: Mapped[str] = mapped_column(String(40), default="Regular")
    weight: Mapped[int] = mapped_column(Integer, default=400)
    foundry: Mapped[str] = mapped_column(String(120), default="")
    licence_type: Mapped[str] = mapped_column(String(40), default="Proprietary")
    source_url: Mapped[str] = mapped_column(String(500), default="")
    is_free: Mapped[bool] = mapped_column(Boolean, default=False)
    script: Mapped[str] = mapped_column(String(20), default="latin")
    category: Mapped[str] = mapped_column(String(10), default="sans")
    file_key: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Detection(Base):
    __tablename__ = "detections"
    id: Mapped[str] = mapped_column(String(24), primary_key=True, default=lambda: new_id("det"))
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    workspace_id: Mapped[str | None] = mapped_column(ForeignKey("workspaces.id", ondelete="SET NULL"), index=True)
    api_key_id: Mapped[str | None] = mapped_column(ForeignKey("api_keys.id", ondelete="SET NULL"))
    batch_id: Mapped[str | None] = mapped_column(ForeignKey("batch_jobs.id", ondelete="CASCADE"), index=True)
    batch_index: Mapped[int | None] = mapped_column(Integer)
    ip_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    image_key: Mapped[str | None] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(10), default="web")       # web | api | batch
    status: Mapped[str] = mapped_column(String(10), default="done")      # done | failed
    error: Mapped[str | None] = mapped_column(String(300))
    processing_ms: Mapped[int] = mapped_column(Integer, default=0)
    model_version: Mapped[str] = mapped_column(String(20))
    share_token: Mapped[str | None] = mapped_column(String(32), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    regions: Mapped[list[DetectionRegion]] = relationship(
        back_populates="detection", cascade="all, delete-orphan", order_by="DetectionRegion.id", lazy="selectin")


class DetectionRegion(Base):
    __tablename__ = "detection_regions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    detection_id: Mapped[str] = mapped_column(ForeignKey("detections.id", ondelete="CASCADE"), index=True)
    bbox_json: Mapped[list] = mapped_column(JSON)
    recognised_text: Mapped[str] = mapped_column(Text, default="")
    corrected_text: Mapped[str | None] = mapped_column(Text)
    line_json: Mapped[dict | None] = mapped_column(JSON)                 # matched line index / count
    detection: Mapped[Detection] = relationship(back_populates="regions")
    matches: Mapped[list[DetectionMatch]] = relationship(
        cascade="all, delete-orphan", order_by="DetectionMatch.rank", lazy="selectin")


class DetectionMatch(Base):
    __tablename__ = "detection_matches"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    region_id: Mapped[int] = mapped_column(ForeignKey("detection_regions.id", ondelete="CASCADE"), index=True)
    family: Mapped[str] = mapped_column(String(120))                    # catalogue family name
    weight: Mapped[int] = mapped_column(Integer)
    score: Mapped[float] = mapped_column(Float)
    confidence: Mapped[float] = mapped_column(Float)
    rank: Mapped[int] = mapped_column(Integer)
    data_json: Mapped[dict] = mapped_column(JSON, default=dict)          # licence, alternatives, variants…


class Feedback(Base):
    __tablename__ = "feedback"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    region_id: Mapped[int] = mapped_column(ForeignKey("detection_regions.id", ondelete="CASCADE"), index=True)
    family: Mapped[str] = mapped_column(String(120))
    is_correct: Mapped[bool] = mapped_column(Boolean)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    correct_family: Mapped[str | None] = mapped_column(String(120))      # set by reviewers
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    __table_args__ = (UniqueConstraint("region_id", "family", "user_id"),)


class Collection(Base):
    __tablename__ = "collections"
    id: Mapped[str] = mapped_column(String(24), primary_key=True, default=lambda: new_id("col"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    workspace_id: Mapped[str | None] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    items: Mapped[list[CollectionItem]] = relationship(cascade="all, delete-orphan", lazy="selectin")


class CollectionItem(Base):
    __tablename__ = "collection_items"
    collection_id: Mapped[str] = mapped_column(ForeignKey("collections.id", ondelete="CASCADE"), primary_key=True)
    family: Mapped[str] = mapped_column(String(120), primary_key=True)
    note: Mapped[str] = mapped_column(String(500), default="")
    added_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ApiKey(Base):
    __tablename__ = "api_keys"
    id: Mapped[str] = mapped_column(String(24), primary_key=True, default=lambda: new_id("key"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80), default="Default")
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    prefix: Mapped[str] = mapped_column(String(20))
    rate_per_minute: Mapped[int] = mapped_column(Integer, default=60)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ApiUsage(Base):
    __tablename__ = "api_usage"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    api_key_id: Mapped[str] = mapped_column(ForeignKey("api_keys.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    endpoint: Mapped[str] = mapped_column(String(40))
    status_code: Mapped[int] = mapped_column(Integer, default=200)
    cost_units: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class BatchJob(Base):
    __tablename__ = "batch_jobs"
    id: Mapped[str] = mapped_column(String(24), primary_key=True, default=lambda: new_id("job"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    workspace_id: Mapped[str | None] = mapped_column(ForeignKey("workspaces.id", ondelete="SET NULL"))
    api_key_id: Mapped[str | None] = mapped_column(ForeignKey("api_keys.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(12), default="queued")    # queued | running | done | failed
    total: Mapped[int] = mapped_column(Integer)
    completed: Mapped[int] = mapped_column(Integer, default=0)
    approved_fonts: Mapped[list] = mapped_column(JSON, default=list)
    webhook_url: Mapped[str | None] = mapped_column(String(500))
    webhook_status: Mapped[str | None] = mapped_column(String(40))
    inputs_json: Mapped[list] = mapped_column(JSON, default=list)        # [{name, image_key, text}]
    report_key: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class SiteInspection(Base):
    __tablename__ = "site_inspections"
    id: Mapped[str] = mapped_column(String(24), primary_key=True, default=lambda: new_id("ins"))
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    url: Mapped[str] = mapped_column(String(2000))
    result_json: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class AuditLog(Base):
    """Admin actions (bans, font additions, review decisions)."""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor_id: Mapped[str | None] = mapped_column(String(24))
    action: Mapped[str] = mapped_column(String(40))
    target: Mapped[str] = mapped_column(String(120), default="")
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


Index("ix_det_user_created", Detection.user_id, Detection.created_at)
Index("ix_det_ip_created", Detection.ip_hash, Detection.created_at)

PLANS = [
    dict(id="free", name="Free", daily_quota=None, history_limit=None,
         features_json={"collections": True, "pdf": True, "batch": True, "batch_max": 100, "workspaces": True, "fonts": True}),
]


def seed(db) -> None:  # noqa: ANN001
    for p in PLANS:
        row = db.get(Plan, p["id"])
        if row is None:
            db.add(Plan(**p))
        else:
            for k, v in p.items():
                setattr(row, k, v)
    db.flush()
    # Earlier versions had paid plans: move everyone to the free plan and drop the rest.
    db.query(User).filter(User.plan_id != "free").update({User.plan_id: "free"})
    try:
        with db.begin_nested():
            db.query(Plan).filter(Plan.id != "free").delete()
    except Exception:  # noqa: BLE001 - an old database still has subscription rows pointing at them; harmless
        pass
    db.commit()


class FontProject(Base):
    """A font made with the font creator. Anonymous projects are edited with a secret token and
    deleted after 7 days; signed-in users keep theirs."""
    __tablename__ = "font_projects"
    id: Mapped[str] = mapped_column(String(24), primary_key=True, default=lambda: new_id("fnt"))
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    edit_token_hash: Mapped[str | None] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(60))
    base_family: Mapped[str] = mapped_column(String(120))
    base_weight: Mapped[int] = mapped_column(Integer, default=400)
    sample_key: Mapped[str | None] = mapped_column(String(200))
    sample_text: Mapped[str] = mapped_column(Text, default="")
    detection_id: Mapped[str | None] = mapped_column(String(24))
    measured_json: Mapped[dict] = mapped_column(JSON, default=dict)      # style measured from the sample
    overrides_json: Mapped[dict] = mapped_column(JSON, default=dict)     # the user's adjustments
    drawn_json: Mapped[dict] = mapped_column(JSON, default=dict)         # char -> {key, top, lsb, rsb}
    skip_sample_json: Mapped[list] = mapped_column(JSON, default=list)   # sample letters the user replaced by generated ones
    sources_json: Mapped[dict] = mapped_column(JSON, default=dict)       # char -> sample | generated | drawn
    ttf_key: Mapped[str | None] = mapped_column(String(200))
    woff2_key: Mapped[str | None] = mapped_column(String(200))
    build_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Blob(Base):
    """Uploaded images, reports and font files, when they're kept in the database (hosts without a disk)."""
    __tablename__ = "blobs"
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    size: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class AppSecret(Base):
    """Secrets the app generates for itself, such as the session signing key."""
    __tablename__ = "app_secrets"
    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[str] = mapped_column(String(200))
