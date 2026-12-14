"""Server-side font matcher: a NumPy/Pillow port of js/engine.js (same pipeline and weights).

pre-process (grayscale, Otsu, polarity, deskew, crop, line split, small-text upscale)
-> stage 1: rank every style in the catalogue from precomputed glyph metrics (vectorised)
-> stage 2: render the shortlist with each font file and compare pixels
-> group same-design families, calibrate confidence, add free alternatives.
"""
from __future__ import annotations

import io
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .catalogue import Catalogue, Family, catalogue

MODEL_VERSION = "fl-1.2"
CMP_H = 40
RENDER_SIZE = 64
STAGE2_FAMILIES = 40
PROFILE_BINS = 48
TARGET_ROWS = 64
MIN_LINE_H = 48
SMALL_GROUP, RENDER_PER_GROUP = 6, 3
W1 = dict(aspect=2.2, density=1.4, cols=2.0, rows=1.0, missing=0.6, densityBias=1.05,
          aspectTolPx=0.75, thickenDark=5.5, thickenLight=4, densityMinW=0.25)

Image.MAX_IMAGE_PIXELS = 40_000_000  # refuse decompression bombs


class DetectError(ValueError):
    """A problem with the input that the user can fix (HTTP 400)."""


# ---------- image primitives ----------

def to_gray(img: Image.Image) -> np.ndarray:
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
        img = Image.alpha_composite(bg, img)
    return np.asarray(img.convert("L"), dtype=np.uint8)


def otsu(g: np.ndarray) -> int:
    hist = np.bincount(g.ravel(), minlength=256).astype(np.float64)
    total = g.size
    cum = np.cumsum(hist)
    cum_mean = np.cumsum(hist * np.arange(256))
    wb, wf = cum, total - cum
    with np.errstate(divide="ignore", invalid="ignore"):
        mb = cum_mean / wb
        mf = (cum_mean[-1] - cum_mean) / wf
        between = wb * wf * (mb - mf) ** 2
    between[(wb == 0) | (wf == 0)] = -1
    return int(np.argmax(between)) if between.max() > 0 else 127


def binarize(g: np.ndarray) -> tuple[np.ndarray, bool]:
    """Returns (mask with True = ink, inverted). The border decides polarity: it is background."""
    m = g <= otsu(g)
    border = np.concatenate([m[0], m[-1], m[:, 0], m[:, -1]])
    inverted = bool(border.mean() > 0.5)
    return (~m if inverted else m), inverted


def ink_box(m: np.ndarray) -> tuple[int, int, int, int] | None:
    total = int(m.sum())
    if not total:
        return None
    rows, cols = m.sum(1), m.sum(0)
    mn = max(1, min(3, total * 0.002))
    ys = np.nonzero(rows >= mn)[0]
    xs = np.nonzero(cols >= mn)[0]
    if not len(ys) or not len(xs):
        return None
    y0, y1, x0, x1 = ys[0], ys[-1], xs[0], xs[-1]
    return int(x0), int(y0), int(x1 - x0 + 1), int(y1 - y0 + 1)


def crop(m: np.ndarray, b: tuple[int, int, int, int]) -> np.ndarray:
    x, y, w, h = b
    return m[y:y + h, x:x + w]


def resize_gray(g: np.ndarray, w: int, h: int, method=Image.Resampling.BICUBIC) -> np.ndarray:
    return np.asarray(Image.fromarray(g).resize((max(1, round(w)), max(1, round(h))), method))


def sample_field(ink: np.ndarray, W: int, H: int) -> np.ndarray:
    """Ink coverage in [0,1] at W x H, with a 3x3 box blur for tolerance to misalignment."""
    im = Image.fromarray((ink * 255).astype(np.uint8)).resize((W, H), Image.Resampling.BILINEAR)
    f = np.asarray(im, dtype=np.float32) / 255.0
    p = np.pad(f, 1)
    ones = np.pad(np.ones_like(f), 1)
    s = sum(p[1 + dy:1 + dy + H, 1 + dx:1 + dx + W] for dy in (-1, 0, 1) for dx in (-1, 0, 1))
    n = sum(ones[1 + dy:1 + dy + H, 1 + dx:1 + dx + W] for dy in (-1, 0, 1) for dx in (-1, 0, 1))
    return s / n


