"""Font creator: turns a text sample into an installable font.

1. The sample is straightened, split into lines and each line into letters (connected
   components, checked against where a reference font would put each letter).
2. Letters found in the sample are traced into outlines as they are.
3. Letters that aren't in the sample are taken from the closest open-licence font and reshaped
   to the sample's measured style: width, slant, x-height and stroke weight.
4. Any letter can be replaced by a drawing.

All glyph artwork lives as bitmaps in a shared "design space" (PPU pixels per font unit, 1000
units per em, cap height 700) and is traced to TrueType outlines when the font is built.
"""
from __future__ import annotations

import io
import math
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import cv2
import numpy as np
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

from .matcher import binarize, estimate_skew, ink_box, resize_gray, rotate, split_lines, to_gray

UPM = 1000
CAP = 700                   # cap height of every created font, in units
PPU = 0.4                   # design-space pixels per unit (em = 400 px)
ASC, DESC = 1000, 250       # drawing area: ascender and descender, in units
CHARSET = [chr(c) for c in range(33, 127)]
DESCENDERS = set("gjpqy,;_")
X_CHARS = set("acemnorsuvwxz")
CAPS = set("ABCDEFGHIJKLMNOPRSTUVWXYZ")          # Q left out: its tail sits below the baseline
FLOATING = set("'\"`^~*-=+:;°")                   # not resting on the baseline
OPEN_LICENCES = {"ofl", "ofl-1.1", "apache 2.0", "apache-2.0", "mit", "cc0-1.0", "unlicense", "ufl"}


class FontGenError(ValueError):
    pass


# ---------------------------------------------------------------- glyph bitmaps

@dataclass
class Glyph:
    """Ink bitmap in design space. Row 0 is `top` units above the baseline; column 0 is the ink's left edge."""
    mask: np.ndarray                       # uint8 0/1, rows top->bottom
    top: float                             # units above baseline of row 0
    lsb: float = 50.0                      # left side bearing, units
    rsb: float = 50.0                      # right side bearing, units

    @property
    def width(self) -> float:
        return self.mask.shape[1] / PPU

    @property
    def advance(self) -> int:
        return max(1, round(self.lsb + self.width + self.rsb))

    def to_png(self) -> bytes:
        buf = io.BytesIO()
        Image.fromarray((self.mask * 255).astype(np.uint8)).save(buf, "PNG", optimize=True)
        return buf.getvalue()

    def meta(self) -> dict:
        return {"top": round(self.top, 2), "lsb": round(self.lsb, 2), "rsb": round(self.rsb, 2)}

    @classmethod
    def from_png(cls, data: bytes, meta: dict) -> Glyph:
        m = (np.asarray(Image.open(io.BytesIO(data)).convert("L")) > 127).astype(np.uint8)
        return cls(m, meta["top"], meta.get("lsb", 50), meta.get("rsb", 50))


def _crop_ink(mask: np.ndarray, top_units: float) -> Glyph | None:
    ys, xs = np.nonzero(mask)
    if len(ys) == 0:
        return None
    y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    return Glyph(mask[y0:y1, x0:x1].copy(), top_units - y0 / PPU)


def _rescale(mask: np.ndarray, k: float) -> np.ndarray:
    """Resizes a 0/1 mask by k with smooth edges (blur + threshold) so traced outlines aren't jagged."""
    h, w = mask.shape
    nw, nh = max(1, round(w * k)), max(1, round(h * k))
    f = cv2.resize(mask.astype(np.float32), (nw, nh), interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_LINEAR)
    f = cv2.GaussianBlur(f, (0, 0), 0.7)
    return (f > 0.5).astype(np.uint8)


# ---------------------------------------------------------------- reference font

