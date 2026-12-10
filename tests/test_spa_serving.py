"""v45 phase (f): the TypeScript SPA serves the real page paths.

The migration is complete: frontend/ (TypeScript + React Router) builds
to app/web/dist/ (index.html + hashed assets) and serves /dashboard
(with its six nested views), /upload and /whatsapp under a strict CSP
(no unsafe-inline/eval — the SPA uses zero inline styles; only the
narrow 'wasm-unsafe-eval' for the upload hash worker). Refreshing a
client route returns index.html; unknown /api/v1/* still answers JSON
404, never HTML. The v41-v44 preview paths under /app 308 to the real
paths so preview bookmarks keep working. LumenStudio stays a
hand-written page at /lumenstudio with its nonce CSP.
"""
import re

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import SPA_DIR, WEB_DIR, _serve_spa_asset, create_app

KEY = {"X-API-Key": "spa-serving-master-key"}


def make_client(tmp_path):
    settings = Settings(data_dir=tmp_path, api_key="spa-serving-master-key",
                        min_free_bytes=0)
    return TestClient(create_app(settings), follow_redirects=False)


def test_spa_index_at_real_paths_with_strict_csp(tmp_path):
    with make_client(tmp_path) as c:
        for path in ("/dashboard", "/upload", "/whatsapp"):
            r = c.get(path)
            assert r.status_code == 200, path
            assert "text/html" in r.headers["content-type"]
            assert r.headers["cache-control"] == "no-cache"
            csp = r.headers["content-security-policy"]
            assert "script-src 'self' 'wasm-unsafe-eval'" in csp
            assert "worker-src 'self'" in csp
            assert "style-src 'self' https://fonts.googleapis.com" in csp
            assert "unsafe-inline" not in csp
            assert "'unsafe-eval'" not in csp
            assert "nonce-" not in csp
            # built with base /: the bundle is an external hashed asset
            assert re.search(r'<script[^>]+src="/assets/[^"]+\.js"', r.text), r.text[:500]
            assert "/app/assets/" not in r.text


def test_spa_fallback_on_client_routes(tmp_path):
    """A refresh on a client-side route returns index.html, not a 404."""
    with make_client(tmp_path) as c:
        index = c.get("/dashboard").text
        for path in ("/dashboard/videos", "/dashboard/videos?status=complete",
                     "/dashboard/queue", "/dashboard/contacts",
                     "/dashboard/thumbnails", "/dashboard/dispatcher",
                     "/dashboard/anything/at/all"):
            r = c.get(path)
            assert r.status_code == 200, path
            assert r.text == index, path


def test_spa_assets_are_immutable_and_missing_ones_404(tmp_path):
    assets = sorted(p.name for p in (SPA_DIR / "assets").iterdir() if p.is_file())
    assert assets, "dist/assets is empty — build frontend first"
    with make_client(tmp_path) as c:
        r = c.get(f"/assets/{assets[0]}")
        assert r.status_code == 200
        assert "immutable" in r.headers["cache-control"]
        r = c.get("/assets/definitely-not-a-real-asset.js")
        assert r.status_code == 404
        assert r.headers["content-type"].startswith("application/json")


def test_spa_asset_path_cannot_escape_dist():
    """Traversal out of dist/assets is a 404, never a file read."""
    for path in ("../index.html", "../../main.py", "%2e%2e/index.html",
                 "assets/../index.html"):
        r = _serve_spa_asset(path)
        assert r.status_code == 404, path


def test_preview_paths_redirect_308_to_real_paths(tmp_path):
    """v41-v44 preview bookmarks under /app keep working."""
    with make_client(tmp_path) as c:
        cases = [
            ("/app", "/dashboard"),
            ("/app/", "/dashboard"),
            ("/app/dashboard", "/dashboard"),
            ("/app/dashboard/videos?status=complete",
             "/dashboard/videos?status=complete"),
            ("/app/dashboard/queue", "/dashboard/queue"),
            ("/app/upload", "/upload"),
            ("/app/whatsapp", "/whatsapp"),
        ]
        for old, new in cases:
            r = c.get(old)
            assert r.status_code == 308, old
            assert r.headers["location"] == new, old


def test_api_404_stays_json_never_html(tmp_path):
    with make_client(tmp_path) as c:
        r = c.get("/api/v1/definitely-not-a-route", headers=KEY)
        assert r.status_code == 404
        assert r.headers["content-type"].startswith("application/json")
        assert r.json() == {"detail": "Not Found"}


def test_lumenstudio_stays_hand_written_with_nonce_csp(tmp_path):
    """LumenStudio was never part of the migration: same file, same
    per-response nonce CSP, no SPA shell."""
    assert (WEB_DIR / "lumenstudio.html").is_file()
    with make_client(tmp_path) as c:
        first = c.get("/lumenstudio")
        assert first.status_code == 200
        assert '<div id="root"></div>' not in first.text
        assert 'id="sidebar"' not in first.text
        csp = first.headers["content-security-policy"]
        nonce = csp.split("'nonce-")[1].split("'")[0]
        assert f'<script nonce="{nonce}"' in first.text
        assert "fonts.googleapis.com" in csp
        second = c.get("/lumenstudio")   # a fresh nonce on every response
        assert second.headers["content-security-policy"] != csp
