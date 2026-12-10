"""Plain text messages and group listing, on both backends (WAHA over HTTP, Neonize stand-in).

POST /api/v1/whatsapp/send-text sends at once (not queued): `to` is a phone number (optional @c.us
suffix, normalized with the country code), a group id (…@g.us, dashed form allowed), or a LID
(…@lid) — groups and LIDs pass through as the chatId unchanged. GET /api/v1/whatsapp/groups lists the
groups this account is in.
"""
import mongomock
import pytest
from fastapi.testclient import TestClient

from app.catalog import Catalog
from app.main import create_app
from app.whatsapp import WhatsAppError
from test_waha import FakeWaha, make
from test_whatsapp import MASTER, FakeBackend, make_service


# --------------------------------------------------------------------------- WAHA backend, service level


def test_send_text_to_phone_goes_to_sendText_with_chat_id(tmp_path):
    fake = FakeWaha()
    svc, _ = make(fake, tmp_path)
    assert svc.login() is True
    result = svc.send_text("966501234567@c.us", "Hello, the villa is ready")
    assert result == {"message_id": "true_966501234567@c.us_TXT", "to": "966501234567@c.us"}
    assert fake.texts == [{"session": "default", "chatId": "966501234567@c.us", "text": "Hello, the villa is ready"}]
    assert ("GET", "/api/contacts/check-exists") in fake.calls      # the number was checked, like a video send
    svc.stop()


def test_send_text_message_id_falls_back_to_the_plain_id(tmp_path):
    fake = FakeWaha(send_body={"id": "only-plain"})
    svc, _ = make(fake, tmp_path)
    svc.login()
    assert svc.send_text("966501234567@c.us", "hi")["message_id"] == "only-plain"
    svc.stop()


def test_send_text_to_group_passes_the_id_through_without_a_number_check(tmp_path):
    fake = FakeWaha()
    svc, _ = make(fake, tmp_path)
    svc.login()
    gid = "120363098765432-1234567890@g.us"
    result = svc.send_text(gid, "New listing in the group")
    assert result["to"] == gid and fake.texts[0]["chatId"] == gid
    assert ("GET", "/api/contacts/check-exists") not in fake.calls
    svc.stop()


def test_send_text_to_lid_passes_through(tmp_path):
    fake = FakeWaha()
    svc, _ = make(fake, tmp_path)
    svc.login()
    lid = "123456789012345@lid"
    assert svc.send_text(lid, "hi")["to"] == lid
    assert fake.texts[0]["chatId"] == lid and ("GET", "/api/contacts/check-exists") not in fake.calls
    svc.stop()


def test_send_text_empty_or_too_long_is_400(tmp_path):
    svc, _ = make(FakeWaha(), tmp_path)
    svc.login()
    for text in ("", "   ", "x" * 20001):
        with pytest.raises(WhatsAppError) as exc:
            svc.send_text("966501234567@c.us", text)
        assert exc.value.status == 400
    svc.stop()


def test_send_text_to_number_not_on_whatsapp_sends_nothing(tmp_path):
    fake = FakeWaha(exists=False)
    svc, _ = make(fake, tmp_path)
    svc.login()
    with pytest.raises(WhatsAppError) as exc:
        svc.send_text("966501234567@c.us", "hi")
    assert exc.value.status == 422 and not fake.texts
    svc.stop()


def test_waha_text_failure_is_502(tmp_path):
    fake = FakeWaha(send_status=500)
    svc, _ = make(fake, tmp_path)
    svc.login()
    with pytest.raises(WhatsAppError) as exc:
        svc.send_text("966501234567@c.us", "hi")
    assert exc.value.status == 502
    svc.stop()


def test_send_text_and_groups_while_disconnected_are_503(tmp_path):
    svc, _ = make(FakeWaha(statuses=("SCAN_QR_CODE",)), tmp_path)
    for call in (lambda: svc.send_text("966501234567@c.us", "hi"), svc.list_groups):
        with pytest.raises(WhatsAppError) as exc:
            call()
        assert exc.value.status == 503
    svc.stop()


