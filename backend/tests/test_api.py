import base64
import io
import json
import time
from datetime import timedelta

from conftest import H, outbox_token, signup, text_image
from fastapi.testclient import TestClient

from app import maintenance
from app.db import SessionLocal
from app.models import Detection, User, now


def top_family(region):
    return region["matches"][0]["family"], [m["family"] for m in region["matches"]]


def hit(region, family):
    return any(m["family"] == family or family in m["variants"] for m in region["matches"])


# ---------- detection, quotas, history ----------

def test_health_and_docs(client):
    r = client.get("/api/health").json()
    assert r["catalogue"]["families"] > 1800
    assert client.get("/api/openapi.json").status_code == 200
    assert client.get("/").status_code == 200
    assert client.get("/backend/app/config.py").status_code == 404
    assert client.get("/tools/fetch_datasets.py").status_code == 404


def test_anonymous_detect_and_quota(client):
    img = text_image("Grand Opening", "Roboto")
    for i in range(3):
        r = client.post("/api/detect", files={"file": ("a.png", img, "image/png")}, data={"text": "Grand Opening"})
        assert r.status_code == 200, r.text
    region = r.json()["regions"][0]
    assert hit(region, "Roboto"), top_family(region)
    assert region["matches"][0]["css"]
    assert r.json()["quota"] == {"used": 3, "limit": 3}
    img_url = r.json()["image_url"]
    assert client.get(img_url).status_code == 200  # same visitor can see their upload
    r = client.post("/api/detect", files={"file": ("a.png", img, "image/png")}, data={"text": "Grand Opening"})
    assert r.status_code == 429 and "3 detections a day" in r.json()["detail"]


def test_input_validation(app):
    c = TestClient(app, headers={"X-Forwarded-For": "1"})
    from app import limits
    limits.reset()
    r = c.post("/api/detect", files={"file": ("a.gif", b"GIF89a....", "image/gif")}, data={"text": "x"})
    assert r.status_code in (400, 429)
    r = c.post("/api/detect", files={"file": ("big.png", b"\x89PNG" + b"0" * (10 * 1024 * 1024 + 10), "image/png")})
    assert r.status_code in (413, 429)


def test_signup_verify_login_csrf(client):
    r = signup(client, "ana@example.com", verify=False)
    me = client.get("/api/auth/me").json()["user"]
    assert me["email"] == "ana@example.com" and not me["email_verified"]
    assert client.post("/api/auth/resend-verification").status_code == 403  # no CSRF header
    assert client.post("/api/auth/resend-verification", headers=H).status_code == 200
    assert client.post("/api/auth/verify", json={"token": outbox_token("ana@example.com", "verify")}).status_code == 200
    assert client.get("/api/auth/me").json()["user"]["email_verified"]
    assert client.post("/api/auth/signup", json={"email": "ana@example.com", "password": "another pass 12"}).status_code == 409
    assert client.post("/api/auth/signup", json={"email": "short@example.com", "password": "short"}).status_code == 400
    client.post("/api/auth/logout")
    assert client.get("/api/auth/me").json()["user"] is None
    assert client.post("/api/auth/login", json={"email": "ana@example.com", "password": "wrong password"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "ANA@example.com", "password": "correct horse 42"}).status_code == 200


def test_password_reset_signs_out_other_sessions(app):
    a, b = TestClient(app), TestClient(app)
    signup(a, "reset@example.com")
    b.post("/api/auth/login", json={"email": "reset@example.com", "password": "correct horse 42"})
    assert b.get("/api/auth/me").json()["user"]
    assert a.post("/api/auth/forgot", json={"email": "reset@example.com"}).json() == {"ok": True}
    assert a.post("/api/auth/forgot", json={"email": "nobody@example.com"}).json() == {"ok": True}
    tok = outbox_token("reset@example.com", "reset")
    assert a.post("/api/auth/reset", json={"token": tok, "password": "a brand new pass"}).status_code == 200
    assert a.post("/api/auth/reset", json={"token": tok, "password": "a brand new pass"}).status_code == 400  # single use
    assert b.get("/api/auth/me").json()["user"] is None
    assert a.post("/api/auth/login", json={"email": "reset@example.com", "password": "a brand new pass"}).status_code == 200


