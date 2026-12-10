"""Videos are made WhatsApp-ready (MP4, H.264, AAC) before they are sent as video. Uses real ffmpeg."""
import json
import os
import shutil
import stat
import subprocess
import time
from pathlib import Path

import httpx
import mongomock
import pytest
from fastapi.testclient import TestClient

from app import media, storage
from app.catalog import Catalog
from app.config import Settings
from app.main import create_app
from app.whatsapp import WahaBackend, WhatsAppService
from test_waha import FakeWaha
from test_whatsapp import FakeBackend, MASTER, already_logged_in, upload

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg")


def make_video(path, vcodec="libx264", acodec="aac", extra=()):
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10:duration=1"]
    if acodec:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:a", acodec]
    cmd += ["-c:v", vcodec, *extra, str(path)]
    subprocess.run(cmd, check=True)
    return path


def codecs(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,pix_fmt", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return {s["codec_name"] for s in json.loads(out)["streams"]}


def test_ready_mp4_is_sent_untouched(tmp_path):
    src = make_video(tmp_path / "a.mp4", extra=["-pix_fmt", "yuv420p"])
    got, how = media.prepare_for_whatsapp(src, tmp_path / "copy.wa.mp4")
    assert (got, how) == (src, "as-is") and not (tmp_path / "copy.wa.mp4").exists()


def test_h264_mov_is_repackaged_without_reencoding_and_cached(tmp_path):
    src = make_video(tmp_path / "villa.mov", extra=["-pix_fmt", "yuv420p"])
    copy = tmp_path / "out" / "villa.wa.mp4"
    got, how = media.prepare_for_whatsapp(src, copy)
    assert (got, how) == (copy, "remuxed") and codecs(copy) == {"h264", "aac"}
    stamp = copy.stat().st_mtime_ns
    assert media.prepare_for_whatsapp(src, copy) == (copy, "cached") and copy.stat().st_mtime_ns == stamp
    time.sleep(0.05)
    os.utime(src)                                              # the source changed: convert again
    assert media.prepare_for_whatsapp(src, copy)[1] == "remuxed"


def test_other_codecs_are_reencoded_to_h264_aac_yuv420p(tmp_path):
    src = make_video(tmp_path / "old.avi", vcodec="mpeg4", acodec="mp3")
    copy = tmp_path / "old.wa.mp4"
    assert media.prepare_for_whatsapp(src, copy) == (copy, "transcoded") and codecs(copy) == {"h264", "aac"}
    pix = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=pix_fmt,width,height",
                          "-of", "csv=p=0", str(copy)], capture_output=True, text=True).stdout.strip()
    assert pix == "160,120,yuv420p"


def test_video_without_sound_and_odd_sizes_still_convert(tmp_path):
    src = make_video(tmp_path / "odd.avi", vcodec="mpeg4", acodec=None, extra=["-vf", "scale=161:121"])
    copy = tmp_path / "odd.wa.mp4"
    assert media.prepare_for_whatsapp(src, copy)[1] == "transcoded" and codecs(copy) == {"h264"}


def test_unreadable_files_are_left_alone(tmp_path):
    src = tmp_path / "junk.mov"
    src.write_bytes(os.urandom(500))
    assert media.prepare_for_whatsapp(src, tmp_path / "j.wa.mp4") == (src, "unchecked")
    assert media.prepare_for_whatsapp(src, tmp_path / "j.wa.mp4", ffprobe="no-such-program") == (src, "unchecked")


def test_a_failed_conversion_raises_and_leaves_no_partial_file(tmp_path):
    src = make_video(tmp_path / "villa.mov", extra=["-pix_fmt", "yuv420p"])
    broken = tmp_path / "fakeffmpeg"
    broken.write_text("#!/bin/sh\necho boom >&2\nexit 1\n")
    broken.chmod(broken.stat().st_mode | stat.S_IEXEC)
    copy = tmp_path / "c" / "villa.wa.mp4"
    with pytest.raises(media.ConvertError, match="boom"):
        media.prepare_for_whatsapp(src, copy, ffmpeg=str(broken))
    with pytest.raises(media.ConvertError, match="not found"):
        media.prepare_for_whatsapp(src, copy, ffmpeg="no-such-program")
    assert not copy.exists() and not list(copy.parent.glob("*.part"))


