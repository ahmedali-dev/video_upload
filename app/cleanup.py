"""Background job that removes abandoned staging files.

Disconnect handlers alone are not enough: a crashed client, a powered-off phone
or a server restart never trigger them. This sweep is the safety net.
"""
from __future__ import annotations

import asyncio
import logging
import time

from . import media, storage
from .config import Settings
from .wa_queue import SendQueue

log = logging.getLogger("video_upload.cleanup")

# Finished uploads keep their small metadata file this long so a repeated
# "complete" call (e.g. after a lost response) still gets the same answer.
COMPLETED_META_TTL_SECONDS = 24 * 3600


def cleanup_once(settings: Settings, busy_ids: set[str], now: float | None = None, on_expired=None) -> int:
    """Delete stale uploads. Returns how many items were removed."""
    now = time.time() if now is None else now
    removed = 0
    known: set[str] = set()

    for record in storage.iter_records(settings):
        known.add(record.upload_id)
        if record.upload_id in busy_ids:
            continue
        age = storage.age_seconds(settings, record.upload_id, now)
        if record.status == "uploading" and age > settings.stale_after_seconds:
            storage.delete_upload(settings, record.upload_id)
            if on_expired is not None:
                on_expired(record.upload_id)
            removed += 1
            log.info("Removed stale upload %s (idle %.0f s)", record.upload_id, age)
        elif record.status == "complete" and age > COMPLETED_META_TTL_SECONDS:
            storage.meta_path(settings, record.upload_id).unlink(missing_ok=True)
            known.discard(record.upload_id)

    # Orphans: data or temp files whose metadata is gone.
    for path in list(settings.staging_dir.glob("*.part")) + list(settings.staging_dir.glob("*.tmp")):
        upload_id = path.name.split(".")[0]
        if upload_id in known or upload_id in busy_ids:
            continue
        try:
            if now - path.stat().st_mtime > settings.stale_after_seconds:
                path.unlink(missing_ok=True)
                removed += 1
                log.info("Removed orphan file %s", path.name)
        except FileNotFoundError:
            pass
    return removed


def live_whatsapp_copy_names(settings: Settings) -> set[str]:
    """Converted-copy file names whose original video still exists. The
    registry is the authority for finished videos."""
    return {media.whatsapp_copy_path(settings.whatsapp_convert_dir, entry.stored_as).name
            for entry in storage.iter_registry(settings) if entry.stored_as}


def purge_orphaned_copies(settings: Settings, days: float = 3) -> int:
    """Delete WhatsApp-ready copies whose original video is gone. A copy is
    kept as long as its original exists (so the next send reuses it instead
    of re-encoding); only orphans age out, after the grace period."""
    return media.purge_orphaned(settings.whatsapp_convert_dir, live_whatsapp_copy_names(settings), days)


def purge_whatsapp(settings: Settings, wa_queue: SendQueue | None) -> tuple[int, int]:
    """Drop old WhatsApp-ready copies and old finished queue jobs.

    Returns (converted copies removed, queue jobs removed). Runs in the
    periodic sweep as well as at start-up; a converted copy is kept while
    its original video exists, and finished jobs older than the queue's
    retention are only history. Blocking: call it from a worker thread.
    """
    copies = purge_orphaned_copies(settings)
    jobs = wa_queue.purge() if wa_queue is not None else 0
    if copies or jobs:
        log.info("WhatsApp housekeeping: removed %d old converted copie(s) and %d old queue job(s)",
                 copies, jobs)
    return copies, jobs


async def cleanup_loop(settings: Settings, locks: dict[str, asyncio.Lock], hashers: dict | None = None,
                       on_expired=None, wa_queue: SendQueue | None = None) -> None:
    while True:
        try:
            busy = {upload_id for upload_id, lock in locks.items() if lock.locked()}
            await asyncio.to_thread(cleanup_once, settings, busy, None, on_expired)
            await asyncio.to_thread(purge_whatsapp, settings, wa_queue)
            live = {r.upload_id for r in await asyncio.to_thread(lambda: list(storage.iter_records(settings)))}
            for upload_id in [k for k, lock in locks.items() if k not in live and not lock.locked()]:
                locks.pop(upload_id, None)
                if hashers is not None:
                    hashers.pop(upload_id, None)
        except asyncio.CancelledError:
            raise
        except Exception:  # never let the sweep die
            log.exception("Cleanup sweep failed")
        await asyncio.sleep(settings.cleanup_interval_seconds)
