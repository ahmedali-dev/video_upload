"""Positive WhatsApp number checks are cached for 24 hours; negatives are not.

The cache lives on WhatsAppService and is checked by send_video / send_image.
A retry bypasses it (see test_prewarm for the endpoint wiring; here the
service-level bypass and invalidation are covered).
"""
import time

from test_whatsapp import FakeBackend, make_service, video


def _logged_in(tmp_path, **kw):
    svc, _ = make_service(tmp_path, **kw)
    assert svc.login(3) is True
    return svc


def test_positive_check_is_cached_between_sends(tmp_path):
    svc = _logged_in(tmp_path)
    path = video(tmp_path)
    svc.send_video("+966501234567", path)
    svc.send_video("+966501234567", path)
    assert FakeBackend.instances[0].checked == ["966501234567"]


def test_negative_check_is_not_cached(tmp_path):
    svc = _logged_in(tmp_path, on_whatsapp=False)
    path = video(tmp_path)
    for _ in range(2):
        try:
            svc.send_video("+966501234567", path)
        except Exception as exc:  # noqa: BLE001 - the 422 is expected
            assert getattr(exc, "status", None) == 422
    assert FakeBackend.instances[0].checked == ["966501234567", "966501234567"]


def test_bypass_rechecks_the_number(tmp_path):
    svc = _logged_in(tmp_path)
    path = video(tmp_path)
    svc.send_video("+966501234567", path)
    svc.send_video("+966501234567", path, bypass_number_cache=True)
    assert FakeBackend.instances[0].checked == ["966501234567", "966501234567"]


def test_cache_expires_after_24_hours(tmp_path):
    svc = _logged_in(tmp_path)
    path = video(tmp_path)
    svc.send_video("+966501234567", path)
    svc._number_cache["966501234567"] = time.monotonic() - 25 * 3600
    svc.send_video("+966501234567", path)
    assert FakeBackend.instances[0].checked == ["966501234567", "966501234567"]


def test_invalidate_number_forces_a_recheck(tmp_path):
    svc = _logged_in(tmp_path)
    path = video(tmp_path)
    svc.send_video("+966501234567", path)
    svc.invalidate_number("966501234567")
    svc.send_video("+966501234567", path)
    assert FakeBackend.instances[0].checked == ["966501234567", "966501234567"]


def test_image_sends_share_the_cache(tmp_path):
    svc = _logged_in(tmp_path)
    path = video(tmp_path, name="frame.jpg")
    svc.send_video("+966501234567", video(tmp_path))
    svc.send_image("+966501234567", path)
    assert FakeBackend.instances[0].checked == ["966501234567"]
