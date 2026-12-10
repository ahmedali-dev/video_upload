"""Durable queue of TikTok profile batch downloads (SQLite file in the data folder).

Same shape as the WhatsApp queue (`wa_queue.py`): the server can restart
mid-batch and the batch survives — items left `downloading` by a stopped
server are queued again on start-up (a download is only registered in the
library at the very end, so re-downloading one is safe), and finished videos
stay in the library either way.

Item statuses
  queued       waiting for its turn (one download at a time, like link downloads)
  downloading  the worker is downloading it now
  ready        saved in the library (upload_id set)
  failed       yt-dlp or registration failed; the error is kept on the item
  skipped      already in the library (same TikTok video id downloaded before)
  cancelled    removed from the batch before it was downloaded

A batch is "active" while anything is queued or downloading, "done" when
nothing is left to do, and "cancelled" once its remaining items were
cancelled. A separate `downloaded` table remembers every TikTok video id
already saved, so re-running the same profile skips what is already there —
even when the catalogue (MongoDB) is not configured.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import List, Optional

ITEM_STATUSES = ("queued", "downloading", "ready", "failed", "skipped", "cancelled")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    name_template TEXT NOT NULL,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL,
    finished REAL
);
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    tiktok_id TEXT NOT NULL,
    url TEXT NOT NULL,
    title TEXT,
    upload_date TEXT,
    status TEXT NOT NULL,
    error TEXT,
    upload_id TEXT,
    filename TEXT,
    created REAL NOT NULL,
    started REAL,
    finished REAL
);
CREATE INDEX IF NOT EXISTS items_batch ON items(batch_id, position);
CREATE INDEX IF NOT EXISTS items_status ON items(status, id);
CREATE TABLE IF NOT EXISTS downloaded (
    tiktok_id TEXT PRIMARY KEY,
    upload_id TEXT NOT NULL,
    username TEXT,
    downloaded_at REAL NOT NULL
);
"""


