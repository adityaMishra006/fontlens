import email
import io
import os
import re
import sys
import tempfile
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="fontlens-test-"))
os.environ.update({
    "FL_DATABASE_URL": os.environ.get("FL_TEST_DATABASE_URL") or f"sqlite:///{(TMP / 'test.db').as_posix()}",
    "FL_STORAGE_DIR": str(TMP / "storage"),
    "FL_ANON_DAILY_QUOTA": "3",
    "FL_ADMIN_EMAILS": '["admin@example.com"]',
    "FL_INSPECTOR_BROWSER": "off",
})
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from app import limits  # noqa: E402
from app.engine.catalogue import catalogue  # noqa: E402
from app.main import create_app  # noqa: E402

H = {"X-FontLens": "1"}


@pytest.fixture(scope="session")
def app():
    a = create_app(testing=True)
    with TestClient(a):  # runs startup
        yield a


@pytest.fixture
def client(app):
    limits.reset()
    with TestClient(app) as c:
        yield c


def font_path(family: str, weight: int = 400) -> str:
    return str(catalogue().get(family).files[weight])


def text_image(text: str, family: str = "Roboto", size: int = 72, weight: int = 400, fmt: str = "PNG",
               fg=(20, 20, 60), bg=(250, 247, 240)) -> bytes:
    font = ImageFont.truetype(font_path(family, weight), size)
    lines = text.split("\n")
    w = max(int(font.getlength(ln)) for ln in lines) + 80
    im = Image.new("RGB", (w, int(size * 1.5 * len(lines)) + 40), bg)
    d = ImageDraw.Draw(im)
    for i, ln in enumerate(lines):
        d.text((40, 20 + i * size * 1.5), ln, font=font, fill=fg)
    buf = io.BytesIO()
    im.save(buf, fmt)
    return buf.getvalue()


def outbox_token(to: str, kind: str) -> str:
    box = Path(os.environ["FL_STORAGE_DIR"]) / "outbox"
    for f in sorted(box.glob("*.eml"), reverse=True):
        msg = email.message_from_bytes(f.read_bytes())
        body = msg.get_payload(decode=True).decode()
        if msg["To"] == to and f"#/{kind}?" in body:
            return re.search(rf"#/{kind}\?token=([\w-]+)", body).group(1)
    raise AssertionError(f"no {kind} email for {to}")


def signup(client, email_addr: str, password: str = "correct horse 42", verify: bool = True):
    limits.reset()  # every test client shares one IP
    r = client.post("/api/auth/signup", json={"email": email_addr, "password": password, "name": email_addr.split("@")[0]})
    assert r.status_code == 201, r.text
    if verify:
        r = client.post("/api/auth/verify", json={"token": outbox_token(email_addr, "verify")})
        assert r.status_code == 200, r.text
    return r
