"""Section B security: start-up refusal, key length, link secret, read-only key,
shorter WhatsApp links, auth rate limiting, ffmpeg protocol whitelist,
disabled docs, minimal /health, security headers and the CSP nonce."""
import os
import time

import mongomock
import pytest
from fastapi.testclient import TestClient

from app import media, storage, validation
from app.catalog import Catalog
from app.config import MiB, Settings, load_settings
from app.main import _sign, _whatsapp_link_ttl, create_app
from app.rate_limit import AuthRateLimiter
from app.whatsapp import WhatsAppService
from test_whatsapp import MASTER, FakeBackend, already_logged_in, upload

READONLY = {"X-API-Key": "readonly-key"}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in list(os.environ):
        if key.startswith("VIDEO_UPLOAD_"):
            monkeypatch.delenv(key, raising=False)


def make_app(tmp_path, whatsapp=False, **settings_kw):
    settings_kw.setdefault("api_key", "secret")
    settings = Settings(data_dir=tmp_path, min_free_bytes=0, **settings_kw)
    svc = None
    if whatsapp:
        svc = WhatsAppService(settings, backend_factory=lambda: FakeBackend(already_logged_in),
                              out=lambda *_: None)
    cat = Catalog(mongomock.MongoClient(tz_aware=True)["t"]["videos"])
    return TestClient(create_app(settings, cat, whatsapp=svc))


# --------------------------------------------------------------------------- B1: start-up refusal and key length


def test_startup_refuses_non_local_host_without_key(monkeypatch):
    monkeypatch.setenv("VIDEO_UPLOAD_HOST", "0.0.0.0")
    with pytest.raises(ValueError, match="VIDEO_UPLOAD_API_KEY"):
        load_settings()


def test_startup_allows_non_local_host_with_allow_no_auth(monkeypatch):
    monkeypatch.setenv("VIDEO_UPLOAD_HOST", "0.0.0.0")
    monkeypatch.setenv("VIDEO_UPLOAD_ALLOW_NO_AUTH", "1")
    assert load_settings().host == "0.0.0.0"


def test_startup_requires_a_32_char_key(monkeypatch):
    monkeypatch.setenv("VIDEO_UPLOAD_API_KEY", "a" * 31)
    with pytest.raises(ValueError, match="at least 32"):
        load_settings()
    monkeypatch.setenv("VIDEO_UPLOAD_API_KEY", "a" * 32)
    assert load_settings().api_key == "a" * 32


def test_startup_allows_loopback_without_key(monkeypatch):
    assert load_settings().api_key is None and load_settings().host == "127.0.0.1"
    monkeypatch.setenv("VIDEO_UPLOAD_HOST", "localhost")
    assert load_settings().host == "localhost"


# --------------------------------------------------------------------------- B2: link secret and read-only key


def test_link_secret_signs_links_and_master_key_does_not(tmp_path):
    with make_app(tmp_path, link_secret="l" * 32) as c:
        uid = upload(c)
        url = c.post(f"/api/v1/videos/{uid}/link", headers=MASTER).json()["url"]
        assert c.get(url).status_code == 200
        exp = int(time.time()) + 300
        master_signed = f"/api/v1/videos/{uid}/download?exp={exp}&sig={_sign('secret', uid, exp)}"
        assert c.get(master_signed).status_code == 401


def test_link_secret_falls_back_to_master_key(tmp_path):
    with make_app(tmp_path) as c:
        uid = upload(c)
        exp = int(time.time()) + 300
        manual = f"/api/v1/videos/{uid}/download?exp={exp}&sig={_sign('secret', uid, exp)}"
        assert c.get(manual).status_code == 200


