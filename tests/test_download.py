"""The server-to-server download/stream routes: GET|HEAD /api/v1/videos/{id}/download and GET /api/v1/videos/{id}."""
import asyncio
import hashlib
import json
import logging
import os
import time

import pytest
from dataclasses import replace
from fastapi.testclient import TestClient
from urllib.parse import parse_qs, urlparse

from app import cleanup, main, storage
from app.config import Settings
from app.main import UNSATISFIABLE, _content_disposition, _iter_file, _parse_range, create_app

MASTER = {"X-API-Key": "secret"}
SIZE = 3 * 1024 * 1024 + 123


def fake_mp4(size: int) -> bytes:
    head = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
    return head + os.urandom(size - len(head))


@pytest.fixture
def settings(tmp_path):
    return Settings(
        data_dir=tmp_path, api_key="secret", max_upload_bytes=50 * 1024 * 1024,
        min_free_bytes=0, write_buffer_bytes=64 * 1024, cleanup_interval_seconds=3600,
    )


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as c:
        yield c


def finish(client, data, name="clip.mp4"):
    """Upload and complete a video through the real API; returns (upload_id, stored_as, token headers)."""
    info = client.post("/api/v1/uploads", headers=MASTER, json={
        "filename": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}).json()
    uid, tok = info["upload_id"], {"X-Upload-Token": info["upload_token"]}
    assert client.patch(f"/api/v1/uploads/{uid}", headers={**tok, "Upload-Offset": "0"}, content=data).status_code == 200
    done = client.post(f"/api/v1/uploads/{uid}/complete", headers=tok)
    assert done.status_code == 200
    return uid, done.json()["stored_as"], tok


@pytest.fixture
def video(client):
    data = fake_mp4(SIZE)
    uid, stored_as, tok = finish(client, data)
    return {"id": uid, "data": data, "stored_as": stored_as, "token": tok}


def download(client, uid, headers=None, **kw):
    return client.get(f"/api/v1/videos/{uid}/download", headers={**MASTER, **(headers or {})}, **kw)


def tamper(settings, uid, **changes):
    path = storage.registry_path(settings, uid)
    entry = json.loads(path.read_text())
    entry.update(changes)
    path.write_text(json.dumps(entry))


# ------------------------------------------------------------------ authorised download


def test_download_returns_exact_bytes_with_safe_headers(client, video):
    r = download(client, video["id"])
    assert r.status_code == 200
    assert r.content == video["data"]
    assert r.headers["content-type"] == "video/mp4"
    assert r.headers["content-length"] == str(SIZE)
    assert r.headers["accept-ranges"] == "bytes"
    assert r.headers["etag"] == f'"{hashlib.sha256(video["data"]).hexdigest()}"'
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "private, no-store"
    disposition = r.headers["content-disposition"]
    assert disposition.startswith("attachment;") and 'filename="clip.mp4"' in disposition
    assert "filename*=UTF-8''clip.mp4" in disposition


def test_inline_disposition_and_invalid_value(client, video):
    r = download(client, video["id"], params={"disposition": "inline"})
    assert r.headers["content-disposition"].startswith("inline;")
    assert download(client, video["id"], params={"disposition": "../../x"}).status_code == 422


def test_unicode_name_is_percent_encoded_and_headers_stay_ascii(client):
    data = fake_mp4(60_000)
    uid, _, _ = finish(client, data, name='فيديو العقار "الرياض".mp4')
    r = download(client, uid)
    assert r.status_code == 200
    disposition = r.headers["content-disposition"]
    disposition.encode("ascii")  # header values must be plain ASCII
    assert "filename*=UTF-8''%D9%81" in disposition
    assert disposition.count('"') == 2  # only the fallback's own quotes


@pytest.mark.parametrize("nasty", ['a"b.mp4', "a\r\nSet-Cookie: x=1.mp4", "../../etc/passwd", "a;b\\c.mp4", "", "\x00.mp4"])
def test_content_disposition_never_allows_header_injection(nasty):
    header = _content_disposition("attachment", nasty)
    assert "\r" not in header and "\n" not in header and "\x00" not in header
    fallback = header.split('filename="')[1].split('"')[0]
    assert all(c.isalnum() or c in "._ -" for c in fallback)
    assert "/" not in header.split("filename*=")[1]


def test_metadata_route(client, video):
    r = client.get(f"/api/v1/videos/{video['id']}", headers=MASTER)
    assert r.status_code == 200
    body = r.json()
    assert body["size"] == SIZE and body["content_type"] == "video/mp4" and body["filename"] == "clip.mp4"
    assert body["sha256"] == hashlib.sha256(video["data"]).hexdigest()
    assert "stored_as" not in body and str(client.app.state.settings.data_dir) not in json.dumps(body)
    assert client.get("/api/v1/videos/" + "a" * 32, headers=MASTER).status_code == 404


