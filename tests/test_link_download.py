"""Download a video from a link (TikTok / YouTube / Instagram) with yt-dlp.

Uses a scripted fake yt-dlp (same pattern as the fake ffmpeg in
test_encoder.py): it prints canned `-J` info and copies a real clip as the
"download", so the whole register-like-an-upload flow runs without the
network. The real yt-dlp CLI was checked by hand against a live site; the
sandbox proxy blocks its TLS, so no test here hits TikTok/YouTube.
"""
import json
import os
import stat
import textwrap
import time

import mongomock
import pytest
from fastapi.testclient import TestClient

from app import link_download
from app.catalog import Catalog
from app.config import Settings
from app.main import create_app
from test_whatsapp import MASTER
from test_whatsapp_convert import make_video

FAKE_YTDLP = textwrap.dedent('''\
    #!/usr/bin/env python3
    """A fake yt-dlp: prints canned info for -J, copies a canned MP4 for a
    download, and logs every invocation's argv. Env vars steer it."""
    import json, os, shutil, sys, time
    with open(os.environ["FAKE_YTDLP_LOG"], "a") as f:
        f.write(" ".join(sys.argv[1:]) + "\\n")
    fail = os.environ.get("FAKE_YTDLP_FAIL", "")
    if "-J" in sys.argv:
        if fail == "info":
            print("ERROR: unable to download webpage", file=sys.stderr)
            sys.exit(1)
        print(os.environ["FAKE_YTDLP_INFO"])
        sys.exit(0)
    if fail == "download":
        print("ERROR: fragment not found", file=sys.stderr)
        sys.exit(1)
    out = sys.argv[sys.argv.index("-o") + 1].replace("%(ext)s", "mp4")
    total = os.path.getsize(os.environ["FAKE_YTDLP_FIXTURE"])
    print(f"LINKDL 50.0% {total // 2} {total}")
    if os.environ.get("FAKE_YTDLP_SLEEP"):
        time.sleep(float(os.environ["FAKE_YTDLP_SLEEP"]))
    print(f"LINKDL 100.0% {total} {total}")
    shutil.copy(os.environ["FAKE_YTDLP_FIXTURE"], out)
    sys.exit(0)
    ''')


@pytest.fixture
def fake_ytdlp(tmp_path, monkeypatch):
    """A fake yt-dlp binary; returns (path, log). Env vars steer it."""
    canned = make_video(tmp_path / "canned.mp4")
    script = tmp_path / "yt-dlp"
    script.write_text(FAKE_YTDLP)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "ytdlp.log"
    log.write_text("")
    info = {"title": "Test clip", "extractor_key": "tiktok", "duration": 12.5,
            "filesize": canned.stat().st_size, "ext": "mp4", "id": "123456"}
    monkeypatch.setenv("FAKE_YTDLP_LOG", str(log))
    monkeypatch.setenv("FAKE_YTDLP_INFO", json.dumps(info))
    monkeypatch.setenv("FAKE_YTDLP_FIXTURE", str(canned))
    monkeypatch.delenv("FAKE_YTDLP_FAIL", raising=False)
    monkeypatch.delenv("FAKE_YTDLP_SLEEP", raising=False)
    return script, log, canned


def make_client(tmp_path, ytdlp_path, **settings_kw):
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0,
                        ytdlp_path=str(ytdlp_path), **settings_kw)
    cat = Catalog(mongomock.MongoClient(tz_aware=True)["t"]["videos"])
    client = TestClient(create_app(settings, cat))
    client.settings = settings
    return client


def wait_for_job(client, job_id, timeout=30.0):
    deadline = time.monotonic() + timeout
    job = {}
    while time.monotonic() < deadline:
        job = client.get(f"/api/v1/videos/from-link/{job_id}", headers=MASTER).json()
        if job["status"] in ("ready", "failed"):
            return job
        time.sleep(0.2)
    raise AssertionError(f"job {job_id} never finished: {job}")


def post_link(client, url="https://www.tiktok.com/@someone/video/1234567890123456789"):
    r = client.post("/api/v1/videos/from-link", headers=MASTER, json={"url": url})
    assert r.status_code == 202, r.text
    return r.json()


# --------------------------------------------------------------------------- validation


