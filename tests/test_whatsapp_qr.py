"""WhatsApp QR setup: GET /api/v1/whatsapp/qr, POST /api/v1/whatsapp/connect, POST /api/v1/whatsapp/logout,
and the /whatsapp page. No WhatsApp account or network needed."""
import io
import time

import mongomock
import pytest
import segno
from fastapi.testclient import TestClient

from app.catalog import Catalog
from app.config import Settings
from app.main import create_app
from app.whatsapp import WahaBackend, WhatsAppService
from test_whatsapp import MASTER, FakeBackend, make_service

QR_PNG = None  # built lazily: a real QR image for a fake WAHA to serve


def qr_png() -> bytes:
    global QR_PNG
    if QR_PNG is None:
        buf = io.BytesIO()
        segno.make_qr(b"1@fake-waha-qr,1234567890").save(buf, kind="png", scale=8, border=2)
        QR_PNG = buf.getvalue()
    return QR_PNG


class StubResponse:
    def __init__(self, status_code=200, content=b"", headers=None, payload=None):
        self.status_code, self.content, self.headers, self._payload = status_code, content, headers or {}, payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class StubHttp:
    """Pretends to be WAHA: serves the QR image, accepts a logout."""

    def __init__(self, qr: bytes = None):
        self.qr, self.posts = qr, []

    def get(self, url, **kw):
        if url.endswith("/auth/qr"):
            if self.qr is None:
                return StubResponse(404, b"not found")
            return StubResponse(200, self.qr, {"content-type": "image/png"})
        return StubResponse(404, b"not found")

    def post(self, url, **kw):
        self.posts.append(url)
        return StubResponse(200, b"{}", {"content-type": "application/json"}, {})


class StubWahaBackend(WahaBackend):
    """A WAHA backend whose watcher never runs: login waits, nothing connects."""

    def __init__(self, http):
        super().__init__("http://127.0.0.1:3999", http=http)

    def start(self, h):  # noqa: ARG002 - the watcher is stubbed out
        pass


def _service(tmp_path, script, timeout=1):
    svc, lines = make_service(tmp_path, script)
    svc.settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, whatsapp_enabled=True,
                            whatsapp_country_code="966", whatsapp_login_timeout_seconds=timeout)
    return svc, lines


def _client(tmp_path, svc):
    cat = Catalog(mongomock.MongoClient(tz_aware=True)["t"]["videos"])
    return TestClient(create_app(svc.settings, cat, whatsapp=svc))


# --------------------------------------------------------------------------- WAHA QR image


def test_waha_qr_image_returns_the_png():
    backend = WahaBackend("http://127.0.0.1:3999", http=StubHttp(qr_png()))
    assert backend.qr_image() == qr_png()


def test_waha_qr_image_is_none_when_there_is_no_qr():
    assert WahaBackend("http://127.0.0.1:3999", http=StubHttp()).qr_image() is None


def test_waha_qr_image_ignores_a_non_image_reply():
    class BadHttp(StubHttp):
        def get(self, url, **kw):
            return StubResponse(200, b'{"value": "x"}', {"content-type": "application/json"})

    assert WahaBackend("http://127.0.0.1:3999", http=BadHttp()).qr_image() is None


def test_waha_qr_image_survives_an_unreachable_waha():
    class DownHttp(StubHttp):
        def get(self, url, **kw):
            import httpx
            raise httpx.ConnectError("down", request=None)

    assert WahaBackend("http://127.0.0.1:3999", http=DownHttp()).qr_image() is None


# --------------------------------------------------------------------------- Neonize QR (last QR seen, drawn with segno)


def test_service_draws_the_last_qr_it_saw(tmp_path):
    svc, _ = _service(tmp_path, lambda h, b: (h.on_qr(b"neonize-qr-data"), time.sleep(0.05), h.on_connected()))
    assert svc.login(3) is True
    image = svc.qr_image()
    assert image is not None and image[:8] == b"\x89PNG\r\n\x1a\n" and len(image) > 100


def test_service_qr_is_none_when_no_qr_was_seen(tmp_path):
    svc, _ = _service(tmp_path, lambda h, b: h.on_exit("boom"))
    assert svc.login(1) is False
    assert svc.qr_image() is None


def test_service_prefers_the_last_qr_over_wahas_png(tmp_path):
    # The watcher already saw a fresh code: draw it at once instead of
    # waiting on WAHA's PNG endpoint (which can take 10 s to answer).
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, whatsapp_enabled=True,
                        whatsapp_country_code="966", whatsapp_login_timeout_seconds=5)
    svc = WhatsAppService(settings, backend_factory=lambda: StubWahaBackend(StubHttp(qr_png())), out=lambda *a: None)
    svc._last_qr = b"2@fresh-code-from-watcher"
    assert svc.qr_image() == WhatsAppService._draw_qr(b"2@fresh-code-from-watcher")
    assert svc.qr_image() != qr_png()


def test_service_falls_back_to_wahas_png_when_no_qr_seen(tmp_path):
    settings = Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, whatsapp_enabled=True,
                        whatsapp_country_code="966", whatsapp_login_timeout_seconds=5)
    svc = WhatsAppService(settings, backend_factory=lambda: StubWahaBackend(StubHttp(qr_png())), out=lambda *a: None)
    assert svc.login(1) is False                    # stub backend never connects; no code seen
    assert svc._last_qr is None
    assert svc.qr_image() == qr_png()


