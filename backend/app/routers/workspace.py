"""Teams (FR-TM-1, FR-TM-2), collections (FR-AC-5), batch jobs and the website inspector for
signed-in users, and account export and deletion (FR-AC-4, DPDP / GDPR)."""
from __future__ import annotations

import json
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from .. import batch, emailer, inspector, storage
from ..config import settings
from ..db import get_db
from ..engine.catalogue import catalogue
from ..limits import hit, ip_limit
from ..models import (ApiKey, ApiUsage, BatchJob, Collection, CollectionItem, Detection, Feedback, FontProject,
                      SiteInspection, User, Workspace, WorkspaceInvite, WorkspaceMember, now)
from ..security import clear_session, current_user, new_token, optional_user, sha256, verified_user, verify_password
from .auth import user_view
from .detect import member_role
from .fontgen import delete_project as delete_font_project
from .fontgen import view as fontgen_view

router = APIRouter(tags=["workspace"])


# ---------- workspaces ----------

class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    approved_fonts: list[str] | None = None


class InviteIn(BaseModel):
    email: EmailStr
    role: str = Field("member", pattern="^(admin|member)$")


class RoleIn(BaseModel):
    role: str = Field(pattern="^(admin|member)$")


def ws_view(db: Session, ws: Workspace, user: User) -> dict:
    members = db.scalars(select(WorkspaceMember).where(WorkspaceMember.workspace_id == ws.id)).all()
    invites = db.scalars(select(WorkspaceInvite).where(WorkspaceInvite.workspace_id == ws.id, WorkspaceInvite.accepted_at.is_(None),
                                                       WorkspaceInvite.expires_at > now())).all()
    me = next((m for m in members if m.user_id == user.id), None)
    return {"id": ws.id, "name": ws.name, "role": me.role if me else None, "approved_fonts": ws.approved_fonts,
            "members": [{"user_id": m.user_id, "email": m.user.email, "name": m.user.name, "role": m.role} for m in members],
            "invites": [{"id": i.id, "email": i.email, "role": i.role} for i in invites] if me and me.role != "member" else []}


def need_role(db: Session, user: User, ws_id: str, *roles: str) -> Workspace:
    role = member_role(db, user, ws_id)
    if roles and role not in roles:
        raise HTTPException(403, "Only workspace owners and admins can do that.")
    return db.get(Workspace, ws_id)


@router.get("/api/workspaces")
def list_workspaces(user: User = Depends(current_user), db: Session = Depends(get_db)):
    ids = db.scalars(select(WorkspaceMember.workspace_id).where(WorkspaceMember.user_id == user.id)).all()
    return {"workspaces": [ws_view(db, db.get(Workspace, i), user) for i in ids]}


@router.post("/api/workspaces", status_code=201)
def create_workspace(body: WorkspaceIn, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    if not user.plan.features_json.get("workspaces"):
        raise HTTPException(402, "Shared workspaces are part of the Team plan.")
    ws = Workspace(name=body.name.strip(), owner_id=user.id, approved_fonts=body.approved_fonts or [])
    db.add(ws)
    db.flush()
    db.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="owner"))
    db.commit()
    return ws_view(db, ws, user)


