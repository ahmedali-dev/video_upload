"""WAHA backend, tested against a scripted fake WAHA server (httpx.MockTransport): no Docker or WhatsApp needed."""
import base64
import json
import os
import time

import httpx
import pytest

from app.config import MiB, Settings, load_settings
from app.whatsapp import WahaBackend, WhatsAppError, WhatsAppService


class FakeWaha:
    """Plays the parts of the WAHA API this server uses."""

    def __init__(self, statuses=("WORKING",), key="k", exists=True, send_status=201, me="966500000000@c.us", send_body=None,
                 groups=None, groups_wrapped=False):
        self.statuses, self.key, self.exists, self.send_status, self.me = list(statuses), key, exists, send_status, me
        self.send_body = send_body
        # Groups: one named with "name", one with "subject" (some engines), one dashed id.
        self.groups = groups if groups is not None else [
            {"id": "120363012345678@g.us", "name": "Villa buyers"},
            {"id": "120363098765432-1234567890@g.us", "subject": "Office 41"},
        ]
        self.groups_wrapped = groups_wrapped
        self.calls, self.sent, self.created, self.paired, self.texts = [], [], [], [], []
        self.qr_n = 0
        self.session_exists = True

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        self.calls.append((req.method, path))
        if self.key and req.headers.get("x-api-key") != self.key:
            return httpx.Response(401, json={"message": "Unauthorized"})
        if req.method == "GET" and path == "/api/sessions/default":
            if not self.session_exists:
                return httpx.Response(404, json={"message": "not found"})
            st = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
            body = {"name": "default", "status": st}
            if st == "WORKING":
                body["me"] = {"id": self.me, "pushName": "x"}
            return httpx.Response(200, json=body)
        if req.method == "POST" and path == "/api/sessions/default/start":
            return httpx.Response(404, json={}) if not self.session_exists else httpx.Response(201, json={})
        if req.method == "POST" and path == "/api/sessions":
            self.created.append(json.loads(req.content))
            self.session_exists = True
            return httpx.Response(201, json={})
        if path == "/api/default/auth/qr":
            self.qr_n += 1
            return httpx.Response(200, json={"value": f"2@QR{self.qr_n}"})
        if path == "/api/default/auth/request-code":
            self.paired.append(json.loads(req.content)["phoneNumber"])
            return httpx.Response(201, json={"code": "ABCD-1234"})
        if path == "/api/contacts/check-exists":
            self.last_check = dict(req.url.params)
            return httpx.Response(200, json={"numberExists": self.exists})
        if path in ("/api/sendVideo", "/api/sendFile", "/api/sendImage"):
            body = json.loads(req.read())
            self.sent.append((path, body))
            if self.send_status >= 400:
                return httpx.Response(self.send_status, json=self.send_body if self.send_body is not None else {"message": "boom"})
            return httpx.Response(self.send_status, json={"id": {"_serialized": "true_966@c.us_ABC"}})
        if req.method == "POST" and path == "/api/sendText":
            body = json.loads(req.read())
            self.texts.append(body)
            if self.send_status >= 400:
                return httpx.Response(self.send_status, json=self.send_body if self.send_body is not None else {"message": "boom"})
            if self.send_body is not None:
                return httpx.Response(self.send_status, json=self.send_body)
            return httpx.Response(self.send_status, json={"key": {"id": f"true_{body['chatId']}_TXT"}, "id": "plain-id"})
        if req.method == "GET" and path == "/api/default/groups":
            payload = {"groups": self.groups} if self.groups_wrapped else self.groups
            return httpx.Response(200, json=payload)
        return httpx.Response(404)


def make(fake, tmp_path, inline_max_bytes=None, **settings_kw):
    http = httpx.Client(transport=httpx.MockTransport(fake), base_url="http://waha:3000", headers={"X-Api-Key": fake.key} if fake.key else {})
    lines = []
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, whatsapp_enabled=True, whatsapp_backend="waha",
                        whatsapp_country_code="966", whatsapp_login_timeout_seconds=5, **settings_kw)
    svc = WhatsAppService(settings, backend_factory=lambda: WahaBackend("http://waha:3000", fake.key, "default", http=http,
                                                                        poll_seconds=0.02, idle_poll_seconds=0.05,
                                                                        **({"inline_max_bytes": inline_max_bytes}
                                                                           if inline_max_bytes is not None else {})),
                          out=lines.append)
    return svc, lines


def video(tmp_path, size=1000, name="movie.mp4"):
    p = tmp_path / name
    p.write_bytes(os.urandom(size))
    return p


