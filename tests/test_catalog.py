"""MongoDB catalogue, GET /api/v1/uploads, thumbnails (real ffmpeg) and the management routes.

MongoDB is replaced by mongomock, which implements the pymongo calls the catalogue uses.
"""
import hashlib
import os
import shutil
import subprocess
import time

import mongomock
import pytest
from fastapi.testclient import TestClient

from app import cleanup, media, storage
from app.catalog import Catalog, normalize_search_text
from app.config import Settings
from app.main import create_app, reconcile

MASTER = {"X-API-Key": "secret"}
pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


@pytest.fixture(scope="session")
def real_mp4(tmp_path_factory):
    path = tmp_path_factory.mktemp("media") / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25:duration=3",
                    "-pix_fmt", "yuv420p", "-y", str(path)], check=True)
    return path.read_bytes()


def fake_mp4(size=200_000):
    return b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + os.urandom(size)


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, write_buffer_bytes=64 * 1024,
                    cleanup_interval_seconds=3600)


@pytest.fixture
def catalog():
    return Catalog(mongomock.MongoClient(tz_aware=True)["t"]["videos"])


@pytest.fixture
def client(settings, catalog):
    with TestClient(create_app(settings, catalog)) as c:
        yield c


def upload(client, data, name="clip.mp4", finish=True, sha=True):
    body = {"filename": name, "size": len(data)}
    if sha:
        body["sha256"] = hashlib.sha256(data).hexdigest()
    info = client.post("/api/v1/uploads", headers=MASTER, json=body).json()
    uid, tok = info["upload_id"], {"X-Upload-Token": info["upload_token"]}
    assert client.patch(f"/api/v1/uploads/{uid}", headers={**tok, "Upload-Offset": "0"}, content=data).status_code == 200
    if finish:
        assert client.post(f"/api/v1/uploads/{uid}/complete", headers=tok).status_code == 200
    return uid, tok


def doc(client, uid):
    items = client.get("/api/v1/uploads", headers=MASTER, params={"limit": 200}).json()["items"]
    return next((i for i in items if i["upload_id"] == uid), None)


def wait_thumb(client, uid, want="ready", timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        d = doc(client, uid)
        if d and d.get("thumbnail_status") == want:
            return d
        time.sleep(0.1)
    raise AssertionError(f"thumbnail never became {want!r}: {doc(client, uid)}")


# --------------------------------------------------------------------------- listing


def test_in_progress_upload_is_listed_with_live_progress(client):
    data = fake_mp4(1_000_000)
    info = client.post("/api/v1/uploads", headers=MASTER, json={"filename": "wip.mp4", "size": len(data)}).json()
    uid, tok = info["upload_id"], {"X-Upload-Token": info["upload_token"]}
    d = doc(client, uid)
    assert d["status"] == "uploading" and d["filename"] == "wip.mp4" and d["progress"] == 0
    half = len(data) // 2
    client.patch(f"/api/v1/uploads/{uid}", headers={**tok, "Upload-Offset": "0"}, content=data[:half])
    d = doc(client, uid)
    assert d["offset"] == half and abs(d["progress"] - 0.5) < 0.01   # read from disk, not stale database state


def test_completed_upload_gets_metadata_and_thumbnail(client, real_mp4):
    uid, _ = upload(client, real_mp4)
    d = wait_thumb(client, uid)
    assert d["status"] == "complete" and d["size"] == len(real_mp4)
    assert d["sha256"] == hashlib.sha256(real_mp4).hexdigest()
    assert d["width"] == 640 and d["height"] == 360 and d["video_codec"]
    assert 2.5 < d["duration_seconds"] < 3.5
    assert d["title"] == "clip.mp4" and d["completed_at"] and d["created_at"]
    assert d["download_url"] == f"/api/v1/videos/{uid}/download" and d["thumbnail_url"] == f"/api/v1/videos/{uid}/thumbnail"
    r = client.get(d["thumbnail_url"], headers=MASTER)
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content[:2] == b"\xff\xd8"
    assert "no-store" not in r.headers["cache-control"] and r.headers["x-content-type-options"] == "nosniff"
    assert (client.app.state.settings.thumbnails_dir / f"{uid}.jpg").stat().st_size > 1000


def test_filters_search_sort_and_paging(client):
    ids = {}
    for name, size in (("alpha.mp4", 300_000), ("beta.mp4", 100_000), ("gamma.mov", 200_000)):
        ids[name] = upload(client, fake_mp4(size), name)[0]
    wip = client.post("/api/v1/uploads", headers=MASTER, json={"filename": "wip.mp4", "size": 5}).json()["upload_id"]

    def ask(**params):
        return client.get("/api/v1/uploads", headers=MASTER, params=params).json()

    assert ask()["total"] == 4
    assert {i["upload_id"] for i in ask(status="uploading")["items"]} == {wip}
    assert ask(status="complete")["total"] == 3
    assert [i["filename"] for i in ask(sort="size", order="asc", status="complete")["items"]] == ["beta.mp4", "gamma.mov", "alpha.mp4"]
    assert [i["filename"] for i in ask(sort="filename", order="asc", status="complete")["items"]] == ["alpha.mp4", "beta.mp4", "gamma.mov"]
    assert {i["filename"] for i in ask(q="ALP")["items"]} == {"alpha.mp4"}   # case-insensitive substring
    assert ask(q="alp.*a")["total"] == 1                                     # regex characters are inert: "alp" + "a" as words
    assert ask(q=".*")["total"] == 4                                         # punctuation only: a blank query, no filter
    page = ask(sort="size", order="asc", limit=2, skip=1)
    assert page["total"] == 4 and len(page["items"]) == 2 and page["limit"] == 2 and page["skip"] == 1
    s = ask()["summary"]
    assert s["counts"]["complete"] == 3 and s["counts"]["uploading"] == 1 and s["stored_bytes"] > 0
    assert "_id" not in ask()["items"][0]


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 201}, {"skip": -1}, {"status": "nope"}, {"sort": "token_hash"}, {"order": "up"}])
def test_bad_query_is_rejected(client, params):
    assert client.get("/api/v1/uploads", headers=MASTER, params=params).status_code == 422


