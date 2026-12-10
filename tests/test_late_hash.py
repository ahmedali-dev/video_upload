"""Hash-while-receiving, and sending sha256 at /complete instead of at create."""
import hashlib
import os

import pytest
from fastapi.testclient import TestClient

from app import main, storage, validation
from app.config import Settings
from app.main import create_app
from main_server_example import create_backend_app

MASTER = {"X-API-Key": "secret"}


def fake_mp4(size: int) -> bytes:
    head = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
    return head + os.urandom(size - len(head))


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def settings(tmp_path):
    return Settings(
        data_dir=tmp_path, api_key="secret", max_upload_bytes=50 * 1024 * 1024,
        min_free_bytes=0, write_buffer_bytes=64 * 1024, cleanup_interval_seconds=3600,
    )


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as c:
        yield c


def create(client, data, declare=True, name="clip.mp4"):
    body = {"filename": name, "size": len(data)}
    if declare:
        body["sha256"] = sha(data)
    r = client.post("/api/v1/uploads", headers=MASTER, json=body)
    assert r.status_code == 201, r.text
    info = r.json()
    return info["upload_id"], {"X-Upload-Token": info["upload_token"]}


def patch(client, uid, tok, offset, data):
    return client.patch(f"/api/v1/uploads/{uid}", headers={**tok, "Upload-Offset": str(offset)}, content=data)


@pytest.fixture
def spy(monkeypatch):
    """Records how far the running hash had got when /complete asked for the result."""
    calls = []
    real = validation.finish_hash

    def wrapper(path, state, size, read_bytes):
        calls.append({"hashed": state.hashed if state else None, "size": size})
        return real(path, state, size, read_bytes)

    monkeypatch.setattr(validation, "finish_hash", wrapper)
    return calls


# ------------------------------------------------------------------ sha256 sent late


def test_declared_at_complete_instead_of_at_create(client, settings):
    data = fake_mp4(700_000)
    uid, tok = create(client, data, declare=False)
    assert patch(client, uid, tok, 0, data).status_code == 200
    r = client.post(f"/api/v1/uploads/{uid}/complete", headers=tok, json={"sha256": sha(data).upper()})
    assert r.status_code == 200 and r.json()["status"] == "complete"
    assert r.json()["sha256"] == sha(data)  # the hash the server computed and verified
    assert (settings.final_dir / r.json()["stored_as"]).read_bytes() == data
    assert storage.load_registry_entry(settings, uid).sha256 == sha(data)


def test_old_clients_still_work(client, settings):
    """Declared at create, /complete called with no body at all."""
    data = fake_mp4(300_000)
    uid, tok = create(client, data, declare=True)
    patch(client, uid, tok, 0, data)
    assert client.post(f"/api/v1/uploads/{uid}/complete", headers=tok).status_code == 200
    data2 = fake_mp4(300_000)
    uid2, tok2 = create(client, data2, declare=True)
    patch(client, uid2, tok2, 0, data2)
    assert client.post(f"/api/v1/uploads/{uid2}/complete", headers=tok2, json={"sha256": sha(data2)}).status_code == 200


def test_missing_hash_everywhere_is_422_and_nothing_is_deleted(client, settings):
    data = fake_mp4(200_000)
    uid, tok = create(client, data, declare=False)
    patch(client, uid, tok, 0, data)
    r = client.post(f"/api/v1/uploads/{uid}/complete", headers=tok)
    assert r.status_code == 422 and "sha256 is required" in r.json()["detail"]
    assert storage.part_path(settings, uid).exists()  # the bytes are kept...
    assert client.post(f"/api/v1/uploads/{uid}/complete", headers=tok, json={"sha256": sha(data)}).status_code == 200  # ...so retrying works


def test_two_different_declarations_are_rejected_without_deleting(client, settings):
    data = fake_mp4(200_000)
    uid, tok = create(client, data, declare=True)
    patch(client, uid, tok, 0, data)
    r = client.post(f"/api/v1/uploads/{uid}/complete", headers=tok, json={"sha256": "a" * 64})
    assert r.status_code == 422 and "differs" in r.json()["detail"]
    assert storage.part_path(settings, uid).exists()
    assert client.post(f"/api/v1/uploads/{uid}/complete", headers=tok).status_code == 200