def test_history_share_feedback_and_privacy(app):
    a, other = TestClient(app), TestClient(app)
    signup(a, "hist@example.com")
    signup(other, "other@example.com")
    img = text_image("Fresh Coffee", "Lato")
    r = a.post("/api/detect", files={"file": ("c.png", img, "image/png")}, data={"text": "Fresh Coffee"}, headers=H)
    assert r.status_code == 200, r.text
    det = r.json()
    assert hit(det["regions"][0], "Lato")
    hist = a.get("/api/history").json()
    assert hist["total"] == 1 and hist["items"][0]["id"] == det["id"] and hist["limit"] is None
    # someone else can't see it, or its image
    assert other.get(f"/api/history/{det['id']}").status_code == 404
    assert other.get(det["image_url"]).status_code == 404
    # share link
    s = a.post(f"/api/history/{det['id']}/share", headers=H).json()
    pub = TestClient(app).get(f"/api/share/{s['token']}")
    assert pub.status_code == 200 and pub.json()["regions"][0]["matches"]
    assert TestClient(app).get(pub.json()["image_url"]).status_code == 200
    a.delete(f"/api/history/{det['id']}/share", headers=H)
    assert TestClient(app).get(f"/api/share/{s['token']}").status_code == 404
    # feedback
    region = det["regions"][0]
    fam = region["matches"][1]["family"]
    assert a.post("/api/feedback", json={"region_id": region["id"], "family": fam, "is_correct": False,
                                         "correct_family": "Lato"}, headers=H).status_code == 200
    assert other.post("/api/feedback", json={"region_id": region["id"], "family": fam, "is_correct": True},
                      headers=H).status_code == 404
    # delete
    assert a.delete(f"/api/history/{det['id']}", headers=H).status_code == 200
    assert a.get("/api/history").json()["total"] == 0


def test_multiline_and_line_mismatch(app):
    a = TestClient(app)
    signup(a, "lines@example.com")
    img = text_image("Whereas disregard and\ncontempt for human rights\nhave resulted", "Merriweather", size=40)
    r = a.post("/api/detect", files={"file": ("m.png", img, "image/png")}, data={"text": "Whereas disregard and"}, headers=H)
    assert r.status_code == 400 and "3 lines" in r.json()["detail"]
    r = a.post("/api/detect", files={"file": ("m.png", img, "image/png")},
               data={"text": "Whereas disregard and\ncontempt for human rights\nhave resulted"}, headers=H)
    assert r.status_code == 200, r.text
    reg = r.json()["regions"][0]
    assert reg["line"]["index"] == 1 and reg["line"]["of"] == 3
    assert hit(reg, "Merriweather"), top_family(reg)


# ---------- API v1 ----------