def test_listing_needs_the_master_key(client):
    _, tok = upload(client, fake_mp4())
    assert client.get("/api/v1/uploads").status_code == 401
    assert client.get("/api/v1/uploads", headers=tok).status_code == 401           # an upload token cannot list everything
    assert client.get("/api/v1/uploads", headers={"X-API-Key": "wrong"}).status_code == 401


# --------------------------------------------------------------------------- lifecycle states


def test_abort_reject_and_expire_are_recorded(client, settings, catalog):
    uid, tok = upload(client, fake_mp4(), finish=False)
    assert client.delete(f"/api/v1/uploads/{uid}", headers=tok).status_code == 204
    assert doc(client, uid)["status"] == "aborted"

    data = fake_mp4()
    info = client.post("/api/v1/uploads", headers=MASTER, json={"filename": "x.mp4", "size": len(data), "sha256": "0" * 64}).json()
    t2 = {"X-Upload-Token": info["upload_token"]}
    client.patch(f"/api/v1/uploads/{info['upload_id']}", headers={**t2, "Upload-Offset": "0"}, content=data)
    assert client.post(f"/api/v1/uploads/{info['upload_id']}/complete", headers=t2).status_code == 422
    d = doc(client, info["upload_id"])
    assert d["status"] == "rejected" and "mismatch" in d["error"]

    old, _ = upload(client, fake_mp4(), finish=False)
    cleanup.cleanup_once(settings, set(), now=time.time() + 10 * 24 * 3600,
                         on_expired=lambda i: catalog.set_status(i, "expired"))
    assert doc(client, old)["status"] == "expired"


def test_delete_removes_file_thumbnail_and_marks_deleted(client, settings, real_mp4):
    uid, _ = upload(client, real_mp4)
    d = wait_thumb(client, uid)
    video = settings.final_dir / d["stored_as"]
    assert video.exists()
    assert client.delete(f"/api/v1/videos/{uid}", headers=MASTER).status_code == 204
    assert not video.exists() and not (settings.thumbnails_dir / f"{uid}.jpg").exists()
    assert not storage.registry_path(settings, uid).exists()
    assert doc(client, uid) is None                                        # hidden from the default listing
    shown = client.get("/api/v1/uploads", headers=MASTER, params={"status": "deleted"}).json()["items"]
    assert [i["upload_id"] for i in shown] == [uid] and shown[0]["deleted_at"]
    assert client.get("/api/v1/uploads", headers=MASTER, params={"include_deleted": "true"}).json()["total"] == 1
    assert client.get(f"/api/v1/videos/{uid}/download", headers=MASTER).status_code == 404
    assert client.get(f"/api/v1/videos/{uid}/thumbnail", headers=MASTER).status_code == 404
    assert client.delete(f"/api/v1/videos/{uid}", headers=MASTER).status_code == 404       # already gone