# ---------- deskew (FR-PP-1, up to ±30°) ----------

_ANGLES = np.concatenate([np.arange(-30, 31, 1.0)])


def estimate_skew(g: np.ndarray) -> float:
    scale = min(1.0, 320 / max(g.shape))
    small = resize_gray(g, g.shape[1] * scale, g.shape[0] * scale, Image.Resampling.BILINEAR) if scale < 1 else g
    m, _ = binarize(small)
    ys, xs = np.nonzero(m)
    if len(xs) < 20:
        return 0.0
    diag = int(np.ceil(np.hypot(*m.shape)))

    def score(deg: float) -> float:
        a = np.deg2rad(deg)
        proj = np.rint(ys * np.cos(a) - xs * np.sin(a)).astype(np.int64) + diag
        h = np.bincount(proj, minlength=2 * diag + 2).astype(np.float64)
        return float((h * h).sum())

    scores = [score(d) for d in _ANGLES]
    best = float(_ANGLES[int(np.argmax(scores))])
    best_s = max(scores)
    fine = best
    for d in np.arange(best - 1, best + 1.01, 0.25):
        s = score(d)
        if s > best_s:
            best_s, fine = s, float(d)
    return fine


def rotate(g: np.ndarray, deg: float) -> np.ndarray:
    border = int(np.concatenate([g[0], g[-1], g[:, 0], g[:, -1]]).mean())
    # Canvas rotation in the browser is clockwise for positive angles; PIL's is anticlockwise.
    return np.asarray(Image.fromarray(g).rotate(-deg, Image.Resampling.BICUBIC, expand=True, fillcolor=border))


# ---------- target preparation ----------

@dataclass
class Line:
    ink: np.ndarray
    aspect: float
    dark: bool
    src_h: float
    box: tuple[int, int, int, int]


def split_lines(m: np.ndarray, box: tuple[int, int, int, int]) -> list[tuple[int, int, int, int]]:
    bx, by, bw, bh = box
    sub = m[by:by + bh, bx:bx + bw]
    rows = sub.sum(1)
    empty = int(rows.max() * 0.01)
    segs: list[list[int]] = []
    for y in range(bh):
        if rows[y] <= empty:
            continue
        if segs and segs[-1][1] == y - 1:
            segs[-1][1] = y
        else:
            segs.append([y, y])
    while len(segs) >= 2:
        tallest = max(s[1] - s[0] + 1 for s in segs)
        i = next((k for k, s in enumerate(segs) if s[1] - s[0] + 1 < tallest * 0.35), -1)
        if i < 0:
            break
        up = segs[i][0] - segs[i - 1][1] if i > 0 else float("inf")
        down = segs[i + 1][0] - segs[i][1] if i < len(segs) - 1 else float("inf")
        j = i - 1 if up <= down else i + 1
        merged = [min(segs[i][0], segs[j][0]), max(segs[i][1], segs[j][1])]
        segs = sorted([s for k, s in enumerate(segs) if k not in (i, j)] + [merged])
    out = []
    for y0, y1 in segs:
        cols = np.nonzero(sub[y0:y1 + 1].any(0))[0]
        out.append((bx + int(cols[0]), by + y0, int(cols[-1] - cols[0] + 1), y1 - y0 + 1))
    return out


def refine_line(g: np.ndarray, m: np.ndarray, inverted: bool, b: tuple[int, int, int, int], k0: float) -> Line:
    x, y, w, h = b
    if h >= MIN_LINE_H:
        return Line(crop(m, b), w / h, inverted, h / k0, b)
    pad = 2
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(g.shape[1], x + w + pad), min(g.shape[0], y + h + pad)
    k = min(8.0, MIN_LINE_H / h)
    up = resize_gray(g[y0:y1, x0:x1], (x1 - x0) * k, (y1 - y0) * k)
    m2, inv2 = binarize(up)
    b2 = ink_box(m2)
    if not b2:
        return Line(crop(m, b), w / h, inverted, h / k0, b)
    return Line(crop(m2, b2), b2[2] / b2[3], inv2, h / k0, b)