def dims(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                          "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True).stdout.strip()
    w, h = out.split(",")
    return int(w), int(h)


def test_big_ready_mp4_is_compressed_to_480p(tmp_path):
    src = make_big_video(tmp_path / "big.mp4")
    assert src.stat().st_size > 3_000_000
    out, how = media.prepare_for_whatsapp(src, tmp_path / "big.wa.mp4", compress_min_bytes=100_000)
    assert how == "compressed" and out.stat().st_size < src.stat().st_size
    assert dims(out)[1] == 480 and codecs(out) == {"h264", "aac"}


def test_compressed_copy_is_reused_when_smaller(tmp_path):
    src = make_big_video(tmp_path / "big.mp4")
    copy = tmp_path / "big.wa.mp4"
    assert media.prepare_for_whatsapp(src, copy, compress_min_bytes=100_000)[1] == "compressed"
    stamp = copy.stat().st_mtime_ns
    assert media.prepare_for_whatsapp(src, copy, compress_min_bytes=100_000) == (copy, "cached") \
        and copy.stat().st_mtime_ns == stamp


def test_oversized_cached_copy_is_recompressed(tmp_path):
    src = make_big_video(tmp_path / "big.mp4")
    copy = tmp_path / "big.wa.mp4"
    copy.write_bytes(b"\0" * (src.stat().st_size + 1000))   # a full-size copy cached before v31
    got, how = media.prepare_for_whatsapp(src, copy, compress_min_bytes=100_000)
    assert how == "compressed" and got == copy and copy.stat().st_size < src.stat().st_size
    assert dims(copy)[1] == 480


def test_purge_removes_only_old_files(tmp_path):
    old, new = tmp_path / "old.wa.mp4", tmp_path / "new.wa.mp4"
    old.write_bytes(b"x"); new.write_bytes(b"x")
    os.utime(old, (time.time() - 5 * 86400,) * 2)
    assert media.purge_old(tmp_path, 3) == 1 and not old.exists() and new.exists()
    assert media.purge_old(tmp_path / "missing", 3) == 0


# --------------------------------------------------------------------------- inside the sending flow


def service(tmp_path, **kw):
    FakeBackend.instances = []
    kw.setdefault("whatsapp_video_max_bytes", 10_000_000)
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, whatsapp_enabled=True, whatsapp_country_code="966",
                        whatsapp_login_timeout_seconds=5, **kw)
    svc = WhatsAppService(settings, backend_factory=lambda: FakeBackend(already_logged_in), out=lambda *_: None)
    assert svc.login()
    return svc, FakeBackend.instances[0]


def test_a_mov_is_sent_as_an_mp4_video(tmp_path):
    svc, backend = service(tmp_path)
    src = make_video(tmp_path / "x.mov", extra=["-pix_fmt", "yuv420p"])
    r = svc.send_video("0501234567", src, "hi", "شقة.mov")
    phone, path, caption, kind, name = backend.sent[0][:5]
    assert kind == "video" and name == "شقة.mp4" and str(path).endswith(".wa.mp4") and codecs(path) == {"h264", "aac"}
    assert r["sent_as"] == "video" and r["converted"] == "remuxed" and r["note"] is None


def make_big_video(path, seconds=8):
    """A noisy 720p clip: ~10 Mbps, so a few seconds is already a few MB."""
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"testsrc=size=1280x720:rate=25:duration={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                    "-vf", "noise=alls=25:allf=t",
                    "-c:v", "libx264", "-b:v", "10M", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)], check=True)
    return path


