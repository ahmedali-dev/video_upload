"""Thumbnail extractor + WhatsApp image sender: frame cutting, the extract endpoints,
and image jobs flowing through the existing queue to a fake WAHA /api/sendImage."""
import base64
import hashlib
import io
import json
import subprocess
import time
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient

from app import media, storage
from app.catalog import Catalog
from app.config import Settings
from app.main import create_app
from app.whatsapp import WahaBackend, WhatsAppService

KEY = {"X-API-Key": "secret"}


class FakeWaha:
    """The WAHA calls this feature uses, plus the session/number checks."""

    def __init__(self, key="k", exists=True, send_status=201):
        self.key, self.exists, self.send_status = key, exists, send_status
        self.calls, self.sent = [], []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        self.calls.append((req.method, path))
        if self.key and req.headers.get("x-api-key") != self.key:
            return httpx.Response(401, json={"message": "Unauthorized"})
        if req.method == "GET" and path == "/api/sessions/default":
            return httpx.Response(200, json={"name": "default", "status": "WORKING",
                                             "me": {"id": "966500000000@c.us", "pushName": "x"}})
        if path == "/api/contacts/check-exists":
            return httpx.Response(200, json={"numberExists": self.exists})
        if path in ("/api/sendVideo", "/api/sendFile", "/api/sendImage"):
            body = json.loads(req.read())
            self.sent.append((path, body))
            if self.send_status >= 400:
                return httpx.Response(self.send_status, json={"message": "boom"})
            return httpx.Response(self.send_status, json={"id": {"_serialized": "true_966@c.us_IMG"}})
        return httpx.Response(404)


def make_service(fake, tmp_path, **kw):
    http = httpx.Client(transport=httpx.MockTransport(fake), base_url="http://waha:3000",
                        headers={"X-Api-Key": fake.key} if fake.key else {})
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, whatsapp_enabled=True,
                        whatsapp_backend="waha", whatsapp_country_code="966",
                        whatsapp_login_timeout_seconds=5, **kw)
    svc = WhatsAppService(settings, backend_factory=lambda: WahaBackend(
        "http://waha:3000", fake.key, "default", http=http, poll_seconds=0.02, idle_poll_seconds=0.05),
        out=lambda *_: None)
    return svc, settings


def make_clip(path, seconds=3, size="640x360"):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    f"testsrc=duration={seconds}:size={size}:rate=30",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                    "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)],
                   check=True, timeout=120)


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    p = tmp_path_factory.mktemp("clip") / "scene.mp4"
    make_clip(p)
    return p


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0)


@pytest.fixture
def video(settings, clip):
    """A finished video in the registry (and the catalogue, so the library sees it)."""
    import mongomock
    data = clip.read_bytes()
    uid = hashlib.sha256(b"scene").hexdigest()[:32]
    settings.final_dir.mkdir(parents=True, exist_ok=True)
    stored = settings.final_dir / "scene.mp4"
    stored.write_bytes(data)
    settings.registry_dir.mkdir(parents=True, exist_ok=True)
    storage.save_registry_entry(settings, storage.RegistryEntry(
        upload_id=uid, filename="scene.mp4", stored_as="scene.mp4", size=len(data),
        sha256=hashlib.sha256(data).hexdigest(), completed_at=time.time()))
    catalog = Catalog(mongomock.MongoClient().db.coll)
    catalog.upsert(uid, {"filename": "scene.mp4", "status": "complete", "size": len(data),
                         "duration_seconds": 3.0, "width": 640, "height": 360})
    return uid, catalog


@pytest.fixture
def client(settings, video):
    _, catalog = video
    with TestClient(create_app(settings, catalog)) as c:
        yield c


@pytest.fixture
def wa_client(settings, video, tmp_path):
    """App whose WhatsApp service talks to a fake WAHA (workers run in the lifespan)."""
    _, catalog = video
    fake = FakeWaha()
    svc, _ = make_service(fake, tmp_path)
    with TestClient(create_app(settings, catalog, whatsapp=svc)) as c:
        yield c, fake


def extract(client, uid, timestamps=(0.5, 1.5, 2.5), **kw):
    body = {"timestamps": list(timestamps), "format": kw.pop("format", "jpg")}
    body.update(kw)
    return client.post(f"/api/v1/videos/{uid}/extract", headers=KEY, json=body)


# ------------------------------------------------------------------ frame cutting

