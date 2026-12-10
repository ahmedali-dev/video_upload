"""Resumable large-video upload API for a local network.

Two kinds of credential (when VIDEO_UPLOAD_API_KEY is set):

    X-API-Key: <master key>   held by your main server only; may do everything
    X-Upload-Token: <token>   given to one end-user client for ONE upload; works
                              on /api/v1/uploads/{id}... for that id and nothing else

Protocol (the API lives under /api/v1 since v40; /health is open;
/api/v1/docs is off unless VIDEO_UPLOAD_DISABLE_DOCS=0):

    POST   /api/v1/uploads                 declare filename, size (sha256 optional here) -> upload_id
    GET    /api/v1/uploads/{id}            how many bytes does the server have?
    PATCH  /api/v1/uploads/{id}            append raw bytes at Upload-Offset
    POST   /api/v1/uploads/{id}/complete   verify size + hash + format, move into place
                                    (body {"sha256": ...} if it was not declared at create)
    DELETE /api/v1/uploads/{id}            abort and delete the partial file
    GET    /api/v1/videos                  list finished files
    POST   /api/v1/videos/from-link        download a video from a TikTok/YouTube/Instagram link (master key)
    GET    /api/v1/videos/from-link        recent link downloads, and whether yt-dlp is installed
    GET    /api/v1/videos/from-link/{id}   one link download (status, progress, resulting video)
    GET    /api/v1/whatsapp/status         connection state (read-only key is enough)
    GET    /api/v1/whatsapp/qr             PNG of the QR code to scan to link WhatsApp (master key)
    POST   /api/v1/whatsapp/connect        (re)start the login in the background (master key)
    POST   /api/v1/whatsapp/logout         unlink this server from the phone (master key)

Management (master key): GET /api/v1/uploads lists every upload from the MongoDB catalogue (status, size,
duration, thumbnail...), GET|POST /api/v1/videos/{id}/thumbnail, PATCH|DELETE /api/v1/videos/{id}, and the
dashboard page at /dashboard.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import random
import re
import secrets
import shutil
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import AsyncIterator, List, Literal, Optional, Union
from urllib.parse import quote

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field
from starlette.requests import ClientDisconnect

from . import extracts, link_download, media, storage, tiktok_profile, validation
from .catalog import Catalog, from_epoch, now as utcnow, public as public_doc
from .cleanup import cleanup_loop, purge_orphaned_copies
from .config import API_PREFIX, Settings, load_settings
from .logbuffer import LEVELS as LOG_LEVELS, LogRingBuffer
from .rate_limit import AuthRateLimiter
from .tiktok_batches import TikTokBatches
from .wa_queue import SendQueue
from .whatsapp import WhatsAppError, WhatsAppService, mask, normalize_phone

log = logging.getLogger("video_upload")

WEB_DIR = Path(__file__).parent / "web"

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
_upload_token_header = APIKeyHeader(name="X-Upload-Token", auto_error=False)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _is_master(request: Request, supplied: Optional[str]) -> bool:
    expected = request.app.state.settings.api_key
    if expected is None:  # auth disabled
        return True
    return supplied is not None and hmac.compare_digest(supplied.encode(), expected.encode())


def _is_readonly(request: Request, supplied: Optional[str]) -> bool:
    """True when `supplied` is the read-only key (may only call GET routes)."""
    expected = request.app.state.settings.readonly_key
    if expected is None:
        return False
    return supplied is not None and hmac.compare_digest(supplied.encode(), expected.encode())


def _unauthorized(message: str) -> HTTPException:
    return HTTPException(401, message, headers={"WWW-Authenticate": "ApiKey"})


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _check_auth_blocked(request: Request) -> None:
    """429 when this IP failed authentication too often recently — even with a valid key."""
    limiter = getattr(request.app.state, "auth_limiter", None)
    if limiter is not None:
        retry_after = limiter.retry_after(_client_ip(request))
        if retry_after:
            raise HTTPException(429, "Too many failed authentication attempts; try again later",
                                headers={"Retry-After": str(retry_after)})


def _record_auth_failure(request: Request) -> None:
    limiter = getattr(request.app.state, "auth_limiter", None)
    if limiter is not None:
        limiter.record_failure(_client_ip(request))


def require_master_key(request: Request, api_key: Optional[str] = Depends(_api_key_header)) -> None:
    """Create uploads and list videos: only your main server may do this."""
    _check_auth_blocked(request)
    if not _is_master(request, api_key):
        _record_auth_failure(request)
        raise _unauthorized("Missing or invalid X-API-Key")


def require_read_key(request: Request, api_key: Optional[str] = Depends(_api_key_header)) -> None:
    """Read-only routes: the master key, or the read-only key (GET routes only)."""
    _check_auth_blocked(request)
    if not _is_master(request, api_key) and not _is_readonly(request, api_key):
        _record_auth_failure(request)
        raise _unauthorized("Missing or invalid X-API-Key")


def require_upload_access(
    upload_id: str,
    request: Request,
    api_key: Optional[str] = Depends(_api_key_header),
    token: Optional[str] = Depends(_upload_token_header),
) -> None:
    """Use an existing upload: the master key, or the token issued for THIS upload."""
    _check_auth_blocked(request)
    if _is_master(request, api_key):
        return
    if token:
        record = storage.load_record(request.app.state.settings, upload_id)
        if record is not None and record.token_hash and hmac.compare_digest(
            _hash_token(token).encode(), record.token_hash.encode()
        ):
            return
    _record_auth_failure(request)
    raise _unauthorized("Missing or invalid X-API-Key / X-Upload-Token")


LINK_TTL_SECONDS = 300


def _link_secret(settings: Settings) -> Optional[str]:
    """The secret that signs download links: a dedicated one when set, else the master key.

    Keep them separate (VIDEO_UPLOAD_LINK_SECRET) so a leaked link never
    exposes the key that can upload, delete or send.
    """
    return settings.link_secret or settings.api_key


def _sign(secret: str, upload_id: str, exp: int) -> str:
    return hmac.new(secret.encode(), f"download:{upload_id}:{exp}".encode(), hashlib.sha256).hexdigest()


def require_master_or_link(
    upload_id: str,
    request: Request,
    api_key: Optional[str] = Depends(_api_key_header),
    exp: Optional[int] = Query(None, description="Expiry (unix seconds) of a signed download link"),
    sig: Optional[str] = Query(None, description="Signature of a signed download link"),
) -> None:
    """Download access: the master key, the read-only key, or a short-lived signed link made by POST /api/v1/videos/{id}/link.

    The link is valid for ONE video and a few minutes, and works on the download route only.
    It lets a browser stream or play a video without the master key ever appearing in a URL.
    """
    _check_auth_blocked(request)
    secret = _link_secret(request.app.state.settings)
    if secret is not None and (exp is not None or sig is not None):
        if exp is not None and sig and exp >= time.time() and hmac.compare_digest(
                _sign(secret, upload_id, exp).encode(), sig.encode()):
            return
        _record_auth_failure(request)
        raise _unauthorized("Download link is invalid or has expired")
    if not _is_master(request, api_key) and not _is_readonly(request, api_key):
        _record_auth_failure(request)
        raise _unauthorized("Missing or invalid X-API-Key")


router = APIRouter(prefix=API_PREFIX)
master_only = [Depends(require_master_key)]
read_only = [Depends(require_read_key)]
upload_scoped = [Depends(require_upload_access)]


class CreateUpload(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0, description="Total file size in bytes")
    sha256: Optional[str] = Field(
        default=None, pattern=r"^[0-9a-fA-F]{64}$",
        description="Hex SHA-256 of the whole file. May be omitted here and sent to /complete instead, "
                    "which lets a client hash in the background while it uploads")


class CompleteUpload(BaseModel):
    sha256: Optional[str] = Field(default=None, pattern=r"^[0-9a-fA-F]{64}$",
                               description="Required unless it was declared when the upload was created")


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _lock_for(request: Request, upload_id: str) -> asyncio.Lock:
    return request.app.state.locks.setdefault(upload_id, asyncio.Lock())


def _record_or_404(settings: Settings, upload_id: str) -> storage.UploadRecord:
    record = storage.load_record(settings, upload_id)
    if record is None:
        raise HTTPException(404, "Unknown upload id")
    return record


def _busy() -> HTTPException:
    return HTTPException(409, "Another request is already working on this upload")


CATALOG_RETRY_SECONDS = 30


def _catalog_usable(app: FastAPI) -> bool:
    return app.state.catalog is not None and time.monotonic() >= app.state.catalog_down_until


def _catalog_failed(app: FastAPI) -> None:
    """MongoDB did not answer. Stop asking for a while (every call would wait for the connection
    timeout) and start the background repair loop, which re-syncs the catalogue once it is back."""
    app.state.catalog_down_until = time.monotonic() + CATALOG_RETRY_SECONDS
    if not app.state.reconciling:
        _spawn(app, _reconcile_until_done(app))


async def _record(app: FastAPI, method: str, *args) -> None:
    """Best-effort write to the MongoDB catalogue: a database problem never fails an upload."""
    if not _catalog_usable(app):
        return
    try:
        await asyncio.to_thread(getattr(app.state.catalog, method), *args)
    except Exception:
        log.warning("Catalogue write (%s) failed; uploads are unaffected. Pausing catalogue writes for %d s "
                    "and re-syncing from disk once MongoDB answers.", method, CATALOG_RETRY_SECONDS, exc_info=True)
        _catalog_failed(app)


def _media_slots(app: FastAPI) -> asyncio.Semaphore:
    if app.state.media_slots is None:
        app.state.media_slots = asyncio.Semaphore(2)
    return app.state.media_slots


def _link_lock(app: FastAPI) -> asyncio.Lock:
    """One link download at a time: a second link waits in `queued` behind it."""
    if app.state.link_lock is None:
        app.state.link_lock = asyncio.Lock()
    return app.state.link_lock


def _spawn(app: FastAPI, coro) -> None:
    task = asyncio.create_task(coro)
    app.state.tasks.add(task)
    task.add_done_callback(app.state.tasks.discard)


def _make_assets(settings: Settings, upload_id: str, at: Optional[float]) -> dict:
    """Probe a finished video and cut its thumbnail (blocking). Returns catalogue fields."""
    entry = storage.load_registry_entry(settings, upload_id)
    if entry is None:
        return {"thumbnail_status": "failed"}
    path = settings.final_dir / entry.stored_as
    if not path.is_file() or path.is_symlink():
        return {"thumbnail_status": "failed"}
    props = media.probe(path, settings.ffprobe_path)
    if not media.available(settings.ffmpeg_path):
        return {**props, "thumbnail_status": "unavailable",
                "thumbnail_error": f"ffmpeg not found (looked for {settings.ffmpeg_path!r})"}
    moment = at if at is not None else media.pick_moment(props.get("duration_seconds"))
    errors: list = []
    ok = media.make_thumbnail(path, storage.thumbnail_path(settings, upload_id), width=settings.thumbnail_width,
                              height=settings.thumbnail_height,
                              at=moment, ffmpeg=settings.ffmpeg_path, errors=errors)
    return {**props, "thumbnail_status": "ready" if ok else "failed",
            "thumbnail_error": None if ok else (errors[-1] if errors else "unknown")[:300]}


async def _process_video(app: FastAPI, upload_id: str) -> None:
    """After an upload completes (or at start-up for videos that have none): probe + thumbnail."""
    async with _media_slots(app):  # a few at a time, so a big backlog cannot swamp the CPU
        fields = await asyncio.to_thread(_make_assets, app.state.settings, upload_id, None)
    await _record(app, "upsert", upload_id, fields)


async def _prewarm_video(app: FastAPI, upload_id: str) -> None:
    """After an upload completes: build its WhatsApp copy in the background (best-effort).

    The copy is what a send would build anyway; making it now means a send
    starts with the conversion already done. Failures are only logged — the
    upload already succeeded, and a send converts the video then. Shares the
    media slots with thumbnails so a burst of uploads cannot swamp the CPU.
    """
    wa = app.state.whatsapp
    if wa is None:
        return
    settings = app.state.settings
    entry = await asyncio.to_thread(storage.load_registry_entry, settings, upload_id)
    if entry is None:
        return
    path = settings.final_dir / entry.stored_as
    if not path.is_file() or path.is_symlink():
        return
    async with _media_slots(app):
        await asyncio.to_thread(wa.prewarm, path)


def _summary(settings: Settings, record: storage.UploadRecord) -> dict:
    offset = record.size if record.status == "complete" else storage.offset_of(settings, record.upload_id)
    body = {
        "upload_id": record.upload_id,
        "filename": record.filename,
        "size": record.size,
        "offset": offset,
        "status": record.status,
    }
    if record.stored_as:
        body["stored_as"] = record.stored_as
    if record.status == "complete" and record.sha256:
        body["sha256"] = record.sha256  # the hash the server computed and verified
    return body


# --------------------------------------------------------------------------- create


@router.post("/uploads", status_code=201, dependencies=master_only)
async def create_upload(body: CreateUpload, request: Request):
    settings = _settings(request)
    filename = validation.safe_filename(body.filename)
    extension = Path(filename).suffix.lower()
    if extension not in settings.allowed_extensions:
        raise HTTPException(415, f"Extension {extension or '(none)'} is not allowed; "
                                 f"allowed: {', '.join(sorted(settings.allowed_extensions))}")
    if body.size > settings.max_upload_bytes:
        raise HTTPException(413, f"File is larger than the {settings.max_upload_bytes}-byte limit")
    try:
        await asyncio.to_thread(storage.ensure_capacity, settings, body.size)
    except storage.InsufficientStorage as exc:
        raise HTTPException(507, str(exc)) from exc

    token = secrets.token_urlsafe(32)  # shown to the caller once; only its hash is stored
    record = storage.UploadRecord(
        upload_id=storage.new_id(),
        filename=filename,
        size=body.size,
        sha256=body.sha256.lower() if body.sha256 else None,
        created_at=time.time(),
        token_hash=_hash_token(token),
    )
    await asyncio.to_thread(storage.create_upload_files, settings, record)
    await _record(request.app, "upsert", record.upload_id,
                  {"filename": filename, "size": record.size, "status": "uploading",
                   "content_type": _content_type(filename), "created_at": from_epoch(record.created_at)},
                  {"title": filename})
    return {
        **_summary(settings, record),
        "chunk_size": settings.recommended_chunk_bytes,
        "upload_token": token,
    }


# --------------------------------------------------------------------------- status


@router.get("/uploads/{upload_id}", dependencies=upload_scoped)
async def upload_status(upload_id: str, request: Request, response: Response):
    settings = _settings(request)
    record = _record_or_404(settings, upload_id)
    summary = _summary(settings, record)
    # True while a PATCH is still being written (e.g. draining after a client
    # dropped); the offset can still grow, so wait and ask again.
    summary["busy"] = request.app.state.locks.get(upload_id, asyncio.Lock()).locked()
    response.headers["Upload-Offset"] = str(summary["offset"])
    return summary


# --------------------------------------------------------------------------- append


def _flush_and_sync(f) -> None:
    f.flush()
    os.fsync(f.fileno())


def _write_and_hash(f, data: bytes, pos: int, state: validation.HashState) -> None:
    """Write a block and, if the hasher is exactly at `pos`, feed it the same bytes.

    The hasher is advanced only after the write succeeded, so after a failed or
    partial write it is merely behind the file, never ahead of it.
    """
    f.write(data)
    if state.hashed == pos:
        state.hasher.update(data)
        state.hashed += len(data)


async def _stream_to_disk(
    request: Request, settings: Settings, record: storage.UploadRecord, start: int, remaining: int,
    state: validation.HashState,
) -> tuple[int, bool]:
    """Stream the request body to the .part file without holding it in memory.

    Returns (new_offset, rejected_head). Memory use is bounded by
    settings.write_buffer_bytes plus one network chunk, whatever the body size.
    """
    part = storage.part_path(settings, record.upload_id)
    extension = Path(record.filename).suffix
    buffer = bytearray()
    received = 0
    written = 0  # bytes of this request already on disk; start + written is the file position
    head_checked = start > 0  # the head is checked once, on the first bytes
    rejected_head = False

    f = await asyncio.to_thread(open, part, "ab")
    try:
        try:
            async for chunk in request.stream():
                if not chunk:
                    continue
                received += len(chunk)
                if received > remaining:
                    raise HTTPException(413, "Body is larger than the remaining declared size")
                buffer += chunk

                if not head_checked and len(buffer) >= validation.SNIFF_BYTES:
                    head_checked = True
                    if not validation.head_matches_extension(extension, bytes(buffer[: validation.SNIFF_BYTES])):
                        rejected_head = True  # nothing has been written to disk yet
                        break

                if len(buffer) >= settings.write_buffer_bytes:
                    data = bytes(buffer)
                    await asyncio.to_thread(_write_and_hash, f, data, start + written, state)
                    written += len(data)
                    buffer.clear()
        except ClientDisconnect:
            log.info("Client disconnected mid-upload %s; keeping %d bytes for resume",
                     record.upload_id, start + received)

        if buffer and not rejected_head:
            data = bytes(buffer)
            await asyncio.to_thread(_write_and_hash, f, data, start + written, state)
            written += len(data)
            buffer.clear()
        await asyncio.to_thread(_flush_and_sync, f)
    finally:
        await asyncio.to_thread(f.close)

    return storage.offset_of(settings, record.upload_id), rejected_head


@router.patch("/uploads/{upload_id}", dependencies=upload_scoped)
async def append_chunk(
    upload_id: str,
    request: Request,
    upload_offset: int = Header(alias="Upload-Offset", ge=0),
):
    settings = _settings(request)
    lock = _lock_for(request, upload_id)
    if lock.locked():
        raise _busy()
    async with lock:
        record = _record_or_404(settings, upload_id)
        if record.status != "uploading":
            raise HTTPException(409, "Upload is already complete")

        current = storage.offset_of(settings, upload_id)
        if upload_offset != current:
            raise HTTPException(
                409,
                detail={"message": "Upload-Offset does not match the server", "offset": current},
                headers={"Upload-Offset": str(current)},
            )
        remaining = record.size - current
        if remaining <= 0:
            raise HTTPException(409, "All bytes received; call /complete")

        declared = request.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > remaining:
            raise HTTPException(413, "Content-Length exceeds the remaining declared size")

        state = request.app.state.hashers.setdefault(upload_id, validation.HashState())
        new_offset, rejected_head = await _stream_to_disk(request, settings, record, current, remaining, state)

        if rejected_head:
            request.app.state.hashers.pop(upload_id, None)
            await asyncio.to_thread(storage.delete_upload, settings, upload_id)
            raise HTTPException(415, "File content is not a recognised video matching its extension")

    return Response(
        content=json.dumps(
            {"upload_id": upload_id, "offset": new_offset, "size": record.size,
             "complete": new_offset == record.size}
        ),
        media_type="application/json",
        headers={"Upload-Offset": str(new_offset)},
    )


# --------------------------------------------------------------------------- complete


def _finalize(settings: Settings, record: storage.UploadRecord, expected: str,
              state: Optional[validation.HashState]) -> storage.UploadRecord:
    """Blocking work (hash check, probing, rename); runs in a worker thread."""
    part = storage.part_path(settings, record.upload_id)

    # Normally the hash was built while the bytes arrived, so this costs nothing;
    # after a restart the missing part is read back from disk.
    actual = validation.finish_hash(part, state, record.size, settings.hash_read_bytes)
    if actual != expected:
        raise validation.ValidationError(
            f"SHA-256 mismatch: expected {expected}, received {actual}. "
            "The data was corrupted in transit; start a new upload."
        )
    record.sha256 = actual

    with open(part, "rb") as f:
        head = f.read(validation.SNIFF_BYTES)
    if not validation.head_matches_extension(Path(record.filename).suffix, head):
        raise validation.ValidationError("File content is not a recognised video matching its extension")

    if settings.verify_with_ffprobe:
        validation.probe_with_ffprobe(part, ffprobe=settings.ffprobe_path)

    destination = storage.final_path_for(settings, record)
    # Register first, then move: if the move fails the entry is removed again, and a
    # file can never sit in videos/ without a permanent record of how it got there.
    storage.save_registry_entry(settings, storage.RegistryEntry(
        upload_id=record.upload_id, filename=record.filename, stored_as=destination.name,
        size=record.size, sha256=record.sha256, completed_at=time.time()))
    try:
        storage.move_into_place(part, destination)
    except BaseException:
        storage.delete_registry_entry(settings, record.upload_id)
        raise
    record.status = "complete"
    record.stored_as = destination.name
    storage.save_record(settings, record)
    return record


@router.post("/uploads/{upload_id}/complete", dependencies=upload_scoped)
async def complete_upload(upload_id: str, request: Request, body: Optional[CompleteUpload] = None):
    settings = _settings(request)
    lock = _lock_for(request, upload_id)
    if lock.locked():
        raise _busy()
    async with lock:
        record = _record_or_404(settings, upload_id)
        if record.status == "complete":
            return _summary(settings, record)  # idempotent

        current = storage.offset_of(settings, upload_id)
        if current != record.size:
            raise HTTPException(
                409,
                detail={"message": "Upload is incomplete", "offset": current, "size": record.size},
                headers={"Upload-Offset": str(current)},
            )
        late = body.sha256.lower() if body and body.sha256 else None
        if record.sha256 and late and late != record.sha256:
            raise HTTPException(422, "sha256 differs from the one declared when the upload was created")
        expected = late or record.sha256
        if expected is None:  # nothing is deleted: the client can simply send it and retry
            raise HTTPException(422, "sha256 is required: declare it when creating the upload or send it to /complete")
        state = request.app.state.hashers.get(upload_id)
        try:
            record = await asyncio.to_thread(_finalize, settings, record, expected, state)
        except validation.ValidationError as exc:
            request.app.state.hashers.pop(upload_id, None)
            await asyncio.to_thread(storage.delete_upload, settings, upload_id)
            await _record(request.app, "upsert", upload_id, {"status": "rejected", "error": str(exc)[:500]})
            raise HTTPException(422, str(exc)) from exc
        request.app.state.hashers.pop(upload_id, None)
        await _record(request.app, "upsert", upload_id,
                      {"status": "complete", "stored_as": record.stored_as, "sha256": record.sha256,
                       "size": record.size, "completed_at": utcnow(), "thumbnail_status": "pending"})
        _spawn(request.app, _process_video(request.app, upload_id))
        if settings.whatsapp_prewarm:
            _spawn(request.app, _prewarm_video(request.app, upload_id))
    return _summary(settings, record)


# --------------------------------------------------------------------------- abort / list


@router.delete("/uploads/{upload_id}", status_code=204, dependencies=upload_scoped)
async def abort_upload(upload_id: str, request: Request):
    settings = _settings(request)
    lock = _lock_for(request, upload_id)
    if lock.locked():
        raise _busy()
    async with lock:
        record = _record_or_404(settings, upload_id)
        if record.status == "complete":
            raise HTTPException(409, "Upload is already complete; it can no longer be aborted")
        request.app.state.hashers.pop(upload_id, None)
        await asyncio.to_thread(storage.delete_upload, settings, upload_id)
        await _record(request.app, "upsert", upload_id, {"status": "aborted"})
    return Response(status_code=204)


@router.get("/videos", dependencies=read_only)
async def list_videos(request: Request):
    settings = _settings(request)

    def scan() -> list[dict]:
        items = []
        for path in sorted(settings.final_dir.iterdir()):
            if path.is_file():
                stat = path.stat()
                items.append({"name": path.name, "size": stat.st_size, "modified": stat.st_mtime})
        return items

    return await asyncio.to_thread(scan)


# --------------------------------------------------------------------------- catalogue: list / manage (master key)


def _need_catalog(request: Request) -> Catalog:
    catalog = request.app.state.catalog
    if catalog is None:
        raise HTTPException(503, "MongoDB is not configured: set VIDEO_UPLOAD_MONGO_URI")
    if not _catalog_usable(request.app):
        raise HTTPException(503, "The MongoDB catalogue is unreachable")
    return catalog


@router.get("/uploads", dependencies=read_only)
async def list_uploads(
    request: Request,
    status: Optional[Literal["uploading", "complete", "aborted", "expired", "rejected", "deleted"]] = None,
    q: Optional[str] = Query(None, max_length=200,
                             description="Search file name / title: every word must appear, in any order "
                                         "(Arabic-aware); best matches first"),
    sort: Literal["created_at", "updated_at", "completed_at", "size", "filename", "duration_seconds"] = "created_at",
    order: Literal["asc", "desc"] = "desc",
    limit: int = Query(50, ge=1, le=200),
    skip: int = Query(0, ge=0),
    include_deleted: bool = Query(False, description="Also list deleted videos when no `status` is given"),
):
    """Every upload the server has seen (in progress, finished, aborted...), newest first, from MongoDB.

    Deleted videos are left out unless `status=deleted` or `include_deleted=true`.
    """
    catalog = _need_catalog(request)
    settings = _settings(request)

    def load():
        docs, total = catalog.find(status=status, q=q, sort=sort, descending=order == "desc", limit=limit, skip=skip,
                                  include_deleted=include_deleted)
        items = []
        for doc in docs:
            item = public_doc(doc)
            copy_info = _whatsapp_copy_info(settings, doc.get("stored_as"))
            if copy_info is not None:
                item["whatsapp_copy"] = copy_info
            if item.get("status") == "uploading":  # live progress comes from the disk, not the database
                item["offset"] = storage.offset_of(settings, item["upload_id"])
                item["progress"] = round(item["offset"] / item["size"], 4) if item.get("size") else 0
            items.append(item)
        return items, total, catalog.summary()

    try:
        items, total, summary = await asyncio.to_thread(load)
    except Exception as exc:
        log.warning("Catalogue read failed", exc_info=True)
        _catalog_failed(request.app)
        raise HTTPException(503, "The MongoDB catalogue is unreachable") from exc
    wa = request.app.state.whatsapp
    return {"items": items, "total": total, "limit": limit, "skip": skip, "summary": summary,
            "whatsapp": ("connected" if wa.connected else wa.state) if wa is not None else "disabled"}


class UpdateVideo(BaseModel):
    title: str = Field(min_length=1, max_length=200)


@router.patch("/videos/{upload_id}", dependencies=master_only)
async def update_video(upload_id: str, body: UpdateVideo, request: Request):
    """Rename the display title (the stored file name does not change)."""
    catalog = _need_catalog(request)
    settings = _settings(request)
    if await asyncio.to_thread(storage.load_registry_entry, settings, upload_id) is None:
        raise HTTPException(404, "Unknown video")
    try:
        await asyncio.to_thread(catalog.upsert, upload_id, {"title": body.title.strip()})
        doc = await asyncio.to_thread(catalog.get, upload_id)
    except Exception as exc:
        _catalog_failed(request.app)
        raise HTTPException(503, "The MongoDB catalogue is unreachable") from exc
    item = public_doc(doc or {"upload_id": upload_id})
    copy_info = _whatsapp_copy_info(settings, (doc or {}).get("stored_as"))
    if copy_info is not None:
        item["whatsapp_copy"] = copy_info
    return item


@router.delete("/videos/{upload_id}", status_code=204, dependencies=master_only)
async def delete_video(upload_id: str, request: Request):
    """Delete a finished video and its thumbnail. The catalogue keeps a record marked `deleted`."""
    settings = _settings(request)
    lock = _lock_for(request, upload_id)
    if lock.locked():
        raise _busy()
    async with lock:
        entry = await asyncio.to_thread(storage.load_registry_entry, settings, upload_id)
        if entry is None:
            raise HTTPException(404, "Unknown video")
        try:
            await asyncio.to_thread(storage.delete_video, settings, entry)
        except storage.UnsafeStoredPath as exc:
            log.warning("Refusing to delete %s: %s", upload_id, exc)
            raise HTTPException(404, "Unknown video") from exc
        await asyncio.to_thread(extracts.remove_for_video, settings, upload_id)
        await _record(request.app, "upsert", upload_id,
                      {"status": "deleted", "deleted_at": utcnow(), "thumbnail_status": None})
    return Response(status_code=204)


# --------------------------------------------------------------------------- download from a link


class LinkDownloadRequest(BaseModel):
    url: str = Field(..., max_length=2048, description="TikTok, YouTube or Instagram video link")


def _link_job_public(job: dict) -> dict:
    return {key: job.get(key) for key in (
        "id", "url", "status", "title", "site", "duration_seconds", "size_bytes",
        "downloaded_bytes", "total_bytes", "percent", "error", "upload_id",
        "created_at", "finished_at")}


def _register_link_download(settings: Settings, path: Path, title: str,
                            filename: str | None = None) -> storage.UploadRecord:
    """Blocking work (hash, verify, register); runs in a worker thread.

    Returns the finished upload record. The file is moved into videos/ and
    registered exactly like a completed upload, so the library, thumbnails and
    WhatsApp sending all treat it as a normal video. `filename` (TikTok
    batch downloads) overrides the title-derived name; the stored file's
    real extension always wins over the override's suffix.
    """
    size = path.stat().st_size
    ext = path.suffix.lower()
    if ext not in settings.allowed_extensions:
        raise link_download.LinkDownloadError(
            f"Downloaded a {ext or 'unknown'} file, which this server does not accept.")
    with open(path, "rb") as f:
        head = f.read(validation.SNIFF_BYTES)
    if not validation.head_matches_extension(ext, head):
        raise link_download.LinkDownloadError("The downloaded file is not a recognised video.")
    if settings.verify_with_ffprobe:
        try:
            validation.probe_with_ffprobe(path, ffprobe=settings.ffprobe_path)
        except validation.ValidationError as exc:
            raise link_download.LinkDownloadError(str(exc)) from exc
    sha = link_download.sha256_file(path)
    if filename:
        filename = validation.safe_filename(f"{Path(filename).stem or 'video'}{ext}")
    else:
        filename = validation.safe_filename(title) or "video"
        filename = validation.safe_filename(f"{Path(filename).stem or 'video'}{ext}")
    upload_id = storage.new_id()
    record = storage.UploadRecord(upload_id=upload_id, filename=filename, size=size, sha256=sha,
                                  created_at=time.time(), status="complete")
    destination = storage.final_path_for(settings, record)
    storage.save_registry_entry(settings, storage.RegistryEntry(
        upload_id=upload_id, filename=filename, stored_as=destination.name,
        size=size, sha256=sha, completed_at=time.time()))
    try:
        storage.move_into_place(path, destination)
    except BaseException:
        storage.delete_registry_entry(settings, upload_id)
        raise
    record.stored_as = destination.name
    storage.save_record(settings, record)
    return record


async def _run_link_job(app: FastAPI, job_id: str) -> None:
    """Download one link in the background; a second link waits in `queued`.

    Jobs live in memory only: a restart abandons a download in progress (the
    video itself is never half-registered — registration is the last step).
    """
    job = app.state.link_jobs.get(job_id)
    if job is None:
        return
    settings = app.state.settings
    async with _link_lock(app):
        if job["status"] != "queued":
            return
        job["status"] = "downloading"
        tmpdir = settings.data_dir / "link-downloads" / job_id
        try:
            info = await asyncio.to_thread(link_download.fetch_info, job["url"], settings.ytdlp_path,
                                           cookies=settings.ytdlp_cookies)
            job["title"] = info["title"]
            job["site"] = info["site"]
            job["duration_seconds"] = info["duration"]
            if info["size"]:
                job["size_bytes"] = info["size"]
                job["total_bytes"] = info["size"]
                if info["size"] > settings.whatsapp_max_bytes:
                    raise link_download.LinkDownloadError(
                        f"This video is about {info['size'] // (1024 * 1024)} MB, larger than the "
                        f"{settings.whatsapp_max_bytes // (1024 * 1024)} MB limit.")
                await asyncio.to_thread(storage.ensure_capacity, settings, info["size"])

            def progress(downloaded, total, percent):
                job["downloaded_bytes"] = downloaded
                if total is not None:
                    job["total_bytes"] = total
                job["percent"] = percent

            path = await asyncio.to_thread(link_download.download, job["url"], tmpdir,
                                           settings.ytdlp_path, settings.whatsapp_max_bytes, progress,
                                           cookies=settings.ytdlp_cookies)
            record = await asyncio.to_thread(_register_link_download, settings, path, job["title"],
                                             job.get("filename"))
            job["saved_filename"] = record.filename
            fields = {"filename": record.filename, "size": record.size, "status": "complete",
                      "stored_as": record.stored_as, "sha256": record.sha256,
                      "completed_at": utcnow(), "thumbnail_status": "pending"}
            if job.get("catalog_extra"):
                fields.update(job["catalog_extra"])
            await _record(app, "upsert", record.upload_id, fields, {"title": record.filename})
            _spawn(app, _process_video(app, record.upload_id))
            if settings.whatsapp_prewarm:
                _spawn(app, _prewarm_video(app, record.upload_id))
            job["status"] = "ready"
            job["upload_id"] = record.upload_id
            job["size_bytes"] = record.size
            job["downloaded_bytes"] = record.size
            job["total_bytes"] = record.size
            job["percent"] = 100.0
        except asyncio.CancelledError:
            raise
        except link_download.LinkDownloadError as exc:
            job["status"] = "failed"
            job["error"] = str(exc)[:300]
        except storage.InsufficientStorage as exc:
            job["status"] = "failed"
            job["error"] = f"Not enough free disk space: {exc}"[:300]
        except Exception as exc:  # a download must never take the server down with it
            log.warning("Link download %s failed", job_id, exc_info=True)
            job["status"] = "failed"
            job["error"] = f"Download failed: {exc}"[:300]
        finally:
            job["finished_at"] = time.time()
            await asyncio.to_thread(shutil.rmtree, tmpdir, ignore_errors=True)


@router.post("/videos/from-link", status_code=202, dependencies=master_only)
async def download_from_link(body: LinkDownloadRequest, request: Request):
    """Download a video from a link and save it to the library, ready to send on WhatsApp.

    The download runs in the background (one at a time); poll GET /api/v1/videos/from-link/{id}
    for progress. The finished video is registered exactly like an upload, so it shows
    in the library with a thumbnail and can be sent from the Dispatcher.
    """
    settings = _settings(request)
    try:
        url = link_download.validate_url(body.url)
    except link_download.LinkDownloadError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not link_download.ytdlp_available(settings.ytdlp_path):
        raise HTTPException(503, "yt-dlp is not installed on this server. Install it with "
                                 "`brew install yt-dlp` (macOS) or `pip install yt-dlp`, "
                                 "then restart the server.")
    job_id = storage.new_id()
    job = {"id": job_id, "url": url, "status": "queued", "title": None, "site": None,
           "duration_seconds": None, "size_bytes": None, "downloaded_bytes": None,
           "total_bytes": None, "percent": None, "error": None, "upload_id": None,
           "created_at": time.time(), "finished_at": None}
    request.app.state.link_jobs[job_id] = job
    _spawn(request.app, _run_link_job(request.app, job_id))
    return _link_job_public(job)


@router.get("/videos/from-link", dependencies=read_only)
async def list_link_downloads(request: Request):
    settings = _settings(request)
    jobs = sorted(request.app.state.link_jobs.values(), key=lambda j: j["created_at"], reverse=True)[:20]
    return {"jobs": [_link_job_public(j) for j in jobs],
            "ytdlp_available": link_download.ytdlp_available(settings.ytdlp_path)}


@router.get("/videos/from-link/{job_id}", dependencies=read_only)
async def link_download_status(job_id: str, request: Request):
    job = request.app.state.link_jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "Unknown download")
    return _link_job_public(job)


# --------------------------------------------------------------------------- TikTok profile downloads


class TikTokProfileRequest(BaseModel):
    username: str = Field(..., max_length=2048, description="Username, @username, or TikTok profile link")
    limit: int = Field(50, ge=1, le=200, description="Videos per page (newest first)")
    offset: int = Field(0, ge=0, description="Skip this many videos (load more)")


@router.post("/tiktok/profile", dependencies=master_only)
async def get_tiktok_profile(body: TikTokProfileRequest, request: Request):
    """List one page of a TikTok account's videos (metadata only, no download).

    The newest videos come first; pass `offset` to load more. Photo
    slideshows are skipped and counted, and yt-dlp's own error is returned
    when the profile cannot be read.
    """
    settings = _settings(request)
    if not link_download.ytdlp_available(settings.ytdlp_path):
        raise HTTPException(503, "yt-dlp is not installed on this server. Install it with "
                                 "`brew install yt-dlp` (macOS) or `pip install yt-dlp`, "
                                 "then restart the server.")
    try:
        return await asyncio.to_thread(tiktok_profile.list_videos, body.username,
                                       settings.ytdlp_path, settings.ytdlp_cookies,
                                       body.limit, body.offset)
    except tiktok_profile.TikTokProfileError as exc:
        raise HTTPException(422, str(exc)) from exc


class TikTokVideoInput(BaseModel):
    id: str = Field(..., max_length=64)
    title: Optional[str] = Field(None, max_length=500)
    upload_date: Optional[str] = Field(None, max_length=8)


class TikTokDownloadRequest(BaseModel):
    username: str = Field(..., max_length=2048)
    video_ids: List[str] = Field(default_factory=list, max_length=500,
                                 description="TikTok video ids to download")
    videos: List[TikTokVideoInput] = Field(
        default_factory=list, max_length=500,
        description="Optional metadata for the picked videos (title/date for naming); "
                    "ids not listed here are downloaded with no title")
    name_template: str = Field("{username}_{date}_{index}", max_length=200,
                               description="File-name template: {username} {date} {index} {id} {title}")


@router.post("/tiktok/download", status_code=202, dependencies=master_only)
async def download_tiktok_batch(body: TikTokDownloadRequest, request: Request):
    """Download the picked videos from a TikTok profile, one at a time.

    Creates a durable batch (it survives a server restart) and returns its
    id; poll GET /api/v1/tiktok/batches/{id} for progress. Videos already in the
    library are skipped as duplicates at once. The batch worker downloads
    through the same single-download lock as link downloads, with a short
    pause between videos.
    """
    settings = _settings(request)
    try:
        username = tiktok_profile.normalize_username(body.username)
    except tiktok_profile.TikTokProfileError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not link_download.ytdlp_available(settings.ytdlp_path):
        raise HTTPException(503, "yt-dlp is not installed on this server. Install it with "
                                 "`brew install yt-dlp` (macOS) or `pip install yt-dlp`, "
                                 "then restart the server.")
    by_id = {}
    for video in body.videos:
        by_id[str(video.id)] = {"id": str(video.id), "title": video.title,
                                "upload_date": video.upload_date}
    for video_id in body.video_ids:
        by_id.setdefault(str(video_id), {"id": str(video_id), "title": None, "upload_date": None})
    if not by_id:
        raise HTTPException(422, "Pick at least one video to download.")
    if len(by_id) > 500:
        raise HTTPException(422, "A batch holds at most 500 videos.")
    videos = [{**v, "url": f"https://www.tiktok.com/@{username}/video/{v['id']}"}
              for v in by_id.values()]
    batches: TikTokBatches = request.app.state.tiktok_batches
    batch_id = storage.new_id()
    batch = await asyncio.to_thread(batches.create_batch, batch_id, username,
                                    body.name_template or "{username}_{date}_{index}", videos)
    wake = request.app.state.tiktok_wake
    if wake is not None:
        wake.set()
    return {"batch_id": batch["batch_id"], "username": batch["username"],
            "status": batch["status"], "total": batch["total"],
            "skipped": batch["counts"]["skipped"]}


@router.get("/tiktok/batches", dependencies=read_only)
async def list_tiktok_batches(request: Request, limit: int = Query(20, ge=1, le=100)):
    batches: TikTokBatches = request.app.state.tiktok_batches
    return {"batches": await asyncio.to_thread(batches.list_batches, limit)}


@router.get("/tiktok/thumbnail")
async def get_tiktok_thumbnail(url: str = Query(..., max_length=2048)):
    """Proxy one TikTok CDN thumbnail image to the browser.

    No API key: an <img> tag cannot send the X-API-Key header, so this
    endpoint is unauthenticated by design. That is safe because the fetch
    is allowlisted to TikTok's image CDNs only (see
    tiktok_profile.validate_thumbnail_url): it can only ever return a
    public TikTok image, never an arbitrary URL or an internal address.
    The result is capped at 5 MB and cached briefly server-side.
    """
    try:
        content_type, data = await asyncio.to_thread(tiktok_profile.fetch_thumbnail, url)
    except tiktok_profile.TikTokProfileError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, "Could not fetch that thumbnail.") from exc
    return Response(content=data, media_type=content_type,
                    headers={"Cache-Control": "private, max-age=600"})


@router.get("/tiktok/batches/{batch_id}", dependencies=read_only)
async def tiktok_batch_status(batch_id: str, request: Request):
    batches: TikTokBatches = request.app.state.tiktok_batches
    batch = await asyncio.to_thread(batches.get_batch, batch_id)
    if batch is None:
        raise HTTPException(404, "Unknown batch")
    return batch


@router.post("/tiktok/batches/{batch_id}/cancel", dependencies=master_only)
async def cancel_tiktok_batch(batch_id: str, request: Request):
    """Cancel the rest of a batch. The video downloading right now finishes;
    everything still queued is cancelled."""
    batches: TikTokBatches = request.app.state.tiktok_batches
    ok = await asyncio.to_thread(batches.cancel_batch, batch_id)
    if not ok:
        raise HTTPException(404, "Unknown batch")
    wake = request.app.state.tiktok_wake
    if wake is not None:
        wake.set()
    return await asyncio.to_thread(batches.get_batch, batch_id)


async def _run_tiktok_item(app: FastAPI, item: dict) -> None:
    """Download one batch item through the link-download machinery.

    The file name comes from the batch's template; the TikTok video id is
    stored on the catalogue document, and the batch queue remembers the
    download so a later run of the same profile skips it.
    """
    batches: TikTokBatches = app.state.tiktok_batches
    settings = app.state.settings
    batch = await asyncio.to_thread(batches.get_batch, item["batch_id"])
    template = batch["name_template"] if batch else "{username}_{date}_{index}"
    username = batch["username"] if batch else ""
    filename = tiktok_profile.render_name(
        template, username=username, date=item.get("upload_date") or "",
        index=item["position"], video_id=item["tiktok_id"],
        title=item.get("title") or "") + ".mp4"
    job_id = storage.new_id()
    job = {"id": job_id, "url": item["url"], "status": "queued",
           "title": item.get("title"), "site": "tiktok", "duration_seconds": None,
           "size_bytes": None, "downloaded_bytes": None, "total_bytes": None,
           "percent": None, "error": None, "upload_id": None,
           "created_at": time.time(), "finished_at": None,
           "filename": filename,
           "catalog_extra": {"tiktok_video_id": item["tiktok_id"]}}
    app.state.link_jobs[job_id] = job
    try:
        await _run_link_job(app, job_id)
    finally:
        app.state.link_jobs.pop(job_id, None)
    if job["status"] == "ready":
        await asyncio.to_thread(batches.finish_item, item["id"], "ready",
                                upload_id=job["upload_id"],
                                filename=job.get("saved_filename"), username=username)
    else:
        await asyncio.to_thread(batches.finish_item, item["id"], "failed",
                                error=job.get("error") or "The download failed.")


async def _tiktok_worker(app: FastAPI) -> None:
    """One batch item at a time, with a short jittered pause between videos
    (TikTok rate-limits fast bulk downloads). The worker sleeps on an event
    and wakes when a batch is created or cancelled, or every few seconds."""
    batches: TikTokBatches = app.state.tiktok_batches
    wake = app.state.tiktok_wake
    while True:
        item = await asyncio.to_thread(batches.claim_next)
        if item is None:
            if wake is not None:
                wake.clear()
                item = await asyncio.to_thread(batches.claim_next)
            if item is None:
                if wake is not None:
                    try:
                        await asyncio.wait_for(wake.wait(), timeout=5.0)
                    except asyncio.TimeoutError:
                        pass
                else:
                    await asyncio.sleep(1.0)
                continue
        await _run_tiktok_item(app, item)
        await asyncio.sleep(random.uniform(1.0, 2.0))


class BulkRenameRequest(BaseModel):
    upload_ids: List[str] = Field(..., min_length=1, max_length=200)
    template: str = Field(..., min_length=1, max_length=200,
                          description="Title template: {n} (1-based position), {title} (current title)")


@router.post("/videos/bulk-rename", dependencies=master_only)
async def bulk_rename_videos(body: BulkRenameRequest, request: Request):
    """Rename several display titles at once, with a template.

    Same title-only semantics as PATCH /api/v1/videos/{id}: the stored file name
    does not change. Each video is renamed independently, so one unknown id
    never stops the rest.
    """
    catalog = _need_catalog(request)
    settings = _settings(request)
    renamed, failed = [], []
    seen = set()
    for n, upload_id in enumerate(body.upload_ids, start=1):
        if upload_id in seen:
            continue
        seen.add(upload_id)
        if await asyncio.to_thread(storage.load_registry_entry, settings, upload_id) is None:
            failed.append({"upload_id": upload_id, "error": "Unknown video"})
            continue
        try:
            doc = await asyncio.to_thread(catalog.get, upload_id)
            current = (doc or {}).get("title") or (doc or {}).get("filename") or ""
            title = tiktok_profile.render_title(body.template, index=n, title=current)
            if not title:
                raise ValueError("The template produced an empty title.")
            await asyncio.to_thread(catalog.upsert, upload_id, {"title": title})
            renamed.append({"upload_id": upload_id, "title": title})
        except Exception as exc:
            failed.append({"upload_id": upload_id, "error": str(exc)[:200]})
    return {"renamed": renamed, "failed": failed}


@router.post("/videos/{upload_id}/link", dependencies=master_only)
async def download_link(upload_id: str, request: Request):
    """A signed, 5-minute link to download or play ONE video without sending the API key.

    Use it in a browser `<video>` or an `<a download>`; add `&disposition=inline` to play in the page.
    """
    settings = _settings(request)
    if await asyncio.to_thread(storage.load_registry_entry, settings, upload_id) is None:
        raise HTTPException(404, "Unknown video")
    path = f"{API_PREFIX}/videos/{upload_id}/download"
    if settings.api_key is None:
        return {"url": path, "expires_in": None}
    exp = int(time.time()) + LINK_TTL_SECONDS
    return {"url": f"{path}?exp={exp}&sig={_sign(_link_secret(settings), upload_id, exp)}", "expires_in": LINK_TTL_SECONDS}


def _whatsapp_copy_info(settings: Settings, stored_as: str | None) -> dict | None:
    """The converted WhatsApp copy's size, when one exists for this video
    (a cheap local stat; never included when there is no copy — e.g. a small
    video that was sent as-is)."""
    if not stored_as:
        return None
    copy = media.whatsapp_copy_path(settings.whatsapp_convert_dir, stored_as)
    try:
        if copy.is_symlink() or not copy.is_file():
            return None
        return {"size_bytes": copy.stat().st_size}
    except OSError:
        return None


def _whatsapp_link_ttl(settings: Settings, entry: storage.RegistryEntry) -> int:
    """How long a WhatsApp link stays valid.

    600 seconds when the WhatsApp-ready copy is already built (the pre-warm
    finished it, so the link no longer has to cover the conversion); otherwise
    long enough to cover the conversion plus a margin, as before.
    """
    copy = media.whatsapp_copy_path(settings.whatsapp_convert_dir, entry.stored_as)
    try:
        source = settings.final_dir / entry.stored_as
        if copy.is_file() and not copy.is_symlink() and copy.stat().st_mtime >= source.stat().st_mtime:
            return 600
    except OSError:
        pass
    return settings.whatsapp_convert_timeout_seconds + 300


def _whatsapp_link(settings: Settings, upload_id: str, ttl_seconds: int = 900) -> Optional[str]:
    """A signed link WAHA can download the video from (only used for videos too big to send inline).

    The link is built before `send_video` converts the video, and WAHA only
    fetches it after the conversion finishes — so when the pre-warmed copy
    does not exist yet, the TTL must cover the conversion (up to
    `whatsapp_convert_timeout_seconds`). Callers pass that plus a margin;
    `_whatsapp_link_ttl` shortens it to 600 s when the copy is already ready.
    """
    if not settings.public_url:
        return None
    link = f"{settings.public_url}{API_PREFIX}/videos/{upload_id}/download"
    if settings.api_key is not None:
        exp = int(time.time()) + ttl_seconds
        link += f"?exp={exp}&sig={_sign(_link_secret(settings), upload_id, exp)}"
    return link


class SendWhatsApp(BaseModel):
    to: str = Field(min_length=1, max_length=40, description="Number with country code, e.g. +966501234567")
    caption: Optional[str] = Field(default=None, max_length=1024)
    as_document: Optional[bool] = Field(default=None, description="Force document (true) or playable video (false)")


class SendText(BaseModel):
    to: str = Field(default="", max_length=60, description="Phone number, group id (…@g.us) or LID (…@lid)")
    text: str = Field(default="", max_length=20000, description="Plain text message, up to 20000 characters")


_GROUP_ID_RE = re.compile(r"^\d+(?:-\d+)?@g\.us$")
_LID_RE = re.compile(r"^\d+@lid$")


def _resolve_text_chat_id(raw: str, settings) -> tuple:
    """Return (chat_id, is_phone) for a send-text `to`.

    A phone number (optional @c.us suffix, then normalized with the country code, exactly like
    /whatsapp/send) becomes "9665…@c.us". A group id ("120363…@g.us", dashed "120363…-123…@g.us"
    included) or a LID ("123…@lid", how WAHA's NOWEB engine addresses DMs) passes through as the
    chatId unchanged — there is no LID-to-phone lookup. Raises ValueError for a bad number.
    """
    to = (raw or "").strip()
    if _GROUP_ID_RE.match(to) or _LID_RE.match(to):
        return to, False
    if to.endswith("@c.us"):
        to = to[:-len("@c.us")]
    return f"{normalize_phone(to, settings.whatsapp_country_code)}@c.us", True


@router.get("/whatsapp/status", dependencies=read_only)
async def whatsapp_status(request: Request):
    wa = request.app.state.whatsapp
    if wa is None:
        return {"enabled": False, "state": "disabled", "connected": False}
    return wa.status()


@router.get("/whatsapp/qr", dependencies=master_only)
async def whatsapp_qr(request: Request):
    """PNG bytes of the QR code to scan to link WhatsApp (master key only).

    409 when already connected, 404 when no scan is waiting, 503 when
    WhatsApp is disabled or the QR cannot be drawn. The page polls this
    while the session is waiting for a scan; WAHA rotates the code.
    """
    wa = request.app.state.whatsapp
    if wa is None:
        raise HTTPException(503, "WhatsApp is not enabled on this server")
    if wa.connected:
        raise HTTPException(409, "WhatsApp is already connected")
    try:
        image = await asyncio.to_thread(wa.qr_image)
    except WhatsAppError as exc:
        raise HTTPException(exc.status, exc.message) from exc
    if image is None:
        raise HTTPException(404, "No QR code right now: the session is not waiting for a scan")
    return Response(content=image, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/whatsapp/connect", status_code=202, dependencies=master_only)
async def whatsapp_connect(request: Request):
    """(Re)start the WhatsApp login in the background: a QR code appears to scan.

    Returns 202 at once; poll GET /api/v1/whatsapp/status and GET /api/v1/whatsapp/qr.
    A second call while a login is already running just reports it.
    """
    wa = request.app.state.whatsapp
    if wa is None:
        raise HTTPException(503, "WhatsApp is not enabled on this server")
    if wa.connected:
        raise HTTPException(409, "WhatsApp is already connected")
    task = request.app.state.wa_login_task
    if task is not None and not task.done():
        return {"status": "connecting"}
    state = request.app.state

    async def _login() -> None:
        try:
            await asyncio.to_thread(wa.login, terminal_qr=False)
        finally:
            state.wa_login_task = None

    state.wa_login_task = asyncio.create_task(_login())
    return {"status": "connecting"}


@router.post("/whatsapp/logout", dependencies=master_only)
async def whatsapp_logout(request: Request):
    """Unlink this server from the phone: the next scan links it again."""
    wa = request.app.state.whatsapp
    if wa is None:
        raise HTTPException(503, "WhatsApp is not enabled on this server")
    try:
        await asyncio.to_thread(wa.logout)
    except WhatsAppError as exc:
        raise HTTPException(exc.status, exc.message) from exc
    return {"state": wa.state}


@router.post("/videos/{upload_id}/whatsapp", dependencies=master_only)
async def send_whatsapp(upload_id: str, body: SendWhatsApp, request: Request):
    """Send a finished video to a WhatsApp number. Never retried: a 502 means it may have arrived."""
    wa = request.app.state.whatsapp
    if wa is None:
        raise HTTPException(503, "WhatsApp is not enabled: set VIDEO_UPLOAD_WHATSAPP=1 (and VIDEO_UPLOAD_WAHA_URL for WAHA)")
    settings = _settings(request)
    entry = await asyncio.to_thread(storage.load_registry_entry, settings, upload_id)
    if entry is None:
        raise HTTPException(404, "Unknown video")
    path = settings.final_dir / entry.stored_as
    if not path.is_file() or path.is_symlink() or entry.stored_as != Path(entry.stored_as).name:
        raise HTTPException(404, "Unknown video")
    try:
        link = _whatsapp_link(settings, upload_id, _whatsapp_link_ttl(settings, entry))
        result = await asyncio.to_thread(wa.send_video, body.to, path, body.caption, entry.filename, body.as_document, link)
    except WhatsAppError as exc:
        raise HTTPException(exc.status, exc.message) from exc
    await _record(request.app, "upsert", upload_id,
                  {"last_whatsapp": {"at": utcnow(), "to": mask(result["to"]), "sent_as": result["sent_as"],
                                     "message_id": result["message_id"]}})
    return {"upload_id": upload_id, **result, "to": mask(result["to"])}



# --------------------------------------------------------------------------- WhatsApp queue


class SendBatch(BaseModel):
    to: Union[str, List[str]] = Field(description="One number or a list of numbers, with country code")
    video_ids: List[str] = Field(description="Videos to send, in this order")
    caption: Optional[str] = Field(default=None, max_length=1024, description="Message sent with each video")
    contact_name: Optional[str] = Field(default=None, max_length=100, description="Optional name saved for the recipient number(s)")
    as_document: Optional[bool] = Field(default=None, description="Force document (true) or playable video (false)")


class SaveWhatsAppContact(BaseModel):
    phone: str = Field(min_length=1, max_length=40)
    name: Optional[str] = Field(default=None, max_length=100)


class CancelWaiting(BaseModel):
    batch_id: Optional[str] = None


def _parse_timings(raw) -> Optional[dict]:
    """The per-stage seconds stored with a finished job (JSON text), or None."""
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _iso(epoch: float | None) -> Optional[str]:
    """An epoch timestamp as an ISO 8601 string, or None."""
    dt = from_epoch(epoch) if epoch else None
    return dt.isoformat() if dt is not None else None


def _parse_timeline(raw) -> Optional[list]:
    """The per-stage timestamps stored with a finished job (JSON text), or None."""
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(parsed, list):
        return None
    return [e for e in parsed if isinstance(e, dict) and isinstance(e.get("stage"), str)
            and isinstance(e.get("started_at"), str)]


def _waiting_entry(job: dict) -> dict:
    """The timeline's first entry: the job waiting from creation until it was claimed.

    A job that was never claimed is still waiting (finished_at is None); a
    cancelled job stopped waiting when it finished.
    """
    return {"stage": "waiting", "started_at": _iso(job.get("created")),
            "finished_at": _iso(job.get("started")) if job.get("started")
                         else (_iso(job.get("finished")) if job.get("finished") else None)}


def _job_public(job: dict, position: Optional[int] = None, progress: Optional[dict] = None,
                worker: Optional[int] = None) -> dict:
    out = {"id": job["id"], "batch_id": job["batch_id"], "upload_id": job["upload_id"], "filename": job["filename"],
           "media_kind": job.get("media_kind") or "video",
           "to": mask(job["to_number"]), "status": job["status"], "attempts": job["attempts"], "error": job["error"],
           "unconfirmed": bool(job["ambiguous"]), "sent_as": job["sent_as"], "message_id": job["message_id"], "note": job["note"],
           "timings": _parse_timings(job.get("timings")),
           "created_at": from_epoch(job["created"]).isoformat() if job["created"] else None,
           "finished_at": from_epoch(job["finished"]).isoformat() if job["finished"] else None}
    if position is not None:
        out["position"] = position
    if worker is not None:
        out["worker"] = worker
    # The timeline, most live first: the worker's in-progress recording, then
    # the one persisted at finish, then just the wait (queued / cancelled /
    # still starting). A finished job from before v32 has no stored timeline,
    # so the key stays absent and clients fall back to `timings`.
    live = progress.get("timeline") if progress and job["status"] == "sending" else None
    stored = _parse_timeline(job.get("timeline"))
    if live:
        out["timeline"] = live
    elif stored:
        out["timeline"] = stored
    elif job["status"] in ("queued", "sending", "cancelled"):
        out["timeline"] = [_waiting_entry(job)]
    if job["status"] == "sending":
        out["progress"] = _progress_public(progress)
    return out


def _progress_public(p: Optional[dict]) -> dict:
    """{stage, fraction, done, total, timeline?}: stage is checking / converting / uploading / fetching / sending / done;
    done/total are bytes for uploading (0/0 when the stage has no byte count, a conversion, or WAHA
    downloading the file itself)."""
    if not p:
        return {"stage": "starting", "fraction": None, "done": 0, "total": 0}
    done, total = p.get("done") or 0, p.get("total") or 0
    out = {"stage": p["stage"], "fraction": round(min(1.0, done / total), 3) if total else None,
           "done": done, "total": total}
    timeline = p.get("timeline")
    if timeline:
        out["timeline"] = [dict(e) for e in timeline]
    return out


def _track_progress(app: FastAPI, jid: int, stage: str, done: int = 0, total: int = 0,
                    *, created: float | None = None) -> None:
    """Record a stage change (with timestamp) in a job's live timeline.

    Runs in the sending thread: the entry is a plain dict, and stage changes
    are the only moments that grow the timeline, so a reader can only ever
    see a complete entry list. The timeline starts at the job's creation
    ("waiting", from `created`) and the first real stage closes it, so the
    entries are contiguous: each stage starts when the previous one ended.
    Stage changes notify the SSE stream at once; byte progress is throttled
    to ~4 notifications a second (the stream coalesces anyway — a snapshot
    is built at flush time, so a skipped notification can never lose an update).
    """
    now = time.time()
    entry = app.state.wa_progress.get(jid)
    if entry is None:
        timeline = []
        if created is not None:
            timeline.append({"stage": "waiting", "started_at": _iso(created), "finished_at": None})
        if timeline:
            timeline[-1]["finished_at"] = _iso(now)          # the wait ends when work starts
        timeline.append({"stage": stage, "started_at": _iso(now), "finished_at": None})
        app.state.wa_progress[jid] = {"stage": stage, "done": done, "total": total, "timeline": timeline}
        _notify_queue_changed(app, force=True)
        return
    changed = entry["stage"] != stage
    if changed:
        tl = entry["timeline"]
        if tl and tl[-1]["finished_at"] is None:
            tl[-1]["finished_at"] = _iso(now)
        tl.append({"stage": stage, "started_at": _iso(now), "finished_at": None})
        entry["stage"] = stage
    entry["done"] = done
    entry["total"] = total
    _notify_queue_changed(app, force=changed)


def _finish_timeline(app: FastAPI, jid: int) -> Optional[list]:
    """Close the live timeline for a job that just finished; returns a copy (or None).

    The open entry ends now. Called by the worker before `q.finish`, so the
    stored timeline covers waiting through the last stage reached.
    """
    entry = app.state.wa_progress.get(jid)
    if not entry:
        return None
    tl = entry.get("timeline") or []
    if tl and tl[-1]["finished_at"] is None:
        tl[-1]["finished_at"] = _iso(time.time())
    return [dict(e) for e in tl] if tl else None


def _notify_queue_changed(app: FastAPI, *, force: bool = False) -> None:
    """Wake the SSE stream's subscribers (best-effort, never blocks the caller).

    Called from worker threads too, so the wake-up goes through the event
    loop's thread-safe path. At most one wake-up per ~250 ms unless forced:
    the stream builds its snapshot at flush time, so coalescing can never
    lose an update — a subscriber always gets the latest state.
    """
    loop = getattr(app.state, "wa_loop", None)
    if loop is None or loop.is_closed():
        return
    now = time.monotonic()
    if not force and now - app.state.wa_last_notify < 0.25:
        return
    app.state.wa_last_notify = now
    for watcher in list(app.state.wa_queue_watchers):
        try:
            loop.call_soon_threadsafe(watcher.put_nowait, "queue")
        except RuntimeError:
            pass


def _notify_log(app: FastAPI) -> None:
    """Wake the SSE stream's subscribers that new log lines arrived (best-effort)."""
    loop = getattr(app.state, "wa_loop", None)
    if loop is None or loop.is_closed():
        return
    for watcher in list(app.state.wa_queue_watchers):
        try:
            loop.call_soon_threadsafe(watcher.put_nowait, "log")
        except RuntimeError:
            pass


def _sse(event: str, data) -> str:
    """One Server-Sent Events frame (single-line JSON payload)."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _queue(request: Request) -> SendQueue:
    q = request.app.state.wa_queue
    if q is None:
        raise HTTPException(503, "WhatsApp is not enabled: set VIDEO_UPLOAD_WHATSAPP=1 (and VIDEO_UPLOAD_WAHA_URL for WAHA)")
    return q


@router.get("/whatsapp/contacts", dependencies=read_only)
async def whatsapp_contacts(request: Request):
    """Saved WhatsApp recipients. Full numbers are returned only to the authenticated dashboard."""
    q = _queue(request)
    rows = await asyncio.to_thread(q.list_contacts, 300)
    return {"contacts": [{"phone": row["phone_number"], "name": row["name"]} for row in rows]}


@router.post("/whatsapp/contacts", dependencies=master_only)
async def whatsapp_save_contact(body: SaveWhatsAppContact, request: Request):
    q = _queue(request)
    try:
        phone = normalize_phone(body.phone, _settings(request).whatsapp_country_code)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    row = await asyncio.to_thread(q.save_contact, phone, body.name)
    return {"phone": row["phone_number"], "name": row["name"]}


@router.delete("/whatsapp/contacts/{phone:path}", dependencies=master_only)
async def whatsapp_delete_contact(phone: str, request: Request):
    """Remove a saved WhatsApp recipient (the Contacts page)."""
    q = _queue(request)
    try:
        normalized = normalize_phone(phone, _settings(request).whatsapp_country_code)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    deleted = await asyncio.to_thread(q.delete_contact, normalized)
    return {"deleted": deleted, "phone": normalized}


@router.post("/whatsapp/send-text", dependencies=master_only)
async def whatsapp_send_text(body: SendText, request: Request):
    """Send a plain text message to a phone, a group, or a LID — sent at once, not queued.

    `to` is a phone number (country code, optional @c.us suffix), a group id (…@g.us, dashed form
    allowed), or a LID (…@lid). Groups and LIDs pass through as the chatId unchanged. Text is at
    most 20000 characters. Works on both backends (WAHA and Neonize). 400 for a bad number or
    empty text, 422 for a number that is not on WhatsApp, 502 when the send fails.
    """
    wa = request.app.state.whatsapp
    if wa is None:
        raise HTTPException(503, "WhatsApp is not enabled: set VIDEO_UPLOAD_WHATSAPP=1 (and VIDEO_UPLOAD_WAHA_URL for WAHA)")
    settings = _settings(request)
    try:
        chat_id, is_phone = _resolve_text_chat_id(body.to, settings)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not body.text.strip():
        raise HTTPException(400, "The message text is empty")
    try:
        result = await asyncio.to_thread(wa.send_text, chat_id, body.text)
    except WhatsAppError as exc:
        raise HTTPException(exc.status, exc.message) from exc
    return {"message_id": result["message_id"],
            "to": mask(result["to"][:-len("@c.us")]) if is_phone else result["to"]}


@router.get("/whatsapp/groups", dependencies=read_only)
async def whatsapp_groups(request: Request):
    """The WhatsApp groups this account is in, as {"groups": [{"id", "name"}]}. Works on both backends."""
    wa = request.app.state.whatsapp
    if wa is None:
        raise HTTPException(503, "WhatsApp is not enabled on this server")
    try:
        groups = await asyncio.to_thread(wa.list_groups)
    except WhatsAppError as exc:
        raise HTTPException(exc.status, exc.message) from exc
    return {"groups": groups}


@router.post("/whatsapp/send", status_code=202, dependencies=master_only)
async def whatsapp_send_batch(body: SendBatch, request: Request):
    """Queue videos for WhatsApp: any number of videos to one or several numbers, in ONE request.

    Nothing is sent inside this request. Jobs are sent by `whatsapp_workers` background workers
    (default 3 on WAHA, 1 on Neonize): different numbers in parallel, one person's videos in order.
    Watch them with GET /api/v1/whatsapp/queue. The request is all-or-nothing: if any number or video is invalid, nothing is queued.
    """
    q = _queue(request)
    settings = _settings(request)
    numbers: List[str] = []
    for raw in ([body.to] if isinstance(body.to, str) else body.to):
        try:
            n = normalize_phone(raw, settings.whatsapp_country_code)
        except ValueError as exc:
            raise HTTPException(400, f"{raw!r}: {exc}") from exc
        if n not in numbers:
            numbers.append(n)
    ids = list(dict.fromkeys(body.video_ids))
    if not numbers or not ids:
        raise HTTPException(400, "Give at least one number in 'to' and one id in 'video_ids'")
    if len(numbers) * len(ids) > settings.whatsapp_batch_max:
        raise HTTPException(400, f"Too many sends in one request ({len(numbers)} numbers x {len(ids)} videos); "
                                 f"the limit is {settings.whatsapp_batch_max}")
    videos = {}
    unknown, too_big = [], []
    for vid in ids:
        entry = await asyncio.to_thread(storage.load_registry_entry, settings, vid)
        path = settings.final_dir / entry.stored_as if entry is not None else None
        if entry is None or entry.stored_as != Path(entry.stored_as).name or not path.is_file() or path.is_symlink():
            unknown.append(vid)
            continue
        if path.stat().st_size > settings.whatsapp_max_bytes:
            too_big.append(entry.filename)
        videos[vid] = entry
    if unknown:
        raise HTTPException(404, f"Unknown video id(s): {', '.join(unknown)}. Nothing was queued.")
    if too_big:
        raise HTTPException(413, f"Larger than {settings.whatsapp_max_bytes // (1024 * 1024)} MB, the WhatsApp limit set on this "
                                 f"server: {', '.join(too_big)}. Nothing was queued.")
    # The SQLite queue is durable; keep a separate contacts table so numbers remain available
    # even after old send jobs are purged. A name is optional.
    for n in numbers:
        await asyncio.to_thread(q.save_contact, n, body.contact_name)
    batch_id = secrets.token_hex(6)
    items = [{"to": n, "upload_id": vid, "filename": videos[vid].filename, "caption": body.caption or None,
              "as_document": body.as_document} for n in numbers for vid in ids]
    added = await asyncio.to_thread(q.enqueue, batch_id, items)
    wake = request.app.state.wa_wake
    if wake is not None:
        wake.set()
    _notify_queue_changed(request.app, force=True)   # new jobs: the stream's subscribers get them at once
    # Start the conversion now, while the job waits for a worker: by the time
    # a worker picks it up, the WhatsApp-ready copy is usually already built.
    if settings.whatsapp_prewarm:
        for vid in dict.fromkeys(ids):
            _spawn(request.app, _prewarm_video(request.app, vid))
    wa = request.app.state.whatsapp
    return {"batch_id": batch_id, "queued": sum(1 for _, dup in added if not dup),
            "duplicates": sum(1 for _, dup in added if dup),
            "whatsapp": ("connected" if wa.connected else wa.state),
            "jobs": [{**_job_public(job), "duplicate": dup} for job, dup in added]}


async def _queue_payload(app: FastAPI, *, status: Optional[str] = None, batch_id: Optional[str] = None,
                       limit: int = 100, offset: int = 0) -> dict:
    """The GET /api/v1/whatsapp/queue payload; the REST endpoint and the SSE stream share it."""
    q = app.state.wa_queue
    jobs = await asyncio.to_thread(q.list, status, batch_id, limit, offset)
    waiting = [j["id"] for j in await asyncio.to_thread(q.list, "queued", None, 500, 0)][::-1]
    pos = {jid: i + 1 for i, jid in enumerate(waiting)}
    wa = app.state.whatsapp
    return {"counts": await asyncio.to_thread(q.counts), "paused": not wa.connected,
            "user_paused": bool(app.state.wa_paused), "workers": max(1, app.state.settings.whatsapp_workers),
            "parallel_same_number": bool(app.state.settings.whatsapp_parallel_same_number),
            "whatsapp": ("connected" if wa.connected else wa.state),
            "jobs": [_job_public(j, pos.get(j["id"]), app.state.wa_progress.get(j["id"]),
                                 app.state.wa_worker.get(j["id"])) for j in jobs]}


@router.get("/whatsapp/queue", dependencies=read_only)
async def whatsapp_queue(request: Request, status: Optional[str] = None, batch_id: Optional[str] = None,
                         limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    """Jobs, newest first, with counts per status. `paused` is true while WhatsApp is not connected;
    `user_paused` is true while the queue was paused from the dashboard."""
    _queue(request)
    if status is not None and status not in ("queued", "sending", "sent", "failed", "unconfirmed", "cancelled"):
        raise HTTPException(400, "status must be queued, sending, sent, failed, unconfirmed or cancelled")
    return await _queue_payload(request.app, status=status, batch_id=batch_id, limit=limit, offset=offset)


async def _queue_event_stream(app: FastAPI, is_disconnected) -> AsyncIterator[str]:
    """The GET /api/v1/whatsapp/queue/stream event source: a snapshot on connect, then
    a `queue` event whenever a job changes and a `log` event for new log lines.

    Updates are coalesced to at most one snapshot per ~0.3 s per client and
    a `: ping` heartbeat goes out every 15 s, so a slow subscriber gets the
    latest snapshot, never a backlog. `is_disconnected` is the request's own
    check, passed in so the stream is testable without an HTTP client.
    """
    watcher: asyncio.Queue = asyncio.Queue()
    app.state.wa_queue_watchers.add(watcher)
    buffer: LogRingBuffer = app.state.wa_log_buffer
    last_seq = buffer.last_seq()          # only log lines written after this connection
    last_flush = time.monotonic()
    last_heartbeat = last_flush
    dirty = False
    try:
        yield _sse("queue", await _queue_payload(app))
        last_flush = time.monotonic()
        while True:
            if await is_disconnected():
                break
            timeout = 15.0
            if dirty:
                timeout = min(15.0, max(0.05, 0.3 - (time.monotonic() - last_flush)))
            try:
                first = await asyncio.wait_for(watcher.get(), timeout=timeout)
                markers = {first}
                while True:
                    try:
                        markers.add(watcher.get_nowait())
                    except asyncio.QueueEmpty:
                        break
                if "queue" in markers:
                    dirty = True
                if "log" in markers:
                    pairs, _ = buffer.entries(since_seq=last_seq, limit=100)
                    if pairs:
                        last_seq = pairs[-1][0]
                        yield _sse("log", {"logs": [e for _, e in pairs]})
            except asyncio.TimeoutError:
                pass
            now = time.monotonic()
            if dirty and now - last_flush >= 0.3:
                yield _sse("queue", await _queue_payload(app))
                dirty = False
                last_flush = now
            if now - last_heartbeat >= 15:
                yield ": ping\n\n"
                last_heartbeat = now
    finally:
        app.state.wa_queue_watchers.discard(watcher)


@router.get("/whatsapp/queue/stream", dependencies=read_only)
async def whatsapp_queue_stream(request: Request):
    """Live queue + logs as Server-Sent Events. Same payload as GET /api/v1/whatsapp/queue
    on every `queue` event; `log` events carry new log lines; `: ping` every 15 s."""
    _queue(request)
    return StreamingResponse(_queue_event_stream(request.app, request.is_disconnected),
                             media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/logs", dependencies=read_only)
async def server_logs(request: Request, limit: int = Query(200, ge=1, le=500),
                      level: Optional[str] = Query(None, description="That level and above: DEBUG, INFO, WARNING, ERROR, CRITICAL"),
                      logger: Optional[str] = Query(None, description="Only loggers whose name contains one of these, comma-separated, case-insensitive (e.g. whatsapp)")):
    """Recent server log lines, newest last. The in-memory buffer starts empty
    at server start — logs from before the restart live only in the terminal."""
    min_level = None
    if level is not None:
        min_level = LOG_LEVELS.get(level.upper())
        if min_level is None:
            raise HTTPException(400, "level must be DEBUG, INFO, WARNING, ERROR or CRITICAL")
    substrings = tuple(s for s in (p.strip().lower() for p in logger.split(",")) if s) if logger else None
    pairs, total = request.app.state.wa_log_buffer.entries(limit=limit, min_level=min_level,
                                                           logger_substrings=substrings)
    return {"logs": [e for _, e in pairs], "total": total}


@router.get("/whatsapp/jobs/{job_id}", dependencies=read_only)
async def whatsapp_job(job_id: int, request: Request):
    q = _queue(request)
    job = await asyncio.to_thread(q.get, job_id)
    if job is None:
        raise HTTPException(404, "Unknown job")
    return _job_public(job, await asyncio.to_thread(q.position, job_id), request.app.state.wa_progress.get(job_id),
                       request.app.state.wa_worker.get(job_id))


@router.post("/whatsapp/jobs/{job_id}/cancel", dependencies=master_only)
async def whatsapp_job_cancel(job_id: int, request: Request):
    """Cancel a job that is still waiting. One that is already being sent cannot be stopped (409)."""
    q = _queue(request)
    job = await asyncio.to_thread(q.get, job_id)
    if job is None:
        raise HTTPException(404, "Unknown job")
    if not await asyncio.to_thread(q.cancel, job_id):
        raise HTTPException(409, f"Only a waiting job can be cancelled; this one is {job['status']}")
    _notify_queue_changed(request.app, force=True)
    return _job_public(await asyncio.to_thread(q.get, job_id))


@router.post("/whatsapp/jobs/{job_id}/retry", dependencies=master_only)
async def whatsapp_job_retry(job_id: int, request: Request):
    """Queue a failed, unconfirmed or cancelled job again. For 'unconfirmed', check WhatsApp first: it may have arrived."""
    q = _queue(request)
    job = await asyncio.to_thread(q.get, job_id)
    if job is None:
        raise HTTPException(404, "Unknown job")
    if not await asyncio.to_thread(q.retry, job_id):
        raise HTTPException(409, f"Only a failed, unconfirmed or cancelled job can be retried; this one is {job['status']}")
    wa = request.app.state.whatsapp
    if wa is not None:                       # the number may have changed: re-check it instead of trusting the cache
        await asyncio.to_thread(wa.invalidate_number, job["to_number"])
    if request.app.state.wa_wake is not None:
        request.app.state.wa_wake.set()
    _notify_queue_changed(request.app, force=True)
    return _job_public(await asyncio.to_thread(q.get, job_id))


class PauseQueue(BaseModel):
    paused: bool = Field(description="True pauses the queue (sends in progress finish); false resumes it")


@router.post("/whatsapp/queue/pause", dependencies=master_only)
async def whatsapp_queue_pause(body: PauseQueue, request: Request):
    """Pause or resume the queue. Waiting jobs stay waiting; a send already in progress finishes."""
    _queue(request)
    request.app.state.wa_paused = bool(body.paused)
    if not body.paused and request.app.state.wa_wake is not None:
        request.app.state.wa_wake.set()
    _notify_queue_changed(request.app, force=True)
    return {"paused": bool(request.app.state.wa_paused), "workers": max(1, _settings(request).whatsapp_workers)}


@router.post("/whatsapp/queue/retry-failed", dependencies=master_only)
async def whatsapp_queue_retry_failed(request: Request):
    """Re-queue every failed job at once. Failed means nothing was sent, so this is safe;
    `unconfirmed` jobs are never included here — retry those one by one after checking WhatsApp."""
    q = _queue(request)
    failed = await asyncio.to_thread(q.list, "failed")
    n = await asyncio.to_thread(q.retry_many, ("failed",))
    if n:
        wa = request.app.state.whatsapp     # the numbers may have changed: re-check them instead of trusting the cache
        if wa is not None:
            for job in failed:
                await asyncio.to_thread(wa.invalidate_number, job["to_number"])
    if n and request.app.state.wa_wake is not None:
        request.app.state.wa_wake.set()
    if n:
        _notify_queue_changed(request.app, force=True)
    return {"retried": n}


@router.post("/whatsapp/queue/cancel", dependencies=master_only)
async def whatsapp_queue_cancel(request: Request, body: Optional[CancelWaiting] = None):
    """Cancel every job that is still waiting (optionally only one batch)."""
    q = _queue(request)
    n = await asyncio.to_thread(q.cancel_waiting, body.batch_id if body else None)
    if n:
        _notify_queue_changed(request.app, force=True)
    return {"cancelled": n}


QUEUE_IDLE_SECONDS = 2.0       # how often the worker looks for new jobs when nothing wakes it
QUEUE_OFFLINE_SECONDS = 3.0    # how often it re-checks the connection while WhatsApp is down


async def _whatsapp_worker(app: FastAPI, slot: int = 0) -> None:
    """One of `whatsapp_workers` workers. Jobs for a number that already has
    a send in progress are never claimed (see SendQueue.claim_next_available), so
    different numbers run in parallel while one person's videos stay in
    order. Never retries a send that may have gone out."""
    settings, q, wa = app.state.settings, app.state.wa_queue, app.state.whatsapp
    while True:
        if app.state.wa_paused:                  # paused from the dashboard: waiting jobs stay waiting
            await asyncio.sleep(QUEUE_IDLE_SECONDS)
            continue
        if not wa.connected:                     # jobs simply wait until WhatsApp is back
            await asyncio.sleep(QUEUE_OFFLINE_SECONDS)
            continue
        job = await asyncio.to_thread(q.claim_next_available, allow_same_number=settings.whatsapp_parallel_same_number)
        if job is None:
            # Several workers share one wake event; a clear here can only cost
            # at most QUEUE_IDLE_SECONDS before the next look, never a lost job.
            app.state.wa_wake.clear()
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(app.state.wa_wake.wait(), QUEUE_IDLE_SECONDS)
            continue
        try:
            app.state.wa_worker[job["id"]] = slot + 1
            _notify_queue_changed(app, force=True)      # status flipped to sending
            await _run_job(app, job)
        finally:
            app.state.wa_progress.pop(job["id"], None)
            app.state.wa_worker.pop(job["id"], None)
            _notify_queue_changed(app, force=True)       # finished (or requeued) — a fresh snapshot is due
        await asyncio.sleep(settings.whatsapp_queue_delay_seconds)


def render_caption(caption: Optional[str], *, name: Optional[str], filename: str) -> Optional[str]:
    """Fill the dispatcher's template variables before a job is sent.

    {name} is the saved contact's name for the recipient number, {filename} the
    file being sent. {price} has no source in the app (prices are not stored
    with videos), so it renders empty — type a price into the caption directly.
    Anything else in braces is left untouched.
    """
    if not caption:
        return caption
    return (caption.replace("{name}", name or "")
                   .replace("{filename}", filename or "")
                   .replace("{price}", ""))


async def _run_job(app: FastAPI, job: dict) -> None:
    settings, q, wa = app.state.settings, app.state.wa_queue, app.state.whatsapp
    jid = job["id"]
    if (job.get("media_kind") or "video") == "image":
        # An extracted frame: the file is the thumbnail itself, not a registered video.
        record = await asyncio.to_thread(extracts.get, settings, job["upload_id"])
        path = extracts.extract_path(settings, job["upload_id"], record["format"]) if record else None
        if record is None or path is None or not path.is_file() or path.is_symlink():
            await asyncio.to_thread(q.finish, jid, "failed", error="The image no longer exists. Nothing was sent.")
            return

        def progress(stage: str, done: int = 0, total: int = 0) -> None:        # runs in the sending thread
            _track_progress(app, jid, stage, done, total, created=job.get("created"))

        try:
            name = await asyncio.to_thread(q.get_contact, job["to_number"])
            caption = render_caption(job["caption"], name=name, filename=record["filename"])
            result = await asyncio.to_thread(wa.send_image, job["to_number"], path, caption,
                                             record["filename"], progress)
        except WhatsAppError as exc:
            if exc.status == 503 and not wa.connected:      # lost the connection before anything was sent: wait, do not fail
                await asyncio.to_thread(q.requeue, jid)
                await asyncio.sleep(QUEUE_OFFLINE_SECONDS)
                return
            await asyncio.to_thread(q.finish, jid, "unconfirmed" if exc.ambiguous else "failed", error=exc.message,
                                    ambiguous=exc.ambiguous, timeline=_finish_timeline(app, jid))
            return
        except Exception as exc:                            # unknown: assume it might have gone out
            log.exception("Unexpected error while sending job %s", jid)
            await asyncio.to_thread(q.finish, jid, "unconfirmed", error=f"Unexpected error: {exc.__class__.__name__}. "
                                    "It may have arrived: check WhatsApp before retrying.", ambiguous=True,
                                    timeline=_finish_timeline(app, jid))
            return
        await asyncio.to_thread(q.finish, jid, "sent", message_id=result["message_id"], sent_as="image",
                                note=result.get("note"), timings=result.get("timings"),
                                timeline=_finish_timeline(app, jid))
        return
    entry = await asyncio.to_thread(storage.load_registry_entry, settings, job["upload_id"])
    path = settings.final_dir / entry.stored_as if entry is not None else None
    if entry is None or entry.stored_as != Path(entry.stored_as).name or not path.is_file() or path.is_symlink():
        await asyncio.to_thread(q.finish, jid, "failed", error="The video no longer exists. Nothing was sent.")
        return
    as_document = None if job["as_document"] is None else bool(job["as_document"])

    def progress(stage: str, done: int = 0, total: int = 0) -> None:        # runs in the sending thread
        _track_progress(app, jid, stage, done, total, created=job.get("created"))

    try:
        name = await asyncio.to_thread(q.get_contact, job["to_number"])
        caption = render_caption(job["caption"], name=name, filename=entry.filename)
        result = await asyncio.to_thread(wa.send_video, job["to_number"], path, caption, entry.filename,
                                         as_document, _whatsapp_link(settings, job["upload_id"],
                                                                    _whatsapp_link_ttl(settings, entry)),
                                         progress)
    except WhatsAppError as exc:
        if exc.status == 503 and not wa.connected:      # lost the connection before anything was sent: wait, do not fail
            await asyncio.to_thread(q.requeue, jid)
            await asyncio.sleep(QUEUE_OFFLINE_SECONDS)
            return
        await asyncio.to_thread(q.finish, jid, "unconfirmed" if exc.ambiguous else "failed", error=exc.message,
                                ambiguous=exc.ambiguous, timeline=_finish_timeline(app, jid))
        return
    except Exception as exc:                            # unknown: assume it might have gone out
        log.exception("Unexpected error while sending job %s", jid)
        await asyncio.to_thread(q.finish, jid, "unconfirmed", error=f"Unexpected error: {exc.__class__.__name__}. "
                                "It may have arrived: check WhatsApp before retrying.", ambiguous=True,
                                timeline=_finish_timeline(app, jid))
        return
    await asyncio.to_thread(q.finish, jid, "sent", message_id=result["message_id"], sent_as=result["sent_as"],
                            note=result.get("note"), timings=result.get("timings"),
                            timeline=_finish_timeline(app, jid))
    await _record(app, "upsert", job["upload_id"],
                  {"last_whatsapp": {"at": utcnow(), "to": mask(result["to"]), "sent_as": result["sent_as"],
                                     "message_id": result["message_id"]}})

@router.get("/videos/{upload_id}/thumbnail", dependencies=read_only)
async def get_thumbnail(upload_id: str, request: Request):
    if not storage.valid_id(upload_id):
        raise HTTPException(404, "No thumbnail")
    path = storage.thumbnail_path(_settings(request), upload_id)
    if not path.is_file() or path.is_symlink():
        raise HTTPException(404, "No thumbnail")
    return FileResponse(path, media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})


@router.post("/videos/{upload_id}/thumbnail", dependencies=master_only)
async def regenerate_thumbnail(upload_id: str, request: Request,
                               at: Optional[float] = Query(None, ge=0, description="Seconds into the video")):
    """Cut the thumbnail again, optionally from a chosen moment."""
    settings = _settings(request)
    if await asyncio.to_thread(storage.load_registry_entry, settings, upload_id) is None:
        raise HTTPException(404, "Unknown video")
    async with _media_slots(request.app):
        fields = await asyncio.to_thread(_make_assets, settings, upload_id, at)
    await _record(request.app, "upsert", upload_id, fields)
    ready = fields.get("thumbnail_status") == "ready"
    return {"upload_id": upload_id, "thumbnail_status": fields.get("thumbnail_status"),
            **({"thumbnail_url": f"{API_PREFIX}/videos/{upload_id}/thumbnail"} if ready else {})}


# --------------------------------------------------------------------------- thumbnail extractor
#
# Cut frames from a finished video at chosen timestamps and send them to WhatsApp
# as photos, through the same queue and the same WhatsApp service as videos.
# Frames live in data/extracts/ with a JSON manifest (app/extracts.py); an image
# job in the queue carries media_kind="image" and the thumb id as its upload_id.

MAX_EXTRACT_TIMESTAMPS = 100


class ExtractThumbnails(BaseModel):
    timestamps: List[float] = Field(description="Seconds into the video, one frame per timestamp")
    format: str = Field(default="jpg", description="jpg, png or webp")
    quality: int = Field(default=90, ge=1, le=100, description="Image quality (jpg/webp); png ignores it")
    width: Optional[int] = Field(default=None, ge=16, le=4096, description="Scale the frame to this width (keeps aspect ratio unless height is given too)")
    height: Optional[int] = Field(default=None, ge=16, le=4096, description="Scale the frame to this height")


class SendImages(BaseModel):
    to: Union[str, List[str]] = Field(description="One number or a list of numbers, with country code")
    thumbnail_ids: List[str] = Field(description="Extracted frames to send, in this order")
    caption: Optional[str] = Field(default=None, max_length=1024, description="Message sent with each image")
    contact_name: Optional[str] = Field(default=None, max_length=100, description="Optional name saved for the recipient number(s)")


class PrimaryThumbnail(BaseModel):
    thumbnail_id: str = Field(description="An extracted frame of this video")


class ZipThumbnails(BaseModel):
    thumbnail_ids: List[str] = Field(description="Extracted frames to download as one ZIP")


def _extract_frames(settings: Settings, entry: storage.RegistryEntry, timestamps: List[float],
                    format: str, quality: int, width: Optional[int], height: Optional[int]) -> List[dict]:
    """Cut every frame (blocking, in a worker thread). Returns the new manifest records."""
    path = settings.final_dir / entry.stored_as
    props = media.probe(path, settings.ffprobe_path)
    duration = props.get("duration_seconds") or 0
    records = []
    for at in timestamps:
        moment = min(max(0.0, at), max(0.0, duration - 0.1)) if duration > 0 else max(0.0, at)
        thumb_id = extracts.new_id()
        dest = extracts.extract_path(settings, thumb_id, format)
        errors: list = []
        if not media.extract_frame(path, dest, moment, format=format, quality=quality, width=width, height=height,
                                   ffmpeg=settings.ffmpeg_path, timeout=120, errors=errors):
            raise ValueError(errors[-1] if errors else "ffmpeg could not cut a frame")
        info = media.probe(dest, settings.ffprobe_path)
        record = {"id": thumb_id, "upload_id": entry.upload_id, "filename": extracts.display_filename(entry.filename, moment, format),
                  "timestamp": round(moment, 3), "format": format,
                  "width": info.get("width"), "height": info.get("height"),
                  "size_bytes": dest.stat().st_size, "created": time.time()}
        extracts.add(settings, record)
        records.append(record)
    return records


@router.post("/videos/{upload_id}/extract", dependencies=master_only)
async def extract_thumbnails(upload_id: str, body: ExtractThumbnails, request: Request):
    """Cut frames from a video at the given timestamps. One request, up to 100 frames."""
    settings = _settings(request)
    entry = await asyncio.to_thread(storage.load_registry_entry, settings, upload_id)
    if entry is None:
        raise HTTPException(404, "Unknown video")
    if body.format not in ("jpg", "png", "webp"):
        raise HTTPException(400, "format must be jpg, png or webp")
    timestamps = sorted({round(float(t), 3) for t in body.timestamps if t is not None})
    if not timestamps or len(timestamps) > MAX_EXTRACT_TIMESTAMPS:
        raise HTTPException(400, f"Give 1 to {MAX_EXTRACT_TIMESTAMPS} timestamps")
    if any(t < 0 for t in timestamps):
        raise HTTPException(400, "Timestamps must be 0 or later")
    async with _media_slots(request.app):
        try:
            records = await asyncio.to_thread(_extract_frames, settings, entry, timestamps, body.format,
                                              body.quality, body.width, body.height)
        except ValueError as exc:
            raise HTTPException(422, f"Could not cut a frame: {exc}") from exc
    return {"upload_id": upload_id, "thumbnails": [extracts.public(r) for r in records]}


@router.get("/videos/{upload_id}/extracts", dependencies=read_only)
async def list_video_extracts(upload_id: str, request: Request):
    if await asyncio.to_thread(storage.load_registry_entry, _settings(request), upload_id) is None:
        raise HTTPException(404, "Unknown video")
    return {"upload_id": upload_id,
            "thumbnails": await asyncio.to_thread(extracts.list_all, _settings(request), upload_id)}


@router.get("/extracts", dependencies=read_only)
async def list_extracts(request: Request, upload_id: Optional[str] = None):
    return {"thumbnails": await asyncio.to_thread(extracts.list_all, _settings(request), upload_id)}


@router.get("/extracts/{thumb_id}", dependencies=read_only)
async def get_extract(thumb_id: str, request: Request):
    record = await asyncio.to_thread(extracts.get, _settings(request), thumb_id)
    if record is None:
        raise HTTPException(404, "No such thumbnail")
    path = extracts.extract_path(_settings(request), thumb_id, record["format"])
    if path is None or not path.is_file() or path.is_symlink():
        raise HTTPException(404, "No such thumbnail")
    return FileResponse(path, media_type=extracts.media_type(record["format"]),
                        headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})


@router.delete("/extracts/{thumb_id}", dependencies=master_only)
async def delete_extract(thumb_id: str, request: Request):
    record = await asyncio.to_thread(extracts.remove, _settings(request), thumb_id)
    if record is None:
        raise HTTPException(404, "No such thumbnail")
    return {"deleted": True, "id": thumb_id}


@router.post("/extracts/zip", dependencies=master_only)
async def zip_extracts(body: ZipThumbnails, request: Request):
    """Download extracted frames as one ZIP file."""
    settings = _settings(request)
    ids = list(dict.fromkeys(body.thumbnail_ids))
    if not ids or len(ids) > 200:
        raise HTTPException(400, "Give 1 to 200 thumbnail ids")
    records = []
    for tid in ids:
        record = await asyncio.to_thread(extracts.get, settings, tid)
        if record is None:
            raise HTTPException(404, f"Unknown thumbnail id: {tid}. Nothing was zipped.")
        path = extracts.extract_path(settings, tid, record["format"])
        if path is None or not path.is_file():
            raise HTTPException(404, f"Thumbnail file is missing: {tid}. Nothing was zipped.")
        records.append((record, path))
    import tempfile
    import zipfile
    from starlette.background import BackgroundTask
    tmp = tempfile.NamedTemporaryFile(prefix="thumbnails-", suffix=".zip", dir=settings.staging_dir, delete=False)
    tmp.close()
    try:
        with zipfile.ZipFile(tmp.name, "w", zipfile.ZIP_DEFLATED) as zf:
            for record, path in records:
                zf.write(path, arcname=record["filename"])
    except OSError as exc:
        Path(tmp.name).unlink(missing_ok=True)
        raise HTTPException(500, f"Could not build the ZIP: {exc}") from exc
    return FileResponse(tmp.name, media_type="application/zip", filename="thumbnails.zip",
                        background=BackgroundTask(Path(tmp.name).unlink, missing_ok=True))


@router.post("/videos/{upload_id}/primary-thumbnail", dependencies=master_only)
async def set_primary_thumbnail(upload_id: str, body: PrimaryThumbnail, request: Request):
    """Make an extracted frame the video's library thumbnail (re-cut as the 9:16 cover)."""
    settings = _settings(request)
    if await asyncio.to_thread(storage.load_registry_entry, settings, upload_id) is None:
        raise HTTPException(404, "Unknown video")
    record = await asyncio.to_thread(extracts.get, settings, body.thumbnail_id)
    if record is None or record.get("upload_id") != upload_id:
        raise HTTPException(404, "No such thumbnail for this video")
    path = extracts.extract_path(settings, body.thumbnail_id, record["format"])
    if path is None or not path.is_file():
        raise HTTPException(404, "Thumbnail file is missing")
    async with _media_slots(request.app):
        ok = await asyncio.to_thread(media.make_thumbnail, path, storage.thumbnail_path(settings, upload_id),
                                     width=settings.thumbnail_width, height=settings.thumbnail_height,
                                     ffmpeg=settings.ffmpeg_path)
    if not ok:
        raise HTTPException(422, "Could not cut the library thumbnail from this frame")
    await asyncio.to_thread(extracts.mark_primary, settings, body.thumbnail_id)
    await _record(request.app, "upsert", upload_id, {"thumbnail_status": "ready"})
    return {"upload_id": upload_id, "thumbnail_id": body.thumbnail_id,
            "thumbnail_url": f"{API_PREFIX}/videos/{upload_id}/thumbnail"}


@router.post("/whatsapp/send-images", status_code=202, dependencies=master_only)
async def whatsapp_send_images(body: SendImages, request: Request):
    """Queue extracted frames for WhatsApp: any number of images to one or several numbers, in ONE request.

    Nothing is sent inside this request. The same queue workers that send videos send the images
    (different numbers in parallel, one person's images in order), as real photos through
    `/api/sendImage` on WAHA. Watch them with GET /api/v1/whatsapp/queue. All-or-nothing: if any number
    or thumbnail is invalid, nothing is queued.
    """
    q = _queue(request)
    settings = _settings(request)
    numbers: List[str] = []
    for raw in ([body.to] if isinstance(body.to, str) else body.to):
        try:
            n = normalize_phone(raw, settings.whatsapp_country_code)
        except ValueError as exc:
            raise HTTPException(400, f"{raw!r}: {exc}") from exc
        if n not in numbers:
            numbers.append(n)
    ids = list(dict.fromkeys(body.thumbnail_ids))
    if not numbers or not ids:
        raise HTTPException(400, "Give at least one number in 'to' and one id in 'thumbnail_ids'")
    if len(numbers) * len(ids) > settings.whatsapp_image_batch_max:
        raise HTTPException(400, f"Too many sends in one request ({len(numbers)} numbers x {len(ids)} images); "
                                 f"the limit is {settings.whatsapp_image_batch_max}")
    thumbs = {}
    unknown = []
    for tid in ids:
        record = await asyncio.to_thread(extracts.get, settings, tid)
        path = extracts.extract_path(settings, tid, record["format"]) if record else None
        if record is None or path is None or not path.is_file() or path.is_symlink():
            unknown.append(tid)
            continue
        thumbs[tid] = (record, path)
    if unknown:
        raise HTTPException(404, f"Unknown thumbnail id(s): {', '.join(unknown)}. Nothing was queued.")
    for n in numbers:
        await asyncio.to_thread(q.save_contact, n, body.contact_name)
    batch_id = secrets.token_hex(6)
    items = [{"to": n, "upload_id": tid, "filename": thumbs[tid][0]["filename"], "caption": body.caption or None,
              "media_kind": "image", "media_path": str(thumbs[tid][1])} for n in numbers for tid in ids]
    added = await asyncio.to_thread(q.enqueue, batch_id, items)
    wake = request.app.state.wa_wake
    if wake is not None:
        wake.set()
    _notify_queue_changed(request.app, force=True)   # new jobs: the stream's subscribers get them at once
    wa = request.app.state.whatsapp
    return {"batch_id": batch_id, "queued": sum(1 for _, dup in added if not dup),
            "duplicates": sum(1 for _, dup in added if dup),
            "whatsapp": ("connected" if wa.connected else wa.state),
            "jobs": [{**_job_public(job), "duplicate": dup} for job, dup in added]}


# --------------------------------------------------------------------------- download / stream (server to server)
#
# Master key only. These routes are meant for your main server, which checks who
# may see a video and then streams it on. The reference is the `upload_id` the
# upload returned; it is only ever looked up in the registry, never used as a path.

CONTENT_TYPES = {
    ".mp4": "video/mp4", ".m4v": "video/x-m4v", ".mov": "video/quicktime",
    ".mkv": "video/x-matroska", ".webm": "video/webm", ".avi": "video/x-msvideo",
}
STREAM_CHUNK_BYTES = 1024 * 1024
UNSATISFIABLE = object()


def _content_type(filename: str) -> str:
    return CONTENT_TYPES.get(Path(filename).suffix.lower(), "application/octet-stream")


def _content_disposition(kind: str, filename: str) -> str:
    """`attachment`/`inline` header: an ASCII fallback plus the real name (RFC 5987)."""
    clean = re.sub(r'[\x00-\x1f\x7f"\\/]', "_", filename).strip() or "video"
    fallback = re.sub(r"[^A-Za-z0-9._ -]", "_", clean)
    return f"{kind}; filename=\"{fallback}\"; filename*=UTF-8''{quote(clean, safe='')}"


def _parse_range(header: str, size: int):
    """One satisfiable byte range as (start, end); UNSATISFIABLE; or None to ignore the header.

    Several ranges, other units and malformed values are ignored (the whole file is sent).
    """
    unit, _, spec = header.partition("=")
    if unit.strip().lower() != "bytes" or "," in spec:
        return None
    first, dash, last = spec.strip().partition("-")
    if not dash or not (first.isdigit() or first == "") or not (last.isdigit() or last == ""):
        return None
    if first == "":  # suffix range: the last N bytes
        if last == "" or int(last) == 0:
            return UNSATISFIABLE if last == "0" else None
        return max(size - int(last), 0), size - 1
    start = int(first)
    end = int(last) if last else size - 1
    if start >= size:
        return UNSATISFIABLE
    if end < start:
        return None
    return start, min(end, size - 1)


async def _iter_file(handle, start: int, length: int):
    """Yield `length` bytes from `start` in small chunks; memory use is one chunk.

    A file that turns out shorter than promised raises, so the connection is cut and
    the client sees a truncated download instead of silently getting a short file.
    """
    try:
        handle.seek(start)
        remaining = length
        while remaining > 0:
            data = await asyncio.to_thread(handle.read, min(STREAM_CHUNK_BYTES, remaining))
            if not data:
                raise OSError(f"video ended {remaining} bytes early")
            remaining -= len(data)
            yield data
    except OSError:
        log.exception("Failed while streaming a video")
        raise
    finally:
        handle.close()  # also runs when the client disconnects


async def _open_video(settings: Settings, upload_id: str):
    entry = await asyncio.to_thread(storage.load_registry_entry, settings, upload_id)
    if entry is None:  # bad id, unknown id, or an upload that never finished
        raise HTTPException(404, "Unknown video")
    try:
        handle, size = await asyncio.to_thread(storage.open_registered_video, settings, entry)
    except storage.UnsafeStoredPath as exc:
        log.warning("Refusing to serve %s: %s", upload_id, exc)
        raise HTTPException(404, "Unknown video") from exc
    except storage.VideoUnavailable as exc:
        raise HTTPException(410, str(exc)) from exc
    return entry, handle, size


@router.get("/videos/{upload_id}", dependencies=read_only)
async def video_info(upload_id: str, request: Request):
    """Metadata for a finished video (size, type, name). Useful to check a size limit before streaming."""
    entry, handle, size = await _open_video(_settings(request), upload_id)
    handle.close()
    return {
        "upload_id": entry.upload_id,
        "filename": entry.filename,
        "size": size,
        "content_type": _content_type(entry.filename),
        "sha256": entry.sha256,
        "completed_at": entry.completed_at,
    }


@router.head("/videos/{upload_id}/download", dependencies=[Depends(require_master_or_link)], include_in_schema=False)
@router.get("/videos/{upload_id}/download", dependencies=[Depends(require_master_or_link)])
async def download_video(
    upload_id: str,
    request: Request,
    disposition: Literal["attachment", "inline"] = "attachment",
    variant: Optional[Literal["whatsapp"]] = Query(None, description="`whatsapp`: the MP4 copy made for WhatsApp (exists after a send)"),
):
    """Stream a finished video. Supports HEAD and single `Range` requests (resume, seeking)."""
    settings = _settings(request)
    entry, handle, size = await _open_video(settings, upload_id)
    etag = f'"{entry.sha256}"'
    filename = entry.filename
    if variant == "whatsapp":                         # the converted copy WAHA is asked to download
        handle.close()
        copy = media.whatsapp_copy_path(settings.whatsapp_convert_dir, entry.stored_as)
        try:
            if copy.is_symlink() or not copy.is_file():
                raise OSError
            handle, size = open(copy, "rb"), copy.stat().st_size
        except OSError:
            raise HTTPException(404, "There is no WhatsApp copy of this video yet") from None
        etag, filename = f'"{entry.sha256}-wa"', Path(entry.filename).stem + ".mp4"

    if settings.accel_redirect_prefix:
        # Let the reverse proxy serve the bytes (nginx X-Accel-Redirect /
        # Apache X-Sendfile): authorization already happened in the
        # dependency above, and the proxy only serves the internal path it is
        # told. Range requests are the proxy's job from here on.
        handle.close()
        if variant == "whatsapp":
            internal = f"{settings.accel_redirect_prefix}/whatsapp/convert/{Path(entry.stored_as).stem}.wa.mp4"
        else:
            internal = f"{settings.accel_redirect_prefix}/videos/{entry.stored_as}"
        return Response(status_code=200, headers={
            "Content-Disposition": _content_disposition(disposition, filename),
            "Accept-Ranges": "bytes",
            "ETag": etag,
            "Cache-Control": "private, no-store",
            "Content-Type": _content_type(filename),
            "X-Accel-Redirect": internal,
        })

    range_header = request.headers.get("range")
    if_range = request.headers.get("if-range")
    if range_header and if_range and if_range.strip() != etag:
        range_header = None  # the caller's copy is stale: send the whole file

    start, end, status = 0, size - 1, 200
    if range_header:
        parsed = _parse_range(range_header, size)
        if parsed is UNSATISFIABLE:
            handle.close()
            raise HTTPException(416, "Range not satisfiable", headers={"Content-Range": f"bytes */{size}"})
        if parsed is not None:
            (start, end), status = parsed, 206
    length = end - start + 1

    headers = {
        "Content-Length": str(length),
        "Content-Disposition": _content_disposition(disposition, filename),
        "Accept-Ranges": "bytes",
        "ETag": etag,
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
    }
    if status == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    content_type = _content_type(filename)

    if request.method == "HEAD":
        handle.close()
        return Response(status_code=status, headers={**headers, "Content-Type": content_type})
    return StreamingResponse(
        _iter_file(handle, start, length), status_code=status, headers=headers, media_type=content_type
    )


# --------------------------------------------------------------------------- legacy redirects (v40)
#
# Before v40 the API lived at the server root (/uploads, /videos,
# /whatsapp/send, ...) and the pages at /v1/front-end/*. Existing clients
# (the 41 Real Estate app) and signed links already handed to WAHA still
# use those paths, so they answer 308 to the new locations. 308 preserves
# the method and body, and the query string (a signed link's signature)
# rides along unchanged; HEAD and the SSE stream path redirect the same
# way. Controlled by VIDEO_UPLOAD_LEGACY_REDIRECTS (default on); the
# redirects are removed one release after the real-estate app moves to
# /api/v1.

_LEGACY_PAGE_REDIRECTS = {
    "/v1/front-end/dashboard": "/dashboard",
    "/v1/front-end/upload": "/upload",
    "/v1/front-end/whatsapp": "/whatsapp",
    "/v1/front-end/lumenstudio": "/lumenstudio",
}


def _legacy_api_patterns() -> list:
    """Regexes for the pre-v40 root API paths, derived from the router itself
    so the redirect table can never drift from the real routes. Only known
    legacy paths redirect; anything else 404s as before. Bare /whatsapp is
    the setup page now and deliberately matches nothing here."""
    patterns = []
    seen = set()
    for route in router.routes:
        path = getattr(route, "path", "")
        if not path.startswith(API_PREFIX + "/"):
            continue
        legacy = path[len(API_PREFIX):]
        if legacy in seen:
            continue
        seen.add(legacy)
        regex = re.sub(r"\{[^}:]+:path\}", r".+", legacy)
        regex = re.sub(r"\{[^}]+\}", r"[^/]+", regex)
        patterns.append(re.compile(regex))
    return patterns


class _LegacyRedirectMiddleware:
    """308 the pre-v40 paths to their new homes (see above). Pure ASGI, so
    streaming responses (the SSE queue stream) pass through untouched."""

    def __init__(self, app):
        self.app = app
        self.patterns = _legacy_api_patterns()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            path = scope["path"]
            target = _LEGACY_PAGE_REDIRECTS.get(path)
            if target is None and any(p.fullmatch(path) for p in self.patterns):
                target = API_PREFIX + path
            if target is not None:
                query = scope.get("query_string", b"").decode("latin-1")
                location = target + (f"?{query}" if query else "")
                await send({"type": "http.response.start", "status": 308,
                            "headers": [(b"location", location.encode("latin-1")),
                                        (b"content-length", b"0")]})
                await send({"type": "http.response.body", "body": b""})
                return
        await self.app(scope, receive, send)


# --------------------------------------------------------------------------- app factory


def reconcile(settings: Settings, catalog: Catalog) -> list[str]:
    """Bring the catalogue in line with the disk (blocking). Returns ids that still need a thumbnail.

    Covers videos uploaded before the catalogue existed, writes lost while MongoDB was down,
    and uploads that vanished (stale cleanup, crash) while still marked `uploading`.
    """
    catalog.ensure_indexes()
    try:
        filled = catalog.backfill_search_fields()
    except Exception:
        # Search still works for videos uploaded or renamed after v30; the
        # old ones stay unsearchable until a later start fills them in.
        log.warning("Search backfill failed; videos uploaded before v30 stay unsearchable until a later start",
                    exc_info=True)
    else:
        if filled:
            log.info("Filled search fields for %d video(s) from before v30", filled)
    live: set[str] = set()
    for record in storage.iter_records(settings):
        if record.status == "uploading":
            live.add(record.upload_id)
            catalog.upsert(record.upload_id,
                           {"filename": record.filename, "size": record.size, "status": "uploading"},
                           {"title": record.filename, "created_at": from_epoch(record.created_at),
                            "content_type": _content_type(record.filename)})
    need: list[str] = []
    for entry in storage.iter_registry(settings):
        doc = catalog.get(entry.upload_id)
        if doc is None or doc.get("status") != "complete":
            catalog.upsert(entry.upload_id,
                           {"filename": entry.filename, "size": entry.size, "status": "complete",
                            "stored_as": entry.stored_as, "sha256": entry.sha256,
                            "completed_at": from_epoch(entry.completed_at),
                            "content_type": _content_type(entry.filename)},
                           {"title": entry.filename, "created_at": from_epoch(entry.completed_at)})
            doc = catalog.get(entry.upload_id) or {}
        status = doc.get("thumbnail_status")
        # Never processed, interrupted ("pending"), ffmpeg has been installed since ("unavailable"),
        # or marked ready but the image is gone.
        if (status in (None, "pending")
                or (status == "unavailable" and media.available(settings.ffmpeg_path))
                or (status == "ready" and not storage.thumbnail_path(settings, entry.upload_id).is_file())):
            need.append(entry.upload_id)
    for upload_id in catalog.ids_with_status("uploading"):
        if upload_id not in live:
            catalog.set_status(upload_id, "expired")
    return need


async def _reconcile_until_done(app: FastAPI) -> None:
    catalog: Optional[Catalog] = app.state.catalog
    if catalog is None or app.state.reconciling:
        return
    app.state.reconciling = True
    try:
        while True:
            try:
                need = await asyncio.to_thread(reconcile, app.state.settings, catalog)
                app.state.catalog_down_until = 0.0
                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Catalogue is unreachable (%s); retrying in %d s. Uploads are unaffected.",
                            str(exc)[:120], CATALOG_RETRY_SECONDS)
                app.state.catalog_down_until = time.monotonic() + CATALOG_RETRY_SECONDS
                await asyncio.sleep(CATALOG_RETRY_SECONDS)
    finally:
        app.state.reconciling = False
    if need:
        log.info("Creating thumbnails for %d video(s)", len(need))
    for upload_id in need:
        await _process_video(app, upload_id)