@pytest.mark.parametrize("bad", ["short", "z" * 64, "a" * 63, 123])
def test_malformed_hash_in_complete_body_is_422(client, bad):
    data = fake_mp4(100_000)
    uid, tok = create(client, data, declare=False)
    patch(client, uid, tok, 0, data)
    assert client.post(f"/api/v1/uploads/{uid}/complete", headers=tok, json={"sha256": bad}).status_code == 422


def test_wrong_late_hash_is_detected_and_the_upload_discarded(client, settings):
    data = fake_mp4(200_000)
    uid, tok = create(client, data, declare=False)
    patch(client, uid, tok, 0, data)
    r = client.post(f"/api/v1/uploads/{uid}/complete", headers=tok, json={"sha256": "0" * 64})
    assert r.status_code == 422 and "SHA-256 mismatch" in r.json()["detail"]
    assert list(settings.final_dir.iterdir()) == [] and list(settings.registry_dir.iterdir()) == []
    assert storage.load_record(settings, uid) is None


def test_one_flipped_byte_in_the_middle_is_caught(client):
    data = fake_mp4(600_000)
    corrupt = bytearray(data)
    corrupt[300_000] ^= 0xFF
    uid, tok = create(client, data, declare=True)  # declares the hash of the GOOD file
    patch(client, uid, tok, 0, bytes(corrupt))
    assert client.post(f"/api/v1/uploads/{uid}/complete", headers=tok).status_code == 422


# ------------------------------------------------------------------ the hash is built while receiving


def test_complete_does_not_re_read_a_sequentially_uploaded_file(client, spy):
    data = fake_mp4(1_000_000)
    uid, tok = create(client, data, declare=True)
    for i in range(0, len(data), 250_000):  # four separate requests
        assert patch(client, uid, tok, i, data[i:i + 250_000]).status_code == 200
    assert client.post(f"/api/v1/uploads/{uid}/complete", headers=tok).status_code == 200
    assert spy == [{"hashed": len(data), "size": len(data)}]  # nothing left to read from disk


def test_interleaved_uploads_keep_separate_running_hashes(client):
    a, b = fake_mp4(400_000), fake_mp4(400_000)
    ua, ta = create(client, a)
    ub, tb = create(client, b)
    for i in range(0, 400_000, 100_000):
        patch(client, ua, ta, i, a[i:i + 100_000])
        patch(client, ub, tb, i, b[i:i + 100_000])
    assert client.post(f"/api/v1/uploads/{ua}/complete", headers=ta).status_code == 200
    assert client.post(f"/api/v1/uploads/{ub}/complete", headers=tb).status_code == 200


def test_running_hashes_are_released(client):
    data = fake_mp4(100_000)
    uid, tok = create(client, data)
    patch(client, uid, tok, 0, data[:50_000])
    assert uid in client.app.state.hashers
    patch(client, uid, tok, 50_000, data[50_000:])
    client.post(f"/api/v1/uploads/{uid}/complete", headers=tok)
    assert uid not in client.app.state.hashers
    other = fake_mp4(100_000)
    uid2, tok2 = create(client, other)
    patch(client, uid2, tok2, 0, other[:10_000])
    client.delete(f"/api/v1/uploads/{uid2}", headers=tok2)
    assert uid2 not in client.app.state.hashers


# ------------------------------------------------------------------ fallbacks: the file is always the authority


def test_server_restart_mid_upload_still_verifies_correctly(settings, spy):
    data = fake_mp4(900_000)
    with TestClient(create_app(settings)) as first:
        uid, tok = create(first, data, declare=True)
        assert patch(first, uid, tok, 0, data[:400_000]).status_code == 200
    with TestClient(create_app(settings)) as restarted:  # the running hash is gone
        assert patch(restarted, uid, tok, 400_000, data[400_000:]).status_code == 200
        r = restarted.post(f"/api/v1/uploads/{uid}/complete", headers=tok)
        assert r.status_code == 200
        assert (settings.final_dir / r.json()["stored_as"]).read_bytes() == data
    assert spy[0]["hashed"] == 0  # caught up from the file, which is why it still verified


def test_a_restart_cannot_hide_corruption(settings):
    data = fake_mp4(500_000)
    corrupt = bytearray(data)
    corrupt[100_000] ^= 1
    with TestClient(create_app(settings)) as first:
        uid, tok = create(first, data, declare=True)
        patch(first, uid, tok, 0, bytes(corrupt[:250_000]))
    with TestClient(create_app(settings)) as restarted:
        patch(restarted, uid, tok, 250_000, data[250_000:])
        assert restarted.post(f"/api/v1/uploads/{uid}/complete", headers=tok).status_code == 422


