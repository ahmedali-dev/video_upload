"""Download a video from a link (TikTok, YouTube, Instagram, ...) with yt-dlp.

The server calls yt-dlp as a separate program instead of importing it, so the
feature keeps working on Python 3.9, where current yt-dlp releases no longer
install: ``brew install yt-dlp`` (macOS, recommended — always current) or
``pip install yt-dlp`` both put a ``yt-dlp`` program on PATH. The program used
is ``Settings.ytdlp_path`` (``VIDEO_UPLOAD_YTDLP``).

Nothing here touches the network except yt-dlp itself, and certificate checks
are never disabled. A link is only fetched when its URL passes
:func:`validate_url`, and the downloaded file is verified (magic bytes, and
ffprobe when enabled) before it is registered like any other finished video.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import shutil
import subprocess
import threading
import urllib.parse
from pathlib import Path
from typing import Callable, Optional

# Best video at most 1080p, merged to MP4. TikTok serves a single MP4 anyway;
# YouTube/Instagram get video+audio merged, with an MP4 fallback.
FORMAT = ("bv[height<=1080][ext=mp4]+ba[ext=m4a]/bv[height<=1080]+ba/"
          "b[height<=1080][ext=mp4]/b[height<=1080]/b")
INFO_TIMEOUT = 60
DOWNLOAD_TIMEOUT = 1800  # 30 minutes; a slower link fails cleanly instead of hanging
_PROGRESS_PREFIX = "LINKDL "


class LinkDownloadError(Exception):
    """The link could not be downloaded, or the result is not a usable video."""


def validate_url(raw: str) -> str:
    """Return the URL when it is a fetchable public video link, else raise.

    Rejects anything that is not http(s), URLs with embedded credentials, and
    hosts that point back at this machine or a private network (a link must
    never make the server fetch its own LAN).
    """
    url = (raw or "").strip()
    if not url or len(url) > 2048:
        raise LinkDownloadError("Give a video link (up to 2048 characters).")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise LinkDownloadError("The link must start with http:// or https://.")
    if parsed.username or parsed.password:
        raise LinkDownloadError("Links with a username or password in them are not accepted.")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or host == "localhost" or host.endswith(".local"):
        raise LinkDownloadError("That link does not point at a public video page.")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and (ip.is_private or ip.is_loopback or ip.is_link_local
                           or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
        raise LinkDownloadError("That link does not point at a public video page.")
    return url


def ytdlp_available(ytdlp_path: str) -> bool:
    """True when the yt-dlp program can be run (a path or a name on PATH)."""
    if not ytdlp_path:
        return False
    if os.path.sep in ytdlp_path:
        return os.path.isfile(ytdlp_path) and os.access(ytdlp_path, os.X_OK)
    return shutil.which(ytdlp_path) is not None


def _last_lines(text: str, count: int = 3) -> str:
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return " ".join(lines[-count:])[:300]


def fetch_info(url: str, ytdlp: str, timeout: int = INFO_TIMEOUT,
               cookies: Optional[str] = None) -> dict:
    """Ask yt-dlp what a link is, without downloading it.

    Returns {"title", "site", "duration", "size", "ext"}. Raises
    LinkDownloadError when the link is not a video yt-dlp can read.
    """
    cmd = [ytdlp, "--no-playlist", "--skip-download", "-J", "--no-warnings"]
    if cookies:
        cmd += ["--cookies", cookies]
    cmd.append(url)
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout)
    except FileNotFoundError as exc:
        raise LinkDownloadError("yt-dlp is not installed on this server.") from exc
    except subprocess.TimeoutExpired as exc:
        raise LinkDownloadError("Timed out reading that link.") from exc
    if proc.returncode != 0:
        raise LinkDownloadError(_last_lines(proc.stderr) or "yt-dlp could not read this link.")
    try:
        info = json.loads(proc.stdout)
    except (json.JSONDecodeError, TypeError) as exc:
        raise LinkDownloadError("yt-dlp returned unreadable information for this link.") from exc
    if not isinstance(info, dict) or info.get("_type") == "playlist":
        raise LinkDownloadError("That link is a playlist or channel, not a single video.")
    size = info.get("filesize") or info.get("filesize_approx")
    return {
        "title": (info.get("title") or "video").strip() or "video",
        "site": info.get("extractor_key") or info.get("extractor") or "",
        "duration": info.get("duration"),
        "size": int(size) if isinstance(size, (int, float)) else None,
        "ext": (info.get("ext") or "mp4").lower(),
    }


def _parse_progress(line: str, on_progress: Optional[Callable]) -> None:
    """Feed one `--progress-template` line to the callback, if it matches."""
    if on_progress is None or not line.startswith(_PROGRESS_PREFIX):
        return
    parts = line[len(_PROGRESS_PREFIX):].split()
    if len(parts) != 3:
        return
    try:
        percent = float(parts[0].rstrip("%"))
    except ValueError:
        percent = None
    def _num(text: str) -> Optional[int]:
        try:
            return int(text)
        except ValueError:
            return None
    on_progress(_num(parts[1]), _num(parts[2]), percent)


def download(url: str, dest_dir: Path, ytdlp: str, max_bytes: int,
             on_progress: Optional[Callable] = None,
             timeout: int = DOWNLOAD_TIMEOUT, cookies: Optional[str] = None) -> Path:
    """Download the link into ``dest_dir`` and return the finished video file.

    Progress (downloaded bytes, total bytes, percent) is reported through
    ``on_progress``. Anything else — a failed download, a file that never
    appears — raises LinkDownloadError.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    cmd = [ytdlp, "--no-playlist", "--newline", "--no-warnings",
           "--progress-template",
           _PROGRESS_PREFIX.strip() + " %(progress._percent_str)s "
           "%(progress.downloaded_bytes)s %(progress.total_bytes)s",
           "-f", FORMAT, "--merge-output-format", "mp4", "--remux-video", "mp4",
           "--max-filesize", str(max_bytes)]
    if cookies:
        cmd += ["--cookies", cookies]
    cmd += ["-o", str(dest_dir / "video.%(ext)s"), url]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, bufsize=1)
    # The worker thread reads the combined output; a watchdog kills a download
    # that produces nothing for the whole timeout instead of hanging forever.
    timer = threading.Timer(timeout, proc.kill)
    tail: list = []
    try:
        timer.start()
        for line in proc.stdout:  # type: ignore[union-attr]
            line = line.rstrip("\n")
            tail.append(line)
            del tail[:-5]
            _parse_progress(line, on_progress)
        proc.wait()
    except FileNotFoundError as exc:
        raise LinkDownloadError("yt-dlp is not installed on this server.") from exc
    finally:
        timer.cancel()
    if proc.returncode != 0:
        raise LinkDownloadError(_last_lines("\n".join(tail)) or "The download failed.")
    files = [p for p in dest_dir.iterdir()
             if p.is_file() and p.suffix.lower() not in (".part", ".ytdl", ".tmp")]
    if not files:
        raise LinkDownloadError("yt-dlp finished but left no video file behind.")
    return max(files, key=lambda p: p.stat().st_size)


def sha256_file(path: Path) -> str:
    """SHA-256 of a file, streamed so a 2 GB video never sits in memory."""
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