def test_extract_frame_media(clip, tmp_path):
    for fmt, magic in (("jpg", b"\xff\xd8"), ("png", b"\x89PNG"), ("webp", b"RIFF")):
        out = tmp_path / f"frame.{fmt}"
        assert media.extract_frame(clip, out, 1.0, format=fmt, quality=90) is True
        assert out.read_bytes()[:len(magic)] == magic
        info = media.probe(out)
        assert info["width"] == 640 and info["height"] == 360
    out = tmp_path / "small.jpg"
    assert media.extract_frame(clip, out, 1.0, format="jpg", width=320) is True
    assert media.probe(out)["width"] == 320
    assert media.extract_frame(clip, tmp_path / "bad.jpg", 1.0, format="gif") is False


def test_extract_endpoint(client, video):
    uid, _ = video
    r = extract(client, uid)
    assert r.status_code == 200, r.text
    thumbs = r.json()["thumbnails"]
    assert len(thumbs) == 3
    for t, want in zip(thumbs, (0.5, 1.5, 2.5)):
        assert t["timestamp"] == want and t["format"] == "jpg"
        assert t["width"] == 640 and t["height"] == 360 and t["size_bytes"] > 1000
        assert t["url"] == f"/api/v1/extracts/{t['id']}"
        assert t["filename"].startswith("scene_t")
    r = client.get(f"/api/v1/videos/{uid}/extracts", headers=KEY)
    assert r.status_code == 200 and len(r.json()["thumbnails"]) == 3
    r = client.get("/api/v1/extracts", headers=KEY)
    assert len(r.json()["thumbnails"]) == 3
    first = r.json()["thumbnails"][0]
    r = client.get(f"/api/v1/extracts/{first['id']}", headers=KEY)
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert r.content[:2] == b"\xff\xd8"


def test_extract_validation(client, video):
    uid, _ = video
    assert extract(client, "0" * 32).status_code == 404
    assert extract(client, uid, format="gif").status_code == 400
    assert extract(client, uid, timestamps=[]).status_code == 400
    assert extract(client, uid, timestamps=[-1]).status_code == 400
    assert extract(client, uid, timestamps=[0.1 * i for i in range(101)]).status_code == 400


def test_delete_extract(client, video):
    uid, _ = video
    tid = extract(client, uid, timestamps=[1.0]).json()["thumbnails"][0]["id"]
    assert client.delete(f"/api/v1/extracts/{tid}", headers=KEY).status_code == 200
    assert client.get(f"/api/v1/extracts/{tid}", headers=KEY).status_code == 404
    assert client.delete(f"/api/v1/extracts/{tid}", headers=KEY).status_code == 404
    assert client.get("/api/v1/extracts", headers=KEY).json()["thumbnails"] == []


def test_zip_extracts(client, video):
    uid, _ = video
    thumbs = extract(client, uid, timestamps=[0.5, 2.0]).json()["thumbnails"]
    r = client.post("/api/v1/extracts/zip", headers=KEY, json={"thumbnail_ids": [t["id"] for t in thumbs]})
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert sorted(names) == sorted(t["filename"] for t in thumbs)
    assert client.post("/api/v1/extracts/zip", headers=KEY, json={"thumbnail_ids": ["0" * 16]}).status_code == 404


def test_primary_thumbnail(client, video, settings):
    uid, _ = video
    tid = extract(client, uid, timestamps=[1.0]).json()["thumbnails"][0]["id"]
    r = client.post(f"/api/v1/videos/{uid}/primary-thumbnail", headers=KEY, json={"thumbnail_id": tid})
    assert r.status_code == 200, r.text
    assert r.json()["thumbnail_url"] == f"/api/v1/videos/{uid}/thumbnail"
    r = client.get(f"/api/v1/videos/{uid}/thumbnail", headers=KEY)
    assert r.status_code == 200
    assert media.probe(settings.thumbnails_dir / f"{uid}.jpg")["width"] == 1080
    assert client.get("/api/v1/extracts", headers=KEY).json()["thumbnails"][0]["primary"] is True
    assert client.post(f"/api/v1/videos/{uid}/primary-thumbnail", headers=KEY,
                        json={"thumbnail_id": "0" * 16}).status_code == 404


def test_video_delete_removes_extracts(client, video):
    uid, _ = video
    extract(client, uid, timestamps=[1.0])
    assert client.delete(f"/api/v1/videos/{uid}", headers=KEY).status_code == 204
    assert client.get("/api/v1/extracts", headers=KEY).json()["thumbnails"] == []


