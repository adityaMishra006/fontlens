"""The font catalogue: the dataset built by tools/ (Google Fonts, Fontsource, Font Squirrel),
fonts added by admins, and proprietary system fonts found on this server.

Font files are only used on the server to render candidates. FontLens never serves them
(PRD FR-RS-4): results link to each font's official page.
"""
from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote_plus

import numpy as np

from ..config import settings

LICENCES = {
    "OFL": "SIL Open Font License 1.1. Free for personal and commercial use, including web embedding.",
    "OFL-1.1": "SIL Open Font License 1.1. Free for personal and commercial use, including web embedding.",
    "Apache 2.0": "Apache License 2.0. Free for personal and commercial use.",
    "Apache-2.0": "Apache License 2.0. Free for personal and commercial use.",
    "UFL": "Ubuntu Font Licence 1.0. Free for personal and commercial use; modified versions must be renamed.",
    "MIT": "MIT License. Free for personal and commercial use.",
    "CC0-1.0": "Public domain (CC0). Free for any use.",
    "Font Squirrel": "Listed by Font Squirrel as free for commercial use. Each family has its own licence: read it on the font's page before use.",
    "Proprietary": "Commercial licence. Buy a licence from the foundry before commercial use, including web embedding.",
}
GENERIC = {"sans": "sans-serif", "serif": "serif", "mono": "monospace", "display": "sans-serif", "script": "cursive"}
SOURCE_LABEL = {"google": "Google Fonts", "fontsource": "Fontsource", "fontsquirrel": "Font Squirrel", "custom": "FontLens", "system": "System"}

# Proprietary fonts bundled with operating systems: matched when their files exist on the server.
SYSTEM_FONTS = [
    ("Arial", "sans", "Monotype", ["Arimo", "Roboto", "Inter"], ["arial.ttf", "Arial.ttf"], ["arialbd.ttf", "Arial Bold.ttf"]),
    ("Verdana", "sans", "Microsoft", ["Noto Sans", "PT Sans", "Open Sans"], ["verdana.ttf"], ["verdanab.ttf"]),
    ("Trebuchet MS", "sans", "Microsoft", ["Fira Sans", "Ubuntu", "PT Sans"], ["trebuc.ttf"], ["trebucbd.ttf"]),
    ("Segoe UI", "sans", "Microsoft", ["Open Sans", "Noto Sans", "Inter"], ["segoeui.ttf"], ["segoeuib.ttf"]),
    ("Impact", "display", "Monotype", ["Anton", "Oswald", "Bebas Neue"], ["impact.ttf"], []),
    ("Times New Roman", "serif", "Monotype", ["Tinos", "PT Serif", "Libre Baskerville"], ["times.ttf"], ["timesbd.ttf"]),
    ("Georgia", "serif", "Microsoft", ["Gelasio", "Merriweather", "Lora"], ["georgia.ttf"], ["georgiab.ttf"]),
    ("Courier New", "mono", "Monotype", ["Cousine", "Courier Prime", "Space Mono"], ["cour.ttf"], ["courbd.ttf"]),
]
SYSTEM_DIRS = [Path("C:/Windows/Fonts"), Path("/usr/share/fonts/truetype/msttcorefonts"), Path("/Library/Fonts"),
               Path("/System/Library/Fonts/Supplemental")]

key = lambda name: re.sub(r"[^a-z0-9]", "", name.lower())  # noqa: E731


