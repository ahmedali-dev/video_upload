"""Section C: periodic WhatsApp housekeeping (C1) and X-Accel-Redirect downloads (C3)."""
import asyncio
import os
import sqlite3
import time

import mongomock
import pytest
from fastapi.testclient import TestClient

from app import media, storage
from app.catalog import Catalog
from app.cleanup import cleanup_loop, purge_whatsapp
from app.config import Settings
from app.main import create_app
from app.wa_queue import SendQueue
from test_whatsapp import MASTER, upload


def make_app(tmp_path, **settings_kw):
    settings_kw.setdefault("api_key", "secret")
    settings = Settings(data_dir=tmp_path, min_free_bytes=0, **settings_kw)
    cat = Catalog(mongomock.MongoClient(tz_aware=True)["t"]["videos"])
    return TestClient(create_app(settings, cat)), settings


# --------------------------------------------------------------------------- C1: periodic purge


def test_purge_whatsapp_removes_old_copies_and_old_jobs(tmp_path):
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0)
    convert = settings.whatsapp_convert_dir
    convert.mkdir(parents=True, exist_ok=True)
    old = convert / "old.wa.mp4"
    old.write_bytes(b"old")
    os.utime(old, (time.time() - 4 * 86400, time.time() - 4 * 86400))
    fresh = convert / "fresh.wa.mp4"
    fresh.write_bytes(b"fresh")

    q = SendQueue(settings.whatsapp_queue_path)
    (job, _), = q.enqueue("b1", [{"to": "966501234567", "upload_id": "v1", "filename": "v1.mp4"}])
    q.finish(job["id"], "sent", message_id="M1")
    db = sqlite3.connect(settings.whatsapp_queue_path)
    db.execute("UPDATE jobs SET finished = ? WHERE id = ?", (time.time() - 40 * 86400, job["id"]))
    db.commit()
    db.close()
    (recent, _), = q.enqueue("b2", [{"to": "966501234567", "upload_id": "v2", "filename": "v2.mp4"}])
    q.finish(recent["id"], "sent", message_id="M2")

    copies, jobs = purge_whatsapp(settings, q)
    assert (copies, jobs) == (1, 1)
    assert not old.exists() and fresh.exists()
    assert q.get(job["id"]) is None and q.get(recent["id"]) is not None
    q.close()


def test_purge_whatsapp_without_a_queue_only_purges_copies(tmp_path):
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0)
    convert = settings.whatsapp_convert_dir
    convert.mkdir(parents=True, exist_ok=True)
    old = convert / "old.wa.mp4"
    old.write_bytes(b"old")
    os.utime(old, (time.time() - 4 * 86400, time.time() - 4 * 86400))
    assert purge_whatsapp(settings, None) == (1, 0)
    assert not old.exists()


def _register_video(settings, upload_id, stored_as):
    storage.ensure_dirs(settings)
    (settings.final_dir / stored_as).write_bytes(b"video")
    storage.save_registry_entry(settings, storage.RegistryEntry(
        upload_id=upload_id, filename="clip.mp4", stored_as=stored_as,
        size=5, sha256="0" * 64, completed_at=time.time()))


def test_purge_whatsapp_keeps_copies_with_live_originals(tmp_path):
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0)
    _register_video(settings, "a" * 32, "clip-aaaaaaaa.mp4")
    convert = settings.whatsapp_convert_dir
    convert.mkdir(parents=True, exist_ok=True)
    copy = media.whatsapp_copy_path(convert, "clip-aaaaaaaa.mp4")
    copy.write_bytes(b"compressed")
    os.utime(copy, (time.time() - 30 * 86400, time.time() - 30 * 86400))   # a month old — still kept
    assert purge_whatsapp(settings, None) == (0, 0)
    assert copy.exists()


def test_delete_video_removes_its_whatsapp_copy(tmp_path):
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0)
    _register_video(settings, "b" * 32, "clip-bbbbbbbb.mp4")
    convert = settings.whatsapp_convert_dir
    convert.mkdir(parents=True, exist_ok=True)
    copy = media.whatsapp_copy_path(convert, "clip-bbbbbbbb.mp4")
    copy.write_bytes(b"compressed")
    entry = storage.load_registry_entry(settings, "b" * 32)
    assert entry is not None and storage.delete_video(settings, entry) is True
    assert not copy.exists() and not (settings.final_dir / "clip-bbbbbbbb.mp4").exists()
    assert storage.load_registry_entry(settings, "b" * 32) is None


def test_cleanup_loop_purges_whatsapp_every_sweep(tmp_path):
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0,
                        cleanup_interval_seconds=1)
    convert = settings.whatsapp_convert_dir
    convert.mkdir(parents=True, exist_ok=True)
    old = convert / "old.wa.mp4"
    old.write_bytes(b"old")
    os.utime(old, (time.time() - 4 * 86400, time.time() - 4 * 86400))
    q = SendQueue(settings.whatsapp_queue_path)

    async def run():
        task = asyncio.create_task(cleanup_loop(settings, {}, None, None, wa_queue=q))
        try:
            for _ in range(50):
                await asyncio.sleep(0.1)
                if not old.exists():
                    break
            assert not old.exists()      # gone within a couple of sweeps, without a restart
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())
    q.close()


# --------------------------------------------------------------------------- C3: X-Accel-Redirect downloads


def test_accel_redirect_download(tmp_path):
    with make_app(tmp_path, accel_redirect_prefix="/internal")[0] as c:
        uid = upload(c)
        r = c.get(f"/api/v1/videos/{uid}/download", headers=MASTER)
        assert r.status_code == 200 and r.content == b""
        assert r.headers["x-accel-redirect"].startswith("/internal/videos/")
        assert r.headers["x-accel-redirect"].endswith(".mp4")
        assert r.headers["content-disposition"].startswith("attachment")
        assert "video/mp4" in r.headers["content-type"]
        assert r.headers["etag"]


def test_accel_redirect_still_requires_auth(tmp_path):
    with make_app(tmp_path, accel_redirect_prefix="/internal")[0] as c:
        uid = upload(c)
        assert c.get(f"/api/v1/videos/{uid}/download").status_code == 401
        assert c.get(f"/api/v1/videos/{uid}/download", headers={"X-API-Key": "wrong"}).status_code == 401


def test_accel_redirect_whatsapp_variant(tmp_path):
    client, settings = make_app(tmp_path, accel_redirect_prefix="/internal")
    with client as c:
        uid = upload(c)
        entry = storage.load_registry_entry(settings, uid)
        copy = media.whatsapp_copy_path(settings.whatsapp_convert_dir, entry.stored_as)
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(b"converted")
        r = c.get(f"/api/v1/videos/{uid}/download?variant=whatsapp", headers=MASTER)
        assert r.status_code == 200 and r.content == b""
        assert r.headers["x-accel-redirect"] == f"/internal/whatsapp/convert/{copy.stem}.mp4"


def test_download_streams_normally_without_accel_prefix(tmp_path):
    with make_app(tmp_path)[0] as c:
        uid = upload(c)
        r = c.get(f"/api/v1/videos/{uid}/download", headers=MASTER)
        assert r.status_code == 200 and len(r.content) > 0
        assert "x-accel-redirect" not in r.headers
        # A Range request is still answered by the app itself.
        r = c.get(f"/api/v1/videos/{uid}/download", headers={**MASTER, "Range": "bytes=0-99"})
        assert r.status_code == 206 and r.headers["content-range"].startswith("bytes 0-99/")