def test_already_linked_session_connects_with_no_qr(tmp_path):
    fake = FakeWaha()
    svc, lines = make(fake, tmp_path)
    assert svc.login() is True
    assert svc.status()["connected"] and svc.status()["backend"] == "waha"
    assert svc.status()["account"].endswith("0000") and "966500000000" not in json.dumps(svc.status())
    assert not any("Scan this QR" in l for l in lines)
    svc.stop()


def test_qr_from_waha_is_shown_then_connects(tmp_path):
    fake = FakeWaha(statuses=("STARTING", "SCAN_QR_CODE", "SCAN_QR_CODE", "WORKING"))
    svc, lines = make(fake, tmp_path)
    assert svc.login() is True
    assert any("Scan this QR" in l for l in lines) and fake.qr_n >= 1
    svc.stop()


def test_missing_session_is_created_and_started(tmp_path):
    fake = FakeWaha()
    fake.session_exists = False
    svc, _ = make(fake, tmp_path)
    assert svc.login() is True
    assert fake.created == [{"name": "default", "start": True}]
    svc.stop()


def test_unreachable_waha_says_so_and_does_not_hang(tmp_path):
    def down(req):
        raise httpx.ConnectError("refused")
    http = httpx.Client(transport=httpx.MockTransport(down), base_url="http://waha:3000")
    settings = Settings(data_dir=tmp_path, min_free_bytes=0, whatsapp_enabled=True, whatsapp_backend="waha", whatsapp_login_timeout_seconds=5)
    lines = []
    svc = WhatsAppService(settings, backend_factory=lambda: WahaBackend("http://waha:3000", None, "default", http=http, poll_seconds=0.02), out=lines.append)
    assert svc.login() is False
    assert "Cannot reach WAHA" in svc.error and "Docker" in svc.error
    assert not any("expired" in l for l in lines)


def test_wrong_api_key_is_named(tmp_path):
    fake = FakeWaha(key="right")
    http = httpx.Client(transport=httpx.MockTransport(fake), base_url="http://waha:3000", headers={"X-Api-Key": "wrong"})
    settings = Settings(data_dir=tmp_path, min_free_bytes=0, whatsapp_enabled=True, whatsapp_backend="waha", whatsapp_login_timeout_seconds=5)
    svc = WhatsAppService(settings, backend_factory=lambda: WahaBackend("http://waha:3000", "wrong", "default", http=http, poll_seconds=0.02), out=lambda *_: None)
    assert svc.login() is False and "API key" in svc.error


def test_failed_session_is_reported_not_treated_as_expired_qr(tmp_path):
    fake = FakeWaha(statuses=("SCAN_QR_CODE", "FAILED"))
    svc, lines = make(fake, tmp_path)
    assert svc.login() is False
    assert "FAILED" in svc.error and not any("expired" in l for l in lines)


# --------------------------------------------------------------------------- background session monitor


