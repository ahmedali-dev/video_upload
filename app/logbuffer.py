"""In-memory ring buffer of recent log lines, for GET /api/v1/logs and the SSE stream.

The buffer starts empty at server start: logs from before the restart are
not available here (they still live in the terminal as before). Entries are
chronological; the server never logs raw phone numbers, keys or tokens, and
this buffer only ever sees what the loggers already emit.
"""
from __future__ import annotations

import collections
import logging
import threading
from datetime import datetime, timezone

LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}

DEFAULT_MAXLEN = 1000


class LogRingBuffer(logging.Handler):
    """A logging handler that keeps the last `maxlen` lines with a sequence number.

    Thread-safe: logging calls this from worker threads too. `emit` never
    raises and never blocks (a slow subscriber must never stall a send).
    """

    def __init__(self, maxlen: int = DEFAULT_MAXLEN):
        super().__init__(level=logging.NOTSET)
        self._lock = threading.Lock()
        self._entries: collections.deque = collections.deque(maxlen=maxlen)
        self._seq = 0
        self._notify = None  # optional callable(entry) — set by the app for the SSE stream

    def emit(self, record: logging.LogRecord) -> None:
        try:
            entry = {"ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
                     "level": record.levelname, "logger": record.name,
                     "message": record.getMessage()}
        except Exception:
            return
        notify = None
        with self._lock:
            self._seq += 1
            self._entries.append((self._seq, record.levelno, entry))
            notify = self._notify
        if notify is not None:
            try:
                notify(entry)
            except Exception:
                pass

    def set_notify(self, notify) -> None:
        """Called with each new entry (best-effort); None disables it."""
        with self._lock:
            self._notify = notify

    def last_seq(self) -> int:
        with self._lock:
            return self._seq

    def entries(self, *, since_seq: int = 0, limit: int = 500,
                min_level: int | None = None,
                logger_substrings: tuple[str, ...] | None = None) -> tuple[list[tuple[int, dict]], int]:
        """(seq, entry) pairs after `since_seq`, chronological, up to `limit` most recent.

        `min_level` keeps that level and above (e.g. WARNING keeps WARNING,
        ERROR and CRITICAL). `logger_substrings` keeps entries whose logger
        name contains any of the (lowercase) substrings. Returns (pairs,
        total-matching) where total counts every buffered entry matching the
        filters. When more than `limit` lines arrived, only the newest `limit`
        are returned and the caller advances its cursor past the skipped ones
        (slow consumers skip lines rather than building a backlog).
        """
        with self._lock:
            subs = tuple(s.lower() for s in logger_substrings) if logger_substrings else None
            matching = [(seq, e) for seq, levelno, e in self._entries
                        if seq > since_seq and (min_level is None or levelno >= min_level)
                        and (subs is None
                             or any(s in e["logger"].lower() for s in subs))]
        total = len(matching)
        return matching[-limit:], total