def test_resize_for_whatsapp_shrinks_to_the_target(tmp_path):
    src = make_big_video(tmp_path / "big.mp4")
    assert src.stat().st_size > 3_000_000
    out, how = media.resize_for_whatsapp(src, tmp_path / "big.wa.mp4", 2_000_000)
    assert how == "resized" and out.stat().st_size < 2_000_000 and codecs(out) == {"h264", "aac"}
    stamp = out.stat().st_mtime_ns
    assert media.resize_for_whatsapp(src, tmp_path / "big.wa.mp4", 2_000_000) == (out, "cached") \
        and out.stat().st_mtime_ns == stamp


def test_resize_for_whatsapp_needs_a_duration(tmp_path):
    src = tmp_path / "not-a-video.mp4"
    src.write_bytes(b"\\0" * 1000)
    with pytest.raises(media.ConvertError, match="duration"):
        media.resize_for_whatsapp(src, tmp_path / "o.wa.mp4", 1_000_000)


def test_a_video_over_the_cap_is_resized_and_sent_as_video(tmp_path):
    svc, backend = service(tmp_path, whatsapp_video_max_bytes=2_000_000)
    src = make_big_video(tmp_path / "big.mp4")
    r = svc.send_video("0501234567", src, None, "big.mp4")
    phone, path, caption, kind, name = backend.sent[0][:5]
    assert kind == "video" and name == "big.mp4" and str(path).endswith(".wa.mp4")
    assert Path(path).stat().st_size < 2_000_000
    assert r["sent_as"] == "video" and r["converted"] == "resized" and "Resized from" in r["note"]


def test_send_video_compresses_a_big_ready_mp4(tmp_path):
    svc, backend = service(tmp_path, whatsapp_compress_min_bytes=100_000)
    src = make_big_video(tmp_path / "big.mp4")
    r = svc.send_video("0501234567", src, None, "big.mp4")
    phone, path, caption, kind, name = backend.sent[0][:5]
    assert kind == "video" and name == "big.mp4" and str(path).endswith(".wa.mp4")
    assert dims(path)[1] == 480 and Path(path).stat().st_size < src.stat().st_size
    assert r["sent_as"] == "video" and r["converted"] == "compressed" and r["note"] is None


def test_prewarm_builds_the_compressed_copy(tmp_path):
    svc, backend = service(tmp_path, whatsapp_compress_min_bytes=100_000)
    src = make_big_video(tmp_path / "big.mp4")
    got = svc.prewarm(src)
    assert got is not None and got[1] == "compressed" and dims(got[0])[1] == 480


def test_compressed_copy_over_the_cap_is_still_resized(tmp_path):
    # CRF 18 makes the compressed copy big (~9 MB for the 8 s fixture) so it is
    # still over the 500 KB cap after compressing; the resize step must then fit
    # it under the cap instead of falling back to a document.
    svc, backend = service(tmp_path, whatsapp_video_max_bytes=500_000, whatsapp_compress_min_bytes=100_000, whatsapp_compress_crf=18)
    src = make_big_video(tmp_path / "big.mp4")
    r = svc.send_video("0501234567", src, None, "big.mp4")
    assert r["sent_as"] == "video" and r["converted"] == "resized" and "Resized from" in r["note"]
    assert Path(backend.sent[0][1]).stat().st_size < 500_000


def test_a_forced_document_is_never_resized(tmp_path):
    svc, backend = service(tmp_path, whatsapp_video_max_bytes=2_000_000)
    src = make_big_video(tmp_path / "big.mp4")
    r = svc.send_video("0501234567", src, None, "big.mp4", as_document=True)
    assert backend.sent[0][3] == "document" and str(backend.sent[0][1]) == str(src) and r["converted"] is None