@pytest.mark.parametrize("bad", [
    "not a link",
    "ftp://example.com/video.mp4",
    "http://127.0.0.1:8000/video.mp4",
    "http://192.168.0.5/video.mp4",
    "http://10.0.0.9/video.mp4",
    "http://localhost/video.mp4",
    "https://user:pass@tiktok.com/@x/video/1",
    "javascript:alert(1)",
])
def test_rejects_bad_urls(bad, tmp_path, fake_ytdlp):
    script, _, _ = fake_ytdlp
    with make_client(tmp_path, script) as client:
        r = client.post("/api/v1/videos/from-link", headers=MASTER, json={"url": bad})
        assert r.status_code == 422, (bad, r.text)


@pytest.mark.parametrize("good", [
    "https://www.tiktok.com/@someone/video/1234567890123456789",
    "https://vm.tiktok.com/ZM123abc/",
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    "https://youtu.be/dQw4w9WgXcQ",
    "https://www.instagram.com/reel/ABC123xyz/",
])
def test_accepts_public_video_links(good, tmp_path, fake_ytdlp):
    script, _, _ = fake_ytdlp
    assert link_download.validate_url(good) == good
    with make_client(tmp_path, script) as client:
        assert client.post("/api/v1/videos/from-link", headers=MASTER, json={"url": good}).status_code == 202


def test_post_needs_the_master_key(tmp_path, fake_ytdlp):
    script, _, _ = fake_ytdlp
    with make_client(tmp_path, script) as client:
        assert client.post("/api/v1/videos/from-link", json={"url": "https://www.tiktok.com/@x/video/1"}).status_code == 401
        assert client.post("/api/v1/videos/from-link", headers={"X-API-Key": "wrong"},
                           json={"url": "https://www.tiktok.com/@x/video/1"}).status_code == 401
        assert client.get("/api/v1/videos/from-link").status_code == 401


def test_missing_ytdlp_returns_503(tmp_path):
    with make_client(tmp_path, "/nonexistent/yt-dlp") as client:
        r = client.post("/api/v1/videos/from-link", headers=MASTER,
                        json={"url": "https://www.tiktok.com/@x/video/1"})
        assert r.status_code == 503
        assert "yt-dlp" in r.text and "brew install" in r.text


def test_unknown_job_is_404(tmp_path, fake_ytdlp):
    script, _, _ = fake_ytdlp
    with make_client(tmp_path, script) as client:
        assert client.get("/api/v1/videos/from-link/" + "0" * 32, headers=MASTER).status_code == 404


# --------------------------------------------------------------------------- happy path


def test_happy_path_downloads_registers_and_thumbnails(tmp_path, fake_ytdlp):
    script, log, canned = fake_ytdlp
    with make_client(tmp_path, script) as client:
        job = post_link(client)
        assert job["status"] in ("queued", "downloading")
        job = wait_for_job(client, job["id"])
        assert job["status"] == "ready", job
        assert job["title"] == "Test clip"
        assert job["site"] == "tiktok"
        assert job["percent"] == 100.0
        assert job["downloaded_bytes"] == job["total_bytes"] == canned.stat().st_size
        upload_id = job["upload_id"]
        assert upload_id

        # Registered exactly like a finished upload: registry + file on disk.
        settings = client.settings
        assert (settings.registry_dir / f"{upload_id}.json").is_file()
        stored = [p for p in settings.final_dir.iterdir() if upload_id[:8] in p.name]
        assert len(stored) == 1 and stored[0].stat().st_size == canned.stat().st_size

        # Visible in the library catalogue with a thumbnail.
        deadline = time.monotonic() + 20
        doc = None
        while time.monotonic() < deadline:
            docs = client.get("/api/v1/uploads", headers=MASTER, params={"status": "complete"}).json()["items"]
            doc = next((d for d in docs if d["upload_id"] == upload_id), None)
            if doc and doc.get("thumbnail_status") == "ready":
                break
            time.sleep(0.5)
        assert doc is not None, "downloaded video never appeared in the catalogue"
        assert doc["thumbnail_status"] == "ready", doc
        assert client.get(f"/api/v1/videos/{upload_id}/thumbnail", headers=MASTER).status_code == 200

        # The fake yt-dlp was asked for info first, then the download.
        argv = log.read_text()
        assert "-J" in argv and "video.%(ext)s" in argv