def test_head_returns_headers_and_no_body(client, video):
    r = client.head(f"/api/v1/videos/{video['id']}/download", headers=MASTER)
    assert r.status_code == 200 and r.content == b""
    assert r.headers["content-length"] == str(SIZE) and r.headers["content-type"] == "video/mp4"


# ------------------------------------------------------------------ ranges (resume / seeking)


@pytest.mark.parametrize("header, start, end", [
    ("bytes=0-99", 0, 99),
    ("bytes=1000-", 1000, SIZE - 1),
    ("bytes=-50", SIZE - 50, SIZE - 1),
    (f"bytes=10-{SIZE * 10}", 10, SIZE - 1),  # end past EOF is clamped
])
def test_single_range_is_served_as_206(client, video, header, start, end):
    r = download(client, video["id"], headers={"Range": header})
    assert r.status_code == 206
    assert r.content == video["data"][start:end + 1]
    assert r.headers["content-range"] == f"bytes {start}-{end}/{SIZE}"
    assert r.headers["content-length"] == str(end - start + 1)


@pytest.mark.parametrize("header", [f"bytes={SIZE}-", f"bytes={SIZE + 5}-{SIZE + 9}", "bytes=-0"])
def test_unsatisfiable_range_is_416(client, video, header):
    r = download(client, video["id"], headers={"Range": header})
    assert r.status_code == 416 and r.headers["content-range"] == f"bytes */{SIZE}"


@pytest.mark.parametrize("header", ["bytes=0-1,5-9", "items=0-5", "bytes=abc", "bytes=9-3", "bytes=", "garbage"])
def test_multi_range_or_malformed_range_serves_the_whole_file(client, video, header):
    r = download(client, video["id"], headers={"Range": header})
    assert r.status_code == 200 and r.content == video["data"]


def test_if_range_with_stale_etag_sends_everything(client, video):
    etag = download(client, video["id"]).headers["etag"]
    ok = download(client, video["id"], headers={"Range": "bytes=0-9", "If-Range": etag})
    stale = download(client, video["id"], headers={"Range": "bytes=0-9", "If-Range": '"old"'})
    assert ok.status_code == 206 and stale.status_code == 200 and len(stale.content) == SIZE


def test_parse_range_unit():
    assert _parse_range("bytes=0-0", 10) == (0, 0)
    assert _parse_range("bytes=5-", 10) == (5, 9)
    assert _parse_range("bytes=-3", 10) == (7, 9)
    assert _parse_range("bytes=-100", 10) == (0, 9)
    assert _parse_range("bytes=10-", 10) is UNSATISFIABLE
    assert _parse_range("bytes=7-3", 10) is None


# ------------------------------------------------------------------ who may download


