"""Downloads extra font datasets beyond Google Fonts for the FontLens index.

Sources
  Fontsource (https://fontsource.org): open-licence families that are not on Google Fonts
      ("type": "other"). Latin TTFs come from the jsDelivr CDN, which browsers can also load.
  Font Squirrel (https://www.fontsquirrel.com): families licensed for free commercial use.
      Each family's ZIP is downloaded, its regular and bold files kept and subset to Latin-1.
      These files are used only on the FontLens server for matching; browsers get rendered
      images, never the font files.

Writes tools/.cache/extra/manifest.json plus font files, which build-dataset.mjs measures.

    python fetch_datasets.py [--limit N] [--only fontsource|fontsquirrel]
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import io
import json
import re
import sys
import time
import zipfile
from pathlib import Path

import httpx
from fontTools import subset
from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / ".cache" / "extra"
UA = {"User-Agent": "FontLens-dataset-builder/1.0 (font identification index)"}
LATIN1 = list(range(0x20, 0x7F)) + list(range(0xA0, 0x100))
MAX_ZIP = 15 * 1024 * 1024

FONTSOURCE_CAT = {"sans-serif": "sans", "serif": "serif", "display": "display", "handwriting": "script", "monospace": "mono"}
FSQ_CAT = {
    "Sans Serif": "sans", "Serif": "serif", "Slab Serif": "serif",
    "Script": "script", "Calligraphic": "script", "Handdrawn": "script", "Comic": "script",
    "Monospaced": "mono", "Typewriter": "mono", "Programming": "mono",
    "Display": "display", "Novelty": "display", "Retro": "display", "Stencil": "display",
    "Blackletter": "display", "Pixel": "display",
}  # Dingbat (symbol fonts) is skipped


def key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def get(client: httpx.Client, url: str, tries: int = 3) -> httpx.Response:
    for i in range(tries):
        try:
            r = client.get(url, headers=UA, follow_redirects=True, timeout=60)
            if r.status_code == 200:
                return r
            if r.status_code in (404, 410):
                r.raise_for_status()
        except httpx.HTTPError:
            if i == tries - 1:
                raise
        time.sleep(1.5 * (i + 1))
    raise httpx.HTTPError(f"failed: {url}")


def pick_weights(weights: list[int]) -> list[int]:
    if not weights:
        return []
    regular = min(weights, key=lambda w: abs(w - 400))
    heavy = [w for w in weights if w >= 600 and w != regular]
    return [regular, min(heavy, key=lambda w: abs(w - 700))] if heavy else [regular]


# ---------------- Fontsource ----------------

def fontsource(client: httpx.Client, limit: int) -> list[dict]:
    out_dir = CACHE / "fontsource"
    out_dir.mkdir(parents=True, exist_ok=True)
    fams = [f for f in get(client, "https://api.fontsource.org/v1/fonts").json()
            if f.get("type") == "other" and "latin" in f.get("subsets", []) and "normal" in f.get("styles", [])]
    fams = fams[:limit]
    print(f"Fontsource: {len(fams)} non-Google Latin families")

    def one(f: dict) -> dict | None:
        files, weights = [], []
        for w in pick_weights(f.get("weights", [])):
            path = out_dir / f"{f['id']}-{w}.ttf"
            if not path.exists():
                try:
                    r = get(client, f"https://cdn.jsdelivr.net/fontsource/fonts/{f['id']}@latest/latin-{w}-normal.ttf")
                except httpx.HTTPError:
                    continue
                path.write_bytes(r.content)
            files.append(str(path.relative_to(ROOT)).replace("\\", "/"))
            weights.append(w)
        if not files:
            return None
        return {
            "family": f["family"], "category": FONTSOURCE_CAT.get(f.get("category"), "display"),
            "licence": f.get("license", "OFL-1.1"), "source": "fontsource", "id": f["id"],
            "url": f"https://fontsource.org/fonts/{f['id']}", "weights": weights, "files": files,
        }

    with cf.ThreadPoolExecutor(8) as ex:
        res = [r for r in ex.map(one, fams) if r]
    print(f"Fontsource: kept {len(res)}")
    return res


# ---------------- Font Squirrel ----------------

STYLE_WEIGHT = [
    (r"\b(thin|hairline)\b", 100), (r"\b(extra|ultra)\s*light\b", 200), (r"\blight\b", 300),
    (r"\b(semi|demi)\s*bold\b", 600), (r"\b(extra|ultra)\s*bold\b", 800), (r"\b(black|heavy)\b", 900),
    (r"\bbold\b", 700), (r"\bmedium\b", 500),
]


def style_weight(name: str) -> int | None:
    n = name.lower()
    if re.search(r"italic|oblique|slanted", n):
        return None
    for pat, w in STYLE_WEIGHT:
        if re.search(pat, n):
            return w
    return 400


def subset_latin(data: bytes) -> tuple[bytes, str]:
    font = TTFont(io.BytesIO(data))
    opts = subset.Options()
    opts.name_IDs = ["*"]
    opts.notdef_outline = True
    opts.layout_features = ["kern", "liga"]
    sub = subset.Subsetter(opts)
    sub.populate(unicodes=LATIN1)
    sub.subset(font)
    buf = io.BytesIO()
    font.save(buf)
    ext = "otf" if "CFF " in font else "ttf"
    return buf.getvalue(), ext


def fontsquirrel(client: httpx.Client, limit: int, skip: set[str]) -> list[dict]:
    out_dir = CACHE / "fontsquirrel"
    out_dir.mkdir(parents=True, exist_ok=True)
    fams = [f for f in get(client, "https://www.fontsquirrel.com/api/fontlist/all").json()
            if f.get("classification") in FSQ_CAT and key(f["family_name"]) not in skip]
    fams = fams[:limit]
    print(f"Font Squirrel: {len(fams)} families not already indexed")

    def one(f: dict) -> dict | None:
        slug = f["family_urlname"]
        meta_file = out_dir / f"{slug}.json"
        if meta_file.exists():
            m = json.loads(meta_file.read_text())
            return m or None
        try:
            styles = get(client, f"https://www.fontsquirrel.com/api/familyinfo/{slug}").json()
            by_weight: dict[int, str] = {}
            for s in styles:
                w = style_weight(s.get("style_name") or "Regular")
                if w is not None and w not in by_weight:
                    by_weight[w] = s["filename"]
            weights = pick_weights(sorted(by_weight))
            if not weights:
                raise ValueError("no upright styles")
            r = get(client, f"https://www.fontsquirrel.com/fonts/download/{slug}")
            if len(r.content) > MAX_ZIP:
                raise ValueError("zip too large")
            z = zipfile.ZipFile(io.BytesIO(r.content))
            names = {Path(n).name.lower(): n for n in z.namelist()}
            files, kept = [], []
            for w in weights:
                member = names.get(by_weight[w].lower())
                if not member or not member.lower().endswith((".ttf", ".otf")):
                    continue
                data, ext = subset_latin(z.read(member))
                path = out_dir / f"{slug}-{w}.{ext}"
                path.write_bytes(data)
                files.append(str(path.relative_to(ROOT)).replace("\\", "/"))
                kept.append(w)
            if not files:
                raise ValueError("font files missing from zip")
            m = {
                "family": f["family_name"], "category": FSQ_CAT[f["classification"]],
                "licence": "Font Squirrel", "source": "fontsquirrel", "id": slug,
                "foundry": f.get("foundry_name"),
                "url": f"https://www.fontsquirrel.com/fonts/{slug}", "weights": kept, "files": files,
            }
        except Exception as e:  # noqa: BLE001 - one bad family must not stop the run
            print(f"  skip {slug}: {e}", file=sys.stderr)
            m = {}
        meta_file.write_text(json.dumps(m))
        return m or None

    res = []
    with cf.ThreadPoolExecutor(4) as ex:
        for i, r in enumerate(ex.map(one, fams), 1):
            if r:
                res.append(r)
            if i % 100 == 0:
                print(f"  {i}/{len(fams)}")
    print(f"Font Squirrel: kept {len(res)}")
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=10**9)
    ap.add_argument("--only", choices=["fontsource", "fontsquirrel"])
    a = ap.parse_args()
    CACHE.mkdir(parents=True, exist_ok=True)
    manifest_path = CACHE / "manifest.json"
    old = json.loads(manifest_path.read_text()) if manifest_path.exists() else []

    google = set()
    idx = ROOT.parent / "data" / "fonts-index.json"
    if idx.exists():
        google = {key(f["f"]) for f in json.loads(idx.read_text(encoding="utf-8"))["families"] if f.get("src", "google") == "google"}

    with httpx.Client(http2=False) as client:
        fs = fontsource(client, a.limit) if a.only in (None, "fontsource") else [m for m in old if m["source"] == "fontsource"]
        skip = google | {key(m["family"]) for m in fs}
        sq = fontsquirrel(client, a.limit, skip) if a.only in (None, "fontsquirrel") else [m for m in old if m["source"] == "fontsquirrel"]
    manifest_path.write_text(json.dumps(fs + sq, indent=0))
    print(f"Manifest: {len(fs)} Fontsource + {len(sq)} Font Squirrel families")


if __name__ == "__main__":
    main()
