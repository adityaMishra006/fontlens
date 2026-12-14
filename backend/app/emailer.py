"""Sends account emails. Without SMTP settings, messages go to storage/outbox/ (development)."""
from __future__ import annotations

import logging
import smtplib
import threading
from email.message import EmailMessage

from .config import settings
from .models import now

log = logging.getLogger("fontlens.email")


def send(to: str, subject: str, body: str) -> None:
    s = settings()
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = s.mail_from, to, subject
    msg.set_content(body)
    if not s.smtp_host:
        out = s.storage_dir / "outbox"
        out.mkdir(parents=True, exist_ok=True)
        name = f"{now():%Y%m%d-%H%M%S-%f}.eml"
        (out / name).write_bytes(bytes(msg))
        log.info("email written to outbox/%s (no SMTP configured)", name)
        return

    def deliver() -> None:
        try:
            with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20) as smtp:
                smtp.starttls()
                if s.smtp_user:
                    smtp.login(s.smtp_user, s.smtp_password)
                smtp.send_message(msg)
        except Exception:  # noqa: BLE001
            log.exception("email to %s failed", to)

    threading.Thread(target=deliver, daemon=True).start()
