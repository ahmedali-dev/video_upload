"""WhatsApp send queue: the SQLite queue itself, the batch API and the background worker (fake WhatsApp backend)."""
import json
import time

import mongomock
import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.catalog import Catalog
from app.config import Settings
from app.main import create_app
from app.wa_queue import SendQueue
from app.whatsapp import WhatsAppError, WhatsAppService
from test_whatsapp import FakeBackend, MASTER, already_logged_in, upload


def wait_for(cond, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


# --------------------------------------------------------------------------- the queue on its own


def item(to="966501234567", vid="v1", **kw):
    return {"to": to, "upload_id": vid, "filename": f"{vid}.mp4", **kw}


def test_jobs_are_taken_in_order_and_survive_a_restart(tmp_path):
    q = SendQueue(tmp_path / "q.db")
    q.enqueue("b1", [item(vid="a"), item(vid="b"), item(vid="c")])
    q.close()
    q = SendQueue(tmp_path / "q.db")                       # reopened: nothing lost
    first = q.claim_next()
    assert first["upload_id"] == "a" and first["status"] == "sending" and first["attempts"] == 1
    assert q.claim_next()["upload_id"] == "b"
    q.finish(first["id"], "sent", message_id="M1", sent_as="video")
    assert q.get(first["id"])["status"] == "sent"
    assert q.counts() == {"queued": 1, "sending": 1, "sent": 1, "failed": 0, "unconfirmed": 0, "cancelled": 0}
    assert q.claim_next()["upload_id"] == "c" and q.claim_next() is None


def test_same_video_to_same_number_is_not_queued_twice_while_active(tmp_path):
    q = SendQueue(tmp_path / "q.db")
    (j1, d1), = q.enqueue("b1", [item()])
    (j2, d2), = q.enqueue("b2", [item()])
    assert (d1, d2) == (False, True) and j2["id"] == j1["id"] and q.counts()["queued"] == 1
    (_, d3), = q.enqueue("b3", [item(to="966509999999")])      # another number: fine
    assert d3 is False
    q.finish(q.claim_next()["id"], "sent")
    (_, d4), = q.enqueue("b4", [item()])                      # after it was sent, sending again is allowed
    assert d4 is False


def test_cancel_and_retry_rules(tmp_path):
    q = SendQueue(tmp_path / "q.db")
    (a, _), (b, _) = q.enqueue("b", [item(vid="a"), item(vid="b")])
    assert q.cancel(a["id"]) is True and q.cancel(a["id"]) is False
    sending = q.claim_next()                               # b
    assert sending["id"] == b["id"] and q.cancel(b["id"]) is False        # cannot stop one that is sending
    assert q.retry(b["id"]) is False                       # not finished yet
    q.finish(b["id"], "sent")
    assert q.retry(b["id"]) is False                       # sent: never re-sent from here
    assert q.retry(a["id"]) is True and q.get(a["id"])["status"] == "queued"
    q.cancel(a["id"])
    (c, _), = q.enqueue("b2", [item(vid="a")])             # same video/number now active again
    assert q.retry(a["id"]) is False                       # would duplicate the active one
    assert q.cancel_waiting() == 1 and q.get(c["id"])["status"] == "cancelled"


def test_interrupted_sends_become_unconfirmed_and_requeue_does_not_count(tmp_path):
    q = SendQueue(tmp_path / "q.db")
    q.enqueue("b", [item(vid="a"), item(vid="b")])
    a = q.claim_next()
    q.requeue(a["id"])
    again = q.claim_next()
    assert again["id"] == a["id"] and again["attempts"] == 1
    b = q.claim_next()
    assert q.recover() == 2
    for j in (a, b):
        row = q.get(j["id"])
        assert row["status"] == "unconfirmed" and row["ambiguous"] == 1 and "may have arrived" in row["error"]


def test_old_finished_jobs_are_forgotten_recent_ones_kept(tmp_path):
    q = SendQueue(tmp_path / "q.db")
    q.enqueue("b", [item(vid="a"), item(vid="b"), item(vid="c")])
    ids = [q.claim_next()["id"] for _ in range(2)]
    q.finish(ids[0], "sent")
    q.finish(ids[1], "failed", error="x")
    q._db.execute("UPDATE jobs SET finished = ? WHERE id = ?", (time.time() - 40 * 86400, ids[0]))
    assert q.purge(30) == 1 and q.get(ids[0]) is None and q.get(ids[1]) is not None
    assert q.counts()["queued"] == 1                       # waiting jobs are never purged


# --------------------------------------------------------------------------- the API and the worker


@pytest.fixture(autouse=True)
def fast_worker(monkeypatch):
    monkeypatch.setattr(main_module, "QUEUE_IDLE_SECONDS", 0.05)
    monkeypatch.setattr(main_module, "QUEUE_OFFLINE_SECONDS", 0.05)


def make_client(tmp_path, workers=None, parallel_same_number=False, **backend_kw):
    FakeBackend.instances = []
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, whatsapp_enabled=True,
                        whatsapp_country_code="966", whatsapp_login_timeout_seconds=5, whatsapp_queue_delay_seconds=0,
                        whatsapp_workers=workers if workers is not None else 1,
                        whatsapp_parallel_same_number=parallel_same_number)
    svc = WhatsAppService(settings, backend_factory=lambda: FakeBackend(already_logged_in, **backend_kw), out=lambda *_: None)
    cat = Catalog(mongomock.MongoClient(tz_aware=True)["t"]["videos"])
    return TestClient(create_app(settings, cat, whatsapp=svc)), svc, cat