def test_delete_needs_master_key_and_rejects_bad_ids(client):
    uid, tok = upload(client, fake_mp4())
    assert client.delete(f"/api/v1/videos/{uid}").status_code == 401
    assert client.delete(f"/api/v1/videos/{uid}", headers=tok).status_code == 401
    for bad in ("..%2F..%2Fetc", "nope", "0" * 32):
        assert client.delete(f"/api/v1/videos/{bad}", headers=MASTER).status_code == 404
        assert client.get(f"/api/v1/videos/{bad}/thumbnail", headers=MASTER).status_code == 404


def test_delete_refuses_a_tampered_registry_entry(client, settings):
    """A registry entry whose stored name tries to leave videos/ must never unlink anything."""
    uid, _ = upload(client, fake_mp4())
    victim = settings.data_dir / "precious.txt"
    victim.write_text("keep")
    path = storage.registry_path(settings, uid)
    path.write_text(path.read_text().replace(storage.load_registry_entry(settings, uid).stored_as, "../precious.txt"))
    assert client.delete(f"/api/v1/videos/{uid}", headers=MASTER).status_code == 404
    assert victim.read_text() == "keep"


@pytest.mark.parametrize("bad", ["..", ".", "a\\\\b.mp4", "ctl\\x01.mp4"])
def test_delete_refuses_other_unsafe_stored_names(client, settings, bad):
    uid, _ = upload(client, fake_mp4())
    path = storage.registry_path(settings, uid)
    entry = storage.load_registry_entry(settings, uid)
    path.write_text(path.read_text().replace(entry.stored_as, bad))
    assert client.delete(f"/api/v1/videos/{uid}", headers=MASTER).status_code == 404
    assert (settings.final_dir / entry.stored_as).exists()


def test_rename_title(client):
    uid, _ = upload(client, fake_mp4())
    r = client.patch(f"/api/v1/videos/{uid}", headers=MASTER, json={"title": "  Villa tour  "})
    assert r.status_code == 200 and r.json()["title"] == "Villa tour" and r.json()["filename"] == "clip.mp4"
    assert doc(client, uid)["title"] == "Villa tour"
    assert client.patch(f"/api/v1/videos/{uid}", headers=MASTER, json={"title": ""}).status_code == 422
    assert client.patch(f"/api/v1/videos/{'0' * 32}", headers=MASTER, json={"title": "x"}).status_code == 404
    assert client.patch(f"/api/v1/videos/{uid}", json={"title": "x"}).status_code == 401


# --------------------------------------------------------------------------- search (v30)


def test_normalize_search_text():
    assert normalize_search_text("  Big_Cats-2.mp4 ") == "big cats 2 mp4"
    assert normalize_search_text("a.b-c_d") == "a b c d"
    assert normalize_search_text("أرض للبيع") == "ارض للبيع"          # أ → ا
    assert normalize_search_text("إعلان آمن") == "اعلان امن"           # إ/آ → ا
    assert normalize_search_text("مدرسةٌ") == "مدرسه"                  # tanwin stripped, ة → ه
    assert normalize_search_text("فِيلّا") == "فيلا"                   # diacritics stripped
    assert normalize_search_text("مقطع ٢٠٢٤") == "مقطع 2024"           # Arabic-Indic digits
    assert normalize_search_text("مقطع ۲۰۲۴") == "مقطع 2024"           # Extended Arabic-Indic digits
    assert normalize_search_text("ٱلسلام") == "السلام"                 # superscript alef
    assert normalize_search_text("a\u0640b") == "ab"                   # tatweel stripped
    assert normalize_search_text("") == "" and normalize_search_text(None) == ""


