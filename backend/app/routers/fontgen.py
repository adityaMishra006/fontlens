"""Font creator: make an installable font in the style of a text sample (or from scratch), then
adjust it and draw any letter yourself. Free for everyone; signed-in users keep their fonts."""
from __future__ import annotations

import io
import re
import secrets
import time
from datetime import timedelta

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from PIL import Image
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from .. import detection, storage
from ..db import get_db
from ..engine import fontgen as fg
from ..engine.catalogue import catalogue
from ..engine.matcher import DetectError, detect
from ..limits import hit, ip_limit
from ..models import Detection, FontProject, User, now
from ..security import ip_hash, new_token, optional_user, sha256
from .detect import can_view

router = APIRouter(tags=["font creator"])

MAX_PER_USER = 100
ANON_DAYS = 7
DEFAULT_BASES = {"sans-serif": ["Inter", "Roboto", "Lato"], "serif": ["Lora", "Merriweather", "Noto Serif"],
                 "display": ["Oswald", "Bebas Neue", "Anton"], "handwriting": ["Dancing Script", "Caveat", "Pacifico"],
                 "monospace": ["Roboto Mono", "JetBrains Mono", "Source Code Pro"]}
OVERRIDE_LIMITS = {"width": (0.6, 1.6), "slant": (-20.0, 20.0), "x_height": (300.0, 650.0),
                   "weight": (-40.0, 40.0), "spacing": (-40.0, 160.0)}


# ---------- helpers ----------

def _base_family(name: str):
    fam = catalogue().get(name)
    if not fg.eligible_base(fam):
        raise HTTPException(400, f"{name} can't be used as a base: pick an open-licence Google or Fontsource font.")
    return fam


def _default_base(category: str = "sans-serif"):
    for n in DEFAULT_BASES.get(category, []) + DEFAULT_BASES["sans-serif"]:
        fam = catalogue().get(n)
        if fg.eligible_base(fam):
            return fam
    for fam in catalogue().families:
        if fg.eligible_base(fam):
            return fam
    raise HTTPException(503, "No base fonts are installed on this server.")


def _pick_weight(fam, w: int) -> int:
    return min(fam.files, key=lambda x: abs(x - w))


def _base_from_matches(matches: list[dict]):
    """The best-ranked match that may be reused, else the default for the best match's category."""
    for m in matches:
        fam = catalogue().get(m.get("family", ""))
        if fg.eligible_base(fam):
            return fam, int(m.get("weight", 400))
    cat = matches[0].get("category", "sans-serif") if matches else "sans-serif"
    return _default_base(cat), 400


def _access(db: Session, request: Request, user: User | None, pid: str) -> FontProject:
    p = db.get(FontProject, pid)
    token = request.headers.get("x-font-token", "")
    ok = p and ((user and p.user_id == user.id)
                or (token and p.edit_token_hash and secrets.compare_digest(sha256(token), p.edit_token_hash)))
    if not ok:
        raise HTTPException(404, "Font not found. If you made it without an account, open it in the same browser.")
    return p


def _style(p: FontProject) -> fg.Style:
    m, o = p.measured_json or {}, p.overrides_json or {}
    st = fg.Style(width=float(o.get("width", m.get("width", 1.0))), slant=float(o.get("slant", m.get("slant", 0.0))),
                  x_height=float(o.get("x_height", m.get("x_height", 0.0))), stroke=float(m.get("stroke", 0.0)),
                  spacing=float(o.get("spacing", m.get("spacing", 0.0))))
    return st


def _drawn(p: FontProject) -> dict[str, fg.Glyph]:
    out = {}
    for ch, d in (p.drawn_json or {}).items():
        try:
            out[ch] = fg.Glyph.from_png(storage.get(d["key"]), d)
        except FileNotFoundError:
            continue
    return out


