"""v32: per-stage timeline recording, the SSE queue stream, and the log
buffer/endpoint. Real sends run against the same FakeBackend the other queue
tests use; the SSE generator is driven directly so the test does not need a
live HTTP stream."""
import asyncio
import json
import logging
import time
from datetime import datetime
from types import SimpleNamespace

import mongomock
import pytest
from fastapi.testclient import TestClient

from app.catalog import Catalog
from app.config import Settings
from app.logbuffer import LogRingBuffer
from app.main import (_finish_timeline, _job_public, _notify_log,
                      _notify_queue_changed, _queue_event_stream,
                      _track_progress, create_app)
from app.whatsapp import WhatsAppService
from test_security import READONLY, make_app
from test_wa_queue import make_client, post, queue, wait_for
from test_whatsapp import MASTER, FakeBackend, already_logged_in, upload

LOGGER = logging.getLogger("video_upload")


def _fake_app():
    """Enough of an app for the pure timeline helpers (no HTTP, no loop)."""
    return SimpleNamespace(state=SimpleNamespace(wa_progress={}, wa_queue_watchers=set(),
                                                 wa_loop=None, wa_last_notify=0.0))


def _stream_app(tmp_path):
    """A real app (no lifespan) for driving the SSE generator directly."""
    FakeBackend.instances = []
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, whatsapp_enabled=True,
                        whatsapp_country_code="966", whatsapp_login_timeout_seconds=5,
                        whatsapp_queue_delay_seconds=0, whatsapp_workers=1)
    svc = WhatsAppService(settings, backend_factory=lambda: FakeBackend(already_logged_in), out=lambda *_: None)
    cat = Catalog(mongomock.MongoClient(tz_aware=True)["t"]["videos"])
    return create_app(settings, cat, whatsapp=svc), svc


# --------------------------------------------------------------------------- timeline


def test_track_progress_builds_timeline_and_closes_stages():
    app = _fake_app()
    _track_progress(app, "j1", "checking", 0, 0, created=1000.0)
    _track_progress(app, "j1", "checking", 5, 10)                 # same stage: no new entry
    _track_progress(app, "j1", "converting", 0, 0)
    _track_progress(app, "j1", "sending", 0, 100)
    timeline = app.state.wa_progress["j1"]["timeline"]
    assert [e["stage"] for e in timeline] == ["waiting", "checking", "converting", "sending"]
    assert timeline[0]["started_at"] == "1970-01-01T00:16:40+00:00"     # seeded from created
    assert timeline[0]["finished_at"] is not None and timeline[1]["finished_at"] is not None
    assert timeline[2]["finished_at"] is not None
    assert timeline[3]["finished_at"] is None                              # open stage
    assert timeline[1]["started_at"] == timeline[0]["finished_at"]        # contiguous
    assert app.state.wa_progress["j1"]["stage"] == "sending"
    assert app.state.wa_progress["j1"]["done"] == 0 and app.state.wa_progress["j1"]["total"] == 100


def test_track_progress_waiting_ends_when_work_starts():
    app = _fake_app()
    _track_progress(app, "j1", "checking", 0, 0, created=1000.0)
    timeline = app.state.wa_progress["j1"]["timeline"]
    assert timeline[0]["stage"] == "waiting" and timeline[0]["started_at"] == "1970-01-01T00:16:40+00:00"
    assert timeline[0]["finished_at"] == timeline[1]["started_at"]   # contiguous, no gap
    assert timeline[1]["stage"] == "checking" and timeline[1]["finished_at"] is None


def test_finish_timeline_closes_open_entry_and_returns_a_copy():
    app = _fake_app()
    assert _finish_timeline(app, "missing") is None
    _track_progress(app, "j1", "checking", 0, 0, created=1000.0)
    finished = _finish_timeline(app, "j1")
    assert finished[-1]["stage"] == "checking" and finished[-1]["finished_at"] is not None
    assert app.state.wa_progress["j1"]["timeline"][-1]["finished_at"] is not None
    finished[0]["stage"] = "tampered"                                   # copies, not the live list
    assert app.state.wa_progress["j1"]["timeline"][0]["stage"] == "waiting"