def prepare_target(img: Image.Image, deskew: bool = True) -> dict:
    g = to_gray(img)
    k0 = 1.0
    if g.shape[0] < 60:
        k0 = min(4.0, 60 / g.shape[0])
        g = resize_gray(g, g.shape[1] * k0, g.shape[0] * k0)
    angle = 0.0
    if deskew:
        angle = estimate_skew(g)
        if abs(angle) >= 0.5:
            g = rotate(g, -angle)
    m, inverted = binarize(g)
    box = ink_box(m)
    if not box or box[2] < 4 or box[3] < 4:
        raise DetectError("No text found in the selected area. Try a tighter crop around one line of text.")
    lines = [refine_line(g, m, inverted, b, k0) for b in split_lines(m, box)]
    return {"ink": crop(m, box), "angle": angle, "lines": lines, "scale": k0}


def pick_line(lines: list[Line], text: str) -> tuple[Line, str, int, int]:
    typed = [s.strip() for s in text.splitlines() if s.strip()]
    k = len(lines)
    if k <= 1:
        return lines[0], " ".join(typed), 0, 1
    if len(typed) != k:
        if len(typed) == 1:
            raise DetectError(f"Your selection has {k} lines of text, but the text has 1. Put each line on its own line, "
                              "or select just one line of the image.")
        raise DetectError(f"Your selection has {k} lines of text, but the text has {len(typed)}. Make the lines match "
                          "the image, or select just one line.")
    i = max(range(k), key=lambda j: (len(typed[j]), -j))
    return lines[i], typed[i], i, k