def _wait_for(fn, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if fn():
            return True
        time.sleep(0.2)
    return False


def test_monitor_notices_a_connect_after_login_ends(tmp_path):
    # The phone scans a code after the login attempt already gave up: the
    # app used to never learn it was connected and kept showing the dead QR.
    fake = FakeWaha(statuses=("SCAN_QR_CODE",) * 200)
    svc, _ = make(fake, tmp_path)
    svc.start_monitor()  # the server does this at start-up
    assert svc.login(1, terminal_qr=False) is False
    assert svc._last_qr is not None
    fake.statuses = ["WORKING"]
    assert _wait_for(lambda: svc.status()["connected"])
    assert svc.status()["state"] == "connected" and svc.status()["account"].endswith("0000")
    assert svc.qr_image() is None  # the dead code is gone
    svc.stop()


def test_monitor_picks_up_a_qr_that_appears_on_its_own(tmp_path):
    # WAHA restarts and the session goes to SCAN_QR_CODE by itself: no
    # Connect press needed for the page to show the code.
    fake = FakeWaha(statuses=("STARTING",) * 200)
    svc, _ = make(fake, tmp_path)
    svc.start_monitor()
    assert svc.login(1, terminal_qr=False) is False
    assert svc.qr_image() is None
    fake.statuses = ["SCAN_QR_CODE"]
    assert _wait_for(lambda: svc.qr_image() is not None)
    assert svc.status()["state"] == "waiting_for_scan"
    svc.stop()


def test_monitor_reports_a_failed_session(tmp_path):
    fake = FakeWaha(statuses=("SCAN_QR_CODE",) * 200)
    svc, _ = make(fake, tmp_path)
    svc.start_monitor()
    assert svc.login(1, terminal_qr=False) is False
    fake.statuses = ["FAILED"]
    assert _wait_for(lambda: svc.error is not None and "FAILED" in svc.error)
    assert svc.qr_image() is None
    svc.stop()


def test_pairing_code_goes_through_waha(tmp_path):
    fake = FakeWaha(statuses=("SCAN_QR_CODE", "SCAN_QR_CODE", "WORKING"))
    svc, lines = make(fake, tmp_path)
    assert svc.login(pair_phone="0500000001") is True
    assert fake.paired == ["966500000001"] and any("ABCD-1234" in l for l in lines)
    svc.stop()


def test_video_is_sent_inline_as_base64_with_the_key(tmp_path):
    fake = FakeWaha()
    svc, _ = make(fake, tmp_path)
    svc.login()
    p = video(tmp_path, 1000)
    result = svc.send_video("+966 50 123 4567", p, "hello مرحبا", "movie.mp4")
    path, body = fake.sent[0]
    assert path == "/api/sendVideo" and result["sent_as"] == "video"
    assert body["chatId"] == "966501234567@c.us" and body["session"] == "default" and body["caption"] == "hello مرحبا"
    assert body["file"]["mimetype"] == "video/mp4" and body["file"]["filename"] == "movie.mp4"
    assert base64.b64decode(body["file"]["data"]) == p.read_bytes()
    assert result["message_id"] == "true_966@c.us_ABC"
    assert fake.last_check == {"phone": "966501234567", "session": "default"}
    svc.stop()


@pytest.mark.parametrize("size", [0, 1, 2, 3, 4, 3 * MiB - 1, 3 * MiB, 3 * MiB + 1, 7 * MiB + 5])
def test_streamed_body_is_valid_json_for_any_file_size(tmp_path, size):
    fake = FakeWaha()
    svc, _ = make(fake, tmp_path, inline_max_bytes=35 * MiB)   # the inline path, whatever the default limit is
    svc.login()
    p = video(tmp_path, size)
    svc.send_video("966501234567", p, None, "movie.mp4")
    assert base64.b64decode(fake.sent[0][1]["file"]["data"]) == p.read_bytes()
    svc.stop()


def test_large_video_goes_as_a_file(tmp_path):
    fake = FakeWaha()
    svc, _ = make(fake, tmp_path, whatsapp_video_max_bytes=500)
    svc.login()
    r = svc.send_video("966501234567", video(tmp_path, 1000), None, "movie.mp4")
    assert fake.sent[0][0] == "/api/sendFile" and r["sent_as"] == "document" and "asNote" not in fake.sent[0][1]
    svc.stop()


def test_number_not_on_whatsapp_sends_nothing(tmp_path):
    fake = FakeWaha(exists=False)
    svc, _ = make(fake, tmp_path)
    svc.login()
    with pytest.raises(WhatsAppError) as e:
        svc.send_video("966501234567", video(tmp_path), None)
    assert e.value.status == 422 and not fake.sent
    svc.stop()


def test_waha_refusal_is_clear_and_not_ambiguous(tmp_path):
    fake = FakeWaha(send_status=422)
    svc, _ = make(fake, tmp_path)
    svc.login()
    with pytest.raises(WhatsAppError) as e:
        svc.send_video("966501234567", video(tmp_path), None)
    assert e.value.status == 502 and not e.value.ambiguous and "boom" in e.value.message and "Nothing was sent" in e.value.message
    svc.stop()


def test_waha_file_not_found_is_ambiguous(tmp_path):
    """A WAHA 404 FILE_NOT_FOUND has been seen on a send that did arrive, so it must
    not be reported as 'nothing was sent' — a retry would send it twice."""
    fake = FakeWaha(send_status=404, send_body={"code": 404, "key": "FILE_NOT_FOUND",
                                                "message": "File not found",
                                                "details": "File not found or no longer available"})
    svc, _ = make(fake, tmp_path)
    svc.login()
    with pytest.raises(WhatsAppError) as e:
        svc.send_video("966501234567", video(tmp_path), None)
    assert e.value.status == 502 and e.value.ambiguous and "may or may not have arrived" in e.value.message
    svc.stop()


def test_waha_server_error_is_ambiguous_and_not_retried(tmp_path):
    fake = FakeWaha(send_status=500)
    svc, _ = make(fake, tmp_path)
    svc.login()
    with pytest.raises(WhatsAppError) as e:
        svc.send_video("966501234567", video(tmp_path), None)
    assert e.value.status == 502 and e.value.ambiguous and len(fake.sent) == 1
    svc.stop()


def test_waha_dropping_after_connect_marks_not_connected(tmp_path):
    fake = FakeWaha(statuses=("WORKING", "WORKING", "STOPPED"))
    svc, _ = make(fake, tmp_path)
    assert svc.login() is True
    import time
    for _ in range(100):
        if not svc.connected:
            break
        time.sleep(0.05)
    assert not svc.connected
    with pytest.raises(WhatsAppError) as e:
        svc.send_video("966501234567", video(tmp_path), None)
    assert e.value.status == 503
    svc.stop()


def test_logout_calls_waha(tmp_path):
    fake = FakeWaha()
    seen = []
    base = fake.__call__
    def spy(req):
        if req.url.path.endswith("/logout"):
            seen.append(req.url.path)
            return httpx.Response(201, json={})
        return base(req)
    http = httpx.Client(transport=httpx.MockTransport(spy), base_url="http://waha:3000", headers={"X-Api-Key": "k"})
    b = WahaBackend("http://waha:3000", "k", http=http)
    b.logout()
    assert seen == ["/api/sessions/default/logout"]


def test_flag_values_accept_any_nonzero_number(monkeypatch):
    for k in list(os.environ):
        if k.startswith("VIDEO_UPLOAD_"):
            monkeypatch.delenv(k)
    assert load_settings().whatsapp_parallel_same_number is False
    for value, expected in [("1", True), ("2", True), ("10", True), ("true", True), ("yes", True), ("on", True),
                            ("0", False), ("false", False), ("no", False), ("off", False), ("maybe", False)]:
        monkeypatch.setenv("VIDEO_UPLOAD_WHATSAPP_PARALLEL_SAME_NUMBER", value)
        assert load_settings().whatsapp_parallel_same_number is expected, value


def test_settings_choose_the_backend(monkeypatch, tmp_path):
    for k in list(os.environ):
        if k.startswith("VIDEO_UPLOAD_"):
            monkeypatch.delenv(k)
    assert load_settings().whatsapp_backend == "neonize"
    monkeypatch.setenv("VIDEO_UPLOAD_WAHA_URL", "http://127.0.0.1:3001")
    monkeypatch.setenv("VIDEO_UPLOAD_WAHA_API_KEY", "abc")
    s = load_settings()
    assert (s.whatsapp_backend, s.waha_url, s.waha_api_key, s.waha_session) == ("waha", "http://127.0.0.1:3001", "abc", "default")
    monkeypatch.setenv("VIDEO_UPLOAD_WHATSAPP_BACKEND", "neonize")
    assert load_settings().whatsapp_backend == "neonize"
    svc = WhatsAppService(Settings(data_dir=tmp_path, whatsapp_backend="waha", waha_url="http://127.0.0.1:3001"))
    assert isinstance(svc._default_backend(), WahaBackend)


def test_big_video_is_sent_as_a_link_WAHA_downloads(tmp_path):
    fake = FakeWaha()
    http = httpx.Client(transport=httpx.MockTransport(fake), base_url="http://waha:3000", headers={"X-Api-Key": "k"})
    b = WahaBackend("http://waha:3000", "k", http=http, inline_max_bytes=500)
    b.send("966501234567", video(tmp_path, 1000), "hi", "document", "movie.mp4", link="http://host.docker.internal:8000/api/v1/videos/x/download?exp=1&sig=2")
    path, body = fake.sent[0]
    assert path == "/api/sendFile" and body["file"]["url"].startswith("http://host.docker.internal:8000/") and "data" not in body["file"]
    b.send("966501234567", video(tmp_path, 100), "hi", "video", "movie.mp4", link="http://x/y")      # small, but a link was supplied: by link too
    assert fake.sent[1][1]["file"]["url"] == "http://x/y" and "data" not in fake.sent[1][1]["file"]


def test_big_video_without_a_public_url_is_refused_clearly(tmp_path):
    fake = FakeWaha()
    http = httpx.Client(transport=httpx.MockTransport(fake), base_url="http://waha:3000", headers={"X-Api-Key": "k"})
    b = WahaBackend("http://waha:3000", "k", http=http, inline_max_bytes=500)
    with pytest.raises(WhatsAppError) as e:
        b.send("966501234567", video(tmp_path, 1000), None, "video", "movie.mp4")
    assert e.value.status == 413 and "VIDEO_UPLOAD_PUBLIC_URL" in e.value.message and not fake.sent


def test_route_gives_waha_a_signed_link_from_the_public_url(tmp_path):
    import mongomock
    from fastapi.testclient import TestClient
    from app.catalog import Catalog
    from app.main import create_app
    from test_whatsapp import upload, MASTER
    fake = FakeWaha()
    http = httpx.Client(transport=httpx.MockTransport(fake), base_url="http://waha:3000", headers={"X-Api-Key": "k"})
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, whatsapp_enabled=True, whatsapp_backend="waha",
                        whatsapp_login_timeout_seconds=5, whatsapp_country_code="966", public_url="http://host.docker.internal:8000")
    svc = WhatsAppService(settings, backend_factory=lambda: WahaBackend("http://waha:3000", "k", http=http, poll_seconds=0.02,
                                                                        inline_max_bytes=1000), out=lambda *_: None)
    with TestClient(create_app(settings, Catalog(mongomock.MongoClient(tz_aware=True)["t"]["videos"]), whatsapp=svc)) as c:
        uid = upload(c)
        r = c.post(f"/api/v1/videos/{uid}/whatsapp", headers=MASTER, json={"to": "0501234567"})
        assert r.status_code == 200, r.text
        url = fake.sent[0][1]["file"]["url"]
        assert url.startswith(f"http://host.docker.internal:8000/api/v1/videos/{uid}/download?exp=")
        # the link really downloads the video, with no API key
        pathq = url.split("8000", 1)[1]
        assert c.get(pathq).status_code == 200 and c.get(f"/api/v1/videos/{uid}/download").status_code == 401