def test_search_matches_words_in_any_order_and_ignores_separators(client):
    upload(client, fake_mp4(), "big_cats.mp4")
    upload(client, fake_mp4(), "cats-big-adventure.mp4")
    upload(client, fake_mp4(), "dog_video.mp4")

    def names(**params):
        r = client.get("/api/v1/uploads", headers=MASTER, params=params).json()
        return {i["filename"] for i in r["items"]}, r["total"]

    assert names(q="big cats") == ({"big_cats.mp4", "cats-big-adventure.mp4"}, 2)
    assert names(q="cats big") == ({"big_cats.mp4", "cats-big-adventure.mp4"}, 2)   # order does not matter
    assert names(q="big.cats") == ({"big_cats.mp4", "cats-big-adventure.mp4"}, 2)   # "." is a separator like " "
    assert names(q="BIG CATS") == ({"big_cats.mp4", "cats-big-adventure.mp4"}, 2)   # case-insensitive
    assert names(q="big dog") == (set(), 0)                                         # every word must appear
    assert names(q="cats") == ({"big_cats.mp4", "cats-big-adventure.mp4"}, 2)
    r = client.get("/api/v1/uploads", headers=MASTER, params={"q": "big cats"}).json()
    assert "search_text" not in r["items"][0] and "search_title" not in r["items"][0]  # internal fields stay internal


def test_search_is_arabic_aware(client):
    upload(client, fake_mp4(), "أرض_للبيع.mp4")
    uid, _ = upload(client, fake_mp4(), "clip.mp4")
    client.patch(f"/api/v1/videos/{uid}", headers=MASTER, json={"title": "فيلا الرياض ٢٠٢٤"})

    def names(q):
        return {i["filename"] for i in client.get("/api/v1/uploads", headers=MASTER, params={"q": q}).json()["items"]}

    assert names("ارض للبيع") == {"أرض_للبيع.mp4"}                       # أ matches ا
    assert names("أرض للبيع") == {"أرض_للبيع.mp4"}
    assert names("فيلا الرياض 2024") == {"clip.mp4"}                     # ٢٠٢٤ matches 2024
    assert names("فِيلا") == {"clip.mp4"}                                # diacritic in the query is ignored
    assert names("فيلا الرياض") == {"clip.mp4"}


def test_search_ranks_best_matches_first(client):
    # Uploaded oldest first, so ranking — not recency — decides the order.
    low_a, _ = upload(client, fake_mp4(), "villa_a.mp4")
    client.patch(f"/api/v1/videos/{low_a}", headers=MASTER, json={"title": "Tour a"})
    time.sleep(0.02)
    low_b, _ = upload(client, fake_mp4(), "villa_b.mp4")
    client.patch(f"/api/v1/videos/{low_b}", headers=MASTER, json={"title": "Tour b"})
    mid, _ = upload(client, fake_mp4(), "clip.mp4")
    client.patch(f"/api/v1/videos/{mid}", headers=MASTER, json={"title": "Tour of the villa"})
    fn, _ = upload(client, fake_mp4(), "villa_tour_night.mp4")
    client.patch(f"/api/v1/videos/{fn}", headers=MASTER, json={"title": "Night clip"})
    top, _ = upload(client, fake_mp4(), "clip2.mp4")
    client.patch(f"/api/v1/videos/{top}", headers=MASTER, json={"title": "Villa tour Riyadh"})

    r = client.get("/api/v1/uploads", headers=MASTER, params={"q": "villa tour"}).json()
    assert r["total"] == 5
    # Phrase in the title > phrase in the file name > words in the title >
    # words split across name and title; within a rank, newest first.
    assert [i["upload_id"] for i in r["items"]] == [top, fn, mid, low_b, low_a]


