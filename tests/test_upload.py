import hashlib
import os
import time

import pytest
from fastapi.testclient import TestClient

from app import cleanup, storage, validation
from app.config import Settings
from app.main import create_app

KEY = {"X-API-Key": "secret"}


def fake_mp4(size: int) -> bytes:
    """Bytes with a valid MP4 'ftyp' header followed by pseudo-random payload."""
    head = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
    return head + os.urandom(size - len(head))


@pytest.fixture
def settings(tmp_path):
    return Settings(
        data_dir=tmp_path,
        api_key="secret",
        max_upload_bytes=10 * 1024 * 1024,
        min_free_bytes=0,
        write_buffer_bytes=64 * 1024,
        stale_after_seconds=60,
        cleanup_interval_seconds=3600,
    )


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as c:
        yield c


def create(client, name, data, sha=None):
    return client.post(
        "/api/v1/uploads",
        headers=KEY,
        json={"filename": name, "size": len(data), "sha256": sha or hashlib.sha256(data).hexdigest()},
    )


def patch(client, upload_id, offset, data):
    return client.patch(f"/api/v1/uploads/{upload_id}", headers={**KEY, "Upload-Offset": str(offset)}, content=data)


# ------------------------------------------------------------------ happy paths


def test_single_request_upload(client, settings):
    data = fake_mp4(500_000)
    upload_id = create(client, "clip.mp4", data).json()["upload_id"]

    r = patch(client, upload_id, 0, data)
    assert r.status_code == 200 and r.json()["complete"] is True

    r = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=KEY)
    assert r.status_code == 200 and r.json()["status"] == "complete"

    stored = settings.final_dir / r.json()["stored_as"]
    assert stored.read_bytes() == data
    assert not storage.part_path(settings, upload_id).exists()  # moved, not copied


def test_chunked_upload_with_resume(client, settings):
    data = fake_mp4(900_000)
    upload_id = create(client, "movie.mp4", data).json()["upload_id"]

    assert patch(client, upload_id, 0, data[:300_000]).json()["offset"] == 300_000

    # "Connection dropped": client asks where to resume.
    status = client.get(f"/api/v1/uploads/{upload_id}", headers=KEY).json()
    assert status["offset"] == 300_000

    assert patch(client, upload_id, 300_000, data[300_000:]).json()["complete"] is True
    r = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=KEY)
    assert r.status_code == 200
    assert (settings.final_dir / r.json()["stored_as"]).read_bytes() == data


def test_complete_is_idempotent(client):
    data = fake_mp4(50_000)
    upload_id = create(client, "a.mp4", data).json()["upload_id"]
    patch(client, upload_id, 0, data)
    first = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=KEY).json()
    second = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=KEY).json()
    assert first == second


def test_arabic_filename_is_kept_but_sanitised(client, settings):
    data = fake_mp4(40_000)
    upload_id = create(client, "../../فيديو العقار.mp4", data).json()["upload_id"]
    patch(client, upload_id, 0, data)
    stored = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=KEY).json()["stored_as"]
    assert "فيديو" in stored and "/" not in stored and ".." not in stored
    assert (settings.final_dir / stored).exists()


# ------------------------------------------------------------------ rejections


def test_auth_required(client):
    assert client.get("/api/v1/videos").status_code == 401
    assert client.post("/api/v1/uploads", json={}).status_code == 401
    assert client.get("/health").status_code == 200  # health stays open


def test_bad_extension_rejected(client):
    r = create(client, "notes.txt", b"hello world" * 10)
    assert r.status_code == 415


def test_too_large_rejected(client):
    r = client.post("/api/v1/uploads", headers=KEY,
                    json={"filename": "big.mp4", "size": 11 * 1024 * 1024, "sha256": "0" * 64})
    assert r.status_code == 413


def test_fake_video_rejected_before_anything_is_written(client, settings):
    data = b"MZ" + b"\x00" * 200_000  # an .exe renamed to .mp4
    upload_id = create(client, "evil.mp4", data).json()["upload_id"]
    r = patch(client, upload_id, 0, data)
    assert r.status_code == 415
    assert storage.load_record(settings, upload_id) is None  # upload removed
    assert not storage.part_path(settings, upload_id).exists()


def test_wrong_container_for_extension_rejected(client):
    mkv_head = b"\x1a\x45\xdf\xa3" + os.urandom(50_000)
    upload_id = create(client, "x.mp4", mkv_head).json()["upload_id"]
    assert patch(client, upload_id, 0, mkv_head).status_code == 415