def test_groups_list_maps_name_and_subject(tmp_path):
    fake = FakeWaha()
    svc, _ = make(fake, tmp_path)
    svc.login()
    assert svc.list_groups() == [
        {"id": "120363012345678@g.us", "name": "Villa buyers"},
        {"id": "120363098765432-1234567890@g.us", "name": "Office 41"},
    ]
    svc.stop()


def test_groups_list_accepts_the_wrapped_form(tmp_path):
    fake = FakeWaha(groups_wrapped=True)
    svc, _ = make(fake, tmp_path)
    svc.login()
    assert len(svc.list_groups()) == 2
    svc.stop()


# --------------------------------------------------------------------------- Neonize backend (FakeBackend stand-in)


def test_neonize_backend_sends_text_and_lists_groups(tmp_path):
    svc, _ = make_service(tmp_path)
    assert svc.login(3) is True
    assert svc.send_text("966501234567@c.us", "hello") == {"message_id": "MSGT1", "to": "966501234567@c.us"}
    backend = FakeBackend.instances[0]
    assert backend.texts == [("966501234567@c.us", "hello")]
    assert svc.list_groups() == [{"id": "120363012345678@g.us", "name": "Villa buyers"}]
    svc.stop()


# --------------------------------------------------------------------------- HTTP API


@pytest.fixture
def api(tmp_path):
    fake = FakeWaha()
    svc, _ = make(fake, tmp_path)
    assert svc.login() is True
    with TestClient(create_app(svc.settings, Catalog(mongomock.MongoClient(tz_aware=True)["t"]["videos"]), whatsapp=svc)) as c:
        c.fake, c.svc = fake, svc
        yield c
    svc.stop()


def test_endpoint_sends_text_to_a_phone(api):
    r = api.post("/api/v1/whatsapp/send-text", headers=MASTER, json={"to": "0501234567@c.us", "text": "The price is on request"})
    assert r.status_code == 200, r.text
    assert r.json() == {"message_id": "true_966501234567@c.us_TXT", "to": "…4567"}
    assert api.fake.texts[0]["chatId"] == "966501234567@c.us"       # national number normalized, @c.us stripped


def test_endpoint_sends_text_to_a_group_and_a_lid(api):
    for to in ("120363098765432-1234567890@g.us", "123456789012345@lid"):
        r = api.post("/api/v1/whatsapp/send-text", headers=MASTER, json={"to": to, "text": "hi"})
        assert r.status_code == 200, r.text
        assert r.json()["to"] == to
    assert [t["chatId"] for t in api.fake.texts] == ["120363098765432-1234567890@g.us", "123456789012345@lid"]


def test_endpoint_rejects_bad_number_and_empty_text(api):
    for body in ({"to": "not-a-number", "text": "hi"}, {"to": "966501234567", "text": ""},
                 {"to": "966501234567", "text": "   "}, {"to": "", "text": "hi"}):
        r = api.post("/api/v1/whatsapp/send-text", headers=MASTER, json=body)
        assert r.status_code == 400, (body, r.text)
    assert not api.fake.texts


def test_endpoint_rejects_text_over_20000_chars(api):
    r = api.post("/api/v1/whatsapp/send-text", headers=MASTER, json={"to": "966501234567", "text": "x" * 20001})
    assert r.status_code == 422
    assert not api.fake.texts


def test_endpoint_lists_groups(api):
    r = api.get("/api/v1/whatsapp/groups", headers=MASTER)
    assert r.status_code == 200, r.text
    assert r.json() == {"groups": [{"id": "120363012345678@g.us", "name": "Villa buyers"},
                                   {"id": "120363098765432-1234567890@g.us", "name": "Office 41"}]}


def test_endpoints_need_a_key(api):
    assert api.post("/api/v1/whatsapp/send-text", json={"to": "966501234567", "text": "hi"}).status_code == 401
    assert api.get("/api/v1/whatsapp/groups").status_code == 401
