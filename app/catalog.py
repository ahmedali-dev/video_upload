"""MongoDB catalogue: one document per upload, so the dashboard can list, search and manage them.

The files on disk (staging/, videos/, registry/) stay the source of truth for uploading and
downloading; this collection is a queryable copy of what happened. Every write is best effort:
if MongoDB is down, uploads and downloads keep working and the gap is repaired at the next
start (see `reconcile` in main.py).

All methods are blocking (pymongo): call them through asyncio.to_thread.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

from .config import API_PREFIX, Settings

log = logging.getLogger("video_upload.catalog")

STATUSES = ("uploading", "complete", "aborted", "expired", "rejected", "deleted")
SORTS = {"created_at", "updated_at", "completed_at", "size", "filename", "duration_seconds"}
_DATE_FIELDS = ("created_at", "updated_at", "completed_at", "deleted_at")

# ------------------------------------------------------------------ search text
# One canonical shape for search, used by the write path (stored on every
# document) and the search path (applied to the query): nothing else in the
# search path lowercases, folds or escapes anything of its own.

_ALEF_FOLD = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ة": "ه", "ى": "ي"})
_DIGIT_FOLD = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
# Arabic diacritics (tashkeel U+064B–U+0652), tatweel (U+0640), superscript alef (U+0670).
_STRIPPED = frozenset([chr(c) for c in range(0x064B, 0x0653)] + ["\u0640", "\u0670"])
_SEARCH_SOURCE_FIELDS = ("filename", "title", "stored_as")
_SEARCH_FIELDS = ("search_text", "search_title", "search_filename")


def normalize_search_text(value: str | None) -> str:
    """Fold a file name, title or query into the single searchable shape:
    lowercase; Arabic alef forms → ا, ة → ه, ى → ي; diacritics and tatweel
    stripped; Arabic-Indic and Extended Arabic-Indic digits → ASCII; every
    run of non-alphanumeric characters (spaces, `_`, `-`, `.`, punctuation)
    becomes one space. The result is space-separated words, or ``""``."""
    if not value:
        return ""
    text = value.lower().translate(_ALEF_FOLD).translate(_DIGIT_FOLD)
    text = "".join(ch for ch in text if ch not in _STRIPPED)
    text = "".join(ch if ch.isalnum() else " " for ch in text)
    return re.sub(r"\s+", " ", text).strip()


def search_fields(filename: str | None = None, title: str | None = None,
                  stored_as: str | None = None) -> dict:
    """The normalized search fields for one catalogue document. Computed only
    here — `upsert` and `backfill_search_fields` both go through this."""
    return {
        "search_text": normalize_search_text(" ".join(v for v in (filename, title, stored_as) if v)),
        "search_title": normalize_search_text(title),
        "search_filename": normalize_search_text(" ".join(v for v in (filename, stored_as) if v)),
    }


def now() -> datetime:
    return datetime.now(timezone.utc)


def from_epoch(seconds: float | None) -> datetime | None:
    return datetime.fromtimestamp(seconds, timezone.utc) if seconds else None


class Catalog:
    def __init__(self, collection: Any):
        self.col = collection

    @classmethod
    def from_settings(cls, settings: Settings) -> "Catalog | None":
        if not settings.mongo_uri:
            return None
        from pymongo import MongoClient  # imported lazily: only needed when Mongo is configured
        from pymongo.errors import ConfigurationError

        try:
            client = MongoClient(settings.mongo_uri, serverSelectionTimeoutMS=3000, tz_aware=True)
            return cls(client[settings.mongo_db][settings.mongo_collection])
        except ConfigurationError as exc:
            # mongodb+srv performs DNS SRV discovery while the client is created.
            # A temporary DNS failure must not prevent uploads / WhatsApp from starting.
            log.error(
                "MongoDB catalogue disabled for this run because its URI could not be resolved (%s). "
                "Check DNS/network access and VIDEO_UPLOAD_MONGO_URI, then restart to reconnect.",
                str(exc)[:300],
            )
            return None

    def ensure_indexes(self) -> None:
        self.col.create_index([("status", 1), ("created_at", -1)])
        self.col.create_index([("created_at", -1)])
        self.col.create_index([("filename", 1)])

    # ------------------------------------------------------------------ writes

    def upsert(self, upload_id: str, fields: dict, on_insert: dict | None = None) -> None:
        if any(k in fields for k in _SEARCH_SOURCE_FIELDS) or (
                on_insert and any(k in on_insert for k in _SEARCH_SOURCE_FIELDS)):
            # Recompute the search fields from the merged values (the write
            # plus what the document already has, plus what a new document
            # would be inserted with), so a rename can never leave stale ones.
            current = self.col.find_one({"_id": upload_id},
                                        {k: 1 for k in _SEARCH_SOURCE_FIELDS}) or {}
            merged = {}
            for key in _SEARCH_SOURCE_FIELDS:
                if key in fields:
                    merged[key] = fields[key]
                elif key in current:
                    merged[key] = current[key]
                elif on_insert and key in on_insert:
                    merged[key] = on_insert[key]
                else:
                    merged[key] = None
            fields = {**fields, **search_fields(**merged)}
        update: dict = {"$set": {**fields, "updated_at": now()}}
        insert = {"upload_id": upload_id, **(on_insert or {})}
        insert = {k: v for k, v in insert.items() if k not in update["$set"]}
        update["$setOnInsert"] = insert
        self.col.update_one({"_id": upload_id}, update, upsert=True)

    def backfill_search_fields(self, limit: int = 10000) -> int:
        """Fill the normalized search fields on documents that predate them
        (v30). Bounded and idempotent: only docs missing `search_text` are
        touched, so an interrupted run is finished by a later start."""
        docs = list(self.col.find({"search_text": {"$exists": False}},
                                  {"filename": 1, "title": 1, "stored_as": 1}).limit(limit))
        for doc in docs:
            self.col.update_one({"_id": doc["_id"]}, {"$set": search_fields(
                doc.get("filename"), doc.get("title"), doc.get("stored_as"))})
        if len(docs) == limit:
            log.info("Search backfill hit its %d-document cap; the rest fills in on a later start", limit)
        return len(docs)

    def set_status(self, upload_id: str, status: str, **extra) -> None:
        self.upsert(upload_id, {"status": status, **extra})

    # ------------------------------------------------------------------ reads

    def get(self, upload_id: str) -> dict | None:
        return self.col.find_one({"_id": upload_id})

    def ids_with_status(self, status: str) -> list[str]:
        return [d["_id"] for d in self.col.find({"status": status}, {"_id": 1})]

    def find(self, *, status: str | None = None, q: str | None = None, sort: str = "created_at",
             descending: bool = True, limit: int = 50, skip: int = 0,
             include_deleted: bool = False) -> tuple[list[dict], int]:
        query: dict = {}
        if status:
            query["status"] = status
        elif not include_deleted:  # deleted videos are history: shown only when asked for
            query["status"] = {"$ne": "deleted"}
        words = normalize_search_text(q).split() if q else []
        if words:
            # Every word must appear in the normalized search text, in any
            # order. The words are already normalized, so no case-insensitive
            # flag is needed — and no regex semantics survive: separators in
            # the query became spaces, so a query can never act as a pattern.
            query["$and"] = [{"search_text": {"$regex": re.escape(word)}} for word in words]
            total = self.col.count_documents(query)
            phrase = " ".join(words)

            def rank(row: dict) -> int:
                title = row.get("search_title") or ""
                name = row.get("search_filename") or ""
                if phrase in title:
                    return 0
                if phrase in name:
                    return 1
                if all(word in title for word in words):
                    return 2
                return 3

            def created_ts(row: dict) -> float:
                value = row.get("created_at")
                return value.timestamp() if isinstance(value, datetime) else 0.0

            # Rank in Python over the matched documents' search fields only
            # (a projection, not the full documents — mongomock's aggregation
            # support is partial). A personal library is small enough that
            # this is fast; `total` still counts the whole matched set, and
            # the requested page is sliced after ranking.
            rows = list(self.col.find(query, {"search_text": 1, "search_title": 1,
                                              "search_filename": 1, "created_at": 1}))
            rows.sort(key=lambda row: (rank(row), -created_ts(row), row["_id"]))
            page = rows[skip:skip + limit]
            if not page:
                return [], total
            docs = {d["_id"]: d for d in self.col.find({"_id": {"$in": [r["_id"] for r in page]}})}
            return [docs[r["_id"]] for r in page], total
        total = self.col.count_documents(query)
        cursor = self.col.find(query).sort([(sort, -1 if descending else 1), ("_id", 1)]).skip(skip).limit(limit)
        return list(cursor), total

    def summary(self) -> dict:
        counts = {s: 0 for s in STATUSES}
        total_bytes = 0
        for row in self.col.aggregate([{"$group": {"_id": "$status", "n": {"$sum": 1}, "bytes": {"$sum": "$size"}}}]):
            counts[row["_id"]] = row["n"]
            if row["_id"] == "complete":
                total_bytes = row["bytes"]
        return {"counts": counts, "stored_bytes": total_bytes}


def public(doc: dict) -> dict:
    """A document as the API returns it: ISO dates, no Mongo internals, handy links.
    The normalized search fields are internal — the API returns the original
    file name and title, never them."""
    out = {k: v for k, v in doc.items() if k != "_id" and k not in _SEARCH_FIELDS}
    for key in _DATE_FIELDS:
        if isinstance(out.get(key), datetime):
            value = out[key]
            out[key] = (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()
    uid = out.get("upload_id")
    if out.get("status") == "complete":
        out["download_url"] = f"{API_PREFIX}/videos/{uid}/download"
    if out.get("thumbnail_status") == "ready":
        out["thumbnail_url"] = f"{API_PREFIX}/videos/{uid}/thumbnail"
    return out