def test_failed_session_stops_showing_its_qr(tmp_path):
    svc, _ = _service(tmp_path, lambda h, b: None)
    h = svc._handlers(None)
    h.on_qr(b"2@QRDATA1")
    assert svc.qr_image() is not None
    h.on_failure("The WAHA session is FAILED")
    assert svc._last_qr is None and svc.qr_image() is None


def test_new_attempt_clears_the_previous_qr(tmp_path):
    import time as _time
    svc, _ = _service(tmp_path, lambda h, b: None)
    svc._last_qr = b"2@old-code"
    assert svc._attempt(_time.monotonic() + 0.2, None) == "timeout"
    assert svc._last_qr is None


# --------------------------------------------------------------------------- HTTP endpoints


def test_qr_endpoint_serves_the_waiting_qr(tmp_path):
    svc, _ = _service(tmp_path, lambda h, b: h.on_qr(b"waiting-for-scan"))
    with _client(tmp_path, svc) as c:  # lifespan login waits 1 s, then gives up; the QR stays
        r = c.get("/api/v1/whatsapp/qr", headers=MASTER)
        assert r.status_code == 200 and r.headers["content-type"] == "image/png"
        assert r.content[:8] == b"\x89PNG\r\n\x1a\n"
        assert c.get("/api/v1/whatsapp/qr").status_code == 401  # master key only


def test_qr_endpoint_is_409_when_connected(tmp_path):
    svc, _ = _service(tmp_path, lambda h, b: (h.on_qr(b"x"), setattr(b, "_connected", True), h.on_connected()))
    with _client(tmp_path, svc) as c:
        r = c.get("/api/v1/whatsapp/qr", headers=MASTER)
        assert r.status_code == 409 and "already connected" in r.json()["detail"]


def test_qr_endpoint_is_404_when_no_scan_is_waiting(tmp_path):
    svc, _ = _service(tmp_path, lambda h, b: h.on_exit("boom"))
    with _client(tmp_path, svc) as c:
        r = c.get("/api/v1/whatsapp/qr", headers=MASTER)
        assert r.status_code == 404


def test_qr_endpoint_with_waha_backend(tmp_path):
    svc = WhatsAppService(Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, whatsapp_enabled=True,
                                   whatsapp_login_timeout_seconds=1),
                          backend_factory=lambda: StubWahaBackend(StubHttp(qr_png())), out=lambda *_: None)
    with _client(tmp_path, svc) as c:
        r = c.get("/api/v1/whatsapp/qr", headers=MASTER)
        assert r.status_code == 200 and r.content == qr_png()


def test_qr_connect_and_logout_endpoints(tmp_path):
    state = {"n": 0}

    def script(h, b):
        state["n"] += 1
        if state["n"] == 1:
            h.on_exit("not yet")  # the start-up login fails, so connect has something to do
        else:
            time.sleep(0.1)
            b._connected = True
            h.on_connected()

    svc, _ = _service(tmp_path, script, timeout=1)
    with _client(tmp_path, svc) as c:
        assert c.get("/api/v1/whatsapp/status", headers=MASTER).json()["connected"] is False
        r = c.post("/api/v1/whatsapp/connect", headers=MASTER)
        assert r.status_code == 202 and r.json()["status"] == "connecting"
        assert c.post("/api/v1/whatsapp/connect", headers=MASTER).json()["status"] == "connecting"  # no second login
        for _ in range(50):
            if c.get("/api/v1/whatsapp/status", headers=MASTER).json()["connected"]:
                break
            time.sleep(0.1)
        assert c.get("/api/v1/whatsapp/status", headers=MASTER).json()["connected"] is True
        assert c.post("/api/v1/whatsapp/connect", headers=MASTER).status_code == 409
        assert c.post("/api/v1/whatsapp/connect").status_code == 401


def test_logout_endpoint_unlinks(tmp_path):
    svc = WhatsAppService(Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0, whatsapp_enabled=True,
                                   whatsapp_login_timeout_seconds=1),
                          backend_factory=lambda: StubWahaBackend(StubHttp(qr_png())), out=lambda *_: None)
    with _client(tmp_path, svc) as c:
        r = c.post("/api/v1/whatsapp/logout", headers=MASTER)
        assert r.status_code == 200 and r.json()["state"] == "logged_out"
        assert c.post("/api/v1/whatsapp/logout").status_code == 401


def test_qr_endpoints_are_503_without_whatsapp(tmp_path):
    with TestClient(create_app(Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0,
                                       whatsapp_enabled=False))) as c:
        assert c.get("/api/v1/whatsapp/qr", headers=MASTER).status_code == 503
        assert c.post("/api/v1/whatsapp/connect", headers=MASTER).status_code == 503
        assert c.post("/api/v1/whatsapp/logout", headers=MASTER).status_code == 503


def test_whatsapp_setup_page_serves(tmp_path):
    with TestClient(create_app(Settings(data_dir=tmp_path, api_key="secret", min_free_bytes=0,
                                       whatsapp_enabled=False))) as c:
        r = c.get("/whatsapp")
        # v45: the SPA shell serves the setup page route.
        assert r.status_code == 200 and '<div id="root"></div>' in r.text
        assert "content-security-policy" in r.headers