def test_search_pages_in_rank_order(client):
    ids = []
    for name in ("villa_one.mp4", "villa_two.mp4", "villa_three.mp4"):
        uid, _ = upload(client, fake_mp4(), name)
        client.patch(f"/api/v1/videos/{uid}", headers=MASTER, json={"title": "Tour"})
        ids.append(uid)
        time.sleep(0.02)
    # All three match "villa tour" at the lowest rank (villa in the file name,
    # tour in the title), so the pages follow recency: newest first.
    page1 = client.get("/api/v1/uploads", headers=MASTER, params={"q": "villa tour", "limit": 2}).json()
    page2 = client.get("/api/v1/uploads", headers=MASTER, params={"q": "villa tour", "limit": 2, "skip": 2}).json()
    assert page1["total"] == 3 and [i["upload_id"] for i in page1["items"]] == ids[::-1][:2]
    assert [i["upload_id"] for i in page2["items"]] == ids[::-1][2:]


def test_rename_refreshes_search_fields(catalog):
    """The exact shape the rename path writes, searched the way the endpoint searches."""
    catalog.upsert("a" * 32, {"filename": "clip.mp4", "title": "Old title", "status": "complete"})
    catalog.upsert("a" * 32, {"title": "New title"})
    doc = catalog.get("a" * 32)
    assert doc["search_title"] == "new title" and doc["search_text"] == "clip mp4 new title"
    assert catalog.find(q="old")[1] == 0
    assert catalog.find(q="new")[1] == 1


def test_search_after_rename_uses_the_new_title(client):
    uid, _ = upload(client, fake_mp4(), "desert_tour.mp4")
    assert client.patch(f"/api/v1/videos/{uid}", headers=MASTER, json={"title": "Beach house 2024"}).status_code == 200
    found = client.get("/api/v1/uploads", headers=MASTER, params={"q": "beach house"}).json()
    assert [i["upload_id"] for i in found["items"]] == [uid]       # phrase in the new title: rank 0
    still = client.get("/api/v1/uploads", headers=MASTER, params={"q": "desert tour"}).json()
    assert [i["upload_id"] for i in still["items"]] == [uid]       # the file name still matches


def test_backfill_fills_search_fields_for_old_docs(catalog):
    catalog.col.insert_one({"_id": "b" * 32, "upload_id": "b" * 32, "filename": "old_video.mp4",
                            "title": "Old video", "status": "complete"})
    assert catalog.find(q="old video")[1] == 0                     # no search fields yet: invisible
    assert catalog.backfill_search_fields() == 1
    assert catalog.find(q="old video")[1] == 1
    assert catalog.backfill_search_fields() == 0                   # idempotent


def test_reconcile_backfills_search_fields(settings, catalog):
    catalog.col.insert_one({"_id": "b" * 32, "upload_id": "b" * 32, "filename": "old_video.mp4",
                            "title": "Old video", "status": "complete"})
    reconcile(settings, catalog)
    assert catalog.get("b" * 32)["search_text"] == "old video mp4 old video"   # file name + title


def test_blank_search_behaves_like_no_search(client):
    upload(client, fake_mp4(), "alpha.mp4")
    upload(client, fake_mp4(), "beta.mp4")
    assert client.get("/api/v1/uploads", headers=MASTER, params={"q": "   "}).json()["total"] == 2
    assert client.get("/api/v1/uploads", headers=MASTER, params={"q": ""}).json()["total"] == 2


# --------------------------------------------------------------------------- thumbnails


def test_regenerate_thumbnail_at_a_moment(client, real_mp4, settings):
    uid, _ = upload(client, real_mp4)
    wait_thumb(client, uid)
    path = settings.thumbnails_dir / f"{uid}.jpg"
    first = path.read_bytes()
    r = client.post(f"/api/v1/videos/{uid}/thumbnail", headers=MASTER, params={"at": 2.5})
    assert r.status_code == 200 and r.json()["thumbnail_status"] == "ready"
    assert path.read_bytes() != first                                      # testsrc changes every frame
    assert client.post(f"/api/v1/videos/{uid}/thumbnail", headers=MASTER, params={"at": 999}).json()["thumbnail_status"] == "ready"  # past the end: first frame
    assert client.post(f"/api/v1/videos/{uid}/thumbnail", headers=MASTER, params={"at": -1}).status_code == 422
    assert client.post(f"/api/v1/videos/{'0' * 32}/thumbnail", headers=MASTER).status_code == 404
    assert client.post(f"/api/v1/videos/{uid}/thumbnail").status_code == 401