def post(c, **body):
    return c.post("/api/v1/whatsapp/send", headers=MASTER, json=body)


def queue(c, **params):
    return c.get("/api/v1/whatsapp/queue", headers=MASTER, params=params).json()


def test_many_videos_in_one_request_are_sent_in_order(tmp_path):
    with make_client(tmp_path)[0] as c:
        ids = [upload(c, name=f"v{i}.mp4") for i in range(3)]
        r = post(c, to="0501234567", video_ids=ids, caption="Villas")
        assert r.status_code == 202
        body = r.json()
        assert body["queued"] == 3 and body["duplicates"] == 0 and len(body["batch_id"]) == 12
        assert [j["upload_id"] for j in body["jobs"]] == ids and {j["to"] for j in body["jobs"]} == {"…4567"}
        assert wait_for(lambda: queue(c)["counts"]["sent"] == 3)
        backend = FakeBackend.instances[0]
        assert [s[4] for s in backend.sent] == ["v0.mp4", "v1.mp4", "v2.mp4"]      # filenames, in the order requested
        assert all(s[2] == "Villas" and s[0] == "966501234567" for s in backend.sent)
        assert backend.max_active == 1                                              # one at a time
        assert "966501234567" not in json.dumps(queue(c))                           # masked everywhere


def test_several_recipients_each_get_every_video(tmp_path):
    with make_client(tmp_path)[0] as c:
        ids = [upload(c, name=f"v{i}.mp4") for i in range(2)]
        r = post(c, to=["0501234567", "+966 55 111 2222", "0501234567"], video_ids=ids)      # duplicate number ignored
        assert r.json()["queued"] == 4
        assert wait_for(lambda: queue(c)["counts"]["sent"] == 4)
        sent = [(s[0], s[4]) for s in FakeBackend.instances[0].sent]
        assert sent == [("966501234567", "v0.mp4"), ("966501234567", "v1.mp4"),
                        ("966551112222", "v0.mp4"), ("966551112222", "v1.mp4")]                # one person at a time


