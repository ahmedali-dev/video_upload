import hashlib
import os

import pytest
from fastapi.testclient import TestClient

from app import storage
from app.config import Settings
from app.main import create_app
from main_server_example import create_backend_app

MASTER = {"X-API-Key": "secret"}


def fake_mp4(size: int) -> bytes:
    head = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
    return head + os.urandom(size - len(head))


@pytest.fixture
def settings(tmp_path):
    return Settings(
        data_dir=tmp_path, api_key="secret", max_upload_bytes=10 * 1024 * 1024,
        min_free_bytes=0, write_buffer_bytes=64 * 1024, cleanup_interval_seconds=3600,
    )


@pytest.fixture
def upload_server(settings):
    with TestClient(create_app(settings)) as c:
        yield c


def new_upload(client, data, name="clip.mp4"):
    r = client.post("/api/v1/uploads", headers=MASTER,
                    json={"filename": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    assert r.status_code == 201
    return r.json()


# ------------------------------------------------------------------ token scoping


def test_create_returns_token_and_only_its_hash_is_stored(upload_server, settings):
    info = new_upload(upload_server, fake_mp4(20_000))
    assert len(info["upload_token"]) >= 32
    meta = storage.meta_path(settings, info["upload_id"]).read_text()
    assert info["upload_token"] not in meta
    assert "token_hash" in meta


def test_token_can_run_its_own_upload_end_to_end(upload_server, settings):
    data = fake_mp4(300_000)
    info = new_upload(upload_server, data)
    tok = {"X-Upload-Token": info["upload_token"]}
    uid = info["upload_id"]

    assert upload_server.get(f"/api/v1/uploads/{uid}", headers=tok).json()["offset"] == 0
    r = upload_server.patch(f"/api/v1/uploads/{uid}", headers={**tok, "Upload-Offset": "0"}, content=data)
    assert r.status_code == 200 and r.json()["complete"]
    r = upload_server.post(f"/api/v1/uploads/{uid}/complete", headers=tok)
    assert r.status_code == 200 and r.json()["status"] == "complete"
    assert "upload_token" not in r.json()
    assert (settings.final_dir / r.json()["stored_as"]).read_bytes() == data


def test_token_cannot_create_uploads_or_list_videos(upload_server):
    info = new_upload(upload_server, fake_mp4(20_000))
    tok = {"X-Upload-Token": info["upload_token"]}
    body = {"filename": "a.mp4", "size": 100, "sha256": "0" * 64}
    assert upload_server.post("/api/v1/uploads", headers=tok, json=body).status_code == 401
    assert upload_server.get("/api/v1/videos", headers=tok).status_code == 401


def test_token_does_not_work_on_another_upload(upload_server):
    a = new_upload(upload_server, fake_mp4(20_000))
    b = new_upload(upload_server, fake_mp4(20_000))
    tok_a = {"X-Upload-Token": a["upload_token"]}
    assert upload_server.get(f"/api/v1/uploads/{a['upload_id']}", headers=tok_a).status_code == 200
    assert upload_server.get(f"/api/v1/uploads/{b['upload_id']}", headers=tok_a).status_code == 401
    assert upload_server.delete(f"/api/v1/uploads/{b['upload_id']}", headers=tok_a).status_code == 401


@pytest.mark.parametrize("headers", [{}, {"X-Upload-Token": "wrong"}, {"X-API-Key": "wrong"}])
def test_missing_or_wrong_credentials_are_401(upload_server, headers):
    info = new_upload(upload_server, fake_mp4(20_000))
    assert upload_server.get(f"/api/v1/uploads/{info['upload_id']}", headers=headers).status_code == 401


def test_unknown_id_with_token_is_401_not_a_probe(upload_server):
    assert upload_server.get("/api/v1/uploads/" + "a" * 32, headers={"X-Upload-Token": "x"}).status_code == 401


def test_master_key_still_works_everywhere(upload_server):
    info = new_upload(upload_server, fake_mp4(20_000))
    assert upload_server.get(f"/api/v1/uploads/{info['upload_id']}", headers=MASTER).status_code == 200
    assert upload_server.get("/api/v1/videos", headers=MASTER).status_code == 200


def test_cors_headers_only_when_configured(settings):
    with TestClient(create_app(settings)) as c:
        r = c.options("/api/v1/uploads/x", headers={"Origin": "http://site.test",
                                             "Access-Control-Request-Method": "PATCH"})
        assert "access-control-allow-origin" not in r.headers
    cors = Settings(**{**settings.__dict__, "cors_origins": ("http://site.test",)})
    with TestClient(create_app(cors)) as c:
        r = c.options("/api/v1/uploads/x", headers={"Origin": "http://site.test",
                                             "Access-Control-Request-Method": "PATCH",
                                             "Access-Control-Request-Headers": "upload-offset,x-upload-token"})
        assert r.headers["access-control-allow-origin"] == "http://site.test"
        assert "PATCH" in r.headers["access-control-allow-methods"]


# ------------------------------------------------------------------ browser upload page


def test_upload_page_is_served_without_a_key(upload_server):
    r = upload_server.get("/upload")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    # v45: /upload serves the SPA shell (index.html + hashed bundle);
    # the upload code (X-Upload-Token and all) lives in the bundle.
    assert "<title>" in r.text and '<div id="root"></div>' in r.text
    assert "/assets/" in r.text
    assert "secret" not in r.text  # the page never contains the server's key
    assert upload_server.get("/api/v1/openapi.json").status_code == 404   # the API schema is off by default


def test_health_tells_the_page_whether_a_key_is_needed(upload_server, settings):
    # Unauthenticated callers learn nothing but that the server is up.
    assert upload_server.get("/health").json() == {"status": "ok"}
    # With a valid key the page gets the full body, including auth_required.
    assert upload_server.get("/health", headers=MASTER).json()["auth_required"] is True
    open_settings = Settings(**{**settings.__dict__, "api_key": None})
    with TestClient(create_app(open_settings)) as c:
        assert c.get("/health").json()["auth_required"] is False


# ------------------------------------------------------------------ main server flow


@pytest.fixture
def backend(upload_server):
    app = create_backend_app(
        upload_server_url="http://testserver",
        public_upload_url="http://upload.lan:8000",
        api_key="secret",
        http_client=upload_server,  # main server talks to the in-process upload server
    )
    with TestClient(app) as c:
        yield c


def test_full_flow_client_to_main_server_to_upload_server(backend, upload_server, settings):
    data = fake_mp4(400_000)
    sha = hashlib.sha256(data).hexdigest()

    # 1) client asks the MAIN server
    r = backend.post("/api/videos/uploads", json={"filename": "فيديو.mp4", "size": len(data), "sha256": sha})
    assert r.status_code == 201
    session = r.json()
    assert session["upload_url"] == f"http://upload.lan:8000/api/v1/uploads/{session['upload_id']}"
    assert "upload_token" in session

    # 2) client sends the bytes straight to the UPLOAD server using only the token
    path = f"/api/v1/uploads/{session['upload_id']}"
    tok = {"X-Upload-Token": session["upload_token"]}
    assert upload_server.patch(path, headers={**tok, "Upload-Offset": "0"}, content=data[:150_000]).status_code == 200
    assert upload_server.patch(path, headers={**tok, "Upload-Offset": "150000"}, content=data[150_000:]).status_code == 200
    assert upload_server.post(f"{path}/complete", headers=tok).status_code == 200

    # 3) the MAIN server confirms with the upload server
    r = backend.post(f"/api/videos/uploads/{session['upload_id']}/confirm")
    assert r.status_code == 200 and r.json()["status"] == "complete"
    assert (settings.final_dir / r.json()["stored_as"]).read_bytes() == data


def test_confirm_before_finished_is_409(backend):
    data = fake_mp4(50_000)
    session = backend.post("/api/videos/uploads", json={
        "filename": "a.mp4", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}).json()
    r = backend.post(f"/api/videos/uploads/{session['upload_id']}/confirm")
    assert r.status_code == 409


def test_confirm_unknown_upload_is_404(backend):
    assert backend.post("/api/videos/uploads/" + "b" * 32 + "/confirm").status_code == 404


def test_upload_server_rejections_reach_the_user(backend):
    r = backend.post("/api/videos/uploads", json={"filename": "notes.txt", "size": 100, "sha256": "0" * 64})
    assert r.status_code == 415
    r = backend.post("/api/videos/uploads", json={"filename": "a.mp4", "size": 99 * 1024**3, "sha256": "0" * 64})
    assert r.status_code == 413


def test_wrong_master_key_in_main_server_is_a_502_not_a_401(upload_server):
    app = create_backend_app(upload_server_url="http://testserver", public_upload_url="http://x",
                             api_key="WRONG", http_client=upload_server)
    with TestClient(app) as c:
        r = c.post("/api/videos/uploads", json={"filename": "a.mp4", "size": 100, "sha256": "0" * 64})
        assert r.status_code == 502