def test_unreadable_video_does_not_break_the_upload(client):
    uid, _ = upload(client, fake_mp4())                                    # right header, garbage inside
    d = wait_thumb(client, uid, "failed")
    assert d["status"] == "complete" and "thumbnail_url" not in d
    assert client.get(f"/api/v1/videos/{uid}/download", headers=MASTER).status_code == 200


def test_missing_ffmpeg_is_reported_not_fatal(tmp_path, catalog):
    s = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, ffmpeg_path="no-such-ffmpeg", ffprobe_path="no-such-ffprobe")
    with TestClient(create_app(s, catalog)) as c:
        uid, _ = upload(c, fake_mp4())
        assert wait_thumb(c, uid, "unavailable")["status"] == "complete"


def test_media_helpers(tmp_path, real_mp4):
    src = tmp_path / "v.mp4"
    src.write_bytes(real_mp4)
    assert media.pick_moment(None) == 0 and media.pick_moment(0) == 0
    assert media.pick_moment(30) == 3.0 and media.pick_moment(3600) == 10.0
    out = tmp_path / "t.jpg"
    assert media.make_thumbnail(src, out, width=200, at=1.0) and out.read_bytes()[:2] == b"\xff\xd8"
    dims = media.probe(out)  # portrait 9:16 cover: 200 wide, 200*16/9 tall
    assert dims["width"] == 200 and dims["height"] == 356
    assert not list(tmp_path.glob("*.tmp.jpg"))
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(os.urandom(5000))
    assert not media.make_thumbnail(junk, tmp_path / "j.jpg") and not (tmp_path / "j.jpg").exists()
    assert not list(tmp_path.glob("*.tmp.jpg"))
    assert media.probe(junk) == {} and media.probe(tmp_path / "missing.mp4") == {}
    assert not media.make_thumbnail(src, tmp_path / "n.jpg", ffmpeg="no-such-ffmpeg")


# --------------------------------------------------------------------------- MongoDB trouble / not configured


def test_without_mongo_uploads_still_work_and_listing_says_why(tmp_path):
    s = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0)
    with TestClient(create_app(s)) as c:
        uid, _ = upload(c, fake_mp4())
        assert c.get(f"/api/v1/videos/{uid}/download", headers=MASTER).status_code == 200
        r = c.get("/api/v1/uploads", headers=MASTER)
        assert r.status_code == 503 and "MONGO_URI" in r.json()["detail"]
        assert c.patch(f"/api/v1/videos/{uid}", headers=MASTER, json={"title": "x"}).status_code == 503
        assert c.delete(f"/api/v1/videos/{uid}", headers=MASTER).status_code == 204     # file management needs no database


class BrokenCollection:
    def __getattr__(self, name):
        def fail(*a, **k):
            raise ConnectionError("mongo is down")
        return fail


class CountingBroken:
    calls = 0

    def __getattr__(self, name):
        def fail(*a, **k):
            type(self).calls += 1
            raise ConnectionError("mongo is down")
        return fail


def test_mongo_down_stops_being_asked_instead_of_slowing_every_upload(tmp_path):
    CountingBroken.calls = 0
    s = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0)
    with TestClient(create_app(s, Catalog(CountingBroken()))) as c:
        time.sleep(0.3)                                                   # let the start-up sync fail once
        first = CountingBroken.calls
        assert first >= 1
        for _ in range(3):
            upload(c, fake_mp4())                                         # 3 uploads = 6 catalogue writes if not paused
        assert CountingBroken.calls <= first + 1
        assert c.get("/api/v1/uploads", headers=MASTER).status_code == 503
        assert c.patch(f"/api/v1/videos/{'0' * 32}", headers=MASTER, json={"title": "x"}).status_code == 503


def test_catalogue_recovers_and_resyncs_after_an_outage(tmp_path):
    good = mongomock.MongoClient(tz_aware=True)["t"]["videos"]
    cat = Catalog(good)
    s = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0)
    with TestClient(create_app(s, cat)) as c:
        real = cat.col
        cat.col = BrokenCollection()
        uid, _ = upload(c, fake_mp4())                                    # written while MongoDB is "down"
        assert good.count_documents({"_id": uid}) == 0
        cat.col = real                                                    # MongoDB is back
        c.app.state.catalog_down_until = 0.0
        c.app.state.reconciling = False
        reconcile(s, cat)
        assert good.find_one({"_id": uid})["status"] == "complete"