@router.patch("/api/workspaces/{ws_id}")
def update_workspace(ws_id: str, body: WorkspaceIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    ws = need_role(db, user, ws_id, "owner", "admin")
    ws.name = body.name.strip()
    if body.approved_fonts is not None:
        ws.approved_fonts = [f.strip() for f in body.approved_fonts if f.strip()][:200]
    db.commit()
    return ws_view(db, ws, user)


@router.delete("/api/workspaces/{ws_id}")
def delete_workspace(ws_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    ws = need_role(db, user, ws_id, "owner")
    db.delete(ws)
    db.commit()
    return {"ok": True}


MAX_MEMBERS = 50  # fair use: workspaces are free


@router.post("/api/workspaces/{ws_id}/invites", status_code=201)
def invite(ws_id: str, body: InviteIn, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    ws = need_role(db, user, ws_id, "owner", "admin")
    hit(f"invite:{user.id}", 30, 3600)
    email = body.email.lower()
    members = db.scalars(select(WorkspaceMember).where(WorkspaceMember.workspace_id == ws.id)).all()
    if any(m.user.email == email for m in members):
        raise HTTPException(409, "They're already in this workspace.")
    pending = db.scalars(select(WorkspaceInvite).where(WorkspaceInvite.workspace_id == ws.id,
                                                       WorkspaceInvite.accepted_at.is_(None), WorkspaceInvite.expires_at > now())).all()
    if len(members) + len(pending) >= MAX_MEMBERS:
        raise HTTPException(400, f"A workspace can have up to {MAX_MEMBERS} people. Contact us if you need more.")
    token, h = new_token()
    db.add(WorkspaceInvite(workspace_id=ws.id, email=email, role=body.role, token_hash=h, invited_by=user.id,
                           expires_at=now() + timedelta(days=7)))
    db.commit()
    emailer.send(email, f"{user.name or user.email} invited you to {ws.name} on FontLens",
                 f"Join the {ws.name} workspace to share detections and font collections:\n"
                 f"{settings().public_url.rstrip('/')}/#/join?token={token}\n\nThe invitation works for 7 days.")
    return ws_view(db, ws, user)


@router.delete("/api/workspaces/{ws_id}/invites/{invite_id}")
def cancel_invite(ws_id: str, invite_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    need_role(db, user, ws_id, "owner", "admin")
    db.execute(delete(WorkspaceInvite).where(WorkspaceInvite.id == invite_id, WorkspaceInvite.workspace_id == ws_id))
    db.commit()
    return {"ok": True}


class TokenIn(BaseModel):
    token: str = Field(max_length=100)


@router.post("/api/workspaces/join")
def join(body: TokenIn, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    inv = db.scalar(select(WorkspaceInvite).where(WorkspaceInvite.token_hash == sha256(body.token)))
    if not inv or inv.accepted_at or inv.expires_at < now():
        raise HTTPException(400, "This invitation has expired or was already used.")
    if inv.email != user.email:
        raise HTTPException(403, f"This invitation was sent to {inv.email}. Sign in with that address to accept it.")
    if not db.get(WorkspaceMember, (inv.workspace_id, user.id)):
        db.add(WorkspaceMember(workspace_id=inv.workspace_id, user_id=user.id, role=inv.role))
    inv.accepted_at = now()
    db.commit()
    return ws_view(db, db.get(Workspace, inv.workspace_id), user)


@router.patch("/api/workspaces/{ws_id}/members/{member_id}")
def set_role(ws_id: str, member_id: str, body: RoleIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    ws = need_role(db, user, ws_id, "owner", "admin")
    m = db.get(WorkspaceMember, (ws_id, member_id))
    if not m or m.role == "owner":
        raise HTTPException(400, "The owner's role can't be changed.")
    m.role = body.role
    db.commit()
    return ws_view(db, ws, user)


@router.delete("/api/workspaces/{ws_id}/members/{member_id}")
def remove_member(ws_id: str, member_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    ws = need_role(db, user, ws_id) if member_id == user.id else need_role(db, user, ws_id, "owner", "admin")
    m = db.get(WorkspaceMember, (ws_id, member_id))
    if not m:
        raise HTTPException(404, "Not a member.")
    if m.role == "owner":
        raise HTTPException(400, "The owner can't leave. Delete the workspace instead.")
    db.delete(m)
    db.commit()
    return {"ok": True}


# ---------- collections ----------

class CollectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    workspace_id: str | None = None


class ItemIn(BaseModel):
    family: str = Field(max_length=120)
    note: str = Field("", max_length=500)


def col_view(c: Collection) -> dict:
    cat = catalogue()
    return {"id": c.id, "name": c.name, "workspace_id": c.workspace_id, "created_at": c.created_at.isoformat() + "Z",
            "items": [{"family": i.family, "note": i.note, "font": (f.info() if (f := cat.get(i.family)) else None)}
                      for i in sorted(c.items, key=lambda i: i.added_at)]}


def get_collection(db: Session, user: User, col_id: str, write: bool = False) -> Collection:
    c = db.get(Collection, col_id)
    if not c:
        raise HTTPException(404, "Collection not found.")
    if c.workspace_id:
        member_role(db, user, c.workspace_id)
    elif c.owner_id != user.id:
        raise HTTPException(404, "Collection not found.")
    return c


def need_collections(user: User) -> None:
    if not user.plan.features_json.get("collections"):
        raise HTTPException(402, "Collections are part of Pro.")


@router.get("/api/collections")
def list_collections(user: User = Depends(current_user), db: Session = Depends(get_db)):
    ws_ids = db.scalars(select(WorkspaceMember.workspace_id).where(WorkspaceMember.user_id == user.id)).all()
    cols = db.scalars(select(Collection).where((Collection.owner_id == user.id) & Collection.workspace_id.is_(None)
                                               | Collection.workspace_id.in_(ws_ids)).order_by(Collection.created_at)).all()
    return {"collections": [col_view(c) for c in cols]}


@router.post("/api/collections", status_code=201)
def create_collection(body: CollectionIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    need_collections(user)
    if body.workspace_id:
        member_role(db, user, body.workspace_id)
    c = Collection(owner_id=user.id, workspace_id=body.workspace_id, name=body.name.strip())
    db.add(c)
    db.commit()
    return col_view(c)


@router.patch("/api/collections/{col_id}")
def rename_collection(col_id: str, body: CollectionIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = get_collection(db, user, col_id)
    c.name = body.name.strip()
    db.commit()
    return col_view(c)


@router.delete("/api/collections/{col_id}")
def delete_collection(col_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = get_collection(db, user, col_id)
    db.delete(c)
    db.commit()
    return {"ok": True}


@router.post("/api/collections/{col_id}/items")
def add_item(col_id: str, body: ItemIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    need_collections(user)
    c = get_collection(db, user, col_id)
    fam = catalogue().get(body.family)
    if not fam:
        raise HTTPException(404, "That font isn't in the FontLens catalogue.")
    item = db.get(CollectionItem, (c.id, fam.name))
    if item:
        item.note = body.note
    else:
        c.items.append(CollectionItem(family=fam.name, note=body.note))
    db.commit()
    return col_view(c)


@router.delete("/api/collections/{col_id}/items/{family}")
def remove_item(col_id: str, family: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = get_collection(db, user, col_id)
    db.execute(delete(CollectionItem).where(CollectionItem.collection_id == c.id, CollectionItem.family == family))
    db.commit()
    db.refresh(c)
    return col_view(c)


# ---------- website inspector (web) ----------

class InspectIn(BaseModel):
    url: str = Field(max_length=2000)


@router.post("/api/inspect")
async def inspect_web(body: InspectIn, request: Request, user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    ip_limit(request)
    hit(f"inspect:{request.client.host if request.client else ''}", 20, 3600)
    try:
        res = await run_in_threadpool(inspector.inspect, body.url)
    except inspector.InspectError as e:
        raise HTTPException(400, str(e)) from e
    if user:
        db.add(SiteInspection(user_id=user.id, url=res["url"], result_json=res))
        db.commit()
    return res


@router.get("/api/inspections")
def inspections(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(SiteInspection).where(SiteInspection.user_id == user.id).order_by(SiteInspection.created_at.desc()).limit(50))
    return {"items": [{"id": r.id, "url": r.url, "created_at": r.created_at.isoformat() + "Z",
                       "fonts": [f["family"] for f in r.result_json.get("fonts", [])][:6]} for r in rows]}


# ---------- batch (web) ----------

@router.post("/api/batch", status_code=202)
async def batch_web(request: Request, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    job = await batch.create_from_request(request, db, user)
    return batch.job_view(job)


def get_job(db: Session, user: User, job_id: str) -> BatchJob:
    job = db.get(BatchJob, job_id)
    if not job or (job.user_id != user.id and not (job.workspace_id and db.get(WorkspaceMember, (job.workspace_id, user.id)))):
        raise HTTPException(404, "Job not found.")
    return job


@router.get("/api/batch")
def list_batches(user: User = Depends(current_user), db: Session = Depends(get_db)):
    jobs = db.scalars(select(BatchJob).where(BatchJob.user_id == user.id).order_by(BatchJob.created_at.desc()).limit(50))
    return {"jobs": [batch.job_view(j) for j in jobs]}


@router.get("/api/batch/{job_id}")
def batch_status(job_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return batch.job_view(get_job(db, user, job_id), results=db)


@router.get("/api/batch/{job_id}/report.{fmt}")
def batch_report(job_id: str, fmt: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return batch.report_response(db, get_job(db, user, job_id), fmt)


# ---------- account: export and deletion ----------

@router.get("/api/account/export")
def export(user: User = Depends(current_user), db: Session = Depends(get_db)):
    from .. import detection
    dets = db.scalars(select(Detection).where(Detection.user_id == user.id).order_by(Detection.created_at)).all()
    data = {
        "exported_at": now().isoformat() + "Z", "user": user_view(user),
        "detections": [detection.serialize(d) for d in dets],
        "feedback": [{"region_id": f.region_id, "family": f.family, "is_correct": f.is_correct, "created_at": str(f.created_at)}
                     for f in db.scalars(select(Feedback).where(Feedback.user_id == user.id))],
        "collections": [col_view(c) for c in db.scalars(select(Collection).where(Collection.owner_id == user.id))],
        "api_keys": [{"name": k.name, "prefix": k.prefix, "created_at": str(k.created_at), "revoked_at": str(k.revoked_at or "")}
                     for k in db.scalars(select(ApiKey).where(ApiKey.user_id == user.id))],
        "site_inspections": [{"url": s.url, "created_at": str(s.created_at)}
                             for s in db.scalars(select(SiteInspection).where(SiteInspection.user_id == user.id))],
        "created_fonts": [fontgen_view(p) for p in db.scalars(select(FontProject).where(FontProject.user_id == user.id))],
    }
    return Response(json.dumps(data, indent=2, default=str), media_type="application/json",
                    headers={"Content-Disposition": 'attachment; filename="fontlens-export.json"'})


class DeleteIn(BaseModel):
    password: str = Field("", max_length=200)
    confirm: str = Field(max_length=20)


@router.post("/api/account/delete")
def delete_account(body: DeleteIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if body.confirm != "DELETE":
        raise HTTPException(400, 'Type DELETE to confirm.')
    if user.password_hash and not verify_password(body.password, user.password_hash):
        raise HTTPException(400, "Your password is incorrect.")
    owned = db.scalars(select(Workspace).where(Workspace.owner_id == user.id)).all()
    for d in db.scalars(select(Detection).where(Detection.user_id == user.id)):
        storage.delete(d.image_key)
    for job in db.scalars(select(BatchJob).where(BatchJob.user_id == user.id)):
        for it in job.inputs_json:
            storage.delete(it.get("image_key"))
        storage.delete(job.report_key)
    for p in db.scalars(select(FontProject).where(FontProject.user_id == user.id)):
        delete_font_project(p, db)
    for ws in owned:
        db.delete(ws)
    db.execute(delete(ApiUsage).where(ApiUsage.user_id == user.id))
    db.delete(user)
    db.commit()
    resp = Response(json.dumps({"ok": True}), media_type="application/json")
    clear_session(resp)
    return resp