def test_readonly_key_can_read_but_not_write(tmp_path):
    with make_app(tmp_path, whatsapp=True, readonly_key="readonly-key") as c:
        for path in ("/api/v1/videos", "/api/v1/uploads", "/api/v1/whatsapp/status", "/api/v1/whatsapp/contacts",
                     "/api/v1/whatsapp/queue", "/api/v1/extracts"):
            assert c.get(path, headers=READONLY).status_code == 200, path
        assert c.get("/api/v1/videos/nope/thumbnail", headers=READONLY).status_code == 404
        assert c.post("/api/v1/uploads", headers=READONLY, json={"filename": "x.mp4", "size": 10}).status_code == 401
        assert c.post("/api/v1/whatsapp/send", headers=READONLY,
                      json={"to": "0501234567", "video_ids": []}).status_code == 401
        assert c.delete("/api/v1/videos/nope", headers=READONLY).status_code == 401
        assert c.get("/api/v1/videos", headers={"X-API-Key": "wrong"}).status_code == 401


def test_readonly_key_can_download(tmp_path):
    with make_app(tmp_path, readonly_key="readonly-key") as c:
        uid = upload(c)
        assert c.get(f"/api/v1/videos/{uid}/download", headers=READONLY).status_code == 200


# --------------------------------------------------------------------------- B3: shorter WhatsApp links


def _entry(tmp_path, stored_as="v-abc.mp4"):
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0)
    src = settings.final_dir / stored_as
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_bytes(b"data")
    entry = storage.RegistryEntry(upload_id="u1", filename="v.mp4", stored_as=stored_as,
                                  size=4, sha256="x" * 64, completed_at=0)
    return settings, entry


def test_whatsapp_link_ttl_short_when_copy_ready(tmp_path):
    settings, entry = _entry(tmp_path)
    copy = media.whatsapp_copy_path(settings.whatsapp_convert_dir, entry.stored_as)
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_bytes(b"copy")          # written after the source: at least as new
    assert _whatsapp_link_ttl(settings, entry) == 600


def test_whatsapp_link_ttl_long_when_copy_missing_or_stale(tmp_path):
    settings, entry = _entry(tmp_path)
    assert _whatsapp_link_ttl(settings, entry) == settings.whatsapp_convert_timeout_seconds + 300
    copy = media.whatsapp_copy_path(settings.whatsapp_convert_dir, entry.stored_as)
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_bytes(b"copy")
    os.utime(copy, (1000, 1000))      # older than the source: conversion may still be needed
    assert _whatsapp_link_ttl(settings, entry) == settings.whatsapp_convert_timeout_seconds + 300


# --------------------------------------------------------------------------- B4: auth rate limiting


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_rate_limiter_blocks_after_ten_failures():
    clock = FakeClock()
    lim = AuthRateLimiter(clock=clock)
    for _ in range(9):
        lim.record_failure("1.2.3.4")
        assert lim.retry_after("1.2.3.4") == 0
    lim.record_failure("1.2.3.4")
    assert 0 < lim.retry_after("1.2.3.4") <= 301   # 300 s block, rounded up to the next whole second
    assert lim.retry_after("5.6.7.8") == 0
    clock.now += 301
    assert lim.retry_after("1.2.3.4") == 0


def test_rate_limiter_window_expires_old_failures_and_reset_clears():
    clock = FakeClock()
    lim = AuthRateLimiter(clock=clock)
    for _ in range(9):
        lim.record_failure("1.2.3.4")
    clock.now += 301
    for _ in range(9):                 # the old failures no longer count
        lim.record_failure("1.2.3.4")
        assert lim.retry_after("1.2.3.4") == 0
    lim.record_failure("1.2.3.4")
    assert lim.retry_after("1.2.3.4") > 0
    lim.reset()
    assert lim.retry_after("1.2.3.4") == 0


def test_rate_limiter_blocks_repeated_bad_api_keys(tmp_path):
    with make_app(tmp_path) as c:
        for _ in range(10):
            assert c.get("/api/v1/videos", headers={"X-API-Key": "wrong"}).status_code == 401
        r = c.get("/api/v1/videos", headers={"X-API-Key": "wrong"})
        assert r.status_code == 429 and r.headers.get("retry-after")
        assert c.get("/api/v1/videos", headers=MASTER).status_code == 429   # valid key, still blocked


