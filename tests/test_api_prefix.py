"""v40 phase (a): the API lives under /api/v1, the pages at /dashboard,
/upload, /whatsapp, and the pre-v40 root paths answer 308 (behind
VIDEO_UPLOAD_LEGACY_REDIRECTS, default on) so existing clients — the 41
Real Estate app, signed links already handed to WAHA — keep working.
"""
import hashlib
import os

import pytest
from fastapi.testclient import TestClient

from app.config import API_PREFIX, Settings
from app.main import create_app

KEY_VALUE = "prefix-tests-master-key"
KEY = {"X-API-Key": KEY_VALUE}
# The SPA serves /dashboard (+ nested client routes), /upload and
# /whatsapp, its hashed assets under /assets/*, and LumenStudio stays at
# /lumenstudio. "/app" + "/app/{path:path}" are 308 redirects for the
# v41-v44 preview bookmarks.
FRONT_END_PATHS = {"/", "/dashboard", "/dashboard/{path:path}", "/upload",
                   "/whatsapp", "/assets/{path:path}", "/lumenstudio",
                   "/app", "/app/{path:path}"}


def make_client(tmp_path, legacy_redirects=True, **overrides):
    settings = Settings(data_dir=tmp_path, api_key=KEY_VALUE, min_free_bytes=0,
                        legacy_redirects=legacy_redirects, **overrides)
    return TestClient(create_app(settings), follow_redirects=False)


def fake_mp4(size=4096):
    head = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
    return head + os.urandom(size - len(head))


# --------------------------------------------------------------- route guard

def _all_route_paths(app):
    """Every registered route path, descending into included routers
    (this FastAPI keeps them as one _IncludedRouter entry)."""
    def walk(routes):
        for route in routes:
            inner = getattr(route, "original_router", None)
            if inner is not None:
                yield from walk(inner.routes)
            elif getattr(route, "path", None):
                yield route.path
    return list(walk(app.routes))


@pytest.mark.parametrize("legacy_redirects", [True, False])
@pytest.mark.parametrize("disable_docs", [True, False])
def test_no_route_outside_api_prefix_health_and_pages(tmp_path, legacy_redirects, disable_docs):
    """Every registered route is under /api/v1, is /health, or is a page.
    The legacy redirects are middleware, not routes, so this holds with
    them on and off — nothing may quietly register a root API path again."""
    settings = Settings(data_dir=tmp_path, api_key=KEY_VALUE, min_free_bytes=0,
                        legacy_redirects=legacy_redirects, disable_docs=disable_docs)
    app = create_app(settings)
    paths = _all_route_paths(app)
    assert paths, "no routes registered?"
    for path in paths:
        assert (path == API_PREFIX or path.startswith(API_PREFIX + "/")
                or path == "/health" or path in FRONT_END_PATHS), path
    # the whole API really moved: 53 router routes + /api/v1/health
    api_paths = [p for p in paths if p.startswith(API_PREFIX + "/")]
    assert len(api_paths) >= 54


# --------------------------------------------------------------- prefix + health

def test_api_answers_under_the_prefix(tmp_path):
    with make_client(tmp_path) as c:
        assert c.get("/api/v1/videos", headers=KEY).status_code == 200
        data = fake_mp4()
        r = c.post("/api/v1/uploads", headers=KEY,
                   json={"filename": "clip.mp4", "size": len(data),
                         "sha256": hashlib.sha256(data).hexdigest()})
        assert r.status_code == 201, r.text


def test_health_at_root_and_under_prefix(tmp_path):
    with make_client(tmp_path) as c:
        for path in ("/health", "/api/v1/health"):
            r = c.get(path)
            assert r.status_code == 200 and r.json()["status"] == "ok"
            r = c.get(path, headers=KEY)
            assert r.status_code == 200 and "auth_required" in r.json()


def test_unknown_api_path_is_json_404_never_html(tmp_path):
    with make_client(tmp_path) as c:
        r = c.get("/api/v1/definitely-not-a-route", headers=KEY)
        assert r.status_code == 404
        assert r.headers["content-type"].startswith("application/json")
        assert r.json() == {"detail": "Not Found"}


# --------------------------------------------------------------- legacy redirects

