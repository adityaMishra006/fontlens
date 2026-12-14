"""Font creator: sample -> font, editing, drawing, access control and deletion."""
import io

from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

from app import limits
from app.engine.catalogue import catalogue
from conftest import signup

H = {"X-FontLens": "1"}


def sample_png(text="Brave Quiet Zebras", family="Roboto Slab", weight=700):
    fam = catalogue().get(family)
    f = ImageFont.truetype(str(fam.files[weight]), 64)
    im = Image.new("RGB", (900, 120), "white")
    ImageDraw.Draw(im).text((20, 15), text, font=f, fill="black")
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def drawing_png():
    im = Image.new("RGBA", (400, 500), (0, 0, 0, 0))
    ImageDraw.Draw(im).rectangle((100, 120, 300, 400), fill=(0, 0, 0, 255))  # a block from cap height to baseline
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def test_font_from_sample_anonymous(client):
    limits.reset()
    r = client.post("/api/fontgen", headers=H, files={"file": ("s.png", sample_png(), "image/png")},
                    data={"text": "Brave Quiet Zebras", "name": "Zebra Slab"})
    assert r.status_code == 200, r.text
    p = r.json()
    tok = {**H, "X-Font-Token": p["edit_token"]}
    assert p["counts"]["sample"] >= 12 and p["counts"]["generated"] > 60
    assert p["sources"]["Z"] == "sample" and p["sources"]["x"] == "generated"
    # the file is a real font with every basic Latin character
    f = client.get(f"/api/fontgen/{p['id']}/font.ttf", headers=tok)
    assert f.status_code == 200
    tt = TTFont(io.BytesIO(f.content))
    assert len(tt.getBestCmap()) >= 90 and tt["name"].getDebugName(1) == "Zebra Slab"
    assert client.get(f"/api/fontgen/{p['id']}/font.woff2", headers=tok).content[:4] == b"wOF2"
    # nobody else can open it
    assert client.get(f"/api/fontgen/{p['id']}", headers=H).status_code == 404
    assert client.get(f"/api/fontgen/{p['id']}", headers={**H, "X-Font-Token": "nope"}).status_code == 404
    # adjust, draw a letter, undo
    r = client.patch(f"/api/fontgen/{p['id']}", headers=tok, json={"overrides": {"width": 1.2, "weight": 10}, "name": "Zebra Wide"})
    assert r.status_code == 200 and r.json()["style"]["width"] == 1.2 and r.json()["name"] == "Zebra Wide"
    r = client.put(f"/api/fontgen/{p['id']}/glyphs/{ord('x')}", headers=tok, files={"file": ("x.png", drawing_png(), "image/png")})
    assert r.status_code == 200 and r.json()["sources"]["x"] == "drawn"
    r = client.delete(f"/api/fontgen/{p['id']}/glyphs/{ord('x')}", headers=tok)
    assert r.json()["sources"]["x"] == "generated"
    assert client.put(f"/api/fontgen/{p['id']}/glyphs/{0x416}", headers=tok,
                      files={"file": ("x.png", drawing_png(), "image/png")}).status_code == 400
    assert client.delete(f"/api/fontgen/{p['id']}", headers=tok).json()["ok"]
    assert client.get(f"/api/fontgen/{p['id']}", headers=tok).status_code == 404


def test_from_scratch_and_account(client):
    signup(client, "maker@example.com")
    r = client.post("/api/fontgen", headers=H, data={"name": "Blank", "category": "serif"})
    assert r.status_code == 200, r.text
    p = r.json()
    assert "edit_token" not in p and p["saved"] and p["counts"]["generated"] > 80 and not p["has_sample"]
    assert client.get("/api/fontgen", headers=H).json()["items"][0]["id"] == p["id"]
    # a base must be an open-licence font
    bad = client.patch(f"/api/fontgen/{p['id']}", headers=H, json={"base_family": "Arial"})
    assert bad.status_code == 400
    assert client.get("/api/fontgen/bases?q=lora", headers=H).json()["items"][0]["family"] == "Lora"
    exp = client.get("/api/account/export", headers=H).json()
    assert exp["created_fonts"][0]["name"] == "Blank"


def test_text_required_with_sample(client):
    r = client.post("/api/fontgen", headers=H, files={"file": ("s.png", sample_png(), "image/png")}, data={"text": ""})
    assert r.status_code == 400 and "Type the text" in r.json()["detail"]


def test_from_detection_and_extension_zip(client):
    limits.reset()
    det = client.post("/api/detect", headers=H, files={"file": ("s.png", sample_png(), "image/png")},
                      data={"text": "Brave Quiet Zebras"})
    assert det.status_code == 200, det.text
    r = client.post("/api/fontgen", headers=H, data={"detection_id": det.json()["id"], "name": "From detection"})
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["sample_text"] == "Brave Quiet Zebras" and p["counts"]["sample"] >= 12
    # the base must be reusable: the detected font (Roboto Slab, OFL) or another open-licence one
    assert p["base"]["licence"].lower().startswith(("ofl", "apache", "mit", "ufl", "cc0", "unlicense"))
    assert client.post("/api/fontgen", headers=H, data={"detection_id": "det_nope"}).status_code == 404
    z = client.get("/fontlens-extension.zip")
    assert z.status_code == 200 and z.headers["content-type"] == "application/zip"
    import zipfile
    names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
    assert "fontlens-extension/manifest.json" in names and "fontlens-extension/content/content.js" in names