def _build(p: FontProject, *, analyse: bool) -> None:
    """(Re)creates the font files. With analyse, the sample is measured again (new sample or new base)."""
    t0 = time.perf_counter()
    fam = _base_family(p.base_family)
    p.base_weight = _pick_weight(fam, p.base_weight)
    ref = fg.Reference.load(fam.files[p.base_weight])
    sample: dict[str, fg.Glyph] = {}
    if p.sample_key:
        img = Image.open(io.BytesIO(storage.get(p.sample_key)))
        try:
            s = fg.analyse_sample(img, p.sample_text, ref)
        except fg.FontGenError as e:
            raise HTTPException(400, str(e)) from e
        sample = s.glyphs
        if analyse:
            p.measured_json = fg.measure_style(s, ref).as_dict()
    elif analyse:
        p.measured_json = fg.Style().as_dict()
    st = _style(p)
    weight = float((p.overrides_json or {}).get("weight", 0.0))
    use = set(sample) - set(p.skip_sample_json or [])
    glyphs, sources = fg.assemble(ref, st, sample, _drawn(p), use, extra_weight=weight)
    ttf, woff2 = fg.build_font(p.name, glyphs, space=ref.space * st.width, style=st, base_name=fam.name,
                               base_licence=fam.licence)
    storage.delete(p.ttf_key)
    storage.delete(p.woff2_key)
    p.ttf_key = storage.put("fonts", ttf, "ttf")
    p.woff2_key = storage.put("fonts", woff2, "woff2")
    p.sources_json = sources
    p.build_ms = round((time.perf_counter() - t0) * 1000)
    p.updated_at = now()


def view(p: FontProject) -> dict:
    fam = catalogue().get(p.base_family)
    m = p.measured_json or {}
    counts = {"sample": 0, "generated": 0, "drawn": 0}
    for s in (p.sources_json or {}).values():
        counts[s] = counts.get(s, 0) + 1
    return {
        "id": p.id, "name": p.name, "sample_text": p.sample_text, "has_sample": bool(p.sample_key),
        "base": {"family": p.base_family, "weight": p.base_weight, "licence": fam.licence if fam else "",
                 "source": fam.source if fam else ""},
        "measured": m, "overrides": p.overrides_json or {}, "style": {**_style(p).as_dict(),
                                                                      "weight": (p.overrides_json or {}).get("weight", 0)},
        "sources": p.sources_json or {}, "counts": counts, "skip_sample": p.skip_sample_json or [],
        "drawn": sorted((p.drawn_json or {}).keys()), "charset": "".join(fg.CHARSET),
        "file_name": re.sub(r"[^A-Za-z0-9-]+", "-", p.name).strip("-") or "my-font",
        "build_ms": p.build_ms, "updated_at": p.updated_at.isoformat() + "Z", "created_at": p.created_at.isoformat() + "Z",
        "saved": bool(p.user_id),
    }


def delete_project(p: FontProject, db: Session) -> None:
    for k in [p.sample_key, p.ttf_key, p.woff2_key] + [d.get("key") for d in (p.drawn_json or {}).values()]:
        storage.delete(k)
    db.delete(p)


# ---------- endpoints ----------