def test_a_bad_request_queues_nothing(tmp_path):
    client, svc, _ = make_client(tmp_path)
    with client as c:
        good = upload(c)
        assert post(c, to="0501234567", video_ids=[good, "nope"]).status_code == 404
        assert post(c, to="12", video_ids=[good]).status_code == 400
        assert post(c, to=["0501234567", "abc"], video_ids=[good]).status_code == 400
        assert post(c, to="0501234567", video_ids=[]).status_code == 400
        assert post(c, to=[], video_ids=[good]).status_code == 400
        assert post(c, to="0501234567", video_ids=[good], caption="x" * 1025).status_code == 422
        assert sum(queue(c)["counts"].values()) == 0
    s2 = Settings(data_dir=tmp_path / "b", api_key="secret", min_free_bytes=0, whatsapp_enabled=True, whatsapp_country_code="966",
                  whatsapp_batch_max=2, whatsapp_max_bytes=150_000, whatsapp_queue_delay_seconds=0)
    svc2 = WhatsAppService(s2, backend_factory=lambda: FakeBackend(already_logged_in), out=lambda *_: None)
    with TestClient(create_app(s2, Catalog(mongomock.MongoClient(tz_aware=True)["t"]["v"]), whatsapp=svc2)) as c:
        a, b, big = upload(c, name="a.mp4"), upload(c, name="b.mp4"), upload(c, data=b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"x" * 200_000, name="big.mp4")
        assert post(c, to="0501234567", video_ids=[a, b, a]).json()["queued"] == 2           # repeated id counted once
        r = post(c, to=["0501234567", "0551112222"], video_ids=[a, b])
        assert r.status_code == 400 and "limit" in r.json()["detail"]
        r = post(c, to="0501234567", video_ids=[big])
        assert r.status_code == 413 and "big.mp4" in r.json()["detail"]


def test_double_click_does_not_queue_twice(tmp_path):
    client, svc, _ = make_client(tmp_path)
    with client as c:
        vid = upload(c)
        FakeBackend.instances[0]._connected = False                # hold the queue so the first job stays waiting
        first = post(c, to="0501234567", video_ids=[vid]).json()
        second = post(c, to="0501234567", video_ids=[vid]).json()
        assert (first["queued"], second["queued"], second["duplicates"]) == (1, 0, 1)
        assert second["jobs"][0]["id"] == first["jobs"][0]["id"] and second["jobs"][0]["duplicate"] is True


def test_every_queue_route_needs_the_master_key(tmp_path):
    with make_client(tmp_path)[0] as c:
        for method, url in [("post", "/api/v1/whatsapp/send"), ("get", "/api/v1/whatsapp/queue"), ("get", "/api/v1/whatsapp/jobs/1"),
                            ("post", "/api/v1/whatsapp/jobs/1/cancel"), ("post", "/api/v1/whatsapp/jobs/1/retry"), ("post", "/api/v1/whatsapp/queue/cancel")]:
            kw = {"json": {}} if method == "post" else {}
            # 401, or 429 once the auth rate limiter has seen 10 failures from this client
            assert getattr(c, method)(url, **kw).status_code in (401, 429), url
            assert getattr(c, method)(url, headers={"X-API-Key": "wrong"}, **kw).status_code in (401, 429), url


def test_waits_while_whatsapp_is_down_then_sends(tmp_path):
    with make_client(tmp_path)[0] as c:
        vid = upload(c)
        backend = FakeBackend.instances[0]
        backend._connected = False
        post(c, to="0501234567", video_ids=[vid])
        time.sleep(0.4)
        q = queue(c)
        assert q["paused"] is True and q["counts"]["queued"] == 1 and not backend.sent
        assert q["jobs"][0]["position"] == 1
        backend._connected = True
        assert wait_for(lambda: queue(c)["counts"]["sent"] == 1) and queue(c)["paused"] is False


def test_losing_the_connection_before_a_send_puts_the_job_back(tmp_path):
    client, svc, _ = make_client(tmp_path)
    with client as c:
        vid = upload(c)
        backend = FakeBackend.instances[0]
        real = svc.send_video
        calls = []

        def flaky(*a, **kw):
            calls.append(1)
            if len(calls) == 1:
                backend._connected = False
                raise WhatsAppError(503, "WhatsApp is not connected")
            return real(*a, **kw)
        svc.send_video = flaky
        post(c, to="0501234567", video_ids=[vid])
        assert wait_for(lambda: len(calls) >= 1 and queue(c)["counts"]["queued"] == 1)
        job = queue(c)["jobs"][0]
        assert job["status"] == "queued" and job["attempts"] == 0 and job["error"] is None
        backend._connected = True
        assert wait_for(lambda: queue(c)["counts"]["sent"] == 1)