def create_app(settings: Optional[Settings] = None, catalog: Optional[Catalog] = None,
               whatsapp: Optional[WhatsAppService] = None) -> FastAPI:
    settings = settings or load_settings()
    if whatsapp is None and settings.whatsapp_enabled:
        whatsapp = WhatsAppService(settings)
    catalog = catalog if catalog is not None else Catalog.from_settings(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.wa_loop = asyncio.get_running_loop()
        # Capture the app's own logs ("video_upload" and its children) into
        # the ring buffer for GET /api/v1/logs and the SSE stream. Attached here and
        # detached on shutdown, so test apps do not accumulate handlers.
        # uvicorn's default logging leaves the root at WARNING, which would
        # drop every INFO line before it reaches the buffer (most WhatsApp
        # activity is logged at INFO); pin this logger to INFO so the buffer
        # — and the logs panel — actually see it. The terminal is unaffected:
        # it only prints what the root handlers print.
        _logger = logging.getLogger("video_upload")
        _logger.setLevel(logging.INFO)
        _buffer = app.state.wa_log_buffer
        _buffer.set_notify(lambda entry: _notify_log(app))
        if _buffer not in _logger.handlers:
            _logger.addHandler(_buffer)
        storage.ensure_dirs(settings)
        restored = await asyncio.to_thread(storage.backfill_registry, settings)
        if restored:
            log.info("Registered %d finished upload(s) that predate the registry", restored)
        orphans = await asyncio.to_thread(storage.unregistered_files, settings)
        if orphans:
            log.warning("%d file(s) in videos/ are not in the registry and cannot be downloaded: %s",
                        len(orphans), ", ".join(orphans[:5]) + (" ..." if len(orphans) > 5 else ""))
        if settings.api_key is None:
            log.warning("VIDEO_UPLOAD_API_KEY is not set: the API is open to everyone on the network")
        elif settings.link_secret is None:
            log.warning("VIDEO_UPLOAD_LINK_SECRET is not set: download links are signed with the master API key; "
                        "set a separate link secret so a leaked link cannot expose it")
        if not storage.same_filesystem(settings):
            log.warning("staging and videos directories are on different filesystems; "
                        "finishing an upload will copy the file instead of renaming it")
        def expired(upload_id: str) -> None:
            if catalog is not None:
                try:
                    catalog.set_status(upload_id, "expired")
                except Exception:
                    log.warning("Catalogue write failed for expired upload %s", upload_id)

        for name, program in (("ffmpeg", settings.ffmpeg_path), ("ffprobe", settings.ffprobe_path)):
            if not media.available(program):
                log.warning("%s was not found (looked for %r): thumbnails and video details are disabled. "
                            "Install it and restart, or set VIDEO_UPLOAD_%s to its full path.",
                            name, program, name.upper())
        if whatsapp is not None:
            # Keep watching the WAHA session after the login attempt ends, so the
            # app notices a scan done another way (or a session that appears later).
            whatsapp.start_monitor()
            # Log in to WhatsApp in the background: the server starts serving
            # immediately, and the QR code is on the setup page while the login
            # waits for a scan. Blocking start-up here used to hide the only
            # way to see the code — the page does not serve until start-up ends.
            async def _startup_login() -> None:
                ok = await asyncio.to_thread(whatsapp.login, terminal_qr=False)
                if not ok:
                    log.warning("Starting WITHOUT WhatsApp (%s). Uploads and downloads work; sending is disabled. "
                                "Open the Connect WhatsApp page to link it — the server notices within seconds.",
                                whatsapp.error)
            if settings.whatsapp_required:
                # Explicit opt-in to fail fast: wait for the login before serving.
                ok = await asyncio.to_thread(whatsapp.login, terminal_qr=False)
                if not ok:
                    raise RuntimeError(f"WhatsApp login failed and VIDEO_UPLOAD_WHATSAPP_REQUIRED is set: {whatsapp.error}")
            else:
                _spawn(app, _startup_login())
        task = asyncio.create_task(cleanup_loop(settings, app.state.locks, app.state.hashers, expired,
                                                wa_queue=app.state.wa_queue))
        _spawn(app, _reconcile_until_done(app))
        lost_tiktok = await asyncio.to_thread(app.state.tiktok_batches.recover)
        if lost_tiktok:
            log.info("%d TikTok download(s) were interrupted by the last shutdown and are queued again.",
                     lost_tiktok)
        app.state.tiktok_wake = asyncio.Event()        # created inside the running loop (Python 3.9)
        _spawn(app, _tiktok_worker(app))
        workers = []
        if whatsapp is not None and app.state.wa_queue is not None:
            lost = await asyncio.to_thread(app.state.wa_queue.recover)
            if lost:
                log.warning("%d WhatsApp send(s) were interrupted by the last shutdown and are marked 'unconfirmed': "
                            "check WhatsApp, then retry them from the dashboard if they did not arrive.", lost)
            await asyncio.to_thread(app.state.wa_queue.purge)
            await asyncio.to_thread(purge_orphaned_copies, settings)
            app.state.wa_wake = asyncio.Event()           # created inside the running loop (Python 3.9)
            workers = [asyncio.create_task(_whatsapp_worker(app, i))
                       for i in range(max(1, settings.whatsapp_workers))]
            log.info("WhatsApp queue: %d worker(s) sending in parallel (different numbers at once, "
                     "one person's videos in order)", len(workers))
        try:
            yield
        finally:
            for t in [*workers, task, *app.state.tasks]:
                if t is not None:
                    t.cancel()
            for t in [*workers, task, *app.state.tasks]:
                if t is not None:
                    with suppress(asyncio.CancelledError, Exception):
                        await t
            if whatsapp is not None:
                await asyncio.to_thread(whatsapp.stop)
            _buffer.set_notify(None)
            _logger.removeHandler(_buffer)

    app = FastAPI(title="Local video upload API", version="1.0.0", lifespan=lifespan,
                  docs_url=None if settings.disable_docs else f"{API_PREFIX}/docs",
                  redoc_url=None if settings.disable_docs else f"{API_PREFIX}/redoc",
                  openapi_url=None if settings.disable_docs else f"{API_PREFIX}/openapi.json",
                  swagger_ui_oauth2_redirect_url=f"{API_PREFIX}/docs/oauth2-redirect")
    app.state.settings = settings
    app.state.locks = {}
    app.state.auth_limiter = AuthRateLimiter()
    app.state.hashers = {}  # upload_id -> running SHA-256 (single worker only)
    app.state.catalog = catalog
    app.state.whatsapp = whatsapp
    app.state.whatsapp_lock = None
    app.state.wa_queue = SendQueue(settings.whatsapp_queue_path) if whatsapp is not None else None
    app.state.wa_wake = None
    app.state.wa_paused = False                    # paused from the dashboard (POST /api/v1/whatsapp/queue/pause)
    app.state.wa_progress = {}                         # job id -> {stage, done, total, timeline} while it is being sent
    app.state.wa_worker = {}                           # job id -> worker number (1-based) while it is being sent
    app.state.wa_log_buffer = LogRingBuffer()          # recent log lines, for GET /api/v1/logs and the SSE stream
    app.state.wa_queue_watchers = set()                # asyncio.Queue per SSE subscriber (markers only)
    app.state.wa_loop = None                           # running loop, set in lifespan (for thread-safe wake-ups)
    app.state.wa_last_notify = 0.0                     # monotonic time of the last stream wake-up
    app.state.link_jobs = {}                           # link-download id -> job dict (in-memory only)
    app.state.link_lock = None  # created on first use, inside the running event loop (Python 3.9 binds it at creation)
    app.state.tiktok_batches = TikTokBatches(settings.tiktok_batches_path)
    app.state.tiktok_wake = None  # created in lifespan, inside the running loop (Python 3.9)
    app.state.wa_login_task = None   # the background login from POST /api/v1/whatsapp/connect, while it runs
    app.state.catalog_down_until = 0.0   # monotonic time before which MongoDB is not asked
    app.state.reconciling = False
    app.state.tasks = set()
    app.state.media_slots = None  # created on first use, inside the running event loop (Python 3.9 binds it at creation)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_origins),
            allow_methods=["GET", "POST", "PATCH", "DELETE"],
            allow_headers=["X-Upload-Token", "X-API-Key", "Upload-Offset", "Content-Type"],
            expose_headers=["Upload-Offset"],
        )
    app.include_router(router)
    if settings.legacy_redirects:
        app.add_middleware(_LegacyRedirectMiddleware)

    @app.middleware("http")
    async def _security_headers(request: Request, call_next):
        """X-Content-Type-Options / X-Frame-Options / Referrer-Policy on every response."""
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    @app.get("/health")
    @app.get(f"{API_PREFIX}/health")
    async def health(request: Request):
        if settings.api_key is not None:
            supplied = request.headers.get("x-api-key")
            if not _is_master(request, supplied) and not _is_readonly(request, supplied):
                # Unauthenticated callers learn nothing but that the server is up.
                return {"status": "ok"}
        free = await asyncio.to_thread(storage.free_bytes, settings)
        # auth_required lets the upload page know whether to ask for the API key.
        return {"status": "ok", "free_bytes": free, "auth_required": settings.api_key is not None,
                "ffmpeg": media.available(settings.ffmpeg_path), "ffprobe": media.available(settings.ffprobe_path),
                "catalogue": app.state.catalog is not None,
                "whatsapp": whatsapp.state if whatsapp is not None else "disabled"}

    @app.get("/", include_in_schema=False)
    async def root_page():
        # 307, not 308: the root may grow a landing page in a later phase,
        # and a permanent redirect would be cached past that change.
        return RedirectResponse("/dashboard", status_code=307)

    # The TypeScript SPA (migration phase (f), v45) serves the real page
    # paths. The HTML holds no secrets; every action needs the API key.
    # /dashboard/* is the SPA fallback: a refresh on a client route such
    # as /dashboard/videos?status=complete returns index.html. The API is
    # never shadowed — /api/v1/* is routed before these and unknown API
    # paths still answer JSON 404, never HTML.
    @app.get("/dashboard", include_in_schema=False)
    @app.get("/dashboard/{path:path}", include_in_schema=False)
    async def dashboard_page(path: str = ""):
        """Browser dashboard (SPA): overview, videos, queue, contacts,
        thumbnails, dispatcher."""
        return _serve_spa()

    @app.get("/upload", include_in_schema=False)
    async def upload_page():
        """Browser upload page (SPA)."""
        return _serve_spa()

    @app.get("/whatsapp", include_in_schema=False)
    async def whatsapp_page():
        """WhatsApp setup page (SPA): scan the QR code to link the phone."""
        return _serve_spa()

    @app.get("/assets/{path:path}", include_in_schema=False)
    async def spa_asset(path: str):
        """The SPA's content-hashed JS/CSS/worker/brand assets."""
        return _serve_spa_asset(path)

    @app.get("/lumenstudio", include_in_schema=False)
    async def lumenstudio_page():
        """Standalone LumenStudio premium product carousel."""
        return _serve_page("lumenstudio.html")

    # During the migration (v41-v44) the SPA was previewed under /app;
    # preview bookmarks 308 to the corresponding real paths.
    @app.get("/app", include_in_schema=False)
    @app.get("/app/{path:path}", include_in_schema=False)
    async def spa_preview_redirect(request: Request, path: str = ""):
        target = f"/{path}" if path else "/dashboard"
        query = request.url.query
        return RedirectResponse(target + (f"?{query}" if query else ""),
                                status_code=308)

    return app


