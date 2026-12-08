"""File-name sanitising and content validation (magic bytes, optional ffprobe)."""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

# Enough bytes to recognise every container we accept.
SNIFF_BYTES = 16

# extension -> container family it must contain
_EXTENSION_FAMILY = {
    ".mp4": "isobmff",
    ".m4v": "isobmff",
    ".mov": "isobmff",
    ".mkv": "matroska",
    ".webm": "matroska",
    ".avi": "avi",
}


class ValidationError(Exception):
    """The uploaded content failed a check."""


def sniff_container(head: bytes) -> str | None:
    """Identify a video container from its first bytes, or None if unknown."""
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return "isobmff"  # MP4 / MOV / M4V
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "matroska"  # MKV / WebM (EBML header)
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "avi"
    return None


def head_matches_extension(extension: str, head: bytes) -> bool:
    """True if the magic bytes are a known video container that fits the extension.

    Extensions we have no mapping for (added via VIDEO_UPLOAD_ALLOWED_EXTENSIONS)
    only need to look like *some* known container.
    """
    family = sniff_container(head)
    if family is None:
        return False
    expected = _EXTENSION_FAMILY.get(extension.lower())
    return expected is None or expected == family


_UNSAFE = re.compile(r"[^\w.\- ]", re.UNICODE)


def safe_filename(name: str, max_length: int = 120) -> str:
    """Reduce a client-supplied name to a safe basename.

    Unicode letters (e.g. Arabic) are kept; path separators, control characters
    and other punctuation are replaced.
    """
    base = name.replace("\\", "/").split("/")[-1]
    suffix = Path(base).suffix.lower()
    stem = Path(base).stem
    stem = _UNSAFE.sub("_", stem).strip(" ._") or "video"
    stem = re.sub(r"\s+", "_", stem)
    suffix = _UNSAFE.sub("", suffix)
    return stem[: max_length - len(suffix)] + suffix


class HashState:
    """Running SHA-256 of an upload's bytes, advanced as each chunk is written.

    `hashed` is how many bytes of the file the hasher has seen. It is only ever
    advanced in step with the file, so when anything unexpected happens (restart,
    a failed write) it simply falls behind and finish_hash() reads the gap.
    """

    __slots__ = ("hasher", "hashed")

    def __init__(self) -> None:
        self.hasher = hashlib.sha256()
        self.hashed = 0


def finish_hash(path: Path, state: "HashState | None", size: int, read_bytes: int) -> str:
    """Hex SHA-256 of the first `size` bytes of the file.

    Reuses what was hashed while receiving; only the part not yet seen (all of it
    after a server restart) is read back from disk.
    """
    if state is None or state.hashed > size:
        state = HashState()
    with open(path, "rb") as f:
        f.seek(state.hashed)
        while state.hashed < size:
            block = f.read(min(read_bytes, size - state.hashed))
            if not block:
                raise ValidationError("The stored file is shorter than the declared size")
            state.hasher.update(block)
            state.hashed += len(block)
    return state.hasher.hexdigest()


def sha256_file(path: Path, read_bytes: int) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(read_bytes):
            digest.update(block)
    return digest.hexdigest()


def probe_with_ffprobe(path: Path, timeout: int = 120, ffprobe: str = "ffprobe") -> None:
    """Raise ValidationError if ffprobe cannot read a duration from the file.

    Silently skipped when ffprobe is not installed.
    """
    exe = shutil.which(ffprobe)
    if exe is None:
        return
    try:
        result = subprocess.run(
            [
                exe, "-v", "error",
                "-protocol_whitelist", "file,pipe",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValidationError("ffprobe timed out while inspecting the video") from exc
    if result.returncode != 0 or not result.stdout.strip():
        detail = result.stderr.strip().splitlines()[-1:] or ["no duration found"]
        raise ValidationError(f"ffprobe could not read the video: {detail[0]}")