def test_job_public_timeline_shapes():
    base = {"id": "j1", "batch_id": "b1", "to": "966501234567", "to_number": "966501234567",
            "upload_id": "v1", "filename": "v1.mp4", "caption": None, "as_document": None,
            "status": "queued", "created": 1000.0, "started": None, "finished": None,
            "attempts": 0, "error": None, "ambiguous": False, "timings": None, "timeline": None,
            "sent_as": None, "note": None, "message_id": None, "duplicate": False}
    app = _fake_app()

    queued = _job_public({**base, "status": "queued"})
    assert queued["timeline"] == [{"stage": "waiting", "started_at": "1970-01-01T00:16:40+00:00",
                                   "finished_at": None}]
    assert queued["timings"] is None

    cancelled = _job_public({**base, "status": "cancelled", "finished": 1500.0})
    assert cancelled["timeline"][0]["finished_at"] == "1970-01-01T00:25:00+00:00"

    live = {"stage": "sending", "done": 3, "total": 9,
            "timeline": [{"stage": "waiting", "started_at": "1970-01-01T00:16:40+00:00",
                          "finished_at": "1970-01-01T00:16:45+00:00"},
                         {"stage": "sending", "started_at": "1970-01-01T00:16:45+00:00", "finished_at": None}]}
    app.state.wa_progress["j1"] = live
    sending = _job_public({**base, "status": "sending"}, progress=live)
    assert sending["progress"]["timeline"] == live["timeline"]

    stored = [{"stage": "waiting", "started_at": "1970-01-01T00:16:40+00:00",
               "finished_at": "1970-01-01T00:16:45+00:00"},
              {"stage": "sending", "started_at": "1970-01-01T00:16:45+00:00",
               "finished_at": "1970-01-01T00:16:47+00:00"}]
    sent = _job_public({**base, "status": "sent", "finished": 1007.0, "timeline": json.dumps(stored),
                        "timings": json.dumps({"check": 0.0, "convert": 0.1, "send": 1.9})})
    assert sent["timeline"] == stored
    assert sent["timings"] == {"check": 0.0, "convert": 0.1, "send": 1.9}

    legacy = _job_public({**base, "status": "sent", "finished": 1007.0,
                          "timings": {"check": 0.0, "convert": 0.1, "send": 1.9}})
    assert "timeline" not in legacy     # pre-v32 jobs: clients fall back to timings


def test_queue_finish_persists_timeline(tmp_path):
    from app.wa_queue import SendQueue
    q = SendQueue(tmp_path / "q.db")
    q.enqueue("b1", [{"to": "966501234567", "upload_id": "v1", "filename": "v1.mp4"}])
    job = q.claim_next_available()
    timeline = [{"stage": "waiting", "started_at": "2026-12-07T00:00:00+00:00",
                 "finished_at": "2026-12-07T00:00:01+00:00"},
                {"stage": "sending", "started_at": "2026-12-07T00:00:01+00:00",
                 "finished_at": "2026-12-07T00:00:02+00:00"}]
    q.finish(job["id"], "sent", message_id="wamid.1", timings={"send": 1.0}, timeline=timeline)
    got = q.get(job["id"])
    assert json.loads(got["timeline"]) == timeline          # stored as JSON text, like timings
    assert json.loads(got["timings"]) == {"send": 1.0}


# --------------------------------------------------------------------------- log buffer


def test_log_buffer_keeps_last_lines_and_filters():
    buf = LogRingBuffer(maxlen=3)
    for i in range(5):
        buf.emit(logging.LogRecord("video_upload.media", logging.INFO, __file__, i, f"line {i}", None, None))
    assert [e["message"] for _, e in buf.entries(limit=10)[0]] == ["line 2", "line 3", "line 4"]
    seqs, _ = zip(*buf.entries(limit=10)[0])
    assert list(seqs) == [3, 4, 5]                                     # seq keeps counting after eviction
    assert [e["message"] for _, e in buf.entries(since_seq=4, limit=10)[0]] == ["line 4"]
    entries, total = buf.entries(limit=10, min_level=logging.WARNING)
    assert entries == [] and total == 0
    buf.emit(logging.LogRecord("video_upload", logging.ERROR, __file__, 9, "bad", None, None))
    assert [e["message"] for _, e in buf.entries(limit=10, min_level=logging.WARNING)[0]] == ["bad"]
    assert [e["level"] for _, e in buf.entries(limit=1)[0]] == ["ERROR"]
    assert buf.entries(limit=10)[0][0][1]["logger"] == "video_upload.media"


def test_log_buffer_filters_by_logger_substring():
    buf = LogRingBuffer(maxlen=10)
    buf.emit(logging.LogRecord("video_upload.whatsapp", logging.INFO, __file__, 1, "wa one", None, None))
    buf.emit(logging.LogRecord("video_upload.media", logging.INFO, __file__, 2, "media one", None, None))
    buf.emit(logging.LogRecord("video_upload.whatsapp", logging.WARNING, __file__, 3, "wa two", None, None))
    got, total = buf.entries(limit=10, logger_substrings=("whatsapp",))
    assert [e["message"] for _, e in got] == ["wa one", "wa two"] and total == 2
    got, total = buf.entries(limit=10, logger_substrings=("WHATSAPP",))   # case-insensitive
    assert total == 2
    got, total = buf.entries(limit=10, logger_substrings=("whatsapp", "media"))   # any match wins
    assert total == 3
    got, total = buf.entries(limit=10, logger_substrings=("nope",))
    assert got == [] and total == 0
    got, total = buf.entries(limit=10, logger_substrings=("whatsapp",), min_level=logging.WARNING)
    assert [e["message"] for _, e in got] == ["wa two"] and total == 1   # combines with level