def test_progress_reports_upload_bytes_in_order(tmp_path):
    fake = FakeWaha()
    svc, _ = make(fake, tmp_path, inline_max_bytes=35 * MiB)   # the inline path, whatever the default limit is
    svc.login()
    p = video(tmp_path, 7 * 1024 * 1024)
    seen = []
    svc.send_video("966501234567", p, None, "a.mp4", progress=lambda stage, done, total: seen.append((stage, done, total)))
    stages = [s for s, _, _ in seen]
    assert stages[0] == "checking" and "uploading" in stages and stages[-1] == "done"
    up = [d for s, d, t in seen if s == "uploading"]
    assert up == sorted(up) and up[-1] == p.stat().st_size and all(t == p.stat().st_size for s, _, t in seen if s == "uploading")
    svc.stop()


def test_progress_for_a_link_send_has_no_byte_count(tmp_path):
    fake = FakeWaha()
    svc, _ = make(fake, tmp_path)
    svc.login()
    svc._backend.inline_max_bytes = 100
    seen = []
    svc.send_video("966501234567", video(tmp_path, 1000), None, "a.mp4", link="http://x/d?s=1",
                   progress=lambda stage, done, total: seen.append((stage, done, total)))
    assert ("fetching", 0, 0) in seen and fake.sent[0][1]["file"]["url"].startswith("http://x/d")
    svc.stop()


