"""Caption templates: {name} / {filename} / {price} are rendered per job at send time,
so each recipient gets their own name and each video its own file name."""
import hashlib
import subprocess
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app import storage
from app.catalog import Catalog
from app.config import Settings
from app.main import create_app, render_caption
from app.whatsapp import WahaBackend, WhatsAppService

KEY = {"X-API-Key": "secret"}


def test_render_caption():
    assert render_caption(None, name="Sultan", filename="clip.mp4") is None
    assert render_caption("", name="Sultan", filename="clip.mp4") == ""
    assert render_caption("Hi {name}, see {filename}", name="Sultan", filename="clip.mp4") == \
        "Hi Sultan, see clip.mp4"
    assert render_caption("Hi {name}", name=None, filename="clip.mp4") == "Hi "
    assert render_caption("Price: {price}", name="Sultan", filename="clip.mp4") == "Price: "
    assert render_caption("plain text", name="Sultan", filename="clip.mp4") == "plain text"
    assert render_caption("keep {other} as is", name="Sultan", filename="clip.mp4") == \
        "keep {other} as is"


class FakeWaha:
    def __init__(self):
        self.sent = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if req.method == "GET" and path == "/api/sessions/default":
            return httpx.Response(200, json={"name": "default", "status": "WORKING",
                                             "me": {"id": "966500000000@c.us", "pushName": "x"}})
        if path == "/api/contacts/check-exists":
            return httpx.Response(200, json={"numberExists": True})
        if path in ("/api/sendVideo", "/api/sendFile", "/api/sendImage"):
            import json as _json
            self.sent.append((path, _json.loads(req.read())))
            return httpx.Response(201, json={"id": {"_serialized": "true_966@c.us_MSG"}})
        return httpx.Response(404)


def make_clip(path, seconds=3):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    f"testsrc=duration={seconds}:size=640x360:rate=30",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                    "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)],
                   check=True, timeout=120)


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    p = tmp_path_factory.mktemp("clip") / "scene.mp4"
    make_clip(p)
    return p


@pytest.fixture
def wa_client(tmp_path, clip):
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0)
    data = clip.read_bytes()
    uid = hashlib.sha256(b"scene").hexdigest()[:32]
    settings.final_dir.mkdir(parents=True, exist_ok=True)
    (settings.final_dir / "scene.mp4").write_bytes(data)
    settings.registry_dir.mkdir(parents=True, exist_ok=True)
    storage.save_registry_entry(settings, storage.RegistryEntry(
        upload_id=uid, filename="scene.mp4", stored_as="scene.mp4", size=len(data),
        sha256=hashlib.sha256(data).hexdigest(), completed_at=time.time()))
    import mongomock
    catalog = Catalog(mongomock.MongoClient().db.coll)
    catalog.upsert(uid, {"filename": "scene.mp4", "status": "complete", "size": len(data),
                         "duration_seconds": 3.0, "width": 640, "height": 360})
    fake = FakeWaha()
    http = httpx.Client(transport=httpx.MockTransport(fake), base_url="http://waha:3000")
    svc = WhatsAppService(settings, backend_factory=lambda: WahaBackend(
        "http://waha:3000", None, "default", http=http, poll_seconds=0.02, idle_poll_seconds=0.05),
        out=lambda *_: None)
    with TestClient(create_app(settings, catalog, whatsapp=svc)) as c:
        yield c, fake, uid


def _wait_sent(client, fake, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if fake.sent:
            return
        q = client.get("/api/v1/whatsapp/queue", headers=KEY).json()
        if q["counts"].get("sent"):
            return
        time.sleep(0.2)
    raise AssertionError("nothing was sent within the timeout")


def test_video_caption_renders_per_recipient(wa_client):
    client, fake, uid = wa_client
    client.post("/api/v1/whatsapp/contacts", headers=KEY,
                json={"phone": "966501234567", "name": "Sultan"})
    r = client.post("/api/v1/whatsapp/send", headers=KEY, json={
        "to": ["966501234567"], "video_ids": [uid],
        "caption": "Hi {name}, see {filename} — price {price}."})
    assert r.status_code == 202, r.text
    _wait_sent(client, fake)
    assert fake.sent, "expected a sendVideo call"
    path, body = fake.sent[0]
    assert path == "/api/sendVideo"
    assert body["caption"] == "Hi Sultan, see scene.mp4 — price ."


def test_video_caption_without_contact_name_renders_empty(wa_client):
    client, fake, uid = wa_client
    r = client.post("/api/v1/whatsapp/send", headers=KEY, json={
        "to": ["966559876543"], "video_ids": [uid], "caption": "Hi {name}, {filename}"})
    assert r.status_code == 202, r.text
    _wait_sent(client, fake)
    assert fake.sent[0][1]["caption"] == "Hi , scene.mp4"


def test_caption_cap_is_1024(wa_client):
    client, _, uid = wa_client
    r = client.post("/api/v1/whatsapp/send", headers=KEY, json={
        "to": ["966501234567"], "video_ids": [uid], "caption": "x" * 1024})
    assert r.status_code == 202, r.text
    r = client.post("/api/v1/whatsapp/send", headers=KEY, json={
        "to": ["966501234567"], "video_ids": [uid], "caption": "x" * 1025})
    assert r.status_code == 422