# --------------------------------------------------------------------------- GET /api/v1/logs


@pytest.fixture
def info_logging():
    """The tests' logger level is WARNING unless set; the endpoint test needs INFO."""
    level = LOGGER.level
    LOGGER.setLevel(logging.INFO)
    try:
        yield
    finally:
        LOGGER.setLevel(level)


def test_logs_endpoint_filters_and_auth(tmp_path, info_logging):
    with make_app(tmp_path, whatsapp=True, readonly_key="readonly-key") as client:
        assert client.get("/api/v1/logs").status_code == 401
        assert client.get("/api/v1/logs", headers={"X-API-Key": "wrong"}).status_code == 401
        assert client.get("/api/v1/logs", headers=MASTER).status_code == 200      # master is read-only too
        LOGGER.info("hello logs")
        LOGGER.warning("a warning")
        LOGGER.error("an error")
        got = client.get("/api/v1/logs", headers=READONLY)
        assert got.status_code == 200
        body = got.json()
        assert body["total"] >= 3
        lines = [e["message"] for e in body["logs"]]
        assert "hello logs" in lines and "a warning" in lines and "an error" in lines
        assert body["logs"][-1]["message"] == "an error"              # chronological, oldest first
        assert set(body["logs"][-1]) == {"ts", "level", "logger", "message"}
        limited = client.get("/api/v1/logs?limit=1", headers=READONLY).json()
        assert len(limited["logs"]) == 1 and limited["total"] >= 3
        warnings = client.get("/api/v1/logs?level=WARNING", headers=READONLY).json()
        assert all(e["level"] in ("WARNING", "ERROR", "CRITICAL") for e in warnings["logs"])
        assert "hello logs" not in [e["message"] for e in warnings["logs"]]
        assert client.get("/api/v1/logs?level=bogus", headers=READONLY).status_code == 400
        assert client.get("/api/v1/logs?limit=0", headers=READONLY).status_code == 422
        assert client.get("/api/v1/logs?limit=501", headers=READONLY).status_code == 422

        wa_log = logging.getLogger("video_upload.whatsapp")
        media_log = logging.getLogger("video_upload.media")
        wa_log.info("wa hello")
        media_log.info("media hello")
        wa_log.warning("wa warning")
        wa = client.get("/api/v1/logs?logger=whatsapp", headers=READONLY).json()
        msgs = [e["message"] for e in wa["logs"]]
        assert "wa hello" in msgs and "wa warning" in msgs
        assert "media hello" not in msgs and "hello logs" not in msgs
        assert all(e["logger"] == "video_upload.whatsapp" for e in wa["logs"])
        both = client.get("/api/v1/logs?logger=whatsapp,media", headers=READONLY).json()
        both_msgs = [e["message"] for e in both["logs"]]
        assert "media hello" in both_msgs and "wa hello" in both_msgs
        assert "hello logs" not in both_msgs   # "video_upload" matches neither substring
        none = client.get("/api/v1/logs?logger=nope", headers=READONLY).json()
        assert none["logs"] == [] and none["total"] == 0
        wa_warn = client.get("/api/v1/logs?logger=whatsapp&level=WARNING", headers=READONLY).json()
        warn_msgs = [e["message"] for e in wa_warn["logs"]]
        assert "wa warning" in warn_msgs and "wa hello" not in warn_msgs
        limited = client.get("/api/v1/logs?logger=whatsapp&limit=1", headers=READONLY).json()
        assert len(limited["logs"]) == 1 and limited["total"] >= 2


def test_logs_capture_info_without_test_fixture_level(tmp_path):
    """v33: uvicorn's default logging leaves the root at WARNING, which used
    to drop every INFO line before it reached the buffer — the logs panel
    would have shown almost nothing in production. The app lifespan pins the
    video_upload logger to INFO, so INFO lines are captured without any test
    fixture setting the level. (Restores the previous level afterwards.)"""
    prev = LOGGER.level
    try:
        with make_app(tmp_path, whatsapp=True, readonly_key="readonly-key") as client:
            assert LOGGER.level == logging.INFO
            logging.getLogger("video_upload.whatsapp").info("info without fixture")
            got = client.get("/api/v1/logs?logger=whatsapp", headers=READONLY).json()
            assert "info without fixture" in [e["message"] for e in got["logs"]]
    finally:
        LOGGER.setLevel(prev)


