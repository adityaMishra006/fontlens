"""Settings, read from environment variables (prefix FL_) or backend/.env."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND = Path(__file__).resolve().parent.parent
ROOT = BACKEND.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FL_", env_file=BACKEND / ".env", extra="ignore")

    env: str = "development"                      # development | production
    public_url: str = "http://localhost:8000"     # used in emails, OAuth redirects, share links
    secret_key: str = "dev-only-change-me"        # signs session cookies; in production, if unset, one is made and kept in the database
    database_url: str = f"sqlite:///{(BACKEND / 'storage' / 'fontlens.db').as_posix()}"
    storage_dir: Path = BACKEND / "storage"
    blob_store: str = "auto"                      # disk | db | auto (db when the database isn't SQLite: for hosts without a permanent disk)
    data_dir: Path = ROOT / "data"                # fonts-index.json and binaries
    font_cache_dir: Path = ROOT / "tools" / ".cache"
    frontend_dir: Path = ROOT                     # static site served at /
    cors_origins: list[str] = []                  # extra origins allowed to call the API with cookies
    admin_emails: list[str] = []                  # these accounts get the admin role at sign-up / login

    # Email (FR-AC-2). Without SMTP, messages are written to storage/outbox for development.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    mail_from: str = "FontLens <no-reply@fontlens.local>"

    # Google OAuth (FR-AC-1)
    google_client_id: str = ""
    google_client_secret: str = ""

    # Fair use. FontLens is free; these only stop abuse and runaway scripts.
    anon_daily_quota: int = 30                    # detections a day without an account (per IP)
    user_daily_quota: int = 500                   # detections a day with an account
    api_daily_quota: int = 1000                   # API calls a day per account
    ip_rate_per_minute: int = 60
    turnstile_secret: str = ""                    # Cloudflare Turnstile; enforced after anon_captcha_after
    anon_captcha_after: int = 5

    # Website inspector
    inspector_browser: str = "auto"               # auto | off | chromium | msedge (needs playwright)

    sentry_dsn: str = ""

    @field_validator("database_url")
    @classmethod
    def _driver(cls, v: str) -> str:
        """Accepts the postgres:// URLs that Neon, Heroku and others hand out, and uses psycopg 3 for them."""
        v = v.strip()
        for prefix in ("postgres://", "postgresql://"):
            if v.startswith(prefix):
                return "postgresql+psycopg://" + v[len(prefix):]
        return v

    @property
    def production(self) -> bool:
        return self.env == "production"

    @property
    def blobs_in_db(self) -> bool:
        return self.blob_store == "db" or (self.blob_store == "auto" and not self.database_url.startswith("sqlite"))


@lru_cache
def settings() -> Settings:
    s = Settings()
    if s.production and s.secret_key == "dev-only-change-me" and s.database_url.startswith("sqlite"):
        raise RuntimeError("Set FL_SECRET_KEY in production (or use a server database, where one is generated and kept)")
    s.storage_dir.mkdir(parents=True, exist_ok=True)
    return s
