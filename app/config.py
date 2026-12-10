"""Runtime settings, read from environment variables (prefix VIDEO_UPLOAD_)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

MiB = 1024 * 1024
GiB = 1024 * MiB

DEFAULT_EXTENSIONS = frozenset({".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi"})

# Every JSON/file endpoint lives under this prefix (v40). The pages are at
# /dashboard, /upload, /whatsapp; /health stays at the root too.
API_PREFIX = "/api/v1"


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    # If None, authentication is disabled (a warning is logged at startup).
    api_key: str | None = None
    # Address the server binds to (set it to the same host you pass to uvicorn).
    # With no API key, starting on anything but a loopback address is refused
    # unless allow_no_auth is set (see load_settings).
    host: str = "127.0.0.1"
    allow_no_auth: bool = False
    # Signs download links (POST /api/v1/videos/{id}/link and the WAHA links). When
    # unset, the master key signs them — set a separate secret so a leaked
    # link never exposes the key that can upload, delete or send.
    link_secret: str | None = None
    # May call GET routes only (lists, thumbnails, signed-link downloads).
    # It can never upload, delete, rename or send WhatsApp.
    readonly_key: str | None = None
    # Serve downloads through the reverse proxy instead of Python: when set
    # (e.g. "/internal"), a download is an empty 200 with an X-Accel-Redirect
    # to this prefix + the file's internal path. The proxy must map that
    # prefix to the data directory; authorization still happens in Python
    # first, and Range requests are the proxy's job.
    accel_redirect_prefix: str | None = None
    # Switch off /api/v1/docs, /api/v1/redoc and /api/v1/openapi.json (default: on).
    disable_docs: bool = True
    # Answer the pre-v40 root API paths (/uploads, /videos, /whatsapp/send,
    # ...) and /v1/front-end/* pages with a 308 redirect to the new
    # /api/v1/... and /dashboard-style paths, so existing clients (the 41
    # Real Estate app, signed links already handed out) keep working.
    # Default: on. Turn off once every client uses the new paths; the
    # redirects are removed one release after the real-estate app moves.
    legacy_redirects: bool = True
    max_upload_bytes: int = 20 * GiB
    # Disk space that must stay free after reserving room for all active uploads.
    min_free_bytes: int = 2 * GiB
    # Unfinished uploads untouched for this long are deleted by the cleanup job.
    stale_after_seconds: int = 24 * 3600
    cleanup_interval_seconds: int = 600
    # Incoming data is buffered up to this size before each disk write.
    write_buffer_bytes: int = 4 * MiB
    # Advisory chunk size returned to clients; the server accepts any size.
    recommended_chunk_bytes: int = 16 * MiB
    hash_read_bytes: int = 4 * MiB
    allowed_extensions: frozenset[str] = DEFAULT_EXTENSIONS
    verify_with_ffprobe: bool = False
    # Browser origins allowed to call this server directly (only needed when a
    # web page on another origin uploads straight to it).
    cors_origins: tuple[str, ...] = ()
    # MongoDB catalogue of every upload (powers GET /api/v1/uploads and the dashboard). None = disabled;
    # uploading and downloading never depend on it.
    mongo_uri: str | None = None
    mongo_db: str = "video_upload"
    mongo_collection: str = "videos"
    # Thumbnails / probing use these programs (looked up on PATH when not a full path).
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    # Video downloader for "download from a link" (TikTok / YouTube / Instagram):
    # the yt-dlp program (brew install yt-dlp, or pip install yt-dlp). The server
    # calls it as a separate program so the feature keeps working on Python 3.9,
    # where current yt-dlp releases no longer install.
    ytdlp_path: str = "yt-dlp"
    # Optional cookies file for yt-dlp (Netscape format, e.g. exported from
    # the browser). TikTok profiles that need a login — private accounts, or
    # a profile yt-dlp cannot read anonymously — only work with this set.
    # The file is passed to yt-dlp with --cookies; it is never read by the
    # server itself. Unset = anonymous (most public profiles work).
    ytdlp_cookies: str | None = None
    thumbnail_width: int = 1080
    thumbnail_height: int = 1920
    # WhatsApp sending through WAHA (set WAHA_URL) or Neonize (Python 3.10+ and `pip install neonize`).
    whatsapp_enabled: bool = False
    # Refuse to start if WhatsApp could not be logged in (default: log it and start without WhatsApp).
    whatsapp_required: bool = False
    whatsapp_backend: str = "neonize"           # "waha" (HTTP API in Docker) or "neonize" (Python library)
    waha_url: str = "http://localhost:3000"
    waha_api_key: str | None = None
    waha_session: str = "default"
    # Address of THIS server as WAHA sees it (e.g. http://host.docker.internal:8000). Videos too big to send
    # inline are handed to WAHA as a signed link it downloads itself.
    public_url: str | None = None
    whatsapp_session: Path | None = None       # default: <data_dir>/whatsapp/session.db
    whatsapp_login_timeout_seconds: int = 300  # how long start-up waits for the QR code to be scanned
    whatsapp_pair_phone: str | None = None     # log in with a code typed on the phone instead of a QR
    whatsapp_country_code: str | None = None   # added to numbers written like 05xxxxxxxx
    whatsapp_video_max_bytes: int = 180 * MiB  # larger videos are sent as a document, not a playable video
    whatsapp_queue_delay_seconds: float = 1.0  # pause between two queued sends (be gentle with WhatsApp)
    # How many queue workers send at the same time. WAHA (an HTTP API) can send to
    # different numbers in parallel; Neonize (one in-process client, whole file in
    # memory) must stay at 1. The default below follows the backend; 1..10.
    whatsapp_workers: int = 1
    # Send several videos to the SAME number at the same time (default: off).
    # Off keeps one person's videos in order, one at a time. On is faster for
    # a batch to one person, but the videos may arrive in any order.
    whatsapp_parallel_same_number: bool = False
    whatsapp_convert: bool = True              # make videos MP4/H.264/AAC (what WhatsApp plays) before sending them as video
    whatsapp_convert_timeout_seconds: int = 3600
    # Build the WhatsApp-ready copy as soon as an upload completes, so a later
    # send starts with the conversion already done (default: on).
    whatsapp_prewarm: bool = True
    # H.264 encoder for conversions and resizes: "auto" detects h264_videotoolbox
    # (macOS) or h264_nvenc (NVIDIA) with a 1-second test encode, and falls back
    # to libx264. An explicit name is used when its test encode works.
    ffmpeg_encoder: str = "auto"
    # Resizes and conversions never make a frame taller than this (never upscale).
    whatsapp_target_height: int = 720
    # Quality of the re-encode in prepare_for_whatsapp (libx264 only; hardware
    # encoders use a bitrate target instead). Higher = smaller / lower quality.
    whatsapp_crf: int = 28
    # Compress a playable video to a small WhatsApp copy: a video over
    # `whatsapp_compress_min_bytes` and taller than `whatsapp_compress_height`
    # is re-encoded to that height at this CRF (libx264; hardware encoders
    # use a bitrate target instead) — even when it is already MP4/H.264/AAC,
    # which used to go out as-is at full size. Small or short videos are
    # sent untouched, and documents are never compressed.
    whatsapp_compress_height: int = 480
    whatsapp_compress_crf: int = 30
    whatsapp_compress_min_bytes: int = 16 * MiB
    whatsapp_batch_max: int = 50               # most jobs one request may add (recipients x videos)
    whatsapp_image_batch_max: int = 2000       # same, for thumbnail-image sends (recipients x images)
    whatsapp_max_bytes: int = 2000 * MiB       # WhatsApp's own cap is 2 GB. (Neonize holds the whole file in memory: lower this if you use it.)

    @property
    def staging_dir(self) -> Path:
        # Same parent as final_dir so the final rename stays on one filesystem
        # (atomic and instant, no copy of a multi-GB file).
        return self.data_dir / "staging"

    @property
    def final_dir(self) -> Path:
        return self.data_dir / "videos"

    @property
    def whatsapp_convert_dir(self) -> Path:
        return self.data_dir / "whatsapp" / "convert"

    @property
    def whatsapp_queue_path(self) -> Path:
        return self.data_dir / "whatsapp" / "queue.db"

    @property
    def tiktok_batches_path(self) -> Path:
        return self.data_dir / "tiktok" / "batches.db"

    @property
    def whatsapp_session_path(self) -> Path:
        return self.whatsapp_session or (self.data_dir / "whatsapp" / "session.db")

    @property
    def thumbnails_dir(self) -> Path:
        return self.data_dir / "thumbnails"

    @property
    def extracts_dir(self) -> Path:
        # Frames cut from videos by the thumbnail extractor (data/extracts/<thumb id>.<ext>
        # plus index.json, the manifest that ties each frame to its video and timestamp).
        return self.data_dir / "extracts"

    @property
    def registry_dir(self) -> Path:
        # One small JSON file per completed upload. Unlike staging/, nothing sweeps
        # this directory: it is what proves a file in videos/ came through this service.
        return self.data_dir / "registry"


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(f"VIDEO_UPLOAD_{name}")
    return value if value not in (None, "") else default


def _flag(name: str, default: bool = False) -> bool:
    value = _env(name)
    if value is None:
        return default
    value = value.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off", ""}:
        return False
    try:
        return int(value) != 0      # any nonzero number ("2", "10", ...) also means on
    except ValueError:
        return False


def load_settings() -> Settings:
    backend = (_env("WHATSAPP_BACKEND") or ("waha" if _env("WAHA_URL") else "neonize")).lower()
    workers_env = _env("WHATSAPP_WORKERS")
    # Default: 5 parallel workers on WAHA, 1 on Neonize (its client is not
    # thread-safe). An explicit value is honoured, clamped to 1..10.
    workers = int(workers_env) if workers_env else (5 if backend == "waha" else 1)
    workers = max(1, min(10, workers))
    extensions = _env("ALLOWED_EXTENSIONS")
    allowed = (
        frozenset(
            e.strip().lower() if e.strip().startswith(".") else "." + e.strip().lower()
            for e in extensions.split(",")
            if e.strip()
        )
        if extensions
        else DEFAULT_EXTENSIONS
    )
    settings = Settings(
        data_dir=Path(_env("DATA_DIR", "./data")).expanduser().resolve(),
        api_key=_env("API_KEY"),
        host=_env("HOST", "127.0.0.1"),
        allow_no_auth=_flag("ALLOW_NO_AUTH"),
        link_secret=_env("LINK_SECRET"),
        readonly_key=_env("READONLY_KEY"),
        accel_redirect_prefix=(_env("ACCEL_REDIRECT_PREFIX") or "").rstrip("/") or None,
        disable_docs=_flag("DISABLE_DOCS", True),
        legacy_redirects=_flag("LEGACY_REDIRECTS", True),
        max_upload_bytes=int(float(_env("MAX_UPLOAD_GB", "20")) * GiB),
        min_free_bytes=int(float(_env("MIN_FREE_GB", "2")) * GiB),
        stale_after_seconds=int(float(_env("STALE_HOURS", "24")) * 3600),
        cleanup_interval_seconds=int(float(_env("CLEANUP_INTERVAL_MINUTES", "10")) * 60),
        write_buffer_bytes=int(float(_env("WRITE_BUFFER_MB", "4")) * MiB),
        recommended_chunk_bytes=int(float(_env("CHUNK_MB", "16")) * MiB),
        allowed_extensions=allowed,
        verify_with_ffprobe=_flag("VERIFY_FFPROBE", True),
        mongo_uri=_env("MONGO_URI"),
        mongo_db=_env("MONGO_DB", "video_upload"),
        mongo_collection=_env("MONGO_COLLECTION", "videos"),
        ffmpeg_path=_env("FFMPEG", "ffmpeg"),
        ffprobe_path=_env("FFPROBE", "ffprobe"),
        ytdlp_path=_env("YTDLP", "yt-dlp"),
        ytdlp_cookies=_env("YTDLP_COOKIES"),
        thumbnail_width=int(_env("THUMBNAIL_WIDTH", "1080")),
        thumbnail_height=int(_env("THUMBNAIL_HEIGHT", "1920")),
        whatsapp_enabled=_flag("WHATSAPP"),
        whatsapp_required=_flag("WHATSAPP_REQUIRED"),
        whatsapp_backend=backend,
        waha_url=_env("WAHA_URL", "http://localhost:3000"),
        waha_api_key=_env("WAHA_API_KEY"),
        waha_session=_env("WAHA_SESSION", "default"),
        public_url=(_env("PUBLIC_URL") or "").rstrip("/") or None,
        whatsapp_session=Path(_env("WHATSAPP_SESSION")).expanduser().resolve() if _env("WHATSAPP_SESSION") else None,
        whatsapp_login_timeout_seconds=int(float(_env("WHATSAPP_LOGIN_TIMEOUT", "300"))),
        whatsapp_pair_phone=_env("WHATSAPP_PHONE"),
        whatsapp_country_code=_env("WHATSAPP_COUNTRY_CODE"),
        whatsapp_video_max_bytes=int(float(_env("WHATSAPP_VIDEO_MAX_MB", "180")) * MiB),
        whatsapp_max_bytes=int(float(_env("WHATSAPP_MAX_MB", "2000")) * MiB),
        whatsapp_queue_delay_seconds=float(_env("WHATSAPP_QUEUE_DELAY", "1")),
        whatsapp_workers=workers,
        whatsapp_parallel_same_number=_flag("WHATSAPP_PARALLEL_SAME_NUMBER", False),
        whatsapp_batch_max=int(_env("WHATSAPP_BATCH_MAX", "50")),
        whatsapp_image_batch_max=int(_env("WHATSAPP_IMAGE_BATCH_MAX", "2000")),
        whatsapp_convert=_flag("WHATSAPP_CONVERT", True),
        whatsapp_prewarm=_flag("WHATSAPP_PREWARM", True),
        ffmpeg_encoder=(_env("FFMPEG_ENCODER", "auto") or "auto").strip().lower(),
        whatsapp_target_height=int(_env("WHATSAPP_TARGET_HEIGHT", "720")),
        whatsapp_crf=int(_env("WHATSAPP_CRF", "28")),
        whatsapp_compress_height=int(_env("WHATSAPP_COMPRESS_HEIGHT", "480")),
        whatsapp_compress_crf=int(_env("WHATSAPP_COMPRESS_CRF", "30")),
        whatsapp_compress_min_bytes=int(float(_env("WHATSAPP_COMPRESS_MIN_MB", "16")) * MiB),
        cors_origins=tuple(o.strip() for o in (_env("CORS_ORIGINS") or "").split(",") if o.strip()),
    )
    if settings.api_key is not None and len(settings.api_key) < 32:
        raise ValueError("VIDEO_UPLOAD_API_KEY must be at least 32 characters long")
    if (settings.api_key is None and settings.host not in ("127.0.0.1", "localhost", "::1")
            and not settings.allow_no_auth):
        raise ValueError(
            "Refusing to start without VIDEO_UPLOAD_API_KEY on a non-local bind address "
            f"({settings.host!r}). Set a key of at least 32 characters, bind to 127.0.0.1, "
            "or set VIDEO_UPLOAD_ALLOW_NO_AUTH=1 if you really mean to run open on this network")
    return settings