def test_mongo_down_never_fails_an_upload(tmp_path):
    s = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0)
    with TestClient(create_app(s, Catalog(BrokenCollection()))) as c:
        uid, _ = upload(c, fake_mp4())
        assert c.get(f"/api/v1/videos/{uid}/download", headers=MASTER).status_code == 200
        assert c.get("/api/v1/uploads", headers=MASTER).status_code == 503


def test_reconcile_imports_videos_that_predate_the_catalogue(tmp_path, catalog, real_mp4):
    s = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0)
    with TestClient(create_app(s)) as old:                                  # an install without MongoDB
        uid, _ = upload(old, real_mp4, "old.mp4")
        stale, _ = upload(old, fake_mp4(), "half.mp4", finish=False)
    catalog.upsert("f" * 32, {"status": "uploading", "filename": "ghost.mp4", "size": 1})
    with TestClient(create_app(s, catalog)) as c:                           # now MongoDB is added
        d = wait_thumb(c, uid)
        assert d["status"] == "complete" and d["title"] == "old.mp4" and d["completed_at"]
        assert doc(c, stale)["status"] == "uploading"
        assert doc(c, "f" * 32)["status"] == "expired"                      # in the database, gone from disk
    assert len(catalog.col.find({"_id": uid}).distinct("_id")) == 1


def test_reconcile_twice_changes_nothing_and_keeps_edited_titles(tmp_path, catalog):
    s = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0)
    storage.ensure_dirs(s)
    with TestClient(create_app(s, catalog)) as c:
        uid, _ = upload(c, fake_mp4())
        c.patch(f"/api/v1/videos/{uid}", headers=MASTER, json={"title": "Mine"})
        wait_thumb(c, uid, "failed")
        before = catalog.col.count_documents({})
        reconcile(s, catalog)
        reconcile(s, catalog)
        assert catalog.col.count_documents({}) == before and catalog.get(uid)["title"] == "Mine"


# --------------------------------------------------------------------------- signed download links (dashboard play / download)


def make_link(client, uid):
    r = client.post(f"/api/v1/videos/{uid}/link", headers=MASTER)
    assert r.status_code == 200
    return r.json()


def test_signed_link_downloads_without_the_key_and_supports_ranges(client):
    data = fake_mp4(300_000)
    uid, _ = upload(client, data)
    link = make_link(client, uid)
    assert link["expires_in"] == 300 and "exp=" in link["url"] and "sig=" in link["url"]
    r = client.get(link["url"])                                           # no X-API-Key at all
    assert r.status_code == 200 and r.content == data
    r = client.get(link["url"] + "&disposition=inline", headers={"Range": "bytes=10-19"})
    assert r.status_code == 206 and r.content == data[10:20] and "inline" in r.headers["content-disposition"]
    assert client.head(link["url"]).status_code == 200
    assert client.get(f"/api/v1/videos/{uid}/download", headers=MASTER).status_code == 200   # the key still works


def test_signed_link_is_limited_in_time_scope_and_integrity(client):
    uid, _ = upload(client, fake_mp4())
    other, _ = upload(client, fake_mp4(), "other.mp4")
    url = make_link(client, uid)["url"]
    path, query = url.split("?")
    exp, sig = (kv.split("=")[1] for kv in query.split("&"))
    secret = client.app.state.settings.api_key

    expired = int(time.time()) - 1
    from app.main import _sign
    assert client.get(f"{path}?exp={expired}&sig={_sign(secret, uid, expired)}").status_code == 401   # correctly signed but old
    assert client.get(f"{path}?exp={int(exp) + 1000}&sig={sig}").status_code == 401                   # expiry extended by hand
    assert client.get(f"{path}?exp={exp}&sig={sig[:-1]}{'0' if sig[-1] != '0' else '1'}").status_code == 401  # tampered signature
    assert client.get(f"{path}?exp={exp}").status_code == 401 and client.get(f"{path}?sig={sig}").status_code == 401
    assert client.get(f"/api/v1/videos/{other}/download?exp={exp}&sig={sig}").status_code == 401              # another video
    assert client.get(f"{path}?exp=abc&sig={sig}").status_code == 422
    # a link opens the download route and nothing else
    assert client.delete(f"/api/v1/videos/{uid}?exp={exp}&sig={sig}").status_code == 401
    assert client.get(f"/api/v1/videos/{uid}/thumbnail?exp={exp}&sig={sig}").status_code == 401
    assert client.get(f"/api/v1/videos/{uid}?exp={exp}&sig={sig}").status_code == 401
    # The probes above are nine failed authentications — one short of the
    # rate limiter's block. Reset it so the last check tests the link itself,
    # not the limiter (the limiter is covered in test_security.py).
    client.app.state.auth_limiter.reset()
    assert client.get(url).status_code == 200


