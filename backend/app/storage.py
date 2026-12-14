"""Image and report storage on local disk (swap for S3/R2 with lifecycle rules in production)."""
from __future__ import annotations

import io
import secrets
from pathlib import Path

from PIL import Image

from .config import settings


def root() -> Path:
    return settings().storage_dir


def path_for(key: str) -> Path:
    p = (root() / key).resolve()
    if root().resolve() not in p.parents:
        raise ValueError("bad storage key")
    return p


def put(prefix: str, data: bytes, ext: str) -> str:
    key = f"{prefix}/{secrets.token_hex(12)}.{ext}"
    p = path_for(key)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return key


def put_image(img: Image.Image, prefix: str = "images") -> str:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "PNG", optimize=True)
    return put(prefix, buf.getvalue(), "png")


def get(key: str) -> bytes:
    return path_for(key).read_bytes()


def delete(key: str | None) -> None:
    if not key:
        return
    try:
        path_for(key).unlink(missing_ok=True)
    except ValueError:
        pass