class TikTokBatches:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(_SCHEMA)

    # ---- helpers -----------------------------------------------------------

    def _one(self, sql: str, args: tuple = ()) -> Optional[dict]:
        row = self._db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def _items(self, batch_id: str) -> List[dict]:
        return [dict(r) for r in self._db.execute(
            "SELECT * FROM items WHERE batch_id = ? ORDER BY position", (batch_id,)).fetchall()]

    def _counts(self, batch_id: str) -> dict:
        found = {r["status"]: r["n"] for r in self._db.execute(
            "SELECT status, COUNT(*) AS n FROM items WHERE batch_id = ? GROUP BY status", (batch_id,))}
        return {s: found.get(s, 0) for s in ITEM_STATUSES}

    def _batch_status(self, batch_id: str, counts: dict) -> str:
        row = self._one("SELECT cancel_requested FROM batches WHERE id = ?", (batch_id,))
        if row is None:
            return "unknown"
        if counts["queued"] or counts["downloading"]:
            return "active"
        if row["cancel_requested"] and not (counts["ready"] or counts["failed"] or counts["skipped"]):
            return "cancelled"
        if row["cancel_requested"] and counts["cancelled"]:
            return "cancelled"
        return "done"

    def _maybe_finish(self, batch_id: str) -> None:
        counts = self._counts(batch_id)
        if counts["queued"] or counts["downloading"]:
            return
        self._db.execute("UPDATE batches SET finished = COALESCE(finished, ?) WHERE id = ?",
                         (time.time(), batch_id))

    # ---- creating ----------------------------------------------------------

    def create_batch(self, batch_id: str, username: str, name_template: str,
                     videos: list) -> dict:
        """Add a batch; videos already downloaded are marked `skipped` at once.

        `videos` is a list of {"id", "url", "title", "upload_date"} in the
        order the user picked them. Returns the public batch dict.
        """
        now = time.time()
        with self._lock:
            self._db.execute("BEGIN")
            try:
                self._db.execute(
                    "INSERT INTO batches (id, username, name_template, created) VALUES (?, ?, ?, ?)",
                    (batch_id, username, name_template, now))
                for pos, video in enumerate(videos, start=1):
                    tiktok_id = str(video["id"])
                    known = self._one("SELECT upload_id FROM downloaded WHERE tiktok_id = ?",
                                      (tiktok_id,))
                    status = "skipped" if known else "queued"
                    self._db.execute(
                        "INSERT INTO items (batch_id, position, tiktok_id, url, title, upload_date, "
                        "status, upload_id, created, finished) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (batch_id, pos, tiktok_id, video["url"], video.get("title"),
                         video.get("upload_date"), status,
                         known["upload_id"] if known else None, now,
                         now if known else None))
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        return self.get_batch(batch_id)

    def is_downloaded(self, tiktok_id: str) -> Optional[str]:
        """The upload_id a TikTok video was already saved as, or None."""
        with self._lock:
            row = self._one("SELECT upload_id FROM downloaded WHERE tiktok_id = ?", (str(tiktok_id),))
            return row["upload_id"] if row else None

    # ---- reading -----------------------------------------------------------

    def get_batch(self, batch_id: str) -> Optional[dict]:
        with self._lock:
            batch = self._one("SELECT * FROM batches WHERE id = ?", (batch_id,))
            if batch is None:
                return None
            items = self._items(batch_id)
            counts = self._counts(batch_id)
            return self._public(batch, items, counts)

    def _public(self, batch: dict, items: list, counts: dict) -> dict:
        return {
            "batch_id": batch["id"],
            "username": batch["username"],
            "name_template": batch["name_template"],
            "status": self._batch_status(batch["id"], counts),
            "created": batch["created"],
            "finished": batch["finished"],
            "total": len(items),
            "counts": counts,
            "items": [{
                "id": it["id"],
                "tiktok_id": it["tiktok_id"],
                "url": it["url"],
                "title": it["title"],
                "upload_date": it["upload_date"],
                "status": it["status"],
                "error": it["error"],
                "upload_id": it["upload_id"],
                "filename": it["filename"],
            } for it in items],
        }

    def list_batches(self, limit: int = 20) -> List[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM batches ORDER BY created DESC LIMIT ?", (max(1, min(limit, 100)),)).fetchall()
            out = []
            for row in rows:
                batch = dict(row)
                items = self._items(batch["id"])
                out.append(self._public(batch, items, self._counts(batch["id"])))
            return out

    # ---- the worker's side ---------------------------------------------------

    def claim_next(self) -> Optional[dict]:
        """Take the oldest queued item and mark it downloading (atomic).

        Items in a batch whose cancel was requested are never claimed.
        """
        with self._lock:
            item = self._one(
                "SELECT * FROM items WHERE status = 'queued' AND batch_id NOT IN "
                "(SELECT id FROM batches WHERE cancel_requested = 1) "
                "ORDER BY id LIMIT 1")
            if item is None:
                return None
            self._db.execute("UPDATE items SET status='downloading', started=?, error=NULL WHERE id=?",
                             (time.time(), item["id"]))
            return self._one("SELECT * FROM items WHERE id = ?", (item["id"],))

    def finish_item(self, item_id: int, status: str, *, error: Optional[str] = None,
                    upload_id: Optional[str] = None, filename: Optional[str] = None,
                    username: Optional[str] = None) -> None:
        """Mark an item ready / failed. A ready item is remembered as downloaded."""
        assert status in ("ready", "failed")
        with self._lock:
            self._db.execute(
                "UPDATE items SET status=?, error=?, upload_id=?, filename=?, finished=? WHERE id=?",
                (status, error, upload_id, filename, time.time(), item_id))
            if status == "ready" and upload_id:
                row = self._one("SELECT batch_id, tiktok_id FROM items WHERE id = ?", (item_id,))
                if row:
                    self._db.execute(
                        "INSERT OR REPLACE INTO downloaded (tiktok_id, upload_id, username, downloaded_at) "
                        "VALUES (?, ?, ?, ?)",
                        (row["tiktok_id"], upload_id, username, time.time()))
            batch = self._one("SELECT batch_id FROM items WHERE id = ?", (item_id,))
            if batch:
                self._maybe_finish(batch["batch_id"])

    def cancel_batch(self, batch_id: str) -> bool:
        """Cancel the rest of a batch: queued items are cancelled at once, and
        the worker stops after the item it is downloading now. Returns False
        when the batch does not exist."""
        with self._lock:
            row = self._one("SELECT id FROM batches WHERE id = ?", (batch_id,))
            if row is None:
                return False
            self._db.execute("UPDATE batches SET cancel_requested = 1 WHERE id = ?", (batch_id,))
            self._db.execute("UPDATE items SET status='cancelled', finished=? "
                             "WHERE batch_id=? AND status='queued'", (time.time(), batch_id))
            self._maybe_finish(batch_id)
            return True

    # ---- start-up ------------------------------------------------------------

    def recover(self) -> int:
        """Items left `downloading` by a stopped server go back to `queued`:
        nothing was registered yet, so downloading them again is safe."""
        with self._lock:
            cur = self._db.execute("UPDATE items SET status='queued', started=NULL "
                                   "WHERE status='downloading'")
            return cur.rowcount

    def close(self) -> None:
        with self._lock:
            self._db.close()