def test_one_bad_job_does_not_stop_the_rest_and_failures_are_explained(tmp_path):
    with make_client(tmp_path, on_whatsapp=False)[0] as c:
        a, b = upload(c, name="a.mp4"), upload(c, name="b.mp4")
        post(c, to="0501234567", video_ids=[a, b])
        assert wait_for(lambda: queue(c)["counts"]["failed"] == 2)
        jobs = queue(c)["jobs"]
        assert all("not on WhatsApp" in j["error"] and j["unconfirmed"] is False for j in jobs)
        assert not FakeBackend.instances[0].sent


def test_a_send_that_broke_midway_is_unconfirmed_never_retried_and_the_queue_goes_on(tmp_path):
    with make_client(tmp_path)[0] as c:
        a, b = upload(c, name="a.mp4"), upload(c, name="b.mp4")
        backend = FakeBackend.instances[0]
        real = backend.send
        n = {"i": 0}

        def send(*args, **kw):
            n["i"] += 1
            if n["i"] == 1:
                raise ConnectionError("socket closed mid-upload")
            return real(*args, **kw)
        backend.send = send
        post(c, to="0501234567", video_ids=[a, b])
        assert wait_for(lambda: queue(c)["counts"]["sent"] == 1 and queue(c)["counts"]["unconfirmed"] == 1)
        bad = queue(c, status="unconfirmed")["jobs"][0]
        assert bad["unconfirmed"] is True and "may or may not have arrived" in bad["error"] and bad["attempts"] == 1
        time.sleep(0.3)
        assert n["i"] == 2                                          # the first was NOT retried by itself
        assert c.post(f"/api/v1/whatsapp/jobs/{bad['id']}/retry", headers=MASTER).json()["status"] in ("queued", "sending")
        # "sending" is fine too: a worker may pick the retried job up before the reply is read
        assert wait_for(lambda: queue(c)["counts"]["sent"] == 2)


def test_cancel_one_or_all_waiting(tmp_path):
    with make_client(tmp_path)[0] as c:
        ids = [upload(c, name=f"v{i}.mp4") for i in range(3)]
        FakeBackend.instances[0]._connected = False
        batch = post(c, to="0501234567", video_ids=ids).json()
        j = batch["jobs"]
        r = c.post(f"/api/v1/whatsapp/jobs/{j[0]['id']}/cancel", headers=MASTER)
        assert r.status_code == 200 and r.json()["status"] == "cancelled"
        assert c.post(f"/api/v1/whatsapp/jobs/{j[0]['id']}/cancel", headers=MASTER).status_code == 409
        assert c.post("/api/v1/whatsapp/jobs/999/cancel", headers=MASTER).status_code == 404
        assert c.post("/api/v1/whatsapp/queue/cancel", headers=MASTER, json={"batch_id": batch["batch_id"]}).json() == {"cancelled": 2}
        assert queue(c)["counts"]["cancelled"] == 3
        FakeBackend.instances[0]._connected = True
        time.sleep(0.3)
        assert not FakeBackend.instances[0].sent                    # cancelled means never sent


def test_retry_rules_over_the_api(tmp_path):
    with make_client(tmp_path)[0] as c:
        vid = upload(c)
        post(c, to="0501234567", video_ids=[vid])
        assert wait_for(lambda: queue(c)["counts"]["sent"] == 1)
        jid = queue(c)["jobs"][0]["id"]
        assert c.post(f"/api/v1/whatsapp/jobs/{jid}/retry", headers=MASTER).status_code == 409      # already delivered
        assert c.get(f"/api/v1/whatsapp/jobs/{jid}", headers=MASTER).json()["status"] == "sent"
        assert c.get("/api/v1/whatsapp/jobs/999", headers=MASTER).status_code == 404
        assert c.get("/api/v1/whatsapp/queue?status=bogus", headers=MASTER).status_code == 400