def test_list_reports_jobs_and_availability(tmp_path, fake_ytdlp):
    script, _, _ = fake_ytdlp
    with make_client(tmp_path, script) as client:
        job = post_link(client)
        body = client.get("/api/v1/videos/from-link", headers=MASTER).json()
        assert body["ytdlp_available"] is True
        assert [j["id"] for j in body["jobs"]] == [job["id"]]
        wait_for_job(client, job["id"])
        assert client.get("/api/v1/videos/from-link", headers=MASTER).json()["jobs"][0]["status"] == "ready"


def test_two_downloads_both_finish_with_different_videos(tmp_path, fake_ytdlp):
    script, _, _ = fake_ytdlp
    with make_client(tmp_path, script) as client:
        first = post_link(client, "https://www.tiktok.com/@a/video/111")
        second = post_link(client, "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        first = wait_for_job(client, first["id"])
        second = wait_for_job(client, second["id"])
        assert first["status"] == "ready" and second["status"] == "ready"
        assert first["upload_id"] != second["upload_id"]
        # One at a time: the second finished after the first.
        assert second["finished_at"] >= first["finished_at"]


# --------------------------------------------------------------------------- failure paths


def test_oversize_link_fails_cleanly(tmp_path, fake_ytdlp, monkeypatch):
    script, _, canned = fake_ytdlp
    info = {"title": "Big clip", "extractor_key": "youtube", "duration": 600,
            "filesize": 3 * 1024 * 1024, "ext": "mp4", "id": "big"}
    monkeypatch.setenv("FAKE_YTDLP_INFO", json.dumps(info))
    with make_client(tmp_path, script, whatsapp_max_bytes=1024 * 1024) as client:
        job = wait_for_job(client, post_link(client)["id"])
        assert job["status"] == "failed", job
        assert "larger than" in job["error"] and "1 MB" in job["error"]


def test_info_failure_marks_the_job_failed(tmp_path, fake_ytdlp, monkeypatch):
    script, _, _ = fake_ytdlp
    monkeypatch.setenv("FAKE_YTDLP_FAIL", "info")
    with make_client(tmp_path, script) as client:
        job = wait_for_job(client, post_link(client)["id"])
        assert job["status"] == "failed", job
        assert job["error"]


def test_download_failure_marks_the_job_failed(tmp_path, fake_ytdlp, monkeypatch):
    script, _, _ = fake_ytdlp
    monkeypatch.setenv("FAKE_YTDLP_FAIL", "download")
    with make_client(tmp_path, script) as client:
        job = wait_for_job(client, post_link(client)["id"])
        assert job["status"] == "failed", job
        assert "fragment" in job["error"]


# --------------------------------------------------------------------------- the downloader itself


def test_fetch_info_parses_yt_dlp_json(tmp_path, fake_ytdlp):
    script, _, canned = fake_ytdlp
    info = link_download.fetch_info("https://www.tiktok.com/@x/video/1", str(script))
    assert info == {"title": "Test clip", "site": "tiktok", "duration": 12.5,
                    "size": canned.stat().st_size, "ext": "mp4"}


def test_download_reports_progress_and_returns_the_file(tmp_path, fake_ytdlp):
    script, _, canned = fake_ytdlp
    seen = []
    out = link_download.download("https://www.tiktok.com/@x/video/1", tmp_path / "dl",
                                 str(script), 2000 * 1024 * 1024,
                                 on_progress=lambda d, t, p: seen.append((d, t, p)))
    assert out.is_file() and out.stat().st_size == canned.stat().st_size
    assert (canned.stat().st_size // 2, canned.stat().st_size, 50.0) in seen
    assert (canned.stat().st_size, canned.stat().st_size, 100.0) in seen


def test_ytdlp_available_checks_path_and_name(tmp_path, fake_ytdlp):
    script, _, _ = fake_ytdlp
    assert link_download.ytdlp_available(str(script)) is True
    assert link_download.ytdlp_available("/nonexistent/yt-dlp") is False
    assert link_download.ytdlp_available("") is False