@dataclass
class Family:
    i: int
    name: str
    cat: str
    licence: str
    popularity: int
    weights: list[int]
    style0: int                 # first style row in the metrics arrays (-1: not in the arrays)
    source: str = "google"
    group: int | None = None    # leader index of its same-design group
    url: str = ""
    foundry: str = ""
    files: dict[int, Path] = field(default_factory=dict)
    alts: list[str] = field(default_factory=list)
    source_id: str = ""

    @property
    def free(self) -> bool:
        return self.source not in ("system",) and self.licence != "Proprietary"

    @property
    def web_loadable(self) -> bool:
        """Browsers can load it from a public CDN to show previews."""
        return self.source in ("google", "fontsource")

    def css(self, weight: int) -> str:
        g = GENERIC.get(self.cat, "sans-serif")
        decl = f"font-family: '{self.name}', {g};\nfont-weight: {weight};"
        if self.source == "google":
            return (f'<link href="https://fonts.googleapis.com/css2?family={quote_plus(self.name)}:wght@{weight}&display=swap" '
                    f'rel="stylesheet">\n\n{decl}')
        if self.source == "fontsource":
            return (f"@font-face {{\n  font-family: '{self.name}';\n  font-weight: {weight};\n  font-display: swap;\n"
                    f"  src: url(https://cdn.jsdelivr.net/fontsource/fonts/{self.source_id}@latest/latin-{weight}-normal.woff2) format('woff2');\n}}\n\n{decl}")
        if self.free:
            return f"/* Download {self.name} from {self.url} and self-host it with @font-face. */\n{decl}"
        alt = self.alts[0] if self.alts else "a free alternative"
        return f"/* {self.name} is proprietary. Free fallback: {alt} */\nfont-family: '{self.name}', '{alt}', {g};\nfont-weight: {weight};"

    def info(self) -> dict:
        return {
            "family": self.name, "category": self.cat, "licence": self.licence,
            "licence_text": LICENCES.get(self.licence, LICENCES["Font Squirrel"] if self.source == "fontsquirrel" else ""),
            "is_free": self.free, "source": self.source, "source_label": SOURCE_LABEL.get(self.source, self.source),
            "source_url": self.url, "foundry": self.foundry or SOURCE_LABEL.get(self.source, ""),
            "weights": self.weights, "web_loadable": self.web_loadable,
            "web_font": ({"kind": "google"} if self.source == "google" else
                         {"kind": "fontsource", "id": self.source_id} if self.source == "fontsource" else None),
        }