def test_when_resizing_fails_it_goes_as_a_document_with_a_note(tmp_path):
    broken = tmp_path / "fakeffmpeg"
    broken.write_text("#!/bin/sh\\nexit 1\\n")
    broken.chmod(broken.stat().st_mode | stat.S_IEXEC)
    svc, backend = service(tmp_path, ffmpeg_path=str(broken), whatsapp_video_max_bytes=2_000_000)
    src = make_big_video(tmp_path / "big.mp4")
    r = svc.send_video("0501234567", src, None, "big.mp4")
    assert r["sent_as"] == "document" and backend.sent[0][3] == "document" and str(backend.sent[0][1]) == str(src)
    assert "could not be resized" in r["note"]


def test_documents_are_never_converted(tmp_path):
    svc, backend = service(tmp_path)
    src = make_video(tmp_path / "x.mov", extra=["-pix_fmt", "yuv420p"])
    r = svc.send_video("0501234567", src, None, "x.mov", as_document=True)
    assert str(backend.sent[0][1]) == str(src) and backend.sent[0][3] == "document" and r["converted"] is None


def test_conversion_can_be_switched_off(tmp_path):
    svc, backend = service(tmp_path, whatsapp_convert=False)
    src = make_video(tmp_path / "x.mov", extra=["-pix_fmt", "yuv420p"])
    svc.send_video("0501234567", src, None, "x.mov")
    assert str(backend.sent[0][1]) == str(src) and backend.sent[0][4] == "x.mov"


def test_when_conversion_fails_it_goes_as_a_document_with_a_note(tmp_path):
    broken = tmp_path / "fakeffmpeg"
    broken.write_text("#!/bin/sh\nexit 1\n")
    broken.chmod(broken.stat().st_mode | stat.S_IEXEC)
    svc, backend = service(tmp_path, ffmpeg_path=str(broken))
    src = make_video(tmp_path / "x.mov", extra=["-pix_fmt", "yuv420p"])
    r = svc.send_video("0501234567", src, None, "x.mov")
    assert r["sent_as"] == "document" and backend.sent[0][3] == "document" and str(backend.sent[0][1]) == str(src)
    assert "could not be converted" in r["note"]


def test_a_converted_copy_over_the_limit_is_resized_not_sent_as_a_document(tmp_path, monkeypatch):
    # the converted copy is a real video that is still over the cap: it is resized to fit, not demoted to a document
    src = make_video(tmp_path / "x.mov", extra=["-pix_fmt", "yuv420p"])
    bigger = make_big_video(tmp_path / "bigger.wa.mp4")
    monkeypatch.setattr(media, "prepare_for_whatsapp", lambda *a, **k: (bigger, "transcoded"))
    FakeBackend.instances = []
    tiny = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, whatsapp_enabled=True, whatsapp_country_code="966",
                    whatsapp_login_timeout_seconds=5, whatsapp_video_max_bytes=2_000_000)
    svc = WhatsAppService(tiny, backend_factory=lambda: FakeBackend(already_logged_in), out=lambda *_: None)
    svc.login()
    r = svc.send_video("0501234567", src, None, "x.mov")
    assert r["sent_as"] == "video" and "Resized from" in r["note"]
    assert str(FakeBackend.instances[0].sent[0][1]).endswith(".wa.mp4")
    assert Path(FakeBackend.instances[0].sent[0][1]).stat().st_size < 2_000_000


def test_a_converted_copy_that_cannot_be_resized_goes_as_a_document(tmp_path, monkeypatch):
    src = make_video(tmp_path / "x.mov", extra=["-pix_fmt", "yuv420p"])
    bigger = tmp_path / "bigger.wa.mp4"
    bigger.write_bytes(b"\0" * (src.stat().st_size + 1000))
    monkeypatch.setattr(media, "prepare_for_whatsapp", lambda *a, **k: (bigger, "transcoded"))
    FakeBackend.instances = []
    tiny = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, whatsapp_enabled=True, whatsapp_country_code="966",
                    whatsapp_login_timeout_seconds=5, whatsapp_video_max_bytes=src.stat().st_size + 500)
    svc = WhatsAppService(tiny, backend_factory=lambda: FakeBackend(already_logged_in), out=lambda *_: None)
    svc.login()
    r = svc.send_video("0501234567", src, None, "x.mov")
    assert r["sent_as"] == "document" and "could not be resized" in r["note"]
    assert str(FakeBackend.instances[0].sent[0][1]) == str(src)


