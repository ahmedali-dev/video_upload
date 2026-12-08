"""A small durable queue of WhatsApp sends (SQLite file in the data folder).

Why a queue: sending a big video takes minutes and WhatsApp must get one message at a time, with a pause
between them. Requests only add jobs; one background worker sends them in order.

Job statuses
  queued       waiting for its turn
  sending      the worker is sending it now
  sent         delivered to WhatsApp
  failed       refused or impossible; NOTHING was sent (bad number, number not on WhatsApp, file gone, ...)
  unconfirmed  the send broke part-way, or the server stopped during it: the video MAY have arrived.
               It is never retried automatically, because that could deliver it twice. Check WhatsApp, then retry by hand.
  cancelled    removed from the queue before it was sent

The queue file holds full phone numbers (needed for delivery). Job history masks numbers; the authenticated contacts endpoint exposes saved recipients to the dashboard.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

STATUSES = ("queued", "sending", "sent", "failed", "unconfirmed", "cancelled")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    upload_id TEXT NOT NULL,
    filename TEXT,
    to_number TEXT NOT NULL,
    caption TEXT,
    as_document INTEGER,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    ambiguous INTEGER NOT NULL DEFAULT 0,
    message_id TEXT,
    sent_as TEXT,
    note TEXT,
    created REAL NOT NULL,
    started REAL,
    finished REAL,
    timings TEXT,
    timeline TEXT
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, id);
CREATE INDEX IF NOT EXISTS jobs_batch ON jobs(batch_id);
CREATE TABLE IF NOT EXISTS contacts (
    phone_number TEXT PRIMARY KEY,
    name TEXT,
    created REAL NOT NULL,
    updated REAL NOT NULL
);
"""