class Catalogue:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.families: list[Family] = []
        self.by_name: dict[str, Family] = {}
        self.groups: dict[int, list[Family]] = {}
        self.version = ""
        self.load()

    # ---------- loading ----------

    def load(self) -> None:
        s = settings()
        idx = json.loads((s.data_dir / "fonts-index.json").read_text(encoding="utf-8"))
        self.chars: str = idx["chars"]
        self.pchars: str = idx["pchars"]
        self.F: int = idx["fields"]
        self.R: int = idx["rowBins"]
        self.C: int = idx["colBins"]
        self.Y0, self.Y1 = idx["yRange"]
        self.version = idx["version"]
        n = len(self.chars)
        metrics = np.fromfile(s.data_dir / "fonts-metrics.bin", dtype="<i2").reshape(-1, n, self.F)
        profiles = np.fromfile(s.data_dir / "fonts-profiles.bin", dtype=np.uint8).reshape(-1, len(self.pchars), self.R + self.C)
        extra_files = self._extra_files()
        fams: list[Family] = []
        style_family: list[int] = []
        for i, e in enumerate(idx["families"]):
            src = e.get("src", "google")
            fam = Family(i=i, name=e["f"], cat=e["c"], licence=e["l"], popularity=e["p"], weights=list(e["w"]),
                         style0=e["s"], source=src, group=e.get("g"), source_id=e.get("id", ""), foundry=e.get("fd", ""),
                         url=e.get("u") or f"https://fonts.google.com/specimen/{e['f'].replace(' ', '+')}")
            for w in fam.weights:
                p = (s.font_cache_dir / "ttf" / f"{key(fam.name)}-{w}.ttf") if src == "google" else extra_files.get((fam.name, w))
                if p and p.exists():
                    fam.files[w] = p
            fams.append(fam)
            style_family.extend([i] * len(fam.weights))
        self.metrics = metrics
        self.profiles = profiles
        self.style_family = np.array(style_family, dtype=np.int32)
        self.style_weight = np.array([w for f in fams for w in f.weights], dtype=np.int32)
        self.families = fams
        self._add_system_fonts()
        self._reindex()
        self.char_index = {ch: k for k, ch in enumerate(self.chars)}
        self.p_index = np.array([self.pchars.find(ch) for ch in self.chars], dtype=np.int32)

    def _extra_files(self) -> dict[tuple[str, int], Path]:
        m = settings().font_cache_dir / "extra" / "manifest.json"
        if not m.exists():
            return {}
        out = {}
        for e in json.loads(m.read_text(encoding="utf-8")):
            for w, f in zip(e["weights"], e["files"]):
                out[(e["family"], w)] = settings().font_cache_dir.parent / f
        return out

    def _add_system_fonts(self) -> None:
        for name, cat, foundry, alts, regular, bold in SYSTEM_FONTS:
            files = {}
            for w, names in ((400, regular), (700, bold)):
                for d in SYSTEM_DIRS:
                    hit = next((d / n for n in names if (d / n).exists()), None)
                    if hit:
                        files[w] = hit
                        break
            if 400 not in files:
                continue
            self.families.append(Family(i=len(self.families), name=name, cat=cat, licence="Proprietary", popularity=10**6,
                                        weights=sorted(files), style0=-1, source="system", foundry=foundry, alts=alts,
                                        files=files, url=f"https://www.myfonts.com/search?query={quote_plus(name)}"))

    def _reindex(self) -> None:
        self.by_name = {f.name.lower(): f for f in self.families}
        groups: dict[int, list[Family]] = {}
        for f in self.families:
            if f.group is not None:
                groups.setdefault(f.group, []).append(f)
        for m in groups.values():
            m.sort(key=lambda f: f.popularity)
        self.groups = groups

    # ---------- runtime additions (FR-AD-3) ----------

    def add_custom(self, *, name: str, cat: str, licence: str, url: str, foundry: str, weight: int, path: Path,
                   metrics: np.ndarray, profiles: np.ndarray, is_free: bool) -> Family:
        with self.lock:
            fam = self.by_name.get(name.lower())
            if fam and fam.source != "custom":
                raise ValueError(f"{name} is already in the catalogue.")
            row = self.metrics.shape[0]
            self.metrics = np.concatenate([self.metrics, metrics[None]])
            self.profiles = np.concatenate([self.profiles, profiles[None]])
            if fam is None:
                fam = Family(i=len(self.families), name=name, cat=cat, licence=licence if is_free else "Proprietary",
                             popularity=20000 + len(self.families), weights=[], style0=row, source="custom",
                             url=url, foundry=foundry)
                self.families.append(fam)
            elif fam.weights and fam.style0 + len(fam.weights) != row:
                raise ValueError("Add all weights of a custom family together.")
            fam.weights.append(weight)
            fam.files[weight] = path
            self.style_family = np.append(self.style_family, fam.i).astype(np.int32)
            self.style_weight = np.append(self.style_weight, weight).astype(np.int32)
            self._reindex()
            return fam

    # ---------- lookups ----------

    def get(self, name: str) -> Family | None:
        return self.by_name.get(name.lower())

    def group_key(self, f: Family) -> int:
        return f.group if f.group is not None else f.i

    def group_of(self, f: Family) -> list[Family]:
        return self.groups.get(f.group, [f]) if f.group is not None else [f]

    def popular(self, n: int = 300) -> list[Family]:
        return sorted((f for f in self.families if f.style0 >= 0), key=lambda f: f.popularity)[:n]

    def stats(self) -> dict:
        by_src: dict[str, int] = {}
        for f in self.families:
            by_src[f.source] = by_src.get(f.source, 0) + 1
        return {"families": len(self.families), "styles": int(self.metrics.shape[0]) + sum(
            len(f.weights) for f in self.families if f.style0 < 0), "by_source": by_src, "version": self.version}


_cat: Catalogue | None = None
_cat_lock = threading.Lock()


def catalogue() -> Catalogue:
    global _cat
    with _cat_lock:
        if _cat is None:
            _cat = Catalogue()
        return _cat
