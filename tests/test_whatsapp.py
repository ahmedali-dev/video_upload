"""WhatsApp sending and terminal login, tested with a fake backend (no WhatsApp account or network needed)."""
import hashlib
import os
import threading
import time

import mongomock
import pytest
from fastapi.testclient import TestClient

from app.catalog import Catalog
from app.config import MiB, Settings
from app.main import create_app
from app.whatsapp import WhatsAppError, WhatsAppService, mask, normalize_phone

MASTER = {"X-API-Key": "secret"}


# --------------------------------------------------------------------------- phone numbers


@pytest.mark.parametrize("raw, cc, expected", [
    ("+966 50 123 4567", None, "966501234567"),
    ("00966501234567", None, "966501234567"),
    ("(966) 50-123-4567", None, "966501234567"),
    ("+٩٦٦٥٠١٢٣٤٥٦٧", None, "966501234567"),           # Arabic-Indic digits
    ("0501234567", "966", "966501234567"),              # national number + configured country code
    ("0501234567", "+966", "966501234567"),
    ("  +14155550123 ", None, "14155550123"),
])
def test_normalize_phone_accepts(raw, cc, expected):
    assert normalize_phone(raw, cc) == expected


@pytest.mark.parametrize("raw, cc", [
    ("", None), ("abc", None), ("+12", None), ("0501234567", None),   # no country code known
    ("+966 50 12x 4567", None), ("+" + "1" * 16, None), ("+0966501234567", None), ("966501234567; rm -rf /", None),
    ("٠٥٠١٢٣٤٥٦٧", None),
])
def test_normalize_phone_rejects(raw, cc):
    with pytest.raises(ValueError):
        normalize_phone(raw, cc)


def test_mask_hides_all_but_the_last_digits():
    assert mask("966501234567") == "…4567" and "50123" not in mask("966501234567")


# --------------------------------------------------------------------------- fake backend


class FakeBackend:
    """Behaves like NeonizeBackend. `script(handlers, backend)` plays what WhatsApp would do."""

    instances = []

    def __init__(self, script=None, *, on_whatsapp=True, fail_send=False, fail_check=False, delay=0.0):
        self.script, self.on_whatsapp, self.fail_send, self.fail_check, self.delay = script, on_whatsapp, fail_send, fail_check, delay
        self.sent, self.checked, self.stopped, self.paired_with = [], [], False, []
        self.texts = []                         # (chat_id, text) pairs sent as plain text
        self.groups = [{"id": "120363012345678@g.us", "name": "Villa buyers"}]
        self._connected = False
        self.active = self.max_active = 0
        self._active_lock = threading.Lock()          # concurrent sends count overlapping work, not races
        FakeBackend.instances.append(self)

    def start(self, h):
        self.h = h
        if self.script:
            threading.Thread(target=self.script, args=(h, self), daemon=True).start()

    def stop(self):
        self.stopped = True

    @property
    def connected(self):
        return self._connected

    def account(self):
        return "966500000000"

    def pair_phone(self, phone):
        self.paired_with.append(phone)
        return "ABCD-1234"

    def is_on_whatsapp(self, phone):
        self.checked.append(phone)
        if self.fail_check:
            raise ConnectionError("lookup failed")
        return self.on_whatsapp

    def send(self, phone, path, caption, kind, filename):
        with self._active_lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        time.sleep(self.delay)
        with self._active_lock:
            self.active -= 1
        if self.fail_send:
            raise ConnectionError("socket closed mid-upload")
        with self._active_lock:
            self.sent.append((phone, str(path), caption, kind, filename))
        return f"MSG{len(self.sent)}"

    def send_text(self, chat_id, text):
        """Behaves like NeonizeBackend.send_text: records the chat id and text, returns a message id."""
        if self.fail_send:
            raise ConnectionError("socket closed mid-send")
        self.texts.append((chat_id, text))
        return f"MSGT{len(self.texts)}"

    def list_groups(self):
        """Behaves like NeonizeBackend.list_groups."""
        return list(self.groups)

    def logout(self):
        pass


def scan_then_connect(h, b):
    h.on_qr(b"2@QRDATA1")
    time.sleep(0.1)
    h.on_paired("966500000000")
    b._connected = True
    h.on_connected()


def already_logged_in(h, b):
    b._connected = True
    h.on_connected()