class SendQueue:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(_SCHEMA)
            cols = {r["name"] for r in self._db.execute("PRAGMA table_info(jobs)")}
            if "note" not in cols:   # queue.db from an older version
                self._db.execute("ALTER TABLE jobs ADD COLUMN note TEXT")
            if "media_kind" not in cols:   # image jobs (thumbnails) added in v23
                self._db.execute("ALTER TABLE jobs ADD COLUMN media_kind TEXT DEFAULT 'video'")
            if "media_path" not in cols:
                self._db.execute("ALTER TABLE jobs ADD COLUMN media_path TEXT")
            if "timings" not in cols:   # per-stage seconds for a finished send (v28)
                self._db.execute("ALTER TABLE jobs ADD COLUMN timings TEXT")
            if "timeline" not in cols:  # per-stage timestamps for a finished send (v32)
                self._db.execute("ALTER TABLE jobs ADD COLUMN timeline TEXT")

    def save_contact(self, phone_number: str, name: Optional[str] = None) -> dict:
        """Persist a normalized WhatsApp number and its optional display name."""
        now = time.time()
        clean_name = (name or "").strip() or None
        with self._lock:
            self._db.execute(
                "INSERT INTO contacts (phone_number, name, created, updated) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(phone_number) DO UPDATE SET name=COALESCE(excluded.name, contacts.name), updated=excluded.updated",
                (phone_number, clean_name, now, now))
            return self._one("SELECT phone_number, name, created, updated FROM contacts WHERE phone_number=?",
                             (phone_number,))

    def get_contact(self, phone_number: str) -> Optional[str]:
        """The saved display name for a number, or None when it is not a saved contact."""
        with self._lock:
            row = self._one("SELECT name FROM contacts WHERE phone_number=?", (phone_number,))
            return row["name"] if row else None

    def list_contacts(self, limit: int = 200) -> List[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(
                "SELECT phone_number, name, created, updated FROM contacts ORDER BY COALESCE(name, phone_number), phone_number LIMIT ?",
                (max(1, min(limit, 500)),)).fetchall()]

    def delete_contact(self, phone_number: str) -> bool:
        """Remove a saved recipient. Returns True when a row was deleted."""
        with self._lock:
            cur = self._db.execute("DELETE FROM contacts WHERE phone_number=?", (phone_number,))
            return cur.rowcount > 0

    # ---- helpers ---------------------------------------------------------------------------------

    def _one(self, sql: str, args: tuple = ()) -> Optional[dict]:
        row = self._db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def get(self, job_id: int) -> Optional[dict]:
        with self._lock:
            return self._one("SELECT * FROM jobs WHERE id = ?", (job_id,))

    # ---- adding ----------------------------------------------------------------------------------

    def enqueue(self, batch_id: str, items: Iterable[dict]) -> List[Tuple[dict, bool]]:
        """Add jobs; returns [(job, duplicate)]. A job identical to one still queued/sending is not added twice
        (protects against a double click): the existing job is returned with duplicate=True."""
        out: List[Tuple[dict, bool]] = []
        now = time.time()
        with self._lock:
            self._db.execute("BEGIN")
            try:
                for it in items:
                    dup = self._one("SELECT * FROM jobs WHERE to_number = ? AND upload_id = ? AND status IN ('queued','sending') "
                                    "ORDER BY id LIMIT 1", (it["to"], it["upload_id"]))
                    if dup:
                        out.append((dup, True))
                        continue
                    cur = self._db.execute(
                        "INSERT INTO jobs (batch_id, upload_id, filename, to_number, caption, as_document, media_kind, media_path, status, created) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?)",
                        (batch_id, it["upload_id"], it.get("filename"), it["to"], it.get("caption"),
                         None if it.get("as_document") is None else int(bool(it["as_document"])),
                         it.get("media_kind") or "video", it.get("media_path"), now))
                    out.append((self._one("SELECT * FROM jobs WHERE id = ?", (cur.lastrowid,)), False))
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        return out

    # ---- the worker's side -----------------------------------------------------------------------

    def claim_next(self, exclude_numbers: Iterable[str] = ()) -> Optional[dict]:
        """Take the oldest queued job and mark it as sending (atomic).

        Jobs to a number in `exclude_numbers` are skipped. See
        `claim_next_available` for the workers' per-number rule.
        """
        excluded = tuple(dict.fromkeys(exclude_numbers))
        with self._lock:
            if excluded:
                placeholders = ",".join("?" for _ in excluded)
                job = self._one(f"SELECT * FROM jobs WHERE status = 'queued' AND to_number NOT IN ({placeholders}) "
                                "ORDER BY id LIMIT 1", excluded)
            else:
                job = self._one("SELECT * FROM jobs WHERE status = 'queued' ORDER BY id LIMIT 1")
            if job is None:
                return None
            self._db.execute("UPDATE jobs SET status='sending', attempts=attempts+1, started=?, error=NULL WHERE id=?",
                             (time.time(), job["id"]))
            return self._one("SELECT * FROM jobs WHERE id = ?", (job["id"],))

    def claim_next_available(self, exclude_numbers: Iterable[str] = (), allow_same_number: bool = False) -> Optional[dict]:
        """Claim the oldest queued job for a number with no send in progress.

        This is what the workers use: the "no job sending for this number"
        check and the claim happen under one lock, so two workers can never
        take two jobs for the same number — one person's videos stay in order
        while other numbers run in parallel. `exclude_numbers` adds extra
        numbers to skip (a caller-side hold). With `allow_same_number`, the
        in-progress check is skipped and several jobs for one number can run
        at once (they may then arrive in any order).
        """
        excluded = tuple(dict.fromkeys(exclude_numbers))
        with self._lock:
            sql = "SELECT * FROM jobs WHERE status = 'queued' "
            if not allow_same_number:
                sql += "AND to_number NOT IN (SELECT to_number FROM jobs WHERE status = 'sending') "
            args: list = []
            if excluded:
                sql += f"AND to_number NOT IN ({','.join('?' for _ in excluded)}) "
                args += list(excluded)
            job = self._one(sql + "ORDER BY id LIMIT 1", tuple(args))
            if job is None:
                return None
            self._db.execute("UPDATE jobs SET status='sending', attempts=attempts+1, started=?, error=NULL WHERE id=?",
                             (time.time(), job["id"]))
            return self._one("SELECT * FROM jobs WHERE id = ?", (job["id"],))

    def retry_many(self, statuses: Iterable[str] = ("failed",)) -> int:
        """Re-queue every finished job in `statuses` (default: failed only).

        Failed means nothing was sent, so bulk retry is safe. `unconfirmed`
        is deliberately NOT included: the video may already have arrived.
        Jobs that would duplicate one already queued/sending are left alone.
        Returns how many were re-queued.
        """
        wanted = [s for s in statuses if s in ("failed", "unconfirmed", "cancelled")]
        if not wanted:
            return 0
        placeholders = ",".join("?" for _ in wanted)
        now = time.time()
        with self._lock:
            rows = self._db.execute(
                f"SELECT * FROM jobs WHERE status IN ({placeholders}) ORDER BY id", wanted).fetchall()
            n = 0
            for row in rows:
                dup = self._one("SELECT id FROM jobs WHERE to_number=? AND upload_id=? AND status IN ('queued','sending')",
                                (row["to_number"], row["upload_id"]))
                if dup:
                    continue
                self._db.execute("UPDATE jobs SET status='queued', error=NULL, note=NULL, ambiguous=0, started=NULL, "
                                 "finished=NULL WHERE id=?", (row["id"],))
                n += 1
            return n

    def finish(self, job_id: int, status: str, *, error: Optional[str] = None, ambiguous: bool = False,
               message_id: Optional[str] = None, sent_as: Optional[str] = None, note: Optional[str] = None,
               timings: Optional[Dict[str, float]] = None, timeline: Optional[list] = None) -> None:
        assert status in ("sent", "failed", "unconfirmed")
        with self._lock:
            self._db.execute("UPDATE jobs SET status=?, error=?, ambiguous=?, message_id=?, sent_as=?, note=?, "
                             "finished=?, timings=?, timeline=? WHERE id=?",
                             (status, error, int(ambiguous), message_id, sent_as, note, time.time(),
                              json.dumps(timings) if timings else None,
                              json.dumps(timeline) if timeline else None, job_id))

    def requeue(self, job_id: int) -> None:
        """Put a job back at the front (WhatsApp was not connected, nothing was sent); the attempt is not counted."""
        with self._lock:
            self._db.execute("UPDATE jobs SET status='queued', attempts=MAX(attempts-1,0), started=NULL WHERE id=? AND status='sending'",
                             (job_id,))

    # ---- the user's side -------------------------------------------------------------------------

    def cancel(self, job_id: int) -> bool:
        """Cancel a job that is still waiting. A job that is already sending cannot be stopped."""
        with self._lock:
            cur = self._db.execute("UPDATE jobs SET status='cancelled', finished=? WHERE id=? AND status='queued'",
                                   (time.time(), job_id))
            return cur.rowcount == 1

    def cancel_waiting(self, batch_id: Optional[str] = None) -> int:
        with self._lock:
            if batch_id:
                cur = self._db.execute("UPDATE jobs SET status='cancelled', finished=? WHERE status='queued' AND batch_id=?",
                                       (time.time(), batch_id))
            else:
                cur = self._db.execute("UPDATE jobs SET status='cancelled', finished=? WHERE status='queued'", (time.time(),))
            return cur.rowcount

    def retry(self, job_id: int) -> bool:
        """Queue a failed / unconfirmed / cancelled job again. Not allowed while it is queued or sending, or after it was sent."""
        with self._lock:
            row = self._one("SELECT * FROM jobs WHERE id = ?", (job_id,))
            if row is None or row["status"] not in ("failed", "unconfirmed", "cancelled"):
                return False
            dup = self._one("SELECT id FROM jobs WHERE to_number=? AND upload_id=? AND status IN ('queued','sending')",
                            (row["to_number"], row["upload_id"]))
            if dup:
                return False
            self._db.execute("UPDATE jobs SET status='queued', error=NULL, note=NULL, ambiguous=0, started=NULL, finished=NULL WHERE id=?", (job_id,))
            return True

    def list(self, status: Optional[str] = None, batch_id: Optional[str] = None, limit: int = 100, offset: int = 0) -> List[dict]:
        sql, args = "SELECT * FROM jobs WHERE 1=1", []
        if status:
            sql += " AND status = ?"
            args.append(status)
        if batch_id:
            sql += " AND batch_id = ?"
            args.append(batch_id)
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        args += [max(1, min(limit, 500)), max(0, offset)]
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    def counts(self) -> dict:
        with self._lock:
            found = {r["status"]: r["n"] for r in self._db.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status")}
        return {s: found.get(s, 0) for s in STATUSES}

    def position(self, job_id: int) -> Optional[int]:
        """1 = next to be sent."""
        with self._lock:
            row = self._one("SELECT id FROM jobs WHERE id = ? AND status = 'queued'", (job_id,))
            if row is None:
                return None
            return self._db.execute("SELECT COUNT(*) FROM jobs WHERE status='queued' AND id <= ?", (job_id,)).fetchone()[0]

    # ---- start-up --------------------------------------------------------------------------------

    def recover(self) -> int:
        """Jobs left 'sending' by a stopped server may or may not have been delivered: mark them unconfirmed."""
        with self._lock:
            cur = self._db.execute(
                "UPDATE jobs SET status='unconfirmed', ambiguous=1, finished=?, "
                "error='The server stopped while this was being sent. It may have arrived: check WhatsApp, then retry if it did not.' "
                "WHERE status='sending'", (time.time(),))
            return cur.rowcount

    def purge(self, keep_days: float = 30) -> int:
        """Forget finished jobs (and their phone numbers) after `keep_days`."""
        cutoff = time.time() - keep_days * 86400
        with self._lock:
            cur = self._db.execute("DELETE FROM jobs WHERE status IN ('sent','failed','unconfirmed','cancelled') AND finished < ?", (cutoff,))
            return cur.rowcount

    def close(self) -> None:
        with self._lock:
            self._db.close()
