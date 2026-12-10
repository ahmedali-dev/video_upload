"""v28 faster sends: per-stage timings, more workers, 1 s queue delay, link
mode for every video, pre-warm when a send is queued, one encode instead of
two, and CRF 28 / superfast."""
import json
import shutil
import subprocess
import time

import mongomock
import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app import media, storage
from app.catalog import Catalog
from app.config import MiB, Settings, load_settings
from app.main import create_app
from app.wa_queue import SendQueue
from app.whatsapp import WhatsAppService
from test_link_mode import _service_with_inline
from test_waha import FakeWaha, video
from test_wa_queue import make_client, post, queue, wait_for
from test_whatsapp import MASTER, already_logged_in, upload
from test_whatsapp_convert import codecs, make_video

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg")

PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c63000100000500010d0a2db40000000049454e44ae426082")


def test_speed_defaults(monkeypatch, tmp_path):
    monkeypatch.setenv("VIDEO_UPLOAD_WAHA_URL", "http://localhost:3000")
    monkeypatch.setenv("VIDEO_UPLOAD_API_KEY", "k" * 32)
    monkeypatch.setenv("VIDEO_UPLOAD_DATA_DIR", str(tmp_path))
    for var in ("VIDEO_UPLOAD_WHATSAPP_WORKERS", "VIDEO_UPLOAD_WHATSAPP_QUEUE_DELAY",
                "VIDEO_UPLOAD_WHATSAPP_CRF"):
        monkeypatch.delenv(var, raising=False)
    s = load_settings()
    assert s.whatsapp_workers == 5
    assert s.whatsapp_queue_delay_seconds == 1.0
    assert s.whatsapp_crf == 28


def test_small_video_with_a_link_goes_by_link(tmp_path):
    fake = FakeWaha()
    svc = _service_with_inline(fake, tmp_path, 5 * MiB, public_url="http://host.docker.internal:8000")
    link = "http://host.docker.internal:8000/api/v1/videos/x/download?exp=1&sig=2"
    svc.send_video("+966501234567", video(tmp_path, 100_000), as_document=True, link=link)
    body = fake.sent[0][1]["file"]
    assert body["url"] == link and "data" not in body


def test_small_image_without_a_link_stays_inline(tmp_path):
    fake = FakeWaha()
    svc = _service_with_inline(fake, tmp_path, 5 * MiB)
    png = tmp_path / "frame.png"
    png.write_bytes(PNG_1X1)
    svc.send_image("+966501234567", png)
    body = fake.sent[0][1]["file"]
    assert "data" in body and "url" not in body


def _long_clip(path, seconds=8):
    """A noisy 720p clip in a codec WhatsApp cannot play (mpeg4 in .avi):
    big enough that a CRF encode sits far above the fit floor."""
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", f"testsrc=size=1280x720:rate=30:duration={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                    "-vf", "noise=alls=25:allf=t",
                    "-c:v", "mpeg4", "-c:a", "mp3", str(path)], check=True)
    return path


def test_prepare_encodes_once_to_fit_the_cap(tmp_path, monkeypatch):
    src = _long_clip(tmp_path / "long.avi")
    calls = []
    orig = media._run_ffmpeg

    def counting(cmd, part, timeout):
        if "mp4" in cmd:            # a real encode (not the encoder test encode)
            calls.append(cmd)
        return orig(cmd, part, timeout)

    monkeypatch.setattr(media, "_run_ffmpeg", counting)
    # Without a target: transcode, then a second encode to fit — the old way.
    plain, how = media.prepare_for_whatsapp(src, tmp_path / "plain.wa.mp4")
    assert how == "transcoded"
    # Two thirds of the CRF output: small enough to need the fit, big enough
    # that the fit's bitrate floor (150 kbps video + 128 kbps audio over 8 s)
    # can actually reach it.
    target = plain.stat().st_size * 2 // 3
    assert target > 400_000, "fixture too small to tell one encode from two"
    plain, how = media.resize_for_whatsapp(plain, tmp_path / "plain.wa.mp4", target)
    assert how == "resized" and plain.stat().st_size < target
    assert len(calls) == 2
    # With a target: one encode, straight to a copy that fits.
    calls.clear()
    fitted, how = media.prepare_for_whatsapp(src, tmp_path / "fitted.wa.mp4", target_bytes=target)
    assert how == "resized" and fitted.stat().st_size < target
    assert len(calls) == 1
    assert codecs(fitted) == {"h264", "aac"}


def test_resize_caps_the_bitrate_for_a_short_clip(tmp_path):
    src = make_video(tmp_path / "big.mp4", extra=["-vf", "scale=1920:1080"])
    got, how = media.resize_for_whatsapp(src, tmp_path / "big.wa.mp4", 180 * MiB)
    assert how == "resized" and got.stat().st_size < 5 * MiB
    assert codecs(got) == {"h264", "aac"}


def test_finished_job_records_timings(tmp_path):
    with make_client(tmp_path)[0] as c:
        uid = upload(c)
        assert post(c, to="0501234567", video_ids=[uid]).status_code == 202
        assert wait_for(lambda: queue(c)["counts"]["sent"] == 1)
        job = queue(c)["jobs"][0]
        assert job["status"] == "sent"
        timings = job["timings"]
        assert set(timings) == {"check", "convert", "send"}
        assert all(isinstance(v, (int, float)) and v >= 0 for v in timings.values())


def test_queueing_a_video_prewarms_its_copy(tmp_path):
    client, svc, _ = make_client(tmp_path)
    with client as c:
        src = _long_clip(tmp_path / "clip.avi", seconds=2)
        uid = upload(c, data=src.read_bytes(), name="clip.avi")
        settings = svc.settings
        entry = storage.load_registry_entry(settings, uid)
        copy = media.whatsapp_copy_path(settings.whatsapp_convert_dir, entry.stored_as)
        assert wait_for(lambda: copy.is_file(), timeout=15), "upload pre-warm never built the copy"
        copy.unlink()                       # the queue pre-warm must build it again
        assert c.post("/api/v1/whatsapp/queue/pause", headers=MASTER, json={"paused": True}).status_code == 200
        assert post(c, to="0501234567", video_ids=[uid]).status_code == 202
        assert wait_for(lambda: copy.is_file(), timeout=15), "queueing did not pre-warm the copy"
        assert codecs(copy) == {"h264", "aac"}
        assert queue(c)["counts"]["queued"] == 1   # still waiting: only the pre-warm touched it