def make_service(tmp_path, script=already_logged_in, **backend_kw):
    FakeBackend.instances = []
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, whatsapp_enabled=True,
                        whatsapp_country_code="966", whatsapp_login_timeout_seconds=5)
    lines = []
    svc = WhatsAppService(settings, backend_factory=lambda: FakeBackend(script, **backend_kw), out=lines.append)
    return svc, lines


# --------------------------------------------------------------------------- login in the terminal


def test_saved_session_connects_without_a_qr(tmp_path):
    svc, lines = make_service(tmp_path)
    assert svc.login(3) is True and svc.state == "connected" and svc.connected
    assert not any("Scan" in str(l) for l in lines) and any("connected as +966500000000" in str(l) for l in lines)


def test_qr_is_shown_and_login_waits_for_the_scan(tmp_path):
    svc, lines = make_service(tmp_path, scan_then_connect)
    assert svc.login(3) is True
    text = "\n".join(map(str, lines))
    assert "Scan this QR code" in text and "Linked devices" in text and "paired with +966500000000" in text


def test_qr_is_not_printed_when_terminal_qr_is_off(tmp_path):
    # The server passes terminal_qr=False: no QR art in the log, just a pointer
    # to the setup page — but the code is still stored, so the page can show it.
    svc, lines = make_service(tmp_path, scan_then_connect)
    assert svc.login(3, terminal_qr=False) is True
    text = "\n".join(map(str, lines))
    assert "Scan this QR code" not in text and "setup page" in text
    assert svc.qr_image() is not None


def test_expired_qr_is_replaced_by_a_new_one(tmp_path):
    state = {"n": 0}

    def script(h, b):
        state["n"] += 1
        if state["n"] == 1:
            h.on_qr(b"first")
            time.sleep(0.2)
            h.on_exit(None)                              # the QR channel closed without a scan
        else:
            scan_then_connect(h, b)

    svc, lines = make_service(tmp_path, script)
    assert svc.login(5) is True
    assert len(FakeBackend.instances) == 2 and FakeBackend.instances[0].stopped and not FakeBackend.instances[1].stopped
    assert any("expired" in str(l) for l in lines)


def test_unscanned_qr_times_out_cleanly(tmp_path):
    svc, lines = make_service(tmp_path, lambda h, b: h.on_qr(b"x"))
    assert svc.login(0.6) is False
    assert svc.state == "error" and "not scanned" in svc.error and FakeBackend.instances[-1].stopped
    assert not svc.connected


def test_network_failure_is_reported_and_not_retried_forever(tmp_path):
    svc, _ = make_service(tmp_path, lambda h, b: h.on_exit("failed to dial whatsapp web websocket"))
    assert svc.login(5) is False
    assert "failed to dial" in svc.error and len(FakeBackend.instances) == 1


def test_missing_neonize_is_a_clear_error(tmp_path):
    settings = Settings(data_dir=tmp_path, min_free_bytes=0)

    def factory():
        raise WhatsAppError(503, "Neonize is not installed or this Python is too old")

    svc = WhatsAppService(settings, backend_factory=factory, out=lambda *_: None)
    assert svc.login(1) is False and "Neonize" in svc.error and svc.state == "error"


def test_backend_error_names_the_python_version_and_cause(tmp_path, monkeypatch):
    import builtins, sys
    from app.whatsapp import NeonizeBackend
    real_import = builtins.__import__

    def no_neonize(name, *a, **k):
        if name.startswith("neonize"):
            raise ImportError("No module named 'neonize'")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_neonize)
    monkeypatch.setattr("app.whatsapp._python_version", lambda: (3, 13))
    with pytest.raises(WhatsAppError) as e:
        NeonizeBackend(tmp_path / "s.db")
    assert "pip install -r requirements-whatsapp.txt" in e.value.message and "No module named" in e.value.message
    monkeypatch.setattr("app.whatsapp._python_version", lambda: (3, 9))
    with pytest.raises(WhatsAppError) as e:
        NeonizeBackend(tmp_path / "s.db")
    assert "Python 3.9" in e.value.message and "newer Python" in e.value.message


def test_pairing_code_replaces_the_qr(tmp_path):
    svc, lines = make_service(tmp_path, lambda h, b: (h.on_qr(b"x"), time.sleep(0.2), setattr(b, "_connected", True), h.on_connected()))
    assert svc.login(3, pair_phone="0500000000") is True
    b = FakeBackend.instances[0]
    assert b.paired_with == ["966500000000"]
    text = "\n".join(map(str, lines))
    assert "ABCD-1234" in text and "Scan this QR" not in text


