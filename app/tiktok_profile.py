"""List a TikTok account's videos with yt-dlp (metadata only, no download).

The profile lister is the step before the existing link downloader: it turns
a username into the account's videos so the user can pick which ones to
download. It calls yt-dlp as a separate program, like `link_download` does
(current yt-dlp needs Python >= 3.11; this server runs on 3.9).

Safety: the input is normalised to a TikTok profile URL and checked with
`validate_url` first, so the feature cannot be pointed at the LAN — the
username rules are *on top of* those checks, never instead of them.

Slideshows: a photo post comes back from yt-dlp as a nested playlist entry
(`_type == "playlist"`), not a video. Those are skipped and counted, with a
note, because there is no video file to download. This is best-effort
detection — TikTok changes its pages often and yt-dlp breaks on it
regularly; when a profile cannot be read at all, yt-dlp's real error is
surfaced to the caller.
"""
from __future__ import annotations

import json
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from typing import Optional

from . import link_download
from .validation import safe_filename

# A TikTok username: letters, digits, dots and underscores, 1–24 chars.
_USERNAME_RE = re.compile(r"^[A-Za-z0-9._]{1,24}$")
_TIKTOK_HOSTS = {"tiktok.com", "www.tiktok.com", "m.tiktok.com", "vm.tiktok.com"}

# Profile listings are cached this long (seconds); reopening the panel does
# not hit TikTok again, and a re-list shortly after still sees fresh videos.
CACHE_TTL_SECONDS = 600
_CACHE_MAX_ENTRIES = 20
LIST_TIMEOUT = 120  # listing is metadata only; a slow profile fails cleanly
DEFAULT_PAGE_SIZE = 50


class TikTokProfileError(Exception):
    """The username is invalid, or yt-dlp could not read the profile."""


def normalize_username(raw: str) -> str:
    """Accept `@name`, `name`, or a TikTok profile link; return the bare name.

    Anything else — another host, a video link, a bad username — raises
    TikTokProfileError. The returned name is always run through
    `validate_url` on the constructed profile URL by the caller (see
    `profile_url`), so the LAN rules stay in force.
    """
    text = (raw or "").strip()
    if not text:
        raise TikTokProfileError("Enter a TikTok username or profile link.")
    if len(text) > 2048:
        raise TikTokProfileError("That username or link is too long.")
    if text.startswith("@"):
        name = text[1:]
    elif "://" in text or text.startswith("www.") or text.startswith("tiktok.com"):
        parsed = urllib.parse.urlparse(text if "://" in text else "https://" + text)
        if parsed.username or parsed.password:
            raise TikTokProfileError("Links with a username or password in them are not accepted.")
        host = (parsed.hostname or "").lower().rstrip(".")
        if host not in _TIKTOK_HOSTS:
            raise TikTokProfileError("That link is not a TikTok profile.")
        parts = [p for p in (parsed.path or "").split("/") if p]
        if len(parts) != 1 or not parts[0].startswith("@"):
            raise TikTokProfileError("That link is not a TikTok profile — paste the profile page, not a video.")
        name = parts[0][1:]
    else:
        name = text
    if not _USERNAME_RE.match(name):
        raise TikTokProfileError(
            "A TikTok username is 1–24 letters, digits, dots or underscores.")
    return name


def profile_url(username: str) -> str:
    """The public profile URL for a normalised username (validated first)."""
    url = f"https://www.tiktok.com/@{username}"
    return link_download.validate_url(url)


def _cookies_args(cookies: Optional[str]) -> list:
    """`--cookies <file>` for yt-dlp, or nothing when no cookies are set.

    A configured file that does not exist is a setup error, said plainly,
    rather than a cryptic yt-dlp failure.
    """
    if not cookies:
        return []
    import os
    if not os.path.isfile(cookies):
        raise TikTokProfileError(
            f"The cookies file in VIDEO_UPLOAD_YTDLP_COOKIES does not exist: {cookies}")
    return ["--cookies", cookies]