def test_a_video_deleted_while_waiting_fails_that_job_only(tmp_path):
    with make_client(tmp_path)[0] as c:
        a, b = upload(c, name="a.mp4"), upload(c, name="b.mp4")
        FakeBackend.instances[0]._connected = False
        post(c, to="0501234567", video_ids=[a, b])
        assert c.delete(f"/api/v1/videos/{a}", headers=MASTER).status_code == 204
        FakeBackend.instances[0]._connected = True
        assert wait_for(lambda: queue(c)["counts"]["sent"] == 1 and queue(c)["counts"]["failed"] == 1)
        failed = queue(c, status="failed")["jobs"][0]
        assert failed["upload_id"] == a and "no longer exists" in failed["error"]


def test_a_successful_send_is_recorded_in_the_catalogue(tmp_path):
    client, _, cat = make_client(tmp_path)
    with client as c:
        vid = upload(c)
        post(c, to="0501234567", video_ids=[vid])
        assert wait_for(lambda: queue(c)["counts"]["sent"] == 1)
        assert wait_for(lambda: "last_whatsapp" in (cat.get(vid) or {}))
        doc = cat.get(vid)["last_whatsapp"]
        assert doc["to"] == "…4567" and "966501234567" not in str(doc)


def test_jobs_interrupted_by_a_shutdown_are_marked_unconfirmed_at_start(tmp_path):
    q = SendQueue(tmp_path / "whatsapp" / "queue.db")
    q.enqueue("old", [item(vid="x"), item(vid="y")])
    q.claim_next()                                                  # x was being sent when the server stopped
    q.close()
    with make_client(tmp_path)[0] as c:
        counts = queue(c)["counts"]
        assert counts["unconfirmed"] == 1
        job = queue(c, status="unconfirmed")["jobs"][0]
        assert job["upload_id"] == "x" and "stopped" in job["error"]


def test_queue_routes_say_so_when_whatsapp_is_off(tmp_path):
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0)
    with TestClient(create_app(settings, Catalog(mongomock.MongoClient(tz_aware=True)["t"]["v"]))) as c:
        assert post(c, to="0501234567", video_ids=["x"]).status_code == 503
        assert c.get("/api/v1/whatsapp/queue", headers=MASTER).status_code == 503



def test_contacts_persist_and_optional_name_is_preserved(tmp_path):
    path = tmp_path / "contacts.db"
    q = SendQueue(path)
    q.save_contact("966501234567", "Amina")
    q.save_contact("966501234567", None)
    q.save_contact("966511111111", None)
    q.close()
    q = SendQueue(path)
    contacts = {c["phone_number"]: c["name"] for c in q.list_contacts()}
    assert contacts == {"966501234567": "Amina", "966511111111": None}
    q.close()


def test_delete_contact_removes_only_that_number(tmp_path):
    q = SendQueue(tmp_path / "contacts.db")
    q.save_contact("966501234567", "Amina")
    q.save_contact("966511111111", None)
    assert q.delete_contact("966501234567") is True
    assert q.delete_contact("966501234567") is False   # already gone
    assert {c["phone_number"] for c in q.list_contacts()} == {"966511111111"}
    q.close()


# --------------------------------------------------------------------------- parallel workers


def test_claim_next_skips_numbers_already_sending(tmp_path):
    q = SendQueue(tmp_path / "q.db")
    q.enqueue("b", [item(to="966501111111", vid="a"), item(to="966502222222", vid="b"),
                    item(to="966501111111", vid="c")])
    first = q.claim_next_available()
    assert first["upload_id"] == "a"
    nxt = q.claim_next_available()                       # a's number is busy: skipped without being asked
    assert nxt["upload_id"] == "b"                       # other number runs in parallel
    assert q.claim_next_available() is None              # c waits: its number is still sending
    assert q.claim_next_available(exclude_numbers={"966502222222"}) is None
    q.finish(first["id"], "sent")
    assert q.claim_next_available()["upload_id"] == "c"  # the skipped number's next job, in order