def test_a_failing_progress_callback_does_not_break_the_send(tmp_path):
    fake = FakeWaha()
    svc, _ = make(fake, tmp_path)
    svc.login()

    def boom(*a):
        raise RuntimeError("ui bug")
    assert svc.send_video("966501234567", video(tmp_path), None, "a.mp4", progress=boom)["message_id"]
    svc.stop()


def test_default_limits_send_over_180_mb_as_document(tmp_path):
    fake = FakeWaha()
    svc, _ = make(fake, tmp_path, whatsapp_convert=False)
    assert svc.settings.whatsapp_video_max_bytes == 180 * MiB and svc.settings.whatsapp_max_bytes == 2000 * MiB
    svc.login()
    for mb, want in ((179, "video"), (181, "document")):
        p = tmp_path / f"big{mb}.mp4"
        with open(p, "wb") as f:
            f.truncate(mb * MiB)                                    # sparse: no disk used
        assert svc.send_video("966501234567", p, None, link="http://h:8000/d?s=1")["sent_as"] == want
    assert [path for path, _ in fake.sent] == ["/api/sendVideo", "/api/sendFile"]
    svc.stop()


def test_status_lists_the_sending_rules_without_secrets(tmp_path):
    svc, _ = make(FakeWaha(), tmp_path, public_url="http://host.docker.internal:8000", whatsapp_queue_delay_seconds=7)
    st = svc.status()
    assert st["convert"] is True and st["queue_delay_seconds"] == 7 and st["public_url"] is True and st["batch_max"] >= 1
    assert "host.docker" not in json.dumps(st) and "secret" not in json.dumps(st)