def test_download_requires_the_master_key(client, video):
    uid = video["id"]
    assert client.get(f"/api/v1/videos/{uid}/download").status_code == 401
    assert client.get(f"/api/v1/videos/{uid}/download", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.head(f"/api/v1/videos/{uid}/download").status_code == 401
    assert client.get(f"/api/v1/videos/{uid}", headers={"X-API-Key": "wrong"}).status_code == 401


def test_the_uploaders_own_token_cannot_download(client, video):
    """Upload tokens are for sending bytes, never for reading a video back."""
    uid = video["id"]
    assert client.get(f"/api/v1/videos/{uid}/download", headers=video["token"]).status_code == 401
    assert client.get(f"/api/v1/videos/{uid}", headers=video["token"]).status_code == 401


def test_error_responses_do_not_leak_paths(client, video):
    r = client.get(f"/api/v1/videos/{video['id']}/download", headers={"X-API-Key": "wrong"})
    assert str(client.app.state.settings.data_dir) not in r.text and video["stored_as"] not in r.text


def test_whatsapp_link_lives_long_enough_to_cover_conversion(client, settings, video):
    """The link WAHA downloads is signed before conversion, but WAHA only fetches it
    after the conversion finishes — so its TTL must cover the conversion timeout,
    or a slow transcode ends with WAHA reporting the file as not found (expired link)."""
    s = replace(settings, public_url="http://waha-sees:8000")   # Settings is frozen
    uid = video["id"]
    link = main._whatsapp_link(s, uid)
    assert link.startswith(f"http://waha-sees:8000/api/v1/videos/{uid}/download?exp=")
    exp = int(parse_qs(urlparse(link).query)["exp"][0])
    assert 890 <= exp - int(time.time()) <= 900
    ttl = s.whatsapp_convert_timeout_seconds + 300
    long_link = main._whatsapp_link(s, uid, ttl)
    exp = int(parse_qs(urlparse(long_link).query)["exp"][0])
    assert exp - int(time.time()) >= settings.whatsapp_convert_timeout_seconds
    # the signed link downloads the video without the master key, as WAHA would fetch it
    u = urlparse(long_link)
    r = client.get(u.path + "?" + u.query)
    assert r.status_code == 200 and r.content == video["data"]


# ------------------------------------------------------------------ invalid, unknown and expired references


@pytest.mark.parametrize("ref", [
    "nothex", "A" * 32, "0" * 31, "0" * 33, "g" * 32, "a" * 32,
    "..%2F..%2Fetc%2Fpasswd", "%2e%2e%2f%2e%2e%2fetc%2fpasswd", "clip-12345678.mp4", "..",
])
def test_invalid_or_unknown_references_are_404(client, video, ref):
    assert client.get(f"/api/v1/videos/{ref}/download", headers=MASTER).status_code == 404
    assert client.get(f"/api/v1/videos/{ref}", headers=MASTER).status_code == 404


def test_an_unfinished_upload_cannot_be_downloaded(client):
    data = fake_mp4(100_000)
    info = client.post("/api/v1/uploads", headers=MASTER, json={
        "filename": "a.mp4", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}).json()
    tok = {"X-Upload-Token": info["upload_token"]}
    client.patch(f"/api/v1/uploads/{info['upload_id']}", headers={**tok, "Upload-Offset": "0"}, content=data[:50_000])
    assert download(client, info["upload_id"]).status_code == 404


def test_a_failed_upload_leaves_no_registry_entry(client, settings):
    data = fake_mp4(80_000)
    info = client.post("/api/v1/uploads", headers=MASTER, json={"filename": "a.mp4", "size": len(data), "sha256": "f" * 64}).json()
    tok = {"X-Upload-Token": info["upload_token"]}
    client.patch(f"/api/v1/uploads/{info['upload_id']}", headers={**tok, "Upload-Offset": "0"}, content=data)
    assert client.post(f"/api/v1/uploads/{info['upload_id']}/complete", headers=tok).status_code == 422
    assert list(settings.registry_dir.iterdir()) == []
    assert download(client, info["upload_id"]).status_code == 404


def test_a_failed_move_removes_the_registry_entry(settings, monkeypatch):
    def boom(source, destination):
        raise OSError("disk full")

    monkeypatch.setattr(storage, "move_into_place", boom)
    with TestClient(create_app(settings), raise_server_exceptions=False) as c:
        data = fake_mp4(80_000)
        info = c.post("/api/v1/uploads", headers=MASTER, json={
            "filename": "a.mp4", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}).json()
        tok = {"X-Upload-Token": info["upload_token"]}
        c.patch(f"/api/v1/uploads/{info['upload_id']}", headers={**tok, "Upload-Offset": "0"}, content=data)
        assert c.post(f"/api/v1/uploads/{info['upload_id']}/complete", headers=tok).status_code == 500
        assert list(settings.registry_dir.iterdir()) == []


def test_a_removed_file_is_410(client, settings, video):
    (settings.final_dir / video["stored_as"]).unlink()
    r = download(client, video["id"])
    assert r.status_code == 410 and "no longer" in r.json()["detail"]
    assert client.get(f"/api/v1/videos/{video['id']}", headers=MASTER).status_code == 410


def test_a_file_that_changed_size_is_410_not_served(client, settings, video):
    with open(settings.final_dir / video["stored_as"], "ab") as f:
        f.write(b"extra")
    assert download(client, video["id"]).status_code == 410


# ------------------------------------------------------------------ path traversal and files not uploaded here


@pytest.mark.parametrize("bad_name", [
    "../secret.txt", "../../etc/passwd", "/etc/passwd", "sub/../x.mp4", "..", ".", "a\\b.mp4", "x\x00.mp4", "",
])
def test_a_tampered_registry_cannot_point_outside_videos(client, settings, video, bad_name):
    secret = settings.data_dir / "secret.txt"
    secret.write_bytes(b"TOP-SECRET")
    tamper(settings, video["id"], stored_as=bad_name, size=len(b"TOP-SECRET"))
    r = download(client, video["id"])
    assert r.status_code in (404, 410) and b"TOP-SECRET" not in r.content


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="needs O_NOFOLLOW")
def test_a_symlink_in_videos_is_never_followed(client, settings, video):
    outside = settings.data_dir / "outside.mp4"
    outside.write_bytes(video["data"])  # same size, so only the symlink check can stop it
    stored = settings.final_dir / video["stored_as"]
    stored.unlink()
    os.symlink(outside, stored)
    r = download(client, video["id"])
    assert r.status_code == 404 and video["data"][:64] not in r.content