def test_legacy_api_paths_redirect_308(tmp_path):
    with make_client(tmp_path, legacy_redirects=True) as c:
        cases = [
            ("GET", "/uploads", "/api/v1/uploads"),
            ("POST", "/uploads", "/api/v1/uploads"),
            ("GET", "/videos", "/api/v1/videos"),
            ("PATCH", "/videos/abc123", "/api/v1/videos/abc123"),
            ("DELETE", "/videos/abc123", "/api/v1/videos/abc123"),
            ("POST", "/whatsapp/send", "/api/v1/whatsapp/send"),
            ("POST", "/whatsapp/send-text", "/api/v1/whatsapp/send-text"),
            ("GET", "/whatsapp/groups", "/api/v1/whatsapp/groups"),
            ("GET", "/whatsapp/queue", "/api/v1/whatsapp/queue"),
            ("GET", "/whatsapp/queue/stream", "/api/v1/whatsapp/queue/stream"),
            ("GET", "/logs", "/api/v1/logs"),
            ("POST", "/tiktok/profile", "/api/v1/tiktok/profile"),
            ("GET", "/tiktok/thumbnail?url=https%3A%2F%2Fx.tiktokcdn.com%2Fa.jpg",
             "/api/v1/tiktok/thumbnail?url=https%3A%2F%2Fx.tiktokcdn.com%2Fa.jpg"),
            ("GET", "/extracts", "/api/v1/extracts"),
            # a signed download link keeps its signature in the query string
            ("GET", "/videos/abc123/download?exp=9999999999&sig=deadbeef",
             "/api/v1/videos/abc123/download?exp=9999999999&sig=deadbeef"),
            ("HEAD", "/videos/abc123/download?exp=9999999999&sig=deadbeef",
             "/api/v1/videos/abc123/download?exp=9999999999&sig=deadbeef"),
        ]
        for method, path, want in cases:
            r = c.request(method, path, headers=KEY)
            assert r.status_code == 308, (method, path, r.status_code)
            assert r.headers["location"] == want, (method, path)


def test_legacy_redirect_preserves_method_and_body(tmp_path):
    """308 (not 302/303): a POST through the old path still creates the
    upload — this is what keeps the real-estate app working."""
    settings = Settings(data_dir=tmp_path, api_key=KEY_VALUE, min_free_bytes=0)
    with TestClient(create_app(settings)) as c:  # follows redirects
        data = fake_mp4()
        r = c.post("/uploads", headers=KEY,
                   json={"filename": "clip.mp4", "size": len(data),
                         "sha256": hashlib.sha256(data).hexdigest()})
        assert r.status_code == 201, r.text
        assert r.json()["upload_id"]


def test_legacy_paths_404_when_redirects_off(tmp_path):
    with make_client(tmp_path, legacy_redirects=False) as c:
        for method, path in [("GET", "/uploads"), ("POST", "/whatsapp/send"),
                             ("GET", "/whatsapp/queue/stream"),
                             ("GET", "/v1/front-end/dashboard")]:
            r = c.request(method, path, headers=KEY)
            assert r.status_code == 404, (method, path, r.status_code)
        # the new paths are unaffected
        assert c.get("/api/v1/videos", headers=KEY).status_code == 200
        assert c.get("/dashboard").status_code == 200


def test_unknown_legacy_lookalikes_do_not_redirect(tmp_path):
    """Only known legacy paths redirect; lookalikes 404 as before, and the
    bare /whatsapp is the setup page, never an API redirect."""
    with make_client(tmp_path, legacy_redirects=True) as c:
        assert c.get("/videosXYZ", headers=KEY).status_code == 404
        assert c.get("/uploads/abc123/bogus", headers=KEY).status_code == 404
        r = c.get("/whatsapp")
        assert r.status_code == 200 and "text/html" in r.headers["content-type"]


# --------------------------------------------------------------- pages

def test_pages_at_new_paths_and_root_redirect(tmp_path):
    with make_client(tmp_path) as c:
        for path in ("/dashboard", "/upload", "/whatsapp", "/lumenstudio"):
            r = c.get(path)
            assert r.status_code == 200, path
            assert "text/html" in r.headers["content-type"]
            assert "content-security-policy" in r.headers
        r = c.get("/")
        assert r.status_code == 307 and r.headers["location"] == "/dashboard"


def test_legacy_page_paths_redirect(tmp_path):
    with make_client(tmp_path, legacy_redirects=True) as c:
        for old, new in [("/v1/front-end/dashboard", "/dashboard"),
                         ("/v1/front-end/upload", "/upload"),
                         ("/v1/front-end/whatsapp", "/whatsapp"),
                         ("/v1/front-end/lumenstudio", "/lumenstudio")]:
            r = c.get(old)
            assert r.status_code == 308 and r.headers["location"] == new, old


def test_built_spa_calls_the_new_prefix(tmp_path):
    """The shipped SPA talks to /api/v1 directly, not via redirects, and
    its nav links point at the real page paths."""
    import re
    with make_client(tmp_path) as c:
        html = c.get("/dashboard").text
        m = re.search(r'<script[^>]+src="(/assets/[^"]+\.js)"', html)
        assert m, html[:500]
        bundle = c.get(m.group(1)).text
        assert "/api/v1" in bundle
        assert "/v1/front-end" not in bundle
        assert '"/upload"' in bundle and '"/whatsapp"' in bundle
        assert '"/dashboard/videos"' in bundle