# LumenStudio is the one hand-written page left in app/web/ (the SPA
# below serves /dashboard, /upload and /whatsapp since v45). It is kept
# exactly as it was: a per-response CSP nonce on its one inline <script>,
# 'unsafe-inline' styles, Inter from Google Fonts.
def _serve_page(filename: str) -> HTMLResponse:
    """Serve LumenStudio with a per-response CSP nonce on its inline script."""
    nonce = secrets.token_urlsafe(16)
    html = (WEB_DIR / filename).read_text(encoding="utf-8")
    html = html.replace("<script", f'<script nonce="{nonce}"', 1)
    csp = ("default-src 'self'; "
           f"script-src 'self' 'nonce-{nonce}' 'wasm-unsafe-eval'; "
           "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
           "font-src 'self' https://fonts.gstatic.com; "
           "img-src 'self' data: blob: https://*.tiktokcdn.com; media-src 'self' blob:; "
           "worker-src blob:; connect-src 'self' https://fonts.googleapis.com https://fonts.gstatic.com; "
           "frame-ancestors 'none'")
    return HTMLResponse(html, headers={"Cache-Control": "no-cache", "Content-Security-Policy": csp})


# The SPA (frontend/, TypeScript + React Router) builds to index.html +
# hashed assets in app/web/dist/ and serves /dashboard, /upload and
# /whatsapp (phase (f), v45; previewed at /app in v41-v44). It needs no
# nonce and no 'unsafe-inline': the bundle is external files and the SPA
# uses zero inline styles, so its CSP is strict. 'wasm-unsafe-eval' is
# the narrow WASM allowance the upload hash worker needs (not
# 'unsafe-eval'); worker-src 'self' covers the hashed worker asset and
# blob: stays for media object URLs.
SPA_DIR = WEB_DIR / "dist"
SPA_CSP = ("default-src 'self'; "
           "script-src 'self' 'wasm-unsafe-eval'; "
           "style-src 'self' https://fonts.googleapis.com; "
           "font-src 'self' https://fonts.gstatic.com; "
           "img-src 'self' data: blob: https://*.tiktokcdn.com; media-src 'self' blob:; "
           "worker-src 'self' blob:; connect-src 'self' https://fonts.googleapis.com https://fonts.gstatic.com; "
           "frame-ancestors 'none'")


def _serve_spa():
    """Serve the SPA's index.html (the page paths + client-route fallback).

    index.html is no-cache so a new build is picked up at once; the
    hashed assets it references cache forever (see _serve_spa_asset).
    """
    index = SPA_DIR / "index.html"
    if not index.is_file():
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    return HTMLResponse(index.read_text(encoding="utf-8"),
                        headers={"Cache-Control": "no-cache",
                                 "Content-Security-Policy": SPA_CSP})


def _serve_spa_asset(path: str):
    """Serve one content-hashed asset from app/web/dist/assets/.

    Traversal out of the assets directory is a JSON 404, never a file
    read; a missing asset is a JSON 404 too, never index.html.
    """
    target = (SPA_DIR / "assets" / path).resolve()
    if (SPA_DIR / "assets").resolve() in target.parents and target.is_file():
        return FileResponse(target, headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "Content-Security-Policy": SPA_CSP})
    return JSONResponse({"detail": "Not Found"}, status_code=404)

app = create_app()