@dataclass
class Reference:
    path: Path
    upm: int
    cap: float
    xh: float
    font: ImageFont.FreeTypeFont
    px: float                              # font size in design-space px
    space: float                           # space advance, units

    @classmethod
    def load(cls, path: Path) -> Reference:
        tt = TTFont(str(path), lazy=True)
        upm = tt["head"].unitsPerEm
        gs, cmap = tt.getGlyphSet(), tt.getBestCmap()

        def height(ch: str) -> float:
            name = cmap.get(ord(ch))
            if not name:
                return 0.0
            bp = BoundsPen(gs)
            gs[name].draw(bp)
            return bp.bounds[3] if bp.bounds else 0.0
        os2 = tt["OS/2"] if "OS/2" in tt else None
        cap = getattr(os2, "sCapHeight", 0) or height("H") or upm * 0.7
        xh = getattr(os2, "sxHeight", 0) or height("x") or cap * 0.7
        space_name = cmap.get(32)
        space = tt["hmtx"][space_name][0] if space_name else upm * 0.25
        k = CAP / cap                       # reference units -> our units
        px = upm * k * PPU
        return cls(path, upm, cap * k, xh * k, ImageFont.truetype(str(path), size=px), px, space * k)

    def glyph(self, ch: str) -> Glyph | None:
        cache = self.__dict__.setdefault("_cache", {})
        if ch not in cache:
            cache[ch] = self._glyph(ch)
        g = cache[ch]
        return Glyph(g.mask, g.top, g.lsb, g.rsb) if g else None

    def _glyph(self, ch: str) -> Glyph | None:
        f = self.font
        try:
            x0, y0, x1, y1 = f.getbbox(ch, anchor="ls")     # relative to the pen on the baseline
            adv = f.getlength(ch) / PPU
        except OSError:
            return None
        if x1 <= x0 or y1 <= y0:
            return None
        pad = 2
        im = Image.new("L", (x1 - x0 + 2 * pad, y1 - y0 + 2 * pad), 0)
        ImageDraw.Draw(im).text((pad - x0, pad - y0), ch, font=f, fill=255, anchor="ls")
        m = (np.asarray(im) > 127).astype(np.uint8)
        g = _crop_ink(m, (pad - y0) / PPU)
        if g is None:
            return None
        xs = np.nonzero(m.any(0))[0]
        g.lsb = (xs[0] - pad + x0) / PPU
        g.rsb = adv - g.lsb - g.width
        return g


def eligible_base(family) -> bool:  # noqa: ANN001
    return bool(family and family.files and family.source in ("google", "fontsource")
                and family.licence.lower() in OPEN_LICENCES)


# ---------------------------------------------------------------- sample analysis

@dataclass
class Sample:
    glyphs: dict[str, Glyph] = field(default_factory=dict)
    cap: float | None = None               # measured cap height (always CAP when caps were present)
    xh: float | None = None                # measured x-height, units
    gaps: list[float] = field(default_factory=list)   # observed gaps between neighbouring letters, units
    pairs: list[tuple[str, str]] = field(default_factory=list)
    angle: float = 0.0


