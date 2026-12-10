"""TikTok profile downloads (v36): listing, batch downloads, bulk rename.

Uses a scripted fake yt-dlp (same pattern as test_link_download.py): it
prints a canned flat-playlist JSON for `--flat-playlist -J`, canned info for
a single video, and copies a real clip as the "download", so the whole
register-like-an-upload flow runs without the network. The real yt-dlp CLI
was checked by hand against a live site; the sandbox proxy blocks its TLS,
so no test here hits TikTok.
"""
import json
import os
import stat
import textwrap
import time

import mongomock
import pytest
from fastapi.testclient import TestClient

from app import link_download, tiktok_profile
from app.catalog import Catalog
from app.config import Settings
from app.main import create_app
from app.tiktok_batches import TikTokBatches
from test_link_download import make_client
from test_whatsapp import MASTER
from test_whatsapp_convert import make_video

FAKE_YTDLP = textwrap.dedent('''\
    #!/usr/bin/env python3
    """A fake yt-dlp: flat-playlist JSON for -J --flat-playlist, canned info
    for a single video, copies a canned MP4 for a download, and logs every
    invocation's argv. Env vars steer it."""
    import json, os, shutil, sys, time
    with open(os.environ["FAKE_YTDLP_LOG"], "a") as f:
        f.write(" ".join(sys.argv[1:]) + "\\n")
    fail = os.environ.get("FAKE_YTDLP_FAIL", "")
    if "-J" in sys.argv:
        if fail == "info":
            print("ERROR: unable to download webpage", file=sys.stderr)
            sys.exit(1)
        if "--flat-playlist" in sys.argv:
            print(os.environ.get("FAKE_YTDLP_PLAYLIST", '{"entries": []}'))
        else:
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

PLAYLIST = {
    "_type": "playlist", "id": "someone", "uploader": "someone", "uploader_id": "someone",
    "title": "someone - TikTok", "playlist_count": 4,
    "entries": [
        {"id": "111", "_type": "url", "title": "First video", "description": "First video",
         "thumbnail": "https://example.com/t1.jpg", "upload_date": "20240102", "duration": 12.5,
         "view_count": 100, "webpage_url": "https://www.tiktok.com/@someone/video/111"},
        {"id": "222", "_type": "url", "title": "Second video", "description": "Second video",
         "thumbnail": "https://example.com/t2.jpg", "upload_date": "20240105", "duration": 8,
         "view_count": 250, "webpage_url": "https://www.tiktok.com/@someone/video/222"},
        {"id": "333", "_type": "playlist", "title": "Photo dump"},  # a slideshow, not a video
        {"id": "444", "_type": "url", "title": "", "description": "No title video",
         "thumbnail": "https://example.com/t4.jpg", "upload_date": "20240109", "duration": 5,
         "view_count": 7, "webpage_url": "https://www.tiktok.com/@someone/video/444"},
    ],
}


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
    monkeypatch.setenv("FAKE_YTDLP_PLAYLIST", json.dumps(PLAYLIST))
    monkeypatch.setenv("FAKE_YTDLP_FIXTURE", str(canned))
    monkeypatch.delenv("FAKE_YTDLP_FAIL", raising=False)
    monkeypatch.delenv("FAKE_YTDLP_SLEEP", raising=False)
    return script, log, canned


@pytest.fixture(autouse=True)
def clear_cache():
    # The listing cache is module-level and outlives one test: drop it so a
    # canned listing from an earlier test never leaks into the next one.
    tiktok_profile.clear_listing_cache()


def wait_for_batch(client, batch_id, timeout=60.0):
    deadline = time.monotonic() + timeout
    batch = {}
    while time.monotonic() < deadline:
        batch = client.get(f"/api/v1/tiktok/batches/{batch_id}", headers=MASTER).json()
        if batch["status"] in ("done", "cancelled"):
            return batch
        time.sleep(0.2)
    raise AssertionError(f"batch {batch_id} never finished: {batch}")


def make_batch(client, username="someone", videos=None, template="{username}_{date}_{index}"):
    if videos is None:
        videos = [{"id": "111", "title": "First video", "upload_date": "20240102"},
                  {"id": "222", "title": "Second video", "upload_date": "20240105"}]
    r = client.post("/api/v1/tiktok/download", headers=MASTER,
                    json={"username": username, "videos": videos, "name_template": template})
    assert r.status_code == 202, r.text
    return r.json()


# --------------------------------------------------------------------------- username normalisation


@pytest.mark.parametrize("raw,expected", [
    ("someone", "someone"),
    ("@someone", "someone"),
    ("https://www.tiktok.com/@someone", "someone"),
    ("https://www.tiktok.com/@someone?lang=en", "someone"),
    ("https://m.tiktok.com/@user.name_1", "user.name_1"),
    ("tiktok.com/@someone", "someone"),
    ("  @someone  ", "someone"),
])
def test_normalize_username_accepts(raw, expected):
    assert tiktok_profile.normalize_username(raw) == expected


@pytest.mark.parametrize("bad", [
    "",
    "not a user!",
    "a" * 25,
    "https://www.youtube.com/@someone",
    "https://www.tiktok.com/@someone/video/123456",
    "https://www.tiktok.com/trending",
    "https://evil.com/@someone",
    "http://127.0.0.1/@someone",
    "https://user:pass@tiktok.com/@someone",
])
def test_normalize_username_rejects(bad):
    with pytest.raises(tiktok_profile.TikTokProfileError):
        tiktok_profile.normalize_username(bad)


def test_profile_url_keeps_lan_rules():
    # The constructed URL goes through validate_url, so a hostile host in
    # the username can never turn into a LAN fetch.
    assert tiktok_profile.profile_url("someone") == "https://www.tiktok.com/@someone"
    with pytest.raises(link_download.LinkDownloadError):
        link_download.validate_url("http://127.0.0.1/@someone")


# --------------------------------------------------------------------------- listing


def test_list_videos_parses_entries_and_skips_slideshows(tmp_path, fake_ytdlp):
    script, _, _ = fake_ytdlp
    result = tiktok_profile.list_videos("someone", str(script))
    assert result["username"] == "someone"
    assert result["display_name"] == "someone"
    assert result["total"] == 4
    assert result["skipped_slideshows"] == 1
    assert result["has_more"] is False
    videos = result["videos"]
    assert [v["id"] for v in videos] == ["111", "222", "444"]
    first = videos[0]
    assert first == {"id": "111", "title": "First video",
                     "thumbnail": "https://example.com/t1.jpg", "upload_date": "20240102",
                     "duration": 12.5, "view_count": 100,
                     "url": "https://www.tiktok.com/@someone/video/111"}
    assert videos[2]["title"] == "No title video"  # empty title falls back to the description


def test_list_videos_caches_and_pages(tmp_path, fake_ytdlp):
    script, log, _ = fake_ytdlp
    first = tiktok_profile.list_videos("@someone", str(script), limit=2, offset=0)
    second = tiktok_profile.list_videos("someone", str(script), limit=2, offset=0)
    assert second["cached"] is True
    assert first["videos"] == second["videos"]
    # The second call never ran yt-dlp again.
    assert log.read_text().count("--flat-playlist") == 1
    # A different page is a different cache entry.
    tiktok_profile.list_videos("someone", str(script), limit=2, offset=2)
    assert log.read_text().count("--flat-playlist") == 2


def test_list_videos_surfaces_ytdlp_error(tmp_path, fake_ytdlp, monkeypatch):
    script, _, _ = fake_ytdlp
    monkeypatch.setenv("FAKE_YTDLP_FAIL", "info")
    with pytest.raises(tiktok_profile.TikTokProfileError) as exc:
        tiktok_profile.list_videos("someone", str(script))
    assert "unable to download webpage" in str(exc.value)


def test_list_videos_missing_ytdlp(tmp_path):
    with pytest.raises(tiktok_profile.TikTokProfileError) as exc:
        tiktok_profile.list_videos("someone", "/nonexistent/yt-dlp")
    assert "not installed" in str(exc.value)


# --------------------------------------------------------------------------- name templates


@pytest.mark.parametrize("template,kw,expected", [
    ("{username}_{date}_{index}", {"username": "someone", "date": "20240102", "index": 1, "video_id": "111", "title": "First"}, "someone_20240102_1"),
    ("{username}_{id}", {"username": "someone", "video_id": "111"}, "someone_111"),
    ("{title}", {"video_id": "111", "title": "My cool video"}, "My_cool_video"),
    ("{title}", {"video_id": "111", "title": "فيديو جميل"}, "فيديو_جميل"),  # Arabic letters are kept
    ("{title}", {"video_id": "111", "title": "a/b:c?d"}, "a_b_c_d"),
    ("", {"video_id": "111", "title": "First"}, "111"),  # empty template falls back to the id
    ("!!!", {"video_id": "111", "title": "First"}, "111"),  # cleans down to nothing: falls back to the id
])
def test_render_name(template, kw, expected):
    assert tiktok_profile.render_name(template, **kw) == expected


def test_render_title():
    assert tiktok_profile.render_title("Villa_{n}", index=3, title="Old") == "Villa_3"
    assert tiktok_profile.render_title("{title} (copy)", index=1, title="Old name") == "Old name (copy)"
    assert tiktok_profile.render_title("  ", index=1, title="Old") == ""


# --------------------------------------------------------------------------- the profile endpoint


def test_profile_endpoint_needs_master_key(tmp_path, fake_ytdlp):
    script, _, _ = fake_ytdlp
    with make_client(tmp_path, script) as client:
        assert client.post("/api/v1/tiktok/profile", json={"username": "someone"}).status_code == 401
        assert client.get("/api/v1/tiktok/batches", headers=MASTER).status_code == 200


def test_profile_endpoint_lists_videos(tmp_path, fake_ytdlp):
    script, _, _ = fake_ytdlp
    with make_client(tmp_path, script) as client:
        r = client.post("/api/v1/tiktok/profile", headers=MASTER, json={"username": "@someone"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["username"] == "someone"
        assert len(body["videos"]) == 3
        assert body["skipped_slideshows"] == 1


@pytest.mark.parametrize("bad", ["not a user!", "https://www.tiktok.com/@x/video/1", ""])
def test_profile_endpoint_rejects_bad_input(tmp_path, fake_ytdlp, bad):
    script, _, _ = fake_ytdlp
    with make_client(tmp_path, script) as client:
        r = client.post("/api/v1/tiktok/profile", headers=MASTER, json={"username": bad})
        assert r.status_code == 422, (bad, r.text)


def test_profile_endpoint_missing_ytdlp(tmp_path):
    with make_client(tmp_path, "/nonexistent/yt-dlp") as client:
        r = client.post("/api/v1/tiktok/profile", headers=MASTER, json={"username": "someone"})
        assert r.status_code == 503
        assert "yt-dlp" in r.text


# --------------------------------------------------------------------------- batch downloads


def test_batch_downloads_with_template_names(tmp_path, fake_ytdlp):
    script, _, canned = fake_ytdlp
    with make_client(tmp_path, script) as client:
        created = make_batch(client)
        assert created["total"] == 2
        assert created["skipped"] == 0
        batch = wait_for_batch(client, created["batch_id"])
        assert batch["status"] == "done", batch
        assert batch["counts"] == {"queued": 0, "downloading": 0, "ready": 2,
                                   "failed": 0, "skipped": 0, "cancelled": 0}
        items = batch["items"]
        assert [i["tiktok_id"] for i in items] == ["111", "222"]
        assert items[0]["filename"] == "someone_20240102_1.mp4"
        assert items[1]["filename"] == "someone_20240105_2.mp4"
        assert all(i["upload_id"] for i in items)

        # Registered like a finished upload, with the TikTok id on the document.
        # Thumbnails are processed in the background, so wait for one.
        deadline = time.monotonic() + 20
        docs = []
        while time.monotonic() < deadline:
            docs = client.get("/api/v1/uploads", headers=MASTER, params={"status": "complete"}).json()["items"]
            if all(any(d["upload_id"] == item["upload_id"]
                       and d.get("thumbnail_status") == "ready" for d in docs)
                   for item in items):
                break
            time.sleep(0.5)
        for item in items:
            doc = next(d for d in docs if d["upload_id"] == item["upload_id"])
            assert doc["filename"] == item["filename"]
            assert doc["tiktok_video_id"] == item["tiktok_id"]
            assert doc.get("thumbnail_status") == "ready", doc
            assert client.get(f"/api/v1/videos/{item['upload_id']}/thumbnail", headers=MASTER).status_code == 200


def test_batch_skips_duplicates_on_rerun(tmp_path, fake_ytdlp):
    script, _, _ = fake_ytdlp
    with make_client(tmp_path, script) as client:
        first = wait_for_batch(client, make_batch(client)["batch_id"])
        assert first["counts"]["ready"] == 2
        second = make_batch(client)
        assert second["skipped"] == 2
        batch = wait_for_batch(client, second["batch_id"])
        assert batch["status"] == "done"
        assert batch["counts"]["skipped"] == 2
        assert batch["counts"]["ready"] == 0


def test_batch_with_ids_only_downloads_without_titles(tmp_path, fake_ytdlp):
    script, _, _ = fake_ytdlp
    with make_client(tmp_path, script) as client:
        r = client.post("/api/v1/tiktok/download", headers=MASTER,
                        json={"username": "someone", "video_ids": ["111"],
                              "name_template": "{username}_{id}"})
        assert r.status_code == 202, r.text
        batch = wait_for_batch(client, r.json()["batch_id"])
        assert batch["items"][0]["status"] == "ready", batch
        assert batch["items"][0]["filename"] == "someone_111.mp4"


def test_batch_validates_input(tmp_path, fake_ytdlp):
    script, _, _ = fake_ytdlp
    with make_client(tmp_path, script) as client:
        assert client.post("/api/v1/tiktok/download", headers=MASTER,
                           json={"username": "not a user!", "video_ids": ["1"]}).status_code == 422
        assert client.post("/api/v1/tiktok/download", headers=MASTER,
                           json={"username": "someone", "video_ids": []}).status_code == 422
        assert client.get("/api/v1/tiktok/batches/" + "0" * 32, headers=MASTER).status_code == 404
        assert client.post("/api/v1/tiktok/batches/" + "0" * 32 + "/cancel", headers=MASTER).status_code == 404
        assert client.post("/api/v1/tiktok/download", json={"username": "someone",
                                                     "video_ids": ["1"]}).status_code == 401


def test_batch_cancel_stops_the_rest(tmp_path, fake_ytdlp, monkeypatch):
    script, _, _ = fake_ytdlp
    monkeypatch.setenv("FAKE_YTDLP_SLEEP", "3")
    videos = [{"id": "111", "title": "First video", "upload_date": "20240102"},
              {"id": "222", "title": "Second video", "upload_date": "20240105"},
              {"id": "444", "title": "No title video", "upload_date": "20240109"}]
    with make_client(tmp_path, script) as client:
        batch_id = make_batch(client, videos=videos)["batch_id"]
        time.sleep(0.5)  # the first video is downloading; the rest are queued
        r = client.post(f"/api/v1/tiktok/batches/{batch_id}/cancel", headers=MASTER)
        assert r.status_code == 200, r.text
        batch = wait_for_batch(client, batch_id)
        assert batch["status"] == "cancelled", batch
        statuses = [i["status"] for i in batch["items"]]
        assert statuses[0] == "ready"  # the one already downloading finishes
        assert statuses[1:] == ["cancelled", "cancelled"]


def test_failed_download_marks_item_failed(tmp_path, fake_ytdlp, monkeypatch):
    script, _, _ = fake_ytdlp
    monkeypatch.setenv("FAKE_YTDLP_FAIL", "download")
    with make_client(tmp_path, script) as client:
        batch = wait_for_batch(client, make_batch(client)["batch_id"])
        assert batch["status"] == "done"
        assert batch["counts"]["failed"] == 2
        assert "fragment" in batch["items"][0]["error"]


def test_batch_list_endpoint(tmp_path, fake_ytdlp):
    script, _, _ = fake_ytdlp
    with make_client(tmp_path, script) as client:
        created = make_batch(client)
        body = client.get("/api/v1/tiktok/batches", headers=MASTER).json()
        assert [b["batch_id"] for b in body["batches"]] == [created["batch_id"]]
        wait_for_batch(client, created["batch_id"])


# --------------------------------------------------------------------------- the queue itself


def test_batches_recover_after_restart(tmp_path):
    from app.tiktok_batches import TikTokBatches
    batches = TikTokBatches(tmp_path / "tiktok" / "batches.db")
    batch = batches.create_batch("b1", "someone", "{username}_{id}", [
        {"id": "111", "url": "https://www.tiktok.com/@someone/video/111"},
        {"id": "222", "url": "https://www.tiktok.com/@someone/video/222"}])
    assert batch["counts"]["queued"] == 2
    claimed = batches.claim_next()
    assert claimed["tiktok_id"] == "111"
    assert batches.get_batch("b1")["counts"]["downloading"] == 1
    # A restart re-queues the interrupted download; the finished one stays.
    assert batches.recover() == 1
    assert batches.get_batch("b1")["counts"]["queued"] == 2
    batches.finish_item(claimed["id"], "ready", upload_id="a" * 32, filename="x.mp4",
                        username="someone")
    assert batches.is_downloaded("111") == "a" * 32
    # A new batch skips it at once.
    second = batches.create_batch("b2", "someone", "{username}_{id}", [
        {"id": "111", "url": "https://www.tiktok.com/@someone/video/111"}])
    assert second["counts"]["skipped"] == 1


# --------------------------------------------------------------------------- bulk rename


def test_bulk_rename_renames_titles_not_files(tmp_path, fake_ytdlp):
    script, _, _ = fake_ytdlp
    with make_client(tmp_path, script) as client:
        batch = wait_for_batch(client, make_batch(client)["batch_id"])
        ids = [i["upload_id"] for i in batch["items"]]
        filenames = [i["filename"] for i in batch["items"]]
        r = client.post("/api/v1/videos/bulk-rename", headers=MASTER,
                        json={"upload_ids": ids, "template": "Villa_{n}"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["failed"] == []
        assert body["renamed"] == [{"upload_id": ids[0], "title": "Villa_1"},
                                   {"upload_id": ids[1], "title": "Villa_2"}]
        docs = client.get("/api/v1/uploads", headers=MASTER, params={"status": "complete"}).json()["items"]
        for upload_id, filename in zip(ids, filenames):
            doc = next(d for d in docs if d["upload_id"] == upload_id)
            assert doc["title"] == f"Villa_{ids.index(upload_id) + 1}"
            assert doc["filename"] == filename  # the stored file name did not change


def test_bulk_rename_keeps_going_past_unknown_ids(tmp_path, fake_ytdlp):
    script, _, _ = fake_ytdlp
    with make_client(tmp_path, script) as client:
        batch = wait_for_batch(client, make_batch(client)["batch_id"])
        good = batch["items"][0]["upload_id"]
        r = client.post("/api/v1/videos/bulk-rename", headers=MASTER,
                        json={"upload_ids": ["0" * 32, good, good],
                              "template": "{title} (copy)"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["failed"] == [{"upload_id": "0" * 32, "error": "Unknown video"}]
        assert len(body["renamed"]) == 1  # the duplicate id was renamed once
        assert body["renamed"][0]["title"].endswith("(copy)")


def test_bulk_rename_needs_master_key(tmp_path, fake_ytdlp):
    script, _, _ = fake_ytdlp
    with make_client(tmp_path, script) as client:
        assert client.post("/api/v1/videos/bulk-rename", json={"upload_ids": ["0" * 32],
                                                        "template": "x"}).status_code == 401


# --------------------------------------------------------------------------- v37: thumbnail picking


@pytest.mark.parametrize("entry,expected", [
    # The widest https thumbnail wins, whatever order yt-dlp listed them in.
    ({"thumbnails": [{"url": "https://a.tiktokcdn.com/s.jpg", "width": 100},
                     {"url": "https://a.tiktokcdn.com/l.jpg", "width": 360},
                     {"url": "https://a.tiktokcdn.com/m.jpg", "width": 200}]},
     "https://a.tiktokcdn.com/l.jpg"),
    # http entries are ignored; a widthless entry counts as width 0.
    ({"thumbnails": [{"url": "http://a.tiktokcdn.com/s.jpg", "width": 999},
                     {"url": "https://a.tiktokcdn.com/l.jpg"}]},
     "https://a.tiktokcdn.com/l.jpg"),
    # No thumbnails list: fall back to the thumbnail field.
    ({"thumbnail": "https://example.com/t.jpg"}, "https://example.com/t.jpg"),
    # A non-http(s) thumbnail is ignored, not handed to an <img>.
    ({"thumbnail": "ftp://example.com/t.jpg"}, None),
    ({}, None),
])
def test_pick_thumbnail(entry, expected):
    assert tiktok_profile._pick_thumbnail(entry) == expected


# --------------------------------------------------------------------------- v37: thumbnail proxy


# A 1x1 transparent PNG (67 bytes) — the fake CDN image for proxy tests.
PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c6360000000020001e221bc330000000049454e44ae426082")


class FakeThumbResponse:
    """A urllib response stand-in: headers + read(n) + context manager."""

    def __init__(self, data, content_type="image/png"):
        self._data = data
        self.headers = {"Content-Type": content_type}

    def read(self, n=-1):
        return self._data if n < 0 else self._data[:n]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.mark.parametrize("url", [
    "https://p16-pu-sign.tiktokcdn-us.com/obj/abc.jpg",
    "https://p16.tiktokcdn.com/obj/abc.jpg?x=1",
    "https://tiktokcdn.com/a.png",
    "https://tiktokcdn-us.com/a.webp",
])
def test_validate_thumbnail_url_accepts(url):
    assert tiktok_profile.validate_thumbnail_url(url) == url


@pytest.mark.parametrize("bad", [
    "https://example.com/a.jpg",  # not a TikTok image host
    "https://tiktokcdn.com.evil.com/a.jpg",  # suffix trick: a different domain
    "https://p16.tiktokcdn.com.evil.com/a.jpg",
    "http://p16.tiktokcdn.com/a.jpg",  # http, not https
    "https://p16.tiktokcdn.com:8080/a.jpg",  # a port is not allowed
    "https://user:pass@p16.tiktokcdn.com/a.jpg",  # credentials
    "https://127.0.0.1/a.jpg",  # LAN
    "https://p16.tiktokcdn.com@evil.com/a.jpg",  # the host is evil.com
    "not a url",
])
def test_validate_thumbnail_url_rejects(bad):
    with pytest.raises(tiktok_profile.TikTokProfileError):
        tiktok_profile.validate_thumbnail_url(bad)


def test_fetch_thumbnail_returns_bytes_and_caches():
    calls = []

    def opener(req, timeout=None):
        calls.append(req.full_url)
        return FakeThumbResponse(PNG_1X1)

    tiktok_profile.clear_thumbnail_cache()
    ctype, data = tiktok_profile.fetch_thumbnail("https://p16.tiktokcdn.com/a.jpg", opener=opener)
    assert (ctype, data) == ("image/png", PNG_1X1)
    # The second call is served from the cache: the "network" is not hit again.
    assert tiktok_profile.fetch_thumbnail("https://p16.tiktokcdn.com/a.jpg", opener=opener) == ("image/png", PNG_1X1)
    assert len(calls) == 1


def test_fetch_thumbnail_rejects_non_image():
    tiktok_profile.clear_thumbnail_cache()
    with pytest.raises(tiktok_profile.TikTokProfileError):
        tiktok_profile.fetch_thumbnail(
            "https://p16.tiktokcdn.com/a.jpg",
            opener=lambda req, timeout=None: FakeThumbResponse(b"<html>", "text/html"))


def test_fetch_thumbnail_rejects_oversize():
    tiktok_profile.clear_thumbnail_cache()
    big = b"x" * (tiktok_profile.THUMBNAIL_MAX_BYTES + 1)
    with pytest.raises(tiktok_profile.TikTokProfileError):
        tiktok_profile.fetch_thumbnail(
            "https://p16.tiktokcdn.com/a.jpg",
            opener=lambda req, timeout=None: FakeThumbResponse(big))


def test_thumbnail_endpoint_proxies_without_a_key(tmp_path, fake_ytdlp, monkeypatch):
    script, _, _ = fake_ytdlp
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        return FakeThumbResponse(PNG_1X1)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    tiktok_profile.clear_thumbnail_cache()
    with make_client(tmp_path, script) as client:
        # No API key: an <img> tag cannot send one, and the allowlist is
        # what makes this safe — the endpoint can only fetch TikTok images.
        r = client.get("/api/v1/tiktok/thumbnail", params={"url": "https://p16-pu-sign.tiktokcdn-us.com/obj/v.jpg"})
        assert r.status_code == 200, r.text
        assert r.headers["content-type"] == "image/png"
        assert r.content == PNG_1X1
        # Cached: the second identical request does not fetch again.
        client.get("/api/v1/tiktok/thumbnail", params={"url": "https://p16-pu-sign.tiktokcdn-us.com/obj/v.jpg"})
        assert len(calls) == 1
        # Anything outside the allowlist is refused.
        assert client.get("/api/v1/tiktok/thumbnail", params={"url": "https://example.com/v.jpg"}).status_code == 400
        assert client.get("/api/v1/tiktok/thumbnail", params={"url": "http://p16.tiktokcdn.com/v.jpg"}).status_code == 400
        assert client.get("/api/v1/tiktok/thumbnail").status_code == 422  # no url at all


def test_thumbnail_endpoint_upstream_failure_is_502(tmp_path, fake_ytdlp, monkeypatch):
    script, _, _ = fake_ytdlp

    def failing_urlopen(req, timeout=None):
        raise ConnectionError("refused")

    monkeypatch.setattr("urllib.request.urlopen", failing_urlopen)
    tiktok_profile.clear_thumbnail_cache()
    with make_client(tmp_path, script) as client:
        r = client.get("/api/v1/tiktok/thumbnail", params={"url": "https://p16.tiktokcdn.com/v.jpg"})
        assert r.status_code == 502, r.text


# --------------------------------------------------------------------------- v37: pagination (Load more offset)


FAKE_YTDLP_PAGED = textwrap.dedent('''\
    #!/usr/bin/env python3
    """A fake yt-dlp that honours --playlist-start/--playlist-end, so paging
    can be tested. Env vars steer it."""
    import json, os, sys
    if "-J" in sys.argv and "--flat-playlist" in sys.argv:
        start = int(sys.argv[sys.argv.index("--playlist-start") + 1])
        end = int(sys.argv[sys.argv.index("--playlist-end") + 1])
        info = json.loads(os.environ["FAKE_YTDLP_PAGED_PLAYLIST"])
        page = dict(info)
        page["entries"] = info["entries"][start - 1:end]
        print(json.dumps(page))
        sys.exit(0)
    sys.exit(1)
    ''')

# Six playlist positions: 4 videos, 2 slideshows interleaved.
PAGED_PLAYLIST = {
    "_type": "playlist", "id": "someone", "uploader": "someone", "uploader_id": "someone",
    "title": "someone - TikTok", "playlist_count": 6,
    "entries": [
        {"id": "1", "_type": "url", "title": "One",
         "thumbnail": "https://p16.tiktokcdn.com/one.jpg", "upload_date": "20240101",
         "duration": 5, "view_count": 1, "webpage_url": "https://www.tiktok.com/@someone/video/1"},
        {"id": "s1", "_type": "playlist", "title": "Photos"},
        {"id": "2", "_type": "url", "title": "Two",
         "thumbnails": [{"url": "https://p16.tiktokcdn.com/two-s.jpg", "width": 100},
                        {"url": "https://p16.tiktokcdn.com/two-l.jpg", "width": 360},
                        {"url": "https://p16.tiktokcdn.com/two-m.jpg", "width": 200}],
         "upload_date": "20240102", "duration": 6, "view_count": 2,
         "webpage_url": "https://www.tiktok.com/@someone/video/2"},
        {"id": "3", "_type": "url", "title": "Three",
         "thumbnail": "https://p16-pu-sign.tiktokcdn-us.com/three.jpg", "upload_date": "20240103",
         "duration": 7, "view_count": 3, "webpage_url": "https://www.tiktok.com/@someone/video/3"},
        {"id": "s2", "_type": "playlist", "title": "More photos"},
        {"id": "4", "_type": "url", "title": "Four", "upload_date": "20240104",
         "duration": 8, "view_count": 4, "webpage_url": "https://www.tiktok.com/@someone/video/4"},
    ],
}


@pytest.fixture
def paged_ytdlp(tmp_path, monkeypatch):
    script = tmp_path / "yt-dlp-paged"
    script.write_text(FAKE_YTDLP_PAGED)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("FAKE_YTDLP_PAGED_PLAYLIST", json.dumps(PAGED_PLAYLIST))
    return script


def test_list_videos_paging_skips_consumed_positions(paged_ytdlp):
    script = paged_ytdlp
    page1 = tiktok_profile.list_videos("someone", str(script), limit=3, offset=0)
    assert [v["id"] for v in page1["videos"]] == ["1", "2"]
    assert page1["skipped_slideshows"] == 1
    assert page1["has_more"] is True
    # Thumbnail picking runs through the same path: the widest thumbnail
    # wins, the tiktokcdn-us.com host survives, and a missing thumbnail is None.
    assert page1["videos"][1]["thumbnail"] == "https://p16.tiktokcdn.com/two-l.jpg"
    # The next offset is videos shown + slideshows skipped (consumed
    # playlist positions). Videos-shown alone (2) would re-fetch video "2".
    assert [v["id"] for v in tiktok_profile.list_videos(
        "someone", str(script), limit=3, offset=2)["videos"]] == ["2", "3"]
    consumed = len(page1["videos"]) + page1["skipped_slideshows"]
    assert consumed == 3
    page2 = tiktok_profile.list_videos("someone", str(script), limit=3, offset=consumed)
    assert [v["id"] for v in page2["videos"]] == ["3", "4"]
    assert page2["videos"][0]["thumbnail"] == "https://p16-pu-sign.tiktokcdn-us.com/three.jpg"
    assert page2["videos"][1]["thumbnail"] is None
    assert page2["skipped_slideshows"] == 1
    assert page2["has_more"] is False
    assert not {v["id"] for v in page1["videos"]} & {v["id"] for v in page2["videos"]}


def test_profile_endpoint_pages_without_duplicates(tmp_path, paged_ytdlp):
    script = paged_ytdlp
    with make_client(tmp_path, script) as client:
        first = client.post("/api/v1/tiktok/profile", headers=MASTER,
                            json={"username": "someone", "limit": 3, "offset": 0}).json()
        consumed = len(first["videos"]) + first["skipped_slideshows"]
        second = client.post("/api/v1/tiktok/profile", headers=MASTER,
                             json={"username": "someone", "limit": 3, "offset": consumed}).json()
        assert [v["id"] for v in first["videos"]] == ["1", "2"]
        assert [v["id"] for v in second["videos"]] == ["3", "4"]
        assert second["has_more"] is False