def test_retry_many_requeues_only_failed(tmp_path):
    q = SendQueue(tmp_path / "q.db")
    q.enqueue("b", [item(vid="a"), item(vid="b"), item(vid="c")])
    ids = [q.claim_next()["id"] for _ in range(3)]
    q.finish(ids[0], "failed", error="no")
    q.finish(ids[1], "unconfirmed", error="maybe")
    q.finish(ids[2], "sent")
    assert q.retry_many(("failed",)) == 1
    assert q.get(ids[0])["status"] == "queued" and q.get(ids[1])["status"] == "unconfirmed"
    assert q.retry_many(("failed", "unconfirmed")) == 1  # unconfirmed only when asked for explicitly
    assert q.get(ids[1])["status"] == "queued"


def test_parallel_workers_send_to_different_numbers_at_once(tmp_path):
    with make_client(tmp_path, workers=3, delay=0.3)[0] as c:
        ids = [upload(c, name=f"v{i}.mp4") for i in range(3)]
        start = time.time()
        r = post(c, to=["0501111111", "0502222222", "0503333333"], video_ids=ids)
        assert r.json()["queued"] == 9
        assert wait_for(lambda: queue(c)["counts"]["sent"] == 9, timeout=10)
        elapsed = time.time() - start
        backend = FakeBackend.instances[0]
        assert backend.max_active >= 2                   # at least two sends overlapped
        assert elapsed < 3.5                             # sequential (1 worker) takes ~4.4 s on this box;
                                                         # 2.0 s assumed an idle machine and flaked under load
        assert len(backend.sent) == 9


def test_sending_jobs_carry_live_progress_and_their_worker(tmp_path):
    # while a send is in flight the queue reports its real stage, byte counts and worker number;
    # the worker number stays with the job (the old positional numbering shuffled between polls)
    with make_client(tmp_path, workers=3, delay=1.0)[0] as c:
        ids = [upload(c, name=f"v{i}.mp4") for i in range(2)]
        post(c, to=["0501111111", "0502222222"], video_ids=ids)
        assert wait_for(lambda: any(j["status"] == "sending" for j in queue(c)["jobs"]))
        seen = wait_for(lambda: [j for j in queue(c)["jobs"] if j["status"] == "sending" and "progress" in j
                                 and j["progress"]["stage"] == "sending"
                                 and j["progress"]["done"] == 0 and j["progress"]["total"] == 0
                                 and j.get("worker") in (1, 2, 3)])
        assert seen
        jobs = [j for j in queue(c)["jobs"] if j["status"] == "sending"]
        assert len({j["worker"] for j in jobs}) == len(jobs)        # one worker per job, no sharing
        assert wait_for(lambda: queue(c)["counts"]["sent"] == 4, timeout=10)


def test_claim_next_available_can_take_same_number_when_allowed(tmp_path):
    q = SendQueue(tmp_path / "q.db")
    q.enqueue("b", [item(to="966501111111", vid="a"), item(to="966501111111", vid="b"),
                    item(to="966501111111", vid="c")])
    first = q.claim_next_available()
    assert first["upload_id"] == "a"
    assert q.claim_next_available() is None               # default: the number is busy
    assert q.claim_next_available(allow_same_number=True)["upload_id"] == "b"
    assert q.claim_next_available(allow_same_number=True)["upload_id"] == "c"


def test_parallel_same_number_sends_to_one_number_at_once(tmp_path):
    with make_client(tmp_path, workers=3, delay=0.2, parallel_same_number=True)[0] as c:
        ids = [upload(c, name=f"v{i}.mp4") for i in range(3)]
        post(c, to="0501234567", video_ids=ids)
        assert wait_for(lambda: queue(c)["counts"]["sent"] == 3)
        backend = FakeBackend.instances[0]
        assert backend.max_active >= 2                    # several to one number at once
        assert len(backend.sent) == 3
        assert queue(c)["parallel_same_number"] is True
        assert c.get("/api/v1/whatsapp/status", headers=MASTER).json()["parallel_same_number"] is True


