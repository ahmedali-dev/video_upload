"""On-disk state for uploads.

Layout inside DATA_DIR:

    staging/<id>.part   bytes received so far (its size IS the upload offset)
    staging/<id>.json   metadata: name, declared size, expected sha256, status
    videos/<name>-<id8>.<ext>   finished files
    registry/<id>.json  permanent record of a finished upload (never swept); only
                        files listed here can be downloaded

Using the .part file's size as the offset means a crash, restart or dropped
connection can never leave the offset and the data disagreeing.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterator

from . import media
from .config import Settings

_ID_RE = re.compile(r"^[0-9a-f]{32}$")


class InsufficientStorage(Exception):
    pass


@dataclass
class UploadRecord:
    upload_id: str
    filename: str  # already sanitised
    size: int
    sha256: str | None  # None until the client declares it (at create or at /complete)
    created_at: float
    status: str = "uploading"  # "uploading" | "complete"
    stored_as: str | None = None
    # SHA-256 of the per-upload token handed to the end client (never the token itself).
    token_hash: str | None = None


def valid_id(upload_id: str) -> bool:
    """Reject anything that is not a server-generated id (blocks path traversal)."""
    return bool(_ID_RE.match(upload_id))


def new_id() -> str:
    return uuid.uuid4().hex


def thumbnail_path(settings: Settings, upload_id: str) -> Path:
    if not valid_id(upload_id):
        raise ValueError("bad upload id")
    return settings.thumbnails_dir / f"{upload_id}.jpg"


def iter_registry(settings: Settings) -> Iterator[RegistryEntry]:
    for path in sorted(settings.registry_dir.glob("*.json")):
        entry = load_registry_entry(settings, path.stem)
        if entry is not None:
            yield entry


def delete_video(settings: Settings, entry: RegistryEntry) -> bool:
    """Remove a finished video, its registry entry, its metadata, its
    thumbnail and its converted WhatsApp copy.

    Only a bare, well-formed file name inside videos/ is ever unlinked. Returns whether the
    video file itself was present. A missing or undeletable copy never fails the delete.
    """
    name = entry.stored_as
    if not isinstance(name, str) or name in {".", ".."} or name != Path(name).name or not _STORED_NAME_RE.match(name):
        raise UnsafeStoredPath(f"registry entry {entry.upload_id} has an unsafe file name")
    path = settings.final_dir / name
    existed = path.is_file() or path.is_symlink()
    path.unlink(missing_ok=True)  # unlink never follows a symlink
    try:
        media.whatsapp_copy_path(settings.whatsapp_convert_dir, name).unlink(missing_ok=True)
    except OSError:
        pass
    delete_registry_entry(settings, entry.upload_id)
    meta_path(settings, entry.upload_id).unlink(missing_ok=True)
    thumbnail_path(settings, entry.upload_id).unlink(missing_ok=True)
    return existed


def ensure_dirs(settings: Settings) -> None:
    settings.staging_dir.mkdir(parents=True, exist_ok=True)
    settings.final_dir.mkdir(parents=True, exist_ok=True)
    settings.registry_dir.mkdir(parents=True, exist_ok=True)
    settings.thumbnails_dir.mkdir(parents=True, exist_ok=True)
    settings.extracts_dir.mkdir(parents=True, exist_ok=True)


def same_filesystem(settings: Settings) -> bool:
    return settings.staging_dir.stat().st_dev == settings.final_dir.stat().st_dev


def meta_path(settings: Settings, upload_id: str) -> Path:
    return settings.staging_dir / f"{upload_id}.json"


def part_path(settings: Settings, upload_id: str) -> Path:
    return settings.staging_dir / f"{upload_id}.part"


def save_record(settings: Settings, record: UploadRecord) -> None:
    path = meta_path(settings, record.upload_id)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(asdict(record)), encoding="utf-8")
    os.replace(tmp, path)  # atomic: readers never see half a file


def load_record(settings: Settings, upload_id: str) -> UploadRecord | None:
    if not valid_id(upload_id):
        return None
    try:
        data = json.loads(meta_path(settings, upload_id).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    return UploadRecord(**data)


def iter_records(settings: Settings) -> Iterator[UploadRecord]:
    for path in settings.staging_dir.glob("*.json"):
        record = load_record(settings, path.stem)
        if record is not None:
            yield record


def offset_of(settings: Settings, upload_id: str) -> int:
    try:
        return part_path(settings, upload_id).stat().st_size
    except FileNotFoundError:
        return 0


def delete_upload(settings: Settings, upload_id: str) -> None:
    if not valid_id(upload_id):
        return
    part_path(settings, upload_id).unlink(missing_ok=True)
    meta_path(settings, upload_id).unlink(missing_ok=True)


def create_upload_files(settings: Settings, record: UploadRecord) -> None:
    part_path(settings, record.upload_id).touch()
    save_record(settings, record)


def outstanding_bytes(settings: Settings) -> int:
    """Bytes still expected from uploads that are in progress."""
    total = 0
    for record in iter_records(settings):
        if record.status == "uploading":
            total += max(record.size - offset_of(settings, record.upload_id), 0)
    return total


def ensure_capacity(settings: Settings, size: int) -> None:
    """Refuse an upload the disk cannot hold, counting what other uploads still need."""
    free = shutil.disk_usage(settings.staging_dir).free
    needed = size + outstanding_bytes(settings) + settings.min_free_bytes
    if free < needed:
        raise InsufficientStorage(
            f"Not enough disk space: {free} bytes free, {needed} needed "
            f"(file + other active uploads + reserve)"
        )


def free_bytes(settings: Settings) -> int:
    return shutil.disk_usage(settings.staging_dir).free


def final_path_for(settings: Settings, record: UploadRecord) -> Path:
    stem, dot, ext = record.filename.rpartition(".")
    name = f"{stem}-{record.upload_id[:8]}.{ext}" if dot else f"{record.filename}-{record.upload_id[:8]}"
    return settings.final_dir / name


def move_into_place(source: Path, destination: Path) -> None:
    try:
        os.replace(source, destination)
    except OSError:
        # Different filesystems: fall back to copy+delete (slow for big files).
        shutil.move(str(source), str(destination))


def age_seconds(settings: Settings, upload_id: str, now: float | None = None) -> float:
    """Seconds since the upload's data or metadata was last touched."""
    now = time.time() if now is None else now
    mtimes = []
    for path in (part_path(settings, upload_id), meta_path(settings, upload_id)):
        try:
            mtimes.append(path.stat().st_mtime)
        except FileNotFoundError:
            pass
    return now - max(mtimes) if mtimes else 0.0