def test_waha_downloads_the_converted_copy_through_a_variant_link(tmp_path):
    fake = FakeWaha()
    http = httpx.Client(transport=httpx.MockTransport(fake), base_url="http://waha:3000", headers={"X-Api-Key": "k"})
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, whatsapp_enabled=True, whatsapp_backend="waha",
                        whatsapp_country_code="966", whatsapp_login_timeout_seconds=5, public_url="http://host.docker.internal:8000")
    svc = WhatsAppService(settings, backend_factory=lambda: WahaBackend("http://waha:3000", "k", http=http, poll_seconds=0.02,
                                                                        inline_max_bytes=1000), out=lambda *_: None)
    cat = Catalog(mongomock.MongoClient(tz_aware=True)["t"]["v"])
    with TestClient(create_app(settings, cat, whatsapp=svc)) as c:
        mov = make_video(tmp_path / "in.mov", extra=["-pix_fmt", "yuv420p"])
        uid = upload(c, data=mov.read_bytes(), name="tour.mov")
        assert c.get(f"/api/v1/videos/{uid}/download?variant=whatsapp", headers=MASTER).status_code == 404    # nothing converted yet
        r = c.post(f"/api/v1/videos/{uid}/whatsapp", headers=MASTER, json={"to": "0501234567"})
        assert r.status_code == 200 and r.json()["sent_as"] == "video"
        url = fake.sent[0][1]["file"]["url"]
        assert "variant=whatsapp" in url and url.startswith(f"http://host.docker.internal:8000/api/v1/videos/{uid}/download?exp=")
        assert fake.sent[0][0] == "/api/sendVideo" and fake.sent[0][1]["file"]["filename"] == "tour.mp4"
        got = c.get(url.split("8000", 1)[1])                                                          # what WAHA downloads
        assert got.status_code == 200 and got.headers["content-type"] == "video/mp4"
        assert "tour.mp4" in got.headers["content-disposition"]
        assert got.content[4:8] == b"ftyp"                                                            # an MP4, not the .mov
        assert c.get(f"/api/v1/videos/{uid}/download?variant=whatsapp").status_code == 401                  # still needs the key or a signed link
        assert c.get(f"/api/v1/videos/{uid}/download?variant=other", headers=MASTER).status_code == 422
        assert c.head(url.split("8000", 1)[1]).status_code == 200
        assert c.get(f"/api/v1/videos/{uid}/download", headers=MASTER).headers["content-type"] != "video/mp4"   # the original is unchanged


def test_uploads_list_reports_the_whatsapp_copy(tmp_path):
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, whatsapp_enabled=True,
                        whatsapp_country_code="966", whatsapp_login_timeout_seconds=5)
    cat = Catalog(mongomock.MongoClient(tz_aware=True)["t"]["v"])
    with TestClient(create_app(settings, cat)) as c:
        mov = make_video(tmp_path / "in.mov", extra=["-pix_fmt", "yuv420p"])
        uid = upload(c, data=mov.read_bytes(), name="tour.mov")
        other = upload(c, data=mov.read_bytes(), name="plain.mov")
        entry = storage.load_registry_entry(settings, uid)
        assert entry is not None
        copy = media.whatsapp_copy_path(settings.whatsapp_convert_dir, entry.stored_as)
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(b"compressed-copy")
        items = {i["upload_id"]: i for i in c.get("/api/v1/uploads", headers=MASTER).json()["items"]}
        assert items[uid]["whatsapp_copy"] == {"size_bytes": len(b"compressed-copy")}
        assert "whatsapp_copy" not in items[other]
        assert c.get(f"/api/v1/videos/{uid}/download?variant=whatsapp", headers=MASTER).content == b"compressed-copy"
