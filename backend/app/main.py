"""FontLens API server. Run: uvicorn app.main:app (from backend/). Docs at /api/docs."""
from __future__ import annotations

import json
import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import batch, maintenance, resources
from .config import settings
from .db import Base, SessionLocal, engine
from .engine.catalogue import catalogue
from .models import seed
from .routers import admin, api_v1, auth, detect, fontgen, workspace


class JsonFormatter(logging.Formatter):
    def format(self, r: logging.LogRecord) -> str:
        d = {"t": self.formatTime(r), "level": r.levelname, "logger": r.name, "msg": r.getMessage()}
        for k in ("request_id", "path", "status", "ms"):
            if hasattr(r, k):
                d[k] = getattr(r, k)
        if r.exc_info:
            d["exc"] = self.formatException(r.exc_info)
        return json.dumps(d)


def setup_logging() -> None:
    h = logging.StreamHandler()
    h.setFormatter(JsonFormatter())
    root = logging.getLogger("fontlens")
    root.handlers[:] = [h]
    root.setLevel(logging.INFO)
    root.propagate = False
    s = settings()
    if s.sentry_dsn:
        try:
            import sentry_sdk
            sentry_sdk.init(dsn=s.sentry_dsn, traces_sample_rate=0.1, send_default_pii=False)
        except ImportError:
            logging.getLogger("fontlens").warning("FL_SENTRY_DSN is set but sentry-sdk isn't installed")


log = logging.getLogger("fontlens.http")


@asynccontextmanager
async def lifespan(app: FastAPI):
    resources.limit_threads()
    setup_logging()
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        seed(db)
        catalogue()
        admin.load_custom_fonts(db)
    batch.resume_pending()
    stop = maintenance.start() if not app.state.testing else None
    yield
    if stop:
        stop.set()


def create_app(testing: bool = False) -> FastAPI:
    s = settings()
    app = FastAPI(title="FontLens API", version="2.0", lifespan=lifespan, docs_url="/api/docs", redoc_url="/api/redoc",
                  openapi_url="/api/openapi.json",
                  description="Identify fonts in images and websites. API calls need `Authorization: Bearer <api_key>`; "
                              "create keys in your FontLens account. The first 500 calls each month are free, then "
                              "₹0.40 ($0.005) per call.")
    app.state.testing = testing
    if s.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=s.cors_origins, allow_credentials=True,
                           allow_methods=["*"], allow_headers=["*"])

    @app.middleware("http")
    async def observe(request: Request, call_next):
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        t0 = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            log.exception("unhandled", extra={"request_id": rid, "path": request.url.path})
            response = JSONResponse({"detail": "Something went wrong on our side. Try again."}, status_code=500)
        ms = round((time.perf_counter() - t0) * 1000)
        response.headers["X-Request-ID"] = rid
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("X-Frame-Options", "DENY")
        if s.production:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if request.url.path.startswith(("/js/", "/css/", "/data/")):
            response.headers.setdefault("Cache-Control", "no-cache")  # revalidate (cheap 304) so updates show up
        if request.url.path.startswith(("/api/", "/v1/")):
            response.headers.setdefault("Cache-Control", "no-store")
            log.info("%s %s", request.method, request.url.path,
                     extra={"request_id": rid, "path": request.url.path, "status": response.status_code, "ms": ms})
        return response

    @app.exception_handler(RequestValidationError)
    async def validation(request: Request, exc: RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", [])[1:])
        msg = first.get("msg", "check the request")
        detail = ("Enter a valid email address." if where.endswith("email")
                  else f"Invalid {where or 'input'}: {msg}")
        return JSONResponse({"detail": detail,
                             "errors": json.loads(json.dumps(exc.errors(), default=str))}, status_code=400)

    for r in (auth.router, detect.router, api_v1.router, api_v1.keys_router, workspace.router, fontgen.router, admin.router):
        app.include_router(r)

    @app.get("/api/health", tags=["meta"])
    def health():
        return {"ok": True, "catalogue": catalogue().stats(), "memory": resources.memory()}

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
    def api_404(rest: str):
        raise HTTPException(404, "No such endpoint.")

    # The static site. Only its own folders are served (never backend/ or tools/).
    root = s.frontend_dir
    for folder in ("css", "js", "data"):
        if (root / folder).is_dir():
            app.mount(f"/{folder}", StaticFiles(directory=root / folder), name=folder)

    @app.get("/fontlens-extension.zip", include_in_schema=False)
    def extension_zip():
        """The browser extension, zipped from extension/ (load it unpacked in Chrome or Edge)."""
        import io
        import zipfile
        src = root / "extension"
        if not (src / "manifest.json").is_file():
            raise HTTPException(404, "The extension isn't included in this install.")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(src.rglob("*")):
                if f.is_file() and not f.name.startswith("."):
                    z.write(f, f"fontlens-extension/{f.relative_to(src).as_posix()}")
        return Response(buf.getvalue(), media_type="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="fontlens-extension.zip"', "Cache-Control": "no-cache"})

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(root / "index.html", headers={"Cache-Control": "no-cache"})

    return app


app = create_app()