# ------------------------------------------------------------------ sending images

def _wait_sent(c, batch_id, n, timeout=25):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = c.get(f"/api/v1/whatsapp/queue?batch_id={batch_id}", headers=KEY)
        jobs = r.json()["jobs"]
        if len(jobs) == n and all(j["status"] == "sent" for j in jobs):
            return jobs
        time.sleep(0.3)
    raise AssertionError(f"jobs did not all send: {r.json()}")


def test_send_images_end_to_end(wa_client, video):
    c, fake = wa_client
    uid, _ = video
    thumbs = extract(c, uid, timestamps=[0.5, 2.0]).json()["thumbnails"]
    r = c.post("/api/v1/whatsapp/send-images", headers=KEY,
               json={"to": ["966501234567"], "thumbnail_ids": [t["id"] for t in thumbs],
                     "caption": "frames from scene"})
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["queued"] == 2 and body["duplicates"] == 0 and body["whatsapp"] == "connected"
    assert all(j["media_kind"] == "image" for j in body["jobs"])
    jobs = _wait_sent(c, body["batch_id"], 2)
    assert all(j["sent_as"] == "image" for j in jobs)
    assert len(fake.sent) == 2
    for path, sent in fake.sent:
        assert path == "/api/sendImage"
        assert sent["chatId"] == "966501234567@c.us"
        assert sent["caption"] == "frames from scene"
        assert sent["file"]["mimetype"] == "image/jpeg"
        raw = base64.b64decode(sent["file"]["data"])
        assert raw[:2] == b"\xff\xd8"


def test_send_images_dedup(wa_client, video):
    c, fake = wa_client
    uid, _ = video
    tid = extract(c, uid, timestamps=[1.0]).json()["thumbnails"][0]["id"]
    payload = {"to": ["966501234567"], "thumbnail_ids": [tid]}
    # Pause the queue so the first job is still waiting when the second request arrives:
    # the dedup guard only covers jobs still queued or sending, by design (a finished send
    # is a new send, not a duplicate).
    assert c.post("/api/v1/whatsapp/queue/pause", headers=KEY, json={"paused": True}).status_code == 200
    first = c.post("/api/v1/whatsapp/send-images", headers=KEY, json=payload)
    assert first.status_code == 202 and first.json()["queued"] == 1
    second = c.post("/api/v1/whatsapp/send-images", headers=KEY, json=payload)
    assert second.status_code == 202
    assert second.json()["queued"] == 0 and second.json()["duplicates"] == 1
    assert c.post("/api/v1/whatsapp/queue/pause", headers=KEY, json={"paused": False}).status_code == 200
    _wait_sent(c, first.json()["batch_id"], 1)


def test_send_images_validation(wa_client, video):
    c, fake = wa_client
    uid, _ = video
    tid = extract(c, uid, timestamps=[1.0]).json()["thumbnails"][0]["id"]
    r = c.post("/api/v1/whatsapp/send-images", headers=KEY,
               json={"to": ["966501234567"], "thumbnail_ids": ["0" * 16]})
    assert r.status_code == 404
    assert c.get("/api/v1/whatsapp/queue", headers=KEY).json()["counts"]["queued"] == 0
    r = c.post("/api/v1/whatsapp/send-images", headers=KEY, json={"to": ["not-a-number"], "thumbnail_ids": [tid]})
    assert r.status_code == 400


def test_send_image_service_direct(tmp_path, clip):
    fake = FakeWaha()
    svc, settings = make_service(fake, tmp_path)
    assert svc.login() is True
    out = tmp_path / "frame.jpg"
    assert media.extract_frame(clip, out, 1.0, format="jpg") is True
    result = svc.send_image("966501234567", out, caption="hi")
    assert result["sent_as"] == "image" and result["message_id"] == "true_966@c.us_IMG"
    assert len(fake.sent) == 1 and fake.sent[0][0] == "/api/sendImage"
    assert fake.sent[0][1]["file"]["mimetype"] == "image/jpeg"
    svc.stop()


def test_send_image_number_not_on_whatsapp(tmp_path, clip):
    fake = FakeWaha(exists=False)
    svc, settings = make_service(fake, tmp_path)
    assert svc.login() is True
    out = tmp_path / "frame.jpg"
    media.extract_frame(clip, out, 1.0, format="jpg")
    with pytest.raises(Exception) as e:
        svc.send_image("966501234567", out)
    assert e.value.status == 422
    svc.stop()
