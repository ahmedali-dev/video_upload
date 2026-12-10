"""Pre-warm: the WhatsApp-ready copy is built when an upload completes, so a
later send starts with the conversion already done. Failures never affect
the upload itself. Uses real ffmpeg."""
import hashlib
import shutil
import subprocess
import time

import mongomock
import pytest
from fastapi.testclient import TestClient

from app import media
from app.catalog import Catalog
from app.config import Settings
from app.main import create_app
from app.whatsapp import WhatsAppService
from test_whatsapp import MASTER, FakeBackend, already_logged_in
from test_whatsapp_convert import make_video

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg")


def make_clip(path, name="clip.mov"):
    """A real H.264 .mov (needs a remux to become WhatsApp-ready)."""
    return make_video(path / name, extra=["-pix_fmt", "yuv420p"])


def make_big_clip(path):
    """A noisy 5 s clip, a few MB — big enough to need resizing at a small cap."""
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30:duration=5",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=5",
                    "-vf", "noise=alls=25:allf=t",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    str(path)], check=True)
    return path


def upload_real(client, data, name="clip.mov"):
    info = client.post("/api/v1/uploads", headers=MASTER,
                       json={"filename": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}).json()
    tok = {"X-Upload-Token": info["upload_token"]}
    client.patch(f"/api/v1/uploads/{info['upload_id']}", headers={**tok, "Upload-Offset": "0"}, content=data)
    assert client.post(f"/api/v1/uploads/{info['upload_id']}/complete", headers=tok).status_code == 200
    return info["upload_id"]


def wait_for_copy(convert_dir, timeout=30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        copies = list(convert_dir.glob("*.wa.mp4"))
        if copies:
            return copies[0]
        time.sleep(0.2)
    return None


@pytest.fixture
def app_client(tmp_path, request):
    kw = getattr(request, "param", {})
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, whatsapp_enabled=True,
                        whatsapp_country_code="966", whatsapp_login_timeout_seconds=5, **kw)
    svc = WhatsAppService(settings, backend_factory=lambda: FakeBackend(already_logged_in), out=lambda *_: None)
    cat = Catalog(mongomock.MongoClient(tz_aware=True)["t"]["videos"])
    with TestClient(create_app(settings, cat, whatsapp=svc)) as c:
        c.settings = settings
        yield c


def test_upload_completion_builds_the_whatsapp_copy(app_client, tmp_path):
    clip = make_clip(tmp_path)
    upload_real(app_client, clip.read_bytes())
    copy = wait_for_copy(app_client.settings.whatsapp_convert_dir)
    assert copy is not None and copy.is_file()
    info = media.probe(copy)
    assert info.get("video_codec") == "h264"


@pytest.mark.parametrize("app_client", [{"whatsapp_prewarm": False}], indirect=True)
def test_prewarm_off_builds_no_copy(app_client, tmp_path):
    clip = make_clip(tmp_path)
    upload_real(app_client, clip.read_bytes())
    time.sleep(3)
    assert list(app_client.settings.whatsapp_convert_dir.glob("*.wa.mp4")) == []


@pytest.mark.parametrize("app_client", [{"ffmpeg_path": "no-such-ffmpeg"}], indirect=True)
def test_prewarm_failure_never_breaks_the_upload(app_client, tmp_path):
    clip = make_clip(tmp_path)
    upload_real(app_client, clip.read_bytes())
    time.sleep(3)
    assert list(app_client.settings.whatsapp_convert_dir.glob("*.wa.mp4")) == []


def _service(tmp_path, **kw):
    settings = Settings(data_dir=tmp_path, min_free_bytes=0, **kw)
    return WhatsAppService(settings, backend_factory=lambda: FakeBackend(already_logged_in), out=lambda *_: None)


def test_prewarm_returns_cached_copy_without_reconverting(tmp_path):
    svc = _service(tmp_path)
    clip = make_clip(tmp_path)
    copy = media.whatsapp_copy_path(svc.settings.whatsapp_convert_dir, clip.name)
    assert svc.prewarm(clip) == (copy, "remuxed")
    stamp = copy.stat().st_mtime_ns
    assert svc.prewarm(clip) == (copy, "cached") and copy.stat().st_mtime_ns == stamp


def test_prewarm_leaves_a_ready_mp4_alone(tmp_path):
    svc = _service(tmp_path)
    clip = make_video(tmp_path / "ready.mp4", extra=["-pix_fmt", "yuv420p"])
    assert svc.prewarm(clip) == (clip, "as-is")
    assert not list(svc.settings.whatsapp_convert_dir.glob("*.wa.mp4"))


def test_prewarm_resizes_an_over_cap_video(tmp_path):
    svc = _service(tmp_path, whatsapp_video_max_bytes=500_000)
    clip = make_big_clip(tmp_path / "big.mov")
    assert clip.stat().st_size > 500_000
    got, how = svc.prewarm(clip)
    copy = media.whatsapp_copy_path(svc.settings.whatsapp_convert_dir, clip.name)
    assert (got, how) == (copy, "resized") and copy.stat().st_size < 500_000
