"""Link mode: files over the inline limit go to WAHA as a signed download link.

With VIDEO_UPLOAD_PUBLIC_URL set the inline limit is 5 MB; without it, inline
stays available up to 35 MB and larger files are refused, as before.
"""
import httpx
import pytest

from app.config import MiB, Settings
from app.whatsapp import WahaBackend, WhatsAppService
from test_waha import FakeWaha, video


def test_waha_default_inline_limit_is_5_mb():
    fake = FakeWaha()
    http = httpx.Client(transport=httpx.MockTransport(fake), base_url="http://waha:3000")
    assert WahaBackend("http://waha:3000", "k", http=http).inline_max_bytes == 5 * MiB


def test_service_inline_limit_follows_the_public_url(tmp_path):
    with_public = Settings(data_dir=tmp_path, whatsapp_enabled=True, whatsapp_backend="waha",
                           public_url="http://host.docker.internal:8000")
    assert WhatsAppService(with_public)._default_backend().inline_max_bytes == 5 * MiB
    without = Settings(data_dir=tmp_path, whatsapp_enabled=True, whatsapp_backend="waha")
    assert WhatsAppService(without)._default_backend().inline_max_bytes == 35 * MiB


def _service_with_inline(fake, tmp_path, inline_max_bytes, **settings_kw):
    """A service whose WAHA backend uses the inline limit _default_backend would pick."""
    http = httpx.Client(transport=httpx.MockTransport(fake), base_url="http://waha:3000",
                        headers={"X-Api-Key": fake.key} if fake.key else {})
    settings = Settings(data_dir=tmp_path, api_key="x" * 32, min_free_bytes=0, whatsapp_enabled=True,
                        whatsapp_backend="waha", whatsapp_country_code="966",
                        whatsapp_login_timeout_seconds=5, **settings_kw)
    svc = WhatsAppService(settings, backend_factory=lambda: WahaBackend(
        "http://waha:3000", fake.key, "default", http=http, poll_seconds=0.02, idle_poll_seconds=0.05,
        inline_max_bytes=inline_max_bytes), out=lambda *_: None)
    assert svc.login() is True
    return svc


def test_file_over_5_mb_goes_by_link_when_a_public_url_is_set(tmp_path):
    fake = FakeWaha()
    svc = _service_with_inline(fake, tmp_path, 5 * MiB, public_url="http://host.docker.internal:8000")
    link = "http://host.docker.internal:8000/api/v1/videos/x/download?exp=1&sig=2"
    svc.send_video("+966501234567", video(tmp_path, 6 * MiB), as_document=True, link=link)
    body = fake.sent[0][1]["file"]
    assert body["url"] == link and "data" not in body


def test_file_over_5_mb_stays_inline_without_a_public_url(tmp_path):
    fake = FakeWaha()
    svc = _service_with_inline(fake, tmp_path, 35 * MiB)
    svc.send_video("+966501234567", video(tmp_path, 6 * MiB), as_document=True)
    assert "data" in fake.sent[0][1]["file"] and "url" not in fake.sent[0][1]["file"]


def test_file_over_35_mb_without_a_public_url_is_still_refused(tmp_path):
    fake = FakeWaha()
    svc = _service_with_inline(fake, tmp_path, 35 * MiB)
    with pytest.raises(Exception) as exc:  # noqa: BLE001 - WhatsAppError, status checked below
        svc.send_video("+966501234567", video(tmp_path, 36 * MiB), as_document=True)
    assert getattr(exc.value, "status", None) == 413 and not fake.sent