def test_rate_limiter_blocks_repeated_bad_upload_tokens(tmp_path):
    with make_app(tmp_path) as c:
        info = c.post("/api/v1/uploads", headers=MASTER,
                      json={"filename": "v.mp4", "size": 10, "sha256": "a" * 64}).json()
        bad = {"X-Upload-Token": "wrong", "Upload-Offset": "0"}
        for _ in range(10):
            assert c.patch(f"/api/v1/uploads/{info['upload_id']}", headers=bad, content=b"x").status_code == 401
        assert c.patch(f"/api/v1/uploads/{info['upload_id']}", headers=bad, content=b"x").status_code == 429


def test_rate_limiter_blocks_repeated_bad_signed_links(tmp_path):
    with make_app(tmp_path) as c:
        uid = upload(c)
        bad = f"/api/v1/videos/{uid}/download?exp={int(time.time()) + 300}&sig={'0' * 64}"
        for _ in range(10):
            assert c.get(bad).status_code == 401
        r = c.get(bad)
        assert r.status_code == 429 and r.headers.get("retry-after")


# --------------------------------------------------------------------------- B5: ffmpeg/ffprobe protocol whitelist


FFPROBE_SCRIPT = '''#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_LOG"], "a") as f:
    print("ffprobe", " ".join(sys.argv[1:]), file=f)
if "-show_entries" in sys.argv:
    print("12.5")
else:
    print(json.dumps({"format": {"duration": "12.5", "bit_rate": "1000000"},
                      "streams": [{"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p",
                                   "width": 640, "height": 360},
                                  {"codec_type": "audio", "codec_name": "aac"}]}))
'''

FFMPEG_SCRIPT = '''#!/usr/bin/env python3
import os, sys
from pathlib import Path
with open(os.environ["FAKE_LOG"], "a") as f:
    print("ffmpeg", " ".join(sys.argv[1:]), file=f)
out = sys.argv[-1]
if out != "-" and "-i" in sys.argv:   # an encode: create its output file (a bare -encoders listing has no output)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_bytes(b"fake")
'''


def _fake_program(tmp_path, name, content):
    p = tmp_path / name
    p.write_text(content)
    p.chmod(0o755)
    return str(p)


def test_ffmpeg_calls_use_protocol_whitelist(tmp_path, monkeypatch):
    log = tmp_path / "argv.log"
    log.write_text("")
    monkeypatch.setenv("FAKE_LOG", str(log))
    ffprobe = _fake_program(tmp_path, "ffprobe", FFPROBE_SCRIPT)
    ffmpeg = _fake_program(tmp_path, "ffmpeg", FFMPEG_SCRIPT)
    src = tmp_path / "clip.mov"
    src.write_bytes(b"fake video")
    assert media.probe(src, ffprobe)["height"] == 360
    assert media.extract_frame(src, tmp_path / "frame.jpg", at=1.0, ffmpeg=ffmpeg)
    _, how = media.prepare_for_whatsapp(src, tmp_path / "clip.wa.mp4", ffmpeg=ffmpeg, ffprobe=ffprobe)
    assert how == "remuxed"
    _, how = media.resize_for_whatsapp(src, tmp_path / "clip.r.mp4", 1 * MiB, ffmpeg=ffmpeg, ffprobe=ffprobe)
    assert how == "resized"
    assert media._test_encode(ffmpeg, "h264_nvenc") is True
    lines = log.read_text().splitlines()
    # Every call with an input carries the flag; the bare `-encoders` listing has no input to restrict.
    assert lines and all("-protocol_whitelist" in line for line in lines if "-encoders" not in line)
    for line in lines:
        if " -i " in line:
            assert line.index("-protocol_whitelist") < line.index(" -i ")
    lavfi = [line for line in lines if "lavfi" in line]
    assert lavfi and "file,pipe,lavfi" in lavfi[0]


def test_validation_ffprobe_uses_protocol_whitelist(tmp_path, monkeypatch):
    log = tmp_path / "argv.log"
    log.write_text("")
    monkeypatch.setenv("FAKE_LOG", str(log))
    ffprobe = _fake_program(tmp_path, "ffprobe", FFPROBE_SCRIPT)
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"fake video")
    validation.probe_with_ffprobe(src, ffprobe=ffprobe)   # no error: the fake reports a duration
    assert "-protocol_whitelist file,pipe" in log.read_text()