def test_offset_mismatch_returns_server_offset(client):
    data = fake_mp4(200_000)
    upload_id = create(client, "a.mp4", data).json()["upload_id"]
    patch(client, upload_id, 0, data[:100_000])
    r = patch(client, upload_id, 0, data[:100_000])  # replayed chunk
    assert r.status_code == 409
    assert r.headers["Upload-Offset"] == "100000"
    assert r.json()["detail"]["offset"] == 100_000


def test_body_larger_than_declared_rejected(client):
    data = fake_mp4(100_000)
    upload_id = create(client, "a.mp4", data).json()["upload_id"]
    assert patch(client, upload_id, 0, data + b"extra").status_code == 413


def test_hash_mismatch_detected_and_upload_discarded(client, settings):
    data = fake_mp4(120_000)
    upload_id = create(client, "a.mp4", data, sha="f" * 64).json()["upload_id"]
    patch(client, upload_id, 0, data)
    r = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=KEY)
    assert r.status_code == 422 and "SHA-256" in r.json()["detail"]
    assert list(settings.final_dir.iterdir()) == []
    assert storage.load_record(settings, upload_id) is None


def test_complete_before_all_bytes_is_409(client):
    data = fake_mp4(100_000)
    upload_id = create(client, "a.mp4", data).json()["upload_id"]
    patch(client, upload_id, 0, data[:10_000])
    r = client.post(f"/api/v1/uploads/{upload_id}/complete", headers=KEY)
    assert r.status_code == 409 and r.json()["detail"]["offset"] == 10_000


def test_path_traversal_ids_are_not_found(client):
    assert client.get("/api/v1/uploads/..%2F..%2Fetc%2Fpasswd", headers=KEY).status_code == 404
    assert client.get("/api/v1/uploads/not-a-real-id", headers=KEY).status_code == 404


def test_insufficient_disk_space_rejected(settings):
    tight = Settings(**{**settings.__dict__, "min_free_bytes": 10**18})
    with TestClient(create_app(tight)) as c:
        assert create(c, "a.mp4", fake_mp4(10_000)).status_code == 507


def test_abort_deletes_partial_file(client, settings):
    data = fake_mp4(100_000)
    upload_id = create(client, "a.mp4", data).json()["upload_id"]
    patch(client, upload_id, 0, data[:50_000])
    assert client.delete(f"/api/v1/uploads/{upload_id}", headers=KEY).status_code == 204
    assert list(settings.staging_dir.iterdir()) == []


# ------------------------------------------------------------------ memory & cleanup


def test_upload_is_streamed_not_buffered(client, settings):
    """A 8 MiB body must reach disk in buffer-sized writes, not as one block."""
    data = fake_mp4(8 * 1024 * 1024)
    big = Settings(**{**settings.__dict__, "max_upload_bytes": 16 * 1024 * 1024})
    with TestClient(create_app(big)) as c:
        upload_id = create(c, "big.mp4", data).json()["upload_id"]
        r = c.patch(
            f"/api/v1/uploads/{upload_id}",
            headers={**KEY, "Upload-Offset": "0"},
            content=(data[i:i + 65536] for i in range(0, len(data), 65536)),  # generator => chunked body
        )
        assert r.status_code == 200 and r.json()["offset"] == len(data)


def test_cleanup_removes_only_stale_uploads(client, settings):
    old = create(client, "old.mp4", fake_mp4(50_000)).json()["upload_id"]
    fresh = create(client, "new.mp4", fake_mp4(50_000)).json()["upload_id"]
    orphan = settings.staging_dir / ("a" * 32 + ".part")
    orphan.write_bytes(b"x")

    past = time.time() - 3600
    for path in (storage.part_path(settings, old), storage.meta_path(settings, old), orphan):
        os.utime(path, (past, past))

    removed = cleanup.cleanup_once(settings, busy_ids=set())
    assert removed == 2
    assert storage.load_record(settings, old) is None
    assert storage.load_record(settings, fresh) is not None
    assert not orphan.exists()


def test_cleanup_skips_uploads_being_written(client, settings):
    upload_id = create(client, "busy.mp4", fake_mp4(50_000)).json()["upload_id"]
    past = time.time() - 3600
    for path in (storage.part_path(settings, upload_id), storage.meta_path(settings, upload_id)):
        os.utime(path, (past, past))
    assert cleanup.cleanup_once(settings, busy_ids={upload_id}) == 0


# ------------------------------------------------------------------ pure helpers


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("movie.MP4", "movie.mp4"),
        ("../../etc/passwd.mp4", "passwd.mp4"),
        ("C:\\Users\\me\\clip.mov", "clip.mov"),
        ("my clip (final)!.mkv", "my_clip__final.mkv"),
        ("...", "video"),
    ],
)
def test_safe_filename(raw, expected):
    assert validation.safe_filename(raw) == expected
