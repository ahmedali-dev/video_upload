"""ffprobe / ffmpeg helpers: read a video's properties and cut a thumbnail from it.

Every function is blocking (call it from a worker thread) and never raises for a bad or
unreadable video: it returns an empty result instead, so a broken file cannot break an upload.
Programs are run with an argument list (no shell), and the file is always an absolute path
we built ourselves, never something taken from a request. Every ffmpeg/ffprobe call also
passes `-protocol_whitelist file,pipe` before its input, so a crafted filename can never make
ffmpeg fetch a URL or another protocol (the lavfi test encode allows `lavfi` too).
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional, Tuple

log = logging.getLogger("video_upload.media")


def available(program: str) -> bool:
    return shutil.which(program) is not None


def probe(path: Path, ffprobe: str = "ffprobe", timeout: int = 60) -> dict:
    """Return duration_seconds, width, height, video_codec, bit_rate (any may be missing)."""
    exe = shutil.which(ffprobe)
    if exe is None:
        return {}
    try:
        result = subprocess.run(
            [exe, "-v", "error", "-protocol_whitelist", "file,pipe",
             "-print_format", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
        )
        data = json.loads(result.stdout or "{}")
    except (subprocess.SubprocessError, OSError, ValueError):
        return {}
    out: dict = {}
    fmt = data.get("format") or {}
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
    for key, source, cast in (
        ("duration_seconds", fmt.get("duration") or video.get("duration"), float),
        ("bit_rate", fmt.get("bit_rate"), int),
        ("width", video.get("width"), int),
        ("height", video.get("height"), int),
    ):
        try:
            if source is not None:
                out[key] = cast(source)
        except (TypeError, ValueError):
            pass
    if video.get("codec_name"):
        out["video_codec"] = str(video["codec_name"])
    return out


def pick_moment(duration: float | None) -> float:
    """Where to grab the frame: 10% in (skips black intros), but never past 10 s."""
    if not duration or duration <= 0:
        return 0.0
    return round(min(duration * 0.1, 10.0), 2)


def extract_frame(source: Path, destination: Path, at: float, *, format: str = "jpg", quality: int = 90,
                  width: int | None = None, height: int | None = None, ffmpeg: str = "ffmpeg",
                  timeout: int = 120, errors: list | None = None) -> bool:
    """Cut one frame at `at` seconds into `destination` (atomically). Returns True on success.

    `format` is jpg (lossy, quality 1-100 mapped to ffmpeg q:v 31-2), png (lossless) or webp
    (quality 1-100). `width`/`height` scale the frame (one of them alone keeps the aspect ratio);
    without either, the frame keeps the video's own resolution. Like `make_thumbnail`, a seek past
    the end yields no frame, so it falls back to the first frame. Blocking: run it in a worker thread.
    """
    def fail(message: str) -> bool:
        log.warning("Frame extraction for %s failed: %s", source.name, message)
        if errors is not None:
            errors.append(message)
        return False

    if format not in ("jpg", "png", "webp"):
        return fail(f"unknown image format {format!r}")
    exe = shutil.which(ffmpeg)
    if exe is None:
        return fail(f"ffmpeg not found (looked for {ffmpeg!r}); install it or set VIDEO_UPLOAD_FFMPEG to its full path")
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = destination.with_name(destination.stem + ".tmp." + format)
    filters = []
    if width and height:
        filters.append(f"scale={int(width)}:{int(height)}")
    elif width:
        filters.append(f"scale={int(width)}:-2")
    elif height:
        filters.append(f"scale=-2:{int(height)}")
    last_error = ""
    for moment in dict.fromkeys([max(0.0, at), 0.0]):
        tmp.unlink(missing_ok=True)
        cmd = [exe, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
               "-ss", f"{moment:.3f}", "-protocol_whitelist", "file,pipe", "-i", str(source),
               "-frames:v", "1", "-an", "-sn"]
        if filters:
            cmd += ["-vf", ",".join(filters)]
        if format == "jpg":
            cmd += ["-q:v", str(max(2, min(31, round(31 - (max(1, min(100, quality)) - 1) * 29 / 99))))]
        elif format == "webp":
            cmd += ["-q:v", str(max(1, min(100, quality)))]
        cmd.append(str(tmp))
        try:
            result = subprocess.run(cmd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
        except (subprocess.SubprocessError, OSError) as exc:
            tmp.unlink(missing_ok=True)
            return fail(f"could not run ffmpeg: {exc}")
        if result.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
            os.replace(tmp, destination)
            return True
        if result.returncode != 0:
            last_error = result.stderr.decode(errors="replace").strip()[-300:] or f"ffmpeg exited with {result.returncode}"
        else:
            last_error = "ffmpeg produced no image"
    tmp.unlink(missing_ok=True)
    return fail(last_error)


def make_thumbnail(source: Path, destination: Path, *, width: int = 1080, height: int | None = None,
                   at: float = 0.0, ffmpeg: str = "ffmpeg", timeout: int = 90, errors: list | None = None) -> bool:
    """Write a JPEG of one frame to `destination` (atomically). Returns True on success.

    The frame is scaled to cover a `width` x `height` portrait frame (9:16 by default:
    `height` defaults to width * 16 / 9) and centre-cropped to it, so the thumbnail is a
    tall 1080x1920-style cover for the library's vertical cards. When it fails, the reason
    (ffmpeg's own message) is appended to `errors` if a list is given.
    """
    if height is None:
        height = round(width * 16 / 9)
    def fail(message: str) -> bool:
        log.warning("Thumbnail for %s failed: %s", source.name, message)
        if errors is not None:
            errors.append(message)
        return False

    exe = shutil.which(ffmpeg)
    if exe is None:
        return fail(f"ffmpeg not found (looked for {ffmpeg!r}); install it or set VIDEO_UPLOAD_FFMPEG to its full path")
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = destination.with_name(destination.stem + ".tmp.jpg")
    last_error = ""
    # A seek past the end yields no frame, so fall back to the first frame. An image file has only
    # one frame, and `-ss` before `-i` skips it entirely, so images are read without seeking.
    moments = [None] if source.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp") else dict.fromkeys([max(0.0, at), 0.0])
    for moment in moments:
        tmp.unlink(missing_ok=True)
        cmd = [exe, "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
        if moment is not None:
            cmd += ["-ss", f"{moment:.2f}"]
        cmd += ["-protocol_whitelist", "file,pipe", "-i", str(source),
                "-frames:v", "1", "-an", "-sn", "-vf", f"scale={int(width)}:{int(height)}:force_original_aspect_ratio=increase,crop={int(width)}:{int(height)}",
                "-q:v", "4", str(tmp)]
        try:
            result = subprocess.run(cmd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
        except (subprocess.SubprocessError, OSError) as exc:
            tmp.unlink(missing_ok=True)
            return fail(f"could not run ffmpeg: {exc}")
        if result.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
            os.replace(tmp, destination)
            return True
        if result.returncode != 0:
            last_error = result.stderr.decode(errors="replace").strip()[-300:] or f"ffmpeg exited with {result.returncode}"
        else:
            last_error = "ffmpeg produced no image"
    tmp.unlink(missing_ok=True)
    return fail(last_error)


# --------------------------------------------------------------------------- WhatsApp-ready video


class ConvertError(Exception):
    """The video could not be made WhatsApp-ready (ffmpeg missing, failed or timed out)."""


def whatsapp_copy_path(directory: Path, stored_as: str) -> Path:
    """Where the WhatsApp-ready copy of a stored video lives."""
    return directory / (Path(stored_as).stem + ".wa.mp4")


# --------------------------------------------------------------------------- H.264 encoder


_encoder_cache: dict = {}          # (ffmpeg path, preference) -> encoder name
_encoder_lock = threading.Lock()


def _encoders_listed(ffmpeg: str) -> set:
    """Encoder names from `ffmpeg -encoders` (empty when ffmpeg is missing)."""
    exe = shutil.which(ffmpeg)
    if exe is None:
        return set()
    try:
        result = subprocess.run([exe, "-hide_banner", "-encoders"], capture_output=True, text=True,
                                timeout=30, stdin=subprocess.DEVNULL)
    except (subprocess.SubprocessError, OSError):
        return set()
    names = set()
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and len(parts[0]) == 6 and set(parts[0]) <= set("VASD..."):
            names.add(parts[1])
    return names


def _test_encode(ffmpeg: str, encoder: str) -> bool:
    """True when `encoder` really works: a 1-second encode of generated video."""
    exe = shutil.which(ffmpeg)
    if exe is None:
        return False
    cmd = [exe, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-protocol_whitelist", "file,pipe,lavfi", "-i", "testsrc=duration=1:size=320x240:rate=30",
           "-frames:v", "30", "-c:v", encoder, "-pix_fmt", "yuv420p", "-f", "null", "-"]
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
    except (subprocess.SubprocessError, OSError):
        return False
    return result.returncode == 0


def detect_encoder(ffmpeg: str = "ffmpeg", preference: str = "auto") -> str:
    """The H.264 encoder to use, detected once per ffmpeg binary and cached.

    "auto" tries h264_videotoolbox (macOS) then h264_nvenc (NVIDIA), each
    verified with a 1-second test encode; anything else — a missing encoder,
    a failed test, or an explicit name that does not work — falls back to
    libx264. Hardware encoders are much faster than libx264 on long videos.
    """
    key = (ffmpeg, preference)
    with _encoder_lock:
        if key in _encoder_cache:
            return _encoder_cache[key]
    if preference != "auto":
        chosen = preference if _test_encode(ffmpeg, preference) else "libx264"
    else:
        listed = _encoders_listed(ffmpeg)
        chosen = "libx264"
        for candidate in ("h264_videotoolbox", "h264_nvenc"):
            if candidate in listed and _test_encode(ffmpeg, candidate):
                chosen = candidate
                break
    with _encoder_lock:
        _encoder_cache[key] = chosen
    return chosen


def _video_codec_args(encoder: str, *, crf: int | None = None, bitrate_kbps: int | None = None) -> list:
    """ffmpeg flags for an H.264 encode with `encoder`.

    libx264 uses CRF (quality); hardware encoders have no CRF, so they get a
    bitrate target (with maxrate/bufsize at twice the target, as in resize).
    """
    if encoder == "h264_nvenc":
        args = ["-c:v", "h264_nvenc", "-preset", "p4"]
    elif encoder == "h264_videotoolbox":
        args = ["-c:v", "h264_videotoolbox"]
    else:
        args = ["-c:v", "libx264", "-preset", "veryfast"]
        if crf is not None:
            args += ["-crf", str(crf)]
    if bitrate_kbps is not None:
        args += ["-b:v", f"{bitrate_kbps}k", "-maxrate", f"{bitrate_kbps * 2}k",
                 "-bufsize", f"{bitrate_kbps * 2}k"]
    return args


def _bitrate_for_height(height: int) -> int:
    """Video bitrate (kbps) for a hardware encode at this output height."""
    if height <= 480:
        return 2500
    if height <= 720:
        return 4500
    if height <= 1080:
        return 8000
    return 12000


def _fit_bitrate(target_bytes: int, duration_seconds: float, height: int) -> int:
    """Video bitrate (kbps) that makes a clip of this duration fit under
    `target_bytes` (95% of it, leaving room for audio), capped at the height's
    usual bitrate — so a short clip is not given a silly 45 Mbps target."""
    audio_kbps = 128
    video_kbps = max(150, int(target_bytes * 0.95 * 8 / duration_seconds / 1000) - audio_kbps - 64)
    return min(video_kbps, _bitrate_for_height(height))


def _run_ffmpeg(cmd: list, part: Path, timeout: int) -> subprocess.CompletedProcess:
    """Run one ffmpeg command. Timeout / launch failures raise ConvertError."""
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        part.unlink(missing_ok=True)
        raise ConvertError(f"conversion took longer than {timeout // 60} minutes") from exc
    except (subprocess.SubprocessError, OSError) as exc:
        part.unlink(missing_ok=True)
        raise ConvertError(f"could not run ffmpeg: {exc}") from exc


def _run_encode(build_cmd, part: Path, timeout: int, encoder: str) -> subprocess.CompletedProcess:
    """Run the ffmpeg command built by build_cmd(encoder).

    On failure with a hardware encoder, rebuild with libx264 and try once
    more — a machine whose encoder is listed but broken still gets a video.
    """
    result = _run_ffmpeg(build_cmd(encoder), part, timeout)
    if result.returncode != 0 and encoder != "libx264":
        log.warning("ffmpeg with %s failed; retrying with libx264", encoder)
        part.unlink(missing_ok=True)
        result = _run_ffmpeg(build_cmd("libx264"), part, timeout)
    return result


def _check_encode(result: subprocess.CompletedProcess, part: Path) -> None:
    if result.returncode != 0 or not part.exists() or part.stat().st_size == 0:
        part.unlink(missing_ok=True)
        detail = result.stderr.decode(errors="replace").strip()[-300:] or f"ffmpeg exited with {result.returncode}"
        raise ConvertError(detail)


def _stream_info(path: Path, ffprobe: str, timeout: int = 60) -> Optional[dict]:
    """The codecs of the first video and audio stream; None if the file cannot be read as a video."""
    exe = shutil.which(ffprobe)
    if exe is None:
        return None
    try:
        result = subprocess.run([exe, "-v", "error", "-protocol_whitelist", "file,pipe",
                                 "-print_format", "json", "-show_streams", str(path)],
                                capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        streams = json.loads(result.stdout or "{}").get("streams", [])
    except (subprocess.SubprocessError, OSError, ValueError):
        return None
    video = next((x for x in streams if x.get("codec_type") == "video"), None)
    if video is None:
        return None
    audio = next((x for x in streams if x.get("codec_type") == "audio"), None)
    return {"video": video.get("codec_name"), "pix_fmt": video.get("pix_fmt"),
            "audio": audio.get("codec_name") if audio else None}


def prepare_for_whatsapp(source: Path, copy_path: Path, *, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe",
                         timeout: int = 3600, encoder: str = "auto", target_height: int = 720,
                         crf: int = 26, target_bytes: int | None = None,
                         compress_height: int = 480, compress_crf: int = 30,
                         compress_min_bytes: int = 16 * 1024 * 1024) -> Tuple[Path, str]:
    """Make `source` something WhatsApp plays as a video: MP4, H.264 video, AAC audio.

    Returns (path_to_send, how):
      "unchecked"   the file could not be analysed (no ffprobe, not a video): left untouched, `source` returned
      "as-is"       already MP4 / H.264 / AAC and too small or too short to compress: `source` returned
      "cached"      a WhatsApp-ready copy made earlier is still current
      "remuxed"     H.264 in another container (for example .mov): repackaged as MP4 without re-encoding (seconds)
      "transcoded"  another codec (HEVC, VP9, ...): re-encoded to H.264/AAC (can take minutes)
      "compressed"  over `compress_min_bytes` and taller than `compress_height`: re-encoded once to the
                    compress height at the compress CRF, even when it is already MP4/H.264/AAC
      "resized"     re-encoded once at the bitrate that fits `target_bytes` (when given and the source
                    is over it): one encode instead of a transcode followed by a resize
    A re-encode scales down to `target_height` at most (never upscales) and
    uses `crf` on libx264, or a bitrate target on a hardware encoder
    (VIDEO_UPLOAD_FFMPEG_ENCODER, "auto" by default). Raises ConvertError if
    conversion was needed and failed. Blocking: run it in a worker thread.
    """
    info = _stream_info(source, ffprobe)
    if info is None:
        return source, "unchecked"
    video_ok = info["video"] == "h264" and info["pix_fmt"] in (None, "yuv420p", "yuvj420p")
    audio_ok = info["audio"] in (None, "aac")
    # Compress a big, tall video to a small copy even when it is already
    # playable: an MP4/H.264 phone video used to go out as-is at full size,
    # so the whole file had to upload to WhatsApp before the send finished.
    try:
        source_size = source.stat().st_size
    except OSError:
        source_size = 0
    compress = False
    if compress_height > 0 and source_size > compress_min_bytes:
        height = probe(source, ffprobe).get("height") or 0
        compress = height > compress_height
    if video_ok and audio_ok and source.suffix.lower() in (".mp4", ".m4v") and not compress:
        return source, "as-is"
    try:
        copy_stat = copy_path.stat()
        # A cached copy is reused only when it is current and, for a video
        # that qualifies for compression, actually smaller than the source —
        # a full-size remux cached before compression existed must not be
        # returned forever instead of a small copy.
        if (copy_stat.st_size > 0 and copy_stat.st_mtime >= source.stat().st_mtime
                and (not compress or copy_stat.st_size < source_size)):
            return copy_path, "cached"
    except OSError:
        pass
    exe = shutil.which(ffmpeg)
    if exe is None:
        raise ConvertError(f"ffmpeg not found (looked for {ffmpeg!r})")
    copy_path.parent.mkdir(parents=True, exist_ok=True)
    part = copy_path.with_name(copy_path.name + ".part")
    chosen = detect_encoder(ffmpeg, encoder)
    # One encode instead of two: when the result must also fit under
    # `target_bytes` and the source is already over it, a CRF encode would be
    # followed by a resize encode. Encode once at the bitrate the cap allows
    # instead. Falls through to the CRF encode when the duration is
    # unreadable (the resize step then handles the cap, as before). Skipped
    # for a compression: the compress encode runs first and the caller's
    # resize step shrinks it further only if it is still over the cap.
    if target_bytes is not None and not compress:
        try:
            source_size = source.stat().st_size
        except OSError:
            source_size = 0
        if source_size > target_bytes:
            meta = probe(source, ffprobe)
            duration = meta.get("duration_seconds") or 0
            if duration and duration > 0:
                height = meta.get("height") or 0
                out_h = min(height, target_height) if height else target_height
                video_kbps = _fit_bitrate(target_bytes, duration, out_h)
                scale = f"scale=-2:{out_h}" if height > target_height else "scale=trunc(iw/2)*2:trunc(ih/2)*2"
                log.info("Converting %s once at %d kbps to fit %d MB (encoder: %s)",
                         source.name, video_kbps, target_bytes // 1048576, chosen)

                def build_fit(enc: str) -> list:
                    return [exe, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                            "-protocol_whitelist", "file,pipe", "-i", str(source),
                            "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
                            *_video_codec_args(enc, bitrate_kbps=video_kbps),
                            "-pix_fmt", "yuv420p", "-vf", scale,
                            "-c:a", "aac", "-b:a", "128k",
                            "-movflags", "+faststart", "-f", "mp4", str(part)]

                result = _run_encode(build_fit, part, timeout, chosen)
                _check_encode(result, part)
                os.replace(part, copy_path)
                return copy_path, "resized"

    def build(enc: str) -> list:
        cmd = [exe, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
               "-protocol_whitelist", "file,pipe", "-i", str(source),
               "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"]
        if video_ok and not compress:
            cmd += ["-c:v", "copy"]
        else:                      # even width and height: required by H.264 with yuv420p
            height = probe(source, ffprobe).get("height") or 0
            enc_h = compress_height if compress else target_height
            enc_crf = compress_crf if compress else crf
            out_h = min(height, enc_h) if height else enc_h
            scale = f"scale=-2:{out_h}" if height > enc_h else "scale=trunc(iw/2)*2:trunc(ih/2)*2"
            if enc in ("h264_nvenc", "h264_videotoolbox"):
                cmd += _video_codec_args(enc, bitrate_kbps=_bitrate_for_height(out_h))
            else:
                cmd += _video_codec_args(enc, crf=enc_crf)
            cmd += ["-pix_fmt", "yuv420p", "-vf", scale]
        cmd += ["-c:a", "copy"] if info["audio"] == "aac" else ["-c:a", "aac", "-b:a", "128k"]
        cmd += ["-movflags", "+faststart", "-f", "mp4", str(part)]
        return cmd

    log.info("%s %s to %dp (encoder: %s)", "Compressing" if compress else "Converting",
             source.name, compress_height if compress else target_height, chosen)
    result = _run_encode(build, part, timeout, chosen)
    _check_encode(result, part)
    os.replace(part, copy_path)
    return copy_path, ("compressed" if compress else "remuxed" if video_ok else "transcoded")


def resize_for_whatsapp(source: Path, copy_path: Path, target_bytes: int, *, ffmpeg: str = "ffmpeg",
                        ffprobe: str = "ffprobe", timeout: int = 3600, encoder: str = "auto",
                        target_height: int = 720) -> Tuple[Path, str]:
    """Re-encode `source` so the result fits under `target_bytes` (a playable video, not a document).

    A single-pass H.264/AAC encode aimed at 95% of the target: the total bitrate comes from the
    duration, so a short clip keeps its quality and a long one is squeezed harder; anything taller
    than `target_height` is scaled down first (never upscaled), since fewer pixels need fewer bits.
    The encoder follows VIDEO_UPLOAD_FFMPEG_ENCODER ("auto" by default); a hardware encoder that
    fails falls back to libx264. Returns (path, how):
      "resized"   a new copy was encoded (always MP4 / H.264 / AAC, so it also covers the format fix)
      "cached"    a copy made earlier is still current and already fits
    Raises ConvertError when the size cannot be fitted (no duration to aim at, ffmpeg missing or
    failed). The caller checks the result's size and falls back to a document when it still does
    not fit. Blocking: run it in a worker thread.
    """
    info = probe(source, ffprobe)
    duration = info.get("duration_seconds")
    if not duration or duration <= 0:
        raise ConvertError("could not read the video's duration, so it cannot be resized to fit")
    try:
        if copy_path.stat().st_size > 0 and copy_path.stat().st_size < target_bytes \
                and copy_path.stat().st_mtime >= source.stat().st_mtime:
            return copy_path, "cached"
    except OSError:
        pass
    exe = shutil.which(ffmpeg)
    if exe is None:
        raise ConvertError(f"ffmpeg not found (looked for {ffmpeg!r})")
    height = info.get("height") or 0
    out_h = min(height, target_height) if height else target_height
    video_kbps = _fit_bitrate(target_bytes, duration, out_h)
    audio_kbps = 128
    scale = f"scale=-2:{target_height}" if height > target_height else "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    copy_path.parent.mkdir(parents=True, exist_ok=True)
    part = copy_path.with_name(copy_path.name + ".part")
    chosen = detect_encoder(ffmpeg, encoder)
    log.info("Resizing %s once at %d kbps to fit %d MB (encoder: %s)",
             source.name, video_kbps, target_bytes // 1048576, chosen)

    def build(enc: str) -> list:
        return [exe, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-protocol_whitelist", "file,pipe", "-i", str(source),
                "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
                *_video_codec_args(enc, bitrate_kbps=video_kbps),
                "-pix_fmt", "yuv420p", "-vf", scale,
                "-c:a", "aac", "-b:a", f"{audio_kbps}k",
                "-movflags", "+faststart", "-f", "mp4", str(part)]

    result = _run_encode(build, part, timeout, chosen)
    _check_encode(result, part)
    os.replace(part, copy_path)
    return copy_path, "resized"


def purge_old(directory: Path, days: float) -> int:
    """Delete files in `directory` not modified for `days` days (converted copies are cheap to make again)."""
    cutoff, removed = time.time() - days * 86400, 0
    try:
        for f in directory.iterdir():
            if f.is_file() and not f.is_symlink() and f.stat().st_mtime < cutoff:
                f.unlink(missing_ok=True)
                removed += 1
    except OSError:
        pass
    return removed


def purge_orphaned(directory: Path, live_names: set[str], days: float) -> int:
    """Delete files in `directory` that are not in `live_names` and have not
    been modified for `days` days. A converted WhatsApp copy is kept while
    its original video exists; only orphans age out, and the grace period
    protects a copy that is still being written."""
    cutoff, removed = time.time() - days * 86400, 0
    try:
        for f in directory.iterdir():
            if f.is_file() and not f.is_symlink() and f.name not in live_names and f.stat().st_mtime < cutoff:
                f.unlink(missing_ok=True)
                removed += 1
    except OSError:
        pass
    return removed
