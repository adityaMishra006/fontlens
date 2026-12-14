"""Measures a font file into the dataset's glyph-metric format (same layout as
tools/build-dataset.mjs), so admins can add fonts without rebuilding anything (FR-AD-3)."""
from __future__ import annotations

import io

import numpy as np
from fontTools.pens.boundsPen import BoundsPen
from fontTools.ttLib import TTFont
from PIL import ImageFont

from .catalogue import Catalogue

STEP = 8  # font units per raster pixel at a 1000-unit em, as in the Node builder


def measure(data: bytes, cat: Catalogue) -> tuple[np.ndarray, np.ndarray, dict]:
    tt = TTFont(io.BytesIO(data), lazy=True)
    upem = tt["head"].unitsPerEm
    k = 1000 / upem
    cmap = tt.getBestCmap() or {}
    gs = tt.getGlyphSet()
    hmtx = tt["hmtx"]
    names = tt["name"]
    pil = ImageFont.truetype(io.BytesIO(data), size=1000 / STEP)
    R, C, F = cat.R, cat.C, cat.F
    metrics = np.zeros((len(cat.chars), F), dtype="<i2")
    profiles = np.zeros((len(cat.pchars), R + C), dtype=np.uint8)
    present = 0
    for i, ch in enumerate(cat.chars):
        g = cmap.get(ord(ch))
        if not g:
            metrics[i, 0] = -1
            continue
        present += 1
        metrics[i, 0] = round(hmtx[g][0] * k)
        bp = BoundsPen(gs)
        gs[g].draw(bp)
        if not bp.bounds:
            continue
        x1, y1, x2, y2 = (v * k for v in bp.bounds)
        mask, (ox, oy) = pil.getmask2(ch, mode="L", anchor="ls")
        bmp = np.asarray(mask, dtype=np.float64).reshape(mask.size[1], mask.size[0]) / 255 if mask.size[0] else np.zeros((0, 0))
        area = bmp.sum() * STEP * STEP
        metrics[i, 1:5] = [round(x1), round(x2), round(y1), round(y2)]
        metrics[i, 5] = min(32767, round(area / 100))
        pi = cat.pchars.find(ch)
        if pi >= 0 and area > 0:
            ys = -(np.arange(bmp.shape[0]) + oy + 0.5) * STEP           # em units, y up
            rbin = np.clip(((ys - cat.Y0) / (cat.Y1 - cat.Y0) * R).astype(int), 0, R - 1)
            rows = np.bincount(rbin, weights=bmp.sum(1), minlength=R)
            xs = (np.arange(bmp.shape[1]) + ox + 0.5) * STEP
            cbin = np.clip(((xs - x1) / max(x2 - x1, 1) * C).astype(int), 0, C - 1)
            cols = np.bincount(cbin, weights=bmp.sum(0), minlength=C)
            profiles[pi, :R] = np.round(rows / max(rows.sum(), 1e-9) * 255)
            profiles[pi, R:] = np.round(cols / max(cols.sum(), 1e-9) * 255)
    if present < 52:
        raise ValueError("This font is missing most Latin letters, so it can't be matched.")
    os2 = tt["OS/2"] if "OS/2" in tt else None
    info = {"family": names.getBestFamilyName() or "", "subfamily": names.getBestSubFamilyName() or "",
            "weight": int(os2.usWeightClass) if os2 else 400}
    return metrics, profiles, info