def test_same_recipient_stays_serial_and_in_order_with_parallel_workers(tmp_path):
    with make_client(tmp_path, workers=3, delay=0.2)[0] as c:
        ids = [upload(c, name=f"v{i}.mp4") for i in range(3)]
        post(c, to="0501234567", video_ids=ids)
        assert wait_for(lambda: queue(c)["counts"]["sent"] == 3)
        backend = FakeBackend.instances[0]
        assert backend.max_active == 1                   # one number: never two at once
        assert [s[4] for s in backend.sent] == ["v0.mp4", "v1.mp4", "v2.mp4"]


def test_queue_reports_workers_and_pause_state(tmp_path):
    with make_client(tmp_path, workers=3)[0] as c:
        st = c.get("/api/v1/whatsapp/status", headers=MASTER).json()
        assert st["workers"] == 3 and st["parallel_same_number"] is False
        q = queue(c)
        assert q["workers"] == 3 and q["user_paused"] is False and q["parallel_same_number"] is False
        r = c.post("/api/v1/whatsapp/queue/pause", headers=MASTER, json={"paused": True})
        assert r.status_code == 200 and r.json() == {"paused": True, "workers": 3}
        assert queue(c)["user_paused"] is True


def test_pause_holds_jobs_and_resume_sends_them(tmp_path):
    with make_client(tmp_path)[0] as c:
        vid = upload(c)
        assert c.post("/api/v1/whatsapp/queue/pause", headers=MASTER, json={"paused": True}).status_code == 200
        post(c, to="0501234567", video_ids=[vid])
        time.sleep(0.5)
        assert queue(c)["counts"]["queued"] == 1 and not FakeBackend.instances[0].sent
        assert c.post("/api/v1/whatsapp/queue/pause", headers=MASTER, json={"paused": False}).json()["paused"] is False
        assert wait_for(lambda: queue(c)["counts"]["sent"] == 1)


def test_retry_failed_bulk_requeues_failed_but_not_unconfirmed(tmp_path):
    with make_client(tmp_path, on_whatsapp=False)[0] as c:
        a, b = upload(c, name="a.mp4"), upload(c, name="b.mp4")
        post(c, to="0501234567", video_ids=[a, b])
        assert wait_for(lambda: queue(c)["counts"]["failed"] == 2)
        assert c.post("/api/v1/whatsapp/queue/pause", headers=MASTER, json={"paused": True}).status_code == 200
        r = c.post("/api/v1/whatsapp/queue/retry-failed", headers=MASTER)
        assert r.status_code == 200 and r.json() == {"retried": 2}
        assert queue(c)["counts"]["queued"] == 2
        assert c.post("/api/v1/whatsapp/queue/pause", headers=MASTER, json={"paused": False}).status_code == 200
        assert wait_for(lambda: queue(c)["counts"]["failed"] == 2)   # they fail again: nothing was sent
    with make_client(tmp_path / "second")[0] as c:            # a fresh queue: the first client's jobs must not leak in
        a, b = upload(c, name="a.mp4"), upload(c, name="b.mp4")
        backend = FakeBackend.instances[0]
        real, n = backend.send, {"i": 0}

        def send(*args, **kw):
            n["i"] += 1
            if n["i"] == 1:
                raise ConnectionError("socket closed mid-upload")
            return real(*args, **kw)
        backend.send = send
        post(c, to="0501234567", video_ids=[a, b])
        assert wait_for(lambda: queue(c)["counts"]["unconfirmed"] == 1)
        r = c.post("/api/v1/whatsapp/queue/retry-failed", headers=MASTER)
        assert r.json() == {"retried": 0}                # unconfirmed is never bulk-retried
        assert queue(c)["counts"]["unconfirmed"] == 1


def test_pause_and_retry_failed_routes_need_the_master_key(tmp_path):
    with make_client(tmp_path)[0] as c:
        assert c.post("/api/v1/whatsapp/queue/pause", json={"paused": True}).status_code == 401
        assert c.post("/api/v1/whatsapp/queue/retry-failed").status_code == 401
        assert c.post("/api/v1/whatsapp/queue/pause", headers={"X-API-Key": "wrong"}, json={"paused": True}).status_code == 401