@router.post("/api/fontgen")
async def create(
    request: Request,
    file: UploadFile | None = File(None),
    detection_id: str | None = Form(None),
    text: str = Form("", max_length=300),
    name: str = Form("", max_length=60),
    base_family: str | None = Form(None, max_length=120),
    base_weight: int = Form(400),
    category: str = Form("sans-serif", max_length=20),
    user: User | None = Depends(optional_user),
    db: Session = Depends(get_db),
):
    """Makes a font from a sample image (upload, or the image of one of your detections) and the
    text in it, or from scratch when there's no image."""
    ip_limit(request)
    hit(f"fontgen:{user.id if user else ip_hash(request)}", 20, 3600)
    if user and db.scalar(select(func.count()).select_from(FontProject).where(FontProject.user_id == user.id)) >= MAX_PER_USER:
        raise HTTPException(400, f"You can keep up to {MAX_PER_USER} fonts. Delete one to make another.")
    img = None
    if detection_id:
        det = db.get(Detection, detection_id)
        if not det or not det.image_key or not (can_view(db, det, user) or (det.user_id is None and det.ip_hash == ip_hash(request))):
            raise HTTPException(404, "That detection's image isn't available any more. Upload the sample again.")
        img = Image.open(io.BytesIO(storage.get(det.image_key)))
        if not text.strip() and det.regions:
            r = det.regions[0]
            text = r.corrected_text or r.recognised_text or ""
    elif file:
        data = await file.read(detection.MAX_BYTES + 1)
        if detection.is_pdf(data):
            raise HTTPException(400, "Use an image (PNG, JPG or WEBP) of the text, not a PDF.")
        img = detection.load_image(data) if data else None
    text = text.strip()
    if img is not None and not text:
        raise HTTPException(400, "Type the text that's in the sample, so each letter can be found.")
    if img is not None and img.width * img.height > 16_000_000:
        raise HTTPException(400, "That image is too large. Crop it to the text.")

    if base_family:
        fam, w = _base_family(base_family), base_weight
    elif img is not None:
        try:
            res = await run_in_threadpool(detect, img, text, top_k=12)
        except DetectError as e:
            raise HTTPException(400, str(e)) from e
        fam, w = _base_from_matches(res["matches"])
    else:
        fam, w = _default_base(category), base_weight

    token = None
    p = FontProject(name=(name.strip() or "My Font")[:60], base_family=fam.name, base_weight=w,
                    sample_text=text if img is not None else "", detection_id=detection_id, user_id=user.id if user else None)
    if not user:
        token, p.edit_token_hash = new_token()
    if img is not None:
        p.sample_key = storage.put_image(img, "fontgen")
    try:
        await run_in_threadpool(_build, p, analyse=True)
    except HTTPException:
        storage.delete(p.sample_key)
        raise
    db.add(p)
    db.commit()
    out = view(p)
    if token:
        out["edit_token"] = token
    return out