def test_verify_ffprobe_defaults_on(monkeypatch):
    assert load_settings().verify_with_ffprobe is True
    monkeypatch.setenv("VIDEO_UPLOAD_VERIFY_FFPROBE", "0")
    assert load_settings().verify_with_ffprobe is False


# --------------------------------------------------------------------------- B6: docs off, minimal /health


def test_docs_disabled_by_default(tmp_path):
    with make_app(tmp_path) as c:
        assert c.get("/api/v1/docs").status_code == 404
        assert c.get("/api/v1/redoc").status_code == 404
        assert c.get("/api/v1/openapi.json").status_code == 404
        assert c.get("/docs").status_code == 404  # docs live under the prefix now


def test_docs_enabled_when_flag_off(tmp_path):
    with make_app(tmp_path, disable_docs=False) as c:
        assert c.get("/api/v1/openapi.json").status_code == 200
        assert c.get("/api/v1/docs").status_code == 200


def test_health_minimal_without_a_valid_key(tmp_path):
    with make_app(tmp_path, readonly_key="readonly-key") as c:
        assert c.get("/health").json() == {"status": "ok"}
        assert c.get("/health", headers={"X-API-Key": "wrong"}).json() == {"status": "ok"}
        full = c.get("/health", headers=MASTER).json()
        assert full["status"] == "ok" and full["auth_required"] is True and "free_bytes" in full
        assert c.get("/health", headers=READONLY).json()["auth_required"] is True


def test_health_full_body_when_no_key_configured(tmp_path):
    with make_app(tmp_path, api_key=None) as c:
        body = c.get("/health").json()
        assert body["auth_required"] is False and "free_bytes" in body


# --------------------------------------------------------------------------- B7: security headers and the CSP nonce


def test_security_headers_on_api_and_pages(tmp_path):
    with make_app(tmp_path) as c:
        for path in ("/health", "/api/v1/videos"):
            r = c.get(path, headers=MASTER)
            assert r.headers["x-content-type-options"] == "nosniff"
            assert r.headers["x-frame-options"] == "DENY"
            assert r.headers["referrer-policy"] == "no-referrer"
        r = c.get("/dashboard")
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["x-frame-options"] == "DENY"


def test_pages_carry_a_strict_csp_and_lumenstudio_a_nonce(tmp_path):
    # v45: the SPA pages carry the strict CSP (external hashed bundle,
    # zero inline styles — no nonce, no 'unsafe-inline'); only the
    # hand-written LumenStudio page still gets a per-response nonce.
    with make_app(tmp_path) as c:
        for path in ("/dashboard", "/upload", "/whatsapp"):
            r = c.get(path)
            assert r.status_code == 200, path
            csp = r.headers["content-security-policy"]
            script_src = csp.split("script-src")[1].split(";")[0]
            assert "'self'" in script_src and "'wasm-unsafe-eval'" in script_src
            assert "'unsafe-inline'" not in csp and "'unsafe-eval'" not in csp
            assert "nonce-" not in csp
            style_src = csp.split("style-src")[1].split(";")[0]
            assert "'unsafe-inline'" not in style_src
        first = c.get("/lumenstudio")
        assert first.status_code == 200
        csp = first.headers["content-security-policy"]
        nonce = csp.split("'nonce-")[1].split("'")[0]
        assert f'<script nonce="{nonce}"' in first.text
        assert "fonts.googleapis.com" in csp
        assert "fonts.gstatic.com" in csp
        second = c.get("/lumenstudio")   # a fresh nonce on every response
        assert second.headers["content-security-policy"] != csp


# --------------------------------------------------------------------------- B9: smaller default batch


def test_batch_max_default_is_50(monkeypatch):
    assert load_settings().whatsapp_batch_max == 50
    monkeypatch.setenv("VIDEO_UPLOAD_WHATSAPP_BATCH_MAX", "200")
    assert load_settings().whatsapp_batch_max == 200