def _pick_thumbnail(entry: dict) -> Optional[str]:
    """The best thumbnail for a flat-playlist entry, or None.

    The widest https URL from the `thumbnails` list wins (yt-dlp lists them
    smallest-first, so the last one is *usually* the biggest — but width is
    the real signal, and some entries carry http or non-URL values that must
    never reach an <img>). Falls back to the `thumbnail` field; anything
    that is not an http(s) string is ignored.
    """
    best = None
    best_width = -1
    for cand in entry.get("thumbnails") or []:
        if not isinstance(cand, dict):
            continue
        url = cand.get("url")
        if not isinstance(url, str) or not url.startswith("https://"):
            continue
        width = cand.get("width")
        width = width if isinstance(width, (int, float)) else 0
        if width >= best_width:
            best, best_width = url, width
    if best is not None:
        return best
    thumb = entry.get("thumbnail")
    if isinstance(thumb, str) and thumb.startswith(("http://", "https://")):
        return thumb
    return None


def _parse_entry(entry: dict, username: str) -> Optional[dict]:
    """One flat-playlist entry -> a video dict, or None for a slideshow."""
    if not isinstance(entry, dict):
        return None
    if entry.get("_type") == "playlist":
        return None  # a photo slideshow, not a video
    video_id = entry.get("id")
    if not video_id:
        return None
    video_id = str(video_id)
    thumb = _pick_thumbnail(entry)
    upload_date = entry.get("upload_date")
    upload_date = str(upload_date) if upload_date else None
    duration = entry.get("duration")
    duration = float(duration) if isinstance(duration, (int, float)) else None
    views = entry.get("view_count")
    views = int(views) if isinstance(views, (int, float)) else None
    title = (entry.get("title") or entry.get("description") or "").strip()
    return {
        "id": video_id,
        "title": title,
        "thumbnail": thumb,
        "upload_date": upload_date,
        "duration": duration,
        "view_count": views,
        "url": entry.get("webpage_url") or f"https://www.tiktok.com/@{username}/video/{video_id}",
    }


# ------------------------------------------------------------------ thumbnail proxy
# TikTok thumbnails live on TikTok's image CDNs, commonly
# p16-pu-sign.tiktokcdn-us.com and similar `tiktokcdn-us.com` hosts — a
# different registrable domain from `*.tiktokcdn.com`, so a CSP allowlist
# can never cover them reliably, and direct hotlinking is fragile anyway.
# The browser therefore never loads a CDN URL directly: the frontend asks
# GET /api/v1/tiktok/thumbnail?url=... and the server fetches the image and hands
# back the bytes. The endpoint is unauthenticated (an <img> tag cannot send
# the X-API-Key header), and that is safe because the fetch is allowlisted
# to TikTok's image CDNs only — https, no credentials, no ports, no LAN
# hosts (validate_url's rules on top of the suffix check): it can only ever
# return a public TikTok image, never an arbitrary URL or an internal
# address. The one residual risk is DNS rebinding (a tiktokcdn name
# resolving to a private IP); that would need control of TikTok's own DNS,
# so it is accepted and documented here rather than silently ignored.
_THUMBNAIL_HOST_SUFFIXES = (".tiktokcdn.com", ".tiktokcdn-us.com")
THUMBNAIL_MAX_BYTES = 5 * 1024 * 1024
THUMBNAIL_TIMEOUT = 10  # seconds
THUMBNAIL_CACHE_TTL = 600  # seconds
_THUMB_CACHE_MAX_ENTRIES = 200
_THUMBNAIL_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                 "AppleWebKit/537.36 (KHTML, like Gecko) "
                 "Chrome/120.0.0.0 Safari/537.36")