# --------------------------------------------------------------------------- SSE stream


def test_stream_requires_auth(tmp_path):
    with make_client(tmp_path)[0] as client:
        assert client.get("/api/v1/whatsapp/queue/stream").status_code == 401
        assert client.get("/api/v1/whatsapp/queue/stream", headers={"X-API-Key": "wrong"}).status_code == 401
        with client.stream("GET", "/api/v1/whatsapp/queue/stream", headers=MASTER) as resp:
            assert resp.status_code == 200
            assert next(resp.iter_lines()).startswith("event: queue")


def test_sse_stream_snapshot_then_update_then_log(tmp_path, info_logging):
    app, _svc = _stream_app(tmp_path)

    async def drive():
        app.state.wa_loop = asyncio.get_running_loop()
        buf = app.state.wa_log_buffer
        buf.set_notify(lambda entry: _notify_log(app))
        LOGGER.addHandler(buf)
        try:
            async def never_disconnected():
                return False

            gen = _queue_event_stream(app, never_disconnected)
            first = await asyncio.wait_for(gen.__anext__(), timeout=5)
            assert first.startswith("event: queue\ndata: ")
            payload = json.loads(first.split("data: ", 1)[1])
            assert payload["counts"] == {"queued": 0, "sending": 0, "sent": 0, "failed": 0,
                                         "unconfirmed": 0, "cancelled": 0}
            assert payload["jobs"] == []

            app.state.wa_queue.enqueue("b1", [{"to": "966501234567", "upload_id": "v1",
                                               "filename": "v1.mp4"}])
            _notify_queue_changed(app, force=True)
            second = await asyncio.wait_for(gen.__anext__(), timeout=5)
            assert second.startswith("event: queue\ndata: ")
            payload2 = json.loads(second.split("data: ", 1)[1])
            assert payload2["counts"]["queued"] == 1
            assert payload2["jobs"][0]["timeline"][0]["stage"] == "waiting"

            LOGGER.warning("stream test line")
            third = await asyncio.wait_for(gen.__anext__(), timeout=5)
            assert third.startswith("event: log\ndata: ")
            lines = json.loads(third.split("data: ", 1)[1])["logs"]
            assert any(e["message"] == "stream test line" for e in lines)
            await gen.aclose()
            assert len(app.state.wa_queue_watchers) == 0
        finally:
            buf.set_notify(None)
            LOGGER.removeHandler(buf)

    asyncio.run(drive())


def test_rest_mutation_wakes_stream_subscribers(tmp_path):
    with make_client(tmp_path)[0] as client:
        app = client.app
        watcher = asyncio.Queue()
        app.state.wa_queue_watchers.add(watcher)
        try:
            uid = upload(client, name="wake.mp4")
            got = post(client, to="+966501234567", video_ids=[uid]).json()
            assert got["queued"] == 1
            # The wake-up runs on the portal thread; poll the queue instead of
            # awaiting it from a different loop. The watcher also gets "log"
            # markers (e.g. the thumbnail warning from the upload above), so
            # drain until "queue" shows up rather than assuming it is first.
            deadline = time.monotonic() + 2
            markers = []
            while time.monotonic() < deadline:
                while not watcher.empty():
                    markers.append(watcher.get_nowait())
                if "queue" in markers:
                    break
                time.sleep(0.05)
            assert "queue" in markers
        finally:
            app.state.wa_queue_watchers.discard(watcher)


# --------------------------------------------------------------------------- end to end


def test_sent_job_carries_timeline_consistent_with_timings(tmp_path):
    with make_client(tmp_path)[0] as client:
        uid = upload(client, name="timeline.mp4")
        post(client, to="+966501234567", video_ids=[uid])
        assert wait_for(lambda: queue(client)["counts"]["sent"] == 1)
        job = queue(client)["jobs"][0]
        assert job["status"] == "sent"
        timeline = job["timeline"]
        assert [e["stage"] for e in timeline] == ["waiting", "checking", "converting", "sending"]
        for entry in timeline:
            assert entry["started_at"] is not None and entry["finished_at"] is not None
            assert entry["started_at"] <= entry["finished_at"]
        assert timeline[0]["started_at"] == job["created_at"]
        for prev, nxt in zip(timeline, timeline[1:]):
            assert nxt["started_at"] >= prev["finished_at"]
        durations = {e["stage"]: (datetime.fromisoformat(e["finished_at"])
                                  - datetime.fromisoformat(e["started_at"])).total_seconds()
                     for e in timeline}
        assert durations["sending"] >= (job["timings"]["send"] or 0) - 0.05
