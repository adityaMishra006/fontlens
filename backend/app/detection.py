"""Detection service: input decoding (image, URL, PDF), text regions, matching and storage."""
from __future__ import annotations

import base64
import io
import time

from fastapi import HTTPException
from PIL import Image, UnidentifiedImageError
from sqlalchemy.orm import Session

from . import storage
from .engine import ocr
from .engine.catalogue import catalogue
from .engine.matcher import MODEL_VERSION, DetectError, detect, specimen_png
from .models import Detection, DetectionMatch, DetectionRegion, User
from .netfetch import FetchError, fetch

MAX_BYTES = 10 * 1024 * 1024
IMAGE_FORMATS = {"PNG", "JPEG", "WEBP"}
MAX_PDF_PAGES = 10


def load_image(data: bytes) -> Image.Image:
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "Images can be up to 10 MB.")
    try:
        img = Image.open(io.BytesIO(data))
        fmt = img.format
        img.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as e:
        raise HTTPException(400, "That file isn't a PNG, JPG or WEBP image we can read.") from e
    if fmt not in IMAGE_FORMATS:
        raise HTTPException(400, f"{fmt or 'This'} images aren't supported. Use PNG, JPG or WEBP.")
    if img.width < 8 or img.height < 8:
        raise HTTPException(400, "That image is too small to read.")
    return img


def is_pdf(data: bytes) -> bool:
    return data[:5] == b"%PDF-"


def pdf_pages(data: bytes, dpi: int = 150) -> list[Image.Image]:
    """Rasterises the first 10 pages (FR-IN-4)."""
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "PDFs can be up to 10 MB.")
    import pymupdf
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, "That PDF couldn't be opened.") from e
    if doc.needs_pass:
        raise HTTPException(400, "That PDF is password-protected.")
    pages = []
    for page in list(doc)[:MAX_PDF_PAGES]:
        pix = page.get_pixmap(dpi=dpi, alpha=False)
        pages.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
    if not pages:
        raise HTTPException(400, "That PDF has no pages.")
    return pages


def image_from_url(url: str) -> bytes:
    try:
        r = fetch(url, max_bytes=MAX_BYTES, accept="image/png,image/jpeg,image/webp,application/pdf;q=0.8")
    except FetchError as e:
        if str(e) == "too_large":
            raise HTTPException(413, "That image is larger than 10 MB.") from e
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001 - network errors
        raise HTTPException(400, "Couldn't download that image. Check the address.") from e
    if r.status_code != 200:
        raise HTTPException(400, f"The image address returned HTTP {r.status_code}.")
    return r.content


def _crop_region(img: Image.Image, bbox: list[int], line_h: int) -> Image.Image:
    pad = max(4, int(line_h * 0.25))
    x0, y0, x1, y1 = bbox
    return img.crop((max(0, x0 - pad), max(0, y0 - pad), min(img.width, x1 + pad), min(img.height, y1 + pad)))


def find_regions(img: Image.Image, text: str | None, mode: str) -> list[dict]:
    """mode: 'auto' (every text block, FR-DT-2/4) or 'single' (the whole image is one block)."""
    if text and text.strip():
        return [{"bbox": [0, 0, img.width, img.height], "text": text.strip(), "image": img, "recognised": ""}]
    lines = ocr.read_lines(img)
    if not lines:
        raise DetectError("No text found in this image. Crop closer to the text, or type the text yourself.")
    if mode == "single":
        joined = "\n".join(ln["text"] for ln in lines)
        return [{"bbox": [0, 0, img.width, img.height], "text": joined, "image": img, "recognised": joined}]
    out = []
    for r in ocr.group_regions(lines):
        out.append({"bbox": r["bbox"], "text": r["text"], "image": _crop_region(img, r["bbox"], r["line_h"]),
                    "recognised": r["text"]})
    return out


def run(db: Session, img: Image.Image, *, text: str | None = None, regions: str = "auto", top_k: int = 5,
        user: User | None = None, ip_hash: str | None = None, source: str = "web", api_key_id: str | None = None,
        workspace_id: str | None = None, batch_id: str | None = None, batch_index: int | None = None, specimens: bool = False,
        keep_image: bool = True) -> dict:
    t0 = time.perf_counter()
    if img.width * img.height > 3000 * 3000:
        img.thumbnail((3000, 3000))
    top_k = max(1, min(int(top_k), 20))
    found = find_regions(img, text, regions)
    results, first_error = [], None
    for r in found:
        try:
            res = detect(r["image"], r["text"], top_k=top_k)
        except DetectError as e:
            first_error = first_error or e
            continue
        results.append((r, res))
    if not results:
        raise first_error or DetectError("No text found.")

    det = Detection(user_id=user.id if user else None, workspace_id=workspace_id, api_key_id=api_key_id,
                    batch_id=batch_id, batch_index=batch_index, ip_hash=ip_hash, source=source, model_version=MODEL_VERSION,
                    image_key=storage.put_image(img) if keep_image else None)
    db.add(det)
    for r, res in results:
        region = DetectionRegion(bbox_json=r["bbox"], recognised_text=r["recognised"] or r["text"],
                                 corrected_text=r["text"] if not r["recognised"] else None,
                                 line_json={**res["line"], "angle": res["angle"]})
        det.regions.append(region)
        for rank, m in enumerate(res["matches"]):
            region.matches.append(DetectionMatch(family=m["family"], weight=m["weight"], score=m["score"],
                                                 confidence=m["confidence"], rank=rank, data_json=_match_extra(m)))
    det.processing_ms = round((time.perf_counter() - t0) * 1000)
    db.commit()
    return serialize(det, specimens=specimens, timings=[res["timings"] for _, res in results])


def _match_extra(m: dict) -> dict:
    return {k: m[k] for k in ("style", "free_alternatives", "variants", "shape")}


def match_view(m: DetectionMatch, text: str, specimens: bool) -> dict:
    fam = catalogue().get(m.family)
    info = fam.info() if fam else {"family": m.family, "licence": "", "is_free": False, "source_url": "", "web_loadable": False}
    out = {**info, "weight": m.weight, "style": m.data_json.get("style", ""), "score": m.score, "confidence": m.confidence,
           "css": fam.css(m.weight) if fam else "", "free_alternatives": m.data_json.get("free_alternatives", []),
           "variants": m.data_json.get("variants", [])}
    if specimens and fam and not fam.web_loadable and fam.files:
        png = specimen_png(fam, m.weight, text.splitlines()[0] if text else fam.name)
        out["specimen"] = "data:image/png;base64," + base64.b64encode(png).decode()
    return out


def serialize(det: Detection, *, specimens: bool = False, timings: list | None = None, image_url: str | None = None) -> dict:
    regions = []
    for r in det.regions:
        text = r.corrected_text or r.recognised_text
        matches = [match_view(m, text, specimens) for m in r.matches]
        regions.append({
            "id": r.id, "bbox": r.bbox_json, "text": text, "recognised_text": r.recognised_text,
            "line": r.line_json, "matches": matches,
            "free_alternatives": matches[0]["free_alternatives"] if matches else [],
        })
    out = {"id": det.id, "created_at": det.created_at.isoformat() + "Z", "regions": regions,
           "model_version": det.model_version, "processing_ms": det.processing_ms, "status": det.status}
    if timings:
        out["timings"] = timings
    if image_url:
        out["image_url"] = image_url
    if det.share_token:
        out["share_token"] = det.share_token
    return out