def validate_thumbnail_url(raw: str) -> str:
    """Return the URL when it is a fetchable TikTok CDN image, else raise.

    https only, no credentials (validate_url), no ports, and the host must
    be a TikTok image CDN (`*.tiktokcdn.com` or `*.tiktokcdn-us.com`).
    `validate_url`'s own rejections are re-raised as TikTokProfileError so
    the proxy route answers 400 for every bad URL, never 500.
    """
    try:
        url = link_download.validate_url(raw)
    except link_download.LinkDownloadError as exc:
        raise TikTokProfileError(str(exc)) from exc
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise TikTokProfileError("Thumbnails must come from an https TikTok image address.")
    if parsed.port is not None:
        raise TikTokProfileError("Thumbnails must not carry a port.")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not any(host == suffix[1:] or host.endswith(suffix)
               for suffix in _THUMBNAIL_HOST_SUFFIXES):
        raise TikTokProfileError("That thumbnail is not from a TikTok image host.")
    return url


_thumb_cache: dict = {}
_thumb_lock = threading.Lock()


def _thumb_cache_get(url: str) -> Optional[tuple]:
    with _thumb_lock:
        hit = _thumb_cache.get(url)
        if hit is None:
            return None
        if time.monotonic() - hit[0] > THUMBNAIL_CACHE_TTL:
            del _thumb_cache[url]
            return None
        return hit[1]


def _thumb_cache_put(url: str, value: tuple) -> None:
    with _thumb_lock:
        if len(_thumb_cache) >= _THUMB_CACHE_MAX_ENTRIES:
            oldest = min(_thumb_cache, key=lambda k: _thumb_cache[k][0])
            del _thumb_cache[oldest]
        _thumb_cache[url] = (time.monotonic(), value)


def clear_thumbnail_cache() -> None:
    """Drop the thumbnail cache (tests)."""
    with _thumb_lock:
        _thumb_cache.clear()


def fetch_thumbnail(url: str, opener=None) -> tuple:
    """Fetch one TikTok CDN thumbnail image; returns (content_type, bytes).

    Cached briefly so re-rendering the grid does not re-fetch. Raises
    TikTokProfileError for a bad URL, a non-image reply, or an over-large
    reply; the caller's own network errors (timeout, refused connection)
    propagate so the route can answer 502.
    """
    url = validate_thumbnail_url(url)
    hit = _thumb_cache_get(url)
    if hit is not None:
        return hit
    open_url = opener or urllib.request.urlopen
    req = urllib.request.Request(url, headers={"User-Agent": _THUMBNAIL_UA})
    with open_url(req, timeout=THUMBNAIL_TIMEOUT) as resp:
        content_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if not content_type.startswith("image/"):
            raise TikTokProfileError("That thumbnail is not an image.")
        data = resp.read(THUMBNAIL_MAX_BYTES + 1)
    if len(data) > THUMBNAIL_MAX_BYTES:
        raise TikTokProfileError("That thumbnail is too large.")
    _thumb_cache_put(url, (content_type, data))
    return content_type, data


# ------------------------------------------------------------------ listing cache
# Keyed by (username, limit, offset): each page is its own yt-dlp call
# (--playlist-start/--playlist-end), so each page is cached on its own.
_cache: dict = {}
_cache_lock = threading.Lock()


def _cache_get(key: tuple) -> Optional[dict]:
    with _cache_lock:
        hit = _cache.get(key)
        if hit is None:
            return None
        if time.monotonic() - hit[0] > CACHE_TTL_SECONDS:
            del _cache[key]
            return None
        return hit[1]


def _cache_put(key: tuple, value: dict) -> None:
    with _cache_lock:
        if len(_cache) >= _CACHE_MAX_ENTRIES:
            oldest = min(_cache, key=lambda k: _cache[k][0])
            del _cache[oldest]
        _cache[key] = (time.monotonic(), value)


def clear_listing_cache() -> None:
    """Drop the whole listing cache (tests, and a fresh list on demand)."""
    with _cache_lock:
        _cache.clear()


