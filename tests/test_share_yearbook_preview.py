"""A Yearbook link's preview card: the picture the owner's browser uploads,
the public picture route, and the Open Graph tags on /share/<token>.

The picture is untrusted input (owner only, own live link, the snapshot it
was drawn from, size cap, exact size, re-encoded); refresh, revoke, expiry
and user deletion take it away; the tags come from the frozen payload only
and never differ for a dead token or another kind. Every title and series
here is invented.
"""
import io
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image, PngImagePlugin
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from starlette.testclient import TestClient

from backend.core.config import settings
from backend.core.database import get_db
from backend.models.audit_log import AuditLog
from backend.models.library import SavedFilter, ShareLink
from backend.models.user import User
from backend.services import yearbook_offer as yo
from tests.test_share_yearbook import URL, _a_year, _public
from tests.test_yearbook import SECRET, Y, _book, _member, _read_evenings, _year_with_a_private_series

pytestmark = pytest.mark.usefixtures("in_season")

PREVIEW = f"{URL}/preview"
INDEX = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="description" content="Self-hosted ebook library" />
    <title>Tome</title>
    <script>var x = 1</script>
  </head>
  <body><div id="root"></div></body>
</html>
"""


@pytest.fixture()
def page_client(tmp_path, db, admin_user):
    """The app with a built frontend (an index.html of the real shape)."""
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(INDEX)
    from backend.main import create_app

    app = create_app(frontend_dist=dist)

    def override_get_db():
        yield db

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as c:
        c.headers["Authorization"] = f"Bearer {admin_user[1]}"
        yield c
    app.dependency_overrides.clear()


def _png(size=(1200, 630), color=(40, 60, 90), fmt="PNG", **save) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, fmt, **save)
    return out.getvalue()


def _put(client, data: bytes, snapshot: str, ctype="image/png", headers=None, year=Y):
    return client.put(f"/api/stats/yearbook/{year}/share/preview",
                      params={"snapshot": snapshot, "tz_offset": 0},
                      content=data, headers={"Content-Type": ctype, **(headers or {})})


def _link_with_picture(client, make_book, db, uid, **create):
    _a_year(make_book, db, uid)
    link = client.post(URL, json={"tz_offset": 0, **create}).json()
    r = _put(client, _png(), link["snapshot_at"])
    assert r.status_code == 200, r.text
    return r.json()


def _card(client, token):
    return client.get(f"/api/share/{token}/card.jpg", headers={"Authorization": ""})


def _page(client, token, **headers):
    return client.get(f"/share/{token}", headers={"Authorization": "", **headers})


# ── Upload ───────────────────────────────────────────────────────────────────

def test_upload_stores_a_reencoded_jpeg_and_serves_it(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    link = _link_with_picture(client, make_book, db, user.id)
    card = link["card"]
    assert (card["title"], card["description"]) == (f"Yearbook {Y}", f"4 hours of reading and 1 book read in {Y}.")
    pv = card["image"]
    assert pv["width"] == 1200 and pv["height"] == 630
    assert pv["url"].startswith(f"/api/share/{link['token']}/card.jpg?v=")
    assert client.get(URL).json()["card"] == card

    r = _card(client, link["token"])
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"
    assert r.headers["cache-control"] == "no-cache"
    assert "noindex" in r.headers["x-robots-tag"]
    assert r.headers["x-content-type-options"] == "nosniff"
    im = Image.open(io.BytesIO(r.content))
    assert (im.format, im.size, im.mode) == ("JPEG", (1200, 630), "RGB")
    version = pv["url"].split("v=")[1]
    assert r.headers["etag"] == f'"{version}"'
    # Same bytes: a 304 on revalidation; the version query changes nothing.
    again = client.get(f"/api/share/{link['token']}/card.jpg?v=whatever",
                       headers={"Authorization": "", "If-None-Match": r.headers["etag"]})
    assert again.status_code == 304 and again.content == b""

    acts = [a.action for a in db.query(AuditLog).filter(AuditLog.resource_type == "yearbook")]
    assert acts == ["share_link.created", "share_link.preview_set"]


def test_metadata_is_stripped_by_the_reencode(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    _a_year(make_book, db, user.id)
    link = client.post(URL, json={}).json()

    exif = Image.Exif()
    exif[0x010E] = "hidden-exif-description"
    exif[0x013B] = "hidden-exif-artist"
    jpeg = _png(fmt="JPEG", exif=exif.tobytes(), quality=95)
    assert b"hidden-exif-description" in jpeg
    assert _put(client, jpeg, link["snapshot_at"], "image/jpeg").status_code == 200
    body = _card(client, link["token"]).content
    assert b"hidden-exif" not in body and b"Exif" not in body
    assert not Image.open(io.BytesIO(body)).getexif()

    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", "hidden-png-text")
    rgba = io.BytesIO()
    Image.new("RGBA", (1200, 630), (255, 0, 0, 0)).save(rgba, "PNG", pnginfo=info)
    assert b"hidden-png-text" in rgba.getvalue()
    assert _put(client, rgba.getvalue(), link["snapshot_at"]).status_code == 200
    body = _card(client, link["token"]).content
    assert b"hidden-png-text" not in body
    # Transparent pixels land on the story's dark stage, not on black or white.
    px = Image.open(io.BytesIO(body)).convert("RGB").getpixel((600, 300))
    assert all(abs(a - b) <= 3 for a, b in zip(px, (12, 11, 10)))


def _icc() -> bytes:
    from PIL import ImageCms
    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def _with_metadata(fmt: str) -> bytes:
    """A 1200x630 picture in ``fmt`` carrying every kind of metadata the
    format can hold, each with a SECRET- marker."""
    out = io.BytesIO()
    im = Image.new("RGB", (1200, 630), (40, 60, 90))
    exif = Image.Exif()
    exif[0x010E] = "SECRET-EXIF"
    xmp = b'<x:xmpmeta xmlns:x="adobe:ns:meta/">SECRET-XMP</x:xmpmeta>'
    if fmt == "JPEG":
        im.save(out, "JPEG", quality=95, comment=b"SECRET-COM", exif=exif.tobytes(),
                icc_profile=_icc(), xmp=xmp)
    elif fmt == "PNG":
        info = PngImagePlugin.PngInfo()
        info.add_text("Comment", "SECRET-PNGTEXT")
        info.add_itxt("XML:com.adobe.xmp", xmp.decode())
        im.save(out, "PNG", pnginfo=info, icc_profile=_icc(), exif=exif.tobytes())
    else:
        im.save(out, "WEBP", quality=95, exif=exif.tobytes(), icc_profile=_icc(), xmp=xmp)
    return out.getvalue()


@pytest.mark.parametrize("fmt,ctype", [("JPEG", "image/jpeg"), ("PNG", "image/png"), ("WEBP", "image/webp")])
def test_the_stored_picture_is_pixels_only(client: TestClient, db: Session, admin_user, make_book, fmt, ctype):
    """A JPEG comment survived the re-encode (``im.info`` was carried over).
    The stored picture has no comment, EXIF, ICC or XMP from any input."""
    user, _ = admin_user
    _a_year(make_book, db, user.id)
    link = client.post(URL, json={}).json()
    data = _with_metadata(fmt)
    assert b"SECRET-" in data
    assert _put(client, data, link["snapshot_at"], ctype).status_code == 200
    body = _card(client, link["token"]).content
    assert b"SECRET-" not in body
    out = Image.open(io.BytesIO(body))
    assert out.format == "JPEG"
    for key in ("comment", "exif", "icc_profile", "xmp", "XML:com.adobe.xmp", "Comment", "dpi"):
        assert key not in out.info, key
    assert not out.getexif()
    assert b"Exif" not in body and b"ICC_PROFILE" not in body and b"http://ns.adobe.com/xap" not in body


def test_the_stored_picture_is_capped(client: TestClient, db: Session, admin_user, make_book):
    """A picture of noise is stored at a lower quality, under the cap, or
    refused when even the lowest quality is over it."""
    import os

    from backend.api.share import YEARBOOK_PREVIEW_STORED_MAX_BYTES
    user, _ = admin_user
    _a_year(make_book, db, user.id)
    link = client.post(URL, json={}).json()
    noise = io.BytesIO()
    Image.frombytes("RGB", (1200, 630), os.urandom(1200 * 630 * 3)).save(noise, "JPEG", quality=95)
    assert len(noise.getvalue()) <= 1024 * 1024
    r = _put(client, noise.getvalue(), link["snapshot_at"], "image/jpeg")
    if r.status_code == 200:
        assert len(_card(client, link["token"]).content) <= YEARBOOK_PREVIEW_STORED_MAX_BYTES
    else:
        assert r.status_code == 413
    # Grey noise does not compress enough at any quality: refused, nothing stored.
    grey = io.BytesIO()
    Image.frombytes("L", (1200, 630), os.urandom(1200 * 630)).convert("RGB").save(grey, "JPEG", quality=95)
    link = client.post(f"{URL}/refresh", json={}).json()
    assert _put(client, grey.getvalue(), link["snapshot_at"], "image/jpeg").status_code == 413
    assert db.get(ShareLink, db.query(ShareLink.id).filter(ShareLink.year == Y).scalar()).preview_jpeg is None


@pytest.mark.parametrize("data,ctype,status", [
    (b"", "image/png", 422),
    (b"<html><script>alert(1)</script></html>", "text/html", 422),
    (b'<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630"/>', "image/svg+xml", 422),
    (b"GIF89a" + b"\x00" * 64, "image/gif", 422),
    ("gif", "image/gif", 422),
    ("tiff", "image/tiff", 422),
    ("truncated", "image/png", 422),
    ("small", "image/png", 422),
    ("tall", "image/png", 422),
    ("huge-canvas", "image/png", 422),
])
def test_upload_must_be_an_image_of_the_right_size(client: TestClient, db: Session, admin_user,
                                                  make_book, data, ctype, status):
    user, _ = admin_user
    _a_year(make_book, db, user.id)
    link = client.post(URL, json={}).json()
    if data == "gif":
        data = _png(fmt="GIF")
    elif data == "tiff":
        data = _png(fmt="TIFF", compression="tiff_lzw")
    elif data == "truncated":
        data = _png()[:400]
    elif data == "small":
        data = _png(size=(600, 315))
    elif data == "tall":
        data = _png(size=(630, 1200))
    elif data == "huge-canvas":
        data = _png(size=(4000, 2100), color=(0, 0, 0))
    r = _put(client, data, link["snapshot_at"], ctype)
    assert r.status_code == status, r.text
    assert client.get(URL).json()["card"]["image"] is None
    assert _card(client, link["token"]).status_code == 404


def test_upload_is_capped(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    _a_year(make_book, db, user.id)
    link = client.post(URL, json={}).json()
    # Over the cap by declared length, and by a body that is really that long.
    big = _png() + b"\x00" * (1024 * 1024)
    assert _put(client, big, link["snapshot_at"]).status_code == 413

    def chunks():
        for _ in range(17):
            yield b"\x00" * 65536
    r = client.put(PREVIEW, params={"snapshot": link["snapshot_at"]}, content=chunks(),
                   headers={"Content-Type": "image/png"})
    assert r.status_code == 413
    assert client.get(URL).json()["card"]["image"] is None


def test_upload_needs_the_owner_and_their_link(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    _a_year(make_book, db, user.id)
    link = client.post(URL, json={}).json()
    snap = link["snapshot_at"]

    assert _put(client, _png(), snap, headers={"Authorization": ""}).status_code == 401
    # Another reader has no link for this year: not theirs to decorate.
    _other, hdr = _member(db, "previewstranger")
    assert _put(client, _png(), snap, headers=hdr).status_code == 404
    # No link for that year at all.
    assert _put(client, _png(), snap, year=Y - 1).status_code == 404
    assert client.get(URL).json()["card"]["image"] is None


def test_upload_must_match_the_stored_snapshot(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    _a_year(make_book, db, user.id)
    link = client.post(URL, json={}).json()
    assert _put(client, _png(), "2020-01-01T00:00:00Z").status_code == 409
    refreshed = client.post(f"{URL}/refresh", json={}).json()
    if refreshed["snapshot_at"] != link["snapshot_at"]:
        # Drawn from the copy before the refresh: refused.
        assert _put(client, _png(), link["snapshot_at"]).status_code == 409
    assert _put(client, _png(), refreshed["snapshot_at"]).status_code == 200


def test_upload_on_an_expired_link_is_refused(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    _a_year(make_book, db, user.id)
    link = client.post(URL, json={"expires_in_days": 1}).json()
    row = db.query(ShareLink).filter_by(token=link["token"]).one()
    row.expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.commit()
    assert _put(client, _png(), link["snapshot_at"]).status_code == 409


def test_a_guest_answers_as_for_creating(client: TestClient, db: Session, admin_user, make_book):
    """The gate is the existing one: whoever may create a link may give it a
    picture (a guest today, see test_the_gate_is_the_one_of_the_other_kinds)."""
    from backend.core.security import create_access_token, hash_password
    guest = User(username="previewguest", email="previewguest@example.com",
                 hashed_password=hash_password("password123"), is_active=True, is_admin=False,
                 role="guest", must_change_password=False)
    db.add(guest)
    db.flush()
    hdr = {"Authorization": f"Bearer {create_access_token(subject=guest.id)}"}
    _a_year(make_book, db, guest.id)
    made = client.post(URL, json={}, headers=hdr)
    assert made.status_code == 201
    assert _put(client, _png(), made.json()["snapshot_at"], headers=hdr).status_code == 200


# ── Taken away ───────────────────────────────────────────────────────────────

def test_refresh_removes_the_old_picture(page_client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    link = _link_with_picture(page_client, make_book, db, user.id)
    assert "og:image" in _page(page_client, link["token"]).text

    r = page_client.post(f"{URL}/refresh", json={})
    assert r.status_code == 200 and r.json()["card"]["image"] is None
    row = db.query(ShareLink).filter_by(token=link["token"]).one()
    db.refresh(row)
    assert row.preview_jpeg is None and row.preview_version is None
    assert _card(page_client, link["token"]).status_code == 404
    page = _page(page_client, link["token"]).text
    assert "og:image" not in page and 'content="summary"' in page

    # The picture drawn from the new copy puts one back, under a new address.
    again = _put(page_client, _png(color=(90, 40, 40)), r.json()["snapshot_at"]).json()
    assert again["card"]["image"]["url"] != link["card"]["image"]["url"]
    assert again["card"]["image"]["url"] in _page(page_client, link["token"]).text


def test_revoke_removes_the_picture(client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    link = _link_with_picture(client, make_book, db, user.id)
    assert client.delete(URL).json() == {"ok": True}
    assert _card(client, link["token"]).status_code == 404
    assert db.query(ShareLink).filter_by(token=link["token"]).count() == 0

    # From the Settings overview as well.
    link = client.post(URL, json={}).json()
    assert _put(client, _png(), link["snapshot_at"]).status_code == 200
    row_id = [r["id"] for r in client.get("/api/share-links").json() if r["kind"] == "yearbook"][0]
    assert client.delete(f"/api/share-links/{row_id}").status_code == 200
    assert _card(client, link["token"]).status_code == 404
    assert db.execute(text("SELECT count(*) FROM share_links WHERE preview_jpeg IS NOT NULL")).scalar() == 0


def test_deleting_the_owner_removes_the_picture(client: TestClient, db: Session, admin_user, make_book):
    member, hdr = _member(db, "previewleaver")
    b = _book(make_book, "Short Stay", words=50_000)
    _read_evenings(db, member.id, b.id, datetime(Y, 8, 1, 20, 0), 2)
    link = client.post(URL, json={}, headers=hdr).json()
    assert _put(client, _png(), link["snapshot_at"], headers=hdr).status_code == 200
    assert _card(client, link["token"]).status_code == 200
    assert client.delete(f"/api/users/{member.id}").status_code == 204
    assert _card(client, link["token"]).status_code == 404
    assert db.execute(text("SELECT count(*) FROM share_links WHERE preview_jpeg IS NOT NULL")).scalar() == 0


def test_expiry_removes_the_picture(page_client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    link = _link_with_picture(page_client, make_book, db, user.id, expires_in_days=7)
    row = db.query(ShareLink).filter_by(token=link["token"]).one()
    row.expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.commit()
    gone = _card(page_client, link["token"])
    assert gone.status_code == 404
    assert gone.json() == _public(page_client, "no-such-token").json()
    db.expire_all()
    row = db.query(ShareLink).filter_by(token=link["token"]).one()
    assert row.preview_version is None
    assert db.execute(text("SELECT preview_jpeg FROM share_links WHERE id = :i"), {"i": row.id}).scalar() is None
    assert "og:" not in _page(page_client, link["token"]).text


def test_startup_drops_pictures_of_expired_links(tmp_path: Path):
    import backend.main  # noqa: F401  registers every model
    from backend.core.database import Base
    from backend.main import drop_expired_share_previews

    eng = create_engine(f"sqlite:///{tmp_path / 'sweep.db'}")
    Base.metadata.create_all(bind=eng)
    with Session(eng) as s:
        owner = User(username="sweeper", email="sweeper@example.com", hashed_password="x",
                     is_active=True, is_admin=True, role="admin", must_change_password=False)
        s.add(owner)
        s.flush()
        now = datetime.utcnow()
        for tok, year, exp in (("sweep-expired-000001", 2024, now - timedelta(days=1)),
                               ("sweep-live-000000001", 2025, now + timedelta(days=1)),
                               ("sweep-never-00000001", 2026, None)):
            s.add(ShareLink(token=tok, owner_id=owner.id, year=year, payload_json="{}", snapshot_at=now,
                            expires_at=exp, preview_jpeg=b"jpeg", preview_version="abcd"))
        s.commit()
    drop_expired_share_previews(eng)
    with eng.connect() as conn:
        rows = dict(conn.execute(text("SELECT token, preview_jpeg FROM share_links")).fetchall())
    assert rows == {"sweep-expired-000001": None, "sweep-live-000000001": b"jpeg",
                    "sweep-never-00000001": b"jpeg"}
    eng.dispose()


# ── The page's tags ──────────────────────────────────────────────────────────

def test_the_tags_of_a_live_link(page_client: TestClient, db: Session, admin_user, make_book, monkeypatch):
    user, _ = admin_user
    monkeypatch.setattr(settings, "public_url", "https://tome.example.org/")
    link = _link_with_picture(page_client, make_book, db, user.id)
    tok, img = link["token"], link["card"]["image"]["url"]
    r = _page(page_client, tok, **{"User-Agent": "facebookexternalhit/1.1"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert "noindex" in r.headers["x-robots-tag"]
    assert "content-security-policy" in r.headers
    line = f"4 hours of reading and 1 book read in {Y}."
    expected = "\n".join([
        '    <meta name="robots" content="noindex, nofollow" />',
        '    <meta property="og:type" content="website" />',
        '    <meta property="og:site_name" content="Tome" />',
        f'    <meta property="og:title" content="Yearbook {Y}" />',
        f'    <meta property="og:description" content="{line}" />',
        f'    <meta property="og:url" content="https://tome.example.org/share/{tok}" />',
        f'    <meta property="og:image" content="https://tome.example.org{img}" />',
        '    <meta property="og:image:type" content="image/jpeg" />',
        '    <meta property="og:image:width" content="1200" />',
        '    <meta property="og:image:height" content="630" />',
        f'    <meta property="og:image:alt" content="Summary card of a reader&#x27;s Yearbook {Y}" />',
        '    <meta name="twitter:card" content="summary_large_image" />',
        f'    <meta name="twitter:title" content="Yearbook {Y}" />',
        f'    <meta name="twitter:description" content="{line}" />',
        f'    <meta name="twitter:image" content="https://tome.example.org{img}" />',
        f'    <meta name="twitter:image:alt" content="Summary card of a reader&#x27;s Yearbook {Y}" />',
    ])
    assert expected + "\n  </head>" in r.text
    assert f"<title>Yearbook {Y}</title>" in r.text and "<title>Tome</title>" not in r.text
    assert f'<meta name="description" content="{line}" />' in r.text
    assert "Self-hosted ebook library" not in r.text
    # The rest of the page is the app's page, unchanged.
    assert r.text.count("<script>var x = 1</script>") == 1 and '<div id="root"></div>' in r.text


def test_the_origin_follows_the_proxy_and_is_escaped(page_client: TestClient, db: Session, admin_user,
                                                    make_book, monkeypatch):
    user, _ = admin_user
    monkeypatch.setattr(settings, "public_url", None)
    link = _link_with_picture(page_client, make_book, db, user.id)
    tok = link["token"]
    plain = _page(page_client, tok).text
    assert f'content="http://testserver/share/{tok}"' in plain
    proxied = _page(page_client, tok, **{"X-Forwarded-Proto": "https"}).text
    assert f'content="https://testserver/share/{tok}"' in proxied
    assert f'content="https://testserver/api/share/{tok}/card.jpg?v=' in proxied

    # Whatever is inserted is escaped (an odd configured origin stands in
    # for any value).
    monkeypatch.setattr(settings, "public_url", 'https://tome.example.org/a&b"<x>')
    odd = _page(page_client, tok).text
    assert 'content="https://tome.example.org/a&amp;b&quot;&lt;x&gt;/share/' in odd
    assert '"<x>' not in odd


def test_no_picture_means_a_summary_card(page_client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    _a_year(make_book, db, user.id)
    link = page_client.post(URL, json={}).json()
    page = _page(page_client, link["token"]).text
    assert f'<meta property="og:title" content="Yearbook {Y}" />' in page
    assert '<meta name="twitter:card" content="summary" />' in page
    assert "og:image" not in page and "twitter:image" not in page


def test_every_other_answer_is_the_plain_page(page_client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    plain = page_client.get("/some/app/route")
    assert plain.status_code == 200 and plain.text == INDEX

    b = _a_year(make_book, db, user.id)
    shelf = SavedFilter(name="Lantern Shelf", owner_id=user.id, params="{}")
    db.add(shelf)
    db.flush()
    tokens = {
        "book": page_client.post(f"/api/books/{b.id}/share").json()["token"],
        "series": page_client.post("/api/series/Lantern Road/share").json()["token"],
        "shelf": page_client.post(f"/api/shelves/{shelf.id}/share").json()["token"],
        "unknown": "no-such-token-at-all",
        "too-long": "x" * 300,
    }
    # A Yearbook link of another year that expired, and one revoked.
    expired = _link_with_picture(page_client, make_book, db, user.id)
    row = db.query(ShareLink).filter_by(token=expired["token"]).one()
    row.expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.commit()
    tokens["expired"] = expired["token"]
    other, hdr = _member(db, "previewrevoker")
    ob = _book(make_book, "Quiet Harbour", words=50_000)
    _read_evenings(db, other.id, ob.id, datetime(Y, 8, 1, 20, 0), 2)
    revoked = page_client.post(URL, json={}, headers=hdr).json()["token"]
    assert page_client.delete(URL, headers=hdr).status_code == 200
    tokens["revoked"] = revoked

    for kind, tok in tokens.items():
        r = _page(page_client, tok)
        assert r.status_code == 200, kind
        assert r.text == INDEX, kind
        assert "noindex" in r.headers["x-robots-tag"], kind


def test_a_private_series_never_reaches_the_tags(page_client: TestClient, db: Session, admin_user, make_book):
    user, _ = admin_user
    _year_with_a_private_series(make_book, db, user.id)
    link = page_client.post(URL, json={"private": [SECRET]}).json()
    assert _put(page_client, _png(), link["snapshot_at"]).status_code == 200
    page = _page(page_client, link["token"]).text
    head = page.split("</head>")[0]
    for word in (SECRET, "Whisper", "Velvet", "Cipher", "Harbor", "testadmin"):
        assert word not in head, word
    assert f'content="Yearbook {Y}"' in head


def test_the_description_line():
    from backend.api.share import yearbook_description as line
    assert line(2025, {"totals": {"seconds": 73 * 3600 + 1700}, "finished": {"count": 12},
                       "range": {"is_current": False}}) == "73 hours of reading and 12 books read in 2025."
    assert line(2026, {"totals": {"seconds": 1_123_200}, "finished": {"count": 1},
                       "range": {"is_current": True}}) == "312 hours of reading and 1 book read in 2026 so far."
    assert line(2026, {"totals": {"seconds": 5400}, "finished": {"count": 0},
                       "range": {"is_current": False}}) == "2 hours of reading in 2026."
    assert line(2026, {"totals": {"seconds": 3599 * 1000}, "finished": {"count": 1500}}) == \
        "1,000 hours of reading and 1,500 books read in 2026."
    assert line(2026, {"totals": {"seconds": 600}}) == "Under an hour of reading in 2026."
    assert line(2026, {"finished": {"count": 3}}) == "3 books read in 2026."
    assert line(2026, {"totals": {"seconds": "<b>"}, "finished": {"count": True}}) == \
        "A reader's year in books, 2026."
    # No book read: never "0 books read"; the books started instead, when there are any.
    assert line(2026, {"totals": {"seconds": 5 * 3600, "books_started": 1}, "finished": None,
                       "range": {"is_current": True}}) == "5 hours of reading and 1 book started in 2026 so far."
    assert line(2026, {"totals": {"seconds": 5 * 3600, "books_started": 3}, "finished": {"count": 0}}) == \
        "5 hours of reading and 3 books started in 2026."
    assert line(2026, {"totals": {"seconds": 5 * 3600, "books_started": 0}}) == "5 hours of reading in 2026."
    # With a book read, the started count stays out.
    assert line(2026, {"totals": {"seconds": 5 * 3600, "books_started": 4}, "finished": {"count": 2}}) == \
        "5 hours of reading and 2 books read in 2026."


# ── Season ───────────────────────────────────────────────────────────────────

def test_the_upload_follows_the_season_and_serving_does_not(page_client: TestClient, db: Session, admin_user,
                                                            make_book, yearbook_day):
    user, _ = admin_user
    link = _link_with_picture(page_client, make_book, db, user.id)
    yo.reset_cache()
    yearbook_day(date(2026, 6, 15))
    r = _put(page_client, _png(color=(1, 2, 3)), link["snapshot_at"])
    assert r.status_code == 403 and r.json()["reason"] == "out_of_season"
    # The link made in season keeps its picture and its tags all year.
    assert _card(page_client, link["token"]).status_code == 200
    page = _page(page_client, link["token"]).text
    assert link["card"]["image"]["url"] in page and "summary_large_image" in page
    yo.reset_cache()


# ── Classic interface ────────────────────────────────────────────────────────

@pytest.fixture()
def classic_client(tmp_path, db, admin_user):
    """The app serving the classic bundle (``TOME_UI=classic``)."""
    dist = tmp_path / "dist-classic"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(INDEX)
    from backend.main import create_app

    app = create_app(frontend_dist=dist)

    def override_get_db():
        yield db

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as c:
        c.headers["Authorization"] = f"Bearer {admin_user[1]}"
        yield c
    app.dependency_overrides.clear()


def test_classic_shows_a_plain_page_for_a_yearbook_link(classic_client: TestClient, db: Session, admin_user,
                                                        make_book):
    """The classic share page predates the Yearbook and cannot draw it: a live
    Yearbook link gets a plain page with the preview tags, and every other
    link still gets the classic app."""
    user, _ = admin_user
    b = _a_year(make_book, db, user.id)
    link = classic_client.post(URL, json={}).json()
    r = _page(classic_client, link["token"])
    assert r.status_code == 200
    assert r.text != INDEX and 'id="root"' not in r.text
    assert f"<title>Yearbook {Y}</title>" in r.text
    assert "classic" in r.text and "cannot be shown" in r.text
    assert f'<meta property="og:title" content="Yearbook {Y}" />' in r.text
    assert "<script" not in r.text
    assert "noindex" in r.headers["x-robots-tag"]

    book = classic_client.post(f"/api/books/{b.id}/share").json()["token"]
    for tok in (book, "no-such-token-at-all"):
        assert _page(classic_client, tok).text == INDEX


def test_head_answers_like_get_without_a_body(page_client: TestClient, db: Session, admin_user, make_book):
    """Some link preview crawlers send HEAD before GET; it was a 405."""
    user, _ = admin_user
    link = _link_with_picture(page_client, make_book, db, user.id)
    token = link["token"]
    for path in (f"/share/{token}", f"/api/share/{token}/card.jpg", "/share/no-such-token"):
        plain = {"Authorization": "", "Accept-Encoding": "identity"}
        got = page_client.get(path, headers=plain)
        head = page_client.head(path, headers=plain)
        assert got.status_code == 200, path
        assert head.status_code == 200, (path, head.status_code)
        assert head.content == b""
        for h in ("content-type", "content-length", "cache-control", "x-robots-tag", "etag"):
            assert head.headers.get(h) == got.headers.get(h), (path, h)
    # A gone link answers HEAD with the same 404 as GET.
    assert page_client.head("/api/share/no-such-token/card.jpg", headers={"Authorization": ""}).status_code == 404