@router.get("/api/fontgen")
def list_mine(user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    if not user:
        return {"items": []}
    rows = db.scalars(select(FontProject).where(FontProject.user_id == user.id).order_by(FontProject.updated_at.desc())).all()
    return {"items": [view(p) for p in rows]}


@router.get("/api/fontgen/bases")
def bases(q: str = "", limit: int = 30):
    """Fonts that can be used as a base (open licence, so the result can be shared)."""
    q = q.strip().lower()
    out = []
    for f in sorted(catalogue().families, key=lambda f: f.popularity):
        if fg.eligible_base(f) and (not q or q in f.name.lower()):
            out.append({"family": f.name, "category": f.cat, "weights": sorted(f.files), "licence": f.licence})
            if len(out) >= max(1, min(limit, 100)):
                break
    return {"items": out}


@router.get("/api/fontgen/{pid}")
def get(pid: str, request: Request, user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    return view(_access(db, request, user, pid))


@router.get("/api/fontgen/{pid}/font.{ext}")
def font_file(pid: str, ext: str, request: Request, user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    p = _access(db, request, user, pid)
    if ext not in ("ttf", "woff2"):
        raise HTTPException(404, "Not found.")
    key = p.ttf_key if ext == "ttf" else p.woff2_key
    fname = view(p)["file_name"]
    try:
        data = storage.get(key)
    except (FileNotFoundError, TypeError) as e:
        raise HTTPException(404, "The font file is missing. Change anything to rebuild it.") from e
    return Response(data, media_type="font/ttf" if ext == "ttf" else "font/woff2",
                    headers={"Content-Disposition": f'attachment; filename="{fname}.{ext}"', "Cache-Control": "no-store"})


@router.get("/api/fontgen/{pid}/sample.png")
def sample_image(pid: str, request: Request, user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    p = _access(db, request, user, pid)
    if not p.sample_key:
        raise HTTPException(404, "This font has no sample.")
    return Response(storage.get(p.sample_key), media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


class PatchIn(BaseModel):
    name: str | None = Field(None, max_length=60)
    base_family: str | None = Field(None, max_length=120)
    base_weight: int | None = None
    overrides: dict[str, float | None] | None = None
    skip_sample: list[str] | None = None


@router.patch("/api/fontgen/{pid}")
async def update(pid: str, body: PatchIn, request: Request, user: User | None = Depends(optional_user),
                 db: Session = Depends(get_db)):
    p = _access(db, request, user, pid)
    hit(f"fontgen-edit:{p.id}", 60, 60)
    analyse = False
    if body.name is not None:
        p.name = body.name.strip()[:60] or "My Font"
    if body.base_family and body.base_family != p.base_family:
        _base_family(body.base_family)
        p.base_family, analyse = body.base_family, True
    if body.base_weight is not None and body.base_weight != p.base_weight:
        p.base_weight, analyse = body.base_weight, True
    if body.overrides is not None:
        o = dict(p.overrides_json or {})
        for k, v in body.overrides.items():
            if k not in OVERRIDE_LIMITS:
                raise HTTPException(400, f"Unknown setting: {k}.")
            if v is None:
                o.pop(k, None)
            else:
                lo, hi = OVERRIDE_LIMITS[k]
                o[k] = max(lo, min(hi, float(v)))
        p.overrides_json = o
    if body.skip_sample is not None:
        p.skip_sample_json = sorted({c for c in body.skip_sample if c in fg.CHARSET})
    await run_in_threadpool(_build, p, analyse=analyse)
    db.commit()
    return view(p)


@router.put("/api/fontgen/{pid}/glyphs/{code}")
async def draw_glyph(pid: str, code: int, request: Request, file: UploadFile = File(...),
                     user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    """A letter drawn in the editor (a 1000 x 1250 unit canvas: top edge 1000 units above the baseline)."""
    p = _access(db, request, user, pid)
    hit(f"fontgen-edit:{p.id}", 60, 60)
    ch = chr(code) if 0 < code < 0x110000 else ""
    if ch not in fg.CHARSET:
        raise HTTPException(400, "You can draw the letters, digits and punctuation of basic Latin.")
    data = await file.read(2_000_001)
    if len(data) > 2_000_000:
        raise HTTPException(413, "That drawing is too large.")
    try:
        g = fg.glyph_from_drawing(data, 40.0)
    except Exception as e:  # noqa: BLE001 - not an image
        raise HTTPException(400, "That isn't a PNG drawing.") from e
    if g is None:
        raise HTTPException(400, "The drawing is empty. Draw the letter, then save.")
    drawn = dict(p.drawn_json or {})
    if ch in drawn:
        storage.delete(drawn[ch].get("key"))
    drawn[ch] = {"key": storage.put("fontgen", g.to_png(), "png"), **g.meta()}
    p.drawn_json = drawn
    await run_in_threadpool(_build, p, analyse=False)
    db.commit()
    return view(p)


@router.delete("/api/fontgen/{pid}/glyphs/{code}")
async def undraw_glyph(pid: str, code: int, request: Request, user: User | None = Depends(optional_user),
                       db: Session = Depends(get_db)):
    p = _access(db, request, user, pid)
    ch = chr(code) if 0 < code < 0x110000 else ""
    drawn = dict(p.drawn_json or {})
    if ch in drawn:
        storage.delete(drawn.pop(ch).get("key"))
        p.drawn_json = drawn
        await run_in_threadpool(_build, p, analyse=False)
        db.commit()
    return view(p)


@router.post("/api/fontgen/{pid}/claim")
def claim(pid: str, request: Request, user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    """Moves a font made before signing in into the account, so it's kept."""
    if not user:
        raise HTTPException(401, "Sign in to keep this font.")
    p = _access(db, request, None, pid)
    p.user_id, p.edit_token_hash = user.id, None
    db.commit()
    return view(p)


@router.delete("/api/fontgen/{pid}")
def remove(pid: str, request: Request, user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    delete_project(_access(db, request, user, pid), db)
    db.commit()
    return {"ok": True}


def purge_anonymous_fonts(db: Session) -> int:
    rows = db.scalars(select(FontProject).where(FontProject.user_id.is_(None),
                                                FontProject.updated_at < now() - timedelta(days=ANON_DAYS))).all()
    for p in rows:
        delete_project(p, db)
    db.commit()
    return len(rows)