def test_logged_out_from_the_phone_is_noticed(tmp_path):
    svc, lines = make_service(tmp_path)
    svc.login(3)
    FakeBackend.instances[0].h.on_logged_out("401")
    assert svc.state == "logged_out" and not svc.connected and any("unlinked" in str(l) for l in lines)


# --------------------------------------------------------------------------- sending


def video(tmp_path, size=1000, name="villa.mp4"):
    path = tmp_path / name
    path.write_bytes(os.urandom(size))
    return path


def test_small_video_is_sent_as_a_playable_video(tmp_path):
    svc, _ = make_service(tmp_path)
    svc.login(3)
    r = svc.send_video("050 123 4567", video(tmp_path), "Hello")
    timings = r.pop("timings")
    assert set(timings) == {"check", "convert", "send"}
    assert r == {"message_id": "MSG1", "to": "966501234567", "sent_as": "video", "size": 1000, "converted": "unchecked", "note": None}
    b = FakeBackend.instances[0]
    assert b.checked == ["966501234567"] and b.sent[0][0] == "966501234567" and b.sent[0][2:] == ("Hello", "video", "villa.mp4")


def test_large_video_falls_back_to_a_document_when_it_cannot_be_resized_and_over_the_cap_is_refused(tmp_path):
    svc, _ = make_service(tmp_path)
    svc.settings = Settings(**{**svc.settings.__dict__, "whatsapp_video_max_bytes": 500, "whatsapp_max_bytes": 5000})
    svc.login(3)
    # these are fake files (not real videos), so there is no duration to resize from: both auto and forced video
    # fall back to a document. A real video over the cap is resized and sent as a video (see test_whatsapp_convert).
    assert svc.send_video("+966501234567", video(tmp_path, 1000))["sent_as"] == "document"
    assert svc.send_video("+966501234567", video(tmp_path, 1000), as_document=False)["sent_as"] == "document"
    assert svc.send_video("+966501234567", video(tmp_path, 100), as_document=True)["sent_as"] == "document"
    with pytest.raises(WhatsAppError) as e:
        svc.send_video("+966501234567", video(tmp_path, 6000))
    assert e.value.status == 413 and "Download" in e.value.message
    assert len(FakeBackend.instances[0].sent) == 3                       # the oversized one never reached WhatsApp


def test_bad_number_not_on_whatsapp_and_not_connected(tmp_path):
    svc, _ = make_service(tmp_path, on_whatsapp=False)
    with pytest.raises(WhatsAppError) as e:                              # not logged in yet
        svc.send_video("+966501234567", video(tmp_path))
    assert e.value.status == 503
    svc.login(3)
    with pytest.raises(WhatsAppError) as e:
        svc.send_video("12", video(tmp_path))
    assert e.value.status == 400
    with pytest.raises(WhatsAppError) as e:
        svc.send_video("+966501234567", video(tmp_path))
    assert e.value.status == 422 and "Nothing was sent" in e.value.message and not FakeBackend.instances[0].sent
    with pytest.raises(WhatsAppError) as e:
        svc.send_video("+966501234567", tmp_path / "missing.mp4")
    assert e.value.status == 404


def test_failed_send_is_ambiguous_and_never_retried(tmp_path):
    svc, _ = make_service(tmp_path, fail_send=True)
    svc.login(3)
    with pytest.raises(WhatsAppError) as e:
        svc.send_video("+966501234567", video(tmp_path))
    assert e.value.status == 502 and e.value.ambiguous and "may or may not have arrived" in e.value.message
    assert FakeBackend.instances[0].active == 0 and len(FakeBackend.instances[0].checked) == 1


def test_failed_number_lookup_sends_nothing(tmp_path):
    svc, _ = make_service(tmp_path, fail_check=True)
    svc.login(3)
    with pytest.raises(WhatsAppError) as e:
        svc.send_video("+966501234567", video(tmp_path))
    assert e.value.status == 502 and not e.value.ambiguous and not FakeBackend.instances[0].sent