def test_api_keys_detect_usage_and_revoke(app):
    a = TestClient(app)
    signup(a, "dev@example.com", verify=False)
    assert a.post("/api/keys", json={"name": "ci"}, headers=H).status_code == 403  # verify email first
    a.post("/api/auth/verify", json={"token": outbox_token("dev@example.com", "verify")})
    k = a.post("/api/keys", json={"name": "ci"}, headers=H).json()
    key = k["key"]
    assert key.startswith("fl_live_") and k["prefix"] in key
    api = TestClient(app)
    assert api.post("/v1/detect", json={}).status_code == 401
    b64 = base64.b64encode(text_image("Summer Sale", "Montserrat", weight=700)).decode()
    r = api.post("/v1/detect", json={"image_base64": b64, "text": "Summer Sale", "top_k": 5},
                 headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id"].startswith("det_") and body["model_version"] and body["processing_ms"] > 0
    reg = body["regions"][0]
    assert set(reg) >= {"bbox", "text", "matches", "free_alternatives"}
    assert set(reg["matches"][0]) >= {"family", "style", "score", "licence", "is_free", "source_url", "css"}
    assert hit(reg, "Montserrat"), top_family(reg)
    # multipart works too
    r = api.post("/v1/detect", files={"file": ("x.png", text_image("Summer Sale", "Montserrat", weight=700), "image/png")},
                 data={"text": "Summer Sale", "include_alternatives": "false"}, headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 200 and "free_alternatives" not in r.json()["regions"][0]
    u = api.get("/v1/usage", headers={"Authorization": f"Bearer {key}"}).json()
    assert u["today"] == 2 and u["remaining_today"] == u["daily_limit"] - 2 and u["price"] == "free"
    # rotate: old key stops working
    new = a.post(f"/api/keys/{k['id']}/rotate", headers=H).json()
    assert api.get("/v1/usage", headers={"Authorization": f"Bearer {key}"}).status_code == 401
    assert api.get("/v1/usage", headers={"Authorization": f"Bearer {new['key']}"}).status_code == 200
    a.delete(f"/api/keys/{new['id']}", headers=H)
    assert api.get("/v1/usage", headers={"Authorization": f"Bearer {new['key']}"}).status_code == 401


def test_api_auto_regions_ocr_and_pdf(app):
    a = TestClient(app)
    signup(a, "ocr@example.com")
    key = a.post("/api/keys", json={}, headers=H).json()["key"]
    auth = {"Authorization": f"Bearer {key}"}
    from PIL import Image, ImageDraw, ImageFont
    from conftest import font_path
    im = Image.new("RGB", (900, 320), "white")
    d = ImageDraw.Draw(im)
    d.text((30, 20), "Summer Sale", font=ImageFont.truetype(font_path("Oswald", 700), 96), fill="black")
    d.text((30, 200), "Fresh bread every morning", font=ImageFont.truetype(font_path("Lora"), 40), fill=(50, 50, 50))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    r = TestClient(app).post("/v1/detect", files={"file": ("p.png", buf.getvalue(), "image/png")}, headers=auth)
    assert r.status_code == 200, r.text
    regions = r.json()["regions"]
    assert len(regions) == 2
    texts = [reg["text"].lower() for reg in regions]
    assert any("summer" in t for t in texts) and any("bread" in t for t in texts)
    for reg in regions:
        want = "Oswald" if "summer" in reg["text"].lower() else "Lora"
        assert any(m["family"] == want or want in m["variants"] for m in reg["matches"]), (want, top_family(reg))
    # PDF input
    from reportlab.lib.pagesizes import A6, landscape
    from reportlab.pdfgen import canvas
    pdf = io.BytesIO()
    c = canvas.Canvas(pdf, pagesize=landscape(A6))
    c.setFont("Times-Roman", 40)
    c.drawString(20, 150, "Hello Paper")
    c.showPage()
    c.save()
    r = TestClient(app).post("/v1/detect", json={"image_base64": base64.b64encode(pdf.getvalue()).decode()}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["regions"][0]["page"] == 1 and "hello" in r.json()["regions"][0]["text"].lower()


def test_inspector_blocks_private_addresses(app):
    a = TestClient(app)
    r = a.post("/api/inspect", json={"url": "http://127.0.0.1:8000/"})
    assert r.status_code == 400 and "private" in r.json()["detail"]
    r = a.post("/api/inspect", json={"url": "http://169.254.169.254/latest/meta-data"})
    assert r.status_code == 400
    r = a.post("/api/fetch-image", json={"url": "http://127.0.0.1:8000/api/health"})
    assert r.status_code == 400


# ---------- everything is free: collections, teams, batch ----------

def test_everything_is_free(app):
    a = TestClient(app)
    signup(a, "free@example.com")
    me = a.get("/api/auth/me").json()["user"]
    assert me["plan"]["id"] == "free" and all(me["plan"]["features"][k] for k in ("collections", "pdf", "batch", "workspaces"))
    assert a.get("/api/billing/plans").status_code == 404  # no billing at all
    col = a.post("/api/collections", json={"name": "Brand"}, headers=H).json()
    col = a.post(f"/api/collections/{col['id']}/items", json={"family": "inter", "note": "headings"}, headers=H).json()
    assert col["items"][0]["family"] == "Inter"
    assert a.post(f"/api/collections/{col['id']}/items", json={"family": "Not A Real Font"}, headers=H).status_code == 404
    hist = a.get("/api/history").json()
    assert hist["limit"] is None and hist["daily_quota"] == 500


def test_team_workspace_invites_shared_history_and_batch(app):
    owner, mate = TestClient(app), TestClient(app)
    signup(owner, "owner@example.com")
    signup(mate, "mate@example.com")
    ws = owner.post("/api/workspaces", json={"name": "Studio", "approved_fonts": ["Roboto", "Lato"]}, headers=H).json()
    assert ws["role"] == "owner"
    assert owner.post(f"/api/workspaces/{ws['id']}/invites", json={"email": "mate@example.com"}, headers=H).status_code == 201
    tok = outbox_token("mate@example.com", "join")
    assert mate.post("/api/workspaces/join", json={"token": tok}, headers=H).status_code == 200
    # shared history
    img = text_image("Night Market", "Roboto")
    det = owner.post("/api/detect", files={"file": ("n.png", img, "image/png")},
                     data={"text": "Night Market", "workspace_id": ws["id"]}, headers=H).json()
    shared = mate.get(f"/api/history?workspace_id={ws['id']}").json()
    assert shared["items"][0]["id"] == det["id"]
    assert mate.get(f"/api/history/{det['id']}").status_code == 200
    assert mate.delete(f"/api/history/{det['id']}", headers=H).status_code == 403  # members can't delete others'
    # roles
    members = owner.get("/api/workspaces").json()["workspaces"][0]["members"]
    mate_id = next(m["user_id"] for m in members if m["email"] == "mate@example.com")
    assert owner.patch(f"/api/workspaces/{ws['id']}/members/{mate_id}", json={"role": "admin"}, headers=H).status_code == 200
    # batch with brand audit
    files = [("files", ("a.png", text_image("Night Market", "Roboto"), "image/png")),
             ("files", ("b.png", text_image("Night Market", "Playfair Display"), "image/png")),
             ("files", ("c.png", b"not an image", "image/png"))]
    r = owner.post("/api/batch", files=files[:2], data={"approved_fonts": "Roboto, Lato", "texts": ["Night Market", "Night Market"]},
                   headers=H)
    assert r.status_code == 202, r.text
    job = r.json()
    for _ in range(120):
        job = owner.get(f"/api/batch/{job['id']}").json()
        if job["status"] == "done":
            break
        time.sleep(0.5)
    assert job["status"] == "done" and job["completed"] == 2
    audits = [res["regions"][0]["audit"] for res in job["results"]]
    assert audits[0] == "approved" and audits[1] in ("off-brand", "unsure"), audits
    csv = owner.get(f"/api/batch/{job['id']}/report.csv")
    assert csv.status_code == 200 and "Roboto" in csv.text
    assert owner.get(f"/api/batch/{job['id']}/report.pdf").content[:4] == b"%PDF"
    assert owner.post("/api/batch", files=files[2:], headers=H).status_code == 400  # bad image rejected up front


# ---------- admin ----------

def test_admin_stats_review_suspend_and_add_font(app):
    adm, user = TestClient(app), TestClient(app)
    signup(adm, "admin@example.com")
    signup(user, "plain@example.com")
    assert user.get("/api/admin/stats").status_code == 403
    st = adm.get("/api/admin/stats?days=7").json()
    assert len(st["days"]) == 7 and st["totals"]["users"] >= 2
    assert "items" in adm.get("/api/admin/review").json()
    # add a font without retraining: a Font Squirrel family under a new name
    from app.engine.catalogue import catalogue
    src = next(f for f in catalogue().families if f.source == "fontsquirrel" and 400 in f.files) \
        if any(f.source == "fontsquirrel" for f in catalogue().families) else catalogue().get("Lora")
    data = open(src.files[400], "rb").read()
    r = adm.post("/api/admin/fonts", files={"file": ("x.ttf", data, "font/ttf")},
                 data={"family": "Lens Test Serif", "category": "serif", "licence": "Proprietary", "is_free": "false"}, headers=H)
    assert r.status_code == 201, r.text
    from PIL import Image, ImageDraw, ImageFont
    im = Image.new("RGB", (900, 160), "white")
    ImageDraw.Draw(im).text((30, 30), "Quiet Harbour", font=ImageFont.truetype(src.files[400], 72), fill="black")
    buf = io.BytesIO()
    im.save(buf, "PNG")
    r = adm.post("/api/detect", files={"file": ("t.png", buf.getvalue(), "image/png")}, data={"text": "Quiet Harbour", "top_k": 10}, headers=H)
    names = [m["family"] for m in r.json()["regions"][0]["matches"]]
    assert "Lens Test Serif" in names[:3] or src.name in names[:3], names
    # suspend
    uid = adm.get("/api/admin/users?q=plain").json()["users"][0]["id"]
    adm.post(f"/api/admin/users/{uid}/suspend", json={"suspended": True}, headers=H)
    assert user.get("/api/auth/me").json()["user"] is None
    assert TestClient(app).post("/api/auth/login", json={"email": "plain@example.com", "password": "correct horse 42"}).status_code == 403


# ---------- privacy ----------

def test_export_and_delete_account(app):
    a = TestClient(app)
    signup(a, "gone@example.com")
    det = a.post("/api/detect", files={"file": ("g.png", text_image("Goodbye", "Lato"), "image/png")},
                 data={"text": "Goodbye"}, headers=H).json()
    exp = a.get("/api/account/export")
    assert exp.status_code == 200 and json.loads(exp.content)["detections"][0]["id"] == det["id"]
    assert a.post("/api/account/delete", json={"password": "wrong", "confirm": "DELETE"}, headers=H).status_code == 400
    assert a.post("/api/account/delete", json={"password": "correct horse 42", "confirm": "DELETE"}, headers=H).status_code == 200
    with SessionLocal() as db:
        assert db.get(Detection, det["id"]) is None
        assert db.query(User).filter(User.email == "gone@example.com").first() is None
    assert TestClient(app).post("/api/auth/login", json={"email": "gone@example.com", "password": "correct horse 42"}).status_code == 401


def test_anonymous_uploads_purged_after_24h(app):
    c = TestClient(app, headers={"X-Forwarded-For": "9"})
    from app import limits
    limits.reset()
    with SessionLocal() as db:
        db.query(Detection).filter(Detection.user_id.is_(None)).delete()
        db.commit()
    r = c.post("/api/detect", files={"file": ("a.png", text_image("Old Upload", "Lato"), "image/png")}, data={"text": "Old Upload"})
    det_id = r.json()["id"]
    with SessionLocal() as db:
        d = db.get(Detection, det_id)
        d.created_at = now() - timedelta(hours=25)
        db.commit()
        assert maintenance.purge_anonymous(db) == 1
        d = db.get(Detection, det_id)
        assert d.image_key is None and d.regions[0].recognised_text == ""