def test_link_route_needs_the_master_key_and_a_real_video(client):
    uid, tok = upload(client, fake_mp4())
    assert client.post(f"/api/v1/videos/{uid}/link").status_code == 401
    assert client.post(f"/api/v1/videos/{uid}/link", headers=tok).status_code == 401
    assert client.post(f"/api/v1/videos/{'0' * 32}/link", headers=MASTER).status_code == 404
    assert client.post("/api/v1/videos/..%2Fx/link", headers=MASTER).status_code == 404


def test_link_with_auth_disabled_is_a_plain_url(tmp_path):
    s = Settings(data_dir=tmp_path, api_key=None, min_free_bytes=0)
    data = fake_mp4()
    with TestClient(create_app(s)) as c:
        info = c.post("/api/v1/uploads", json={"filename": "a.mp4", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}).json()
        c.patch(f"/api/v1/uploads/{info['upload_id']}", headers={"Upload-Offset": "0"}, content=data)
        c.post(f"/api/v1/uploads/{info['upload_id']}/complete")
        link = c.post(f"/api/v1/videos/{info['upload_id']}/link").json()
        assert link == {"url": f"/api/v1/videos/{info['upload_id']}/download", "expires_in": None}
        assert c.get(link["url"]).content == data


# --------------------------------------------------------------------------- ffmpeg missing, then installed (Windows: not on PATH at first)


def test_failure_reason_is_stored_and_shown(client):
    uid, _ = upload(client, fake_mp4())
    d = wait_thumb(client, uid, "failed")
    assert d["thumbnail_error"]                                            # ffmpeg's message, for troubleshooting


def test_missing_ffmpeg_explains_itself_and_health_reports_it(tmp_path, catalog):
    s = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, ffmpeg_path="no-such-ffmpeg", ffprobe_path="no-such-ffprobe")
    with TestClient(create_app(s, catalog)) as c:
        uid, _ = upload(c, fake_mp4())
        d = wait_thumb(c, uid, "unavailable")
        assert "no-such-ffmpeg" in d["thumbnail_error"]
        h = c.get("/health", headers=MASTER).json()
        assert h["ffmpeg"] is False and h["ffprobe"] is False and h["catalogue"] is True


def test_thumbnails_are_made_after_ffmpeg_is_installed_and_the_server_restarts(tmp_path, catalog, real_mp4):
    broken = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, ffmpeg_path="no-such-ffmpeg", ffprobe_path="no-such-ffprobe")
    with TestClient(create_app(broken, catalog)) as c:
        uid, _ = upload(c, real_mp4)
        wait_thumb(c, uid, "unavailable")
    fixed = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0)   # ffmpeg now on PATH
    with TestClient(create_app(fixed, catalog)) as c:
        d = wait_thumb(c, uid, "ready")
        assert d["duration_seconds"] > 2 and d["thumbnail_error"] is None
        assert c.get("/health", headers=MASTER).json()["ffmpeg"] is True


def test_interrupted_pending_thumbnail_is_retried_at_start(tmp_path, catalog, real_mp4):
    s = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0)
    with TestClient(create_app(s, catalog)) as c:
        uid, _ = upload(c, real_mp4)
        wait_thumb(c, uid, "ready")
    (tmp_path / "thumbnails" / f"{uid}.jpg").unlink()
    catalog.set_status(uid, "complete", thumbnail_status="pending")        # as if the server died mid-way
    with TestClient(create_app(s, catalog)) as c:
        wait_thumb(c, uid, "ready")
        assert (tmp_path / "thumbnails" / f"{uid}.jpg").exists()