def test_a_failed_write_leaves_the_hash_behind_not_ahead(settings, monkeypatch, spy):
    """A write that lands on disk but then raises must not corrupt the verification."""
    data = fake_mp4(600_000)
    real = main._write_and_hash
    calls = {"n": 0}

    def flaky(f, block, pos, state):
        calls["n"] += 1
        if calls["n"] == 2:
            f.write(block)                # the bytes reach the file ...
            raise OSError("disk hiccup")  # ... but the running hash never sees them
        return real(f, block, pos, state)

    monkeypatch.setattr(main, "_write_and_hash", flaky)
    with TestClient(create_app(settings), raise_server_exceptions=False) as c:
        uid, tok = create(c, data, declare=True)
        assert patch(c, uid, tok, 0, data[:300_000]).status_code == 200
        assert patch(c, uid, tok, 300_000, data[300_000:450_000]).status_code == 500
        offset = c.get(f"/api/v1/uploads/{uid}", headers=tok).json()["offset"]
        assert offset == 450_000  # the file is the authority on how much arrived
        assert patch(c, uid, tok, offset, data[offset:]).status_code == 200
        r = c.post(f"/api/v1/uploads/{uid}/complete", headers=tok)
        assert r.status_code == 200
        assert (settings.final_dir / r.json()["stored_as"]).read_bytes() == data
    assert spy[0]["hashed"] == 300_000  # it fell behind at the failure, and the gap was read back


def test_chunk_size_suggestion_is_16_mib(client):
    data = fake_mp4(50_000)
    r = client.post("/api/v1/uploads", headers=MASTER, json={"filename": "a.mp4", "size": len(data)})
    assert r.json()["chunk_size"] == 16 * 1024 * 1024


# ------------------------------------------------------------------ via the main server


def test_main_server_can_start_an_upload_without_a_hash(settings):
    with TestClient(create_app(settings)) as upload_server:
        backend = TestClient(create_backend_app(
            upload_server_url="http://testserver", public_upload_url="http://upload.lan:8000",
            api_key="secret", http_client=upload_server))
        data = fake_mp4(250_000)
        r = backend.post("/api/videos/uploads", json={"filename": "فيديو.mp4", "size": len(data)})
        assert r.status_code == 201
        s = r.json()
        tok = {"X-Upload-Token": s["upload_token"]}
        assert patch(upload_server, s["upload_id"], tok, 0, data).status_code == 200
        done = upload_server.post(f"/api/v1/uploads/{s['upload_id']}/complete", headers=tok, json={"sha256": sha(data)})
        assert done.status_code == 200
        assert backend.post(f"/api/videos/uploads/{s['upload_id']}/confirm").json()["status"] == "complete"


# ------------------------------------------------------------------ unit tests for the two invariants


def test_a_hasher_ahead_of_the_file_is_discarded_not_trusted(tmp_path):
    path = tmp_path / "f.part"
    data = os.urandom(1000)
    path.write_bytes(data)
    state = validation.HashState()
    state.hasher.update(b"bytes that are not in this file")
    state.hashed = 1500  # claims to have seen more than the file holds
    assert validation.finish_hash(path, state, 1000, 64) == sha(data)


def test_a_short_file_is_an_error_not_a_wrong_hash(tmp_path):
    path = tmp_path / "f.part"
    path.write_bytes(b"x" * 100)
    with pytest.raises(validation.ValidationError):
        validation.finish_hash(path, None, 200, 64)


def test_the_hash_only_advances_after_the_write_succeeded():
    class BrokenFile:
        def write(self, data):
            raise OSError("disk full")

    state = validation.HashState()
    with pytest.raises(OSError):
        main._write_and_hash(BrokenFile(), b"payload", 0, state)
    assert state.hashed == 0 and state.hasher.hexdigest() == hashlib.sha256().hexdigest()


def test_the_hash_is_not_fed_when_out_of_step():
    class Sink:
        def write(self, data):
            return len(data)

    state = validation.HashState()
    main._write_and_hash(Sink(), b"abc", 0, state)  # in step: counted
    main._write_and_hash(Sink(), b"zzz", 99, state)  # out of step: written but not hashed
    assert state.hashed == 3 and state.hasher.hexdigest() == sha(b"abc")