def _line_image(g: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray:
    """Binarised line at a resolution good enough to trace (lines are upscaled to ~180 px)."""
    x, y, w, h = box
    pad = max(2, h // 6)
    x0, y0, x1, y1 = max(0, x - pad), max(0, y - pad), min(g.shape[1], x + w + pad), min(g.shape[0], y + h + pad)
    sub = g[y0:y1, x0:x1]
    k = min(6.0, 180 / h) if h < 180 else 1.0
    if k > 1:
        sub = resize_gray(sub, sub.shape[1] * k, sub.shape[0] * k)
    m, _ = binarize(sub)
    b = ink_box(m)
    return m[b[1]:b[1] + b[3], b[0]:b[0] + b[2]].astype(np.uint8) if b else m.astype(np.uint8)


def _predicted_spans(ref: Reference, text: str) -> list[tuple[float, float]]:
    """Ink x-span of every character of `text` when set in the reference font (font px)."""
    f = ref.font
    spans = []
    for i, ch in enumerate(text):
        x = f.getlength(text[:i])
        bb = f.getbbox(ch)
        spans.append((x + bb[0], x + bb[2]) if bb[2] > bb[0] else (x, x))
    return spans


def segment_line(m: np.ndarray, text: str, ref: Reference) -> list[tuple[str, np.ndarray, int, int]]:
    """Splits a line into (char, mask, left, top) pieces in line pixels. Spaces are skipped."""
    chars = [(i, c) for i, c in enumerate(text) if not c.isspace()]
    if not chars:
        return []
    spans = _predicted_spans(ref, text)
    p0 = min(spans[i][0] for i, _ in chars)
    p1 = max(spans[i][1] for i, _ in chars)
    W = m.shape[1]
    k = W / max(p1 - p0, 1e-6)
    centers = [((spans[i][0] + spans[i][1]) / 2 - p0) * k for i, _ in chars]
    bounds = [((spans[chars[j][0]][1] + spans[chars[j + 1][0]][0]) / 2 - p0) * k for j in range(len(chars) - 1)]
    avg_w = W / len(chars)

    n, lab, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    comps = [j for j in range(1, n) if stats[j, cv2.CC_STAT_AREA] >= 2]
    # group components that stack vertically (i, j, !, ?, :, ;, =, %) into one piece
    groups: list[dict] = []
    for j in sorted(comps, key=lambda j: stats[j, cv2.CC_STAT_LEFT]):
        x0, w = stats[j, cv2.CC_STAT_LEFT], stats[j, cv2.CC_STAT_WIDTH]
        for gr in groups:
            ov = min(gr["x1"], x0 + w) - max(gr["x0"], x0)
            if ov > 0.6 * min(w, gr["x1"] - gr["x0"]):
                gr["ids"].append(j)
                gr["x0"], gr["x1"] = min(gr["x0"], x0), max(gr["x1"], x0 + w)
                break
        else:
            groups.append({"ids": [j], "x0": x0, "x1": x0 + w})

    owner = np.full(m.shape, -1, np.int32)   # which char index owns each ink pixel
    for gr in groups:
        inside = [ci for ci, c in enumerate(centers) if gr["x0"] - 0.5 <= c <= gr["x1"] + 0.5]
        gm = np.isin(lab, gr["ids"])
        if len(inside) <= 1:
            ci = inside[0] if inside else min(range(len(centers)), key=lambda q: abs(centers[q] - (gr["x0"] + gr["x1"]) / 2))
            owner[gm] = ci
            continue
        # touching letters: cut at the emptiest column near each predicted boundary
        cuts = []
        cols = gm.sum(0)
        for a, b in zip(inside, inside[1:]):
            guess = bounds[a]
            lo, hi = int(max(gr["x0"], guess - avg_w * 0.35)), int(min(gr["x1"] - 1, guess + avg_w * 0.35))
            if hi <= lo:
                cuts.append(int(guess))
                continue
            seg = cols[lo:hi + 1].astype(float) + np.abs(np.arange(lo, hi + 1) - guess) * 0.05
            cuts.append(lo + int(np.argmin(seg)))
        edges = [0, *cuts, W]
        for q, ci in enumerate(inside):
            sl = np.zeros_like(gm)
            sl[:, edges[q]:edges[q + 1]] = True
            owner[gm & sl] = ci
    out = []
    for ci, (_, c) in enumerate(chars):
        cm = (owner == ci)
        ys, xs = np.nonzero(cm)
        if len(ys) == 0:
            continue
        y0, x0 = ys.min(), xs.min()
        out.append((c, cm[y0:ys.max() + 1, x0:xs.max() + 1].astype(np.uint8), int(x0), int(y0)))
    return out


def analyse_sample(img: Image.Image, text: str, ref: Reference) -> Sample:
    lines_text = [s.strip() for s in text.splitlines() if s.strip()]
    if not lines_text:
        raise FontGenError("Type the text that's in the sample.")
    g = to_gray(img)
    if g.shape[0] < 60:
        k0 = min(4.0, 60 / g.shape[0])
        g = resize_gray(g, g.shape[1] * k0, g.shape[0] * k0)
    angle = estimate_skew(g)
    if abs(angle) >= 0.5:
        g = rotate(g, -angle)
    m, _ = binarize(g)
    box = ink_box(m)
    if not box:
        raise FontGenError("No text found in the sample.")
    boxes = split_lines(m, box)
    if len(boxes) != len(lines_text):
        raise FontGenError(f"The sample has {len(boxes)} line(s) of text but you typed {len(lines_text)}. "
                           "Put each line of the image on its own line.")
    sample = Sample(angle=angle)
    found: dict[str, list[Glyph]] = {}
    for b, t in zip(boxes, lines_text):
        lm = _line_image(g, b)
        pieces = segment_line(lm, t, ref)
        if not pieces:
            continue
        bottoms = [y + p.shape[0] for c, p, _, y in pieces if c not in DESCENDERS and c not in FLOATING and c != "Q"]
        baseline = float(np.median(bottoms)) if bottoms else float(lm.shape[0])
        caps = [baseline - y for c, p, _, y in pieces if c in CAPS or c.isdigit()]
        xs = [baseline - y for c, p, _, y in pieces if c in X_CHARS]
        if caps:
            upp = CAP / float(np.median(caps))
            if xs:
                sample.xh = float(np.median(xs)) * upp
            sample.cap = CAP
        elif xs:
            upp = ref.xh / float(np.median(xs))
            sample.xh = ref.xh
        else:
            upp = (ref.cap * 1.0) / max(1.0, baseline - min(y for _, _, _, y in pieces))
        k = upp * PPU                      # line px -> design px
        prev = None
        for c, p, x, y in pieces:
            gl = _crop_ink(_rescale(p, k), (baseline - y) * upp)
            if gl is None:
                continue
            found.setdefault(c, []).append(gl)
            if prev is not None:
                pc, px1 = prev
                gap = (x - px1) * upp
                if -50 < gap < 400:
                    sample.gaps.append(gap)
                    sample.pairs.append((pc, c))
            prev = (c, x + p.shape[1])
    for c, gls in found.items():
        gls.sort(key=lambda q: int(q.mask.sum()))
        sample.glyphs[c] = gls[len(gls) // 2]  # the median-sized copy
    if not sample.glyphs:
        raise FontGenError("Couldn't find any letters in the sample. Crop closer to the text.")
    return sample


# ---------------------------------------------------------------- style measurement

def stroke_width(glyphs: list[Glyph]) -> float | None:
    """Median stroke thickness in units: twice the distance-transform value along stroke centres."""
    vals = []
    for g in glyphs:
        m = np.pad(g.mask, 2)
        dt = cv2.distanceTransform(m, cv2.DIST_L2, 5)
        ridge = (dt >= cv2.dilate(dt, np.ones((3, 3), np.uint8)) - 1e-6) & (dt > 1)
        vals.extend(dt[ridge].tolist())
    return 2 * float(np.median(vals)) / PPU if len(vals) > 20 else None


def _shear(g: Glyph, angle_deg: float) -> Glyph:
    """Slants a glyph: x' = x + tan(a) * y (positive leans right, like italics)."""
    if abs(angle_deg) < 0.2:
        return g
    t = math.tan(math.radians(angle_deg))
    h, w = g.mask.shape
    top_px = g.top * PPU                   # the baseline is at row top_px; it doesn't move
    shift = t * (top_px - np.array([0.0, h]))
    x_min = float(shift.min())
    nw = int(math.ceil(w + shift.max() - x_min)) + 2
    M = np.float32([[1, -t, t * top_px - x_min], [0, 1, 0]])
    out = (cv2.warpAffine(g.mask.astype(np.float32), M, (nw, h), flags=cv2.INTER_LINEAR) > 0.5).astype(np.uint8)
    xs = np.nonzero(out.any(0))[0]
    ng = _crop_ink(out, g.top)
    if ng is None or not len(xs):
        return g
    ng.lsb = g.lsb + (xs[0] + x_min) / PPU
    ng.rsb = g.advance - ng.lsb - ng.width if g.advance > ng.lsb + ng.width else g.rsb
    return ng


def best_slant(glyphs: list[Glyph]) -> float:
    """The shear that makes vertical strokes most vertical (sharpest column histogram)."""
    if not glyphs:
        return 0.0
    best, score = 0.0, -1.0
    for a in np.arange(-24, 24.5, 1.5):
        s = 0.0
        for g in glyphs:
            cols = _shear(g, -a).mask.sum(0).astype(float)
            tot = cols.sum()
            if tot:
                s += float((cols ** 2).sum() / tot ** 2)
        if s > score:
            best, score = float(a), s
    return best


def _scale_x(g: Glyph, r: float) -> Glyph:
    if abs(r - 1) < 0.01:
        return g
    h, w = g.mask.shape
    m = cv2.resize(g.mask.astype(np.float32), (max(1, round(w * r)), h), interpolation=cv2.INTER_LINEAR) > 0.5
    return Glyph(m.astype(np.uint8), g.top, g.lsb * r, g.rsb * r)


def _remap_x_height(g: Glyph, xh_from: float, xh_to: float, asc: float) -> Glyph:
    """Moves the x-height of a lowercase glyph while keeping the baseline and ascender height."""
    if abs(xh_to - xh_from) < 2:
        return g
    h, w = g.mask.shape
    asc = max(asc, xh_from + 50, xh_to + 50)

    def fwd(y: float) -> float:            # old units -> new units
        if y <= 0:
            return y
        if y <= xh_from:
            return y * xh_to / xh_from
        return xh_to + (y - xh_from) * (asc - xh_to) / (asc - xh_from)
    top_new = fwd(g.top)
    bottom = g.top - h / PPU
    new_h = max(1, round((top_new - bottom) * PPU))
    ys_new = top_new - (np.arange(new_h) + 0.5) / PPU   # units of each new row
    # inverse map: new y -> old y
    old = np.where(ys_new <= 0, ys_new,
                   np.where(ys_new <= xh_to, ys_new * xh_from / xh_to,
                            xh_from + (ys_new - xh_to) * (asc - xh_from) / (asc - xh_to)))
    rows = (g.top - old) * PPU - 0.5
    map_y = np.repeat(rows[:, None], w, 1).astype(np.float32)
    map_x = np.repeat(np.arange(w, dtype=np.float32)[None, :], new_h, 0)
    out = cv2.remap(g.mask.astype(np.float32), map_x, map_y, cv2.INTER_LINEAR) > 0.5
    return Glyph(out.astype(np.uint8), top_new, g.lsb, g.rsb)


def _embolden(g: Glyph, delta_px: float) -> Glyph:
    """Grows (delta > 0) or thins (delta < 0) strokes by an exact distance, using distance transforms."""
    if abs(delta_px) < 0.35:
        return g
    pad = int(math.ceil(abs(delta_px))) + 2
    m = np.pad(g.mask, pad)
    if delta_px > 0:
        out = cv2.distanceTransform(1 - m, cv2.DIST_L2, 5) <= delta_px
    else:
        out = cv2.distanceTransform(m, cv2.DIST_L2, 5) > -delta_px
    ng = _crop_ink(out.astype(np.uint8), g.top + pad / PPU)
    if ng is None:
        return g
    d = delta_px / PPU
    ng.lsb, ng.rsb = g.lsb - d, g.rsb - d
    return ng


@dataclass
class Style:
    width: float = 1.0          # horizontal scale applied to reference letters
    slant: float = 0.0          # degrees, positive leans right
    x_height: float = 0.0       # units (0: keep the reference's)
    stroke: float = 0.0         # units (0: keep the reference's)
    spacing: float = 0.0        # extra space on each side of every letter, units

    def as_dict(self) -> dict:
        return {k: round(v, 3) for k, v in self.__dict__.items()}


def measure_style(sample: Sample, ref: Reference) -> Style:
    common = [c for c in sample.glyphs if c.isalnum()]
    ref_g = {c: ref.glyph(c) for c in common}
    ref_g = {c: g for c, g in ref_g.items() if g is not None}
    st = Style()
    ratios = [sample.glyphs[c].width / ref_g[c].width for c in ref_g if ref_g[c].width > 120]
    s_stroke = stroke_width([sample.glyphs[c] for c in common]) or None
    r_stroke = stroke_width(list(ref_g.values())) or None
    if ratios:
        # a heavier stroke widens letters too: take that out before reading the width ratio
        grow = (s_stroke - r_stroke) if s_stroke and r_stroke else 0.0
        adj = [(sample.glyphs[c].width - grow) / ref_g[c].width for c in ref_g if ref_g[c].width > 120]
        st.width = float(np.clip(np.median(adj), 0.6, 1.6))
    st.slant = float(np.clip(best_slant([sample.glyphs[c] for c in common][:12])
                             - best_slant(list(ref_g.values())[:12]), -20, 20))
    if sample.xh:
        st.x_height = float(np.clip(sample.xh, 300, 650))
    st.stroke = float(s_stroke) if s_stroke else 0.0
    # spacing: compare the gaps in the sample with what the reference sidebearings would give
    diffs = []
    for (a, b), gap in zip(sample.pairs, sample.gaps):
        ga, gb = ref.glyph(a), ref.glyph(b)
        if ga and gb:
            diffs.append(gap - (ga.rsb + gb.lsb) * st.width)
    if diffs:
        st.spacing = float(np.clip(np.median(diffs) / 2, -25, 120))
    return st


def styled_reference(ref: Reference, ch: str, st: Style) -> Glyph | None:
    g = ref.glyph(ch)
    if g is None:
        return None
    g = _scale_x(g, st.width)
    if st.x_height and ch.islower():
        g = _remap_x_height(g, ref.xh, st.x_height, max(ref.cap * 1.05, g.top))
    g = _shear(g, st.slant)
    return g


def _perimeter_px(m: np.ndarray) -> float:
    cs, _ = cv2.findContours(np.pad(m, 1), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    return float(sum(cv2.arcLength(c, True) for c in cs))


def stroke_delta(sample: dict[str, Glyph], styled: dict[str, Glyph | None]) -> float:
    """Design px to grow (or, negative, shrink) reference strokes so their ink matches the sample's.

    Growing a shape by d adds about perimeter * d of ink, so d = (sample ink - reference ink) / perimeter,
    pooled over the letters both have. The letters are first scaled to the same height."""
    num = den = 0.0
    for c, sg in sample.items():
        rg = styled.get(c)
        if rg is None or not c.isalnum() or rg.mask.shape[0] < 20:
            continue
        k = rg.mask.shape[0] / max(1, sg.mask.shape[0])
        num += float(sg.mask.sum()) * k * k - float(rg.mask.sum())
        den += _perimeter_px(rg.mask)
    if den <= 0:
        return 0.0
    return float(np.clip(num / den, -0.12 * CAP * PPU, 0.12 * CAP * PPU))


def match_stroke(glyphs: dict[str, Glyph], delta_px: float) -> dict[str, Glyph]:
    """Grows or thins all reference-derived glyphs together so their weight matches the sample's."""
    if not glyphs or abs(delta_px) < 0.35:
        return glyphs
    return {c: _embolden(g, delta_px) for c, g in glyphs.items()}


def _main_shape(sg: Glyph, rg: Glyph | None) -> Glyph:
    """Drops stray bits that segmentation gave a letter (script joins, a neighbour's serif) when the
    reference letter is a single shape: keeps the largest piece and whatever overlaps it horizontally."""
    if rg is None:
        return sg
    n_ref = cv2.connectedComponents(rg.mask, connectivity=8)[0] - 1
    n, lab, st, _ = cv2.connectedComponentsWithStats(sg.mask, connectivity=8)
    if n - 1 <= n_ref:
        return sg
    big = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
    bx0, bx1 = st[big, cv2.CC_STAT_LEFT], st[big, cv2.CC_STAT_LEFT] + st[big, cv2.CC_STAT_WIDTH]
    keep = [big]
    for j in range(1, n):
        if j == big:
            continue
        x0, x1 = st[j, cv2.CC_STAT_LEFT], st[j, cv2.CC_STAT_LEFT] + st[j, cv2.CC_STAT_WIDTH]
        if len(keep) < n_ref and min(x1, bx1) - max(x0, bx0) > 0.5 * (x1 - x0):
            keep.append(j)
    m = np.isin(lab, keep).astype(np.uint8)
    g = _crop_ink(m, sg.top)
    return g if g is not None else sg


# ---------------------------------------------------------------- tracing and building

def _trace(g: Glyph, x_off: float) -> list[list[tuple[float, float]]]:
    """Bitmap -> closed polygons in font units, outer contours clockwise and holes counter-clockwise."""
    m = np.pad(g.mask, 1)
    contours, hier = cv2.findContours(m, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    out = []
    if hier is None:
        return out
    for c, h in zip(contours, hier[0]):
        if len(c) < 4 or cv2.contourArea(c) < 6:
            continue
        poly = cv2.approxPolyDP(c.astype(np.float32), 0.9, True)[:, 0, :]
        if len(poly) < 3:
            continue
        pts = [((x - 1 + 0.5) / PPU + x_off, g.top - (y - 1 + 0.5) / PPU) for x, y in poly]
        area = sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1])) / 2
        is_hole = h[3] != -1
        if (area > 0) != is_hole:          # outer: clockwise (negative area, y up)
            pts.reverse()
        out.append(pts)
    return out


def _draw_contour(pen: TTGlyphPen, pts: list[tuple[float, float]]) -> None:
    """Polygon -> smooth quadratic outline: sharp turns stay corners, gentle ones become curves."""
    n = len(pts)
    on = []
    for i in range(n):
        ax, ay = pts[i - 1]
        bx, by = pts[i]
        cx, cy = pts[(i + 1) % n]
        v1, v2 = (bx - ax, by - ay), (cx - bx, cy - by)
        l1, l2 = math.hypot(*v1), math.hypot(*v2)
        if l1 < 1e-6 or l2 < 1e-6:
            on.append(True)
            continue
        cosang = (v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2)
        turn = math.degrees(math.acos(max(-1.0, min(1.0, cosang))))
        on.append(turn > 42 or min(l1, l2) > 45)
    r = [(round(x), round(y)) for x, y in pts]
    if not any(on):
        pen.qCurveTo(*r, None)
        pen.closePath()
        return
    s = on.index(True)
    r, on = r[s:] + r[:s], on[s:] + on[:s]
    pen.moveTo(r[0])
    offs: list = []
    for i in range(1, n + 1):
        p, is_on = r[i % n], on[i % n]
        if is_on:
            if offs:
                pen.qCurveTo(*offs, p)
            elif i < n:
                pen.lineTo(p)
            offs = []
        else:
            offs.append(p)
    pen.closePath()


def _ps_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9-]", "", name.replace(" ", "")) [:60] or "FontLensFont"


def build_font(name: str, glyphs: dict[str, Glyph], *, space: float, style: Style, base_name: str,
               base_licence: str) -> tuple[bytes, bytes]:
    """Returns (ttf, woff2) bytes."""
    order = [".notdef", "space"]
    cmap = {32: "space"}
    pen_glyphs, metrics = {}, {}
    p = TTGlyphPen(None)
    for path in ([(50, 0), (50, 700), (450, 700), (450, 0)], [(100, 50), (400, 50), (400, 650), (100, 650)]):
        p.moveTo(path[0])
        for q in (path[1:] if path[0] == (50, 0) else path[1:]):
            p.lineTo(q)
        p.closePath()
    pen_glyphs[".notdef"] = p.glyph()
    metrics[".notdef"] = (500, 50)
    pen_glyphs["space"] = TTGlyphPen(None).glyph()
    metrics["space"] = (max(100, round(space)), 0)
    ys = []
    for ch in CHARSET:
        g = glyphs.get(ch)
        if g is None:
            continue
        gname = f"uni{ord(ch):04X}"
        pen = TTGlyphPen(None)
        lsb = g.lsb + style.spacing
        contours = _trace(g, lsb)
        for c in contours:
            _draw_contour(pen, c)
        glyph = pen.glyph()
        order.append(gname)
        cmap[ord(ch)] = gname
        pen_glyphs[gname] = glyph
        adv = max(1, round(lsb + g.width + g.rsb + style.spacing))
        metrics[gname] = (adv, round(lsb))
        ys += [g.top, g.top - g.mask.shape[0] / PPU]
    asc = int(max(ys + [900])) + 20
    desc = int(-min(ys + [-200])) + 20
    xh = int(style.x_height or 0) or None
    fb = FontBuilder(UPM, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap(cmap)
    fb.setupGlyf(pen_glyphs)
    glyf = fb.font["glyf"]
    hm = {}
    for gname, (adv, _) in metrics.items():
        gl = glyf[gname]
        gl.recalcBounds(glyf)
        hm[gname] = (adv, getattr(gl, "xMin", 0) if gl.numberOfContours else 0)
    fb.setupHorizontalMetrics(hm)
    fb.setupHorizontalHeader(ascent=asc, descent=-desc)
    licence = "SIL Open Font License, Version 1.1" if base_licence.lower().startswith("ofl") else base_licence
    family = name.strip()[:60] or "My Font"
    fb.setupNameTable({
        "familyName": family, "styleName": "Regular", "uniqueFontIdentifier": f"FontLens: {family}: {date.today().isoformat()}",
        "fullName": family, "psName": _ps_name(family) + "-Regular", "version": "Version 1.000",
        "copyright": f"Created with FontLens. Letters not in the original sample are derived from {base_name}.",
        "description": f"Made from a text sample with FontLens. Reference font for missing letters: {base_name} ({base_licence}).",
        "licenseDescription": f"{licence}. Contains glyphs derived from {base_name}, used under its {base_licence} licence.",
        "licenseInfoURL": "https://openfontlicense.org" if "OFL" in licence or "Open Font" in licence else "",
    })
    weight = int(np.clip(round((style.stroke / CAP) * 4000 / 100) * 100 if style.stroke else 400, 100, 900))
    fb.setupOS2(sTypoAscender=asc, sTypoDescender=-desc, sTypoLineGap=0, usWinAscent=asc, usWinDescent=desc,
                sxHeight=xh or 500, sCapHeight=CAP, usWeightClass=weight, achVendID="FLNS",
                fsSelection=0x1 if abs(style.slant) > 6 else 0x40, fsType=0)
    fb.setupPost(italicAngle=-round(style.slant, 1) if abs(style.slant) > 0.5 else 0)
    fb.font["head"].macStyle = 0x2 if abs(style.slant) > 6 else 0
    buf = io.BytesIO()
    fb.save(buf)
    ttf = buf.getvalue()
    font = TTFont(io.BytesIO(ttf))
    font.flavor = "woff2"
    wb = io.BytesIO()
    font.save(wb)
    return ttf, wb.getvalue()


# ---------------------------------------------------------------- drawings

def glyph_from_drawing(png: bytes, default_bearing: float) -> Glyph | None:
    """A drawing from the editor canvas: 400 x 500 px, 1 px = 2.5 units, top row = 1000 units above baseline."""
    im = Image.open(io.BytesIO(png)).convert("RGBA")
    a = np.asarray(im).astype(np.float32)
    ink = (a[..., 3] > 40) & (a[..., :3].mean(-1) < 160)
    k = PPU * 1000 / im.width              # canvas px -> design px (the canvas is 1000 units wide)
    m = _rescale(ink.astype(np.uint8), k)
    g = _crop_ink(m, ASC)
    if g is None:
        return None
    g.lsb = g.rsb = default_bearing
    return g


# ---------------------------------------------------------------- the whole letter set

def assemble(ref: Reference, style: Style, sample: dict[str, Glyph], drawn: dict[str, Glyph],
             use_sample: set[str] | None = None, extra_weight: float = 0.0) -> tuple[dict[str, Glyph], dict[str, str]]:
    """Every character: a drawing if there is one, else the sample's letter, else the reshaped reference letter."""
    use_sample = set(sample) if use_sample is None else use_sample
    styled = {c: styled_reference(ref, c, style) for c in CHARSET}
    clean = {c: _main_shape(g, styled.get(c)) for c, g in sample.items()}
    delta = stroke_delta(clean, styled)
    gen = match_stroke({c: g for c, g in styled.items() if g is not None and c not in drawn
                        and c not in use_sample}, delta)
    out: dict[str, Glyph] = {}
    source: dict[str, str] = {}
    for c in CHARSET:
        if c in drawn:
            out[c], source[c] = drawn[c], "drawn"
        elif c in use_sample and c in clean:
            g, r = clean[c], styled.get(c)
            out[c] = Glyph(g.mask, g.top, r.lsb if r else 50.0, r.rsb if r else 50.0)
            source[c] = "sample"
        elif c in gen:
            out[c], source[c] = gen[c], "generated"
    if abs(extra_weight) >= 1:  # the user's bolder / lighter setting: every letter except drawings
        d = extra_weight / 2 * PPU
        out = {c: (g if source[c] == "drawn" else _embolden(g, d)) for c, g in out.items()}
    return out, source