def target_features(ink: np.ndarray) -> dict:
    h, w = ink.shape
    ys, xs = np.nonzero(ink)
    cols = np.bincount(np.minimum(PROFILE_BINS - 1, (xs * PROFILE_BINS) // w), minlength=PROFILE_BINS).astype(np.float64)
    rows = np.bincount(np.minimum(TARGET_ROWS - 1, (ys * TARGET_ROWS) // h), minlength=TARGET_ROWS).astype(np.float64)
    return {"aspect": w / h, "density": len(xs) / (w * h), "cols": cols / max(cols.sum(), 1e-9), "rows": rows / max(rows.sum(), 1e-9)}


# ---------- stage 1 (vectorised over every style) ----------

def _spread(lo: np.ndarray, hi: np.ndarray, a: np.ndarray, b: np.ndarray, mass: np.ndarray, n: int) -> np.ndarray:
    span = (hi - lo)[:, None]
    b0 = (a - lo[:, None]) / span * n
    b1 = np.maximum(b0 + 1e-3, (b - lo[:, None]) / span * n)
    per = mass / (b1 - b0)
    edges = np.arange(n + 1, dtype=np.float32)
    c = np.clip(edges[None, None, :], b0[..., None], b1[..., None])
    return (np.diff(c, axis=2) * per[..., None]).sum(1)


def stage1(cat: Catalogue, feats: dict, text: str, src_h: float = 99, dark: bool = False) -> list[Family]:
    W = W1
    codes = np.array([cat.char_index.get(ch, -1) for ch in text], dtype=np.int64)
    L = len(codes)
    aspect_tol = W["aspectTolPx"] / src_h if src_h < MIN_LINE_H else 0.0
    thicken = max(0.4, 1 - (W["thickenDark"] if dark else W["thickenLight"]) / src_h) if src_h < MIN_LINE_H else 1.0
    density_w = W["density"] * max(W["densityMinW"], min(1.0, (src_h - 8) / 40))
    R, Cb, Y0, Y1 = cat.R, cat.C, cat.Y0, cat.Y1
    S = cat.metrics.shape[0]
    d_all = np.full(S, np.inf)
    safe = np.where(codes < 0, 0, codes)
    pidx = np.where(codes < 0, -1, cat.p_index[safe])
    t_rows = feats["rows"]
    for s0 in range(0, S, 600):
        M = cat.metrics[s0:s0 + 600][:, safe].astype(np.float32)      # (s, L, F)
        n = M.shape[0]
        adv = np.where(codes[None, :] < 0, -1, M[..., 0])
        missing = adv < 0
        step = np.where(missing, 550, adv)
        x = np.cumsum(step, 1) - step
        present = ~missing & (M[..., 5] > 0)
        x0, x1 = x + M[..., 1], x + M[..., 2]
        y0, y1, a = M[..., 3], M[..., 4], M[..., 5]
        inf = np.float32(np.inf)
        minX = np.where(present, x0, inf).min(1)
        maxX = np.where(present, x1, -inf).max(1)
        minY = np.where(present, y0, inf).min(1)
        maxY = np.where(present, y1, -inf).max(1)
        area = np.where(present, a, 0).sum(1)
        w, h = maxX - minX, maxY - minY
        valid = (w > 0) & (h > 0) & np.isfinite(w) & np.isfinite(h)
        if not valid.any():
            continue
        lo, hi = np.where(valid, minX, 0), np.where(valid, maxX, 1)
        hasp = present & (pidx[None, :] >= 0)
        nop = present & (pidx[None, :] < 0)
        P = cat.profiles[s0:s0 + n][:, np.maximum(pidx, 0)].astype(np.float32)   # (s, L, R+C)
        rows = (P[..., :R] * np.where(hasp, a, 0)[..., None]).sum(1)
        rows += _spread(np.full(n, Y0, np.float32), np.full(n, Y1, np.float32), y0, y1, np.where(nop, a * 255, 0), R)
        sw = (x1 - x0) / Cb
        seg_a = np.concatenate([x0 + k * sw for k in range(Cb)] + [x0], axis=1)
        seg_b = np.concatenate([x0 + (k + 1) * sw for k in range(Cb)] + [x1], axis=1)
        seg_m = np.concatenate([np.where(hasp, a * P[..., R + k], 0) for k in range(Cb)] + [np.where(nop, a * 255, 0)], axis=1)
        cols = _spread(lo, hi, seg_a, seg_b, seg_m, PROFILE_BINS)
        rows /= np.maximum(rows.sum(1, keepdims=True), 1e-9)
        cols /= np.maximum(cols.sum(1, keepdims=True), 1e-9)
        p_aspect = np.where(valid, w / np.where(h > 0, h, 1), 1)
        p_density = np.where(valid, area * 100 / np.where(valid, w * h, 1), 1)
        # target rows (top to bottom of its ink box) mapped into each style's em bins
        t = (np.arange(TARGET_ROWS) + 0.5) / TARGET_ROWS
        yy = maxY[:, None] - t[None, :] * (maxY - minY)[:, None]
        with np.errstate(invalid="ignore", divide="ignore"):  # styles without these glyphs are masked by `valid` below
            bins = np.clip(np.nan_to_num(np.floor((yy - Y0) / np.where(Y1 > Y0, Y1 - Y0, 1) * R)), 0, R - 1).astype(np.int64)
        trow = np.zeros((n, R), np.float64)
        np.add.at(trow, (np.repeat(np.arange(n), TARGET_ROWS), np.where(valid[:, None], bins, 0).ravel()),
                  np.tile(t_rows, n))
        d = (W["aspect"] * np.maximum(0, np.abs(np.log(p_aspect / feats["aspect"])) - aspect_tol)
             + density_w * np.abs(np.log(np.maximum(p_density, 1e-9) * W["densityBias"] / (feats["density"] * thicken)))
             + W["cols"] * np.abs(cols - feats["cols"]).sum(1)
             + W["rows"] * np.abs(rows - trow).sum(1)
             + W["missing"] * missing.sum(1) / L)
        d_all[s0:s0 + n] = np.where(valid, d, np.inf)
    order = np.argsort(d_all, kind="stable")
    seen, out = set(), []
    for s in order:
        if not np.isfinite(d_all[s]):
            break
        fi = int(cat.style_family[s])
        if fi not in seen:
            seen.add(fi)
            out.append(cat.families[fi])
    return out


def shortlist_groups(cat: Catalogue, ranked: list[Family], n: int) -> list[Family]:
    out, seen = [], set()
    for fam in ranked:
        if not fam.files:
            continue
        k = cat.group_key(fam)
        if k in seen:
            continue
        seen.add(k)
        members = [m for m in cat.group_of(fam) if m.files] or [fam]
        render = members[:RENDER_PER_GROUP] if len(members) <= SMALL_GROUP else [members[0]]
        if fam not in render and len(members) <= SMALL_GROUP:
            render.append(fam)
        out.extend(render)
        if len(seen) >= n:
            break
    return out


# ---------- stage 2: render and compare ----------

_tls = threading.local()


def _font(path, size: float) -> ImageFont.FreeTypeFont:
    cache = getattr(_tls, "fonts", None)
    if cache is None:
        cache = _tls.fonts = OrderedDict()
    k = (str(path), round(size, 2))
    f = cache.get(k)
    if f is None:
        f = ImageFont.truetype(str(path), size)
        cache[k] = f
        if len(cache) > 1500:
            cache.popitem(last=False)
    return f


def _draw(text: str, path, size: float, dark: bool) -> np.ndarray:
    font = _font(path, size)
    l, t, r, b = font.getbbox(text)
    pad = int(size // 2) + 2
    im = Image.new("L", (max(1, r - min(0, l)) + 2 * pad, max(1, b - min(0, t)) + 2 * pad), 0 if dark else 255)
    ImageDraw.Draw(im).text((pad - min(0, l), pad - min(0, t)), text, font=font, fill=255 if dark else 0)
    return np.asarray(im)


_render_cache: OrderedDict = OrderedDict()
_render_lock = threading.Lock()


def render_candidate(text: str, path, src_h: float = float("inf"), dark: bool = False):
    degrade = src_h < MIN_LINE_H
    dark = degrade and dark
    key = (str(path), text, round(src_h * 2) if degrade else None, dark)
    with _render_lock:
        if key in _render_cache:
            return _render_cache[key]
    try:
        g = _draw(text, path, RENDER_SIZE, False)
        m = g < 128
        box = ink_box(m)
        small = _draw(text, path, RENDER_SIZE * src_h / box[3], dark) if box and degrade else None
    except OSError:  # broken hinting or tables in a font file: skip it
        g, box, small = None, None, None
    if box and degrade:
        k = min(8.0, MIN_LINE_H / src_h)
        up = resize_gray(small, small.shape[1] * k, small.shape[0] * k)
        m, _ = binarize(up)
        box = ink_box(m)
    out = (crop(m, box), box[2] / box[3]) if box else None
    with _render_lock:
        _render_cache[key] = out
        if len(_render_cache) > 6000:
            _render_cache.popitem(last=False)
    return out


def compare(t_field: np.ndarray, t_density: float, t_aspect: float, ink: np.ndarray, aspect: float, W: int, H: int,
            aspect_tol: float = 0.0) -> dict:
    f = sample_field(ink, W, H)
    inter = np.minimum(f, t_field).sum()
    shape = float(2 * inter / max(f.sum() + t_field.sum(), 1e-9))
    asp = float(np.exp(-max(0.0, abs(np.log(aspect / t_aspect)) - aspect_tol) * 2.2))
    dens = float(np.exp(-abs(np.log((f.mean() + 1e-3) / (t_density + 1e-3))) * 1.6))
    return {"score": 0.55 * shape + 0.27 * asp + 0.18 * dens, "shape": shape, "aspect": asp, "density": dens}


def detect(img: Image.Image, text: str, *, top_k: int = 5, deskew: bool = True, cat: Catalogue | None = None) -> dict:
    cat = cat or catalogue()
    text = (text or "").strip()
    if not text:
        raise DetectError("No text to compare. Type the text in the image.")
    t0 = time.perf_counter()
    block = prepare_target(img, deskew)
    line, text, index, of = pick_line(block["lines"], text)
    tgt_aspect = line.aspect
    W = max(16, min(520, round(CMP_H * tgt_aspect)))
    field = sample_field(line.ink, W, CMP_H)
    density = float(field.mean())
    with cat.lock:
        ranked = stage1(cat, target_features(line.ink), text, line.src_h, line.dark)
        shortlist = shortlist_groups(cat, ranked, STAGE2_FAMILIES)
        system = [f for f in cat.families if f.source == "system"]
    t1 = time.perf_counter()
    tol = 1 / line.src_h if line.src_h < MIN_LINE_H else 0.0
    scored = []
    for fam in shortlist + system:
        for w, path in fam.files.items():
            r = render_candidate(text, path, line.src_h, line.dark)
            if not r:
                continue
            scored.append({"fam": fam, "weight": w, **compare(field, density, tgt_aspect, r[0], r[1], W, CMP_H, tol)})
    if not scored:
        raise DetectError("Couldn't render any candidate fonts for this text.")
    scored.sort(key=lambda s: -s["score"])

    def key_of(s):
        f = s["fam"]
        return ("g", cat.group_key(f)) if f.source != "system" else ("s", f.name)

    seen, ranked_out = set(), []
    for s in scored:
        k = key_of(s)
        if k in seen:
            continue
        seen.add(k)
        if k[0] == "g":
            ties = [t for t in scored if key_of(t) == k and t["score"] >= s["score"] - 0.02]
            pick = min(ties, key=lambda t: t["fam"].popularity)
            if pick is not s:
                s = {**pick, "score": s["score"], "shape": s["shape"], "aspect": s["aspect"], "density": s["density"]}
        s["variants"] = [m.name for m in cat.group_of(s["fam"]) if m is not s["fam"]] if k[0] == "g" else []
        s["confidence"] = max(0.0, min(1.0, (s["score"] - 0.75) / 0.22))
        ranked_out.append(s)
    free = [r for r in ranked_out if r["fam"].free]
    for r in ranked_out:
        pool = list(r["fam"].alts)
        pool += [f["fam"].name for f in free if f["fam"].cat == r["fam"].cat]
        pool += [f["fam"].name for f in free]
        r["alternatives"] = [n for n in dict.fromkeys(pool) if n != r["fam"].name][:3]
    matches = [{
        **r["fam"].info(), "weight": r["weight"], "style": style_name(r["weight"]),
        "score": round(r["score"], 4), "confidence": round(r["confidence"], 4),
        "shape": round(r["shape"], 4), "css": r["fam"].css(r["weight"]),
        "free_alternatives": r["alternatives"], "variants": r["variants"],
    } for r in ranked_out[:max(1, min(top_k, 20))]]
    return {
        "text": text, "matches": matches, "angle": round(block["angle"], 2),
        "line": {"index": index, "of": of, "text": text},
        "processing_ms": round((time.perf_counter() - t0) * 1000),
        "timings": {"stage1": round((t1 - t0) * 1000), "stage2": round((time.perf_counter() - t1) * 1000)},
        "compared": len(scored), "model_version": MODEL_VERSION,
    }


WEIGHT_NAMES = {100: "Thin", 200: "ExtraLight", 300: "Light", 400: "Regular", 500: "Medium", 600: "SemiBold",
                700: "Bold", 800: "ExtraBold", 900: "Black"}


def style_name(w: int) -> str:
    return WEIGHT_NAMES.get(w, str(w))


def specimen_png(family: Family, weight: int, text: str, size: int = 48, dark: bool = False) -> bytes:
    """Rendered preview for fonts browsers can't load from a public CDN."""
    path = family.files.get(weight) or next(iter(family.files.values()))
    g = _draw(text[:120], path, size, dark)
    im = Image.fromarray(g)
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True)
    return buf.getvalue()