# --------------------------------------------------------------------------- registry of finished videos


@dataclass
class RegistryEntry:
    upload_id: str
    filename: str  # sanitised display name
    stored_as: str  # file name inside videos/
    size: int
    sha256: str
    completed_at: float


class UnsafeStoredPath(Exception):
    """The registry points somewhere that is not a plain file directly inside videos/."""


class VideoUnavailable(Exception):
    """The upload is registered but its file is missing or no longer intact."""


def registry_path(settings: Settings, upload_id: str) -> Path:
    return settings.registry_dir / f"{upload_id}.json"


def save_registry_entry(settings: Settings, entry: RegistryEntry) -> None:
    path = registry_path(settings, entry.upload_id)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(asdict(entry)), encoding="utf-8")
    os.replace(tmp, path)


def delete_registry_entry(settings: Settings, upload_id: str) -> None:
    if valid_id(upload_id):
        registry_path(settings, upload_id).unlink(missing_ok=True)


def load_registry_entry(settings: Settings, upload_id: str) -> RegistryEntry | None:
    """The registry record for a finished upload, or None for anything else.

    Only a 32-hex id reaches the file system, so the id can never name another path.
    """
    if not valid_id(upload_id):
        return None
    try:
        data = json.loads(registry_path(settings, upload_id).read_text(encoding="utf-8"))
        entry = RegistryEntry(**data)
    except (FileNotFoundError, json.JSONDecodeError, TypeError, UnicodeDecodeError):
        return None
    return entry if entry.upload_id == upload_id else None


_STORED_NAME_RE = re.compile(r"^[^/\\\x00-\x1f\x7f]{1,255}$")


def open_registered_video(settings: Settings, entry: RegistryEntry):
    """Open a registered video for reading; returns (binary file object, size).

    Checks, in order, that the stored name is a bare file name (no separators, not
    . or ..), that the final path component is not a symlink (O_NOFOLLOW), that it
    is a regular file, and that its size still matches what was verified at upload.
    The returned handle stays valid even if the file is replaced afterwards.
    """
    name = entry.stored_as
    if (not isinstance(name, str) or name in {".", ".."} or name != Path(name).name
            or not _STORED_NAME_RE.match(name)):
        raise UnsafeStoredPath(f"registry entry {entry.upload_id} has an unsafe file name")
    path = settings.final_dir / name
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError as exc:
        raise VideoUnavailable("The video file is no longer on the server") from exc
    except OSError as exc:  # ELOOP (symlink), EACCES, ...
        raise UnsafeStoredPath(f"cannot safely open {name}: {exc.strerror}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise UnsafeStoredPath(f"{name} is not a regular file")
        if info.st_size != entry.size:
            raise VideoUnavailable("The video file on the server does not match what was uploaded")
        return os.fdopen(fd, "rb"), info.st_size
    except BaseException:
        os.close(fd)  # fdopen did not take ownership yet
        raise


def backfill_registry(settings: Settings) -> int:
    """Register finished uploads whose staging record still exists (e.g. completed
    before the registry was introduced). Returns how many entries were created."""
    created = 0
    for record in iter_records(settings):
        if record.status != "complete" or not record.stored_as:
            continue
        if registry_path(settings, record.upload_id).exists():
            continue
        path = settings.final_dir / record.stored_as
        if not path.is_file() or path.is_symlink():
            continue
        try:
            completed_at = meta_path(settings, record.upload_id).stat().st_mtime
        except FileNotFoundError:
            completed_at = time.time()
        save_registry_entry(settings, RegistryEntry(
            upload_id=record.upload_id, filename=record.filename, stored_as=record.stored_as,
            size=record.size, sha256=record.sha256, completed_at=completed_at))
        created += 1
    return created


def unregistered_files(settings: Settings) -> list[str]:
    """Files in videos/ that no registry entry vouches for (they cannot be downloaded)."""
    registered = set()
    for path in settings.registry_dir.glob("*.json"):
        entry = load_registry_entry(settings, path.stem)
        if entry is not None:
            registered.add(entry.stored_as)
    return sorted(p.name for p in settings.final_dir.iterdir() if p.is_file() and p.name not in registered)