def test_sends_run_one_at_a_time(tmp_path):
    svc, _ = make_service(tmp_path, delay=0.15)
    svc.login(3)
    path = video(tmp_path)
    threads = [threading.Thread(target=svc.send_video, args=("+966501234567", path)) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    b = FakeBackend.instances[0]
    assert len(b.sent) == 4 and b.max_active == 1                        # each holds the whole file in memory


# --------------------------------------------------------------------------- HTTP API


@pytest.fixture
def api(tmp_path):
    svc, lines = make_service(tmp_path)
    cat = Catalog(mongomock.MongoClient(tz_aware=True)["t"]["videos"])
    with TestClient(create_app(svc.settings, cat, whatsapp=svc)) as c:
        c.svc, c.lines, c.cat = svc, lines, cat
        yield c


def upload(client, data=None, name="villa.mp4"):
    data = data or (b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + os.urandom(100_000))
    info = client.post("/api/v1/uploads", headers=MASTER, json={"filename": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}).json()
    tok = {"X-Upload-Token": info["upload_token"]}
    client.patch(f"/api/v1/uploads/{info['upload_id']}", headers={**tok, "Upload-Offset": "0"}, content=data)
    assert client.post(f"/api/v1/uploads/{info['upload_id']}/complete", headers=tok).status_code == 200
    return info["upload_id"]


def test_app_logs_in_to_whatsapp_before_it_serves(api):
    assert api.svc.state == "connected" and any("connected" in str(l) for l in api.lines)
    h = api.get("/health", headers=MASTER).json()
    assert h["whatsapp"] == "connected"
    s = api.get("/api/v1/whatsapp/status", headers=MASTER).json()
    assert s["connected"] is True and s["account"] == "…0000" and s["max_bytes"] == 2000 * MiB and s["video_max_bytes"] == 180 * MiB


def test_send_route_success_masks_the_number_and_is_recorded(api):
    uid = upload(api)
    r = api.post(f"/api/v1/videos/{uid}/whatsapp", headers=MASTER, json={"to": "050 123 4567", "caption": "Villa tour"})
    assert r.status_code == 200
    body = r.json()
    timings = body.pop("timings")
    assert set(timings) == {"check", "convert", "send"}
    assert body == {"upload_id": uid, "message_id": "MSG1", "to": "…4567", "sent_as": "video", "size": body["size"],
                    "converted": "unchecked", "note": None}
    sent = FakeBackend.instances[0].sent[0]
    assert sent[0] == "966501234567" and sent[2] == "Villa tour" and sent[4] == "villa.mp4"
    doc = api.cat.get(uid)["last_whatsapp"]
    assert doc["to"] == "…4567" and doc["message_id"] == "MSG1" and "966501234567" not in str(doc)


def test_contacts_api_save_list_and_delete(api):
    r = api.post("/api/v1/whatsapp/contacts", headers=MASTER, json={"phone": "+966501234567", "name": "Amina"})
    assert r.status_code == 200 and r.json() == {"phone": "966501234567", "name": "Amina"}
    r = api.post("/api/v1/whatsapp/contacts", headers=MASTER, json={"phone": "966501234567", "name": "Amina Alotaibi"})
    assert r.status_code == 200 and r.json()["name"] == "Amina Alotaibi"   # rename keeps the same row
    api.post("/api/v1/whatsapp/contacts", headers=MASTER, json={"phone": "+966511111111", "name": None})
    got = api.get("/api/v1/whatsapp/contacts", headers=MASTER).json()["contacts"]
    assert got == [{"phone": "966511111111", "name": None}, {"phone": "966501234567", "name": "Amina Alotaibi"}]   # ordered by name, nameless first
    r = api.delete("/api/v1/whatsapp/contacts/966501234567", headers=MASTER)
    assert r.status_code == 200 and r.json() == {"deleted": True, "phone": "966501234567"}
    r = api.delete("/api/v1/whatsapp/contacts/966501234567", headers=MASTER)
    assert r.status_code == 200 and r.json() == {"deleted": False, "phone": "966501234567"}
    assert api.get("/api/v1/whatsapp/contacts", headers=MASTER).json()["contacts"] == [{"phone": "966511111111", "name": None}]
    assert api.delete("/api/v1/whatsapp/contacts/not-a-number", headers=MASTER).status_code == 400


@pytest.mark.parametrize("body, status", [
    ({"to": "abcdef"}, 400), ({"to": "abc"}, 400), ({"to": ""}, 422), ({"caption": "x"}, 422), ({"to": "+966501234567", "caption": "x" * 1025}, 422),
    ({"to": "+966501234567", "as_document": "maybe"}, 422),
])
def test_send_route_validates_input(api, body, status):
    uid = upload(api)
    assert api.post(f"/api/v1/videos/{uid}/whatsapp", headers=MASTER, json=body).status_code == status
    assert not FakeBackend.instances[0].sent


def test_send_route_security_and_unknown_video(api):
    uid = upload(api)
    body = {"to": "+966501234567"}
    assert api.post(f"/api/v1/videos/{uid}/whatsapp", json=body).status_code == 401
    assert api.post(f"/api/v1/videos/{uid}/whatsapp", headers={"X-API-Key": "wrong"}, json=body).status_code == 401
    assert api.get("/api/v1/whatsapp/status").status_code == 401
    for bad in ("0" * 32, "..%2Fx", "nope"):
        assert api.post(f"/api/v1/videos/{bad}/whatsapp", headers=MASTER, json=body).status_code == 404
    assert not FakeBackend.instances[0].sent


def test_send_route_reports_each_failure_with_its_status(api):
    uid = upload(api)
    body = {"to": "+966501234567"}
    b = FakeBackend.instances[0]
    b.on_whatsapp = False
    r = api.post(f"/api/v1/videos/{uid}/whatsapp", headers=MASTER, json=body)
    assert r.status_code == 422 and "not on WhatsApp" in r.json()["detail"]
    b.on_whatsapp, b.fail_send = True, True
    r = api.post(f"/api/v1/videos/{uid}/whatsapp", headers=MASTER, json=body)
    assert r.status_code == 502 and "check WhatsApp" in r.json()["detail"]
    assert api.cat.get(uid).get("last_whatsapp") is None                 # nothing recorded for a failed send
    b.fail_send = False
    api.svc.settings = Settings(**{**api.svc.settings.__dict__, "whatsapp_max_bytes": 10})
    assert api.post(f"/api/v1/videos/{uid}/whatsapp", headers=MASTER, json=body).status_code == 413
    assert api.get(f"/api/v1/videos/{uid}/download", headers=MASTER).status_code == 200   # download stays available


def test_whatsapp_disabled_gives_a_clear_503(tmp_path):
    with TestClient(create_app(Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0))) as c:
        uid = upload(c)
        r = c.post(f"/api/v1/videos/{uid}/whatsapp", headers=MASTER, json={"to": "+966501234567"})
        assert r.status_code == 503 and "VIDEO_UPLOAD_WHATSAPP" in r.json()["detail"]
        assert c.get("/health", headers=MASTER).json()["whatsapp"] == "disabled"
        assert c.get("/api/v1/whatsapp/status", headers=MASTER).json() == {"enabled": False, "state": "disabled", "connected": False}


