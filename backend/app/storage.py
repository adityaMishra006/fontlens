"""Storage for uploaded images, reports, created fonts and admin font files.

Two backends: files under FL_STORAGE_DIR (default), or rows in the database (FL_BLOB_STORE=db, and
the default when the database isn't SQLite), for hosts whose disk is wiped on restart."""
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


def _db():
    from .db import SessionLocal
    return SessionLocal()


def put(prefix: str, data: bytes, ext: str) -> str:
    key = f"{prefix}/{secrets.token_hex(12)}.{ext}"
    if settings().blobs_in_db:
        from .models import Blob
        with _db() as db:
            db.add(Blob(key=key, data=data, size=len(data)))
            db.commit()
        return key
    p = path_for(key)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return key


def put_image(img: Image.Image, prefix: str = "images") -> str:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "PNG", optimize=True)
    return put(prefix, buf.getvalue(), "png")


def get(key: str) -> bytes:
    if not key:
        raise FileNotFoundError(key)
    if settings().blobs_in_db:
        from .models import Blob
        with _db() as db:
            row = db.get(Blob, key)
            if row is None:
                raise FileNotFoundError(key)
            return bytes(row.data)
    return path_for(key).read_bytes()


def local_path(key: str) -> Path:
    """A file on disk with the stored bytes, for code that needs a path (font loading). With the
    database backend the file is a cache, written from the database when missing."""
    p = path_for(key)
    if settings().blobs_in_db and not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(get(key))
    return p


def delete(key: str | None) -> None:
    if not key:
        return
    if settings().blobs_in_db:
        from sqlalchemy import delete as sql_delete

        from .models import Blob
        with _db() as db:
            db.execute(sql_delete(Blob).where(Blob.key == key))
            db.commit()
    try:
        path_for(key).unlink(missing_ok=True)
    except ValueError:
        pass