def test_a_directory_is_not_served(client, settings, video):
    (settings.final_dir / "adir").mkdir()
    tamper(settings, video["id"], stored_as="adir", size=(settings.final_dir / "adir").stat().st_size)
    assert download(client, video["id"]).status_code == 404


def test_files_not_uploaded_through_the_service_cannot_be_reached(client, settings, caplog):
    manual = settings.final_dir / "manual-deadbeef.mp4"
    manual.write_bytes(fake_mp4(10_000))
    for ref in ("manual-deadbeef.mp4", "manual-deadbeef", "deadbeef" * 4, hashlib.md5(b"manual").hexdigest()):
        assert client.get(f"/api/v1/videos/{ref}/download", headers=MASTER).status_code == 404
    # ... and the operator is told about it at startup
    with caplog.at_level(logging.WARNING, logger="video_upload"):
        with TestClient(create_app(settings)):
            pass
    assert "not in the registry" in caplog.text and "manual-deadbeef.mp4" in caplog.text


# ------------------------------------------------------------------ the registry outlives cleanup and restarts


def test_registry_survives_the_cleanup_sweep(client, settings, video):
    old = time.time() - 48 * 3600
    for path in (storage.meta_path(settings, video["id"]),):
        os.utime(path, (old, old))
    cleanup.cleanup_once(settings, busy_ids=set())
    assert not storage.meta_path(settings, video["id"]).exists()  # staging record is gone...
    assert download(client, video["id"]).content == video["data"]  # ...the video is still reachable


def test_startup_registers_uploads_completed_before_the_registry_existed(settings, video, client):
    storage.registry_path(settings, video["id"]).unlink()  # as if completed by the previous version
    assert download(client, video["id"]).status_code == 404
    with TestClient(create_app(settings)) as restarted:
        assert download(restarted, video["id"]).content == video["data"]


# ------------------------------------------------------------------ streaming behaviour and failures


class FlakyHandle:
    """Wraps a real file; fails or ends early after `ok_reads` reads."""

    def __init__(self, real, ok_reads, mode):
        self.real, self.ok_reads, self.mode, self.reads, self.closed_by_server = real, ok_reads, mode, 0, False

    def seek(self, *args):
        return self.real.seek(*args)

    def read(self, n):
        self.reads += 1
        if self.reads > self.ok_reads:
            if self.mode == "error":
                raise OSError("disk went away")
            return b""  # file shorter than promised
        return self.real.read(n)

    def close(self):
        self.closed_by_server = True
        self.real.close()


@pytest.mark.parametrize("mode", ["error", "short"])
def test_a_stream_failure_cuts_the_download_short_and_closes_the_file(settings, video, client, monkeypatch, caplog, mode):
    monkeypatch.setattr(main, "STREAM_CHUNK_BYTES", 64 * 1024)
    handles = []
    real_open = storage.open_registered_video

    def flaky_open(s, entry):
        real, size = real_open(s, entry)
        handles.append(FlakyHandle(real, ok_reads=3, mode=mode))
        return handles[-1], size

    monkeypatch.setattr(storage, "open_registered_video", flaky_open)
    with caplog.at_level(logging.ERROR, logger="video_upload"):
        with TestClient(create_app(settings), raise_server_exceptions=False) as c:
            try:
                r = c.get(f"/api/v1/videos/{video['id']}/download", headers=MASTER)
                received = len(r.content)
            except Exception:  # some clients raise on a connection cut mid-body
                received = 0
    assert received < SIZE  # never a complete-looking file
    assert handles and handles[-1].closed_by_server
    assert "Failed while streaming" in caplog.text


def test_closing_the_stream_early_closes_the_file(settings, video):
    """A client that disconnects part-way must not leak the file handle."""
    entry = storage.load_registry_entry(settings, video["id"])
    handle, size = storage.open_registered_video(settings, entry)

    async def scenario():
        stream = _iter_file(handle, 0, size)
        first = await stream.__anext__()
        await stream.aclose()
        return len(first)

    assert asyncio.run(scenario()) <= main.STREAM_CHUNK_BYTES
    assert handle.closed


def test_streaming_reads_in_bounded_chunks_from_the_requested_offset(settings, video, monkeypatch):
    monkeypatch.setattr(main, "STREAM_CHUNK_BYTES", 100_000)
    entry = storage.load_registry_entry(settings, video["id"])
    handle, _ = storage.open_registered_video(settings, entry)

    async def collect():
        return [chunk async for chunk in _iter_file(handle, 12_345, 450_000)]

    chunks = asyncio.run(collect())
    assert max(map(len, chunks)) <= 100_000 and len(chunks) == 5
    assert b"".join(chunks) == video["data"][12_345:12_345 + 450_000]