# --------------------------------------------------------------------------- start-up order and failure policy


def test_login_finishes_before_the_first_request_is_served(tmp_path):
    order = []
    svc, _ = make_service(tmp_path)
    real_login = svc.login
    svc.login = lambda *a, **k: (order.append("login"), real_login(*a, **k))[1]
    with TestClient(create_app(svc.settings, whatsapp=svc)) as c:
        order.append("first request")
        c.get("/health")
    assert order == ["login", "first request"]


def test_failed_login_still_starts_the_app_by_default(tmp_path):
    svc, _ = make_service(tmp_path, lambda h, b: h.on_exit("failed to dial"))
    with TestClient(create_app(svc.settings, whatsapp=svc)) as c:
        # The login now runs in the background: the app serves at once, and
        # the failed login shows up a moment later.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if c.get("/health", headers=MASTER).json()["whatsapp"] == "error":
                break
            time.sleep(0.1)
        assert c.get("/health", headers=MASTER).json()["whatsapp"] == "error"
        uid = upload(c)
        r = c.post(f"/api/v1/videos/{uid}/whatsapp", headers=MASTER, json={"to": "+966501234567"})
        assert r.status_code == 503 and "not connected" in r.json()["detail"]
        assert c.get(f"/api/v1/videos/{uid}/download", headers=MASTER).status_code == 200


def test_required_whatsapp_stops_the_app_when_login_fails(tmp_path):
    svc, _ = make_service(tmp_path, lambda h, b: h.on_exit("failed to dial"))
    svc.settings = Settings(**{**svc.settings.__dict__, "whatsapp_required": True})
    with pytest.raises(RuntimeError, match="WHATSAPP_REQUIRED"):
        with TestClient(create_app(svc.settings, whatsapp=svc)):
            pass


def test_connection_is_closed_at_shutdown(tmp_path):
    svc, _ = make_service(tmp_path)
    with TestClient(create_app(svc.settings, whatsapp=svc)):
        pass
    assert FakeBackend.instances[0].stopped and svc.state == "stopped"