def list_videos(username: str, ytdlp: str, cookies: Optional[str] = None,
                limit: int = DEFAULT_PAGE_SIZE, offset: int = 0,
                timeout: int = LIST_TIMEOUT) -> dict:
    """List one page of an account's videos, newest first.

    Returns {"username", "display_name", "videos", "total", "has_more",
    "skipped_slideshows"}. `limit`/`offset` page through the account
    (~50 at a time). Raises TikTokProfileError when yt-dlp is missing, the
    profile cannot be read, or the answer is unreadable — with yt-dlp's own
    error text when there is one.
    """
    username = normalize_username(username)
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    url = profile_url(username)
    key = (username, limit, offset)
    cached = _cache_get(key)
    if cached is not None:
        return {**cached, "cached": True}
    cmd = [ytdlp, "--flat-playlist", "-J", "--no-warnings",
           "--playlist-start", str(offset + 1),
           "--playlist-end", str(offset + limit),
           *_cookies_args(cookies), url]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, timeout=timeout)
    except FileNotFoundError as exc:
        raise TikTokProfileError("yt-dlp is not installed on this server.") from exc
    except subprocess.TimeoutExpired as exc:
        raise TikTokProfileError("Timed out reading that profile.") from exc
    if proc.returncode != 0:
        raise TikTokProfileError(
            link_download._last_lines(proc.stderr) or "yt-dlp could not read this profile.")
    try:
        info = json.loads(proc.stdout)
    except (json.JSONDecodeError, TypeError) as exc:
        raise TikTokProfileError("yt-dlp returned unreadable information for this profile.") from exc
    if not isinstance(info, dict) or not isinstance(info.get("entries"), list):
        raise TikTokProfileError("yt-dlp returned no video list for this profile.")
    videos, skipped = [], 0
    for entry in info["entries"]:
        parsed = _parse_entry(entry, username)
        if parsed is None:
            skipped += 1
        else:
            videos.append(parsed)
    total = info.get("playlist_count")
    total = int(total) if isinstance(total, (int, float)) else len(videos) + skipped
    display = (info.get("uploader") or info.get("uploader_id")
               or (info.get("title") or "").strip() or username)
    result = {
        "username": username,
        "display_name": display,
        "videos": videos,
        "total": total,
        "has_more": offset + len(videos) + skipped < total,
        "skipped_slideshows": skipped,
    }
    _cache_put(key, result)
    return {**result, "cached": False}


# ------------------------------------------------------------------ name templates
# Variables: {username} {date} (upload date, YYYYMMDD) {index} (1-based
# position in the batch) {id} (TikTok video id) {title} {n} (alias of
# {index}, used by bulk rename). Unknown {braces} are left alone and the
# filename cleaner turns them into underscores.

_TEMPLATE_VARS = ("username", "date", "index", "id", "title", "n")


def render_name(template: str, *, username: str = "", date: str = "",
                index: int = 1, video_id: str = "", title: str = "") -> str:
    """Render a name template and clean it into a safe file stem.

    Returns the stem only (no extension); the caller appends the extension.
    An empty template, or one that cleans down to nothing, falls back to the
    video id, then to "video".
    """
    values = {
        "username": username or "",
        "date": (date or "").strip(),
        "index": str(index),
        "n": str(index),
        "id": video_id or "",
        "title": (title or "").strip(),
    }
    rendered = template or ""
    for var in _TEMPLATE_VARS:
        rendered = rendered.replace("{" + var + "}", values[var])
    # A title may contain "/" — it is a separator in the name, not a path,
    # so turn it into "_" before cleaning (safe_filename on its own would
    # drop everything before the last slash).
    rendered = rendered.replace("/", "_").replace("\\", "_")
    stem = safe_filename(rendered) or ""
    if not stem or stem == "video":
        stem = safe_filename(video_id) or "video"
    return stem


def render_title(template: str, *, index: int = 1, title: str = "") -> str:
    """Render a bulk-rename title template (no filename cleaning).

    Titles keep their spaces and punctuation; only the length is clamped
    (the rename endpoint enforces 1–200 characters).
    """
    rendered = (template or "").replace("{index}", str(index)).replace("{n}", str(index))
    rendered = rendered.replace("{title}", (title or "").strip())
    return rendered.strip()[:200]
